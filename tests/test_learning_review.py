from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import learning, learning_evaluation, learning_levels, learning_personalization, learning_review
from app.agents.nodes import stt
from app.api import app
from app.db import postgres
from app.db.models import LearningAttempt, LearningReviewStats, LearningTurn, PendingAudioDeletion
from app.errors import UserFacingError
from app.mock_exam.repository import cleanup_expired
from test_learning import CHECK, TRANSCRIPT, WAV, advance, cafe, legacy_attempt, model, process, receipt, start
from test_learning_cards import CARDS, NOTES, finish_with_notes, open_example, save_card, source
from test_operational_migration import migration_db


EXAMPLE = 'A cup of hot tea, please.'
CORRECT = 'A hot tea, please.'


@pytest.fixture
def pg_db(migration_db, monkeypatch):
    engine, migrate = migration_db
    migrate('upgrade', 'head')
    monkeypatch.setattr(postgres, '_engine', engine)
    monkeypatch.setattr(postgres, '_SessionLocal', sessionmaker(bind=engine, autoflush=False))
    return engine, postgres.session_scope


def make_card(client):
    path = start(client)
    open_example(client, path)
    return save_card(client, source(path, 'example', 'iced-latte')).json()


def begin(client, card, key=None):
    return client.put(f'{CARDS}/{card["id"]}/reviews/{key or uuid4()}')


def attempt_path(response):
    assert response.status_code == 200, response.text
    return '/api/learning/attempts/' + response.json()['id']


def review_model(monkeypatch, transcript, outcome, *, uncertain=False):
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _line: WAV)
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (transcript, 'en', uncertain))

    def invoke(messages):
        assert 'hot tea' in messages[0][1] and 'order_hot_tea' in messages[0][1]
        return {'outcome': outcome, 'action_id': 'order_hot_tea' if outcome == 'achieved' else None,
                'evidence': transcript}

    monkeypatch.setattr(learning_evaluation, 'get_structured_llm', lambda *_a, **_kw: SimpleNamespace(invoke=invoke))


def claim_review():
    job = learning.claim()
    while job is not None and job['kind'] == 'learning_clerk':
        learning.process_clerk(job)
        job = learning.claim()
    assert job and job['kind'] == 'learning'
    return job


def poll(client, turn):
    return client.get('/api/learning/turns/' + turn.split('/')[-1])


def test_review_resume_evaluation_and_stats_leave_curriculum_unchanged(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    advance(owner, monkeypatch, 'cafe', TRANSCRIPT)
    advance(owner, monkeypatch, 'shop', 'How much is this hat?')
    advance(owner, monkeypatch, 'directions', 'Where is the library?')
    check = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    assert owner.put(check + '/followup/skip').status_code == 200
    card = make_card(owner)
    assert card['review_available']
    assert other.get(f'{CARDS}/{card["id"]}').status_code == begin(other, card).status_code == 404
    assert owner.post(CARDS + '/visits').status_code == owner.post(CARDS + '/visits').status_code == 200
    home = owner.get('/api/learning').json()
    key, second_key = uuid4(), uuid4()
    with TestClient(app, cookies=owner.cookies) as tab, ThreadPoolExecutor(max_workers=2) as pool:
        starts = [pool.submit(begin, client, card, rid) for client, rid in ((owner, key), (tab, second_key))]
        one, two = [job.result() for job in starts]
        path = attempt_path(one)
        assert attempt_path(two) == path
        assert one.json()['review_card_id'] == card['id']
        assert one.json()['hint_labels'] == ['예문']
        assert one.json()['stage_completion'] is None and one.json()['next_course'] is None
        assert TRANSCRIPT not in one.text and EXAMPLE not in one.text
        assert TRANSCRIPT not in tab.get(path).text and EXAMPLE not in tab.get(path).text
        assert other.get(path).status_code == other.put(path + '/hints/1').status_code == 404
        with monkeypatch.context() as future:
            future.setitem(learning_review.VARIANTS['hot-tea'], 'goal', '다음 버전의 상황')
            assert tab.get(path).json()['goal'] == one.json()['goal']

        wrong = receipt(path)
        review_model(monkeypatch, TRANSCRIPT, 'retry')
        assert owner.put(wrong, content=WAV).json()['status'] == 'queued'
        process('learning')
        wrong_result = poll(tab, wrong)
        assert wrong_result.json()['result']['outcome'] == 'retry'
        assert '따뜻한 차' in wrong_result.json()['result']['guidance']
        assert TRANSCRIPT not in wrong_result.text and EXAMPLE not in wrong_result.text
        assert not owner.get(path).json()['completed']

        right = receipt(path)
        review_model(monkeypatch, CORRECT, 'achieved')
        assert owner.put(right, content=WAV).json()['status'] == 'queued'
        assert tab.put(right, content=WAV).json()['status'] == 'queued'
        assert EXAMPLE in tab.put(path + '/hints/1').text
        process('learning')
        result = tab.get(path).json()
        assert result['completed'] and result['completion'] == 'independent'
        assert result['turn']['hints_used'] == 0 and result['turn']['transcript'] is None
        assert attempt_path(begin(tab, card, second_key)) == path
        assert attempt_path(begin(owner, card, key)) == path

        assisted = attempt_path(begin(owner, card))
        assert assisted != path
        assert EXAMPLE in owner.put(assisted + '/hints/1').text
        turn = receipt(assisted)
        assert owner.put(turn, content=WAV).status_code == 200
        process('learning')
        assert tab.get(assisted).json()['completion'] == 'assisted'
    assert owner.get('/api/learning').json() == home
    with scope() as session:
        stats = session.scalar(select(LearningReviewStats))
        assert (stats.library_visits, stats.starts, stats.independent_successes) == (2, 2, 1)
        review_turns = session.scalars(select(LearningTurn).join(LearningAttempt).where(
            LearningAttempt.review_card_id == UUID(card['id']))).all()
        assert all(turn.transcript is None and 'evidence' not in turn.result for turn in review_turns)


def test_saved_card_survives_level_publication_and_resumes_across_sessions(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    original = legacy_attempt(owner, scope)
    open_example(owner, original)
    card = save_card(owner, source(original, 'example', 'iced-latte')).json()
    assert card['source']['version'] == 1
    item = f'{CARDS}/{card["id"]}'
    key = uuid4()
    review = attempt_path(begin(owner, card, key))
    with scope() as session:
        learning_levels.enqueue(session, uid, 2)
        learning_levels.enqueue(session, uid, 2)
    assert owner.get(CARDS).json() == [card]
    learning_levels.process(learning_levels.claim())
    assert learning_levels.claim() is None

    with TestClient(app, cookies=owner.cookies) as reopened:
        home = reopened.get('/api/learning').json()
        assert home['level'] == 2
        lesson = home['stages'][0]['lesson_id']
        started = reopened.put(f'/api/learning/starts/{uuid4()}', json={'level': 2, 'lesson': lesson})
        assert started.status_code == 200, started.text
        assert started.json()['level'] == 2
        home = reopened.get('/api/learning').json()
        assert home['stages'][0]['active_id'] == started.json()['id']
        assert other.get('/api/learning').json()['level'] == 1
        assert reopened.get(CARDS).json() == [card]
        assert reopened.get(item).json() == card
        assert other.get(CARDS).json() == []
        assert other.get(item).status_code == begin(other, card).status_code == 404
        assert other.get(review).status_code == 404
        assert attempt_path(begin(reopened, card, key)) == review
        assert attempt_path(begin(reopened, card)) == review
        review_model(monkeypatch, CORRECT, 'achieved')
        turn = receipt(review)
        assert reopened.put(turn, content=WAV).status_code == 200
        process('learning')
        assert reopened.get(review).json()['completed']
        assert reopened.get('/api/learning').json() == home
        assert reopened.get(item).json() == card


def test_generated_question_card_uses_owned_snapshot_at_level_three(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    legacy = make_card(owner)
    with monkeypatch.context() as detail_model:
        advance(owner, detail_model, 'cafe', TRANSCRIPT)
    def card_lesson(user, level, records, state, *, skip_failed_call):
        output = learning_personalization.fallback_level(user, level, records)
        # Repeat the first question to exercise account-wide deduplication of its expression.
        output['lessons'] = [output['lessons'][0]] * 5
        return {'state': None, 'output': output}
    monkeypatch.setattr(learning_personalization, 'advance_level', card_lesson)
    with scope() as session:
        learning_levels.enqueue(session, uid, 2)
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    learning_levels.process(learning_levels.claim())
    for stage in owner.get('/api/learning').json()['stages']:
        opened = owner.put(f'/api/learning/starts/{uuid4()}', json={'level': 2, 'lesson': stage['lesson_id']})
        path = attempt_path(opened)
        for index, answer in enumerate(('Tuesday works for me.', 'My train leaves earlier.')):
            question = owner.get(path).json()['question_id']
            if stage['stage'] == 1 and index == 0:
                hint = owner.put(f'{path}/hints/1?question={question}').json()['hints'][0]['text']
                question_line = owner.get(path).json()['line']
                wrong = receipt(path)
                assert owner.put(wrong + '/text?question=' + question, json={'text': 'Hello there.'}).status_code == 200
                with monkeypatch.context() as detail_model:
                    model(detail_model, {'first': None, 'second': None})
                    process('learning')
                assert owner.get(path).json()['card_sources'] == []
                assert save_card(owner, source(path, 'feedback', wrong.split('/')[-1])).status_code == 404
            turn = receipt(path)
            payload = source(path, 'feedback', turn.split('/')[-1])
            assert save_card(owner, payload).status_code == 404
            url = turn + '/text?question=' + question
            assert owner.put(url, json={'text': answer}).status_code == 200
            with monkeypatch.context() as detail_model:
                model(detail_model, {'first': answer, 'second': None})
                process('learning')
            assert owner.put(url, json={'text': answer}).json()['result']['outcome'] == 'achieved'
            sources = owner.get(path).json()['card_sources']
            assert len(sources) == index + 1
            if stage['stage'] == 1 and index == 0:
                key = uuid4()
                generated = save_card(owner, payload, key).json()
                assert generated['expression'] == sources[0]['expression'] == hint
                assert owner.get(path).json()['card_sources'][0]['saved_id'] == generated['id']
                assert generated['source']['question_id'] == question
                assert generated['source']['level'] == 2 and generated['source']['stage'] == 1
                assert answer not in str(generated) and 'review_prompt' not in generated['source']
                assert save_card(owner, payload, key).json() == save_card(owner, payload).json() == generated
                assert save_card(other, payload).status_code == 404
            elif stage['stage'] == 2 and index == 0:
                assert sources[0]['saved_id'] == generated['id']
                assert save_card(owner, payload, key).status_code == 409
                assert save_card(owner, payload).json() == generated

    learning_levels.process(learning_levels.claim())
    home = owner.get('/api/learning').json()
    assert home['level'] == 3 and other.get(CARDS).json() == []
    assert owner.get(CARDS).json() == [generated, legacy]
    for card in (legacy, generated):
        assert owner.get(f'{CARDS}/{card["id"]}').json() == card
        assert other.get(f'{CARDS}/{card["id"]}').status_code == begin(other, card).status_code == 404
        review = begin(owner, card)
        review_path = attempt_path(review)
        assert attempt_path(begin(owner, card)) == review_path
        assert other.get(review_path).status_code == 404
        assert card['expression'] not in review.text
        if card == generated:
            assert review.json()['line'] == question_line
            assert owner.put(review_path + '/hints/1').json()['hints'][0]['text'] == card['expression']
            utterance = 'Wednesday is better for me.'
            monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (utterance, 'en', False))
            model(monkeypatch, {'outcome': 'achieved', 'action_id': 'answer_question', 'evidence': 'Wednesday'})
        else:
            review_model(monkeypatch, CORRECT, 'achieved')
        turn = receipt(review_path)
        assert owner.put(turn, content=WAV).status_code == 200
        process('learning')
        assert owner.get(review_path).json()['completed']
    assert owner.get('/api/learning').json() == home


def test_no_review_for_nonmatched_feedback_and_direction_is_a_new_target(cafe, monkeypatch):
    owner, _, _, _ = cafe
    cafe_path = start(owner)
    rid = finish_with_notes(owner, monkeypatch, cafe_path, 'Could I have a latte?', NOTES)
    card = save_card(owner, source(cafe_path, 'feedback', rid)).json()
    assert not card['review_available'] and begin(owner, card).status_code == 409
    assert owner.get(f'{CARDS}/{card["id"]}').json() == card
    advance(owner, monkeypatch, 'shop', 'How much is this hat?')
    directions = start(owner, lesson='directions')
    open_example(owner, directions)
    card = save_card(owner, source(directions, 'example', 'library-location')).json()
    review = begin(owner, card)
    assert '기차역' in review.json()['goal'] and card['expression'] not in review.text
    assert 'How do I get to the train station?' not in review.text


def test_catalog_retirement_allows_replay_and_open_review_but_not_new_attempt(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    card = make_card(owner)
    cafe_path = start(owner)
    feedback_id = finish_with_notes(owner, monkeypatch, cafe_path, 'Could I have a latte?', NOTES)
    unrelated = save_card(owner, source(cafe_path, 'feedback', feedback_id)).json()
    key, resume_key = uuid4(), uuid4()
    original = begin(owner, card, key)
    path = attempt_path(original)
    card_path = f'{CARDS}/{card["id"]}'

    monkeypatch.delitem(learning_review.SITUATIONS, ('cafe', 'iced-latte', card['source']['version']))
    monkeypatch.delitem(learning_review.VARIANTS, 'hot-tea')

    assert owner.get(card_path).json()['review_available']
    assert {view['id']: view['review_available'] for view in owner.get(CARDS).json()} == {
        card['id']: True, unrelated['id']: False,
    }
    assert other.get(card_path).status_code == begin(other, card, key).status_code == 404
    conflict = begin(owner, unrelated, key)
    assert conflict.status_code == 409 and '다른 활동' in conflict.json()['detail']
    assert attempt_path(begin(owner, card, key)) == attempt_path(begin(owner, card, resume_key)) == path
    assert owner.get(path).json()['goal'] == original.json()['goal']
    assert owner.put(path + '/hints/1').json()['hints'][0]['text'] == EXAMPLE

    turn = receipt(path)
    review_model(monkeypatch, CORRECT, 'achieved')
    assert owner.put(turn, content=WAV).status_code == 200
    process('learning')
    completed = owner.get(path).json()
    assert completed['completion'] == 'assisted'
    assert begin(owner, card, key).json() == begin(owner, card, resume_key).json() == completed
    assert not owner.get(card_path).json()['review_available']
    assert not any(view['review_available'] for view in owner.get(CARDS).json())
    assert begin(owner, card).status_code == 409
    with scope() as session:
        assert session.scalar(select(LearningReviewStats.starts)) == 1

    assert owner.delete(card_path).status_code == 200
    assert owner.get(path).status_code == begin(owner, card, key).status_code == 404
    assert begin(owner, card, resume_key).status_code == 404


def test_uncertain_confirm_lease_expiry_and_retry_keep_review_lane(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    path = attempt_path(begin(owner, make_card(owner)))
    invalid = owner.put(receipt(path), content=b'bad')
    assert invalid.status_code == 400
    turn = receipt(path)
    review_model(monkeypatch, CORRECT, 'achieved', uncertain=True)
    assert owner.put(turn, content=WAV).status_code == 200
    first = process('learning')
    assert poll(owner, turn).json()['status'] == 'confirm'
    assert poll(owner, turn).json()['transcript'] == CORRECT
    assert owner.put(turn + '/confirmation', json={'accept': True}).json()['status'] == 'queued'
    lease = claim_review()
    with scope() as session:
        row = session.get(LearningTurn, lease['id'])
        assert row.status == 'review_v1_processing'
        row.lease_until = learning.now() - timedelta(seconds=1)
    reclaimed = claim_review()
    assert reclaimed['attempt'] == lease['attempt'] + 1
    assert first['id'] == reclaimed['id']
    learning.process_turn(lease)
    assert poll(owner, turn).json()['status'] == 'processing'
    with scope() as session:
        session.get(LearningTurn, reclaimed['id']).expires_at = learning.now() - timedelta(seconds=1)
    learning.claim()
    assert poll(owner, turn).json()['result'] == {'error_code': 'expired'}
    with scope() as session:
        row = session.get(LearningTurn, reclaimed['id'])
        assert row.status == 'review_v1_failed' and row.transcript is None
    assert not owner.get(path).json()['completed']
    silent = receipt(path)
    review_model(monkeypatch, '', 'retry')
    assert owner.put(silent, content=WAV).status_code == 200
    silent_job = claim_review()
    with pytest.raises(UserFacingError) as failure:
        learning.process_turn(silent_job)
    learning.fail_job(silent_job, failure.value)
    assert poll(owner, silent).json()['result'] == {'error_code': 'speech_not_detected'}
    fresh = receipt(path)
    review_model(monkeypatch, CORRECT, 'achieved')
    assert owner.put(fresh, content=WAV).status_code == 200
    process('learning')
    assert owner.get(path).json()['completed']


@pytest.mark.parametrize('phase', ['upload', 'lease', 'evaluation'])
def test_delete_racing_review_does_not_restore_records_or_audio(cafe, monkeypatch, phase):
    owner, _, scope, store = cafe
    cafe_path = start(owner)
    open_example(owner, cafe_path)
    payload = source(cafe_path, 'example', 'iced-latte')
    save_key, start_key = uuid4(), uuid4()
    card = save_card(owner, payload, save_key).json()
    path = attempt_path(begin(owner, card, start_key))
    turn = receipt(path)
    deleted_path = f'{CARDS}/{card["id"]}'
    blocked, resume = Event(), Event()
    paths = []
    review_model(monkeypatch, CORRECT, 'achieved')

    def pause():
        blocked.set()
        assert resume.wait(8)

    if phase == 'upload':
        original_save = store.save

        def save(*args, **kwargs):
            value = original_save(*args, **kwargs)
            paths.append(value)
            pause()
            return value

        monkeypatch.setattr(store, 'save', save)
    else:
        assert owner.put(turn, content=WAV).status_code == 200
        job = claim_review()
        with scope() as session:
            paths.append(session.get(LearningTurn, job['id']).audio_path)
        if phase == 'lease':
            def transcribe(audio, **_kwargs):
                assert audio == WAV
                pause()
                return CORRECT, 'en', False

            monkeypatch.setattr(stt, 'transcribe_conversation', transcribe)
        else:
            original_eval = learning_evaluation.evaluate_review

            def evaluate(*args, **kwargs):
                pause()
                return original_eval(*args, **kwargs)

            monkeypatch.setattr(learning_evaluation, 'evaluate_review', evaluate)

    with TestClient(app, cookies=owner.cookies) as tab, ThreadPoolExecutor() as pool:
        try:
            if phase == 'upload':
                late = pool.submit(owner.put, turn, content=WAV)
            else:
                late = pool.submit(learning.process_turn, job)
            assert blocked.wait(8)
            assert tab.delete(deleted_path).status_code == 200
            assert tab.get(path).status_code == begin(tab, card, start_key).status_code == 404
            assert poll(tab, turn).status_code == tab.put(turn, content=WAV).status_code == 404
        finally:
            resume.set()
        if phase == 'upload':
            assert late.result(timeout=8).status_code == 404
        else:
            late.result(timeout=8)
    assert save_card(owner, payload, save_key).status_code == 410
    with scope() as session:
        assert session.get(LearningAttempt, UUID(path.split('/')[-1])) is None
        assert session.scalar(select(LearningTurn)) is None
        assert session.scalar(select(LearningReviewStats.independent_successes)) == 0
        outbox = set(session.scalars(select(PendingAudioDeletion.path)))
        assert outbox == (set(paths) if phase != 'upload' else set())
    cleanup_expired(store.delete)
    assert all(not (store.root / name).exists() for name in paths)


def test_database_rejects_review_into_released_queue(cafe):
    owner, _, scope, _ = cafe
    path = attempt_path(begin(owner, make_card(owner)))
    assert owner.put(receipt(path), content=WAV).status_code == 200
    with pytest.raises(IntegrityError, match='card review turns require the review queue'):
        with scope() as session:
            session.execute(text("UPDATE learning_turns SET status = 'queued'"))
