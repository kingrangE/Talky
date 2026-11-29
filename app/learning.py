"""Account-scoped learning progress and short, supervised jobs."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.audio import neural2
from app.audio.validation import validate_audio
from app.conversation import _discard
from app.db.job_notifications import notify_jobs
from app.db.models import LearningAttempt, LearningClerkAudio, LearningStart, LearningTurn, PendingAudioDeletion
from app.db.postgres import session_scope
from app.learning_lesson import CHECK, LESSONS
from app.mock_exam.privacy import audio_store
from app.settings import get_settings

MAX_RECORD_SECONDS = 20
TURN_LIFETIME = timedelta(minutes=5)
JOB_SECONDS = 90
ACTIVE_PER_USER = 2
ACTIVE_TOTAL = 64
QUEUE_LOCK = 74201981
START_LOCK = 74201982
MAX_TRIES = 3
WORK = ('queued', 'processing')
CATALOG_QUEUE_PREFIX = 'catalog_v1_'
TURN_WORK = (*WORK, *(CATALOG_QUEUE_PREFIX + status for status in WORK))
ACTIVE = (*TURN_WORK, 'confirm', CATALOG_QUEUE_PREFIX + 'confirm')


def now():
    return datetime.now(timezone.utc)


def missing():
    return HTTPException(404, '수업 또는 녹음을 찾을 수 없어요.')


def owned(session, uid, aid, *, lock=False):
    query = select(LearningAttempt).where(LearningAttempt.user_id == uid, LearningAttempt.id == aid)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise missing()
    require_available(session, uid, row.lesson)
    return row


def turn_for(session, uid, rid, *, lock=False):
    query = select(LearningTurn).where(LearningTurn.user_id == uid, LearningTurn.request_id == rid)
    return session.scalar(query.with_for_update() if lock else query)


def public_turn(turn):
    if turn is None:
        return None
    expired = turn.status in ACTIVE and turn.expires_at <= now()
    status = 'failed' if expired else turn.status.removeprefix(CATALOG_QUEUE_PREFIX)
    return {
        'id': turn.request_id, 'status': status,
        'transcript': turn.transcript if status in ('confirm', 'evaluated') else None,
        'confirmed': turn.confirmed_at is not None, 'hints_used': turn.hint_count,
        'followup': turn.followup,
        'result': {'error_code': 'expired'} if expired else turn.result,
    }


def latest_turn(session, aid, *, followup=False):
    return session.scalar(select(LearningTurn).where(LearningTurn.attempt_id == aid, LearningTurn.followup == followup)
                          .order_by(LearningTurn.created_at.desc(), LearningTurn.id.desc()).limit(1))


def completion_result(turn):
    if turn:
        return (turn.result or {}).get('completion', 'assisted' if turn.hint_count else 'independent')
    return 'independent'


def stage_completion(session, uid):
    # The first successful check is the account's award. Completed reviews keep their own evidence.
    first = session.scalar(select(LearningAttempt).where(
        LearningAttempt.user_id == uid, LearningAttempt.lesson == CHECK, LearningAttempt.completed_at.is_not(None),
    ).order_by(LearningAttempt.completed_at, LearningAttempt.id).limit(1))
    if first is None:
        return None
    evidence = latest_turn(session, first.id)
    return {'attempt_id': first.id, 'result': completion_result(evidence)}


def scene(definition):
    # Only the cafe predates the scene display fields. Its original task and hints are unchanged.
    presentation = definition if 'lesson_id' in definition else LESSONS['cafe']
    return {key: presentation[key] for key in ('title', 'scene', 'role', 'goal', 'success')}


def answered_followup(attempt, turn):
    result = turn.result if turn and turn.status == 'evaluated' else None
    return bool(result and result.get('outcome') == 'achieved'
                and result.get('action_id') == attempt.definition['followup']['action'])


def public_attempt(session, attempt):
    last = latest_turn(session, attempt.id)
    completed = attempt.completed_at is not None
    definition = attempt.definition
    followup = None
    if completed and 'followup' in definition:
        prompt = definition['followup']
        answer = latest_turn(session, attempt.id, followup=True)
        state = ('skipped' if attempt.followup_skipped_at else
                 'answered' if answered_followup(attempt, answer) else 'open')
        receipt = public_turn(answer)
        if state == 'open' and receipt and (receipt['result'] or {}).get('outcome') == 'achieved':
            receipt = {**receipt, 'status': 'failed', 'transcript': None,
                       'result': {'error_code': 'response_invalid'}}
        followup = {'line': prompt['line'], 'goal': prompt['goal'], 'state': state, 'turn': receipt}
    # Browser scheduling and the recorder's final frame can outlast its timer.
    settings = get_settings()
    recording_timer = max(0.5, min(MAX_RECORD_SECONDS, settings.MAX_AUDIO_SECONDS) - 1)
    stt = {'whisper': 'Whisper', 'google_chirp3': 'Google Cloud Speech-to-Text (Chirp 3)'}
    evaluation = {'ollama': '운영자가 지정한 Ollama 서버', 'openai': 'OpenAI', 'nvidia': 'NVIDIA'}
    return {'id': attempt.id, 'lesson_id': attempt.lesson, 'completed': completed, **scene(definition),
            'line': definition['line'], 'version': definition['version'],
            'hints': definition['hints'][:attempt.hint_count],
            'hint_labels': [hint['label'] for hint in definition['hints']],
            'followup': followup, 'completion': completion_result(last) if completed else None,
            'stage_completion': stage_completion(session, attempt.user_id),
            'turn': public_turn(last), 'record_seconds': recording_timer,
            'processing_providers': {'stt': stt[settings.CONVERSATION_STT_PROVIDER],
                                     'evaluation': evaluation[settings.LLM_PROVIDER]}}


def progress(session, uid, lesson):
    attempts = select(LearningAttempt).where(LearningAttempt.user_id == uid, LearningAttempt.lesson == lesson)
    completed = session.scalar(attempts.where(LearningAttempt.completed_at.is_not(None))
                               .order_by(LearningAttempt.completed_at.desc(), LearningAttempt.id.desc()).limit(1))
    submitted = select(LearningTurn.id).where(LearningTurn.attempt_id == LearningAttempt.id)
    pending = submitted.where(LearningTurn.status.in_(ACTIVE), LearningTurn.expires_at > now()).exists()
    unfinished = attempts.where(LearningAttempt.completed_at.is_(None))
    if completed:
        unfinished = unfinished.where(or_(pending, LearningAttempt.created_at > completed.completed_at))
    active = session.scalar(unfinished.order_by(pending.desc(), submitted.exists().desc(),
                                                LearningAttempt.created_at.desc(), LearningAttempt.id.desc()).limit(1))
    return active, completed


def home(uid):
    with session_scope() as session:
        session.execute(text('SELECT pg_advisory_xact_lock_shared(:key, hashtext(:account))'),
                        {'key': START_LOCK, 'account': str(uid)})
        stage = stage_completion(session, uid)
        route = []
        next_lesson = None
        for lesson, definition in LESSONS.items():
            active, completed = progress(session, uid, lesson)
            item = {'lesson_id': lesson, **scene(active.definition if active else definition),
                    'active_id': active.id if active else None, 'result_id': completed.id if completed else None,
                    'completed': completed is not None}
            if not completed and next_lesson is None:
                next_lesson = lesson
            item['available'] = completed is not None or next_lesson == lesson
            route.append(item)
        return {**{key: route[0][key] for key in ('completed', 'active_id', 'result_id')},
                'route': route, 'next_lesson': next_lesson, 'stage_completion': stage}


def require_available(session, uid, lesson):
    if lesson == 'cafe':
        return
    if lesson not in LESSONS:
        raise missing()
    order = tuple(LESSONS)
    preceding = order[:order.index(lesson)]
    completed = set(session.scalars(select(LearningAttempt.lesson).where(
        LearningAttempt.user_id == uid, LearningAttempt.completed_at.is_not(None),
        LearningAttempt.lesson.in_((*preceding, lesson)),
    ).distinct()))
    if lesson not in completed and not completed.issuperset(preceding):
        raise HTTPException(409, '앞 수업을 먼저 완료해 주세요.')


def lock_account(session, uid):
    session.execute(text('SELECT pg_advisory_xact_lock(:key, hashtext(:account))'),
                    {'key': START_LOCK, 'account': str(uid)})


def speech_key(definition):
    cfg = get_settings()
    voice = neural2.VOICE if cfg.CONVERSATION_TTS_PROVIDER == 'google_neural2' else cfg.TTS_VOICE_EN
    return sha256(json.dumps([definition['line'], definition['version'],
                             cfg.CONVERSATION_TTS_PROVIDER, voice]).encode()).hexdigest()


def enqueue_speech(session, definition):
    clock = now()
    statement = insert(LearningClerkAudio).values(
        id=speech_key(definition), line=definition['line'], status='queued', attempts=0,
        definition_version=definition['version'],
        created_at=clock, expires_at=clock + TURN_LIFETIME,
    )
    # Failed synthesis can be requested again with a cooldown, including after a deploy.
    changed = session.execute(statement.on_conflict_do_update(
        index_elements=['id'],
        set_={'status': 'queued', 'attempts': 0, 'created_at': clock, 'expires_at': clock + TURN_LIFETIME,
              'lease_until': None},
        where=(LearningClerkAudio.status == 'failed') &
              (LearningClerkAudio.created_at <= clock - TURN_LIFETIME),
    )).rowcount
    if changed:
        notify_jobs(session)


def start(uid, rid, lesson):
    with session_scope() as session:
        lock_account(session, uid)
        replay = session.get(LearningStart, (uid, rid))
        attempt = (owned(session, uid, replay.attempt_id) if replay else session.scalar(select(LearningAttempt).where(
            LearningAttempt.user_id == uid, LearningAttempt.request_id == rid)))
        if attempt is not None and attempt.lesson != lesson:
            raise HTTPException(409, '이미 다른 수업에 사용한 요청이에요.')
        require_available(session, uid, lesson)
        if attempt is None:
            attempt, _ = progress(session, uid, lesson)
            if attempt is None:
                attempt = LearningAttempt(user_id=uid, request_id=rid, lesson=lesson, definition=LESSONS[lesson],
                                          created_at=session.scalar(select(func.clock_timestamp())))
                session.add(attempt)
                session.flush()
            else:
                # A resumed request still needs to replay to this exact attempt after completion.
                session.add(LearningStart(user_id=uid, request_id=rid, attempt_id=attempt.id))
        enqueue_speech(session, attempt.definition)
        if 'followup' in attempt.definition:
            enqueue_speech(session, followup_definition(attempt.definition))
        return public_attempt(session, attempt)


def detail(uid, aid):
    with session_scope() as session:
        return public_attempt(session, owned(session, uid, aid))


def hint(uid, aid, level):
    with session_scope() as session:
        attempt = owned(session, uid, aid, lock=True)
        if level > attempt.hint_count + 1 or level > len(attempt.definition['hints']):
            raise HTTPException(409, '힌트는 순서대로 열어 주세요.')
        if not attempt.completed_at:
            attempt.hint_count = max(attempt.hint_count, level)
        return public_attempt(session, attempt)


def followup_definition(definition):
    return {**definition['followup'], 'version': definition['version']}


def require_followup(attempt):
    if attempt.completed_at is None or 'followup' not in attempt.definition:
        raise HTTPException(409, '장면을 완료하면 선택 연습을 할 수 있어요.')


def clerk_audio(uid, aid, followup=False):
    with session_scope() as session:
        attempt = owned(session, uid, aid)
        definition = attempt.definition
        if followup:
            require_followup(attempt)
            definition = followup_definition(definition)
        row = session.get(LearningClerkAudio, speech_key(definition))
        if row is not None and row.status == 'ready':
            return row.wav
        enqueue_speech(session, definition)
        return None


def submit(uid, aid, rid, data, followup=False):
    digest = sha256(data).hexdigest()
    with session_scope() as session:
        owned(session, uid, aid)
        existing = turn_for(session, uid, rid)
        if existing is not None:
            return replay(existing, aid, digest, followup)
    validate_audio(data, max_seconds=MAX_RECORD_SECONDS)
    path = audio_store().save(str(aid), 1, data)
    accepted = False
    try:
        with session_scope() as session:
            attempt = owned(session, uid, aid, lock=True)
            # Serialize all capacity decisions and same-user UUIDs across attempts.
            session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': QUEUE_LOCK})
            existing = turn_for(session, uid, rid)
            if existing is not None:
                return replay(existing, aid, digest, followup)
            if followup:
                require_followup(attempt)
                answer = latest_turn(session, aid, followup=True)
                if attempt.followup_skipped_at or answered_followup(attempt, answer):
                    raise HTTPException(409, '이미 마무리한 선택 연습이에요.')
            elif attempt.completed_at:
                raise HTTPException(409, '이미 완료한 수업이에요. 다시 도전해 주세요.')
            active = select(LearningTurn).where(LearningTurn.status.in_(ACTIVE), LearningTurn.expires_at > now())
            if session.scalar(select(active.where(LearningTurn.attempt_id == aid).exists())):
                raise HTTPException(409, '처리 중인 녹음을 먼저 확인해 주세요.')
            if (session.scalar(select(func.count()).select_from(active.subquery())) >= ACTIVE_TOTAL
                    or session.scalar(select(func.count()).select_from(active.where(
                        LearningTurn.user_id == uid).subquery())) >= ACTIVE_PER_USER):
                raise HTTPException(429, '녹음 처리 한도에 도달했어요. 잠시 후 다시 보내 주세요.')
            # Frozen catalog definitions carry a lesson ID. Original cafe snapshots share the released queue.
            queued = CATALOG_QUEUE_PREFIX + 'queued' if followup or 'lesson_id' in attempt.definition else 'queued'
            turn = LearningTurn(user_id=uid, attempt_id=aid, request_id=rid, digest=digest, followup=followup,
                                status=queued,
                                audio_path=path, hint_count=0 if followup else attempt.hint_count,
                                expires_at=now() + TURN_LIFETIME)
            session.add(turn)
            session.flush()
            notify_jobs(session)
            result = public_turn(turn)
        accepted = True
        return result
    finally:
        if not accepted:
            _discard(path)


def replay(row, aid, digest, followup):
    if row.attempt_id != aid or row.digest != digest or row.followup != followup:
        raise HTTPException(409, '이미 다른 녹음에 사용한 요청이에요.')
    return public_turn(row)


def status(uid, rid):
    with session_scope() as session:
        turn = turn_for(session, uid, rid)
        if turn is None:
            raise missing()
        return public_turn(turn)


def release_audio(session, turn):
    if turn.audio_path:
        session.merge(PendingAudioDeletion(path=turn.audio_path))
        turn.audio_path = None


def discard_recording(session, turn):
    release_audio(session, turn)
    turn.transcript = turn.language = None


def confirm(uid, aid, rid, accept):
    with session_scope() as session:
        attempt = owned(session, uid, aid, lock=True)
        turn = turn_for(session, uid, rid, lock=True)
        if turn is None or turn.attempt_id != aid:
            raise missing()
        if (accept and turn.confirmed_at) or (not accept and turn.status == 'discarded'):
            return public_turn(turn)
        closed = attempt.followup_skipped_at if turn.followup else attempt.completed_at
        if closed or turn.status != active_status(turn, 'confirm') or turn.expires_at <= now():
            raise HTTPException(409, '이 녹음은 더 이상 확인할 수 없어요. 다시 녹음해 주세요.')
        if accept:
            turn.status = active_status(turn, 'queued')
            turn.confirmed_at = now()
            turn.expires_at = turn.confirmed_at + TURN_LIFETIME
            notify_jobs(session)
        else:
            turn.status = 'discarded'
            discard_recording(session, turn)
        return public_turn(turn)


def skip_followup(uid, aid):
    with session_scope() as session:
        attempt = owned(session, uid, aid, lock=True)
        require_followup(attempt)
        turn = latest_turn(session, aid, followup=True)
        if turn and turn.status in ACTIVE and turn.expires_at > now():
            raise HTTPException(409, '처리 중인 녹음을 먼저 확인해 주세요.')
        if not attempt.followup_skipped_at and not answered_followup(attempt, turn):
            attempt.followup_skipped_at = now()
        return public_attempt(session, attempt)


def failed(session, row, code):
    row.status = 'failed'
    row.lease_until = None
    if isinstance(row, LearningTurn):
        discard_recording(session, row)
        row.result = {'error_code': code}


def attempt_limit(model):
    # Reserve an evaluation budget after the learner confirms a tentative transcript.
    if model is LearningTurn:
        return case((model.confirmed_at.is_not(None), MAX_TRIES * 2), else_=MAX_TRIES)
    return MAX_TRIES


def active_status(row, status):
    # The stored lane stays with the job through confirmation, retries and lease recovery.
    return CATALOG_QUEUE_PREFIX + status if row.status.startswith(CATALOG_QUEUE_PREFIX) else status


def worker_statuses(model, status):
    return (status, CATALOG_QUEUE_PREFIX + status) if model is LearningTurn else (status,)


def expire(session, model, clock):
    states = ACTIVE if model is LearningTurn else WORK
    exhausted = (model.status.in_(worker_statuses(model, 'processing')) & (model.lease_until <= clock)
                 & (model.attempts >= attempt_limit(model)))
    for row in session.scalars(select(model).where(
            model.status.in_(states), or_(model.expires_at <= clock, exhausted))
            .order_by(model.expires_at).with_for_update(skip_locked=True).limit(100)):
        failed(session, row, 'expired' if row.expires_at <= clock else 'processing_failed')


def claim():
    clock = now()
    with session_scope() as session:
        queues = ((LearningClerkAudio, 'learning_clerk'), (LearningTurn, 'learning'))
        for model, _ in queues:
            expire(session, model, clock)
        session.flush()
        for model, kind in queues:
            queued = model.status.in_(worker_statuses(model, 'queued'))
            reclaimable = model.status.in_(worker_statuses(model, 'processing')) & (model.lease_until <= clock)
            row = session.scalar(select(model).where(
                model.expires_at > clock, model.attempts < attempt_limit(model),
                or_(queued, reclaimable),
            ).order_by(model.created_at).with_for_update(skip_locked=True).limit(1))
            if row is None:
                continue
            row.status = active_status(row, 'processing')
            row.attempts += 1
            timeout = min(get_settings().MOCK_EXAM_JOB_TIMEOUT_SECONDS, JOB_SECONDS,
                          (row.expires_at - clock).total_seconds())
            row.lease_until = clock + timedelta(seconds=timeout + 15)
            return {'kind': kind, 'id': row.id, 'attempt': row.attempts, 'timeout': timeout,
                    'created_at': row.created_at.isoformat()}


def fenced(session, job):
    model = LearningTurn if job['kind'] == 'learning' else LearningClerkAudio
    row = session.get(model, job['id'], with_for_update=True)
    clock = now()
    if (row is not None and row.status == active_status(row, 'processing') and row.attempts == job['attempt']
            and row.created_at == datetime.fromisoformat(job['created_at'])
            and row.lease_until > clock and row.expires_at > clock):
        return row
    return None


def fail_job(job, exc):
    from app.errors import UserFacingError, error_code

    with session_scope() as session:
        row = fenced(session, job)
        if row is None:
            return
        code = error_code(exc)
        if isinstance(exc, UserFacingError) and code in {'speech_not_detected', 'response_invalid', 'text_too_long'}:
            failed(session, row, code)
        elif row.attempts >= (MAX_TRIES * 2 if isinstance(row, LearningTurn) and row.confirmed_at else MAX_TRIES):
            failed(session, row, 'processing_failed')
        else:
            row.status = active_status(row, 'queued')
            row.lease_until = None


def synthesize_clerk(line):
    from app.audio.tts_engine import synthesize
    from app.audio.usage_budget import reserve
    from app.runtime import require_budget, resource_slot

    if get_settings().CONVERSATION_TTS_PROVIDER == 'google_neural2':
        with resource_slot('audio'):
            # The reviewed greeting is short enough for one provider request.
            require_budget(16)
            reserve(len(line))
            return neural2.encode(neural2.synthesize(line))
    return synthesize(line, 'en')


def process_clerk(job):
    from app.runtime import require_budget

    with session_scope() as session:
        row = fenced(session, job)
        if row is None:
            return
        if row.id != speech_key({'line': row.line, 'version': row.definition_version}):
            raise ValueError('clerk speech configuration changed')
        line = row.line
    wav = synthesize_clerk(line)
    if not wav or len(wav) > 1_000_000:
        raise ValueError('clerk speech unavailable')
    require_budget(0)
    with session_scope() as session:
        row = fenced(session, job)
        if row is not None:
            row.wav = wav
            row.status = 'ready'
            row.lease_until = None


def process_turn(job):
    from app.agents.nodes.stt import transcribe_conversation
    from app.errors import UserFacingError
    from app.learning_evaluation import evaluate
    from app.runtime import require_budget

    with session_scope() as session:
        row = fenced(session, job)
        if row is None:
            return
        attempt_id, path, transcript, language = row.attempt_id, row.audio_path, row.transcript, row.language
        attempt = session.get(LearningAttempt, attempt_id)
        if attempt is None:
            return
        uid = attempt.user_id
        definition = followup_definition(attempt.definition) if row.followup else attempt.definition
        followup = row.followup
    uncertain = False
    if transcript is None:
        transcript, language, uncertain = transcribe_conversation(audio_store().load(path), with_confidence=True)
        transcript = transcript.strip()
        if not transcript:
            raise UserFacingError('speech_not_detected')
        if len(transcript) > min(4000, get_settings().MAX_USER_TEXT_CHARS):
            raise UserFacingError('text_too_long')
        require_budget(0)
        with session_scope() as session:
            row = fenced(session, job)
            if row is None:
                return
            row.transcript = transcript
            row.language = language
            release_audio(session, row)
            # A brief drink name has too little context to trust recognizer confidence alone.
            if uncertain or len(transcript.split()) <= 2:
                row.status = active_status(row, 'confirm')
                row.lease_until = None
                return
    outcome = evaluate(definition, transcript, language)
    require_budget(0)
    with session_scope() as session:
        if not followup and outcome.outcome == 'achieved':
            lock_account(session, uid)
        attempt = session.get(LearningAttempt, attempt_id, with_for_update=True)
        row = fenced(session, job)
        if row is None or attempt is None:
            return
        row.lease_until = None
        if outcome.outcome == 'uncertain':
            if row.confirmed_at is None:
                row.status = active_status(row, 'confirm')
            else:
                failed(session, row, 'uncertain')
            return
        row.result = outcome.model_dump()
        row.status = 'evaluated'
        if outcome.outcome == 'achieved' and not followup and attempt.completed_at is None:
            row.result = {**row.result, 'completion': completion_result(row)}
            attempt.completed_at = session.scalar(select(func.clock_timestamp()))
