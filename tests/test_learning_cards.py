from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.db.models import LearningAttempt, LearningCardSave
from app.learning_cards import key_for
from test_learning import CHECK, TRANSCRIPT, VERDICT, WAV, advance, cafe, legacy_attempt, model, process, receipt, spoken, start


CARDS = '/api/learning/cards'
NOTES = {'meaning': '아이스 라테 한 잔 주세요.', 'usage': '공손하게 음료를 주문할 때 써요.',
         'situation': '카페에서 직원이 주문을 물어요.', 'variation': '음료 이름을 바꿔 주문할 수 있어요.'}


def source(path, kind, name):
    return {'attempt_id': path.split('/')[-1], 'kind': kind, 'source_id': name}


def save_card(client, payload, request_id=None):
    return client.post(CARDS, json=payload, headers={'Idempotency-Key': str(request_id or uuid4())})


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
    assert save_card(owner, request).status_code == 404
    assert save_card(owner, {**request, 'expression': 'client text'}).status_code == 422
    assert TestClient(app).get(CARDS).status_code == 401
    displayed = open_example(owner, path)
    assert displayed['card_sources'] == [{'kind': 'example', 'id': 'iced-latte', 'hint_index': 2, 'saved_id': None}]
    assert save_card(other, request).status_code == 404
    assert save_card(owner, {**request, 'source_id': 'missing'}).status_code == 404
    with TestClient(app, cookies=owner.cookies) as second, ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(save_card, client, request) for client in (owner, second)]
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
        recreated = save_card(owner, request).json()
        assert recreated['id'] != saved['id']
        assert second.delete(item).status_code == 404
        with scope() as session:
            attempt = session.get(LearningAttempt, UUID(path.split('/')[-1]))
            attempt.definition = {**attempt.definition, 'version': 9}
        assert owner.get(f'{CARDS}/{recreated["id"]}').json() == recreated
        assert save_card(owner, request).status_code == 404


def test_lost_save_response_replay_cannot_restore_a_deleted_card(cafe):
    owner, other, scope, _ = cafe
    path = start(owner)
    open_example(owner, path)
    payload = source(path, 'example', 'iced-latte')
    request_id = uuid4()
    assert owner.post(CARDS, json=payload).status_code == 422
    assert save_card(owner, payload, 'invalid').status_code == 422
    first = save_card(owner, payload, request_id)
    assert first.status_code == 200
    saved = first.json()
    item = f'{CARDS}/{saved["id"]}'
    with TestClient(app, cookies=owner.cookies) as second:
        assert save_card(second, payload, request_id).json() == saved
        assert second.delete(item).json() == {'deleted': True}
        replay = save_card(owner, payload, request_id)
        assert replay.status_code == 410
        assert saved['expression'] not in replay.text
        assert second.get(CARDS).json() == []
        assert second.get(path).json()['card_sources'][0]['saved_id'] is None
        assert save_card(owner, {**payload, 'source_id': 'other'}, request_id).status_code == 409
        assert save_card(other, payload, request_id).status_code == 404
        new = save_card(owner, payload).json()
        assert new['id'] != saved['id']
        assert second.delete(item).status_code == 404
        assert save_card(second, payload, request_id).status_code == 410
        assert second.get(CARDS).json() == [new]

    other_path = start(other)
    open_example(other, other_path)
    independent = save_card(other, source(other_path, 'example', 'iced-latte'), request_id)
    assert independent.status_code == 200 and independent.json()['id'] != new['id']
    with scope() as session:
        assert set(LearningCardSave.__table__.columns.keys()) == {'user_id', 'request_id', 'source_digest', 'card_id'}
        receipts = session.query(LearningCardSave).filter_by(request_id=request_id).all()
        assert {str(row.card_id) for row in receipts} == {saved['id'], independent.json()['id']}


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
    assert save_card(owner, source(path, 'feedback', rid)).status_code == 404
    assert save_card(owner, source(path, 'example', 'iced-latte')).status_code == 200


def test_feedback_snapshots_exact_expression_and_never_copies_transcript(cafe, monkeypatch):
    owner, other, _, _ = cafe
    path = start(owner)
    raw = 'Could I  have a flat white, please?'
    rid = finish_with_notes(owner, monkeypatch, path, raw, NOTES)
    attempt = owner.get(path).json()
    assert attempt['card_sources'] == [{'kind': 'feedback', 'id': rid, 'saved_id': None}]
    request = source(path, 'feedback', rid)
    assert save_card(other, request).status_code == 404
    monkeypatch.setattr('app.learning_evaluation.get_structured_llm', lambda *_a, **_kw: pytest.fail('save called a model'))
    saved = save_card(owner, request).json()
    assert saved['expression'] == raw and saved['source']['id'] == rid and saved['source']['kind'] == 'feedback'
    assert all(saved[key] == value for key, value in NOTES.items())
    assert TRANSCRIPT not in str(saved) and 'evidence' not in saved
    assert owner.get(CARDS).json() == [saved]
    assert owner.get(path).json()['card_sources'][0]['saved_id'] == saved['id']


@pytest.mark.parametrize(('transcript', 'suggestion', 'reveal'), [
    (TRANSCRIPT, TRANSCRIPT, False),
    (TRANSCRIPT, TRANSCRIPT, True),
    ('Café order: an iced latte, please.', 'CAFE\u0301   ORDER: AN ICED LATTE, PLEASE.', False),
])
def test_full_transcript_copy_is_feedback_but_cannot_be_saved(cafe, monkeypatch, transcript, suggestion, reveal):
    owner, _, _, _ = cafe
    path = start(owner)
    if reveal:
        open_example(owner, path)
    spoken(monkeypatch, 'order_drink', transcript)
    rid = finish_with_notes(owner, monkeypatch, path, suggestion, NOTES)
    state = owner.get(path).json()
    assert state['completed'] and state['turn']['transcript'] == transcript
    assert state['turn']['result']['suggested_expression'] == suggestion
    assert state['turn']['result']['guidance'] == VERDICT['guidance']
    assert [item['kind'] for item in state['card_sources']] == (['example'] if reveal else [])
    assert save_card(owner, source(path, 'feedback', rid)).status_code == 404
    assert owner.get(CARDS).json() == []

    if reveal:
        saved = save_card(owner, source(path, 'example', 'iced-latte'))
        assert saved.status_code == 200 and saved.json()['expression'] == TRANSCRIPT
        assert saved.json()['source']['kind'] == 'example'


def test_normalized_duplicate_keeps_first_source_and_exact_expression(cafe, monkeypatch):
    owner, _, _, _ = cafe
    path = start(owner)
    open_example(owner, path)
    request = source(path, 'example', 'iced-latte')
    first = save_card(owner, request).json()
    spoken(monkeypatch, 'order_drink', 'I would like an iced latte, please.')
    rid = finish_with_notes(owner, monkeypatch, path, '  CAN I get an iced latte?  ', NOTES)
    assert save_card(owner, source(path, 'feedback', rid)).json() == first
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
    assert save_card(owner, request).status_code == 404
    spoken(monkeypatch, 'choose_serving', 'I will eat it here.')
    model(monkeypatch, dict(outcome='achieved', action_id='choose_serving', evidence='eat it here',
                           guidance=f'이렇게 말해요. {expression}', suggested_expression=expression, expression_notes=NOTES))
    followup = receipt(path)
    assert owner.put(followup + '?followup=true', content=WAV).status_code == 200
    process('learning')
    assert expression not in owner.get(path).text
    assert expression not in owner.get('/api/learning/turns/' + followup.split('/')[-1]).text
    assert save_card(owner, source(path, 'feedback', followup.split('/')[-1])).status_code == 404

    review = start(owner, lesson=CHECK)
    assert expression not in owner.put(review + '/hints/1').text
    assert expression not in owner.put(review + '/hints/2').text
    params = source(review, 'example', 'strawberry-tart')
    assert save_card(owner, params).status_code == 404
    assert expression in owner.put(review + '/hints/3').text
    assert save_card(owner, params).json()['expression'] == expression
    assert other.get(CARDS).json() == []
