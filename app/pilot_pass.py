"""Manage a pilot locally with python -m app.pilot_pass {issue,revoke,status} USER_UUID."""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
from getpass import getpass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select

from app.db.models import LearningAttempt, LearningTurn, PilotPass, PilotPayment, User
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


def review_answers(session, uid, grant_id, *, through=None):
    # Read the retained learner answer, including a missing transcript after cleanup.
    answer = select(LearningTurn.transcript).where(
        LearningTurn.user_id == uid, LearningTurn.attempt_id == LearningAttempt.id,
        LearningTurn.followup.is_(False), LearningTurn.status == 'evaluated',
        LearningTurn.result['outcome'].astext == 'achieved',
    ).order_by(LearningTurn.created_at.desc(), LearningTurn.id.desc()).limit(1).scalar_subquery()
    rounds = session.execute(select(LearningAttempt.id, answer).where(
        LearningAttempt.user_id == uid, LearningAttempt.pilot_pass_id == grant_id,
        LearningAttempt.completed_at.is_not(None),
    ).order_by(LearningAttempt.completed_at, LearningAttempt.id))
    answers = []
    for number, (attempt_id, transcript) in enumerate(rounds, 1):
        answers.append({'round': number, 'answer': transcript})
        if attempt_id == through:
            break
    return answers[-2:]


def status(uid):
    with session_scope() as session:
        grant = latest(session, uid)
        summary = describe(session, grant, session.scalar(select(func.clock_timestamp())))
        answers = review_answers(session, uid, grant.id) if grant else []
        if answers:
            summary['review_answers'] = answers
        return summary


def require_active(session, grant):
    if describe(session, grant, session.scalar(select(func.clock_timestamp())))['status'] != 'active':
        raise HTTPException(409, '사용 가능한 파일럿 이용권이 없어요.')


def issue(session, uid, clock):
    grant = PilotPass(user_id=uid, issued_at=clock, expires_at=clock + timedelta(days=7))
    session.add(grant)
    session.flush()
    return grant


def manage(action, uid=None, *, email=None):
    from app.learning import lock_account

    with session_scope() as session:
        if email is not None:
            if action != 'issue' or uid is not None or not email.strip():
                raise ValueError('초대를 발급할 이메일을 입력해 주세요.')
            # Lock matching contacts against changes until issuance completes.
            matches = session.scalars(select(User.id).where(
                User.google_sub.is_not(None), func.lower(User.google_email) == func.lower(email.strip())
            ).limit(2).with_for_update(key_share=True)).all()
            if len(matches) != 1:
                raise ValueError('검증된 이메일로 계정 하나를 확인할 수 없어요. 가입 여부를 확인해 주세요.')
            uid = matches[0]
        lock_account(session, uid)
        user = session.get(User, uid)
        if not user or not (user.login_name or user.google_sub):
            raise ValueError('등록한 사용자 계정을 찾을 수 없어요.')
        grant = latest(session, uid)
        clock = session.scalar(select(func.clock_timestamp()))
        if action == 'issue' and (not grant or grant.revoked_at or grant.expires_at <= clock):
            if session.scalar(select(PilotPayment.id).where(
                    PilotPayment.user_id == uid, PilotPayment.status == 'confirming').limit(1)):
                raise ValueError('승인 처리 중인 주문을 먼저 확인해 주세요.')
            grant = issue(session, uid, clock)
        elif action == 'revoke' and grant and not grant.revoked_at:
            grant.revoked_at = clock
        return describe(session, grant, clock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    target = actions.add_parser('issue').add_mutually_exclusive_group(required=True)
    target.add_argument('user_id', type=UUID, nargs='?')
    target.add_argument('--email', action='store_true', help='Prompt privately for the verified Google email')
    for name in ('revoke', 'status'):
        actions.add_parser(name).add_argument('user_id', type=UUID)
    summary = actions.add_parser('report', help='Aggregate seven-day pilot outcomes by first issuance source')
    summary.add_argument('--from', dest='start', type=date.fromisoformat, required=True, help='First issue date, inclusive (KST)')
    summary.add_argument('--until', type=date.fromisoformat, required=True, help='First issue date, exclusive (KST)')
    summary.add_argument('--as-of', type=datetime.fromisoformat, help='Observation cutoff with UTC offset (default: now)')
    args = parser.parse_args()
    try:
        if args.action == 'report':
            from app.pilot_report import report

            receipt = report(args.start, args.until, args.as_of)
        elif args.action == 'issue' and args.email:
            receipt = manage('issue', email=getpass('Verified Google email: '))
        else:
            receipt = manage(args.action, args.user_id)
    except ValueError as error:
        parser.exit(1, str(error) + '\n')
    print(json.dumps(receipt, default=str))


if __name__ == '__main__':
    main()
