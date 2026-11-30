"""Manage a pilot locally with python -m app.pilot_pass {issue,revoke,status} USER_UUID."""
import argparse
from datetime import timedelta, timezone
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select

from app.db.models import LearningAttempt, PilotPass, User
from app.db.postgres import session_scope


def latest(session, uid):
    return session.scalar(select(PilotPass).where(PilotPass.user_id == uid)
                          .order_by(PilotPass.issued_at.desc(), PilotPass.id.desc()).limit(1))


def describe(session, grant, clock):
    remaining = 0
    if grant is None:
        status = 'none'
    elif grant.revoked_at is not None:
        status = 'revoked'
    elif grant.expires_at <= clock:
        status = 'expired'
    else:
        used = session.scalar(select(func.count()).select_from(LearningAttempt).where(
            LearningAttempt.pilot_pass_id == grant.id, LearningAttempt.completed_at.is_not(None)))
        remaining = 3 - used
        status = 'active' if remaining > 0 else 'exhausted'
    return {'status': status, 'expires_at': grant.expires_at.astimezone(timezone.utc) if grant else None, 'remaining': remaining}


def status(uid):
    with session_scope() as session:
        return describe(session, latest(session, uid), session.scalar(select(func.clock_timestamp())))


def require_active(session, grant):
    if describe(session, grant, session.scalar(select(func.clock_timestamp())))['status'] != 'active':
        raise HTTPException(409, '사용 가능한 파일럿 이용권이 없어요.')


def manage(action, uid):
    from app.learning import lock_account

    with session_scope() as session:
        lock_account(session, uid)
        user = session.get(User, uid)
        if not user or not user.login_name:
            raise ValueError('등록한 사용자 계정을 찾을 수 없어요.')
        grant = latest(session, uid)
        clock = session.scalar(select(func.clock_timestamp()))
        if action == 'issue' and (not grant or grant.revoked_at or grant.expires_at <= clock):
            grant = PilotPass(user_id=uid, issued_at=clock, expires_at=clock + timedelta(days=7))
            session.add(grant)
            session.flush()
        elif action == 'revoke' and grant and not grant.revoked_at:
            grant.revoked_at = clock
        return describe(session, grant, clock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('issue', 'revoke', 'status'))
    parser.add_argument('user_id', type=UUID)
    args = parser.parse_args()
    try:
        receipt = manage(args.action, args.user_id)
    except ValueError as error:
        parser.exit(1, str(error) + '\n')
    print(json.dumps(receipt, default=str))


if __name__ == '__main__':
    main()
