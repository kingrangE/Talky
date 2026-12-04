from copy import deepcopy
import json

import pytest
from langsmith import get_tracing_context

from app import learning_evaluation, learning_personalization as personalization
from app.learning_stage_two import next_question


MEMBER = [
    {'id': 'own-2', 'user_id': 'learner', 'stage': 4, 'transcript': 'The room was cold. I could not sleep.',
     'outcome': 'achieved'},
    {'id': 'own-1', 'user_id': 'learner', 'stage': 2, 'transcript': 'I do not know what departure means. The train leave at noon.',
     'outcome': 'retry'},
    {'id': 'foreign', 'user_id': 'other', 'stage': 1, 'transcript': 'FOREIGN-PRIVATE'},
]


def goal(stage, difficulty='practice'):
    return {'stage': stage, 'title': f'{stage}번 약속 조율', 'scene': '약속 조율', 'role': '친구',
            'goal': '가능한 요일을 골라요.', 'difficulty': difficulty, 'actions': ['choice'], 'evidence_ids': ['2']}


def question(key, line):
    return {'id': key, 'label': '일정 선택', 'line': line, 'goal': '가능한 요일을 하나 골라 보세요.',
            'criteria': ['choice']}


def verdict(item_id, code=None, reason=None):
    return {'id': item_id, 'status': 'rejected' if code else 'accepted', 'code': code, 'reason': reason}


@pytest.fixture
def provider(monkeypatch):
    calls = []
    options = {'reject_until_exhausted': False, 'duplicate_review': False, 'misbound_review': False, 'timeout': False}

    class Model:
        def __init__(self, schema):
            self.schema = schema

        def invoke(self, messages):
            instructions = messages[0][1]
            payload = json.loads(messages[1][1])['transcript']
            assert get_tracing_context()['enabled'] is False
            assert 'FOREIGN-PRIVATE' not in str(payload)
            calls.append((self.schema, instructions, payload))
            if options['timeout']:
                raise TimeoutError('test timeout')
            task, operation = payload['task'], payload['operation']
            if operation == 'review':
                assert self.schema is personalization.Review
                result = []
                for key, item in payload['candidates'].items():
                    if task == 'report' and key == 'weak_points:1' and item['text'].startswith('도심'):
                        result.append(verdict(key, 'evidence', '이 발화로 도심 이동이 어렵다고 결론 낼 수 없어요.'))
                    elif task == 'goals' and item['difficulty'] == 'stretch':
                        result.append(verdict(key, 'difficulty', '이전 짧은 답변에서 여러 조건 협상 능력은 관찰되지 않았어요.'))
                    elif task == 'lesson' and key == 'q2' and ('dictionary' in item['line'] or options['reject_until_exhausted']):
                        result.append(verdict(key, 'goal_alignment', '이 질문에는 날짜를 선택할 기회가 없어요.'))
                    else:
                        result.append(verdict(key))
                if options['duplicate_review'] and task == 'lesson':
                    result.append(verdict('q1', 'grading_alignment', '기준이 여전히 달라요.'))
                return {'items': [
                    {**item, 'inspected': 'Wrong question.' if options['misbound_review'] and task == 'lesson'
                     else (payload['candidates'].get(item['id'], {}).get('anchor', '') + ' Tuesday works.'
                           if task == 'lesson' else payload['candidates'][item['id']]['anchor'])}
                    for item in result]}
            if task == 'report':
                assert self.schema is personalization.Report
                proposed = {name: [] for name in personalization.Report.model_fields}
                if operation == 'revise':
                    assert set(payload['requested']) == {'weak_points:1', 'recommendations:2'}
                    proposed['weak_points'] = [
                        {'text': '동사 형태를 한 번 더 연습해 보세요.', 'evidence_id': '2', 'quote': 'The train leave'}]
                    return proposed
                proposed['learned'] = [
                    {'text': '잠을 못 잔 영향을 설명했어요.', 'evidence_id': '1', 'quote': 'I could not sleep.'}]
                proposed['weak_points'] = [
                    {'text': '도심 이동을 어려워해요.', 'evidence_id': '2', 'quote': 'The train leave'}]
                proposed['recommendations'] = [
                    {'text': '객실 변경 이유를 말해 보세요.', 'evidence_id': '1', 'quote': 'I could not sleep.',
                     'situation': '호텔에서 불편을 설명할 때', 'example': 'I could not sleep because the room was cold.'},
                    {'text': '자료를 물어보는 연습을 해요.', 'evidence_id': 'foreign', 'quote': 'FOREIGN-PRIVATE',
                     'situation': '도서관에서', 'example': 'Where can I find it?'}]
                proposed['vocabulary'] = [
                    {'text': 'departure의 뜻을 직접 질문했어요.', 'evidence_id': '2', 'term': 'departure',
                     'quote': 'I do not know what departure means.'}]
                proposed['grammar'] = [
                    {'text': '단수 주어에서 leaves를 연습해 보세요.', 'evidence_id': '2', 'quote': 'The train leave'}]
                return proposed
            if task == 'goals':
                assert self.schema is personalization.GoalDraft
                return {'stages': [
                    {**goal(int(key), 'stretch'), 'goal': '세 나라의 여러 조건을 동시에 협상해요.'}
                    if key == '3' and operation == 'draft' else goal(int(key))
                    for key in payload['requested']]}
            assert self.schema is personalization.LessonDraft
            stage = payload['stage_goal']['stage']
            return {'questions': [
                question(key, 'Can you define the word dictionary?' if stage == 2 and key == 'q2' and operation == 'draft'
                         else ('Would Tuesday or Wednesday work for the first meeting?' if key == 'q1'
                               else 'Would Saturday or Sunday work for the second meeting?'))
                for key in payload['requested']]}

    def factory(schema, temperature):
        assert temperature == 0
        return Model(schema)

    monkeypatch.setattr(learning_evaluation, 'get_structured_llm', factory)
    return calls, options


def run_level(provider, *, skip_at=None, user='learner', limit=40):
    calls, _ = provider
    state, steps = None, []
    for _ in range(limit):
        skip = bool(state and skip_at and skip_at(state))
        before = len(calls)
        step = personalization.advance_level(user, 2, MEMBER, state, skip_failed_call=skip)
        assert len(calls) - before <= (0 if skip else 1)
        state = json.loads(json.dumps(step['state']))
        steps.append(state)
        if step['output']:
            return step['output'], steps
    pytest.fail('The level did not reach its bounded terminal state')


def test_independent_reviews_keep_approved_items_and_revise_only_the_rejections(provider):
    output, steps = run_level(provider)
    calls, _ = provider
    assert output['source'] == 'generated' and output['report']['level'] == 1
    assert len(output['lessons']) == 5
    assert [item['lesson_id'] for item in output['lessons']] == [f'level-2-stage-{i}' for i in range(1, 6)]
    assert any(state['task'] == 'goals' and state['issues'].get('3', {}).get('code') == 'difficulty' for state in steps)
    assert any(state['task'] == 'lesson' and state['stage'] == 2 and 'q1' in state['approved']
               and state['issues'].get('q2', {}).get('code') == 'goal_alignment' for state in steps)
    revisions = [data for _, _, data in calls if data['operation'] == 'revise']
    assert [set(row['requested']) for row in revisions] == [{'weak_points:1', 'recommendations:2'}, {'3'}, {'q2'}]
    assert revisions[2]['approved']['q1']['line'] == 'Would Tuesday or Wednesday work for the first meeting?'
    assert revisions[2]['rejected_drafts']['q2']['line'] == 'Can you define the word dictionary?'
    assert output['lessons'][1]['questions']['q1']['line'] == revisions[2]['approved']['q1']['line']
    assert output['lessons'][1]['questions']['q2']['line'].startswith('Would Saturday')
    review = next(data for _, _, data in calls if data['operation'] == 'review' and data['task'] == 'lesson')
    assert review['candidates']['q1']['hints'][0]['text'] == 'I’d go with …'
    assert review['candidates']['q1']['criteria'] == [personalization.CRITERIA['choice']]
    assert review['candidates']['q1']['goal'].endswith('상황에 맞는 선택 하나 말하기예요.')
    assert all('learner' not in str(data) and 'own-' not in str(data) for _, _, data in calls)
    report = output['report']
    assert report['utterances'] == [
        {'evidence_id': row['id'], 'stage': row['stage'], 'quote': row['transcript']} for row in MEMBER[:2]]
    assert report['learned'] == [{'text': '잠을 못 잔 영향을 설명했어요.', 'evidence_id': 'own-2'}]
    assert report['weak_points'] == [{'text': '동사 형태를 한 번 더 연습해 보세요.', 'evidence_id': 'own-1'}]
    assert report['vocabulary'][0]['evidence_id'] == report['grammar'][0]['evidence_id'] == 'own-1'
    assert len(report['recommendations']) == 1 and report['recommendations'][0]['example'] not in [
        item['quote'] for item in report['utterances']]
    assert any(row['code'] == 'evidence' for row in steps[-1]['rejections'])


@pytest.mark.parametrize('force_skip', [False, True])
def test_local_fallback_preserves_accepted_question_and_other_lessons(provider, force_skip):
    _, options = provider
    options['reject_until_exhausted'] = not force_skip
    skip_at = (lambda state: state['task'] == 'lesson' and state['stage'] == 2 and state['revision']) if force_skip else None
    output, steps = run_level(provider, skip_at=skip_at)
    assert output['source'] == 'fallback'
    scene = output['lessons'][1]
    assert scene['questions']['q1']['line'] == 'Would Tuesday or Wednesday work for the first meeting?'
    assert scene['questions']['q2']['line'] == personalization.CONTINUATIONS['choice']
    assert next_question(scene, ['q1', 'q2']) is None
    assert output['lessons'][0]['questions']['q1']['line'].startswith('Would Tuesday')
    assert output['lessons'][4]['questions']['q1']['line'].startswith('Would Tuesday')
    assert steps[-1]['report']['learned']


def test_exhausted_q1_review_does_not_skip_q2_review(provider):
    def skip_first_question(state):
        return (state['task'] == 'lesson' and state['stage'] == 1 and state['phase'] == 'review'
                and 'q1' in state['draft'])

    output, steps = run_level(provider, skip_at=skip_first_question)
    assert output['source'] == 'fallback'
    scene = output['lessons'][0]
    assert scene['questions']['q1']['line'] == personalization.CONTINUATIONS['choice']
    assert scene['questions']['q2']['line'].startswith('Would Saturday')
    assert any(row['item'] == 'q1' and row['code'] == 'unavailable' for row in steps[-1]['rejections'])


@pytest.mark.parametrize('defect', ['duplicate_review', 'misbound_review'])
def test_ambiguous_reviewer_decision_cannot_approve_a_question(provider, defect):
    _, options = provider
    options[defect] = True
    output, steps = run_level(provider)
    assert output['source'] == 'fallback'
    assert any(row['item'] == 'q1' and row['task'] == 'lesson' and row['code'] == 'scene'
               for row in steps[-1]['rejections'])
    assert not any('q1' in state['approved'] for state in steps if state['task'] == 'lesson')


def test_owner_scope_timeout_and_no_model_fallback(provider):
    calls, options = provider
    empty, _ = run_level(provider, user='unknown')
    assert not calls and empty['report']['utterances'] == []
    step = personalization.advance_level('learner', 2, MEMBER)
    state = step['state']
    saved = deepcopy(state)
    assert step['output'] is None
    with pytest.raises(ValueError, match='owner or level'):
        personalization.advance_level('different', 2, MEMBER, state)
    options['timeout'] = True
    with pytest.raises(TimeoutError):
        personalization.advance_level('learner', 2, MEMBER, state)
    assert state == saved
    fallback, _ = run_level(provider, skip_at=lambda _: True, user='unknown')
    assert fallback['source'] == 'fallback'


def test_reviewed_defaults_are_independent_playable_snapshots(provider):
    calls, _ = provider
    output = personalization.fallback_level('learner', 2, MEMBER)
    for lesson in output['lessons']:
        actions = []
        for question_id in lesson['question_order']:
            assert next_question(lesson, actions) == question_id
            actions += lesson['questions'][question_id]['actions']
        assert next_question(lesson, actions) is None
    copy = deepcopy(output)
    output['lessons'][0]['questions'].clear()
    assert personalization.fallback_level('learner', 2, MEMBER) == copy
    assert not calls
