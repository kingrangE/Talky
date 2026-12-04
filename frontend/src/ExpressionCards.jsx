import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';

const route = '/learning/cards';

function storedRequest(key, value) {
  try {
    if (value === undefined) return window.sessionStorage.getItem(key);
    if (value === null) window.sessionStorage.removeItem(key);
    else window.sessionStorage.setItem(key, value);
  } catch {
    // The mounted button retains the request when browser storage is unavailable.
  }
}

function request(signal, path, options) {
  return withDeadline(signal, 8000, scoped => api(path, { ...options, signal: scoped }));
}

export function SaveExpression({ attemptId, source, onSaved }) {
  const [saved, setSaved] = useState(source.saved_id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const scope = useRef(null);
  const pendingSave = useRef(null);
  const storageKey = `talky:card-save:${attemptId}:${source.kind}:${source.id}`;
  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    return () => controller.abort();
  }, []);
  function clearSave() {
    pendingSave.current = null;
    storedRequest(storageKey, null);
  }

  useEffect(() => {
    setSaved(source.saved_id);
    if (source.saved_id && !busy) clearSave();
  }, [source]);

  async function save() {
    const { signal } = scope.current;
    setBusy(true);
    setError('');
    const requestId = pendingSave.current ?? storedRequest(storageKey) ?? crypto.randomUUID();
    pendingSave.current = requestId;
    storedRequest(storageKey, requestId);
    try {
      const card = await request(signal, route, {
        ...json('POST', { attempt_id: attemptId, kind: source.kind, source_id: source.id }),
        headers: { 'Idempotency-Key': requestId },
      });
      if (!signal.aborted) {
        clearSave();
        setSaved(card.id);
        onSaved();
      }
    } catch (err) {
      if (!signal.aborted) {
        if (err.status === 410 || err.status === 409) {
          clearSave();
          onSaved();
        }
        setError(err.message);
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return <div className="learn-card-save">
    <button type="button" className="learn-secondary" disabled={busy || Boolean(saved)} onClick={save}>
      {saved ? '저장됨' : busy ? '저장 중…' : '표현 카드로 저장'}
    </button>
    <span className="sr-only" role="status">{saved ? '표현 카드에 저장됨' : busy ? '표현 카드 저장 중' : ''}</span>
    {error && <p role="alert" className="learn-error">{error}</p>}
  </div>;
}

export default function ExpressionCards({ cardId, onSelect, onReview, onBack }) {
  const [cards, setCards] = useState(null);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [deleteError, setDeleteError] = useState('');
  const [reviewError, setReviewError] = useState('');
  const scope = useRef(null);
  const reading = useRef(null);
  const removing = useRef(false);
  const reviewKey = useRef(null);
  const heading = useRef(null);
  const current = cards?.find(card => card.id === cardId);

  async function refresh() {
    if (removing.current) return;
    reading.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    const { signal } = controller;
    setLoadError('');
    try {
      const list = await request(signal, route);
      if (signal.aborted) return;
      setCards(list);
    } catch (err) {
      if (!signal.aborted) setLoadError(err.message);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    void refresh();
    window.addEventListener('focus', refresh);
    return () => {
      window.removeEventListener('focus', refresh);
      reading.current?.abort();
      controller.abort();
    };
  }, []);

  useEffect(() => { heading.current?.focus(); }, [current?.id]);
  useEffect(() => { if (cards && cardId && !current) onSelect(null); }, [cards, cardId]);

  async function review(card) {
    const storageKey = `talky:card-review:${card.id}`;
    const id = (reviewKey.current?.card === card.id && reviewKey.current.id) ||
      storedRequest(storageKey) || crypto.randomUUID();
    reviewKey.current = { card: card.id, id };
    storedRequest(storageKey, id);
    const { signal } = scope.current;
    setBusy(true);
    setReviewError('');
    try {
      const attempt = await request(signal, `${route}/${card.id}/reviews/${id}`, { method: 'PUT' });
      if (!signal.aborted) {
        if (attempt.review_card_id !== card.id) throw new Error('말하기 상황을 불러오지 못했어요. 다시 시도해 주세요.');
        reviewKey.current = null;
        storedRequest(storageKey, null);
        onReview(attempt.id);
      }
    } catch (err) {
      if (!signal.aborted) {
        setReviewError(err.message);
        if (err.status === 409) {
          reviewKey.current = null;
          storedRequest(storageKey, null);
        }
        if (err.status === 404 || err.status === 409) void refresh();
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function remove(card) {
    if (removing.current) return;
    const { signal } = scope.current;
    removing.current = true;
    reading.current?.abort();
    setBusy(true);
    setDeleteError('');
    try {
      await request(signal, `${route}/${card.id}`, { method: 'DELETE' });
      if (!signal.aborted) setCards(list => list.filter(item => item.id !== card.id));
    } catch (err) {
      if (!signal.aborted) {
        if (err.status === 404) setCards(list => list.filter(item => item.id !== card.id));
        else setDeleteError(err.message);
      }
    } finally {
      removing.current = false;
      if (!signal.aborted) {
        setBusy(false);
        void refresh();
      }
    }
  }

  return <section className="learning learn-library">
    <button className="learn-back" onClick={onBack}>‹ 회화 학습</button>
    <h1 ref={!current ? heading : null} className="learn-title" tabIndex={-1}>내 표현 카드</h1>
    {!cards && !loadError && <p role="status">표현 카드를 불러오고 있어요…</p>}
    {loadError && <div role="alert"><p className="learn-error">{loadError}</p>
      <button className="learn-secondary" disabled={busy} onClick={refresh}>다시 불러오기</button></div>}
    {deleteError && <p role="alert" className="learn-error">{deleteError}</p>}
    {reviewError && <p role="alert" className="learn-error">{reviewError}</p>}
    {current ? <article className="learn-card learn-body">
      <button className="learn-back" disabled={busy} onClick={() => { onSelect(null); setDeleteError(''); setReviewError(''); }}>‹ 카드 목록</button>
      <h2 ref={heading} tabIndex={-1} lang="en">{current.expression}</h2>
      <dl>
        <dt>{current.source.question_id ? '말하기 목표' : '한국어 뜻'}</dt><dd>{current.meaning}</dd>
        <dt>언제 써요?</dt><dd>{current.usage}</dd>
        <dt>상황</dt><dd>{current.situation}</dd>
        <dt>바꿔 말하기</dt><dd>{current.variation}</dd>
        <dt>출처</dt><dd>{current.source.title} · {current.source.question_id ? '문장 시작 표현' : current.source.kind === 'example' ? '예문' : '결과 표현'}</dd>
      </dl>
      <div className="learn-actions">
        {current.review_available && <button className="learn-action" disabled={busy} onClick={() => review(current)}>
          {busy && !removing.current ? '상황 준비 중…' : '상황 보고 말해보기'}
        </button>}
        <button className="learn-secondary" disabled={busy} onClick={() => remove(current)}>{busy && removing.current ? '삭제 중…' : '카드 삭제'}</button>
      </div>
    </article> : cards && (cards.length ? <ul className="learn-card learn-body learn-card-list">
      {cards.map(card => <li key={card.id}><button className="learn-secondary"
        onClick={() => { setDeleteError(''); setReviewError(''); onSelect(card.id); }}><strong lang="en">{card.expression}</strong>
        <small>{card.meaning}</small></button></li>)}
    </ul> : <p className="learn-card learn-body" role="status">아직 저장한 표현 카드가 없어요.</p>)}
  </section>;
}
