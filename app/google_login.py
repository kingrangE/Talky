"""Browser-bound Google Identity Services callback and account lookup."""
from datetime import timedelta
from functools import partial
from hashlib import sha256
import hmac
import re
import secrets

from fastapi import HTTPException, Request, Response
from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert

from app.db.models import GoogleLoginChallenge, User
from app.db.postgres import session_scope
from app.settings import get_settings

TTL = 300
PILOT_ORIGIN = 'https://54-180-127-236.sslip.io'
PILOT_CLIENT_ID = '308654538488-oplm6f4qooge8jqvkgdn4utvnpea2vsn.apps.googleusercontent.com'


def client_id(request):
    settings = get_settings()
    if 'GOOGLE_CLIENT_ID' in settings.model_fields_set:
        return settings.GOOGLE_CLIENT_ID.strip()
    return PILOT_CLIENT_ID if str(request.base_url).rstrip('/') == PILOT_ORIGIN else ''


def cookie_name(request):
    return '__Host-talky_google' if request.url.scheme == 'https' else 'talky_google'


def config(request: Request, response: Response):
    client = client_id(request)
    if not client:
        return {'client_id': None, 'nonce': None}
    secret = secrets.token_urlsafe(32)
    nonce = sha256(secret.encode()).hexdigest()
    with session_scope() as session:
        session.execute(delete(GoogleLoginChallenge).where(GoogleLoginChallenge.expires_at <= func.now()))
        session.add(GoogleLoginChallenge(nonce=nonce, expires_at=func.now() + timedelta(seconds=TTL)))
    response.set_cookie(cookie_name(request), secret, max_age=TTL, httponly=True,
                        secure=request.url.scheme == 'https', samesite='strict')
    return {'client_id': client, 'nonce': nonce}


def authenticate(request: Request, credential: str):
    client = client_id(request)
    if not client:
        raise HTTPException(404, 'Google 로그인이 설정되지 않았어요.')
    if request.headers.get('origin') != f'{request.url.scheme}://{request.headers["host"]}':
        raise HTTPException(403, '같은 사이트에서 다시 로그인해 주세요.')
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'JSON으로 요청해 주세요.')
    invalid = HTTPException(401, 'Google 로그인을 다시 시작해 주세요.')
    secret = request.cookies.get(cookie_name(request), '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', secret):
        raise invalid
    nonce = sha256(secret.encode()).hexdigest()
    try:
        claims = id_token.verify_oauth2_token(credential, partial(GoogleRequest(), timeout=5), audience=client)
    except TransportError:
        raise HTTPException(503, 'Google 인증 서버에 연결할 수 없어요.') from None
    except (ValueError, KeyError, TypeError, GoogleAuthError):
        raise invalid from None
    subject = claims.get('sub')
    token_nonce = claims.get('nonce')
    if (not isinstance(subject, str) or not re.fullmatch(r'[!-~]{1,255}', subject)
            or not isinstance(token_nonce, str) or not token_nonce.isascii()
            or not hmac.compare_digest(token_nonce, nonce)):
        raise invalid
    email = claims.get('email')
    if (claims.get('email_verified') is not True or not isinstance(email, str) or len(email) > 254
            or not re.fullmatch(r'[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+', email)):
        email = None
    with session_scope() as session:
        consumed = session.scalar(delete(GoogleLoginChallenge).where(
            GoogleLoginChallenge.nonce == nonce, GoogleLoginChallenge.expires_at > func.clock_timestamp()
        ).returning(GoogleLoginChallenge.nonce))
        if consumed is None:
            raise invalid
        account = insert(User).values(google_sub=subject, google_email=email, display_name='Google 사용자')
        account = account.on_conflict_do_update(index_elements=[User.google_sub],
                                                set_={'google_email': account.excluded.google_email})
        return str(session.scalar(account.returning(User.id)))
