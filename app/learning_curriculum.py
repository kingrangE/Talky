"""Reviewed multi-turn scenes for the open curriculum."""
from app import learning_stage_two as cafe

QUEUE_PREFIX = 'course_v1_'


def question(action, label, line, goal, hint, *criteria):
    return {**cafe.question(line, goal, hint, action), 'label': label, 'criteria': list(criteria)}


def lesson(lesson_id, title, scene, role, goal, success, *prompts):
    questions = {p['actions'][0]: p for p in prompts}
    return dict(lesson_id=lesson_id, version=1, title=title, scene=scene, role=role, goal=goal, success=success,
                question_order=list(questions), questions=questions)


STATION = lesson('station-trip', '기차 운행 취소에 대응하기', '기차역', '역무원',
    '열차가 취소됐어요. 대체편을 요청하고 도착 시간에 맞는 편을 골라요.', '예상 밖 상황에서 이동 계획을 바꿨어요!',
    question('alternative', '대체편 요청', 'Your train to York has been cancelled. How can I help?',
             '요크로 갈 다른 방법을 역무원에게 물어보세요.', 'Is there another …?',
             'Requests an alternative route, train, or other transport after the cancellation. A destination or complaint alone is insufficient.'),
    question('connection', '시간에 맞는 편 선택', 'The bus gets in at ten. The next train arrives at noon. You need to arrive before eleven. Which works for you and why?',
             '11시 전에 도착할 수 있는 편을 고르고 시간상 이유를 설명해 보세요.', 'I’ll take … so I can …',
             'Chooses the bus or unambiguously chooses the earlier service.',
             'Explains that this service meets the deadline or that the later train would be too late.'))
HOTEL = lesson('hotel-change', '호텔에서 경험을 나누고 되묻기', '호텔 프런트', '호텔 직원',
    '지난 숙박 경험을 설명하고 제안받은 객실이 맞을지 확인해요.', '경험과 영향을 전하고 필요한 정보를 되물었어요!',
    question('experience', '경험과 영향 설명', 'What happened during your last hotel stay, and how did it affect you?',
             '지난 숙박 중 있었던 일과 그 일이 본인에게 미친 영향을 말해 보세요.', 'Last time …, so I …',
             'Describes a concrete event or condition in the stay. The question already sets the hotel context, so the answer need not repeat it.',
             'Describes a related personal effect or reaction, beyond repeating what happened.'),
    question('followup_room', '관련 후속 질문', 'I can offer you a room facing the courtyard. What would you like to know before changing rooms?',
             '객실 변경을 결정하기 전에 새 방의 구체적인 조건 한 가지를 질문해 보세요.', 'Could you tell me whether …?',
             'Asks a specific question about the offered room or conditions of the change, such as noise, facilities or cost. A yes, thanks, or request to switch alone is insufficient.'))
COMMUNITY = lesson('community-plan', '주민 모임에서 의견 조율하기', '주민 회의', '모임 진행자',
    '한정된 예산에서 의견을 제시하고 우려를 반영해 실행에 합의해요.', '선택의 이유를 설명하고 절충안과 역할을 정했어요!',
    question('proposal', '의견과 이유 제시', 'We can fund either a garden or a reading corner. Which should we choose for our neighborhood, and why?',
             '정원과 독서 공간 중 하나를 고르고 주민에게 어떤 이점이 있는지 말해 보세요.', 'I’d choose … because …',
             'Clearly favors either the garden or the reading corner, including natural equivalents.',
             'Gives a distinct relevant reason that supports the chosen option, not a circular preference.'),
    question('compromise', '우려를 반영한 절충안', 'Some neighbors worry about the cost. How could we adjust the project and still make it useful?',
             '비용을 줄일 구체적인 조정안과 그래도 지킬 수 있는 이점을 제안해 보세요.', 'We could … and still …',
             'Proposes a concrete way to cut costs, such as phasing, sharing, volunteers or donated supplies. Using donated seeds is a concrete cost reduction.',
             'Names a useful outcome that remains possible after the change. For example, “still grow food for the neighborhood” is a preserved benefit.'),
    question('agreement', '합의와 역할 분담', 'We can start small. I can find volunteers. Does that work, and what will you do next?',
             '계획에 동의하는지 밝히고 직접 맡을 다음 행동을 정해 보세요.', 'That works. I’ll …',
             'Explicitly accepts the plan or offers a workable conditional agreement.',
             'Commits to a concrete next action by the learner, beyond accepting the plan.'))

LESSONS = {item['lesson_id']: item for item in (STATION, HOTEL, COMMUNITY)}
STAGES = (cafe.LESSON, *LESSONS)
