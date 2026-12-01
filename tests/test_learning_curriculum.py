from uuid import uuid4

import pytest
from sqlalchemy import select

from app import learning, learning_evaluation
from app.db.models import LearningTurn
from app.learning_curriculum import COMMUNITY, HOTEL, STATION
from test_learning import WAV, cafe, model, process, receipt, start


@pytest.mark.parametrize('lesson, replies', [
    (STATION, [('Is there another train?', None), ('I will take the bus.', 'It gets there before eleven.')]),
    (HOTEL, [('I heard traffic all night.', 'I could not sleep.'), ('Is the room quiet?', None)]),
    (COMMUNITY, [('I prefer the garden.', 'It could feed our neighbors.'),
                 ('We can use donated seeds.', 'Families would still get fresh food.'),
                 ('I agree.', 'I will arrange the seeds.')]),
])
def test_new_stages_direct_entry_retry_resume_and_finish(cafe, monkeypatch, lesson, replies):
    owner, other, scope, _ = cafe
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    home = owner.get('/api/learning').json()
    assert [s['stage'] for s in home['stages']] == list(range(1, 6))
    assert all(s['available'] and not s['completed'] for s in home['stages'])
    assert home['recommended_stage'] == 1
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
            with scope() as session:
                assert session.scalar(select(LearningTurn.status)) == 'course_v1_queued'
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
    assert [s['stage'] for s in stages if s['completed']] == [number]
    assert stages[number-1]['active_id'] is None and stages[number-1]['result_id'] == done['id']


@pytest.mark.parametrize('second', [None, 'fresh food', 'garden'])
def test_missing_invented_and_overlapping_reason_stay_on_question(monkeypatch, second):
    model(monkeypatch, dict(first='garden', second=second))
    result = learning_evaluation.evaluate_question(COMMUNITY['questions']['proposal'], 'A garden.', 'en')
    assert result.outcome == 'retry' and result.actions == {}


def test_new_learner_can_start_basic_cafe_without_changing_stage_one(cafe, monkeypatch):
    owner, _, _, _ = cafe
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    path = start(owner, lesson='cafe-stage-two')
    state = owner.get(path).json()
    assert state['stage'] == 2 and state['variant'] == 'basic' and state['question_id'] == 'size'
    for qid, answer, kwargs in [('size', 'Large please.', {'size': 'Large', 'serving': None}),
                                ('serving', 'To go please.', {'size': None, 'serving': 'To go'})]:
        model(monkeypatch, dict(**kwargs, uncertain=False))
        assert owner.put(receipt(path) + '/text?question=' + qid, json={'text': answer}).status_code == 200
        process('learning')
    assert owner.get(path).json()['next_stage']['stage'] == 3
    assert owner.get('/api/learning').json()['stage_completion'] is None


def test_cafe_keeps_only_grounded_partial_actions(monkeypatch):
    from app.learning_stage_two import QUESTIONS

    model(monkeypatch, dict(size='large', serving='here', uncertain=False))
    verdict = learning_evaluation.evaluate_question(QUESTIONS['both'], 'Large, please.', 'en')
    assert verdict.outcome == 'retry' and verdict.actions == {'choose_size': 'Large'}
