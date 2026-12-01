from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import learning, learning_evaluation, learning_stage_two as stage_two
from app.agents.nodes import stt
from app.api import app
from app.db.models import LearningRecommendation, LearningTurn
from test_learning import CHECK, TRANSCRIPT, WAV, advance, cafe, process, receipt, spoken, start


CAFE_OK = stage_two.Evidence('cafe', 'order_drink', True, False)
CHECK_OK = stage_two.Evidence(CHECK, 'order_dessert', True, False)
CAFE_HELP = stage_two.Evidence('cafe', 'order_drink', True, True)
CHECK_HELP = stage_two.Evidence(CHECK, 'order_dessert', True, True)
CAFE_MISS = stage_two.Evidence('cafe', 'order_drink', False, False)


@pytest.mark.parametrize('evidence, followup, expected', [
    ([], False, 'basic'), ([CAFE_OK], True, 'basic'), ([CAFE_OK, CAFE_OK], True, 'basic'),
    ([CAFE_OK, CHECK_OK], False, 'basic'), ([CAFE_OK, CHECK_OK], True, 'challenge'),
    ([CAFE_HELP, CHECK_HELP], False, 'help'), ([CAFE_MISS, CAFE_MISS], False, 'help'),
    ([CAFE_HELP, CHECK_HELP, CAFE_OK, CHECK_OK], True, 'basic'),
    ([CAFE_OK, CAFE_OK, CAFE_MISS, CAFE_OK, CHECK_OK], True, 'basic'),
])
def test_recommendation_rules(evidence, followup, expected):
    result = stage_two.recommend(evidence, followup)
    assert result['recommended'] == expected
    assert result['rule_version'] == 1 and result['reason']
    assert stage_two.template('old-template')['variant'] == 'basic'


def test_combined_question_preserves_either_reported_action():
    definition = stage_two.template('challenge')
    assert stage_two.next_question(definition, []) == 'both'
    assert stage_two.next_question(definition, ['choose_serving']) == 'size'
    assert stage_two.next_question(definition, ['choose_size']) == 'serving'
    assert stage_two.next_question(definition, ['choose_serving', 'choose_size']) is None


def stage_one(owner, monkeypatch, *, answer=False):
    advance(owner, monkeypatch, 'cafe', TRANSCRIPT)
    advance(owner, monkeypatch, 'shop', 'How much is this hat?')
    advance(owner, monkeypatch, 'directions', 'Where is the library?')
    check = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    assert owner.get(check).json()['next_course'] is None
    if answer:
        spoken(monkeypatch, 'choose_serving', 'I will eat it here.')
        assert owner.put(receipt(check) + '?followup=true', content=WAV).status_code == 200
        process('learning')
        assert owner.get(check).json()['next_course']['recommended'] == 'challenge'
    else:
        assert owner.put(check + '/followup/skip').json()['next_course']['recommended'] == 'basic'
    return check


def judgement(monkeypatch, transcript, *, size=None, serving=None, uncertain=False, stt_uncertain=False):
    monkeypatch.setattr(stt, 'transcribe_conversation', lambda *_a, **_kw: (transcript, 'en', stt_uncertain))
    monkeypatch.setattr(learning_evaluation, 'get_structured_llm', lambda schema, **_kw: SimpleNamespace(
        invoke=lambda _messages: schema(size=size, serving=serving, uncertain=uncertain)))


@pytest.mark.parametrize('variant, first', [('help', 'size'), ('basic', 'size'), ('challenge', 'both')])
def test_stage_two_paths_and_question_fencing(cafe, monkeypatch, variant, first):
    owner, other, scope, _ = cafe
    choose = '/api/learning/stage-two/selection'
    assert owner.put(choose, json={'variant': variant}).status_code == 200
    check = stage_one(owner, monkeypatch, answer=variant == 'challenge')
    assert owner.put(choose, json={'variant': 'other'}).status_code == 422
    assert owner.put(choose, json={'variant': variant}).json()['selected'] == variant
    key1, key2 = uuid4(), uuid4()
    with TestClient(app, cookies=owner.cookies) as second, ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(start, client, key, stage_two.LESSON) for client, key in ((owner, key1), (second, key2))]
        path, same = [job.result() for job in jobs]
        assert same == path
        detail = second.get(path).json()
        assert (detail['variant'], detail['question_id']) == (variant, first)
        assert other.get(path).status_code == 404
        assert stage_two.QUESTIONS['serving']['line'] not in str(detail)
        assert second.put(choose, json={'variant': 'challenge' if variant != 'challenge' else 'help'}).json()['active_variant'] == variant
        assert start(owner, key2, stage_two.LESSON) == path
        if variant == 'help':
            assert owner.put(path + '/hints/1?question=size').json()['hints'][0]['label'] == '문장 시작'

        url = receipt(path)
        judgement(monkeypatch, 'A large cup please.', size='large', stt_uncertain=True)
        assert owner.put(url, content=WAV).status_code == 409
        submission = url + f'?question={first}'
        result = owner.put(submission, content=WAV).json()
        assert result['question_id'] == first and result['status'] == 'queued'
        assert second.put(submission, content=WAV).json() == result
        assert second.put(receipt(path) + f'?question={first}', content=WAV).status_code == 409
        with scope() as session:
            row = session.scalar(select(LearningTurn).where(LearningTurn.question_id == first))
            assert row.status == 'stage2_v1_queued'
        process('learning')
        assert second.get(path).json()['turn']['status'] == 'confirm'
        assert owner.put(url + '/confirmation', json={'accept': True}).json()['status'] == 'queued'
        process('learning')
        detail = second.get(path).json()
        assert detail['completed_actions'] == ['사이즈 전달']
        if variant != 'help':
            assert detail['question_id'] == 'serving' and detail['turn'] is None
            assert second.get(path + f'/clerk-audio?question={first}').status_code == 409
            assert second.put(receipt(path) + f'?question={first}', content=WAV).status_code == 409
            assert owner.put(submission, content=WAV).json()['result']['question_changed']
            judgement(monkeypatch, 'I will take it with me.', serving='take it with me')
            assert second.put(receipt(path) + '?question=serving', content=WAV).status_code == 200
            process('learning')
        detail = owner.get(path).json()
        assert detail['completed'] and detail['question_id'] is None and detail['variant'] == variant
        assert detail['completion'] == ('assisted' if variant == 'help' else 'independent')
        assert owner.get(check).json()['stage_completion'] == detail['stage_completion']
        assert owner.get('/api/learning').json()['next_course']['result_id'] == detail['id']
        assert start(owner, key1, stage_two.LESSON) == path
        retry = start(second, lesson=stage_two.LESSON)
        assert retry != path and second.get(retry).json()['variant'] != variant


def test_failed_recommendation_preserves_selection_and_falls_back(cafe, monkeypatch):
    owner, _, scope, _ = cafe
    stage_one(owner, monkeypatch, answer=True)
    def fail(*_args):
        raise RuntimeError('fixture')
    monkeypatch.setattr(stage_two, 'recommend', fail)
    home = '/api/learning'
    assert owner.get(home).json()['next_course']['recommended'] == 'basic'
    assert owner.put(home + '/stage-two/selection', json={'variant': 'help'}).json()['selected'] == 'help'
    assert owner.get(home).json()['next_course']['selected'] == 'help'
    with scope() as session:
        session.scalar(select(LearningRecommendation)).selected = 'removed-template'
    path = start(owner, lesson=stage_two.LESSON)
    assert owner.get(path).json()['variant'] == 'basic'


def test_two_tabs_can_race_different_selections_and_start(cafe, monkeypatch):
    owner, _, _, _ = cafe
    stage_one(owner, monkeypatch)
    keys = [uuid4(), uuid4()]

    def choose_and_start(client, variant, key):
        assert client.put('/api/learning/stage-two/selection', json={'variant': variant}).status_code == 200
        response = client.put(f'/api/learning/starts/{key}', json={'lesson': stage_two.LESSON, 'variant': variant})
        assert response.status_code == 200
        return '/api/learning/attempts/' + response.json()['id'], response.json()['variant']

    with TestClient(app, cookies=owner.cookies) as second, ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(choose_and_start, owner, 'help', keys[0])
        two = pool.submit(choose_and_start, second, 'challenge', keys[1])
        path, variant = one.result()
        assert two.result() == (path, variant)
        assert variant in ('help', 'challenge')
        assert start(second, keys[1], stage_two.LESSON) == path
        assert owner.get('/api/learning').json()['next_course']['active_variant'] == variant


def test_stale_tab_starts_displayed_variant_and_replays_frozen_attempt(cafe, monkeypatch):
    owner, _, _, _ = cafe
    stage_one(owner, monkeypatch)
    selection = '/api/learning/stage-two/selection'
    first, second = [f'/api/learning/starts/{uuid4()}' for _ in range(2)]

    def choose(variant):
        return {'lesson': stage_two.LESSON, 'variant': variant}

    assert owner.put(selection, json={'variant': 'challenge'}).json()['selected'] == 'challenge'
    with TestClient(app, cookies=owner.cookies) as tab:
        assert tab.put(selection, json={'variant': 'help'}).json()['selected'] == 'help'
        original = owner.put(first, json=choose('challenge')).json()
        assert original['variant'] == 'challenge' and original['question_id'] == 'both'
        other = tab.put(second, json=choose('help')).json()
        replay = owner.put(first, json=choose('help')).json()
        assert (other['id'], other['variant']) == (replay['id'], replay['variant']) == (original['id'], 'challenge')
        assert tab.get('/api/learning').json()['next_course']['selected'] == 'help'


def test_late_hint_cannot_reclassify_a_pending_success(cafe, monkeypatch):
    owner, _, _, _ = cafe
    stage_one(owner, monkeypatch)
    key = uuid4()
    opened = owner.put(f'/api/learning/starts/{key}', json={'lesson': stage_two.LESSON, 'variant': 'help'}).json()
    path = '/api/learning/attempts/' + opened['id']
    judgement(monkeypatch, 'I would like medium.', size='medium')
    submitted = receipt(path) + '?question=size'
    assert owner.put(submitted, content=WAV).json()['hints_used'] == 0
    with TestClient(app, cookies=owner.cookies) as tab:
        assert tab.put(path + '/hints/1?question=size').status_code == 200
        process('learning')
        result = tab.get(path).json()
        assert result['completion'] == 'independent' and result['turn']['hints_used'] == 0
        assert tab.put(submitted, content=WAV).json()['hints_used'] == 0
        replay = owner.put(f'/api/learning/starts/{key}', json={'lesson': stage_two.LESSON, 'variant': 'help'}).json()
        assert replay['id'] == result['id'] and replay['completion'] == 'independent'


@pytest.mark.parametrize('variant, first', [('basic', 'size'), ('challenge', 'both')])
def test_hints_follow_each_submission_and_preserve_prior_assistance(cafe, monkeypatch, variant, first):
    owner, _, _, _ = cafe
    stage_one(owner, monkeypatch)
    opened = owner.put(f'/api/learning/starts/{uuid4()}', json={'lesson': stage_two.LESSON, 'variant': variant}).json()
    path = '/api/learning/attempts/' + opened['id']
    with TestClient(app, cookies=owner.cookies) as tab:
        judgement(monkeypatch, 'I like the music.')
        first_url = receipt(path) + f'?question={first}'
        assert owner.put(first_url, content=WAV).json()['hints_used'] == 0
        assert tab.put(path + f'/hints/1?question={first}').status_code == 200
        process('learning')
        assert tab.get(path).json()['completed_actions'] == []
        assert owner.put(first_url, content=WAV).json()['hints_used'] == 0

        judgement(monkeypatch, 'I would like a large.', size='large')
        assert owner.put(receipt(path) + f'?question={first}', content=WAV).json()['hints_used'] == 1
        process('learning')
        advanced = tab.get(path).json()
        assert advanced['question_id'] == 'serving' and advanced['completed_actions'] == ['사이즈 전달']
        assert advanced['hints'] == []
        assert owner.put(path + f'/hints/1?question={first}').status_code == 409

        judgement(monkeypatch, 'I will take it with me.', serving='take it with me')
        assert tab.put(receipt(path) + '?question=serving', content=WAV).json()['hints_used'] == 0
        assert owner.put(path + '/hints/1?question=serving').status_code == 200
        process('learning')
        result = tab.get(path).json()
        assert result['completed_actions'] == ['사이즈 전달', '포장 여부 전달']
        assert result['turn']['hints_used'] == 0 and result['completion'] == 'assisted'
