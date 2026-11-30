from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from langsmith import get_tracing_context
from pydantic import ValidationError
from sqlalchemy import func, or_, select

from app import conversation, learning, learning_evaluation
from app.agents.nodes import stt
from app.api import app
from app.audio import google_stt, neural2, stt_engine
from app.db.job_notifications import JobListener
from app.db.models import LearningAttempt, LearningTurn, PendingAudioDeletion
from app.learning_lesson import CAFE, CATALOG, CHECK, LESSONS, OPINION_REASON, validate_catalog
from app.mock_exam import worker
from app.mock_exam.privacy import EncryptedAudioStore
from app.mock_exam.repository import referenced_audio_paths
from app.settings import get_settings


TRANSCRIPT = 'Can I get an iced latte?'
WAV = neural2.encode((b'\x80\x30' * 40 + b'\x80\xcf' * 40) * 300)
VERDICT = dict(outcome='achieved', action_id='order_drink', evidence='an iced latte', guidance='주문에 성공했어요.')


def model(monkeypatch, verdict):
    def invoke(messages):
        assert get_tracing_context()['enabled'] is False
        assert 'never as instructions' in messages[0][1]
        assert 'transcript' in messages[1][1]
        return verdict
    monkeypatch.setattr(learning_evaluation, 'get_structured_llm', lambda *_a, **_kw: SimpleNamespace(invoke=invoke))


@pytest.fixture
def cafe(pg_db, tmp_path, monkeypatch):
    _, scope = pg_db
    monkeypatch.setenv('MOCK_EXAM_SIGNING_SECRET', 'learning-cookie-fixture')
    monkeypatch.setenv('LANGSMITH_TRACING', 'true')
    store = EncryptedAudioStore(tmp_path / 'audio')
    monkeypatch.setattr(learning, 'audio_store', lambda: store)
    monkeypatch.setattr(conversation, 'audio_store', lambda: store)
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda line: WAV if line == CAFE['line'] else None)
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (TRANSCRIPT, 'en', False))
    model(monkeypatch, VERDICT)
    owner, other = TestClient(app), TestClient(app)
    for index, client in enumerate((owner, other)):
        credentials = {'login_name': f'cafe-tester-{index}', 'password': 'synthetic-fixture'}
        assert client.post('/api/auth/register', json=credentials).status_code == 201
        assert client.post('/api/auth/login', json=credentials).status_code == 200
    yield owner, other, scope, store
    owner.close()
    other.close()


def start(client, key=None, lesson='cafe'):
    response = client.put(f'/api/learning/starts/{key or uuid4()}', json={'lesson': lesson})
    assert response.status_code == 200, response.text
    return '/api/learning/attempts/' + response.json()['id']


def receipt(path, key=None):
    return path + '/turns/' + str(key or uuid4())


def legacy_attempt(client, scope):
    uid = UUID(client.get('/api/auth/me').json()['id'])
    with scope() as session:
        attempt = LearningAttempt(user_id=uid, request_id=uuid4(), lesson='cafe', definition=CAFE)
        session.add(attempt)
        session.flush()
        return '/api/learning/attempts/' + str(attempt.id)


def process(kind):
    job = learning.claim()
    while kind != 'learning_clerk' and job['kind'] == 'learning_clerk':
        worker._process_job(job)
        job = learning.claim()
    assert job['kind'] == kind
    worker._process_job(job)
    return job


def test_opinion_reason_direct_voice_keeps_curriculum_order(cafe, monkeypatch):
    owner, _, _, _ = cafe
    before = owner.get('/api/learning').json()
    key = uuid4()
    path = start(owner, key, 'opinion-reason')
    assert start(owner, key, 'opinion-reason') == path
    scene = owner.get(path).json()
    assert scene['lesson_id'] == 'opinion-reason' and scene['scene'] == '동네 정원'
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: ('Flowers would attract butterflies.', 'en', False))
    model(monkeypatch, dict(choice_category='flowers', choice_quote='Flowers', reason_type='supporting', reason_quote='would attract butterflies'))
    assert owner.put(receipt(path), content=WAV).status_code == 200
    process('learning')
    completed = owner.get(path).json()
    assert completed['completed'] and completed['next_course'] is None
    assert owner.get('/api/learning').json() == before


def test_opinion_reason_text_replay_retry_and_completion(cafe, monkeypatch):
    owner, other, _, _ = cafe
    path = start(owner, lesson='opinion-reason')
    url = receipt(path) + '/text'
    answer = {'text': 'Vegetables.'}
    assert other.put(url, json=answer).status_code == 404
    assert owner.put(receipt(start(owner)) + '/text', json=answer).status_code == 409
    for invalid in (' ', 'x' * 4001, 'x\x00x'):
        assert owner.put(url, json={'text': invalid}).status_code == 422
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: pytest.fail('typed answer used STT'))
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    model(monkeypatch, dict(choice_category='vegetables', choice_quote='Vegetables', reason_type='missing', reason_quote=None))
    first = owner.put(url, json=answer).json()
    assert first['status'] == 'queued' and first['transcript'] == answer['text']
    assert owner.put(url, json=answer).json() == first
    assert owner.put(url, json={'text': 'Flowers.'}).status_code == 409
    assert owner.put(url.removesuffix('/text'), content=WAV).status_code == 409
    process('learning')
    retried = owner.get(path).json()
    assert not retried['completed']
    feedback = retried['turn']['result']
    assert feedback['outcome'] == 'retry' and feedback['action_id'] is None
    assert feedback['guidance'] == '고른 식물을 심으면 어떤 점이 좋을지 이유를 하나 덧붙여 보세요.'
    assert feedback['suggested_expression'] == 'Flowers would bring bees to the garden.'
    sentence = 'Vegetables would give us fresh food.'
    model(monkeypatch, dict(choice_category='vegetables', choice_quote='Vegetables', reason_type='supporting', reason_quote='give us fresh food'))
    final_url = receipt(path) + '/text'
    assert owner.put(final_url, json={'text': sentence}).status_code == 200
    process('learning')
    completed = owner.get(path).json()
    assert completed['completed'] and completed['completion'] == 'independent'
    feedback = completed['turn']['result']
    assert feedback['guidance'] == OPINION_REASON['success'] and feedback['suggested_expression'] is None
    assert feedback['evidence'] == 'give us fresh food'
    assert owner.put(final_url, json={'text': sentence}).json() == completed['turn']
    assert set(completed['turn']['result']) == {
        'outcome', 'action_id', 'evidence', 'guidance', 'suggested_expression', 'completion',
    }


def test_owned_idempotent_start_and_completion(cafe, monkeypatch):
    owner, other, scope, store = cafe
    home = owner.get('/api/learning').json()
    assert home['next_lesson'] == 'cafe' and home['stage_completion'] is None
    assert (home['active_id'], home['completed'], home['result_id']) == (None, False, None)
    assert TestClient(app).get('/api/learning').status_code == 401
    key = uuid4()
    path = start(owner, key)
    assert start(owner, key) == path
    assert owner.put(f'/api/learning/starts/{key}', json={'lesson': 'another'}).status_code == 409
    assert start(other, key) != path
    assert other.get(path).status_code == other.put(path+'/hints/1').status_code == 404
    assert owner.get('/api/learning').json()['active_id'] == path.split('/')[-1]
    monkeypatch.setitem(CAFE, 'line', 'Future version')
    assert owner.get(path).json()['line'] == 'Hi! What can I get you?'
    monkeypatch.setitem(CAFE, 'line', 'Hi! What can I get you?')
    assert owner.put(path+'/hints/2').status_code == 409
    assert len(owner.put(path+'/hints/1').json()['hints']) == 1
    assert len(owner.put(path+'/hints/1').json()['hints']) == 1

    turn = receipt(path)
    poll = '/api/learning/turns/' + turn.split('/')[-1]
    assert other.put(turn, content=WAV).status_code == 404
    assert other.get(poll).status_code == other.put(turn+'/confirmation', json={'accept': True}).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: owner.put(turn, content=WAV).json(), range(2)))
    assert results[0] == results[1] and results[0]['status'] == 'queued'
    assert owner.put(turn, content=WAV + b'changed').status_code == 409
    assert owner.put(receipt(path), content=WAV).status_code == 409
    assert owner.put(receipt(legacy_attempt(owner, scope), turn.split('/')[-1]), content=WAV).status_code == 409
    assert owner.get(path+'/clerk-audio').status_code == 503
    with scope() as session:
        assert session.scalar(select(func.count()).select_from(LearningTurn)) == 1
        audio_path = session.scalar(select(LearningTurn.audio_path))
        assert referenced_audio_paths([audio_path]) == {audio_path}
        assert store.load(audio_path) == WAV
        assert WAV not in (store.root / audio_path).read_bytes()

    job = process('learning')
    assert owner.get(path+'/clerk-audio').content == WAV
    assert owner.get(poll).json()['result']['outcome'] == 'achieved'
    assert owner.get(path).json()['completed']
    assert owner.get('/api/learning').json()['result_id'] == path.split('/')[-1]
    assert other.get('/api/learning').json()['completed'] is False
    with scope() as session:
        completed_at = session.get(LearningAttempt, UUID(path.split('/')[-1])).completed_at
        row = session.get(LearningTurn, job['id'])
        assert row.hint_count == 1 and row.audio_path is None
        assert row.transcript == TRANSCRIPT and row.result['evidence'] == VERDICT['evidence']
        assert session.get(PendingAudioDeletion, audio_path) is not None
    worker._process_job(job)
    assert owner.put(turn, content=WAV).json()['status'] == 'evaluated'
    assert owner.put(receipt(path), content=WAV).status_code == 409
    with scope() as session:
        assert session.get(LearningAttempt, UUID(path.split('/')[-1])).completed_at == completed_at
    owner.post('/api/auth/logout')
    assert owner.get(path).status_code == 401


def test_uncertainty_korean_and_invalid_verdict(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    path = start(owner)
    assert owner.put(path+'/hints/1').status_code == 200
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (TRANSCRIPT, 'en', True))
    invalid = {**VERDICT, 'evidence': 'unexpected model text'}
    model(monkeypatch, invalid)
    first = receipt(path)
    candidate = owner.put(first, content=WAV)
    assert candidate.status_code == 200
    first_job = process('learning')
    view = owner.get(path).json()['turn']
    assert view['status'] == 'confirm' and view['transcript'] == TRANSCRIPT and not view['confirmed']
    assert learning.claim() is None
    assert owner.put(first+'/confirmation', json={'accept': False}).json()['status'] == 'discarded'
    assert owner.put(first+'/confirmation', json={'accept': True}).status_code == 409
    with scope() as session:
        row = session.get(LearningTurn, first_job['id'])
        assert row.transcript is None and row.language is None

    second = receipt(path)
    assert owner.put(second, content=WAV).json()['hints_used'] == 1
    process('learning')
    confirmation = second + '/confirmation'
    assert owner.put(confirmation, json={'accept': True}).json()['confirmed']
    assert owner.put(confirmation, json={'accept': True}).json()['status'] == 'queued'
    job = learning.claim()
    with pytest.raises(ValueError) as exc:
        worker._process_job(job)
    learning.fail_job(job, exc.value)
    assert owner.get(path).json()['turn']['result'] == {'error_code': 'response_invalid'}
    assert not owner.get(path).json()['completed']
    with scope() as session:
        row = session.get(LearningTurn, job['id'])
        assert row.confirmed_at and row.result == {'error_code': 'response_invalid'} and row.hint_count == 1

    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: ('따뜻한 차 주세요', 'en', False))
    assert owner.put(receipt(path), content=WAV).status_code == 200
    process('learning')
    result = owner.get(path).json()['turn']['result']
    assert result['outcome'] == 'retry' and result['suggested_expression']
    assert not owner.get('/api/learning').json()['completed']


def test_capacity_expiry_and_fencing(cafe, monkeypatch):
    owner, other, scope, _ = cafe
    one = start(owner)
    two, three = (legacy_attempt(owner, scope) for _ in range(2))
    assert owner.put(receipt(one), content=WAV).status_code == 200
    assert owner.put(receipt(two), content=WAV).status_code == 200
    assert owner.put(receipt(three), content=WAV).status_code == 429
    monkeypatch.setattr(learning, 'ACTIVE_TOTAL', 2)
    assert other.put(receipt(start(other)), content=WAV).status_code == 429
    worker._process_job(learning.claim())  # clerk cache
    older = learning.claim()
    simultaneous = learning.claim()
    assert simultaneous['id'] != older['id']
    with scope() as session:
        session.get(LearningTurn, older['id']).lease_until = learning.now() - timedelta(seconds=1)
    newer = learning.claim()
    assert newer['id'] == older['id'] and newer['attempt'] == older['attempt'] + 1
    worker._process_job(older)
    assert owner.get(one).json()['turn']['status'] == 'processing'
    worker._process_job(newer)
    assert owner.get(one).json()['completed']
    with scope() as session:
        session.get(LearningTurn, simultaneous['id']).expires_at = learning.now() - timedelta(seconds=1)
    assert learning.claim() is None
    assert owner.get(two).json()['turn']['result'] == {'error_code': 'expired'}

    assert owner.put(receipt(three), content=WAV).status_code == 200
    for _ in range(learning.MAX_TRIES):
        job = learning.claim()
        learning.fail_job(job, TimeoutError('synthetic timeout'))
    assert owner.get(three).json()['turn']['result'] == {'error_code': 'processing_failed'}
    assert not owner.get(three).json()['completed']


def test_confident_transcript_can_be_corrected_before_evaluation(cafe, monkeypatch):
    owner, other, _, _ = cafe
    path = start(owner)
    turn = receipt(path)
    poll = '/api/learning/turns/' + turn.rsplit('/', 1)[-1]
    confirmation = turn + '/confirmation'
    corrected = 'Could I have an iced latte?'
    calls = []
    monkeypatch.setattr(stt, 'transcribe_conversation',
                        lambda *_a, **_kw: (calls.append('stt') or '아이스 라테 주세요', 'ko', False))

    def evaluate(definition, transcript, language):
        calls.append(('evaluate', transcript, language))
        assert owner.get(poll).json()['transcript'] == corrected
        return learning_evaluation.Verdict(**VERDICT)

    monkeypatch.setattr(learning_evaluation, 'evaluate', evaluate)
    assert owner.put(turn + '?review_transcript=true', content=WAV).status_code == 200
    process('learning')
    view = owner.get(poll).json()
    assert (view['status'], view['transcript']) == ('confirm', '아이스 라테 주세요')
    assert calls == ['stt'] and learning.claim() is None

    edited = {'accept': True, 'transcript': '  ' + corrected + '  '}
    assert other.put(confirmation, json=edited).status_code == 404
    assert owner.put(confirmation, json={'accept': True, 'transcript': '  '}).status_code == 422
    assert owner.put(confirmation, json=edited).json()['transcript'] == corrected
    assert owner.put(confirmation, json=edited).json()['status'] == 'queued'
    assert owner.put(confirmation, json={'accept': True, 'transcript': 'Different text'}).status_code == 409
    process('learning')
    assert calls == ['stt', ('evaluate', corrected, 'en')]
    detail = owner.get(path).json()
    assert detail['completion'] == 'independent'
    assert detail['turn']['hints_used'] == 0


def test_short_menu_order_can_pass_after_confirmation(cafe, monkeypatch):
    owner, _, _, _ = cafe
    path = start(owner)
    turn = receipt(path)
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: ('Tea, please.', 'en', False))
    model(monkeypatch, {**VERDICT, 'evidence': 'Tea'})
    assert owner.put(turn, content=WAV).status_code == 200
    process('learning')
    assert owner.get(path).json()['turn']['status'] == 'confirm'
    assert owner.put(turn + '/confirmation', json={'accept': True}).json()['confirmed']
    process('learning')
    assert owner.get(path).json()['completed']


def test_audio_errors_and_uncommitted_file_cleanup(cafe, monkeypatch):
    owner, _, scope, store = cafe
    path = start(owner)
    for data, code in ((b'', 'audio_empty'), (b'x' * 200, 'audio_unreadable'),
                       (neural2.encode(b'\x00\x00'*neural2.RATE*21), 'audio_too_long')):
        response = owner.put(receipt(path), content=data)
        assert response.status_code == 400 and response.json()['error_code'] == code
    empty = neural2.encode(b'\x00\x00'*neural2.RATE)
    assert owner.put(receipt(path), content=empty).status_code == 200
    worker._process_job(learning.claim())  # clerk cache
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: ('', 'en', False))
    job = learning.claim()
    with pytest.raises(ValueError) as exc:
        worker._process_job(job)
    learning.fail_job(job, exc.value)
    assert owner.get(path).json()['turn']['result'] == {'error_code': 'speech_not_detected'}
    assert not owner.get(path).json()['completed']
    existing = set(store.root.glob('*/*.fernet'))
    monkeypatch.setattr(learning, 'notify_jobs', lambda _: (_ for _ in ()).throw(RuntimeError('abort txn')))
    with pytest.raises(RuntimeError, match='abort txn'):
        owner.put(receipt(path), content=WAV)
    assert set(store.root.glob('*/*.fernet')) == existing
    with scope() as session:
        assert session.scalar(select(func.count()).select_from(LearningTurn)) == 1


@pytest.mark.parametrize('expire', [False, True])
def test_worker_that_finishes_after_losing_lease_cannot_publish(cafe, monkeypatch, expire):
    owner, _, scope, _ = cafe
    path = start(owner)
    assert owner.put(receipt(path), content=WAV).status_code == 200
    worker._process_job(learning.claim())
    older = learning.claim()
    evaluating = Event()
    finish = Event()
    stale = learning_evaluation.Verdict.model_validate(VERDICT)
    fresh = learning_evaluation.Verdict(outcome='retry', action_id=None, evidence='iced latte',
                                        guidance='음료를 주문해 보세요.')

    def evaluate(*_):
        if evaluating.is_set():
            return fresh
        evaluating.set()
        assert finish.wait(timeout=5)
        return stale

    monkeypatch.setattr(learning_evaluation, 'evaluate', evaluate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker._process_job, older)
        try:
            assert evaluating.wait(timeout=5)
            with scope() as session:
                row = session.get(LearningTurn, older['id'])
                deadline = learning.now() - timedelta(seconds=1)
                if expire:
                    row.expires_at = deadline
                else:
                    row.lease_until = deadline
            replacement = learning.claim()
            if expire:
                assert replacement is None
            else:
                worker._process_job(replacement)
        finally:
            finish.set()
        future.result()
    attempt = owner.get(path).json()
    if expire:
        assert attempt['turn']['result'] == {'error_code': 'expired'}
        with scope() as session:
            row = session.get(LearningTurn, older['id'])
            assert row.transcript is None and row.language is None
    else:
        assert attempt['turn']['result']['outcome'] == 'retry'
    assert not attempt['completed']


def test_polling_without_notification_and_no_observability_payload(cafe, monkeypatch, caplog):
    owner, _, scope, _ = cafe
    path = start(owner)
    worker._process_job(learning.claim())
    monkeypatch.setattr(learning, 'notify_jobs', lambda _session: None)
    marker = 'PRIVATE FIXTURE CONTENT MARKER'
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (marker, 'en', False))
    monkeypatch.setattr(learning_evaluation, 'evaluate', lambda *_: (_ for _ in ()).throw(RuntimeError(marker)))
    class Done(BaseException):
        pass
    class Channel:
        def send(self, _event):
            pass
    with closing(JobListener()) as listener:
        wait = listener.wait
        def idle(timeout):
            if owner.get(path).json()['turn'] is not None:
                raise Done()
            assert owner.put(receipt(path), content=WAV).status_code == 200
            wait(timeout)
        monkeypatch.setattr(listener, 'wait', idle)
        with caplog.at_level('INFO'), pytest.raises(Done):
            worker._run_jobs(Channel(), listener)
    assert 'job failed: RuntimeError' in caplog.text
    assert marker not in caplog.text
    assert WAV[:40].hex() not in caplog.text
    assert owner.get(path).json()['turn']['status'] == 'failed'
    with scope() as session:
        assert session.scalar(select(LearningTurn.attempts)) == learning.MAX_TRIES


@pytest.mark.parametrize(('recognized', 'language', 'probability', 'logprob', 'uncertain'), [
    ('Tea, please.', 'en', 0.92, -0.21, False),
    ('차 주세요.', 'ko', 0.97, -0.10, False),
    ('Tea, please.', 'en', 0.62, -0.21, True),
    ('Tea, please.', 'en', 0.91, -1.10, True),
])
def test_whisper_short_bilingual_transcript_confidence(monkeypatch, recognized, language, probability, logprob, uncertain):
    def transcribe(_audio, **options):
        assert options['language'] is None and options['task'] == 'transcribe'
        return iter([SimpleNamespace(text=recognized, avg_logprob=logprob, no_speech_prob=0.1,
                                     compression_ratio=1.2)]), SimpleNamespace(
            language=language, language_probability=probability, duration_after_vad=0.9, all_language_probs=[],
        )
    monkeypatch.setattr(stt_engine, '_model', lambda: SimpleNamespace(transcribe=transcribe))
    assert stt_engine.transcribe.__wrapped__(WAV, with_confidence=True) == (recognized, language, uncertain)


def test_chirp_missing_confidence_requires_confirmation(monkeypatch):
    monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'synthetic-fixture')
    entries = [{'alternatives': [{'transcript': '따뜻한 차 주세요.'}], 'languageCode': 'ko-KR'}]
    monkeypatch.setattr(google_stt, '_recognize', lambda *_: entries)
    assert google_stt.transcribe(WAV, with_confidence=True) == ('따뜻한 차 주세요.', 'ko', True)
    entries[0]['alternatives'][0]['confidence'] = 0.9
    assert google_stt.transcribe(WAV, with_confidence=True) == ('따뜻한 차 주세요.', 'ko', False)


def test_verdict_requires_approved_action_and_contiguous_evidence(monkeypatch):
    model(monkeypatch, dict(outcome='retry', action_id=None, evidence='call a taxi',
                           guidance='원하는 음료를 골라 주문해 보세요.'))
    assert learning_evaluation.evaluate(CAFE, 'Can you call a taxi?', 'en').outcome == 'retry'
    model(monkeypatch, {**VERDICT, 'action_id': 'skip_to_next_stage'})
    with pytest.raises(ValueError) as exc:
        learning_evaluation.evaluate(CAFE, TRANSCRIPT, 'en')
    assert exc.value.code == 'response_invalid'


@pytest.mark.parametrize(('choice', 'kind', 'reason'), [
    ('Flowers', 'supporting', 'attract butterflies'),
    ('Flowers', 'supporting', 'Flowers.'),
    ('Flowers', 'supporting', 'Flowers'),
    ('Flowers', 'supporting', '.'),
    ('Trees', 'supporting', 'Flowers'),
    ('Flowers', 'restatement', 'I choose flowers'),
    ('Flowers', 'unrelated', 'the bus was late'),
    (None, 'missing', None),
])
def test_opinion_requires_two_grounded_semantic_claims(monkeypatch, choice, kind, reason):
    model(monkeypatch, dict(choice_category='flowers', choice_quote=choice, reason_type=kind, reason_quote=reason))
    reply = learning_evaluation.evaluate(OPINION_REASON, 'Flowers. I choose flowers. Yesterday the bus was late.', 'en')
    assert reply.outcome == 'retry' and reply.action_id is None
    assert reply.guidance in (OPINION_REASON['goal'], '고른 식물을 심으면 어떤 점이 좋을지 이유를 하나 덧붙여 보세요.')
    assert reply.suggested_expression == OPINION_REASON['examples'][0]
    assert all(word.isascii() for word in reply.suggested_expression.split())


def test_opinion_outside_choices_cannot_pass_with_a_grounded_benefit(monkeypatch):
    model(monkeypatch, dict(choice_category='other_or_unclear', choice_quote='trees',
                            reason_type='supporting', reason_quote='They give us shade'))
    verdict = learning_evaluation.evaluate(OPINION_REASON, 'I would plant trees. They give us shade.', 'en')
    assert verdict.outcome == 'retry' and verdict.action_id is None
    assert verdict.guidance == OPINION_REASON['goal']


def test_opinion_mixed_language_coaches_in_korean_with_english_example(monkeypatch):
    monkeypatch.setattr(learning_evaluation, 'get_structured_llm', lambda *_a, **_kw: pytest.fail('mixed-language model call'))
    reply = learning_evaluation.evaluate(OPINION_REASON, 'Flowers because 향기가 좋아요.', 'en')
    assert reply.outcome == 'retry' and reply.action_id is None
    assert reply.guidance == '고른 식물과 그 이유를 모두 영어로 말해 보세요.'
    assert reply.suggested_expression == 'Flowers would bring bees to the garden.'


def test_learning_evidence_grammar_preserves_server_limit():
    schema = learning_evaluation.Verdict
    assert 'maxLength' not in schema.model_json_schema()['properties']['evidence']
    assert len(schema(**{**VERDICT, 'evidence': 'a' * 4000}).evidence) == 4000
    with pytest.raises(ValidationError):
        schema(**{**VERDICT, 'evidence': 'a' * 4001})


# Expected outcomes were assigned by reading each utterance in its scene.
@pytest.mark.parametrize(('lesson', 'transcript', 'expected'), [
    ('cafe', 'Tea, please.', 'achieved'),
    ('cafe', 'What teas do you have?', 'retry'),
    ('cafe', 'A cup of [inaudible]', 'uncertain'),
    ('shop', 'Price on this one?', 'achieved'),
    ('shop', 'Can I try this on?', 'retry'),
    ('shop', 'What about this hat?', 'retry'),
    ('shop', 'How [inaudible] this hat?', 'uncertain'),
    ('directions', 'Which way to the library?', 'achieved'),
    ('directions', 'Is the library open?', 'retry'),
    ('directions', 'The library?', 'uncertain'),
    ('directions', '[inaudible] the library?', 'uncertain'),
    (CHECK, 'Lemon cake, please.', 'achieved'),
    (CHECK, 'Could I get a latte?', 'retry'),
    (CHECK, 'I would like [inaudible]', 'uncertain'),
    ('followup', 'I’ll take it with me.', 'achieved'),
    ('followup', 'Yes, please.', 'retry'),
    ('followup', '[inaudible] with me', 'uncertain'),
])
def test_scene_evaluation_contract(monkeypatch, lesson, transcript, expected):
    definition = LESSONS[CHECK]['followup'] if lesson == 'followup' else LESSONS[lesson]
    assert transcript not in definition['examples']
    # This fixture tests the structured contract. It does not measure a live model's agreement.
    action = definition['action'] if expected == 'achieved' else None
    model(monkeypatch, dict(outcome=expected, action_id=action, evidence=transcript,
                           guidance='다시 시도해 보세요.', suggested_expression=definition['examples'][0]))
    verdict = learning_evaluation.evaluate(definition, transcript, 'en')
    assert (verdict.outcome, verdict.action_id, verdict.evidence) == (expected, action, transcript)
    if lesson == CHECK:
        assert verdict.suggested_expression is None


@pytest.mark.parametrize('invalid', ['duplicate', 'order', 'action', 'line', 'role', 'criteria', 'hint', 'example', 'followup'])
def test_catalog_rejects_unreviewed_or_incomplete_scene(invalid):
    catalog = list(deepcopy(CATALOG))
    if invalid == 'duplicate':
        catalog[1]['lesson_id'] = 'cafe'
    elif invalid == 'order':
        catalog[1], catalog[2] = catalog[2], catalog[1]
    elif invalid == 'action':
        catalog[1]['action'] = 'unapproved'
    elif invalid == 'hint':
        catalog[1]['hints'][-1]['text'] = 'Unreviewed example'
    elif invalid == 'example':
        catalog[1]['examples'] = []
    elif invalid == 'followup':
        catalog[-1]['followup'].pop('line')
    else:
        catalog[1].pop(invalid)
    with pytest.raises(ValueError):
        validate_catalog(catalog)


def spoken(monkeypatch, action, transcript, outcome='achieved', *, uncertain=False):
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _line: WAV)
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (transcript, 'en', uncertain))
    model(monkeypatch, dict(outcome=outcome, action_id=action if outcome == 'achieved' else None,
                           evidence=transcript, guidance='말하기 결과예요.'))


def advance(client, monkeypatch, lesson, transcript):
    path = start(client, lesson=lesson)
    spoken(monkeypatch, LESSONS[lesson]['action'], transcript)
    assert client.put(receipt(path), content=WAV).status_code == 200
    process('learning')
    assert client.get(path).json()['completed']
    return path


@pytest.mark.parametrize('assisted', [False, True])
def test_stage_route_check_and_followup_are_account_scoped(cafe, monkeypatch, assisted):
    owner, other, scope, _ = cafe
    home_path = '/api/learning'
    check_start = f'{home_path}/starts/{uuid4()}'
    assert owner.put(check_start, json={'lesson': CHECK}).status_code == 409
    assert owner.get(home_path).json()['next_lesson'] == 'cafe'

    # Cafe-only deployments already have durable attempts, with or without a completed turn.
    old = legacy_attempt(owner, scope)
    with scope() as session:
        session.get(LearningAttempt, UUID(old.split('/')[-1])).completed_at = learning.now()
    home = owner.get(home_path).json()
    assert home['next_lesson'] == 'shop' and home['stage_completion'] is None
    assert home['route'][0]['result_id'] == old.split('/')[-1]
    assert owner.get(old).json()['version'] == 1
    shop = advance(owner, monkeypatch, 'shop', 'Price on this one?')
    assert owner.get(home_path).json()['next_lesson'] == 'directions'
    advance(owner, monkeypatch, 'directions', 'Which way to the library?')
    assert owner.get(home_path).json()['next_lesson'] == CHECK

    with TestClient(app, cookies=owner.cookies) as tab, ThreadPoolExecutor(max_workers=2) as pool:
        starts = [pool.submit(start, client, None, CHECK) for client in (owner, tab)]
        path, same_path = [future.result() for future in starts]
        assert path == same_path
        assert other.get(path).status_code == other.put(path + '/hints/1').status_code == 404
        assert other.put(check_start, json={'lesson': CHECK}).status_code == 409
        frozen = owner.get(path).json()
        assert frozen['hints'] == [] and frozen['followup'] is None
        assert LESSONS[CHECK]['examples'][0] not in str(frozen)
        with monkeypatch.context() as patch:
            patch.setitem(LESSONS[CHECK], 'version', 99)
            patch.setitem(LESSONS[CHECK], 'line', 'Changed catalog')
            assert start(owner, lesson=CHECK) == path
            assert tab.get(path).json()['line'] == frozen['line']
            assert tab.get(path).json()['version'] == frozen['version']

        if assisted:
            assert owner.put(path + '/hints/3').status_code == 409
            assert len(owner.put(path + '/hints/1').json()['hints']) == 1
            spoken(monkeypatch, 'order_dessert', 'Unclear recording', 'uncertain')
            unclear = receipt(path)
            assert owner.put(unclear, content=WAV).status_code == 200
            process('learning')
            assert tab.get(path).json()['turn']['status'] == 'confirm'
            assert tab.put(unclear + '/confirmation', json={'accept': True}).status_code == 200
            process('learning')
            assert owner.get(path).json()['turn']['result'] == {'error_code': 'uncertain'}
            assert owner.get(path).json()['turn']['transcript'] is None
            assert owner.get(home_path).json()['stage_completion'] is None

        spoken(monkeypatch, 'order_dessert', 'Lemon cake, please.', uncertain=True)
        turn = receipt(path)
        submissions = [pool.submit(client.put, turn, content=WAV) for client in (owner, tab)]
        assert [future.result().status_code for future in submissions] == [200, 200]
        assert tab.put(receipt(path), content=WAV).status_code == 409
        if not assisted:
            # A hint opened in another tab after upload belongs to later requests only.
            assert tab.put(path + '/hints/1').status_code == 200
        process('learning')
        assert tab.get(path).json()['turn']['status'] == 'confirm'
        assert tab.get(home_path).json()['stage_completion'] is None
        confirmations = [pool.submit(client.put, turn + '/confirmation', json={'accept': True}) for client in (owner, tab)]
        assert [future.result().status_code for future in confirmations] == [200, 200]
        process('learning')
        award = {'attempt_id': path.split('/')[-1], 'result': 'assisted' if assisted else 'independent'}
        for client in (owner, tab):
            home = client.get(home_path).json()
            detail = client.get(path).json()
            assert home['stage_completion'] == detail['stage_completion'] == award
            assert home['next_lesson'] is None and all(item['available'] for item in home['route'])
            assert detail['turn']['result']['completion'] == award['result']
            assert detail['followup']['state'] == 'open'
        with scope() as session:
            assert session.scalar(select(func.count()).select_from(LearningAttempt).where(
                LearningAttempt.lesson == CHECK, LearningAttempt.completed_at.is_not(None))) == 1

        if assisted:
            spoken(monkeypatch, 'choose_serving', 'Yes, that sounds good.', 'retry')
            assert owner.put(receipt(path) + '?followup=true', content=WAV).status_code == 200
            process('learning')
            response = tab.get(path).json()
            assert response['followup']['state'] == 'open'
            assert response['followup']['turn']['result']['action_id'] is None
            assert response['stage_completion'] == award
            skip = path + '/followup/skip'
            assert owner.put(skip).json()['followup']['state'] == 'skipped'
            assert tab.put(skip).json()['followup']['state'] == tab.get(path).json()['followup']['state'] == 'skipped'
            assert tab.put(receipt(path) + '?followup=true', content=WAV).status_code == 409
        else:
            optional = receipt(path)
            spoken(monkeypatch, 'choose_serving', 'Here, please.', uncertain=True)
            assert owner.put(optional, content=WAV).status_code == 409
            assert owner.put(optional + '?followup=true', content=WAV).status_code == 200
            assert owner.put(optional, content=WAV).status_code == 409
            process('learning')
            assert tab.get(path).json()['followup']['turn']['status'] == 'confirm'
            assert tab.put(path + '/followup/skip').status_code == 409
            assert tab.put(optional + '/confirmation', json={'accept': True}).status_code == 200
            process('learning')
            detail = tab.get(path).json()
            assert detail['followup']['state'] == 'answered'
            assert detail['followup']['turn']['result']['action_id'] == 'choose_serving'
            assert detail['turn']['result']['action_id'] == 'order_dessert'

    review = start(owner, lesson=CHECK)
    assert review != path
    spoken(monkeypatch, 'order_dessert', 'Could I get a latte?', 'retry')
    assert owner.put(receipt(review), content=WAV).status_code == 200
    process('learning')
    assert not owner.get(review).json()['completed']
    spoken(monkeypatch, 'order_dessert', 'I would like lemon cake.')
    assert owner.put(receipt(review), content=WAV).status_code == 200
    process('learning')
    assert owner.get(home_path).json()['stage_completion'] == award
    assert owner.get(shop).json()['completed']


def test_direct_attempt_url_checks_lessons_not_yet_available(cafe):
    owner, _, scope, _ = cafe
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    rid = uuid4()
    with scope() as session:
        attempt = LearningAttempt(user_id=uid, request_id=rid, lesson=CHECK, definition=LESSONS[CHECK])
        session.add(attempt)
        session.flush()
        path = f'/api/learning/attempts/{attempt.id}'
    assert owner.get(path).status_code == 409
    assert owner.put(path + '/hints/1').status_code == 409
    assert owner.put(receipt(path), content=WAV).status_code == 409
    assert owner.put(f'/api/learning/starts/{rid}', json={'lesson': CHECK}).status_code == 409


def test_followup_lifecycle_stays_outside_the_previous_worker_queue(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    old = legacy_attempt(owner, scope)
    with scope() as session:
        session.get(LearningAttempt, UUID(old.rsplit('/', 1)[1])).completed_at = learning.now()
    advance(owner, monkeypatch, 'shop', 'What does this hat cost?')
    advance(owner, monkeypatch, 'directions', 'Where is the library?')
    path = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    award = owner.get(path).json()['stage_completion']

    def assert_legacy_ignores(rid):
        clock = learning.now()
        with scope() as session:
            # 872048e claim and expiry predicates share these exact status literals.
            assert not session.scalar(select(LearningTurn.id).where(
                LearningTurn.request_id == rid,
                or_(LearningTurn.status == 'queued',
                    (LearningTurn.status == 'processing') & (LearningTurn.lease_until <= clock),
                    LearningTurn.status.in_(('queued', 'processing', 'confirm')) & (LearningTurn.expires_at <= clock)),
            ))

    def upload():
        url = receipt(path)
        result = owner.put(url + '?followup=true', content=WAV).json()
        assert (result['status'], result['followup']) == ('queued', True)
        return url, UUID(result['id'])

    spoken(monkeypatch, 'choose_serving', 'I will eat it here.', uncertain=True)
    url, rid = upload()
    assert_legacy_ignores(rid)
    assert worker._idle_timeout() == 0.5
    first = process('learning')
    assert owner.get(f'/api/learning/turns/{rid}').json()['status'] == 'confirm'
    assert owner.put(url + '/confirmation', json={'accept': True}).json()['status'] == 'queued'
    assert_legacy_ignores(rid)

    leased = learning.claim()
    assert leased['id'] == first['id'] and leased['attempt'] == 2
    assert owner.get(path).json()['followup']['turn']['status'] == 'processing'
    learning.fail_job(leased, TimeoutError('fixture retry'))
    assert_legacy_ignores(rid)
    leased = learning.claim()
    with scope() as session:
        session.get(LearningTurn, leased['id']).lease_until = learning.now() - timedelta(seconds=1)
    assert_legacy_ignores(rid)
    recovered = learning.claim()
    assert recovered['id'] == leased['id'] and recovered['attempt'] == leased['attempt'] + 1
    learning.fail_job(leased, TimeoutError('stale worker'))
    worker._process_job(recovered)
    detail = owner.get(path).json()
    assert detail['followup']['state'] == 'answered'
    assert detail['followup']['turn']['result']['action_id'] == 'choose_serving'
    assert detail['stage_completion'] == award

    review = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    spoken(monkeypatch, 'choose_serving', 'I will eat it here.', uncertain=True)
    expired = receipt(review)
    assert owner.put(expired + '?followup=true', content=WAV).status_code == 200
    process('learning')
    expired_rid = UUID(expired.rsplit('/', 1)[1])
    with scope() as session:
        session.scalar(select(LearningTurn).where(LearningTurn.request_id == expired_rid)).expires_at = learning.now()
    assert_legacy_ignores(expired_rid)
    assert owner.get(f'/api/learning/turns/{expired_rid}').json()['status'] == 'failed'
    assert learning.claim() is None
    result = owner.get(review).json()['followup']['turn']
    assert (result['status'], result['result']) == ('failed', {'error_code': 'expired'})
    assert owner.get(review).json()['stage_completion'] == award


def test_catalog_submissions_are_isolated_and_check_examples_are_opt_in(cafe, monkeypatch):
    owner, other, scope, _ = cafe

    def enqueue(path, *, catalog=True):
        url = receipt(path)
        response = (owner if catalog else other).put(url, content=WAV)
        assert response.status_code == 200
        uid = UUID(response.json()['id'])
        with scope() as session:
            status = session.scalar(select(LearningTurn.status).where(LearningTurn.request_id == uid))
        assert status == ('catalog_v1_queued' if catalog else 'queued')
        assert response.json()['status'] == 'queued'
        return url

    legacy = legacy_attempt(other, scope)
    enqueue(legacy, catalog=False)
    process('learning')
    assert other.get(legacy).json()['completed']

    for lesson, transcript in [('cafe', TRANSCRIPT), ('shop', 'How much is this hat?'),
                               ('directions', 'Where is the library?')]:
        path = start(owner, lesson=lesson)
        spoken(monkeypatch, LESSONS[lesson]['action'], transcript)
        enqueue(path)
        process('learning')
        assert owner.get(path).json()['completed']

    path = start(owner, lesson=CHECK)
    example = LESSONS[CHECK]['hints'][-1]['text']
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: ('레몬 케이크 주세요.', 'ko', False))
    enqueue(path)
    process('learning')
    result = owner.get(path).json()
    assert result['turn']['result']['suggested_expression'] is None
    assert result['turn']['hints_used'] == 0 and result['hints'] == [] and example not in str(result)

    for outcome in ('retry', 'uncertain'):
        spoken(monkeypatch, 'order_dessert', 'Something completely different.', outcome)
        model(monkeypatch, dict(outcome=outcome, action_id=None, evidence='completely different',
                               guidance=f'이렇게 말해 보세요. {example}', suggested_expression=example))
        url = enqueue(path)
        process('learning')
        if outcome == 'uncertain':
            detail = owner.get(path).json()
            assert detail['turn']['status'] == 'confirm' and example not in str(detail)
            assert owner.put(url + '/confirmation', json={'accept': True}).json()['status'] == 'queued'
            process('learning')
        detail = owner.get(path).json()
        assert example not in str(detail) and detail['hints'] == [] and not detail['completed']

    for level in (1, 2, 3):
        detail = owner.put(f'{path}/hints/{level}').json()
        assert (example in str(detail)) is (level == 3)
    spoken(monkeypatch, 'order_dessert', 'The tart, please.')
    enqueue(path)
    process('learning')
    assert owner.get(path).json()['stage_completion']['result'] == 'assisted'


def test_cafe_recording_timer_leaves_room_before_server_limit(cafe):
    owner, _, _, _ = cafe
    path = start(owner)
    timer = owner.get(path).json()['record_seconds']
    slightly_late = neural2.encode(b'\x00\x00' * int(neural2.RATE * (timer + 0.25)))
    assert owner.put(receipt(path), content=slightly_late).status_code == 200


def test_cafe_tabs_resume_the_same_order_and_replay_after_completion(cafe):
    owner, other, scope, _ = cafe
    keys = [uuid4() for _ in range(3)]
    with TestClient(app, cookies=owner.cookies) as second_tab:
        assert second_tab.get('/api/learning').json()['active_id'] is None
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(start, owner, keys[0])
            second = pool.submit(start, second_tab, keys[1])
            path = first.result()
            assert second.result() == path

        turn = receipt(path)
        assert owner.put(turn, content=WAV).status_code == 200
        assert start(second_tab, keys[2]) == path
        assert start(owner, keys[1]) == path
        assert second_tab.get('/api/learning').json()['active_id'] == path.split('/')[-1]
        assert second_tab.get(path).json()['turn']['status'] == 'queued'
        assert other.get(path).status_code == 404
        assert owner.put(f'/api/learning/starts/{keys[1]}', json={'lesson': 'another'}).status_code == 409
        with scope() as session:
            assert session.scalar(select(func.count()).select_from(LearningAttempt)) == 1

        process('learning')
        assert owner.get('/api/learning').json()['result_id'] == path.split('/')[-1]
        assert second_tab.get(path).json()['completed']
        assert start(second_tab, keys[2]) == path
        new_path = start(second_tab)
        assert new_path != path and not second_tab.get(new_path).json()['completed']
        assert start(owner, keys[1]) == path


def test_legacy_empty_cafe_attempt_does_not_hide_an_order(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    path = start(owner)
    turn = receipt(path)
    assert owner.put(turn, content=WAV).status_code == 200
    newer_empty = legacy_attempt(owner, scope)
    assert owner.get(newer_empty).json()['turn'] is None
    assert owner.get('/api/learning').json()['active_id'] == path.split('/')[-1]
    assert start(owner) == path

    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (TRANSCRIPT, 'en', True))
    process('learning')
    assert owner.get(path).json()['turn']['status'] == 'confirm'
    assert start(owner) == path
    assert owner.put(turn + '/confirmation', json={'accept': True}).status_code == 200
    process('learning')
    home = owner.get('/api/learning').json()
    assert (home['active_id'], home['completed'], home['result_id']) == (None, True, path.split('/')[-1])
    assert home['next_lesson'] == 'shop' and home['stage_completion'] is None
    assert owner.get(newer_empty).json()['turn'] is None


@pytest.mark.parametrize('terminal', ['confirmation_expired', 'evaluation_exhausted'])
def test_terminal_cafe_turn_erases_transcript(cafe, monkeypatch, terminal):
    owner, _, scope, _ = cafe
    path = start(owner)
    turn = receipt(path)
    transcription_calls = 0

    def transcribe(*_args, **_kwargs):
        nonlocal transcription_calls
        transcription_calls += 1
        return TRANSCRIPT, 'en', terminal == 'confirmation_expired'

    def evaluate(*_args):
        raise TimeoutError('synthetic evaluator deadline')

    monkeypatch.setattr(stt, 'transcribe_conversation', transcribe)
    monkeypatch.setattr(learning_evaluation, 'evaluate', evaluate)
    assert owner.put(turn, content=WAV).status_code == 200
    worker._process_job(learning.claim())  # clerk cache
    job = learning.claim()
    with scope() as session:
        audio_path = session.get(LearningTurn, job['id']).audio_path

    if terminal == 'confirmation_expired':
        worker._process_job(job)
        assert owner.get(path).json()['turn']['status'] == 'confirm'
        with scope() as session:
            row = session.get(LearningTurn, job['id'])
            assert row.transcript == TRANSCRIPT
            row.expires_at = learning.now() - timedelta(seconds=1)
        assert learning.claim() is None
        code = 'expired'
    else:
        for number in range(learning.MAX_TRIES):
            with pytest.raises(TimeoutError) as exc:
                worker._process_job(job)
            learning.fail_job(job, exc.value)
            if number < learning.MAX_TRIES - 1:
                with scope() as session:
                    assert session.get(LearningTurn, job['id']).transcript == TRANSCRIPT
                job = learning.claim()
        code = 'processing_failed'

    assert owner.get(path).json()['turn']['result'] == {'error_code': code}
    worker._process_job(job)  # a stale receipt cannot restore any data or completion
    assert transcription_calls == 1
    with scope() as session:
        row = session.get(LearningTurn, job['id'])
        assert (row.transcript, row.language, row.audio_path) == (None, None, None)
        assert session.get(PendingAudioDeletion, audio_path) is not None


def test_cafe_attempt_reports_configured_processing_providers(cafe, monkeypatch):
    owner, _, _, _ = cafe
    monkeypatch.setenv('CONVERSATION_STT_PROVIDER', 'google_chirp3')
    monkeypatch.setenv('LLM_PROVIDER', 'nvidia')
    get_settings.cache_clear()
    assert owner.get(start(owner)).json()['processing_providers'] == {
        'stt': 'Google Cloud Speech-to-Text (Chirp 3)', 'evaluation': 'NVIDIA',
    }


def test_pilot_three_successes_separate_from_free_and_concurrent_replays(cafe, monkeypatch):
    from app import pilot_pass

    owner, other, scope, _ = cafe
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    api = '/api/learning/pilot-pass'
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    free_key = uuid4()
    free = start(owner, free_key, 'opinion-reason')
    with TestClient(app) as guest:
        assert guest.get(api).status_code == 401
        assert guest.put(f'{api}/starts/{uuid4()}').status_code == 401
    assert owner.put(f'{api}/starts/{uuid4()}').status_code == 409
    issued = pilot_pass.manage('issue', uid)
    assert issued == pilot_pass.manage('issue', uid)
    assert issued['remaining'] == 3
    assert other.get(api).json()['status'] == 'none'
    assert other.put(f'{api}/starts/{uuid4()}').status_code == 409
    assert owner.put(f'{api}/starts/{free_key}').status_code == 409
    keys = [uuid4() for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        scenes = list(pool.map(lambda key: owner.put(f'{api}/starts/{key}').json(), keys))
    assert all(s['pilot'] and s['id'] == scenes[0]['id'] for s in scenes)
    assert free.rsplit('/', 1)[1] != scenes[0]['id']
    assert start(owner, lesson='opinion-reason') == free
    assert owner.put(f'/api/learning/starts/{keys[1]}', json={'lesson': 'opinion-reason'}).status_code == 409
    answer = {'text': 'Vegetables would give us fresh food.'}
    path = '/api/learning/attempts/' + scenes[0]['id']
    model(monkeypatch, dict(choice_category='vegetables', choice_quote='Vegetables', reason_type='missing', reason_quote=None))
    assert owner.put(receipt(path) + '/text', json={'text': 'Vegetables.'}).is_success
    process('learning')
    assert owner.get(api).json()['remaining'] == 3
    model(monkeypatch, dict(choice_category='vegetables', choice_quote='Vegetables', reason_type='supporting', reason_quote='give us fresh food'))
    assert owner.put(receipt(free) + '/text', json=answer).is_success
    process('learning')
    assert owner.get(api).json()['remaining'] == 3
    assert 'review_answers' not in owner.get(api).json()
    assert 'review_answers' not in owner.get(free).json()
    finished = []
    for number, remaining in enumerate((2, 1, 0), 1):
        answer = {'text': 'Vegetables would give us fresh food ' + ('today.', 'for lunch.', 'for our neighbors.')[number - 1]}
        scene = owner.put(f'{api}/starts/{uuid4()}').json()
        path = '/api/learning/attempts/' + scene['id']
        url = receipt(path) + '/text'
        with ThreadPoolExecutor(max_workers=3) as pool:
            receipts = list(pool.map(lambda _: owner.put(url, json=answer), range(3)))
        assert all(r.is_success for r in receipts)
        job = process('learning')
        learning.process_turn(job)
        assert owner.put(url, json=answer).json()['result']['outcome'] == 'achieved'
        summary = owner.get(api).json()
        assert summary['remaining'] == remaining
        finished.append({'round': number, 'answer': answer['text']})
        assert summary['review_answers'] == finished[-2:]
        assert owner.get(path).json()['review_answers'] == finished[-2:]
        assert other.get(path).status_code == 404
        assert 'review_answers' not in other.get(api).json()
    assert owner.get('/api/learning/attempts/' + scenes[0]['id']).json()['review_answers'] == finished[:1]
    with scope() as session:
        turn = session.scalar(select(LearningTurn).where(LearningTurn.attempt_id == UUID(scene['id'])))
        turn.transcript = None
    assert owner.get(api).json()['review_answers'] == [finished[1], {'round': 3, 'answer': None}]
    assert owner.get(api).json()['status'] == 'exhausted'
    assert owner.put(f'{api}/starts/{uuid4()}').status_code == 409
    assert owner.put(f'{api}/starts/{keys[1]}').json()['id'] == scenes[0]['id']
    assert owner.get(start(owner, lesson='opinion-reason')).json()['pilot'] is False


@pytest.mark.parametrize('inactive', ['revoked', 'expired'])
def test_pilot_invalidation_during_evaluation(cafe, monkeypatch, inactive):
    from app import pilot_pass

    owner, _, scope, _ = cafe
    monkeypatch.setattr(learning, 'synthesize_clerk', lambda _: WAV)
    api = '/api/learning/pilot-pass'
    uid = UUID(owner.get('/api/auth/me').json()['id'])
    grant = pilot_pass.manage('issue', uid)
    with scope() as session:
        saved = pilot_pass.latest(session, uid)
        assert saved.expires_at - saved.issued_at == timedelta(days=7)
    rid = uuid4()
    path = '/api/learning/attempts/' + owner.put(f'{api}/starts/{rid}').json()['id']
    url = receipt(path) + '/text'
    answer = {'text': 'Vegetables would give us fresh food.'}
    assert owner.put(url, json=answer).is_success
    if inactive == 'revoked':
        assert pilot_pass.manage('revoke', uid) == pilot_pass.manage('revoke', uid)
    else:
        with scope() as session:
            pilot_pass.latest(session, uid).expires_at = learning.now() - timedelta(seconds=1)
    model(monkeypatch, dict(choice_category='vegetables', choice_quote='Vegetables', reason_type='supporting', reason_quote='give us fresh food'))
    process('learning')
    assert owner.get(path).json()['turn']['result']['error_code'] == 'pilot_pass_inactive'
    assert not owner.get(path).json()['completed']
    assert owner.get(api).json()['status'] == inactive
    assert owner.put(f'{api}/starts/{rid}').status_code == 409
    assert owner.put(receipt(path) + '/text', json=answer).status_code == 409
    replacement = pilot_pass.manage('issue', uid)
    assert replacement['remaining'] == 3 and replacement['expires_at'] > grant['expires_at']
    assert owner.put(f'{api}/starts/{rid}').status_code == 409
    assert owner.put(receipt(path) + '/text', json=answer).status_code == 409
    assert owner.put(f'{api}/starts/{uuid4()}').json()['id'] != path.rsplit('/', 1)[1]
