import React, { useEffect, useRef, useState } from 'react';
import TestPayment from './TestPayment.jsx';
import PilotReview from './PilotReview.jsx';
import { api, withDeadline } from './api.js';

export default function Practice({ user, onSample, onAttempt }) {
  const heading = useRef(null);
  const [passVersion, setPassVersion] = useState(0);
  const [passStatus, setPassStatus] = useState(null);
  useEffect(() => { heading.current?.focus(); }, []);

  return <section className="practice-home" aria-labelledby="practice-heading">
    <header><h1 id="practice-heading" ref={heading} tabIndex={-1}>통합 말하기 연습</h1>
      <p>모의고사부터 자유대화까지 무료로 체험하세요. 파일럿에서는 7일 동안 의견 수업을 3회 연습하며 이전 답과 이번 답을 비교해요.</p></header>
    <section className="practice-block"><h2>무료 체험</h2>
      <div className="practice-actions"><a className="primary" href="/?exam=1">무료 모의고사 열기</a>
        <button className="quiet" onClick={onSample}>{user ? '의견 수업부터 체험' : '로그인하고 의견 수업 체험'}</button></div>
      <ol><li><strong>스피킹 모의고사</strong><p>11문항에 답하고 Q11 의견 표현 결과를 확인해요.</p></li>
        <li><strong>의견과 이유 말하기</strong><p>회화 수업에서 선택과 그 이유를 말이나 글로 표현해요.</p></li>
        <li><strong>자유대화</strong><p>다른 상황에서 내 의견을 전하고 상대의 다음 질문에 답해요.</p></li></ol>
      {!user && <p className="muted">모의고사는 로그인 없이 체험할 수 있어요. 회화 수업부터는 로그인이 필요해요.</p>}
    </section>
    <section className="practice-block"><h2>7일 파일럿 이용권</h2>
      {user ? <PilotPass userId={user.id} onAttempt={onAttempt} version={passVersion} onStatus={setPassStatus}/> : <><p>발급받은 이용권의 남은 회차를 확인하고 진행 중인 수업을 이어가세요.</p>
        <a className="quiet" href="/?practice=login">로그인하고 이용권 확인</a></>}
    </section>
    {user && <TestPayment userId={user.id} passStatus={passStatus} onPassChange={() => setPassVersion(v => v + 1)}/>}
  </section>;
}

function PilotPass({ userId, onAttempt, version, onStatus }) {
  const [pass, setPass] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [starting, setStarting] = useState(false);
  const submitting = useRef(false);
  const scope = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    setLoading(true);
    onStatus(null);
    setError('');
    withDeadline(controller.signal, 10000, signal => api('/learning/pilot-pass', { signal })).then(next => { setPass(next); onStatus(next.status); }, err => {
      if (!controller.signal.aborted) setError(err.message);
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [refresh, version, onStatus]);

  async function start() {
    if (submitting.current) return;
    submitting.current = true;
    setStarting(true);
    setError('');
    const key = `talky:pilot-start:${userId}`;
    const signal = scope.current.signal;
    try {
      const id = sessionStorage.getItem(key) || crypto.randomUUID();
      sessionStorage.setItem(key, id);
      const attempt = await withDeadline(signal, 10000, requestSignal =>
        api(`/learning/pilot-pass/starts/${id}`, { method: 'PUT', signal: requestSignal }));
      if (!attempt.pilot || !attempt.id) throw new Error('회차 정보를 확인하지 못했어요. 다시 시도해 주세요.');
      sessionStorage.removeItem(key);
      onAttempt(attempt.id);
    } catch (err) {
      if (!signal.aborted) {
        if (err.status === 409) {
          sessionStorage.removeItem(key);
          setPass(null);
          setRefresh(value => value + 1);
        } else setError(err.message);
      }
    } finally {
      submitting.current = false;
      if (!signal.aborted) setStarting(false);
    }
  }

  if (loading) return <p role="status">이용권을 확인하고 있어요…</p>;
  if (!pass || !['none', 'active', 'exhausted', 'expired', 'revoked'].includes(pass.status)) return <>
    <p className="notice" role="alert">{error || '이용권 정보를 확인하지 못했어요.'}</p>
    <button className="quiet" onClick={() => setRefresh(value => value + 1)}>이용권 다시 확인</button></>;
  if (pass.status === 'none') return <p>이 계정에 발급된 파일럿 이용권이 없어요. 위의 무료 체험을 이용할 수 있어요.</p>;
  const status = { active: '이용 가능', exhausted: '모든 회차 사용', expired: '기간 만료', revoked: '이용 종료' };
  return <>
    <p><strong>{status[pass.status]}</strong> · 남은 회차 {pass.remaining}회</p>
    {pass.expires_at && <p>이용 기한 <time dateTime={pass.expires_at}>{new Date(pass.expires_at).toLocaleString('ko-KR')}</time></p>}
    {pass.status === 'active' && <>
      <p>진행 중인 회차가 있으면 이어서 열어요. 의견 수업을 완료하면 1회가 차감돼요.</p>
      <button className="primary" disabled={starting} onClick={start}>{starting ? '회차를 열고 있어요…' : '회차 시작 또는 이어하기'}</button>
    </>}
    <PilotReview answers={pass.review_answers}/>
    {error && <p className="notice" role="alert">{error}</p>}
  </>;
}
