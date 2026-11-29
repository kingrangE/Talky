from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.db.models import LearningAttempt
from app.learning_cards import key_for
from test_learning import CHECK, TRANSCRIPT, VERDICT, WAV, advance, cafe, legacy_attempt, model, process, receipt, spoken, start


CARDS = '/api/learning/cards'
NOTES = {'meaning': '아이스 라테 한 잔 주세요.', 'usage': '공손하게 음료를 주문할 때 써요.',
         'situation': '카페에서 직원이 주문을 물어요.', 'variation': '음료 이름을 바꿔 주문할 수 있어요.'}


def source(path, kind, name):
    return {'attempt_id': path.split('/')[-1], 'kind': kind, 'source_id': name}


def open_example(client, path):
    for level in (1, 2, 3):
        response = client.put(f'{path}/hints/{level}')
        assert response.status_code == 200
    return response.json()


def finish_with_notes(client, monkeypatch, path, expression, notes):
    model(monkeypatch, {**VERDICT, 'suggested_expression': expression, 'expression_notes': notes})
    turn = receipt(path)
    assert client.put(turn, content=WAV).status_code == 200
    process('learning')
    return turn.split('/')[-1]


def test_card_key_is_unicode_nfc_whitespace_and_case_normalized_but_keeps_punctuation():
    assert key_for('  CAFe\u0301   au lait? ') == key_for('Café au lait?') == 'café au lait?'
    assert key_for('Café au lait!') != key_for('Café au lait?')


def test_reviewed_example_is_owned_revealed_idempotent_and_preserves_snapshot(cafe):
    owner, other, scope, _ = cafe
    path = legacy_attempt(owner, scope)
    request = source(path, 'example', 'iced-latte')
    assert owner.post(CARDS, json=request).status_code == 404
    assert owner.post(CARDS, json={**request, 'expression': 'client text'}).status_code == 422
    assert TestClient(app).get(CARDS).status_code == 401
    displayed = open_example(owner, path)
    assert displayed['card_sources'] == [{'kind': 'example', 'id': 'iced-latte', 'hint_index': 2, 'saved_id': None}]
    assert other.post(CARDS, json=request).status_code == 404
    assert owner.post(CARDS, json={**request, 'source_id': 'missing'}).status_code == 404
    with TestClient(app, cookies=owner.cookies) as second, ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(client.post, CARDS, json=request) for client in (owner, second)]
        saved, duplicate = [job.result().json() for job in jobs]
        assert saved == duplicate
        assert owner.get(CARDS).json() == [saved]
        assert second.get(path).json()['card_sources'][0]['saved_id'] == saved['id']
        assert saved['expression'] == displayed['hints'][2]['text']
        assert saved['source']['version'] == 1
        assert saved['meaning'] and saved['usage'] and saved['situation'] and saved['variation']
        item = f'{CARDS}/{saved["id"]}'
        assert other.get(item).status_code == other.delete(item).status_code == 404

        assert second.delete(item).json() == {'deleted': True}
        assert owner.delete(item).status_code == 404
        assert owner.get(CARDS).json() == []
        recreated = owner.post(CARDS, json=request).json()
        assert recreated['id'] != saved['id']
        assert second.delete(item).status_code == 404
        with scope() as session:
            attempt = session.get(LearningAttempt, UUID(path.split('/')[-1]))
            attempt.definition = {**attempt.definition, 'version': 9}
        assert owner.get(f'{CARDS}/{recreated["id"]}').json() == recreated
        assert owner.post(CARDS, json=request).status_code == 404


@pytest.mark.parametrize('notes', [None, 'not an object', {'meaning': '뜻만 있어요.'}, {**NOTES, 'variation': ['잘못된 필드']}])
def test_unusable_feedback_metadata_does_not_interrupt_completion_or_static_save(cafe, monkeypatch, notes):
    owner, _, _, _ = cafe
    path = start(owner)
    open_example(owner, path)
    rid = finish_with_notes(owner, monkeypatch, path, 'Could I have a latte?', notes)
    attempt = owner.get(path).json()
    assert attempt['completed'] and attempt['turn']['result']['suggested_expression'] == 'Could I have a latte?'
    assert 'expression_notes' not in attempt['turn']['result']
    assert all(item['kind'] != 'feedback' for item in attempt['card_sources'])
    assert owner.post(CARDS, json=source(path, 'feedback', rid)).status_code == 404
    assert owner.post(CARDS, json=source(path, 'example', 'iced-latte')).status_code == 200


def test_feedback_snapshots_exact_expression_and_never_copies_transcript(cafe, monkeypatch):
    owner, other, _, _ = cafe
    path = start(owner)
    raw = 'Could I  have a flat white, please?'
    rid = finish_with_notes(owner, monkeypatch, path, raw, NOTES)
    attempt = owner.get(path).json()
    assert attempt['card_sources'] == [{'kind': 'feedback', 'id': rid, 'saved_id': None}]
    request = source(path, 'feedback', rid)
    assert other.post(CARDS, json=request).status_code == 404
    monkeypatch.setattr('app.learning_evaluation.get_structured_llm', lambda *_a, **_kw: pytest.fail('save called a model'))
    saved = owner.post(CARDS, json=request).json()
    assert saved['expression'] == raw and saved['source']['id'] == rid and saved['source']['kind'] == 'feedback'
    assert all(saved[key] == value for key, value in NOTES.items())
    assert TRANSCRIPT not in str(saved) and 'evidence' not in saved
    assert owner.get(CARDS).json() == [saved]
    assert owner.get(path).json()['card_sources'][0]['saved_id'] == saved['id']


def test_normalized_duplicate_keeps_first_source_and_exact_expression(cafe, monkeypatch):
    owner, _, _, _ = cafe
    path = start(owner)
    open_example(owner, path)
    request = source(path, 'example', 'iced-latte')
    first = owner.post(CARDS, json=request).json()
    rid = finish_with_notes(owner, monkeypatch, path, '  CAN I get an iced latte?  ', NOTES)
    assert owner.post(CARDS, json=source(path, 'feedback', rid)).json() == first
    assert owner.get(CARDS).json() == [first]


def test_dessert_source_and_card_library_stay_hidden_until_example_hint(cafe, monkeypatch):
    owner, other, _, _ = cafe
    advance(owner, monkeypatch, 'cafe', TRANSCRIPT)
    advance(owner, monkeypatch, 'shop', 'How much is this hat?')
    advance(owner, monkeypatch, 'directions', 'Where is the library?')
    path = advance(owner, monkeypatch, CHECK, 'Lemon cake, please.')
    expression = 'The strawberry tart, please.'
    request = source(path, 'example', 'strawberry-tart')
    assert expression not in owner.get(path).text and expression not in owner.get(CARDS).text
    assert owner.post(CARDS, json=request).status_code == 404
    spoken(monkeypatch, 'choose_serving', 'I will eat it here.')
    model(monkeypatch, dict(outcome='achieved', action_id='choose_serving', evidence='eat it here',
                           guidance=f'이렇게 말해요. {expression}', suggested_expression=expression, expression_notes=NOTES))
    followup = receipt(path)
    assert owner.put(followup + '?followup=true', content=WAV).status_code == 200
    process('learning')
    assert expression not in owner.get(path).text
    assert expression not in owner.get('/api/learning/turns/' + followup.split('/')[-1]).text
    assert owner.post(CARDS, json=source(path, 'feedback', followup.split('/')[-1])).status_code == 404

    review = start(owner, lesson=CHECK)
    assert expression not in owner.put(review + '/hints/1').text
    assert expression not in owner.put(review + '/hints/2').text
    params = source(review, 'example', 'strawberry-tart')
    assert owner.post(CARDS, json=params).status_code == 404
    assert expression in owner.put(review + '/hints/3').text
    assert owner.post(CARDS, json=params).json()['expression'] == expression
    assert other.get(CARDS).json() == []
