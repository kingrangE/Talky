"""Account-level outcomes from retained pilot records. No transcripts or identifiers leave PostgreSQL."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.postgres import session_scope


SEOUL = ZoneInfo('Asia/Seoul')
QUERY = text("""
WITH grants AS (
    SELECT p.*, CASE WHEN pay.id IS NULL THEN 'operator' ELSE 'test_payment' END AS source
    FROM pilot_passes p LEFT JOIN pilot_payments pay ON pay.grant_id = p.id
    WHERE p.issued_at < :until AND p.issued_at <= :as_of
), first_grants AS (
    SELECT DISTINCT ON (user_id, source) *
    FROM grants ORDER BY user_id, source, issued_at, id
), cohort AS (
    SELECT *, issued_at + interval '168 hours' <= :as_of AS mature,
           least(issued_at + interval '168 hours', expires_at, revoked_at) AS cutoff
    FROM first_grants WHERE issued_at >= :since
), completed AS (
    SELECT a.id, a.pilot_pass_id, a.completed_at, a.transfer_conversation_id
    FROM cohort c JOIN learning_attempts a ON a.pilot_pass_id = c.id AND a.user_id = c.user_id
    WHERE c.mature AND a.created_at >= c.issued_at AND a.completed_at >= a.created_at
          AND a.completed_at < c.cutoff
), first_success AS (
    SELECT DISTINCT ON (pilot_pass_id) pilot_pass_id, id, completed_at
    FROM completed ORDER BY pilot_pass_id, completed_at, id
), outcomes AS (
    SELECT c.source, c.mature, f.id IS NOT NULL AS achieved,
           EXISTS (
               SELECT 1 FROM learning_attempts a JOIN learning_turns t ON t.attempt_id = a.id
               WHERE a.pilot_pass_id = c.id AND a.user_id = c.user_id AND t.user_id = c.user_id
                   AND a.id <> f.id AND a.created_at >= f.completed_at AND NOT t.followup
                   AND t.created_at >= a.created_at AND t.created_at < c.cutoff
                   AND (t.created_at AT TIME ZONE 'Asia/Seoul')::date >
                       (f.completed_at AT TIME ZONE 'Asia/Seoul')::date
           ) AS returned,
           EXISTS (
               SELECT 1 FROM completed a JOIN conversations v
                   ON v.id = a.transfer_conversation_id AND v.user_id = c.user_id
               JOIN messages m ON m.conversation_id = v.id AND m.role = 'user'
               WHERE a.pilot_pass_id = c.id AND m.created_at >= a.completed_at AND m.created_at < c.cutoff
           ) AS replied
    FROM cohort c LEFT JOIN first_success f ON f.pilot_pass_id = c.id
)
SELECT s.source, count(o.source) AS issued_accounts,
       count(*) FILTER (WHERE o.mature) AS mature_accounts,
       count(*) FILTER (WHERE NOT o.mature) AS still_observing_accounts,
       count(*) FILTER (WHERE o.achieved) AS first_lesson_achieved,
       count(*) FILTER (WHERE o.returned) AS next_day_practiced,
       count(*) FILTER (WHERE o.replied) AS transferred_chat_replied
FROM (VALUES ('operator'), ('test_payment')) s(source)
LEFT JOIN outcomes o ON o.source = s.source GROUP BY s.source ORDER BY s.source
""")


def report(start, until, as_of=None):
    if until <= start:
        raise ValueError('--until must be later than --from')
    clock = datetime.now(timezone.utc)
    if as_of is None:
        as_of = clock
    if as_of.utcoffset() is None or as_of > clock:
        raise ValueError('--as-of must include a timezone and cannot be in the future')
    with session_scope() as session:
        rows = session.execute(QUERY, {
            'since': datetime.combine(start, time.min, SEOUL),
            'until': datetime.combine(until, time.min, SEOUL), 'as_of': as_of,
        }).mappings().all()
    metrics = ('first_lesson_achieved', 'next_day_practiced', 'transferred_chat_replied')
    groups = []
    for row in rows:
        denominator = row['mature_accounts']
        groups.append({**row, 'percent_of_mature': {
            name: round(100 * row[name] / denominator, 1) if denominator else None for name in metrics}})
    return {'first_issue_from': start.isoformat(), 'first_issue_until_exclusive': until.isoformat(),
            'timezone': 'Asia/Seoul', 'as_of': as_of.isoformat(), 'observation_hours': 168,
            'denominator': 'mature_accounts', 'groups': groups}
