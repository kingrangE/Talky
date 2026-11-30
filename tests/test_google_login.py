"""Exercise Google's verifier with a local signing key and a substitute certificate transport."""
from concurrent.futures import ThreadPoolExecutor
import json
import time
from types import SimpleNamespace
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from google.auth import crypt, jwt
import pytest
from sqlalchemy import func, select, update

from app import auth, google_login, pilot_pass
from app.api import app
from app.db.models import GoogleLoginChallenge, User
from app.settings import get_settings

ORIGIN = 'https://testserver'
CALLBACK = '/api/auth/google'
CLIENT = 'unit-test.apps.googleusercontent.com'


@pytest.fixture(scope='module')
def signing_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer = crypt.RSASigner.from_string(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), key_id='unit-test')
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return signer, public.decode()


@pytest.fixture
def gis(pg_db, monkeypatch, signing_key):
    signer, public = signing_key
    monkeypatch.setenv('GOOGLE_CLIENT_ID', CLIENT)
    monkeypatch.setenv('MOCK_EXAM_SIGNING_SECRET', 'synthetic-signing-secret')
    get_settings.cache_clear()
    def certs(url, **kwargs):
        assert url == 'https://www.googleapis.com/oauth2/v1/certs'
        return SimpleNamespace(status=200, data=json.dumps({'unit-test': public}).encode())
    monkeypatch.setattr(google_login, 'GoogleRequest', lambda: certs)
    def token(nonce, **changes):
        now = int(time.time())
        claims = dict(iss='https://accounts.google.com', aud=CLIENT, iat=now-30, exp=now+300,
                      sub='test-subject', email='example@example.test', email_verified=True, nonce=nonce)
        return jwt.encode(signer, {**claims, **changes}).decode()
    return token


def challenge(client):
    response = client.get(CALLBACK + '/config')
    assert response.headers['cache-control'] == 'no-store'
    assert response.json()['client_id'] == CLIENT
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    return response.json()['nonce']


def post(client, credential):
    return client.post(CALLBACK, json={'credential': credential}, headers={'Origin': ORIGIN})


def test_google_disabled(monkeypatch):
    monkeypatch.setenv('GOOGLE_CLIENT_ID', '')
    get_settings.cache_clear()
    with TestClient(app) as client:
        response = client.get(CALLBACK + '/config')
        assert response.json() == {'client_id': None, 'nonce': None}
        assert 'set-cookie' not in response.headers
        assert post(client, 'sample').status_code == 403  # HTTPS origin differs from this HTTP request.
        assert client.post(CALLBACK, json={'credential': 'sample'}).status_code == 404


def test_only_pilot_origin_enables_default(pg_db, monkeypatch):
    monkeypatch.delenv('GOOGLE_CLIENT_ID', raising=False)
    get_settings.cache_clear()
    for base in ('http://localhost', 'http://54-180-127-236.sslip.io', 'https://other.test'):
        with TestClient(app, base_url=base) as client:
            assert client.get(CALLBACK + '/config').json() == {'client_id': None, 'nonce': None}
    with TestClient(app, base_url=google_login.PILOT_ORIGIN) as client:
        enabled = client.get(CALLBACK + '/config').json()
        assert enabled['client_id'] == google_login.PILOT_CLIENT_ID and len(enabled['nonce']) == 64
        monkeypatch.setenv('GOOGLE_CLIENT_ID', '')
        get_settings.cache_clear()
        assert client.get(CALLBACK + '/config').json() == {'client_id': None, 'nonce': None}


def test_google_token_and_browser_checks(gis, pg_db, caplog):
    with TestClient(app, base_url=ORIGIN) as client, TestClient(app, base_url=ORIGIN) as stranger:
        nonce = challenge(client)
        token = gis(nonce)
        assert client.post(CALLBACK, json={'credential': token}).status_code == 403
        assert client.post(CALLBACK, headers={'origin': 'https://other.test'}, json={'credential': token}).status_code == 403
        assert post(stranger, token).status_code == 401
        for invalid in [gis('other'), gis(nonce, aud='other'), gis(nonce, iss='other'),
                        gis(nonce, iat=1, exp=2), gis(nonce, sub=''), token[:-8] + 'AAAAAAAA']:
            denied = post(client, invalid)
            assert denied.status_code == 401 and invalid not in denied.text
            assert invalid not in caplog.text
        with pg_db[1]() as db:
            assert db.scalar(select(func.count()).select_from(User)) == 0
            db.execute(update(GoogleLoginChallenge).values(expires_at=func.now()))
        assert post(client, token).status_code == 401


def test_google_account_isolation_contact_and_explicit_invite(gis, pg_db, monkeypatch, capsys):
    local_id = auth.register_user('legacy-user', 'legacy-password')
    with TestClient(app, base_url=ORIGIN) as client:
        first = post(client, gis(challenge(client)))
        assert first.status_code == 200
        uid = UUID(first.json()['id'])
        assert str(uid) != local_id and client.get('/api/auth/me').json()['id'] == str(uid)
        assert auth.authenticate('legacy-user', 'legacy-password') == local_id
        with pytest.raises(ValueError):
            auth.register_user('alternate-id', 'legacy-password', existing_user_id=str(uid))
        assert pilot_pass.status(uid)['status'] == 'none'
        monkeypatch.setattr('sys.argv', ['pilot_pass', 'issue', '--email'])
        monkeypatch.setattr(pilot_pass, 'getpass', lambda _: 'EXAMPLE@example.test')
        pilot_pass.main()
        output = capsys.readouterr().out
        assert 'example.test' not in output and json.loads(output)['remaining'] == 3
        assert pilot_pass.manage('issue', email='example@example.test')['expires_at'] == pilot_pass.status(uid)['expires_at']
        assert post(client, gis(challenge(client), sub='different')).json()['id'] != str(uid)
        with pytest.raises(ValueError):
            pilot_pass.manage('issue', email='example@example.test')
        assert post(client, gis(challenge(client), sub='different', email_verified=False)).status_code == 200
        assert post(client, gis(challenge(client), email='changed@example.test')).json()['id'] == str(uid)
        with pytest.raises(ValueError):
            pilot_pass.manage('issue', email='example@example.test')
        with pg_db[1]() as db:
            assert db.get(User, uid).google_email == 'changed@example.test'
            assert db.scalar(select(User).where(User.google_sub == 'different')).google_email is None


def test_google_concurrent_subject_and_once_only_nonce(gis, pg_db):
    with TestClient(app, base_url=ORIGIN) as a, TestClient(app, base_url=ORIGIN) as b:
        inputs = [(client, gis(challenge(client))) for client in (a, b)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda pair: post(*pair), inputs))
        assert all(r.status_code == 200 for r in replies)
        assert replies[0].json() == replies[1].json()
        token = gis(challenge(a))
        # Two independent clients present the same previously issued browser challenge concurrently.
        b.cookies.clear()
        b.cookies.update(a.cookies)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replay = list(pool.map(lambda client: post(client, token), [a, b]))
        assert sorted(r.status_code for r in replay) == [200, 401]
        with pg_db[1]() as db:
            assert db.scalar(select(func.count()).select_from(User)) == 1
