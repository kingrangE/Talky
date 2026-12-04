"""Account-scoped learning progress and short, supervised jobs."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app import learning_stage_two as stage_two
from app import learning_levels, learning_cards, learning_curriculum as curriculum, learning_review, pilot_pass
from app.audio import neural2
from app.audio.validation import validate_audio
from app.conversation import _discard
from app.db.job_notifications import notify_jobs
from app.db.models import (LearningAttempt, LearningCard, LearningClerkAudio, LearningLevel, LearningRecommendation, LearningStart,
                           LearningTurn, PendingAudioDeletion, PilotPass)
from app.db.postgres import session_scope
from app.learning_lesson import CHECK, LESSONS, OPINION_REASON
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
PILOT_QUEUE_PREFIX = 'pilot_v1_'
LEVEL_QUEUE_PREFIX = 'level_v1_'
TURN_PREFIXES = ('', LEVEL_QUEUE_PREFIX, CATALOG_QUEUE_PREFIX, PILOT_QUEUE_PREFIX, stage_two.QUEUE_PREFIX, curriculum.QUEUE_PREFIX, learning_review.QUEUE_PREFIX)
TURN_WORK = tuple(prefix + status for prefix in TURN_PREFIXES for status in WORK)
ACTIVE = (*TURN_WORK, *(prefix + 'confirm' for prefix in TURN_PREFIXES))


def now():
    return datetime.now(timezone.utc)


def missing():
    return HTTPException(404, '수업 또는 녹음을 찾을 수 없어요.')


def owned(session, uid, aid, *, lock=False):
    query = select(LearningAttempt).where(LearningAttempt.user_id == uid, LearningAttempt.id == aid)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise missing()
    if row.level == 1 and row.lesson not in curriculum.STAGES and (row.lesson != learning_review.LESSON or row.review_card_id is None):
        require_available(session, uid, row.lesson)
    return row


def turn_for(session, uid, rid, *, lock=False):
    query = select(LearningTurn).where(LearningTurn.user_id == uid, LearningTurn.request_id == rid)
    return session.scalar(query.with_for_update() if lock else query)


def public_turn(turn, attempt):
    if turn is None:
        return None
    expired = turn.status in ACTIVE and turn.expires_at <= now()
    status = 'failed' if expired else turn.status.removeprefix(
        CATALOG_QUEUE_PREFIX).removeprefix(LEVEL_QUEUE_PREFIX).removeprefix(PILOT_QUEUE_PREFIX).removeprefix(stage_two.QUEUE_PREFIX).removeprefix(curriculum.QUEUE_PREFIX).removeprefix(learning_review.QUEUE_PREFIX)
    result = {'error_code': 'expired'} if expired else turn.result
    if result and 'guidance' in result:
        result = {key: value for key, value in result.items() if key != 'expression_notes'}
        if attempt.lesson == CHECK:
            prompt = attempt.definition['followup'] if turn.followup else attempt.definition
            result['guidance'] = (prompt.get('success', '포장 여부를 전달했어요.')
                                  if result.get('outcome') == 'achieved' else prompt['goal'])
            result['suggested_expression'] = None
        elif learning_cards.protected_example(result.get('suggested_expression')):
            result['suggested_expression'] = None
        if learning_cards.protected_example(result['guidance']):
            result['guidance'] = scene(attempt.definition)['goal']
    return {
        'id': turn.request_id, 'status': status,
        'transcript': turn.transcript if status in (*WORK, 'confirm', 'evaluated') else None,
        'confirmed': turn.confirmed_at is not None, 'hints_used': turn.hint_count,
        'followup': turn.followup,
        'question_id': turn.question_id,
        'result': result,
    }


def latest_turn(session, aid, *, followup=False, question=None):
    return session.scalar(select(LearningTurn).where(
        LearningTurn.attempt_id == aid, LearningTurn.followup == followup,
        *([LearningTurn.question_id == question] if question else []),
    ).order_by(LearningTurn.created_at.desc(), LearningTurn.id.desc()).limit(1))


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


def current_question(attempt):
    if attempt.stage_two_progress is not None:
        return stage_two.next_question(attempt.definition, attempt.stage_two_progress['actions'])
    return None


def current_prompt(attempt, question):
    definition = attempt.definition
    return {**definition['questions'][question], 'version': definition['version']} if question else definition


def require_question(attempt, expected):
    if current_question(attempt) != expected:
        raise HTTPException(409, '질문이 바뀌었어요. 현재 질문을 다시 확인해 주세요.')


def public_attempt(session, attempt, *, include_offer=False):
    question = current_question(attempt)
    last = latest_turn(session, attempt.id, question=question)
    completed = attempt.completed_at is not None
    definition = attempt.definition
    number = (definition['stage'] if attempt.level > 1 else 1 if attempt.lesson in LESSONS else curriculum.STAGES.index(attempt.lesson) + 2
              if attempt.lesson in curriculum.STAGES else None)
    prompt = current_prompt(attempt, question)
    followup = None
    if completed and 'followup' in definition:
        followup_prompt = definition['followup']
        answer = latest_turn(session, attempt.id, followup=True)
        state = ('skipped' if attempt.followup_skipped_at else
                 'answered' if answered_followup(attempt, answer) else 'open')
        receipt = public_turn(answer, attempt)
        if state == 'open' and receipt and (receipt['result'] or {}).get('outcome') == 'achieved':
            receipt = {**receipt, 'status': 'failed', 'transcript': None,
                       'result': {'error_code': 'response_invalid'}}
        followup = {'line': followup_prompt['line'], 'goal': followup_prompt['goal'], 'state': state, 'turn': receipt}
    # Browser scheduling and the recorder's final frame can outlast its timer.
    settings = get_settings()
    recording_timer = max(0.5, min(MAX_RECORD_SECONDS, settings.MAX_AUDIO_SECONDS) - 1)
    stt = {'whisper': 'Whisper', 'google_chirp3': 'Google Cloud Speech-to-Text (Chirp 3)'}
    evaluation = {'ollama': '운영자가 지정한 Ollama 서버', 'openai': 'OpenAI', 'nvidia': 'NVIDIA'}
    review = attempt.review_card_id is not None
    stage = None if review or attempt.level > 1 else stage_completion(session, attempt.user_id)
    hints = prompt.get('hints', [])
    progress = attempt.stage_two_progress
    next_stage = None
    if include_offer and completed:
        if attempt.level > 1 and number < 5:
            next_stage = generated_stages(session, attempt.user_id, attempt.level)[number]
        elif attempt.level == 1 and (attempt.lesson == CHECK or number in (2, 3, 4)):
            next_stage = stage_summary(session, attempt.user_id, number + 1)
    return {'id': attempt.id, 'level': attempt.level, 'lesson_id': attempt.lesson, 'completed': completed, 'pilot': attempt.pilot_pass_id is not None,
            **({'review_answers': pilot_pass.review_answers(session, attempt.user_id, attempt.pilot_pass_id, through=attempt.id)}
               if attempt.pilot_pass_id and completed else {}),
            **scene(definition),
            'goal': prompt['goal'] if question else scene(definition)['goal'],
            'line': prompt.get('line'), 'version': definition['version'],
            'hints': hints[:attempt.hint_count], 'hint_labels': [hint['label'] for hint in hints],
            'card_sources': [] if review else learning_cards.visible_sources(session, attempt, hints, last),
            **({'review_card_id': attempt.review_card_id} if review else {}),
            'question_id': question, 'variant': definition.get('variant'),
            'completed_actions': [(definition['questions'][action]['label'] if attempt.level > 1 or attempt.lesson in curriculum.LESSONS
                                   else stage_two.ACTION_LABELS[action]) for action in progress['actions']] if progress else [],
            'stage': number,
            'next_stage': next_stage,
            'followup': followup, 'completion': (
                'assisted' if progress['assisted'] else 'independent'
            ) if completed and progress is not None else completion_result(last) if completed else None,
            'stage_completion': stage,
            'next_course': stage_two_offer(session, attempt.user_id, stage)
            if include_offer and completed and attempt.lesson in (CHECK, stage_two.LESSON) else None,
            'turn': public_turn(last, attempt), 'record_seconds': recording_timer,
            'processing_providers': {'stt': stt[settings.CONVERSATION_STT_PROVIDER],
                                     'evaluation': evaluation[settings.LLM_PROVIDER]}}


def progress(session, uid, lesson, pilot_pass_id=None, *, level=1):
    attempts = select(LearningAttempt).where(LearningAttempt.user_id == uid, LearningAttempt.lesson == lesson,
                                             LearningAttempt.pilot_pass_id == pilot_pass_id, LearningAttempt.level == level)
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


def serving_evidence():
    return and_(LearningTurn.followup.is_(True), LearningTurn.status == 'evaluated',
                LearningTurn.result['outcome'].astext == 'achieved',
                LearningTurn.result['action_id'].astext == 'choose_serving')


def stage_two_available(session, uid):
    answered = select(LearningTurn.id).where(LearningTurn.attempt_id == LearningAttempt.id, serving_evidence()).exists()
    return session.scalar(select(select(LearningAttempt.id).where(
        LearningAttempt.user_id == uid, LearningAttempt.lesson == CHECK, LearningAttempt.completed_at.is_not(None),
        or_(LearningAttempt.followup_skipped_at.is_not(None), ~LearningAttempt.definition.has_key('followup'), answered),
    ).exists()))


def account_recommendation(session, uid):
    saved = session.get(LearningRecommendation, uid)
    current = saved.recommendation if saved else None
    try:
        with session.begin_nested():
            action = case((LearningAttempt.lesson == 'cafe', 'order_drink'), else_='order_dessert')
            outcome = LearningTurn.result['outcome'].astext
            rows = session.execute(select(LearningAttempt.id, LearningAttempt.lesson, action, outcome, LearningTurn.hint_count)
                                   .join(LearningTurn, LearningTurn.attempt_id == LearningAttempt.id)
                                   .where(LearningAttempt.user_id == uid, LearningAttempt.lesson.in_(('cafe', CHECK)),
                                          ~LearningTurn.followup, LearningTurn.status == 'evaluated',
                                          or_(outcome == 'retry', and_(outcome == 'achieved',
                                                                      LearningTurn.result['action_id'].astext == action)))
                                   .order_by(LearningTurn.created_at.desc(), LearningTurn.id.desc())
                                   .limit(stage_two.RECENT_LIMIT)).all()
            evidence = [stage_two.Evidence(lesson, target, result == 'achieved', bool(hints))
                        for _, lesson, target, result, hints in rows]
            checks = [aid for aid, lesson, _, result, hints in rows if lesson == CHECK and result == 'achieved' and not hints]
            answered = session.scalar(select(select(LearningTurn.id).join(
                LearningAttempt, LearningAttempt.id == LearningTurn.attempt_id).where(
                LearningAttempt.user_id == uid, LearningAttempt.lesson == CHECK,
                LearningAttempt.completed_at.is_not(None), LearningTurn.attempt_id.in_(checks), serving_evidence()).exists()))
            current = stage_two.recommend(evidence, answered)
            if current['recommended'] not in stage_two.VARIANTS:
                raise ValueError('Invalid recommended variant')
    except (SQLAlchemyError, KeyError, RuntimeError, TypeError, ValueError):
        current = saved.recommendation if saved and saved.selected in stage_two.VARIANTS else None
        if not current or current.get('recommended') not in stage_two.VARIANTS:
            current = {'rule_version': stage_two.RULE_VERSION, 'recommended': 'basic',
                       'reason': stage_two.DEFAULT_REASON, 'actions': []}
    if saved is None:
        saved = LearningRecommendation(user_id=uid, recommendation=current)
        session.add(saved)
    elif saved.recommendation != current:
        saved.recommendation = current
    return saved


def stage_two_offer(session, uid, stage):
    if not stage or not stage_two_available(session, uid):
        return None
    return variant_offer(session, uid)


def variant_offer(session, uid):
    saved = account_recommendation(session, uid)
    recommendation = saved.recommendation
    selected = stage_two.template(saved.selected or recommendation['recommended'])['variant']
    active, completed = progress(session, uid, stage_two.LESSON)
    return {**recommendation, 'selected': selected, 'lesson_id': stage_two.LESSON,
            'title': stage_two.template(selected)['title'], 'labels': stage_two.LABELS,
            'active_id': active.id if active else None, 'active_variant': active.definition['variant'] if active else None,
            'result_id': completed.id if completed else None}


def select_variant(uid, variant):
    if variant not in stage_two.VARIANTS:
        raise HTTPException(422, '도움, 기본, 도전 중에서 골라 주세요.')
    with session_scope() as session:
        lock_account(session, uid)
        require_available(session, uid, stage_two.LESSON)
        offer = variant_offer(session, uid)
        session.flush()
        session.get(LearningRecommendation, uid).selected = variant
        return {**offer, 'selected': variant}


def course_available(session, uid, number):
    if not stage_two_available(session, uid):
        return False
    preceding = curriculum.STAGES[:number - 2]
    if not preceding:
        return True
    completed = set(session.scalars(select(LearningAttempt.lesson).where(
        LearningAttempt.user_id == uid, LearningAttempt.completed_at.is_not(None),
        LearningAttempt.pilot_pass_id.is_(None), LearningAttempt.lesson.in_(preceding),
    )))
    return completed.issuperset(preceding)


def stage_summary(session, uid, number):
    lesson = curriculum.STAGES[number - 2]
    active, completed = progress(session, uid, lesson)
    definition = (active.definition if active else stage_two.template('basic')
                  if number == 2 else curriculum.LESSONS[lesson])
    return {'stage': number, 'lesson_id': lesson, **scene(definition),
            'available': course_available(session, uid, number),
            'active_id': active.id if active else None, 'result_id': completed.id if completed else None,
            'completed': completed is not None}


def generated_stages(session, uid, level):
    row = session.get(LearningLevel, (uid, level))
    if row is None or row.status != 'ready':
        raise missing()
    available = True
    stages = []
    for definition in row.lessons:
        lesson = definition['lesson_id']
        active, completed = progress(session, uid, lesson, level=level)
        stages.append({'stage': definition['stage'], 'lesson_id': lesson, **scene(definition),
                       'available': available, 'completed': completed is not None,
                       'active_id': active.id if active else None, 'result_id': completed.id if completed else None})
        available = available and completed is not None
    return stages


def home(uid):
    with session_scope() as session:
        lock_account(session, uid)
        state = learning_levels.state(session, uid)
        if state['level'] > 1:
            stages = generated_stages(session, uid, state['level'])
            course = next((item for item in stages if not item['completed']), None)
            return {**state, 'stages': stages, 'recommended_stage': course['stage'] if course else None,
                    'route': [], 'next_lesson': course['lesson_id'] if course else None, 'stage_completion': None,
                    'next_course': None, **{key: stages[0][key] for key in ('completed', 'active_id', 'result_id')}}
        stage = stage_completion(session, uid)
        route = []
        next_lesson = None
        first_open = []
        for lesson, definition in LESSONS.items():
            active, completed = progress(session, uid, lesson)
            if active:
                first_open.append(active)
            item = {'lesson_id': lesson, **scene(active.definition if active else definition),
                    'active_id': active.id if active else None, 'result_id': completed.id if completed else None,
                    'completed': completed is not None}
            if not completed and next_lesson is None:
                next_lesson = lesson
            item['available'] = completed is not None or next_lesson == lesson
            route.append(item)
        course = next((item for item in route if item['lesson_id'] == next_lesson), route[-1])
        first = {**course, 'stage': 1, 'completed': stage_two_available(session, uid),
                 'result_id': stage['attempt_id'] if stage else None}
        stages = [first]
        for number in range(2, 6):
            stages.append(stage_summary(session, uid, number))
        recommended = next((item['stage'] for item in stages if item['available'] and not item['completed']), None)
        if first_open:
            activity = dict(session.execute(select(LearningTurn.attempt_id, func.max(LearningTurn.created_at))
                            .where(LearningTurn.attempt_id.in_([a.id for a in first_open]))
                            .group_by(LearningTurn.attempt_id)).all())
            resume = max(first_open, key=lambda a: activity.get(a.id, a.created_at))
            first.update(lesson_id=resume.lesson, active_id=resume.id, **scene(resume.definition))
        if all(item['completed'] for item in stages) and state['preparation'] is None:
            learning_levels.enqueue(session, uid, 2)
            state = learning_levels.state(session, uid)
        return {**state, 'stages': stages, 'recommended_stage': recommended, **{key: route[0][key] for key in ('completed', 'active_id', 'result_id')},
                'route': route, 'next_lesson': next_lesson, 'stage_completion': stage,
                'next_course': stage_two_offer(session, uid, stage)}


def require_available(session, uid, lesson):
    if lesson in ('cafe', OPINION_REASON['lesson_id']):
        return
    if lesson in curriculum.STAGES:
        number = curriculum.STAGES.index(lesson) + 2
        if not course_available(session, uid, number):
            raise HTTPException(409, '앞 단계부터 차례대로 완료해 주세요.')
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
    voice = neural2.VOICES[cfg.CONVERSATION_TTS_PROVIDER] if cfg.use_google_tts else cfg.TTS_VOICE_EN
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


def start(uid, rid, lesson, variant=None, *, pilot=False, level=1):
    with session_scope() as session:
        lock_account(session, uid)
        replay = session.get(LearningStart, (uid, rid))
        attempt = (owned(session, uid, replay.attempt_id) if replay else session.scalar(select(LearningAttempt).where(
            LearningAttempt.user_id == uid, LearningAttempt.request_id == rid)))
        if attempt is not None and (attempt.lesson != lesson or attempt.level != level or (attempt.pilot_pass_id is not None) != pilot):
            raise HTTPException(409, '이미 다른 수업에 사용한 요청이에요.')
        if level == 1 and lesson not in curriculum.STAGES:
            require_available(session, uid, lesson)
        grant = None
        if pilot and (attempt is None or not attempt.completed_at):
            grant = pilot_pass.latest(session, uid)
            pilot_pass.require_active(session, grant)
            if attempt is not None and attempt.pilot_pass_id != grant.id:
                raise HTTPException(409, '이 연습의 이용권이 종료됐어요.')
        if attempt is None:
            attempt, _ = progress(session, uid, lesson, grant.id if grant else None, level=level)
            if attempt is None:
                if lesson in curriculum.STAGES:
                    require_available(session, uid, lesson)
                progress_state = None
                if level > 1:
                    stages = generated_stages(session, uid, level)
                    selected = next((item for item in stages if item['lesson_id'] == lesson), None)
                    if selected is None:
                        raise missing()
                    if not selected['available']:
                        raise HTTPException(409, '앞 단계부터 차례대로 완료해 주세요.')
                    definition = session.get(LearningLevel, (uid, level)).lessons[selected['stage'] - 1]
                    progress_state = {'actions': [], 'assisted': False}
                elif lesson == stage_two.LESSON:
                    if variant is None:
                        recommendation = account_recommendation(session, uid)
                        variant = recommendation.selected or recommendation.recommendation['recommended']
                    definition = stage_two.template(variant)
                    progress_state = {'actions': [], 'assisted': False}
                elif lesson in curriculum.LESSONS:
                    definition = curriculum.LESSONS[lesson]
                    progress_state = {'actions': [], 'assisted': False}
                elif lesson == OPINION_REASON['lesson_id']:
                    definition = OPINION_REASON
                else:
                    definition = LESSONS[lesson]
                attempt = LearningAttempt(user_id=uid, request_id=rid, lesson=lesson, definition=definition, level=level,
                                          pilot_pass_id=grant.id if grant else None, stage_two_progress=progress_state,
                                          created_at=session.scalar(select(func.clock_timestamp())))
                session.add(attempt)
                session.flush()
            else:
                # A resumed request still needs to replay to this exact attempt after completion.
                session.add(LearningStart(user_id=uid, request_id=rid, attempt_id=attempt.id))
        if not attempt.completed_at or attempt.stage_two_progress is None:
            enqueue_speech(session, current_prompt(attempt, current_question(attempt)))
        if 'followup' in attempt.definition:
            enqueue_speech(session, followup_definition(attempt.definition))
        return public_attempt(session, attempt, include_offer=True)


def start_card_review(uid, cid, rid):
    with session_scope() as session:
        lock_account(session, uid)
        learning_cards.lock_cards(session, uid)
        card = session.scalar(learning_cards.owned(uid).where(LearningCard.id == cid))
        if card is None:
            raise learning_cards.missing()
        replay = session.get(LearningStart, (uid, rid))
        attempt = (session.get(LearningAttempt, replay.attempt_id) if replay else
                   session.scalar(select(LearningAttempt).where(
                       LearningAttempt.user_id == uid, LearningAttempt.request_id == rid)))
        if attempt is not None and attempt.review_card_id != cid:
            raise HTTPException(409, '이미 다른 활동에 사용한 요청이에요.')
        if attempt is None:
            attempt = session.scalar(select(LearningAttempt).where(
                LearningAttempt.user_id == uid, LearningAttempt.review_card_id == cid,
                LearningAttempt.completed_at.is_(None)).with_for_update())
            if attempt is None:
                definition = learning_review.review_definition(card)
                if definition is None:
                    raise HTTPException(409, '이 카드에는 말하기 상황이 아직 없어요.')
                attempt = LearningAttempt(user_id=uid, request_id=rid, lesson=learning_review.LESSON,
                                          review_card_id=cid, definition=definition)
                session.add(attempt)
                session.flush()
                learning_review.count(session, uid, 'starts')
            else:
                session.add(LearningStart(user_id=uid, request_id=rid, attempt_id=attempt.id))
        enqueue_speech(session, attempt.definition)
        return public_attempt(session, attempt)


def detail(uid, aid):
    with session_scope() as session:
        lock_account(session, uid)
        return public_attempt(session, owned(session, uid, aid), include_offer=True)


def hint(uid, aid, level, question=None):
    with session_scope() as session:
        attempt = owned(session, uid, aid, lock=True)
        require_question(attempt, question)
        if level > attempt.hint_count + 1 or level > len(current_prompt(attempt, question).get('hints', [])):
            raise HTTPException(409, '힌트는 순서대로 열어 주세요.')
        if not attempt.completed_at:
            attempt.hint_count = max(attempt.hint_count, level)
        return public_attempt(session, attempt)


def followup_definition(definition):
    return {**definition['followup'], 'version': definition['version']}


def require_followup(attempt):
    if attempt.completed_at is None or 'followup' not in attempt.definition:
        raise HTTPException(409, '장면을 완료하면 선택 연습을 할 수 있어요.')


def clerk_audio(uid, aid, followup=False, question=None):
    with session_scope() as session:
        attempt = owned(session, uid, aid)
        require_question(attempt, question)
        definition = current_prompt(attempt, question)
        if followup:
            require_followup(attempt)
            definition = followup_definition(definition)
        if 'line' not in definition:
            raise missing()
        row = session.get(LearningClerkAudio, speech_key(definition))
        if row is not None and row.status == 'ready':
            return row.wav
        enqueue_speech(session, definition)
        return None


def submit(uid, aid, rid, data: bytes | str, followup=False, question=None, *, review_transcript=False):
    answer = language = None
    if isinstance(data, str):
        from app.agents.nodes.stt import _has_hangul

        answer = data.strip()
        if not answer or '\x00' in answer or len(answer) > min(4000, get_settings().MAX_USER_TEXT_CHARS):
            raise HTTPException(422, '입력한 문장을 확인해 주세요.')
        language = 'ko' if _has_hangul(answer) else 'en'
        # Keep text receipts distinct from every hex-encoded audio digest, including on replay.
        digest = 't' + sha256(answer.encode()).hexdigest()[:63]
    else:
        digest = sha256(data).hexdigest()
    with session_scope() as session:
        attempt = owned(session, uid, aid)
        if answer is not None and attempt.lesson != OPINION_REASON['lesson_id'] and attempt.stage_two_progress is None:
            raise HTTPException(409, '이 수업에서는 녹음으로 답해 주세요.')
        existing = turn_for(session, uid, rid)
        if existing is not None:
            return replay(existing, attempt, digest, followup, question)
        require_question(attempt, question)
    path = None
    if answer is None:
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
                return replay(existing, attempt, digest, followup, question)
            if attempt.pilot_pass_id is not None:
                pilot_pass.require_active(session, session.get(PilotPass, attempt.pilot_pass_id))
            require_question(attempt, question)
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
            if attempt.pilot_pass_id is not None:
                queued = PILOT_QUEUE_PREFIX + 'queued'
            if question:
                prefix = curriculum.QUEUE_PREFIX if attempt.lesson in curriculum.LESSONS else stage_two.QUEUE_PREFIX
                queued = (LEVEL_QUEUE_PREFIX if attempt.level > 1 else prefix) + 'queued'
            if attempt.review_card_id is not None:
                queued = learning_review.QUEUE_PREFIX + 'queued'
            turn = LearningTurn(user_id=uid, attempt_id=aid, request_id=rid, digest=digest, followup=followup,
                                status=queued, question_id=question, review_transcript=review_transcript,
                                audio_path=path, transcript=answer, language=language,
                                confirmed_at=now() if answer is not None else None,
                                hint_count=0 if followup else attempt.hint_count,
                                expires_at=now() + TURN_LIFETIME)
            session.add(turn)
            session.flush()
            notify_jobs(session)
            result = public_turn(turn, attempt)
        accepted = True
        return result
    finally:
        if not accepted:
            _discard(path)


def replay(row, attempt, digest, followup, question):
    if row.attempt_id != attempt.id or row.digest != digest or row.followup != followup or row.question_id != question:
        raise HTTPException(409, '이미 다른 녹음에 사용한 요청이에요.')
    return public_turn(row, attempt)


def status(uid, rid):
    with session_scope() as session:
        receipt = session.execute(select(LearningTurn, LearningAttempt).join(
            LearningAttempt, LearningTurn.attempt_id == LearningAttempt.id).where(
            LearningTurn.user_id == uid, LearningTurn.request_id == rid)).one_or_none()
        if receipt is None:
            raise missing()
        return public_turn(*receipt)


def release_audio(session, turn):
    if turn.audio_path:
        session.merge(PendingAudioDeletion(path=turn.audio_path))
        turn.audio_path = None


def discard_recording(session, turn):
    release_audio(session, turn)
    turn.transcript = turn.language = None


def confirm(uid, aid, rid, accept, transcript=None):
    if transcript is not None:
        transcript = transcript.strip()
        if not accept or not transcript or len(transcript) > min(4000, get_settings().MAX_USER_TEXT_CHARS):
            raise HTTPException(422, '수정한 문장을 확인해 주세요.')
    with session_scope() as session:
        attempt = owned(session, uid, aid, lock=True)
        turn = turn_for(session, uid, rid, lock=True)
        if turn is None or turn.attempt_id != aid:
            raise missing()
        if (accept and turn.confirmed_at) or (not accept and turn.status == terminal_status(turn, 'discarded')):
            if transcript is not None and turn.transcript is not None and turn.transcript != transcript:
                raise HTTPException(409, '다른 문장이 이미 평가에 제출됐어요.')
            return public_turn(turn, attempt)
        require_question(attempt, turn.question_id)
        closed = attempt.followup_skipped_at if turn.followup else attempt.completed_at
        if closed or turn.status != active_status(turn, 'confirm') or turn.expires_at <= now():
            raise HTTPException(409, '이 녹음은 더 이상 확인할 수 없어요. 다시 녹음해 주세요.')
        if accept:
            if attempt.pilot_pass_id is not None:
                pilot_pass.require_active(session, session.get(PilotPass, attempt.pilot_pass_id))
            if transcript is not None:
                from app.agents.nodes.stt import _has_hangul
                turn.transcript = transcript
                turn.language = 'ko' if _has_hangul(transcript) else 'en'
            turn.status = active_status(turn, 'queued')
            turn.confirmed_at = now()
            turn.expires_at = turn.confirmed_at + TURN_LIFETIME
            notify_jobs(session)
        else:
            turn.status = terminal_status(turn, 'discarded')
            discard_recording(session, turn)
        return public_turn(turn, attempt)


def skip_followup(uid, aid):
    with session_scope() as session:
        lock_account(session, uid)
        attempt = owned(session, uid, aid, lock=True)
        require_followup(attempt)
        turn = latest_turn(session, aid, followup=True)
        if turn and turn.status in ACTIVE and turn.expires_at > now():
            raise HTTPException(409, '처리 중인 녹음을 먼저 확인해 주세요.')
        if not attempt.followup_skipped_at and not answered_followup(attempt, turn):
            attempt.followup_skipped_at = now()
        session.flush()
        return public_attempt(session, attempt, include_offer=True)


def failed(session, row, code):
    row.status = terminal_status(row, 'failed')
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
    return next(prefix for prefix in reversed(TURN_PREFIXES) if row.status.startswith(prefix)) + status


def terminal_status(row, status):
    return learning_review.QUEUE_PREFIX + status if row.status.startswith(learning_review.QUEUE_PREFIX) else status


def worker_statuses(model, status):
    return tuple(prefix + status for prefix in TURN_PREFIXES) if model is LearningTurn else (status,)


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

    if get_settings().use_google_tts:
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
    from app.learning_evaluation import evaluate, evaluate_question, evaluate_review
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
        review = attempt.review_card_id is not None
        question = row.question_id
        if question and current_question(attempt) != question:
            failed(session, row, 'question_changed')
            return
        definition = followup_definition(attempt.definition) if row.followup else current_prompt(attempt, question)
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
            if row.review_transcript or uncertain or len(transcript.split()) <= 2:
                row.status = active_status(row, 'confirm')
                row.lease_until = None
                return
    outcome = (evaluate_review if review else evaluate_question if question else evaluate)(definition, transcript, language)
    require_budget(0)
    with session_scope() as session:
        if not review and (question or (not followup and outcome.outcome == 'achieved')):
            lock_account(session, uid)
        attempt = session.get(LearningAttempt, attempt_id, with_for_update=True)
        row = fenced(session, job)
        if row is None or attempt is None:
            return
        if question and current_question(attempt) != question:
            failed(session, row, 'question_changed')
            return
        row.lease_until = None
        if outcome.outcome == 'uncertain':
            if row.confirmed_at is None:
                row.status = active_status(row, 'confirm')
            else:
                failed(session, row, 'uncertain')
            return
        row.result = ({'outcome': outcome.outcome, 'action_id': outcome.action_id,
                       'guidance': definition['success'] if outcome.outcome == 'achieved' else definition['goal']}
                      if review else outcome.model_dump())
        row.status = terminal_status(row, 'evaluated')
        if review:
            discard_recording(session, row)
        if question and outcome.actions:
            saved = attempt.stage_two_progress
            actions = list(dict.fromkeys([*saved['actions'], *outcome.actions]))
            attempt.stage_two_progress = {**saved, 'actions': actions,
                                          'assisted': saved['assisted'] or row.hint_count > 0}
            attempt.hint_count = 0
            next_id = current_question(attempt)
            row.result = {**row.result, 'question_changed': True}
            if next_id:
                enqueue_speech(session, current_prompt(attempt, next_id))
            else:
                attempt.completed_at = session.scalar(select(func.clock_timestamp()))
                if (attempt.level > 1 and attempt.definition['stage'] == 5
                        or attempt.lesson == curriculum.STAGES[-1] and course_available(session, uid, 5)):
                    learning_levels.enqueue(session, uid, attempt.level + 1)
        elif not question and outcome.outcome == 'achieved' and not followup and attempt.completed_at is None:
            completed_at = session.scalar(select(func.clock_timestamp()))
            if attempt.pilot_pass_id is not None:
                grant = session.get(PilotPass, attempt.pilot_pass_id)
                if pilot_pass.describe(session, grant, completed_at)['status'] != 'active':
                    failed(session, row, 'pilot_pass_inactive')
                    return
            row.result = {**row.result, 'completion': completion_result(row)}
            attempt.completed_at = completed_at
            if review and not row.hint_count:
                learning_review.count(session, uid, 'independent_successes')
