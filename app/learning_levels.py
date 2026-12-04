"""Durable generation and publication of account-owned curriculum snapshots."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app import learning_curriculum as curriculum
from app.db.models import ConversationTurn, LearningAttempt, LearningLevel, LearningTurn
from app.db.postgres import session_scope
from app.learning_lesson import LESSONS
from app.settings import get_settings

MODEL_TRIES = 2
MAX_MODEL_CLAIMS = 48
GENERATION_WINDOW = timedelta(minutes=30)
# Leave room to finish each unfinished item locally after the model budget runs out.
MAX_CLAIMS = MAX_MODEL_CLAIMS + 20


def enqueue(session, uid, level):
    session.execute(insert(LearningLevel).values(user_id=uid, level=level).on_conflict_do_nothing())


def state(session, uid):
    rows = session.execute(select(LearningLevel.level, LearningLevel.status).where(
        LearningLevel.user_id == uid).order_by(LearningLevel.level.desc())).all()
    ready = [level for level, status in rows if status == 'ready']
    pending = next(({'level': level, 'status': status.removeprefix('step_')} for level, status in rows if status != 'ready'), None)
    return {'level': ready[0] if ready else 1, 'preparation': pending,
            'reports': [{'level': number - 1} for number in ready]}


def report(uid, level):
    with session_scope() as session:
        row = session.get(LearningLevel, (uid, level + 1))
        if not row or row.status != 'ready':
            raise HTTPException(404, '리포트를 찾을 수 없어요.')
        return row.report


def retry(uid, level):
    with session_scope() as session:
        row = session.get(LearningLevel, (uid, level), with_for_update=True)
        if row is None:
            raise HTTPException(404, '레벨을 찾을 수 없어요.')
        if row.status == 'step_failed':
            row.status, row.lease_until, row.attempts = 'step_queued', None, 0
            row.started_at, row.claims = datetime.now(timezone.utc), 0
        return {'level': level, 'status': row.status.removeprefix('step_')}


def interactive_pending(session, clock):
    from app.learning import TURN_WORK
    from app.db.models import MockExamResponse
    return session.scalar(select(or_(
        select(ConversationTurn.id).where(or_(
            and_(ConversationTurn.status == 'queued', ConversationTurn.queue_deadline > clock),
            and_(ConversationTurn.status == 'processing', ConversationTurn.lease_until > clock))).exists(),
        select(LearningTurn.id).where(LearningTurn.status.in_(TURN_WORK), LearningTurn.expires_at > clock).exists(),
        select(MockExamResponse.id).where(MockExamResponse.status.in_(('queued', 'processing')),
                                          MockExamResponse.expires_at > clock).exists(),
    )))


def claim():
    clock = datetime.now(timezone.utc)
    with session_scope() as session:
        # All worker replicas share one batch slot. Let queued conversation jobs enter inference first.
        if not session.scalar(text('SELECT pg_try_advisory_xact_lock(74201984)')):
            return None
        row = session.scalar(select(LearningLevel).where(
            LearningLevel.status.in_(('step_queued', 'step_processing')),
            or_(LearningLevel.lease_until.is_(None), LearningLevel.lease_until <= clock),
        ).order_by(func.coalesce(LearningLevel.lease_until, LearningLevel.created_at))
            .limit(1).with_for_update(skip_locked=True))
        if row is None:
            return None
        if row.claims > MAX_CLAIMS or row.attempts > MODEL_TRIES + 2:
            row.status, row.lease_until = 'step_failed', None
            return None
        remaining = ((row.started_at or row.created_at) + GENERATION_WINDOW - clock).total_seconds()
        fallback = row.attempts > MODEL_TRIES or row.claims >= MAX_CLAIMS
        skip = fallback or row.attempts >= MODEL_TRIES or row.claims >= MAX_MODEL_CLAIMS or remaining < 1
        if not skip and interactive_pending(session, clock):
            return None
        if session.scalar(select(select(LearningLevel.level).where(
                LearningLevel.status == 'step_processing', LearningLevel.lease_until > clock).exists())):
            return None
        timeout = get_settings().MOCK_EXAM_JOB_TIMEOUT_SECONDS
        timeout = min(timeout, 15 if skip else remaining)
        row.attempts += 1
        row.claims += 1
        row.status = 'step_processing'
        row.lease_until = clock + timedelta(seconds=timeout + 5)
        return {'kind': 'learning_level', 'user_id': row.user_id, 'level': row.level, 'attempt': row.attempts,
                'claim': row.claims, 'skip': skip, 'fallback': fallback, 'lease': row.lease_until, 'timeout': timeout}


def fenced(session, job):
    row = session.get(LearningLevel, (job['user_id'], job['level']), with_for_update=True)
    if (row and row.status == 'step_processing' and row.claims == job['claim']
            and row.lease_until == job['lease'] and row.lease_until > datetime.now(timezone.utc)):
        return row


def fail_job(job, *, interrupted=False):
    with session_scope() as session:
        row = fenced(session, job)
        if row:
            if interrupted:
                row.attempts -= 1
            row.status = 'step_failed' if job['fallback'] and not interrupted else 'step_queued'
            row.lease_until = datetime.now(timezone.utc) + timedelta(seconds=1 if interrupted else 5 * row.attempts)


def evidence(session, uid, level):
    stage = LearningAttempt.definition['stage'].as_integer() if level > 1 else case(
        {lesson: number for number, lesson in enumerate(curriculum.STAGES, 2)}, value=LearningAttempt.lesson, else_=1)
    recent = (LearningTurn.created_at.desc(), LearningTurn.id.desc())
    # Preserve evidence from every stage even when a later stage has many retries.
    ranked = select(LearningTurn.request_id, LearningTurn.transcript, LearningTurn.hint_count,
                    LearningTurn.created_at, LearningTurn.id, stage.label('stage'),
                    LearningTurn.result['outcome'].astext.label('outcome'),
                    func.row_number().over(partition_by=stage, order_by=recent).label('rank')).join(
        LearningAttempt, LearningTurn.attempt_id == LearningAttempt.id).where(
        LearningAttempt.user_id == uid, LearningTurn.user_id == uid, LearningAttempt.level == level,
        LearningAttempt.pilot_pass_id.is_(None), LearningAttempt.review_card_id.is_(None),
        LearningTurn.status == 'evaluated', LearningTurn.transcript.is_not(None))
    if level == 1:
        ranked = ranked.where(LearningAttempt.lesson.in_((*LESSONS, *curriculum.STAGES)))
    rows = ranked.subquery()
    result = session.execute(select(rows).where(rows.c.rank <= 2).order_by(rows.c.created_at.desc(), rows.c.id.desc()))
    return [{'id': str(row.request_id), 'user_id': str(uid), 'stage': row.stage, 'transcript': row.transcript,
             'assisted': bool(row.hint_count), 'outcome': row.outcome} for row in result]


def process(job):
    from app.learning_personalization import advance_level, fallback_level

    uid, level = job['user_id'], job['level']
    with session_scope() as session:
        row = fenced(session, job)
        if row is None:
            return
        if row.checkpoint is None:
            # Stable evidence IDs and contents across model calls, including after a worker crash.
            row.checkpoint = {'evidence': evidence(session, uid, level - 1), 'state': None}
        checkpoint = row.checkpoint
    if job['fallback']:
        output = fallback_level(str(uid), level, checkpoint['evidence'])
    else:
        step = advance_level(str(uid), level, checkpoint['evidence'], checkpoint['state'], skip_failed_call=job['skip'])
        output = step['output']
        if output is None:
            if step['state'] is None:
                raise ValueError('Generation step did not advance')
            with session_scope() as session:
                row = fenced(session, job)
                if row:
                    row.checkpoint = {**checkpoint, 'state': step['state']}
                    row.status, row.attempts, row.lease_until = 'step_queued', 0, datetime.now(timezone.utc)
            return
    lessons = [{**definition, 'lesson_id': f'level-{level}-stage-{stage}', 'stage': stage}
               for stage, definition in enumerate(output['lessons'], 1)]
    if len(lessons) != 5 or output['report']['level'] != level - 1:
        raise ValueError('Invalid learning level')
    with session_scope() as session:
        row = fenced(session, job)
        if row:
            row.lessons, row.report, row.source = lessons, output['report'], output['source']
            row.status, row.lease_until, row.checkpoint = 'ready', None, None
