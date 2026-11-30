import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';

export default function GoogleLogin({ onLogin, onReady, onBusy, localActive }) {
  const target = useRef(null);
  const actions = useRef(null);
  actions.current = { onLogin, localActive };
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [configured, setConfigured] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    const node = target.current;
    let script, timer, submitting = false;
    const request = (path, options) => withDeadline(signal, 15000, s => api(path, { ...options, signal: s }));
    function fail(message) {
      if (!signal.aborted) { node.replaceChildren(); setError(message); setLoading(false); onReady(ready => ready ?? false); }
    }
    async function exchange({ credential }) {
      if (signal.aborted || submitting || actions.current.localActive) return;
      if (!credential) { fail('Google 계정 선택을 다시 시작해 주세요.'); return; }
      submitting = true;
      setWorking(true);
      onBusy(true);
      try {
        await request('/auth/google', json('POST', { credential }));
        const user = await request('/auth/me');
        if (!signal.aborted) actions.current.onLogin(user);
      } catch (err) { fail(err.message); }
      finally {
        if (!signal.aborted) { setWorking(false); onBusy(false); }
      }
    }
    async function load() {
      try {
        const config = await request('/auth/google/config');
        if (!config?.client_id) { onReady(false); setLoading(false); setConfigured(false); return; }
        if (!config.nonce) throw new Error('Google 로그인 정보를 확인하지 못했어요.');
        setConfigured(true);
        function render() {
          clearTimeout(timer);
          if (signal.aborted) return;
          try {
            const sdk = window.google.accounts.id;
            sdk.initialize({ client_id: config.client_id, nonce: config.nonce, callback: exchange, ux_mode: 'popup' });
            sdk.renderButton(node, { type: 'standard', theme: 'filled_blue', size: 'large', text: 'continue_with',
              locale: 'ko', width: Math.min(360, node.clientWidth || 240) });
            setLoading(false); onReady(true);
          } catch { fail('Google 로그인 버튼을 불러오지 못했어요.'); }
        }
        if (window.google?.accounts?.id) { render(); return; }
        script = document.createElement('script');
        script.src = 'https://accounts.google.com/gsi/client?hl=ko';
        script.async = true;
        script.onload = render;
        script.onerror = () => { clearTimeout(timer); fail('Google 로그인 버튼을 불러오지 못했어요.'); };
        timer = setTimeout(() => { script.onload = null; fail('Google 로그인 연결이 지연되고 있어요.'); }, 12000);
        document.head.appendChild(script);
      } catch (err) { fail(err.message); }
    }
    setError('');
    void load();
    return () => { controller.abort(); clearTimeout(timer); script?.remove(); node.replaceChildren(); };
  }, [attempt, onReady, onBusy]);

  return <div className="google-login">
    <div ref={target} hidden={working || !!error} inert={localActive || working}/>
    {loading && <p role="status">로그인 방법을 불러오고 있어요…</p>}
    {configured && <p>Talky는 Google에서 확인한 이메일과 계정 식별자를 받아 계정을 만들고 다시 로그인할 때 사용해요. <a href="/google-login-privacy.html" target="_blank" rel="noreferrer">개인정보 안내(새 창)</a></p>}
    {working && <p role="status">로그인하고 있어요…</p>}
    {error && <><p className="notice" role="alert">{error}</p>
      <button className="quiet" type="button" onClick={() => setAttempt(n => n + 1)}>Google 로그인 다시 시도</button></>}
  </div>;
}
