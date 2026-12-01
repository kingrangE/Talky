from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.api import app
from app import pilot_pass, pilot_payments as payments
from app.db.models import PilotPass, PilotPayment
from app.settings import get_settings

API = '/api/payments/test'


@pytest.fixture
def accounts(pg_db, monkeypatch):
    monkeypatch.setenv('TOSS_TEST_CLIENT_KEY', 'test_ck_fixture')
    monkeypatch.setenv('TOSS_TEST_SECRET_KEY', 'test_sk_fixture')
    monkeypatch.setenv('MOCK_EXAM_SIGNING_SECRET', 'isolated-payments-fixture')
    get_settings.cache_clear()
    with TestClient(app) as owner, TestClient(app) as other:
        for index, client in enumerate((owner, other)):
            credentials = {'login_name': f'test-buyer-{index}', 'password': 'payment-fixture-password'}
            assert client.post('/api/auth/register', json=credentials).status_code == 201
            assert client.post('/api/auth/login', json=credentials).status_code == 200
        yield owner, other, UUID(owner.get('/api/auth/me').json()['id']), pg_db[1]


def seed_order(accounts):
    _, _, uid, scope = accounts
    oid = uuid4()
    with scope() as session:
        session.add(PilotPayment(id=oid, user_id=uid, amount=4900, status='pending'))
    return oid


def test_closed_without_test_keys(accounts, monkeypatch):
    owner, _, uid, _ = accounts
    for key in ('', 'live_sk_fake'):
        monkeypatch.setenv('TOSS_TEST_SECRET_KEY', key)
        get_settings.cache_clear()
        assert owner.get(API).json()['enabled'] is False
        assert owner.get(API).json()['clientKey'] is None
        assert owner.put(f'{API}/orders/{uuid4()}').status_code == 503
    monkeypatch.setenv('TOSS_TEST_SECRET_KEY', 'test_sk_fixture')
    get_settings.cache_clear()
    assert owner.get(API).json()['clientKey'] is None
    assert owner.put(f'{API}/orders/{uuid4()}').status_code == 503
    assert pilot_pass.manage('issue', uid)['remaining'] == 3


@pytest.mark.parametrize('event,status', [('cancel', 'canceled'), ('fail', 'failed')])
def test_abandon_requires_ownership_and_cannot_grant(accounts, event, status, monkeypatch):
    owner, other, uid, _ = accounts
    monkeypatch.setattr(payments, 'gateway', lambda *args, **kwargs: pytest.fail('unexpected gateway request'))
    assert owner.put(f'{API}/orders/{uuid4()}').status_code == 503
    oid = seed_order(accounts)
    url = f'{API}/orders/{oid}'
    assert other.post(url + '/' + event).status_code == 404
    with TestClient(app) as guest:
        assert guest.get(API).status_code == 401
        assert guest.post(url + '/' + event).status_code == 401
    assert owner.post(url + '/confirm', json={'paymentKey':'test-payment','amount':1}).status_code == 409
    assert owner.post(url + '/' + event).json()['status'] == status
    assert owner.post(url + '/confirm', json={'paymentKey':'test-payment','amount':4900}).json()['status'] == status
    assert pilot_pass.status(uid)['status'] == 'none'


def test_confirm_retry_concurrency_and_refund_only_its_pass(accounts, monkeypatch):
    owner, other, uid, scope = accounts
    oid = seed_order(accounts)
    url = f'{API}/orders/{oid}'
    proof = {'paymentKey': 'synthetic-payment', 'amount': 4900}
    remote = {'orderId': str(oid), 'paymentKey': proof['paymentKey'], 'totalAmount':4900,
              'balanceAmount':4900, 'currency':'KRW', 'status':'DONE'}
    requests = []
    def gateway(method, path, *, payload=None, idem=None):
        requests.append((method, path, idem))
        if path == 'confirm':
            assert payload == {**proof, 'orderId':str(oid)}
            if len(requests) == 1:
                raise payments.unavailable()  # the response was lost after provider approval
        elif path.endswith('/cancel'):
            remote.update(status='CANCELED', balanceAmount=0)
        return 200, dict(remote)
    monkeypatch.setattr(payments, 'gateway', gateway)
    assert other.post(url + '/confirm', json=proof).status_code == 404
    assert owner.post(url + '/confirm', json=proof).status_code == 503
    assert owner.get(API).json()['latest']['status'] == 'confirming'
    with pytest.raises(ValueError):
        pilot_pass.manage('issue', uid)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: owner.post(url + '/sync'), range(4)))
    assert all(r.json()['status'] == 'paid' for r in results)
    assert all(k == 'confirming-' + str(oid) for _,path,k in requests if path == 'confirm')
    assert owner.post(url + '/confirm', json=proof).json()['status'] == 'paid'
    assert owner.post(url + '/fail').json()['status'] == 'paid'
    assert owner.put(f'{API}/orders/{uuid4()}').status_code == 503
    assert pilot_pass.status(uid)['remaining'] == 3
    with scope() as session:
        assert session.scalar(select(func.count()).select_from(PilotPass)) == 1
        first = pilot_pass.latest(session, uid)
        assert (first.expires_at - first.issued_at).days == 7
    assert other.post(url + '/refund').status_code == 404
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: owner.post(url + '/refund'), range(4)))
    assert all(r.json()['status'] == 'refunded' for r in results)
    assert pilot_pass.status(uid)['status'] == 'revoked'
    pilot_pass.manage('issue', uid)
    assert owner.post(url + '/refund').json()['status'] == 'refunded'
    assert pilot_pass.status(uid)['status'] == 'active'
    assert all(k == 'refunding-' + str(oid) for _,path,k in requests if path.endswith('/cancel'))


def test_invalid_provider_proof_and_definitive_failure(accounts, monkeypatch):
    owner, _, uid, _ = accounts
    oid = seed_order(accounts)
    url = f'{API}/orders/{oid}'
    proof = {'paymentKey':'synthetic-key', 'amount':4900}
    monkeypatch.setattr(payments, 'gateway', lambda *a, **kw: (200, {'status':'DONE','orderId':str(oid)}))
    assert owner.post(url + '/confirm', json=proof).status_code == 503
    assert pilot_pass.status(uid)['status'] == 'none'
    monkeypatch.setattr(payments, 'gateway', lambda *a, **kw: (404, {'code':'NOT_FOUND_PAYMENT'}))
    assert owner.post(url + '/sync').json()['status'] == 'failed'
    assert pilot_pass.status(uid)['status'] == 'none'
    pilot_pass.manage('issue', uid)
    assert owner.put(f'{API}/orders/{uuid4()}').status_code == 503


def test_transport_targets_only_toss_with_basic_auth_and_operation_key(monkeypatch):
    import base64
    import json
    from types import SimpleNamespace

    monkeypatch.setenv('TOSS_TEST_CLIENT_KEY', 'test_ck_fixture')
    monkeypatch.setenv('TOSS_TEST_SECRET_KEY', 'test_sk_fixture')
    get_settings.cache_clear()
    sent = {}
    class Connection:
        def __init__(self, host, timeout):
            assert host == 'api.tosspayments.com' and timeout > 0

        def request(self, method, path, body, headers):
            sent.update(method=method, path=path, body=json.loads(body), headers=headers)

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda: b'{"ok":true}')

        def close(self):
            sent['closed'] = True

    monkeypatch.setattr(payments, 'HTTPSConnection', Connection)
    assert payments.gateway('POST', 'confirm', payload={'amount':4900}, idem='order-token') == (200, {'ok':True})
    assert sent['path'] == '/v1/payments/confirm' and sent['method'] == 'POST' and sent['closed']
    assert sent['body'] == {'amount':4900}
    assert sent['headers']['Idempotency-Key'] == 'order-token'
    assert sent['headers']['Authorization'] == 'Basic ' + base64.b64encode(b'test_sk_fixture:').decode()


def test_sync_provider_refund_preserves_later_manual_grant(accounts, monkeypatch):
    owner, _, uid, _ = accounts
    oid = seed_order(accounts)
    key = 'synthetic-key'
    url = f'{API}/orders/{oid}'
    remote = dict(orderId=str(oid), paymentKey=key, currency='KRW', totalAmount=4900, balanceAmount=4900, status='DONE')
    monkeypatch.setattr(payments, 'gateway', lambda *a, **kw: (200, dict(remote)))
    assert owner.post(url + '/confirm', json={'paymentKey':key, 'amount':4900}).json()['status'] == 'paid'
    pilot_pass.manage('revoke', uid)
    manual = pilot_pass.manage('issue', uid)
    remote.update(status='CANCELED', balanceAmount=0)
    assert owner.post(url + '/sync').json()['status'] == 'refunded'
    assert pilot_pass.status(uid) == manual
