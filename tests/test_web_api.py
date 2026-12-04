from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import re
from threading import Barrier
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, select, update

from app import api, conversation
from app.db.models import Conversation, ConversationTurn, LearningAttempt, Rating, Report, User
from app.mock_exam.privacy import audio_store, sign_recovery_token
from app.settings import get_settings


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv('MOCK_EXAM_DATA_DIR', str(tmp_path))
    get_settings.cache_clear()
    audio_store.cache_clear()
    api.app.dependency_overrides.clear()
    with TestClient(api.app, raise_server_exceptions=False) as client:
        yield client
    api.app.dependency_overrides.clear()
    audio_store.cache_clear()


def test_auth_required_cookie_purpose_and_cross_origin_write(web):
    assert web.get('/api/conversations').status_code == 401
    web.cookies.set(api.COOKIE, sign_recovery_token(str(uuid.uuid4()), ttl_seconds=60))
    assert web.get('/api/conversations').status_code == 401
    assert web.post('/api/auth/logout', headers={'Origin': 'https://other.example'}).status_code == 403
    response = web.post('/api/auth/logout', headers={'Origin': 'http://testserver'})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'


def test_password_endpoints_are_disabled_by_default(web, monkeypatch):
    monkeypatch.delenv('PASSWORD_LOGIN_ENABLED')
    get_settings.cache_clear()
    for endpoint in ('login', 'register'):
        response = web.post('/api/auth/' + endpoint, json={'login_name': 'someone', 'password': 'valid-password'})
        assert response.status_code == 403
        assert api.COOKIE not in response.cookies


def test_upload_boundary_and_validation_do_not_echo_secrets(web, monkeypatch):
    monkeypatch.setattr(api, 'get_settings', lambda: SimpleNamespace(MAX_AUDIO_BYTES=128, PASSWORD_LOGIN_ENABLED=True))
    assert web.put(f'/api/conversations/{uuid.uuid4()}/turns/{uuid.uuid4()}/voice', content=b'x' * 33000).status_code == 413
    secret = 'do-not-echo-this-password'
    response = web.post('/api/auth/login', json={'login_name': 'x' * 100, 'password': secret})
    assert response.status_code == 422
    assert secret not in response.text


def test_create_accepts_an_optional_manual_title(web, monkeypatch):
    uid = str(uuid.uuid4())
    api.app.dependency_overrides[api.user_id] = lambda: uid
    calls = []
    def create(**fields):
        calls.append(fields)
        return 'conversation-id'
    monkeypatch.setattr(api.repo, 'create_conversation', create)
    assert web.post('/api/conversations').status_code == 201
    assert web.post('/api/conversations', json={'title': '  회화 연습  '}).status_code == 201
    assert web.post('/api/conversations', json={'title': '  '}).status_code == 400
    assert calls == [{'title': None, 'user_id': uid}, {'title': '회화 연습', 'user_id': uid}]


def test_transfer_validates_attempt_and_replays_even_after_response_loss(web, pg_db):
    _, scope = pg_db
    uid, other = uuid.uuid4(), uuid.uuid4()
    api.app.dependency_overrides[api.user_id] = lambda: str(uid)
    completed = datetime.now(timezone.utc)
    with scope() as session:
        session.add_all([User(id=uid), User(id=other)])
        session.flush()
        attempts = []
        for owner, lesson, finished in [(uid, 'opinion-reason', completed), (other, 'opinion-reason', completed),
                                         (uid, 'opinion-reason', None), (uid, 'cafe', completed)]:
            aid = uuid.uuid4()
            session.add(LearningAttempt(id=aid, user_id=owner, request_id=uuid.uuid4(),
                                        lesson=lesson, definition={}, completed_at=finished))
            attempts.append(aid)
    valid, foreign, unfinished, wrong_lesson = attempts

    def post(key):
        return web.post('/api/conversations', headers={'Idempotency-Key': str(key)})

    for key, status in [(foreign, 404), (uuid.uuid4(), 404), (unfinished, 409), (wrong_lesson, 409), ('bad', 422)]:
        assert post(key).status_code == status
    assert web.get('/api/conversations').json() == []
    gate = Barrier(2)

    def start():
        gate.wait(timeout=5)
        result = post(valid)
        assert result.status_code == 201
        return result.json()['id']

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [pool.submit(start) for _ in range(2)]
        cid = first.result()
        assert second.result() == cid
    assert [entry['id'] for entry in web.get('/api/conversations').json()] == [cid]
    assert web.delete(f'/api/conversations/{cid}').status_code == 200
    assert post(valid).status_code == 410
    assert web.get('/api/conversations').json() == []
    assert web.post('/api/conversations').json()['id'] != web.post('/api/conversations').json()['id']


def test_empty_voice_and_provider_failure_have_safe_explanations(web, monkeypatch):
    api.app.dependency_overrides[api.user_id] = lambda: str(uuid.uuid4())
    path = f'/api/conversations/{uuid.uuid4()}/turns/{uuid.uuid4()}/voice'
    response = web.put(path, content=b'')
    assert response.status_code == 400
    assert response.json()['error_code'] == 'audio_empty'
    assert '녹음된 음성이 없어요' in response.json()['detail']

    def timeout(*_args, **_kwargs):
        raise TimeoutError('SECRET provider payload /private/audio')
    monkeypatch.setattr(api.auth, 'authenticate', timeout)
    response = web.post('/api/auth/login', json={'login_name': 'learner', 'password': 'valid-password'})
    assert response.status_code == 503
    assert response.json()['error_code'] == 'request_timeout'
    assert '시간' in response.json()['detail']
    assert 'SECRET' not in response.text and '/private' not in response.text


def test_api_does_not_blame_input_for_internal_value_error(web, monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError('SECRET internal failure')

    monkeypatch.setattr(api.auth, 'authenticate', broken)
    response = web.post('/api/auth/login', json={'login_name': 'learner', 'password': 'valid-password'})
    assert response.status_code == 503
    assert response.json()['error_code'] == 'unexpected_error'
    assert 'SECRET' not in response.text


@pytest.mark.parametrize('fault,expected', [
    ('rewrite', 'response_invalid'),
    ('storage', 'unexpected_error'),
])
def test_post_transcription_failure_preserves_transcript_without_blaming_input(pg_db, web, monkeypatch, fault, expected):
    from app.agents import conversation_graph
    from app.agents.nodes import ko_coach, persist, stt
    from app.audio import neural2
    from app.context_budget import input_budget
    from app.llm import rewrite_protection
    from app.mock_exam import worker

    source = '오늘 올릴 인스타 게싯글을 다 만들고 조금 쉬는 중이에요. 면접을 잘 봐서 기분이 좋아요.'
    creds = {'login_name': 'voice_failure', 'password': 'test-password-only'}
    assert web.post('/api/auth/register', json=creds).status_code == 201
    assert web.post('/api/auth/login', json=creds).status_code == 200
    cid = web.post('/api/conversations').json()['id']
    rid = str(uuid.uuid4())
    audio = neural2.encode((b'\x80\x30' * 40 + b'\x80\xcf' * 40) * 300)
    assert web.put(f'/api/conversations/{cid}/turns/{rid}/voice', content=audio).json()['status'] == 'queued'
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda _: (source, 'ko'))
    conversation_graph.build_conversation_graph.cache_clear()
    monkeypatch.setattr(conversation_graph, 'memory_recall_node',
                        lambda _: {'retrieved_memory': [{'text': '예전 대화입니다. ' * 400}]})
    monkeypatch.setattr(rewrite_protection, 'get_structured_llm', lambda *_a, **_kw: object())
    monkeypatch.setattr(rewrite_protection, 'invoke_with_prompt', lambda *_: rewrite_protection.SourceProtection(
        names=['인스타'], speech_repairs=[]))
    monkeypatch.setattr(ko_coach, 'get_structured_llm', lambda *_: object())

    def coach(_llm, messages, *_):
        receipt = web.get(f'/api/turns/{rid}').json()
        assert receipt['status'] == 'processing'
        assert receipt['input_text'] == source
        assert messages[-1].content == source.replace('인스타', '__TALKY_NAME_0__')
        system = messages[0].content
        assert system.index('예전 대화입니다.') < system.index('Rewrite every clause')
        assert sum(len(message.content.encode()) + 64 for message in messages) <= input_budget()
        rewrite = 'I finished my post and took a break.'
        if fault == 'storage':
            rewrite = 'I finished my __TALKY_NAME_0__ post and took a break. The interview went well, so I feel good.'
        return ko_coach.KoCoachOutput(
            reply='How did you prepare for the interview?',
            english_expression=rewrite,
            note={'translation': '게시글을 마치고 잠깐 쉬었어요. 면접이 잘돼 기분이 좋아요.', 'explanations': []},
        )

    monkeypatch.setattr(ko_coach, 'invoke_with_prompt', coach)
    if fault == 'storage':
        def broken(*_a, **_kw):
            raise ValueError('SECRET internal storage failure')
        monkeypatch.setattr(persist, 'save_turn', broken)

    job = conversation.claim_turn()
    try:
        with pytest.raises(ValueError) as caught:
            worker._process_job(job)
    finally:
        conversation_graph.build_conversation_graph.cache_clear()
    conversation.fail_turn(job, caught.value)
    failed = web.get(f'/api/turns/{rid}').json()
    assert failed['input_text'] == source
    assert failed['status'] == 'failed'
    assert failed['error_code'] == expected, repr(caught.value)
    assert 'SECRET' not in failed['error_message']
    assert '녹음을 확인' not in failed['error_message']
    assert web.get(f'/api/conversations/{cid}').json()['messages'] == []


def test_voice_receipt_exposes_body_and_accept_timings(web, monkeypatch):
    uid, cid, rid = (str(uuid.uuid4()) for _ in range(3))
    api.app.dependency_overrides[api.user_id] = lambda: uid
    monkeypatch.setattr(conversation, 'submit_turn', lambda **fields: fields)
    monkeypatch.setattr(api, 'public_turn', lambda turn: {'id': turn['request_id']})
    response = web.put(f'/api/conversations/{cid}/turns/{rid}/voice', content=b'test-audio')
    assert response.status_code == 200
    assert response.json() == {'id': rid}
    assert re.fullmatch(r'body;dur=\d+\.\d{2}, accept;dur=\d+\.\d{2}',
                        response.headers['server-timing'])


def test_cookie_flags_and_failed_login(web, monkeypatch):
    monkeypatch.setattr(api.auth, 'authenticate', lambda *_: str(uuid.uuid4()))
    response = web.post('/api/auth/login', json={'login_name': 'learner', 'password': 'long-enough-password'})
    cookie = response.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'samesite=strict' in cookie
    with TestClient(api.app, base_url='https://testserver') as secure:
        response = secure.post('/api/auth/login', json={'login_name': 'learner', 'password': 'long-enough-password'})
        assert 'secure' in response.headers['set-cookie'].lower()
    monkeypatch.setattr(api.auth, 'authenticate', lambda *_: None)
    assert web.post('/api/auth/login', json={'login_name': 'learner', 'password': 'wrong'}).status_code == 401


def test_reply_translation_requires_login_and_checks_ownership(pg_db, web, monkeypatch):
    from app import reply_translation
    from app.auth import register_user
    from app.db import repo
    uid = register_user('translate_web', 'test-only-password')
    cid = repo.create_conversation(user_id=uid)
    user, assistant = repo.save_turn(cid, uid, 'Hello.', 'How was your day?')
    path = f'/api/messages/{assistant}/translation'
    assert web.post(path).status_code == 401
    api.app.dependency_overrides[api.user_id] = lambda: uid
    class Model:
        def invoke(self, _messages):
            return reply_translation.KoreanTranslation(translation='오늘 하루는 어땠어요?')
    monkeypatch.setattr(reply_translation, 'get_structured_llm', lambda *_args, **_kwargs: Model())
    assert web.post(path).json() == {'translation': '오늘 하루는 어땠어요?'}
    assert web.get(f'/api/conversations/{cid}').json()['messages'][-1]['korean_translation'] == '오늘 하루는 어땠어요?'
    assert web.post(f'/api/messages/{user}/translation').status_code == 404
    api.app.dependency_overrides[api.user_id] = lambda: str(uuid.uuid4())
    assert web.post(path).status_code == 404


def test_api_hides_storage_paths_and_voice_scope(web, monkeypatch):
    uid, other = str(uuid.uuid4()), str(uuid.uuid4())
    api.app.dependency_overrides[api.user_id] = lambda: uid
    stored = {'id': str(uuid.uuid4()), 'conversation_id': str(uuid.uuid4()), 'status': 'processing',
              'input_text': '인식된 원문', 'result': {}, 'error_code': None,
              'input_audio_path': 'private/encrypted.fernet', 'output_audio_path': None}
    public = api.public_turn(stored)
    assert public['input_text'] == '인식된 원문'
    assert public['has_input_audio']
    assert 'private' not in str(public) and 'input_audio_path' not in public
    def owned(_rid, user):
        if user != other:
            raise ValueError('요청을 찾을 수 없습니다.')
        return stored
    monkeypatch.setattr(conversation, 'get_turn', owned)
    assert web.get(f"/api/turns/{stored['id']}/audio?kind=input").status_code == 400


def test_accounts_conversation_idempotence_and_owner_isolation(pg_db, web):
    engine, scope = pg_db
    credentials = {'login_name': 'web_learner', 'password': 'sufficient-password'}
    assert web.post('/api/auth/register', json=credentials).status_code == 201
    assert web.post('/api/auth/login', json=credentials).status_code == 200
    uid = web.get('/api/auth/me').json()['id']
    cid = web.post('/api/conversations').json()['id']
    rid = str(uuid.uuid4())
    path = f'/api/conversations/{cid}/turns/{rid}'
    receipt_path = f'/api/turns/{rid}'
    missing = web.get(receipt_path)
    assert missing.status_code == 404
    first = web.put(path, json={'text': '번역 전에 보낸 원문'}).json()
    assert first['status'] == 'queued' and first['input_text'] == '번역 전에 보낸 원문'
    assert web.get(receipt_path).json() == first
    assert web.put(path, json={'text': '번역 전에 보낸 원문'}).json()['id'] == rid
    assert web.put(path, json={'text': '다른 내용'}).status_code == 400
    assert web.get(f'/api/conversations/{cid}').json()['turns'][0]['input_text'] == '번역 전에 보낸 원문'
    assert web.post(f'/api/conversations/{cid}/report').status_code == 400
    with scope() as session:
        assert len(session.scalars(select(ConversationTurn)).all()) == 1
    web.post('/api/auth/logout')
    assert web.get(f'/api/conversations/{cid}').status_code == 401
    assert web.get(receipt_path).status_code == 401
    other = {'login_name': 'another_learner', 'password': 'sufficient-password'}
    web.post('/api/auth/register', json=other)
    web.post('/api/auth/login', json=other)
    assert web.get(f'/api/conversations/{cid}').status_code == 400
    assert web.put(path, json={'text': '가로채기'}).status_code == 400
    other_receipt = web.get(receipt_path)
    assert other_receipt.status_code == missing.status_code
    assert other_receipt.json() == missing.json()
    assert web.get(f'/api/turns/{rid}/audio').status_code == 400
    assert web.get('/api/conversations').json() == []


def test_detail_keeps_report_and_rating_in_the_same_snapshot(pg_db, web):
    engine, scope = pg_db
    uid, cid = uuid.uuid4(), uuid.uuid4()
    with scope() as session:
        session.add(User(id=uid))
        session.flush()
        session.add(Conversation(id=cid, user_id=uid))
        session.flush()
        session.add_all([Report(conversation_id=cid, summary='first'), Rating(conversation_id=cid, stars=2)])
    web.cookies.set(api.COOKIE, sign_recovery_token(f'account:{uid}', ttl_seconds=60))

    def publish_during_read(_conn, _cursor, statement, *_):
        if 'FROM conversation_turns' in statement:
            with scope() as session:
                session.execute(update(Conversation).where(Conversation.id == cid).values(ended_at=datetime.now(timezone.utc)))
                session.execute(update(Report).where(Report.conversation_id == cid).values(summary='second'))
                session.execute(update(Rating).where(Rating.conversation_id == cid).values(stars=5))

    event.listen(engine, 'after_cursor_execute', publish_during_read)
    try:
        first = web.get(f'/api/conversations/{cid}').json()
    finally:
        event.remove(engine, 'after_cursor_execute', publish_during_read)
    assert (first['ended_at'], first['report']['summary'], first['rating']['stars']) == (None, 'first', 2)
    second = web.get(f'/api/conversations/{cid}').json()
    assert second['ended_at'] and second['report']['summary'] == 'second' and second['rating']['stars'] == 5


@pytest.mark.parametrize('length', [7, 8, 24, 25])
def test_registration_enforces_password_length_on_server(pg_db, web, length):
    credentials = {'login_name': f'boundary_{length}', 'password': 'a' * length}
    response = web.post('/api/auth/register', json=credentials)
    assert response.status_code == (201 if 8 <= length <= 24 else 400)
    if response.status_code == 201:
        assert web.post('/api/auth/login', json=credentials).status_code == 200
    else:
        assert '8~24' in response.json()['detail']


def test_transcript_visible_before_translation_and_fenced_against_old_worker(pg_db):
    _engine, scope = pg_db
    from app.auth import register_user
    from app.db.repo import create_conversation
    uid = register_user('voice_learner', 'sufficient-password')
    cid = create_conversation(user_id=uid)
    rid = str(uuid.uuid4())
    conversation.submit_turn(request_id=rid, conversation_id=cid, user_id=uid, user_text='pending')
    job = conversation.claim_turn()
    conversation.record_transcript(rid, uid, job['attempt'], '번역 전에 인식된 원문')
    turn = conversation.get_turn(rid, uid)
    assert turn['input_text'] == '번역 전에 인식된 원문' and turn['result'] == {}
    with pytest.raises(ValueError, match='Stale'):
        conversation.record_transcript(rid, uid, job['attempt'] - 1, '이전 작업의 원문')
    with pytest.raises(ValueError, match='Stale'):
        conversation.record_transcript(rid, str(uuid.uuid4()), job['attempt'], '다른 사용자')
    assert conversation.get_turn(rid, uid)['input_text'] == '번역 전에 인식된 원문'


def test_exam_recovery_cannot_reuse_account_token(web):
    web.cookies.set('talky_exam', sign_recovery_token(f'account:{uuid.uuid4()}', ttl_seconds=60))
    assert web.get('/api/exam/session').status_code == 404
    assert web.post('/api/exam/recover', json={'token': sign_recovery_token(f'account:{uuid.uuid4()}', ttl_seconds=60)}).status_code == 400
    assert web.post('/api/exam/session', json={'consent': False}).status_code == 400


@pytest.mark.parametrize('entry', ['legacy', 'recover', 'start'])
def test_exam_credentials_are_scoped_and_survive_account_logout(web, monkeypatch, entry):
    from app import exam_api

    sid = str(uuid.uuid4())
    token = sign_recovery_token(sid, ttl_seconds=3600)
    monkeypatch.setattr(exam_api.repo, 'get_session', lambda key: {'id': key, 'status': 'completed'})
    if entry == 'legacy':
        web.cookies.set('talky_exam', token, domain='testserver.local', path='/')
        response = web.get('/')
        assert response.headers['referrer-policy'] == 'strict-origin'
        assert response.headers['cache-control'] == 'no-store'
    elif entry == 'recover':
        response = web.post('/api/exam/recover', json={'token': token})
        assert response.status_code == 200
    else:
        monkeypatch.setattr(exam_api, 'list_approved_sets', lambda: [SimpleNamespace(id='example', version=1)])
        monkeypatch.setattr(exam_api.repo, 'create_session', lambda **_: {'id': sid})
        response = web.post('/api/exam/session', json={'consent': True})
        assert response.status_code == 201

    web.cookies.set(api.COOKIE, 'account-session', domain='testserver.local', path='/')
    logout = web.post('/api/auth/logout')
    assert logout.request.headers['cookie'] == f'{api.COOKIE}=account-session'
    assert logout.status_code == 200
    assert not web.get('/api/auth/me').request.headers.get('cookie')
    retried = []
    monkeypatch.setattr(exam_api, 'retry_report', retried.append)
    assert web.post('/api/exam/retry-report').status_code == 200
    assert retried == [sid]
