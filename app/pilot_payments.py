"""Test-only one-time Toss card payments for a single seven-day pilot pass."""
import base64
from http.client import HTTPSConnection, HTTPException as TransportError
import json
from urllib.parse import quote
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy import func, select

from app import pilot_pass
from app.api import user_id
from app.db.models import PilotPass, PilotPayment
from app.db.postgres import session_scope
from app.learning import lock_account
from app.settings import get_settings

router = APIRouter(prefix='/api/payments/test')
AMOUNT = 4900
ORDER_NAME = '7일 말하기 연습 이용권 (테스트)'
OPEN = ('pending', 'confirming', 'refunding')


def client_key():
    cfg = get_settings()
    if cfg.TOSS_TEST_CLIENT_KEY.startswith('test_ck_') and cfg.TOSS_TEST_SECRET_KEY.startswith('test_sk_'):
        return cfg.TOSS_TEST_CLIENT_KEY
    return None


def require_keys():
    if not client_key():
        raise HTTPException(503, '테스트 결제 키가 설정되지 않았어요.')


def receipt(order):
    return {'orderId': str(order.id), 'amount': order.amount, 'status': order.status}


def owned(session, uid, oid):
    row = session.get(PilotPayment, oid)
    if row is None or row.user_id != UUID(uid):
        raise HTTPException(404, '주문을 찾을 수 없어요.')
    return row


def ensure_available(session, uid):
    state = pilot_pass.describe(session, pilot_pass.latest(session, uid), session.scalar(select(func.clock_timestamp())))
    if state['status'] == 'active':
        raise HTTPException(409, '이미 사용할 수 있는 이용권이 있어요.')


@router.get('')
def info(uid: str = Depends(user_id)):
    with session_scope() as session:
        row = session.scalar(select(PilotPayment).where(PilotPayment.user_id == UUID(uid))
                             .order_by(PilotPayment.created_at.desc(), PilotPayment.id.desc()).limit(1))
        key = client_key()
        return {'enabled': bool(key), 'clientKey': key, 'amount': AMOUNT, 'orderName': ORDER_NAME,
                'latest': receipt(row) if row else None}


@router.put('/orders/{request_id}')
def create(request_id: UUID, uid: str = Depends(user_id)):
    require_keys()
    # Bind the client retry key to this buyer before using it as the merchant's order ID.
    oid = uuid5(UUID(uid), 'toss-test:' + str(request_id))
    with session_scope() as session:
        lock_account(session, uid)
        if session.get(PilotPayment, oid):
            return receipt(owned(session, uid, oid))
        existing = session.scalar(select(PilotPayment).where(PilotPayment.user_id == UUID(uid),
                                                             PilotPayment.status.in_(OPEN)).limit(1))
        if existing:
            return receipt(existing)
        ensure_available(session, UUID(uid))
        order = PilotPayment(id=oid, user_id=UUID(uid), amount=AMOUNT, status='pending')
        session.add(order)
        return receipt(order)


class Approval(BaseModel):
    paymentKey: str = Field(min_length=1, max_length=200)
    amount: StrictInt


def unavailable():
    return HTTPException(503, '결제 상태 확인이 필요해요. 같은 주문으로 다시 확인해 주세요.')


def gateway(method, path, *, payload=None, idem=None):
    require_keys()
    token = base64.b64encode((get_settings().TOSS_TEST_SECRET_KEY + ':').encode()).decode()
    headers = {'Authorization': 'Basic ' + token, 'Content-Type': 'application/json'}
    if idem:
        headers['Idempotency-Key'] = idem
    connection = HTTPSConnection('api.tosspayments.com', timeout=30)
    try:
        connection.request(method, '/v1/payments/' + path, body=json.dumps(payload).encode() if payload else None,
                           headers=headers)
        response = connection.getresponse()
        result = json.loads(response.read())
        if not isinstance(result, dict):
            raise unavailable()
        return response.status, result
    except (OSError, ValueError, TransportError):
        raise unavailable() from None
    finally:
        connection.close()


def apply_result(oid, uid, key, data):
    with session_scope() as session:
        lock_account(session, uid)
        order = owned(session, uid, oid)
        if (order.payment_key != key or data.get('paymentKey') != key or data.get('orderId') != str(oid)
                or data.get('currency') != 'KRW' or data.get('totalAmount') != order.amount):
            raise unavailable()
        remote = data.get('status')
        if remote == 'DONE' and data.get('balanceAmount') == order.amount and order.status == 'confirming':
            grant = pilot_pass.issue(session, UUID(uid), session.scalar(select(func.clock_timestamp())))
            order.grant_id = grant.id
            order.status = 'paid'
        elif remote == 'CANCELED' and data.get('balanceAmount') == 0:
            if order.grant_id is not None:
                grant = session.get(PilotPass, order.grant_id)
                if grant.revoked_at is None:
                    grant.revoked_at = session.scalar(select(func.clock_timestamp()))
            order.status = 'refunded'
        elif remote in ('EXPIRED', 'ABORTED') and order.status == 'confirming':
            order.status = 'failed'
        return receipt(order)


def execute(oid, uid, key, operation, amount):
    if operation == 'confirming':
        path = 'confirm'
        payload = {'paymentKey': key, 'orderId': str(oid), 'amount': amount}
    else:
        path = quote(key, safe='') + '/cancel'
        payload = {'cancelReason': '테스트 이용권 전액 환불'}
    code, data = gateway('POST', path, payload=payload, idem=f'{operation}-{oid}')
    if code == 200:
        return apply_result(oid, uid, key, data)
    # The first approval/cancellation may already have succeeded before a retry.
    lookup_code, remote = gateway('GET', 'orders/' + str(oid))
    if lookup_code == 200:
        result = apply_result(oid, uid, key, remote)
        if result['status'] not in ('confirming', 'refunding'):
            return result
    # Only a definitive rejection plus an authoritative absent/unfinished payment ends approval.
    rejected = code in (400, 403, 404) and data.get('code') in {
        'NOT_FOUND_PAYMENT', 'REJECT_CARD_COMPANY', 'INVALID_CARD_EXPIRATION',
        'EXPIRED_PAYMENT', 'INVALID_STOPPED_CARD', 'REJECT_ACCOUNT_PAYMENT', 'INVALID_REQUEST'}
    absent = lookup_code == 404 and remote.get('code') == 'NOT_FOUND_PAYMENT'
    unfinished = lookup_code == 200 and remote.get('status') in ('READY', 'IN_PROGRESS')
    if operation == 'confirming' and rejected and (absent or unfinished):
        with session_scope() as session:
            lock_account(session, uid)
            order = owned(session, uid, oid)
            if order.status == 'confirming':
                order.status = 'failed'
            return receipt(order)
    raise unavailable()


@router.post('/orders/{oid}/confirm')
def confirm(oid: UUID, body: Approval, uid: str = Depends(user_id)):
    require_keys()
    with session_scope() as session:
        lock_account(session, uid)
        order = owned(session, uid, oid)
        if body.amount != order.amount or (order.payment_key is not None and body.paymentKey != order.payment_key):
            raise HTTPException(409, '주문 정보가 일치하지 않아요.')
        if order.status == 'pending':
            ensure_available(session, UUID(uid))
            order.status, order.payment_key = 'confirming', body.paymentKey
        elif order.status != 'confirming':
            return receipt(order)
        amount = order.amount
    return execute(oid, uid, body.paymentKey, 'confirming', amount)


def abandon(oid, uid, status):
    with session_scope() as session:
        lock_account(session, uid)
        order = owned(session, uid, oid)
        if order.status == 'pending':
            order.status = status
        return receipt(order)


@router.post('/orders/{oid}/cancel')
def cancel(oid: UUID, uid: str = Depends(user_id)):
    return abandon(oid, uid, 'canceled')


@router.post('/orders/{oid}/fail')
def fail(oid: UUID, uid: str = Depends(user_id)):
    return abandon(oid, uid, 'failed')


@router.post('/orders/{oid}/refund')
def refund(oid: UUID, uid: str = Depends(user_id)):
    require_keys()
    with session_scope() as session:
        lock_account(session, uid)
        order = owned(session, uid, oid)
        if order.status == 'refunded':
            return receipt(order)
        if order.status not in ('paid', 'refunding'):
            raise HTTPException(409, '승인한 주문만 환불할 수 있어요.')
        order.status = 'refunding'
        key, amount = order.payment_key, order.amount
    return execute(oid, uid, key, 'refunding', amount)


@router.post('/orders/{oid}/sync')
def sync(oid: UUID, uid: str = Depends(user_id)):
    with session_scope() as session:
        order = owned(session, uid, oid)
        state, key, amount = order.status, order.payment_key, order.amount
        if state not in ('paid', 'confirming', 'refunding'):
            return receipt(order)
    # After an ambiguous network failure consult the order before repeating the original POST.
    code, remote = gateway('GET', 'orders/' + str(oid))
    if code == 200:
        result = apply_result(oid, uid, key, remote)
        if result['status'] != state or state == 'paid':
            return result
    elif not (state == 'confirming' and code == 404 and remote.get('code') == 'NOT_FOUND_PAYMENT'):
        raise unavailable()
    return execute(oid, uid, key, state, amount)
