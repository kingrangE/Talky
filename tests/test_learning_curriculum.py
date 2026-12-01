from uuid import UUID, uuid4

import pytest
from sqlalchemy import func

from app import learning, learning_evaluation
from app.db.models import LearningAttempt
from app.learning_curriculum import COMMUNITY, HOTEL, STATION
from app.learning_lesson import CHECK
from test_learning import TRANSCRIPT, WAV, advance, cafe, model, process, receipt, start


SCENES = [
    (STATION, [('Is there another train?', None), ('I will take the bus.', 'It gets there before eleven.')]),
    (HOTEL, [('I heard traffic all night.', 'I could not sleep.'), ('Is the room quiet?', None)]),
    (COMMUNITY, [('I prefer the garden.', 'It could feed our neighbors.'),
                 ('We can use donated seeds.', 'Families would still get fresh food.'),
                 ('I agree.', 'I will arrange the seeds.')]),
]


def test_stages_unlock_in_order_and_preserve_first_stage_followup(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    home = owner.get('/api/learning').json()
    assert [s['stage'] for s in home['stages']] == list(range(1, 6))
    assert [s['available'] for s in home['stages']] == [True, False, False, False, False]
    assert home['recommended_stage'] == 1
    for item in home['stages'][1:]:
        assert owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': item['lesson_id']}).status_code == 409
    start(owner, lesson='opinion-reason')
    advance(owner, monkeypatch, 'cafe', TRANSCRIPT)
    advance(owner, monkeypatch, 'shop', 'How much is this hat?')
    advance(owner, monkeypatch, 'directions', 'Where is the library?')
    check = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    assert owner.get(check).json()['next_stage']['available'] is False
    assert owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': 'cafe-stage-two'}).status_code == 409
    assert owner.put(check + '/followup/skip').json()['next_stage']['available'] is True
    finish_cafe(owner, monkeypatch)
    for number, (lesson, replies) in enumerate(SCENES, start=3):
        assert owner.get('/api/learning').json()['recommended_stage'] == number
        if number < 5:
            later_lesson = SCENES[number - 2][0]['lesson_id']
            assert owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': later_lesson}).status_code == 409
        finish_scene(owner, other, monkeypatch, lesson, replies)


def finish_scene(owner, other, monkeypatch, lesson, replies):
    key = uuid4()
    path = start(owner, key, lesson['lesson_id'])
    opened = owner.get(path).json()
    number = opened['stage']
    assert number in (3, 4, 5) and opened['next_stage'] is None
    assert other.get(path).status_code == 404
    assert owner.get('/api/learning').json()['recommended_stage'] == number
    ids = lesson['question_order']
    for i, (first, second) in enumerate(replies):
        qid = ids[i]
        assert owner.get(path).json()['question_id'] == qid
        assert owner.put(receipt(path) + '/text', json={'text': first}).status_code == 409
        if i == 0:
            assert owner.put(path + '/hints/1?question=' + qid).status_code == 200
            model(monkeypatch, dict(first=None, second=None))
            rejected = receipt(path) + '/text?question=' + qid
            assert owner.put(rejected, json={'text': 'The sky is blue.'}).status_code == 200
            process('learning')
            assert owner.get(path).json()['turn']['result']['outcome'] == 'retry'
            assert owner.get(path).json()['completed_actions'] == []
        model(monkeypatch, dict(first=first, second=second))
        url = receipt(path) + '/text?question=' + qid
        body = {'text': ' '.join(filter(None, (first, second)))}
        assert owner.put(url, json=body).status_code == 200
        process('learning')
        result = owner.put(url, json=body).json()['result']
        assert result['outcome'] == 'achieved' and result['question_changed']
        if i + 1 < len(replies):
            assert start(owner, lesson=lesson['lesson_id']) == path
            assert owner.put(receipt(path) + '/text?question=' + qid, json=body).status_code == 409
    done = owner.get(path).json()
    assert done['completed'] and done['completion'] == 'assisted' and done['question_id'] is None
    assert done['completed_actions'] == [lesson['questions'][q]['label'] for q in ids]
    assert (done['next_stage']['stage'] if done['next_stage'] else None) == (number + 1 if number < 5 else None)
    assert start(owner, key, lesson['lesson_id']) == path
    stages = owner.get('/api/learning').json()['stages']
    assert [s['stage'] for s in stages if s['completed']] == list(range(1, number + 1))
    assert stages[number-1]['active_id'] is None and stages[number-1]['result_id'] == done['id']


@pytest.mark.parametrize('second', [None, 'fresh food', 'garden'])
def test_missing_invented_and_overlapping_reason_stay_on_question(monkeypatch, second):
    model(monkeypatch, dict(first='garden', second=second))
    result = learning_evaluation.evaluate_question(COMMUNITY['questions']['proposal'], 'A garden.', 'en')
    assert result.outcome == 'retry' and result.actions == {}


def finish_cafe(owner, monkeypatch):
    path = start(owner, lesson='cafe-stage-two')
    state = owner.get(path).json()
    assert state['stage'] == 2 and state['variant'] == 'basic' and state['question_id'] == 'size'
    for qid, answer, kwargs in [('size', 'Large please.', {'size': 'Large', 'serving': None}),
                                ('serving', 'To go please.', {'size': None, 'serving': 'To go'})]:
        model(monkeypatch, dict(**kwargs, uncertain=False))
        assert owner.put(receipt(path) + '/text?question=' + qid, json={'text': answer}).status_code == 200
        process('learning')
    assert owner.get(path).json()['next_stage']['stage'] == 3
    assert owner.get(path).json()['next_stage']['available'] is True


def test_cafe_keeps_only_grounded_partial_actions(monkeypatch):
    from app.learning_stage_two import QUESTIONS

    model(monkeypatch, dict(size='large', serving='here', uncertain=False))
    verdict = learning_evaluation.evaluate_question(QUESTIONS['both'], 'Large, please.', 'en')
    assert verdict.outcome == 'retry' and verdict.actions == {'choose_size': 'Large'}


def test_historical_attempts_and_receipts_survive_locked_stages(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    uid = owner.get('/api/auth/me').json()['id']

    with scope() as session:
        pending = LearningAttempt(user_id=UUID(uid), request_id=uuid4(), lesson=HOTEL['lesson_id'],
                                  definition=HOTEL, stage_two_progress={'actions': [], 'assisted': False})
        done = LearningAttempt(user_id=UUID(uid), request_id=uuid4(), lesson=STATION['lesson_id'],
                               definition=STATION, stage_two_progress={'actions': STATION['question_order'], 'assisted': False},
                               completed_at=func.now())
        session.add_all([pending, done])
        session.flush()
        aid, done_id, old_request = str(pending.id), str(done.id), done.request_id
    prefix = '/api/learning/attempts/'
    assert owner.get(prefix + done_id).json()['completed']
    assert other.get(prefix + aid).status_code == 404
    assert owner.get('/api/learning').json()['recommended_stage'] == 1
    assert start(owner, old_request, STATION['lesson_id']) == prefix + done_id
    assert owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': STATION['lesson_id']}).status_code == 409
    resume = uuid4()
    assert start(owner, resume, HOTEL['lesson_id']) == prefix + aid
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    for qid, first, second in [('experience', 'The room was noisy.', 'I could not sleep.'),
                               ('followup_room', 'Is the new room quiet?', None)]:
        model(monkeypatch, dict(first=first, second=second))
        assert owner.put(receipt(prefix + aid) + '/text?question=' + qid,
                         json={'text': ' '.join(filter(None, (first, second)))}).status_code == 200
        process('learning')
    assert owner.get(prefix + aid).json()['completed']
    assert start(owner, resume, HOTEL['lesson_id']) == prefix + aid
    assert owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': COMMUNITY['lesson_id']}).status_code == 409
