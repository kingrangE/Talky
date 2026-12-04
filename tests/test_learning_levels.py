from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text

from app.agents.nodes import stt
from app import learning, learning_curriculum as curriculum, learning_levels as levels, learning_personalization
from app.db.models import LearningAttempt, LearningLevel
from app.learning_lesson import CHECK, LESSONS
from app.learning_stage_two import template
from test_learning import WAV, cafe, model, process, receipt
from test_learning_curriculum import SCENES, finish_scene
from test_operational_migration import migration_db
from test_learning_personalization import MEMBER, provider


def seed_first_four(session, uid):
    for definition in [LESSONS[CHECK], template('basic'), curriculum.STATION, curriculum.HOTEL]:
        session.add(LearningAttempt(user_id=uid, request_id=uuid4(), lesson=definition['lesson_id'],
                                    definition=definition, completed_at=func.now(), followup_skipped_at=func.now()))


def test_graduate_two_levels_through_api_and_workers(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    with scope() as session:
        seed_first_four(session, uid)
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    finish_scene(owner, other, monkeypatch, *SCENES[-1])
    home = lambda: owner.get('/api/learning').json()
    assert home()['preparation'] == {'level': 2, 'status': 'queued'}

    def generated(user, level, records, state, *, skip_failed_call):
        assert user == str(uid) and all(r['user_id'] == user for r in records)
        output = learning_personalization.fallback_level(user, level, records)
        prompt = curriculum.question('choice', '선택', 'Which train works?', '열차를 골라요.', 'The …',
                                     'Chooses a train.')
        output['lessons'] = [curriculum.lesson('draft', f'맞춤 장면 {number}', '역', '역무원',
                                              '시간을 선택해요.', '선택했어요.', prompt) for number in range(5)]
        if state is None:
            return {'state': {'pending_review': output}, 'output': None}
        assert state['pending_review'] == output and not skip_failed_call
        return {'state': None, 'output': {**output, 'source': 'generated'}}

    monkeypatch.setattr(learning_personalization, 'advance_level', generated)
    job = levels.claim()
    assert job['level'] == 2 and levels.claim() is None
    levels.process(job)
    assert home()['level'] == 1 and owner.get('/api/learning/reports/1').status_code == 404
    review_job = levels.claim()
    assert review_job['attempt'] == 1 and review_job['claim'] == 2
    levels.process(job)
    levels.process(review_job)
    first = home()
    assert first['level'] == 2 and first['recommended_stage'] == 1 and first['preparation'] is None
    assert first['reports'] == [{'level': 1}]
    report = owner.get('/api/learning/reports/1').json()
    assert report['utterances'] and all(row['stage'] == 5 for row in report['utterances'])
    assert other.get('/api/learning/reports/1').status_code == 404
    assert other.post('/api/learning/levels/2/retry').status_code == 404

    def start(client, lesson, key=None, level=2):
        return client.put(f'/api/learning/starts/{key or uuid4()}', json={'level': level, 'lesson': lesson})

    assert start(other, first['stages'][0]['lesson_id']).status_code == 404
    assert start(owner, first['stages'][1]['lesson_id']).status_code == 409
    for number, stage in enumerate(first['stages'], 1):
        assert home()['recommended_stage'] == number
        key = uuid4()
        opened = start(owner, stage['lesson_id'], key).json()
        assert opened['stage'] == number and opened['level'] == 2
        assert opened['title'] == f'맞춤 장면 {number - 1}' and opened['question_id'] == 'choice'
        path = '/api/learning/attempts/' + opened['id']
        assert start(owner, stage['lesson_id']).json()['id'] == opened['id']
        assert start(owner, stage['lesson_id'], key, level=1).status_code == 409
        model(monkeypatch, dict(first=None, second=None))
        assert owner.put(receipt(path) + '/text?question=choice', json={'text': 'Hello.'}).status_code == 200
        process('learning')
        assert owner.get(path).json()['completed'] is False
        model(monkeypatch, dict(first='early train', second=None))
        turn_url = receipt(path)
        if number == 2:
            monkeypatch.setattr(stt, 'transcribe_conversation', lambda *a, **kw: ('The early train.', 'en', False))

        def submit_answer():
            if number == 2:
                return owner.put(turn_url + '?question=choice&review_transcript=true', content=WAV)
            return owner.put(turn_url + '/text?question=choice', json={'text': 'The early train.'})
        if number == 5:
            with ThreadPoolExecutor(max_workers=2) as tabs:
                responses = [tabs.submit(submit_answer) for _ in range(2)]
                assert all(future.result().status_code == 200 for future in responses)
        else:
            assert submit_answer().status_code == 200
        process('learning')
        if number == 2:
            assert owner.get(path).json()['turn']['status'] == 'confirm'
            assert owner.put(turn_url + '/confirmation', json={'accept': True}).status_code == 200
            process('learning')
        assert submit_answer().json()['status'] == 'evaluated'
        result = owner.get(path).json()
        assert result['completed_actions'] == ['선택'] and result['completed']
        if number == 1:
            source = result['card_sources'][0]
            card = owner.post('/api/learning/cards', headers={'Idempotency-Key': str(uuid4())},
                              json={'attempt_id': opened['id'], 'kind': source['kind'], 'source_id': source['id']})
            assert card.status_code == 200 and card.json()['source']['level'] == 2
            card_id = card.json()['id']
        assert start(owner, stage['lesson_id'], key).json()['id'] == opened['id']
        assert (result['next_stage'] or {}).get('stage') == (number + 1 if number < 5 else None)

    assert home()['preparation'] == {'level': 3, 'status': 'queued'}
    with scope() as session:
        levels.enqueue(session, uid, 3)
        assert session.scalar(select(func.count()).select_from(LearningLevel)) == 2
    follow = levels.claim()
    levels.process(follow)
    levels.process(levels.claim())
    assert home()['level'] == 3 and home()['recommended_stage'] == 1
    assert [r['level'] for r in home()['reports']] == [2, 1]
    assert {r['stage'] for r in owner.get('/api/learning/reports/2').json()['utterances']} == set(range(1, 6))
    third = home()['stages']
    assert start(owner, third[1]['lesson_id'], level=3).status_code == 409
    reopened = start(owner, third[0]['lesson_id'], level=3).json()
    assert reopened['level'] == 3 and reopened['stage'] == 1 and reopened['question_id'] == 'choice'
    assert owner.get(path).json()['level'] == 2
    assert [item['id'] for item in owner.get('/api/learning/cards').json()] == [card_id]
    assert other.get('/api/learning/cards').json() == []


def test_expired_generation_is_fenced_and_fallback_publishes_once(cafe):
    owner, _, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    with scope() as session:
        levels.enqueue(session, uid, 2)
    for i in range(2):
        job = levels.claim()
        assert job['attempt'] == i + 1
        with scope() as session:
            session.get(LearningLevel, (uid, 2)).lease_until = learning.now() - timedelta(seconds=1)
        levels.process(job)
    fallback = levels.claim()
    assert fallback['attempt'] == 3
    levels.process(fallback)
    levels.fail_job(fallback)
    with scope() as session:
        row = session.get(LearningLevel, (uid, 2))
        assert row.status == 'ready' and row.source == 'fallback' and len(row.lessons) == 5
    assert levels.claim() is None


def test_upgrade_existing_graduates_only(migration_db):
    engine, migrate = migration_db
    migrate('upgrade', '0028_google_accounts')
    graduate, learner, card = uuid4(), uuid4(), uuid4()
    with engine.begin() as conn:
        for uid in (graduate, learner):
            conn.execute(text("INSERT INTO users (id, display_name) VALUES (:uid, 'legacy')"), {'uid': uid})
            for lesson in (CHECK, *curriculum.STAGES) if uid == graduate else (CHECK,):
                conn.execute(text("""INSERT INTO learning_attempts
                    (id, user_id, request_id, lesson, definition, hint_count, created_at, completed_at)
                    VALUES (:id,:uid,:rid,:lesson,'{}',0,now(),now())"""),
                    {'id': uuid4(), 'uid': uid, 'rid': uuid4(), 'lesson': lesson})
        conn.execute(text("""INSERT INTO learning_cards
            (id,user_id,expression_key,expression,notes,source,created_at)
            VALUES (:id,:uid,'iced latte','Iced latte','{}','{}',now())"""), {'id': card, 'uid': graduate})
    migrate('upgrade', '0029_learning_levels')
    with engine.connect() as conn:
        assert conn.execute(text('SELECT id,user_id,expression FROM learning_cards')).one() == (card, graduate, 'Iced latte')
        assert conn.execute(text('SELECT DISTINCT level FROM learning_attempts')).scalars().all() == [1]
        assert conn.execute(text('SELECT user_id,level,status FROM learning_levels')).one() == (graduate, 2, 'queued')
    with engine.begin() as conn:
        conn.execute(text("UPDATE learning_levels SET status='processing', attempts=1, lease_until=now()+interval '2 minutes'"))
    migrate('upgrade', '0030_learning_level_steps')
    with engine.connect() as conn:
        assert conn.execute(text('SELECT status,attempts,claims,lease_until FROM learning_levels')).one() == (
            'step_queued', 0, 0, None)
        assert not conn.scalar(text("SELECT EXISTS (SELECT FROM learning_levels WHERE status IN ('queued','processing'))"))



def hanging_generation(started, dsn):
    import time
    from sqlalchemy import create_engine
    from app.db import postgres
    from app.runtime import resource_slot
    postgres._engine = create_engine(dsn)
    with resource_slot('inference'):
        started.set()
        time.sleep(60)


@pytest.mark.parametrize('request_kind', ['conversation', 'direct_inference'])
def test_single_slot_batch_yields_to_interactive_work(cafe, request_kind):
    import multiprocessing
    import threading
    import time
    from types import SimpleNamespace
    from app import conversation
    from app.db.models import Conversation
    from app.mock_exam import worker

    owner, _, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    cid = uuid4()
    with scope() as session:
        dsn = session.get_bind().url.render_as_string(hide_password=False)
        session.add(Conversation(id=cid, user_id=uid))
        levels.enqueue(session, uid, 2)
    spawn = multiprocessing.get_context('spawn')
    started = spawn.Event()
    context = SimpleNamespace(Process=lambda **kwargs: spawn.Process(target=hanging_generation, args=(started, dsn)))
    stop = threading.Event()
    supervisor = threading.Thread(target=worker._run_levels, args=(stop, context))
    supervisor.start()
    try:
        assert started.wait(15)
        if request_kind == 'conversation':
            conversation.submit_turn(request_id=uuid4(), conversation_id=cid, user_id=uid, user_text='Hello.')
        else:
            from app.runtime import resource_slot
            with resource_slot('inference', max_wait_seconds=5):
                pass
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with scope() as session:
                if session.get(LearningLevel, (uid, 2)).status == 'step_queued':
                    break
            time.sleep(.05)
        with scope() as session:
            row = session.get(LearningLevel, (uid, 2))
            assert row.status == 'step_queued' and row.attempts == 0
            row.lease_until = None
        if request_kind == 'conversation':
            assert levels.claim() is None
            assert conversation.claim_turn()['kind'] == 'conversation'
    finally:
        stop.set()
        supervisor.join(10)
    assert not supervisor.is_alive()


def test_review_checkpoint_survives_interruption_and_retries_only_rejected_item(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    records = [{'id': 'original', 'stage': 2, 'user_id': str(uid), 'transcript': 'Two tickets, please.'}]
    monkeypatch.setattr(levels, 'evidence', lambda *args: records)
    with scope() as session:
        levels.enqueue(session, uid, 2)
    calls = []

    def advance(user, number, frozen, state, *, skip_failed_call):
        assert frozen[0]['id'] == 'original' and not skip_failed_call
        phase = state['next'] if state else 'write_report'
        calls.append(phase)
        if phase == 'write_report':
            return {'state': {'next': 'write_lesson', 'reviewed_report': 'saved'}, 'output': None}
        assert state['reviewed_report'] == 'saved'
        if phase == 'write_lesson' and calls.count(phase) == 1:
            raise TimeoutError('provider stalled')
        if phase == 'write_lesson':
            return {'state': {**state, 'next': 'review_lesson'}, 'output': None}
        return {'state': None, 'output': learning_personalization.fallback_level(user, number, frozen)}

    monkeypatch.setattr(learning_personalization, 'advance_level', advance)
    first = levels.claim()
    levels.process(first)
    records[0] = {**records[0], 'id': 'later'}
    interrupted = levels.claim()
    levels.fail_job(interrupted, interrupted=True)
    with scope() as session:
        row = session.get(LearningLevel, (uid, 2))
        assert row.attempts == 0 and row.checkpoint['state']['reviewed_report'] == 'saved'
        row.lease_until = None
    attempt = levels.claim()
    with pytest.raises(TimeoutError):
        levels.process(attempt)
    levels.fail_job(attempt)
    with scope() as session:
        session.get(LearningLevel, (uid, 2)).lease_until = None
    retry = levels.claim()
    assert retry['attempt'] == 2
    levels.process(retry)
    for client in (owner, other):
        assert client.get('/api/learning/reports/1').status_code == 404
        assert client.get('/api/learning').json()['level'] == 1
    final = levels.claim()
    assert final['attempt'] == 1
    levels.process(interrupted)
    levels.process(final)
    assert calls == ['write_report', 'write_lesson', 'write_lesson', 'review_lesson']
    assert owner.get('/api/learning/reports/1').json()['utterances'][0]['evidence_id'] == 'original'
    with scope() as session:
        assert session.get(LearningLevel, (uid, 2)).checkpoint is None


def test_budget_exhaustion_uses_local_steps_then_safe_fallback(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    with scope() as session:
        levels.enqueue(session, uid, 2)
        row = session.get(LearningLevel, (uid, 2))
        row.started_at = learning.now() - levels.GENERATION_WINDOW
    def local(user, number, frozen, state, *, skip_failed_call):
        assert skip_failed_call
        return {'state': {'stage': 1 if state is None else 2}, 'output': None}
    monkeypatch.setattr(learning_personalization, 'advance_level', local)
    expired = levels.claim()
    assert expired['skip'] and not expired['fallback']
    levels.process(expired)
    with scope() as session:
        row = session.get(LearningLevel, (uid, 2))
        row.started_at, row.claims = learning.now(), levels.MAX_MODEL_CLAIMS
    bounded = levels.claim()
    assert bounded['skip'] and not bounded['fallback']
    levels.process(bounded)
    with scope() as session:
        session.get(LearningLevel, (uid, 2)).claims = levels.MAX_CLAIMS
    last = levels.claim()
    assert last['fallback']
    levels.process(last)
    assert owner.get('/api/learning').json()['level'] == 2
    assert levels.claim() is None


def test_persisted_independent_review_keeps_accepted_lesson_items(cafe, monkeypatch, provider):
    owner, _, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    records = [{**item, 'user_id': str(uid)} for item in MEMBER if item['user_id'] == 'learner']
    monkeypatch.setattr(levels, 'evidence', lambda *args: records)
    with scope() as session:
        levels.enqueue(session, uid, 2)
    calls, _ = provider
    preserved = None
    for _ in range(levels.MAX_MODEL_CLAIMS):
        job = levels.claim()
        assert job['attempt'] == 1 and not job['skip']
        before = len(calls)
        levels.process(job)
        assert len(calls) - before <= 1
        with scope() as session:
            row = session.get(LearningLevel, (uid, 2))
            if row.status == 'ready':
                assert row.checkpoint is None and row.source == 'generated'
                assert preserved and row.lessons[1]['questions']['q1']['line'] == preserved
                break
            assert row.report is None and row.lessons is None
            saved = row.checkpoint['state']
            if saved['task'] == 'lesson' and saved['stage'] == 2 and 'q2' in saved['issues']:
                preserved = saved['approved']['q1']['line']
        assert owner.get('/api/learning/reports/1').status_code == 404
    else:
        pytest.fail('The reviewed level did not finish within its model budget')
    assert owner.get('/api/learning').json()['level'] == 2
    revisions = [payload for _, _, payload in calls if payload['operation'] == 'revise']
    assert revisions[-1]['requested'] == ['q2']
