"""Reviewed card situations and text-free account counters."""

from sqlalchemy.dialects.postgresql import insert

from app.db.models import LearningReviewStats
from app.db.postgres import session_scope

LESSON = 'card-review'
QUEUE_PREFIX = 'review_v1_'

# Eligibility follows a reviewed source and version, independent of the learner's saved wording.
SITUATIONS = {
    ('cafe', 'iced-latte', 1): 'hot-tea',
    ('cafe', 'iced-latte', 2): 'hot-tea',
    ('directions', 'library-location', 1): 'train-station',
}

VARIANTS = {
    'hot-tea': {
        'scene': '카페', 'role': '카페 점원',
        'line': 'What can I get you?', 'goal': '따뜻한 차 한 잔을 주문해 보세요.',
        'success': '따뜻한 차 주문이 전달됐어요.',
        'action': 'order_hot_tea', 'example': 'A cup of hot tea, please.',
        'criteria': ('Accept English that orders hot tea, with or without a quantity of one. '
                     'Tea without a temperature is ambiguous unless the learner specifies a conventionally hot tea. '
                     'Reject a different drink, iced tea, or merely describing tea. Accept equivalent short requests.'),
    },
    'train-station': {
        'scene': '길 찾기', 'role': '지나가는 사람',
        'line': 'Can I help you?', 'goal': '기차역이 어디인지 또는 어떻게 가는지 물어보세요.',
        'success': '기차역을 찾는 질문이 전달됐어요.',
        'action': 'ask_train_station', 'example': 'How do I get to the train station?',
        'criteria': ('Accept English asking for the train station location or directions to it. '
                     'Reject asking about the library or another destination, and mentioning the station without a request. '
                     'Accept equivalent short requests.'),
    },
}


def review_definition(card):
    src = card.source
    prompt = src.get('review_prompt')
    if src.get('level', 1) > 1 and src.get('question_id') and prompt:
        return {'lesson_id': LESSON, 'variant_id': 'generated-question', 'version': 1,
                'title': '표현 카드 말하기 복습', 'scene': card.notes['situation'], 'role': prompt['role'],
                'line': prompt['line'], 'goal': card.notes['meaning'], 'success': '질문에 맞게 답했어요.',
                'action': 'answer_question', 'criteria': ' '.join(prompt['criteria']),
                'examples': [], 'hints': [{'label': '문장 시작', 'lang': 'en', 'text': card.expression}]}
    variant_id = SITUATIONS.get((src.get('lesson_id'), src.get('id'), src.get('version')))
    if src.get('kind') != 'example' or not variant_id:
        return None
    situation = VARIANTS[variant_id]
    example = situation['example']
    return {key: value for key, value in situation.items() if key != 'example'} | {
        'lesson_id': LESSON, 'variant_id': variant_id, 'version': 1, 'title': '표현 카드 말하기 복습',
        'examples': [example], 'hints': [{'label': '예문', 'lang': 'en', 'text': example}],
    }


def count(session, uid, field):
    statement = insert(LearningReviewStats).values(user_id=uid, **{field: 1})
    counter = getattr(LearningReviewStats, field)
    session.execute(statement.on_conflict_do_update(index_elements=['user_id'], set_={field: counter + 1}))


def visit(uid):
    with session_scope() as session:
        count(session, uid, 'library_visits')
    return {'recorded': True}
