"""Reviewed cafe variants and the deterministic first recommendation rule."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

LESSON = 'cafe-stage-two'
QUEUE_PREFIX = 'stage2_v1_'
Variant = Literal['help', 'basic', 'challenge']
LABELS = {'help': '도움', 'basic': '기본', 'challenge': '도전'}
ACTION_LABELS = {'choose_size': '사이즈 전달', 'choose_serving': '포장 여부 전달'}
RECENT_LIMIT = 4
RULE_VERSION = 1
DEFAULT_REASON = '비슷한 장면의 근거가 아직 충분하지 않아 질문을 하나씩 연습해요.'


def question(line, goal, hint, *actions):
    return {'line': line, 'goal': goal, 'actions': list(actions),
            'hints': [{'label': '문장 시작', 'text': hint, 'lang': 'en'}]}


QUESTIONS = {
    'size': question('What size would you like?', '원하는 음료 사이즈를 영어로 알려 주세요.',
                     'I’d like a …', 'choose_size'),
    'serving': question('Is that for here or to go?', '매장에서 마실지 포장할지 영어로 알려 주세요.',
                        'I’ll have it …', 'choose_serving'),
    'both': question('What size would you like, and is that for here or to go?',
                     '음료 사이즈와 매장 이용 또는 포장 여부를 한 번에 알려 주세요.',
                     'A …, and I’ll have it …', 'choose_size', 'choose_serving'),
}

VARIANTS = {'help': ('size',), 'basic': ('size', 'serving'), 'challenge': ('both', 'size', 'serving')}


def template(variant):
    variant = variant if variant in VARIANTS else 'basic'
    keys = VARIANTS[variant]
    return {'lesson_id': LESSON, 'version': 1, 'variant': variant, 'title': '카페에서 주문 마무리하기',
            'scene': '카페', 'role': '카페 점원', 'goal': '점원의 질문에 답해 음료 주문을 마무리해요.',
            'success': '2단계 첫 카페 수업을 완료했어요!',
            'question_order': list(keys), 'questions': {key: QUESTIONS[key] for key in keys}}


def next_question(definition, actions):
    for key in definition['question_order']:
        prompt = definition['questions'][key]
        if key == 'both' and actions:
            continue
        if any(action not in actions for action in prompt['actions']):
            return key
    return None


def validate_catalog():
    for key, prompt in QUESTIONS.items():
        if not prompt['line'].strip() or not prompt['goal'].strip() or not prompt['hints'][0]['text'].strip():
            raise ValueError(f'Incomplete stage two question: {key}')
        if set(prompt['actions']) - ACTION_LABELS.keys():
            raise ValueError(f'Unknown stage two action: {key}')
    expected = {'help': ['choose_size'], 'basic': list(ACTION_LABELS), 'challenge': list(ACTION_LABELS)}
    for variant, required in expected.items():
        definition = template(variant)
        opening = definition['questions'][next_question(definition, [])]['actions']
        if opening != (required if variant == 'challenge' else ['choose_size']):
            raise ValueError(f'Invalid opening question: {variant}')
        actions = {action for prompt in definition['questions'].values() for action in prompt['actions']}
        if actions != set(required) or next_question(definition, required) is not None:
            raise ValueError(f'Invalid completion actions: {variant}')


validate_catalog()


@dataclass(frozen=True)
class Evidence:
    scene: str
    action: str
    achieved: bool
    assisted: bool


def recommend(evidence: Sequence[Evidence], serving_answered: bool) -> dict:
    recent = evidence[:RECENT_LIMIT]
    independent = [item for item in recent if item.achieved and not item.assisted]
    assisted = [item for item in recent if item.assisted]
    repeated_misses = [item for item in recent if not item.achieved and sum(
        not other.achieved and other.action == item.action for other in recent) >= 2]
    challenge = len({item.scene for item in independent}) >= 2 and serving_answered
    help_needed = len(assisted) >= 2 or bool(repeated_misses)
    if challenge and not help_needed:
        variant, reason = 'challenge', '두 장면에서 도움 없이 주문했고 포장 여부 질문에도 답했어요.'
        actions = [item.action for item in independent] + ['choose_serving']
    elif help_needed and not challenge:
        variant, reason = 'help', '도움이 필요했던 답변이 반복되어 사이즈 한 가지부터 연습해요.'
        actions = [item.action for item in assisted + repeated_misses]
    else:
        variant = 'basic'
        reason = '도움이 필요한 답변과 혼자 해낸 답변이 함께 있어 질문을 하나씩 연습해요.' if challenge else DEFAULT_REASON
        actions = [item.action for item in recent]
    return {'rule_version': RULE_VERSION, 'recommended': variant, 'reason': reason,
            'actions': list(dict.fromkeys(actions))}
