import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';

const endpoint = '/payments/test';
const labels = {
  pending: '결제창 대기', confirming: '승인 확인 중', paid: '승인 완료', canceled: '주문 취소',
  failed: '승인 실패', refunding: '환불 확인 중', refunded: '전액 환불 완료',
};
const canceled = code => ['USER_CANCEL', 'PAY_PROCESS_CANCELED'].includes(code);
export default function TestPayment({ userId }) {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const active = useRef(false);
  const scope = useRef(null);
  const storageKey = 'talky:test-checkout:' + userId;
  const order = info?.latest;

  function request(path, options) {
    return withDeadline(scope.current.signal, 35000, signal => api(endpoint + path, { ...options, signal }));
  }

  function updateOrder(next) {
    setInfo(data => ({ ...data, latest: next }));
    return next;
  }

  async function action(id, verb, body) {
    const result = await request('/orders/' + encodeURIComponent(id) + '/' + verb,
      body ? json('POST', body) : { method: 'POST' });
    return updateOrder(result);
  }

  async function perform(work) {
    if (active.current) return;
    const signal = scope.current.signal;
    active.current = true;
    setBusy(true);
    setError('');
    try { await work(); }
    catch (err) { if (!signal.aborted) setError(err.message || '테스트 주문을 확인하지 못했어요.'); }
    finally {
      if (!signal.aborted) { active.current = false; setBusy(false); }
    }
  }

  async function refresh() {
    const data = await request('');
    const params = new URLSearchParams(location.search);
    const result = params.get('testPayment');
    if (!result) { setInfo(data); return; }
    const id = params.get('checkoutOrder');
    const saved = sessionStorage.getItem(storageKey);
    if (!id || saved !== id || (params.has('orderId') && params.get('orderId') !== id))
      throw new Error('이 브라우저에서 시작한 주문을 확인할 수 없어요. 결제를 시작한 계정으로 돌아가 주세요.');
    if (result === 'success') {
      if (!params.get('paymentKey') || params.get('orderId') !== id || params.get('amount') !== String(data.amount))
        throw new Error('결제 복귀 정보가 일치하지 않아요. 현재 주문을 확인해 주세요.');
      await action(id, 'confirm', { paymentKey: params.get('paymentKey'), amount: data.amount });
    } else if (result === 'fail') {
      await action(id, canceled(params.get('code')) ? 'cancel' : 'fail');
    } else throw new Error('결제 복귀 정보를 확인할 수 없어요.');
    history.replaceState({}, '', '/?learning=1');
    sessionStorage.removeItem(storageKey);
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    active.current = false;
    void perform(refresh);
    return () => controller.abort();
  }, [userId]);

  return <section className="learn-card" aria-label="기존 테스트 주문 결과">
    <h2>기존 테스트 주문 결과</h2>
    {busy && <p role="status">주문을 확인하고 있어요…</p>}
    {order && <p role="status">{labels[order.status] || '상태 확인 필요'}</p>}
    {error && <p role="alert">{error}</p>}
    {error && <button type="button" disabled={busy} onClick={() => perform(refresh)}>주문 다시 확인</button>}
  </section>;
}
