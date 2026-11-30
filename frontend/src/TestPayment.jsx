import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';

const endpoint = '/payments/test';
const labels = {
  pending: '결제창 대기', confirming: '승인 확인 중', paid: '승인 완료', canceled: '주문 취소',
  failed: '승인 실패', refunding: '환불 확인 중', refunded: '전액 환불 완료',
};
const canceled = code => ['USER_CANCEL', 'PAY_PROCESS_CANCELED'].includes(code);
let sdkLoad;

function loadSdk() {
  if (window.TossPayments) return Promise.resolve(window.TossPayments);
  if (!sdkLoad) sdkLoad = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    const fail = () => {
      clearTimeout(timer);
      script.remove();
      sdkLoad = null;
      reject(new Error('테스트 결제창을 불러오지 못했어요. 다시 시도해 주세요.'));
    };
    const timer = setTimeout(fail, 10000);
    script.src = 'https://js.tosspayments.com/v2/standard';
    script.onload = () => {
      clearTimeout(timer);
      if (window.TossPayments) resolve(window.TossPayments);
      else fail();
    };
    script.onerror = fail;
    document.head.append(script);
  });
  return sdkLoad;
}

function returnUrl(result, orderId) {
  const url = new URL('/', location.origin);
  url.searchParams.set('practice', 'login');
  url.searchParams.set('testPayment', result);
  url.searchParams.set('checkoutOrder', orderId);
  return url.href;
}

export default function TestPayment({ userId, passStatus, onPassChange }) {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const [refundPrompt, setRefundPrompt] = useState(false);
  const active = useRef(false);
  const scope = useRef(null);
  const storageKey = 'talky:test-checkout:' + userId;
  const order = info?.latest;
  const callback = new URLSearchParams(location.search).has('testPayment');

  function request(path, options) {
    return withDeadline(scope.current.signal, 35000, signal => api(endpoint + path, { ...options, signal }));
  }

  function updateOrder(next) {
    setInfo(data => ({ ...data, latest: next }));
    if (['paid', 'refunded'].includes(next.status)) onPassChange();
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
    setInfo(data);
    const params = new URLSearchParams(location.search);
    const result = params.get('testPayment');
    if (!result) return;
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
    history.replaceState({}, '', '/?practice=1');
    sessionStorage.removeItem(storageKey);
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    active.current = false;
    void perform(refresh);
    return () => controller.abort();
  }, [userId]);

  async function checkout() {
    const TossPayments = await loadSdk();
    scope.current.signal.throwIfAborted();
    const next = updateOrder(await request('/orders/' + crypto.randomUUID(), { method: 'PUT' }));
    if (next.status !== 'pending') return;
    sessionStorage.setItem(storageKey, next.orderId);
    try {
      await TossPayments(info.clientKey).payment({ customerKey: userId }).requestPayment({
        method: 'CARD', amount: { currency: 'KRW', value: next.amount }, orderId: next.orderId,
        orderName: info.orderName, successUrl: returnUrl('success', next.orderId), failUrl: returnUrl('fail', next.orderId),
      });
    } catch (err) {
      if (!canceled(err.code)) throw new Error('결제창을 열지 못했어요. 주문 상태를 확인하고 다시 열어 주세요.');
      await action(next.orderId, 'cancel');
    }
  }

  const enabled = Boolean(info?.enabled && info.clientKey?.startsWith('test_ck_'));
  const inProgress = ['confirming', 'refunding'].includes(order?.status);
  const canBuy = enabled && passStatus && passStatus !== 'active' && !inProgress && !callback;
  return <section className="practice-block" aria-label="테스트 결제">
    <h2>이용권 테스트 결제</h2>
    {!info && !error && <p role="status">결제 설정을 확인하고 있어요…</p>}
    {info && <p>{enabled ? '7일 · 3회 연습권을 테스트 환경에서 결제해요. 실제 청구는 없어요.'
      : '테스트 결제 키가 없어 결제창을 열 수 없어요. 무료 체험은 계속 이용할 수 있어요.'}</p>}
    {order && <p role="status">테스트 주문 · {labels[order.status] || '상태 확인 필요'}</p>}
    {error && <p className="notice" role="alert">{error}</p>}
    <div className="practice-actions">
      {canBuy && <button className="primary" disabled={busy} onClick={() => perform(checkout)}>
        {order?.status === 'pending' ? '테스트 결제창 다시 열기' : `${info.amount.toLocaleString('ko-KR')}원 테스트 결제`}</button>}
      {order && enabled && !callback && <button className="quiet" disabled={busy}
        onClick={() => perform(() => action(order.orderId, 'sync'))}>주문 상태 재확인</button>}
      {order?.status === 'pending' && !callback && <button className="quiet" disabled={busy}
        onClick={() => perform(() => action(order.orderId, 'cancel'))}>대기 주문 취소</button>}
      {enabled && order?.status === 'paid' && !refundPrompt && !callback && <button className="quiet" disabled={busy}
        onClick={() => setRefundPrompt(true)}>테스트 주문 환불</button>}
      {error && <button className="quiet" disabled={busy} onClick={() => perform(refresh)}>결제 정보 다시 확인</button>}
      {error && callback && <a className="quiet" href="/?practice=1">현재 주문 보기</a>}
    </div>
    {refundPrompt && order?.status === 'paid' && <div>
      <p>전액 환불하면 이 주문의 남은 회차도 종료돼요.</p>
      <button className="quiet" disabled={busy} onClick={() => setRefundPrompt(false)}>이용권 유지</button>
      <button className="quiet" disabled={busy} onClick={() => perform(async () => {
        await action(order.orderId, 'refund'); setRefundPrompt(false);
      })}>테스트 전액 환불 확인</button>
    </div>}
  </section>;
}
