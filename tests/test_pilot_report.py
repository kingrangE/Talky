import json
import sys
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from app.db.models import Conversation, LearningAttempt, LearningTurn, Message, PilotPass, PilotPayment, User
from app.pilot_pass import main
from app.pilot_report import report

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
START = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)


def test_first_seven_days_by_source_and_maturity(pg_db, monkeypatch, capsys):
    _, scope = pg_db
    with scope() as session:
        def grant(at=START, uid=None, paid=False, revoked=None):
            if uid is None:
                user = User(login_name=str(uuid4()))
                session.add(user)
                session.flush()
                uid = user.id
            p = PilotPass(user_id=uid, issued_at=at, expires_at=at + 7*DAY, revoked_at=revoked)
            session.add(p)
            session.flush()
            if paid:
                session.add(PilotPayment(id=uuid4(), user_id=uid, grant_id=p.id, amount=4900, status='refunded',
                                         payment_key='never-display-payment-key'))
            return p

        def practice(p, at, *, achieved=True, turns=(), messages=()):
            a = LearningAttempt(request_id=uuid4(), lesson='opinion-reason', definition={}, user_id=p.user_id,
                                pilot_pass_id=p.id, created_at=at, completed_at=at + HOUR if achieved else None)
            session.add(a)
            session.flush()
            for submitted in turns:
                session.add(LearningTurn(user_id=p.user_id, attempt_id=a.id, request_id=uuid4(), digest='fixture',
                                         transcript='never display the learner answer', status='evaluated',
                                         created_at=submitted, expires_at=submitted + HOUR, hint_count=0))
            if messages:
                chat = Conversation(user_id=p.user_id)
                session.add(chat)
                session.flush()
                a.transfer_conversation_id = chat.id
                for role, when in messages:
                    session.add(Message(conversation_id=chat.id, role=role, content='never display this', created_at=when))
            return a

        first = grant()
        practice(first, START, messages=[('assistant', START + HOUR), ('user', START + 2*HOUR)])
        # 00:01 KST is a new day although it is the same UTC day.
        practice(first, START + 3*HOUR, achieved=False, turns=[START + 3*HOUR + timedelta(minutes=1)]*2)

        same_day = grant()
        practice(same_day, START, messages=[('assistant', START + HOUR)])
        practice(same_day, START + HOUR, turns=[START + HOUR])
        practice(same_day, START + DAY, achieved=False)  # opening a lesson does not count
        practice(grant(START + 3*DAY, same_day.user_id), START + 3*DAY, messages=[('user', START + 4*DAY)])

        revoked = grant(revoked=START + DAY)
        practice(revoked, START, messages=[('user', START + DAY)])
        practice(revoked, START + DAY, turns=[START + DAY])

        no_success = grant()
        practice(no_success, START, achieved=False, turns=[START, START + DAY])
        free = practice(no_success, START, messages=[('user', START + 2*HOUR)])
        free.pilot_pass_id = None
        practice(grant(START + 3*DAY), START + 3*DAY)  # not mature
        previous = grant(START - 10*DAY)
        grant(START, previous.user_id)  # renewal of a pre-period account
        grant(START + 11*DAY)  # future
        payment = grant(START, first.user_id, paid=True)
        practice(payment, START, messages=[('user', START + 7*DAY)])
        practice(payment, START + 7*DAY, turns=[START + 7*DAY])
        grant(START + 4*DAY, paid=True)
    result = report(date(2026, 1, 1), date(2026, 1, 12), START + 7*DAY)
    monkeypatch.setattr(sys, 'argv', ['pilot_pass', 'report', '--from', '2026-01-01', '--until', '2026-01-12',
                                      '--as-of', (START + 7*DAY).isoformat()])
    main()
    output = capsys.readouterr().out
    assert json.loads(output) == result
    assert 'never' not in output
    assert result['denominator'] == 'mature_accounts'
    operator, payment = result['groups']
    assert operator == dict(source='operator', issued_accounts=5, mature_accounts=4, still_observing_accounts=1,
                            first_lesson_achieved=3, next_day_practiced=1, transferred_chat_replied=1,
                            percent_of_mature=dict(first_lesson_achieved=75, next_day_practiced=25, transferred_chat_replied=25))
    assert payment == dict(source='test_payment', issued_accounts=2, mature_accounts=1, still_observing_accounts=1,
                           first_lesson_achieved=1, next_day_practiced=0, transferred_chat_replied=0,
                           percent_of_mature=dict(first_lesson_achieved=100, next_day_practiced=0, transferred_chat_replied=0))
    early = report(date(2026, 1, 1), date(2026, 1, 2), START + 7*DAY - HOUR)
    for row in early['groups']:
        assert row['mature_accounts'] == 0 and row['percent_of_mature']['first_lesson_achieved'] is None
