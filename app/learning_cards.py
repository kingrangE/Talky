"""Account-owned snapshots of reviewed hints and eligible learning feedback."""

from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert

from app.db.models import LearningAttempt, LearningCard, LearningCardSave, LearningTurn
from app.db.postgres import session_scope
from app.learning_lesson import CHECK, LESSONS
from app.learning_review import review_definition

CARD_LOCK = 74201983
HANGUL = re.compile(r'[가-힣]')


def plain_text(value):
    return bool(value.strip()) and not any(unicodedata.category(char).startswith('C') for char in value)


class ExpressionNotes(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    meaning: str = Field(max_length=240)
    usage: str = Field(max_length=240)
    situation: str = Field(max_length=240)
    variation: str = Field(max_length=240)

    @field_validator('*')
    @classmethod
    def reviewed_text(cls, value):
        if not plain_text(value) or not HANGUL.search(value):
            raise ValueError('expected plain Korean context')
        return value


def expression_notes(value):
    try:
        return ExpressionNotes.model_validate(value)
    except ValidationError:
        return None


def key_for(expression):
    return unicodedata.normalize('NFC', ' '.join(expression.split()).casefold())


def protected_example(value):
    return isinstance(value, str) and any(key_for(example) in key_for(value) for example in LESSONS[CHECK]['examples'])


EXAMPLES = {
    'cafe': ('iced-latte', (1, 2), 'Can I get an iced latte?', {
        'meaning': '아이스 라테 한 잔 주세요.', 'usage': '원하는 음료를 공손하게 주문할 때 써요.',
        'situation': '카페에서 점원이 주문을 물어봤어요.', 'variation': 'an iced latte 자리에 원하는 음료를 넣어 말해 보세요.',
    }),
    'shop': ('item-price', (1,), 'How much is this?', {
        'meaning': '이건 얼마예요?', 'usage': '가리키거나 들고 있는 물건의 가격을 물을 때 써요.',
        'situation': '상점에서 물건을 살지 결정하기 전에 가격을 물어요.', 'variation': 'this 대신 물건 이름을 넣어 물을 수 있어요.',
    }),
    'directions': ('library-location', (1,), 'Where is the library?', {
        'meaning': '도서관이 어디에 있나요?', 'usage': '찾는 장소의 위치를 물을 때 써요.',
        'situation': '거리에서 지나가는 사람에게 도서관 위치를 물어요.',
        'variation': 'the library 자리에 찾는 장소를 넣어 말해 보세요.',
    }),
    CHECK: ('strawberry-tart', (1,), 'The strawberry tart, please.', {
        'meaning': '딸기 타르트로 주세요.', 'usage': '메뉴를 고른 뒤 짧고 공손하게 말할 때 써요.',
        'situation': '디저트 가게에서 점원이 무엇을 먹을지 물어봤어요.',
        'variation': 'the strawberry tart 자리에 주문할 디저트를 넣어 보세요.',
    }),
}


def example(attempt, hints):
    reviewed = EXAMPLES.get(attempt.lesson)
    if reviewed is None:
        return None
    source_id, versions, expression, notes = reviewed
    if attempt.definition['version'] not in versions:
        return None
    for index, hint in enumerate(hints[:attempt.hint_count]):
        if (hint['label'], hint['lang'], hint['text']) == ('예문', 'en', expression):
            return {'kind': 'example', 'id': source_id, 'hint_index': index, 'expression': hint['text'], 'notes': notes}
    return None


def question_card(attempt, turn):
    question = attempt.definition['questions'].get(turn.question_id)
    result = turn.result or {}
    if not question or result.get('outcome') != 'achieved' or not result.get('question_changed'):
        return None
    actions = result.get('actions', {})
    transcript = turn.transcript or ''
    if not transcript.strip() or not all(actions.get(key) and actions[key] in transcript for key in question['actions']):
        return None
    hint = next((hint['text'] for hint in question['hints'] if hint['lang'] == 'en'), None)
    if not hint or not plain_text(hint) or HANGUL.search(hint) or not re.search('[a-zA-Z]', hint):
        return None
    scene, role = attempt.definition['scene'], attempt.definition['role']
    normalized = key_for(transcript)
    fields = [hint, scene, role, attempt.definition['title'], question['goal'], question['line'], *question['criteria']]
    if any(protected_example(field) or normalized in key_for(field)
           or '<' in field or '>' in field for field in fields):
        return None
    return {'kind': 'feedback', 'id': str(turn.request_id), 'question_id': turn.question_id, 'expression': hint,
            'notes': {'meaning': question['goal'], 'usage': '질문에 답할 때 문장을 시작하는 표현이에요.',
                      'situation': scene, 'variation': '같은 표현에 다른 세부 내용을 붙여 답해 보세요.'},
            'review_prompt': {'role': role, 'line': question['line'], 'criteria': question['criteria']}}


def feedback(attempt, turn):
    if (turn is not None and attempt.level > 1 and turn.question_id and not turn.followup
            and turn.status == 'evaluated' and attempt.review_card_id is None):
        return question_card(attempt, turn)
    if (not attempt.completed_at or attempt.lesson == CHECK or turn is None or turn.followup or turn.question_id
            or turn.status != 'evaluated'):
        return None
    result = turn.result or {}
    if result.get('outcome') != 'achieved' or result.get('action_id') != attempt.definition.get('action'):
        return None
    expression = result.get('suggested_expression')
    notes = expression_notes(result.get('expression_notes'))
    if (not notes or not isinstance(expression, str) or len(expression) > 180 or not plain_text(expression)
            or not re.search(r'[A-Za-z]', expression) or HANGUL.search(expression) or '<' in expression or '>' in expression
            or protected_example(expression)):
        return None
    notes = notes.model_dump()
    transcript = key_for(turn.transcript or '')
    if transcript == key_for(expression):
        return None
    if any(protected_example(value) or (transcript and transcript in key_for(value)) for value in notes.values()):
        return None
    return {'kind': 'feedback', 'id': str(turn.request_id), 'expression': expression, 'notes': notes}


def visible_sources(session, attempt, hints, turn):
    if attempt.level > 1:
        turns = session.scalars(select(LearningTurn).where(
            LearningTurn.user_id == attempt.user_id, LearningTurn.attempt_id == attempt.id,
            LearningTurn.status == 'evaluated', LearningTurn.result['question_changed'].as_boolean().is_(True),
        ).order_by(LearningTurn.created_at, LearningTurn.id))
        sources = [source for row in turns if (source := feedback(attempt, row))]
    else:
        sources = [item for item in (example(attempt, hints), feedback(attempt, turn)) if item]
    if not sources:
        return []
    saved = dict(session.execute(select(LearningCard.expression_key, LearningCard.id).where(
        LearningCard.user_id == attempt.user_id,
        LearningCard.expression_key.in_(key_for(item['expression']) for item in sources),
    )).all())
    return [{key: value for key, value in item.items() if key in ('kind', 'id', 'hint_index')}
            | ({'expression': item['expression']} if attempt.level > 1 else {})
            | {'saved_id': saved.get(key_for(item['expression']))} for item in sources]


def missing():
    return HTTPException(404, '표현 카드 또는 저장할 표현을 찾을 수 없어요.')


def source_for(session, uid, aid, kind, source_id):
    attempt = session.scalar(select(LearningAttempt).where(LearningAttempt.id == aid, LearningAttempt.user_id == uid))
    if attempt is None:
        raise missing()
    if kind == 'example':
        source = example(attempt, attempt.definition.get('hints', []))
    else:
        try:
            receipt = UUID(source_id)
        except ValueError:
            raise missing() from None
        turn = session.scalar(select(LearningTurn).where(LearningTurn.attempt_id == aid, LearningTurn.user_id == uid,
                                                         LearningTurn.request_id == receipt))
        source = feedback(attempt, turn)
    if source is None or source['id'] != source_id:
        raise missing()
    extra = ({'level': attempt.level, 'stage': attempt.definition['stage'], 'question_id': source['question_id'],
              'review_prompt': source['review_prompt']} if 'review_prompt' in source else {})
    return source, {**extra, 'kind': kind, 'id': source_id, 'attempt_id': str(aid), 'lesson_id': attempt.lesson,
                    'version': attempt.definition['version'],
                    'title': attempt.definition.get('title', LESSONS['cafe']['title'])}


def public(card, review_open):
    return {'id': card.id, 'expression': card.expression, **card.notes,
            'source': {key: value for key, value in card.source.items() if key != 'review_prompt'},
            'created_at': card.created_at, 'review_available': review_open or review_definition(card) is not None}


def owned(uid):
    return select(LearningCard).where(LearningCard.user_id == uid)


def card_views(uid):
    review_open = select(LearningAttempt.id).where(
        LearningAttempt.user_id == LearningCard.user_id, LearningAttempt.review_card_id == LearningCard.id,
        LearningAttempt.completed_at.is_(None),
    ).exists()
    return owned(uid).add_columns(review_open)


def lock_cards(session, uid):
    session.execute(text('SELECT pg_advisory_xact_lock(:key, hashtext(:account))'),
                    {'key': CARD_LOCK, 'account': str(uid)})


def save(uid, aid, kind, source_id, request_id):
    digest = sha256(json.dumps([str(aid), kind, source_id]).encode()).hexdigest()
    with session_scope() as session:
        lock_cards(session, uid)
        previous = session.get(LearningCardSave, (uid, request_id))
        if previous is not None:
            if previous.source_digest != digest:
                raise HTTPException(409, '이 저장 요청은 이미 다른 표현에 사용됐어요.')
            view = session.execute(card_views(uid).where(LearningCard.id == previous.card_id)).one_or_none()
            if view is None:
                raise HTTPException(410, '이 요청으로 저장한 카드는 이미 삭제됐어요. 새로 저장할 수 있어요.')
            return public(*view)
        item, source = source_for(session, uid, aid, kind, source_id)
        key = key_for(item['expression'])
        statement = insert(LearningCard).values(user_id=uid, expression_key=key, expression=item['expression'],
                                                notes=item['notes'], source=source)
        session.execute(statement.on_conflict_do_nothing(index_elements=['user_id', 'expression_key']))
        card, review_open = session.execute(card_views(uid).where(LearningCard.expression_key == key)).one()
        session.add(LearningCardSave(user_id=uid, request_id=request_id, source_digest=digest, card_id=card.id))
        return public(card, review_open)


def list_cards(uid):
    with session_scope() as session:
        views = card_views(uid).order_by(LearningCard.created_at.desc(), LearningCard.id.desc())
        return [public(*view) for view in session.execute(views)]


def detail(uid, cid):
    with session_scope() as session:
        view = session.execute(card_views(uid).where(LearningCard.id == cid)).one_or_none()
        if view is None:
            raise missing()
        return public(*view)


def remove(uid, cid):
    with session_scope() as session:
        lock_cards(session, uid)
        if not session.execute(delete(LearningCard).where(LearningCard.id == cid, LearningCard.user_id == uid)).rowcount:
            raise missing()
        return {'deleted': True}
