import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, json, mergeTurns, pendingTurns } from './api.js';
import { playAudio, playbackMessage, recordingMessage, startCapture, stopPlayback, unlockAudio } from './audio.js';
import { RecognitionDots, RecordingWave } from './RecordingIndicators.jsx';
import { Icon, Mark } from './icons.jsx';
import GoogleLogin from './GoogleLogin.jsx';
import { Exam } from './Exam.jsx';
import Learning from './Learning.jsx';
import TestPayment from './TestPayment.jsx';
import ExpressionCards from './ExpressionCards.jsx';
import { streamPcm } from './pcm.js';

export function Notice({ children }) {
  return children ? <div className="notice" role="alert">{children}</div> : null;
}

function EnglishExpression({ value, feedback, original }) {
  if (feedback) return <ExpressionFeedback value={feedback} title="영어로는 이렇게 말해요"/>;
  const normalize = text => text.trim().replace(/\s+/g, ' ');
  if (!value?.trim() || normalize(value) === normalize(original)) return null;
  return <details className="message-disclosure">
    <summary>영어로는 이렇게 말해요</summary>
    <p lang="en">{value}</p>
  </details>;
}

function ExpressionFeedback({ value, original, title = '표현 다듬기' }) {
  if (!value) return null;
  const legacy = value.match(/^\*\*Try:\*\* ([\s\S]*?)\n\n\*([\s\S]*)\*$/);
  const parts = legacy || value.match(/^\*\*([^\n]+)\*\*\n\n([\s\S]*)$/);
  const normalize = text => text.trim().replace(/[.!?]+$/, '').trim();
  if (parts && original !== undefined && normalize(parts[1]) === normalize(original)) return null;
  return <details className="message-disclosure expression-feedback"><summary>{title}</summary>
    {parts ? <><p lang="en"><strong>{parts[1]}</strong></p>{legacy ? <p lang="ko">{parts[2]}</p> : <ul lang="ko">{parts[2].split(/\r?\n|\s+-\s+/).map(line => line.trim().replace(/^[-*]\s+/, '')).filter(Boolean).map((line, index) => <li key={index}>{line}</li>)}</ul>}</> : <p>{value}</p>}
  </details>;
}

export function KoreanReply({ message, generating = false }) {
  const [open, setOpen] = useState(false);
  const [translation, setTranslation] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(false);
  const value = translation || message.korean_translation;
  useEffect(() => { if (open && !generating && !value) void load(); }, [open, generating, value]);
  async function load() {
    if (value || pending.current) return;
    pending.current = true; setLoading(true); setError('');
    try { setTranslation((await api(`/messages/${message.id}/translation`, { method: 'POST' })).translation); }
    catch (err) { setError(err.message); }
    finally { pending.current = false; setLoading(false); }
  }
  return <details className="message-disclosure" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>한국어로 확인하기</summary>
    {value && <p lang="ko">{value}</p>}{!value && (loading || generating) && <p role="status">한국어로 옮기고 있어요…</p>}
    {error && <div><p className="error-text" role="alert">{error}</p><button className="text-button" onClick={() => void load()}>번역 다시 시도</button></div>}
  </details>;
}

export function AudioReply({ turn, autoPlay, onPlayed }) {
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const stop = useRef(null);
  const alive = useRef(true);
  const run = useRef(0);
  const autoAttempted = useRef(false);
  const available = turn.has_output_audio || turn.has_audio_stream;
  async function play() {
    const attempt = ++run.current;
    setLoading(true); setError('');
    if (turn.has_audio_stream) {
      const current = () => alive.current && attempt === run.current;
      const speech = streamPcm(`/api/turns/${turn.id}/audio-stream`, {}, {
        onStarted: () => { if (current()) { setLoading(false); setPlaying(true); onPlayed(turn.id); } },
        onEnded: () => { if (current()) { setLoading(false); setPlaying(false); } },
        onError: message => { if (current()) setError(message); },
      });
      stop.current = speech.stop;
      return;
    }
    try {
      const cancel = await playAudio(`/api/turns/${turn.id}/audio`, () => { if (alive.current && attempt === run.current) setPlaying(false); });
      if (!alive.current || attempt !== run.current) { cancel(); return; }
      stop.current = cancel;
      setPlaying(true);
      onPlayed(turn.id);
    } catch (err) { if (alive.current) setError(playbackMessage(err)); }
    finally { if (alive.current && attempt === run.current) setLoading(false); }
  }
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; run.current++; stop.current?.(); };
  }, []);
  useEffect(() => {
    if (available && autoPlay && !autoAttempted.current) { autoAttempted.current = true; void play(); }
  }, [available, autoPlay]);
  return <div className="reply-audio">
    <button className="audio-button" aria-label={playing || loading ? '답변 음성 일시정지' : '답변 음성 재생'} disabled={!available}
      onClick={() => { if (playing || loading) { run.current++; stop.current?.(); setPlaying(false); setLoading(false); } else void play(); }}>
      <Icon name={playing || loading ? 'pause' : 'play'} size={17}/>
    </button>
    <div><strong>{playing ? '답변을 듣고 있어요' : loading ? '음성을 불러오는 중' : 'Talky의 답변'}</strong>
      <span>{available ? '다시 듣고 싶으면 재생해 주세요.' : turn.status === 'failed' ? turn.error_message || '음성을 제공하지 못했어요. 자막으로 확인해 주세요.' : turn.status === 'completed' ? '음성을 제공하지 못했어요. 자막으로 확인해 주세요.' : '음성이 준비되면 자동으로 재생돼요.'}</span></div>
    {playing && <span className="sound-bars" aria-hidden="true"><i/><i/><i/><i/></span>}
    {error && <p className="audio-error" role="status">{error}</p>}
  </div>;
}

export function Composer({ disabled, onSend, draft, setDraft, mode, setMode }) {
  const [recording, setRecording] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [clip, setClip] = useState(null);
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState('');
  const capture = useRef(null);
  const mounted = useRef(true);
  const started = useRef(0);
  const finishRef = useRef(null);
  const url = useRef(null);
  function discard() { if (url.current) URL.revokeObjectURL(url.current); url.current = null; setClip(null); }
  async function finish() {
    const current = capture.current;
    if (!current) return;
    capture.current = null; setRecording(false); setConnecting(true);
    try {
      const blob = await current.stop();
      if (!mounted.current) return;
      if (blob.size < 128) { setError('녹음된 음성이 없습니다. 다시 녹음해 주세요.'); return; }
      discard(); url.current = URL.createObjectURL(blob); setClip({ blob, url: url.current });
    } catch (err) { if (mounted.current) setError(recordingMessage(err)); }
    finally { if (mounted.current) setConnecting(false); }
  }
  finishRef.current = finish;
  async function begin() {
    setConnecting(true); setError('');
    void unlockAudio().catch(() => {});
    try {
      const next = await startCapture(null, 90);
      if (!mounted.current) { next.cancel(); return; }
      capture.current = next;
      const settled = () => { if (mounted.current && capture.current === next) void finishRef.current(); };
      void next.finished.then(settled, settled);
      started.current = Date.now(); setSeconds(0); setRecording(true);
    } catch (err) {
      setError(recordingMessage(err));
    } finally { if (mounted.current) setConnecting(false); }
  }
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; capture.current?.cancel(); if (url.current) URL.revokeObjectURL(url.current); }; }, []);
  useEffect(() => {
    if (!recording) return;
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started.current) / 1000)), 250);
    return () => clearInterval(timer);
  }, [recording]);
  function changeMode(next) {
    if (recording || connecting) return;
    if (clip && !window.confirm('녹음한 음성을 지우고 입력 방식을 바꿀까요?')) return;
    discard(); setError(''); setMode(next);
  }
  return <div className="composer-wrap">
    <div className="input-modes" role="group" aria-label="입력 방식">
      <button type="button" aria-pressed={mode === 'text'} disabled={recording || connecting} onClick={() => changeMode('text')}><Icon name="text" size={17}/>텍스트</button>
      <button type="button" aria-pressed={mode === 'voice'} disabled={recording || connecting} onClick={() => changeMode('voice')}><Icon name="mic" size={17}/>음성</button>
    </div>
    <Notice>{error}</Notice>
    {mode === 'text' ? <form className="text-composer" onSubmit={event => { event.preventDefault(); if (!disabled && draft.trim()) { void unlockAudio().catch(() => {}); onSend(draft); } }}>
      <label className="sr-only" htmlFor="message">보낼 메시지</label>
      <textarea id="message" enterKeyHint="send" rows={2} value={draft} maxLength={4000} placeholder="한국어도, 영어도 괜찮아요. 편하게 이야기해 보세요."
        onChange={event => setDraft(event.target.value)} onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault(); if (!disabled && draft.trim()) { void unlockAudio().catch(() => {}); onSend(draft); }
          }
        }}/>
      <button className="send-button" aria-label="메시지 보내기" disabled={disabled || !draft.trim()}><Icon name="send"/></button>
    </form> : <div className="voice-composer">
      {clip ? <><audio controls src={clip.url} onPlay={stopPlayback} aria-label="보낼 녹음 미리 듣기"/><div className="button-row"><button className="quiet" disabled={disabled} onClick={discard}>다시 녹음</button><button className="primary" disabled={disabled} onClick={() => { void unlockAudio().catch(() => {}); onSend(clip.blob, clip.url, () => discard()); }}><Icon name="send" size={17}/>음성 보내기</button></div></>
      : <><button type="button" className={`record-button ${recording ? 'recording' : ''}`} disabled={disabled || connecting} aria-label={recording ? '녹음 중지' : '녹음 시작'} onClick={recording ? finish : begin}><Icon name={recording ? 'stop' : 'mic'} size={25}/></button><div><strong>{connecting ? '마이크를 준비하고 있어요' : recording ? `녹음 중 · ${seconds}초` : '버튼을 눌러 이야기해 주세요'}</strong>{recording && <RecordingWave capture={capture.current}/>}<p>{recording ? '한 번 더 누르면 녹음이 끝나요.' : '최대 90초 · 녹음 후 확인하고 보낼 수 있어요.'}</p></div></>}
    </div>}
    <p className="composer-note" role="status">{disabled ? '이전 요청을 확인하고 있어요. 입력한 내용은 그대로 보관됩니다.' : mode === 'text' ? 'Enter로 전송 · Shift + Enter로 줄바꿈' : '녹음은 보내기 전까지 기기에만 있어요.'}</p>
  </div>;
}

function Auth({ onLogin, onGuest, learningLogin }) {
  const [googleReady, setGoogleReady] = useState(null);
  const [googleBusy, setGoogleBusy] = useState(false);
  const [localOpen, setLocalOpen] = useState(false);
  const showLocal = googleReady === false || localOpen;
  const [signup, setSignup] = useState(false);
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [visible, setVisible] = useState(false);
  const [field, setField] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const nameRule = '영문 또는 숫자로 시작하는 3~64자예요. 점(.), 밑줄(_), 하이픈(-)도 쓸 수 있어요. 영문은 소문자로 저장돼요.';
  function switchMode(next) {
    setSignup(next); setError(''); setField(''); setVisible(false); setPassword(''); setRepeat('');
  }
  async function submit(event) {
    event.preventDefault();
    if (busy || googleBusy || !showLocal) return;
    const form = event.currentTarget;
    function invalid(id, message) {
      setField(id); setError(message); form.elements.namedItem(id)?.focus();
    }
    setError(''); setField('');
    const credentials = { login_name: name.trim().toLowerCase(), password };
    if (signup) {
      if (!/^[a-z0-9][a-z0-9_.-]{2,63}$/.test(credentials.login_name)) return invalid('login-name', nameRule);
      const length = Array.from(password).length;
      if (length < 8 || length > 24) return invalid('password', '비밀번호를 8~24자로 입력해 주세요.');
      if (password !== repeat) return invalid('repeat', '두 비밀번호가 달라요. 확인란에 다시 입력해 주세요.');
    }
    setBusy(true);
    let created = false;
    try {
      if (signup) {
        await api('/auth/register', json('POST', credentials));
        created = true;
      }
      await api('/auth/login', json('POST', credentials));
      onLogin(await api('/auth/me'));
    } catch (err) {
      if (created) {
        switchMode(false);
        setError('계정은 만들어졌어요. 자동 로그인을 완료하지 못했어요. 방금 만든 아이디와 비밀번호로 로그인해 주세요.');
      } else if (signup && err.status === 400 && err.message.includes('아이디')) {
        invalid('login-name', err.message);
      } else if (signup && (!err.status || err.status >= 500)) {
        setError('가입 결과를 확인하지 못했어요. 기존 계정 로그인에서 입력한 정보로 먼저 로그인해 보세요.');
      } else setError(err.message);
    } finally { setBusy(false); }
  }
  return <main className="auth-layout"><section className="auth-story"><a className="brand" href="/"><Mark/>talky<span className="brand-period">.</span></a><div className="auth-copy"><span className="intro-line">나답게 말하는 영어</span><h1>하고 싶은 이야기부터<br/>시작해 보세요.</h1><p>잠깐의 일상도, 길었던 하루도.<br/>Talky와 나누며 나만의 영어를 만들어 가요.</p><div className="conversation-preview" aria-hidden="true"><span>오늘은 새로운 도전을 했어요.</span><span>I tried something new today.</span></div></div><p className="auth-foot">조금 서툴러도 괜찮아요.</p></section>
    <section className="auth-form-panel"><div className="auth-options"><h1>{showLocal && signup ? '새 계정 만들기' : 'Talky 로그인'}</h1>
      <p>{learningLogin ? '선택한 회화 학습으로 돌아가요.' : '내 계정에서 대화와 학습 기록을 이어가세요.'}</p>
      <GoogleLogin onLogin={onLogin} onReady={setGoogleReady} onBusy={setGoogleBusy} localActive={busy}/>
      {googleReady !== false && <button type="button" className="local-choice quiet" aria-expanded={localOpen} disabled={busy || googleBusy} onClick={() => setLocalOpen(!localOpen)}>아이디로 계속하기</button>}
      {showLocal && <form className="auth-form" onSubmit={submit} onFocus={() => setLocalOpen(true)} onChange={() => { if (error) { setError(''); setField(''); } }}>
      <div className="auth-modes" role="group" aria-label="계정 이용 방법">
        <button type="button" aria-pressed={!signup} disabled={busy} onClick={() => signup && switchMode(false)}>기존 계정 로그인</button>
        <button type="button" aria-pressed={signup} disabled={busy} onClick={() => !signup && switchMode(true)}>새 계정 가입</button>
      </div>
      <label htmlFor="login-name">아이디</label><input id="login-name" name="login-name" autoComplete="username" autoCapitalize="none" autoCorrect="off" value={name} onChange={e => setName(e.target.value)} maxLength={64} required spellCheck={false} aria-invalid={field === 'login-name'} aria-describedby={[signup && 'name-rule', field === 'login-name' && 'auth-error'].filter(Boolean).join(' ') || undefined}/>
      {signup && <small id="name-rule">{nameRule}</small>}
      <div className="auth-password-label"><label htmlFor="password">비밀번호</label><button className="text-button" type="button" aria-pressed={visible} aria-label="비밀번호 표시" onClick={() => setVisible(!visible)}>{visible ? '숨기기' : '표시'}</button></div>
      <input id="password" name="password" type={visible ? 'text' : 'password'} autoComplete={signup ? 'new-password' : 'current-password'} value={password} onChange={e => setPassword(e.target.value)} maxLength={signup ? undefined : 128} required aria-invalid={field === 'password'} aria-describedby={field === 'password' ? 'auth-error' : signup ? 'password-rule' : undefined}/>
      {signup && <><small id="password-rule">8~24자로 입력해 주세요.</small><label htmlFor="repeat">비밀번호 확인</label><input id="repeat" name="repeat" type={visible ? 'text' : 'password'} autoComplete="new-password" value={repeat} onChange={e => setRepeat(e.target.value)} required aria-invalid={field === 'repeat'} aria-describedby={field === 'repeat' ? 'auth-error' : undefined}/></>}
      {error && <p id="auth-error" className="notice" role="alert">{error}</p>}
      <button className="primary auth-submit" disabled={busy}>{busy ? '확인하고 있어요…' : signup ? '가입하고 계속하기' : '로그인'}</button></form>}<button type="button" className="guest-exam text-button" onClick={onGuest}>로그인 없이 모의고사 체험</button>
    </div></section></main>;
}

function Report({ report, rating, onSave }) {
  const [stars, setStars] = useState(rating?.stars || 0);
  const [comment, setComment] = useState(rating?.comment || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  return <section className="session-report"><span className="section-kicker">오늘의 대화 돌아보기</span><h2>말한 만큼, 한 걸음 더.</h2><p>{report.summary}</p><div className="report-columns">{[['잘한 점', report.strengths], ['다음에 연습할 점', report.weaknesses]].map(([title, items]) => <div key={title}><h3>{title}</h3><ul>{items?.map((item, i) => <li key={i}>{item}</li>)}</ul></div>)}</div>
    {report.vocab_learned?.length > 0 && <><h3>기억할 표현</h3><div className="vocabulary">{report.vocab_learned.map((word, i) => <span key={i}>{word}</span>)}</div></>}
    <form onSubmit={async e => { e.preventDefault(); setBusy(true); setError(''); try { await onSave({ stars, comment }); setSaved(true); } catch (err) { setError(err.message); } finally { setBusy(false); } }}><fieldset><legend>오늘 대화는 어땠나요?</legend><div className="rating-options">{[1,2,3,4,5].map(n => <label key={n}><input type="radio" name="stars" value={n} checked={stars === n} onChange={() => { setStars(n); setSaved(false); }}/><span>{n}점</span></label>)}</div></fieldset><label htmlFor="feedback">남기고 싶은 이야기 <span className="muted">(선택)</span></label><textarea id="feedback" value={comment} maxLength={2000} onChange={e => { setComment(e.target.value); setSaved(false); }}/><Notice>{error}</Notice><button className="primary" disabled={!stars || busy}>{busy ? '저장 중…' : '평가 저장'}</button>{saved && <p className="success" role="status">평가를 저장했어요.</p>}</form>
  </section>;
}

const idleRefreshMs = 15000;
const queuedOrProcessing = turn => ['queued', 'processing'].includes(turn.status);
const hasPublishedMessages = turn => turn.result?.user_message_id || turn.result?.assistant_message_id;
const turnRefreshMs = turn => turn?.has_input_audio && !turn.input_text ? 400 : 1500;

export function Conversation({ cid, onRefresh, onCreated, onTitleChange, user }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [locals, setLocals] = useState([]);
  const [draft, setDraft] = useState('');
  const [mode, setMode] = useState('text');
  const [ending, setEnding] = useState(false);
  const [loading, setLoading] = useState(false);
  const [title, setTitle] = useState(null);
  const [savingTitle, setSavingTitle] = useState(false);
  const [titleError, setTitleError] = useState('');
  const titleRevision = useRef(0);
  const [updateAvailable, setUpdateAvailable] = useState(false);
  const bottom = useRef(null);
  const current = useRef(cid);
  const inFlight = useRef(false);
  const autoIds = useRef(new Set());
  const played = useRef(new Set());
  const scroll = useRef(null);
  const nearBottom = useRef(true);
  const localPending = locals.find(turn => turn.conversation_id === cid
    && (queuedOrProcessing(turn) || turn.status === 'unconfirmed'));
  const pendingReceipt = useRef(null);
  const requestRefresh = useRef(null);
  current.current = cid;
  pendingReceipt.current = localPending;
  useEffect(() => {
    const available = () => setUpdateAvailable(true);
    window.addEventListener('talky:update-available', available);
    return () => window.removeEventListener('talky:update-available', available);
  }, []);
  useEffect(() => {
    const key = `talky:draft:${user.id}:${cid || 'new'}`;
    setDraft(sessionStorage.getItem(key) || '');
    setData(null); setError(''); setLoading(Boolean(cid));
    setTitle(null); setTitleError('');
    if (!cid) return;
    let alive = true, timer, controller, snapshot;
    let lastDetailAt = 0, detailRequested = false;
    function activeTurn() {
      const local = pendingReceipt.current;
      return snapshot?.turns.find(queuedOrProcessing)
        || (local && !snapshot?.turns.some(turn => turn.id === local.id) ? local : null);
    }
    function schedule(delay) {
      clearTimeout(timer);
      timer = setTimeout(refresh, delay);
    }
    function refreshNow() {
      detailRequested = true;
      if (!controller) schedule(0);
    }
    function onVisibility() {
      if (!document.hidden) refreshNow();
    }
    async function refreshDetail() {
      lastDetailAt = Date.now();
      const revision = titleRevision.current;
      const next = await api(`/conversations/${cid}`, { signal: controller.signal });
      if (!alive) return;
      snapshot = next;
      if (revision === titleRevision.current) {
        setData(next);
        onTitleChange?.(cid, next.title);
      } else {
        setData(old => ({ ...next, title: old?.title ?? next.title }));
      }
      const received = new Set(next.turns.map(turn => turn.id));
      setLocals(old => old.some(turn => received.has(turn.id)) ? old.filter(turn => !received.has(turn.id)) : old);
    }
    async function refresh() {
      controller = new AbortController();
      const turn = activeTurn();
      const needsDetail = detailRequested || !turn || !snapshot || hasPublishedMessages(turn)
        || Date.now() - lastDetailAt >= idleRefreshMs;
      detailRequested = false;
      let failed = false;
      try {
        if (needsDetail) {
          await refreshDetail();
        } else {
          const receipt = await api(`/turns/${turn.id}`, { signal: controller.signal }).catch(err => {
            if (err.status !== 404) throw err;
            return null;
          });
          if (!alive) return;
          // Once messages exist, their translation, correction and title can change independently of the receipt.
          if (receipt?.conversation_id === cid && queuedOrProcessing(receipt) && !hasPublishedMessages(receipt)) {
            if (JSON.stringify(turn) !== JSON.stringify(receipt) || !snapshot.turns.some(t => t.id === receipt.id)) {
              const turns = mergeTurns(snapshot.turns.map(t => t.id === receipt.id ? receipt : t), [receipt]);
              snapshot = { ...snapshot, turns };
              setData(old => ({ ...old, turns }));
              setLocals(old => old.filter(t => t.id !== receipt.id));
            }
          } else if (receipt || turn.status !== 'unconfirmed') {
            await refreshDetail();
          }
        }
        if (alive) { setError(''); setLoading(false); }
      } catch (err) {
        failed = true;
        if (alive && err.name !== 'AbortError') { setError(err.message); setLoading(false); }
      } finally {
        controller = null;
        if (alive) {
          const next = activeTurn();
          const delay = next || !snapshot ? turnRefreshMs(failed ? null : next) : idleRefreshMs;
          schedule(detailRequested ? 0 : delay);
        }
      }
    }
    requestRefresh.current = (detail = false) => {
      if (detail) return refreshNow();
      const turn = activeTurn();
      if (!controller && !detailRequested && turn) schedule(turnRefreshMs(turn));
    };
    window.addEventListener('focus', refreshNow);
    window.addEventListener('online', refreshNow);
    document.addEventListener('visibilitychange', onVisibility);
    void refresh();
    return () => {
      alive = false;
      clearTimeout(timer);
      controller?.abort();
      requestRefresh.current = null;
      window.removeEventListener('focus', refreshNow);
      window.removeEventListener('online', refreshNow);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [cid, user.id, onTitleChange]);
  useEffect(() => { if (localPending) requestRefresh.current?.(); }, [localPending]);
  async function saveTitle(event) {
    event.preventDefault();
    const value = title?.trim();
    if (!value || savingTitle || inFlight.current) return;
    setSavingTitle(true); setTitleError('');
    try {
      if (cid) {
        await api(`/conversations/${cid}`, json('PATCH', { title: value }));
        onTitleChange?.(cid, value);
        if (current.current === cid) {
          titleRevision.current++;
          setData(old => old && { ...old, title: value });
        }
      } else {
        const created = await api('/conversations', json('POST', { title: value }));
        if (current.current === cid) {
          if (draft) sessionStorage.setItem(`talky:draft:${user.id}:${created.id}`, draft);
          onCreated(created.id);
        }
        void onRefresh();
      }
      if (current.current === cid) setTitle(null);
    } catch (err) {
      if (current.current === cid) setTitleError(err.message);
    } finally {
      setSavingTitle(false);
    }
  }
  function updateDraft(value) { setDraft(value); sessionStorage.setItem(`talky:draft:${user.id}:${cid || 'new'}`, value); }
  const turns = mergeTurns(data?.turns || [], locals.filter(turn => turn.conversation_id === cid || (!cid && !turn.conversation_id)));
  const messages = data?.messages || [];
  const outstanding = turns.some(turn => ['queued', 'processing', 'sending', 'unconfirmed'].includes(turn.status));
  useEffect(() => {
    if (!messages.length && !turns.length) {
      if (scroll.current) scroll.current.scrollTop = 0;
    } else if (nearBottom.current) bottom.current?.scrollIntoView({ block: 'end', behavior: 'instant' });
  }, [messages.length, turns.length, turns.filter(t => t.has_output_audio).length, cid]);
  async function send(content, preview, clearClip, previous) {
    if (inFlight.current || (!cid && savingTitle) || (outstanding && !previous)) return;
    inFlight.current = true; setError('');
    const voice = content instanceof Blob;
    const topic = !voice && typeof content === 'object' ? content.starter_topic : null;
    const rid = previous?.id || crypto.randomUUID();
    let destination = cid;
    const local = previous || { id: rid, conversation_id: cid, status: 'sending', input_text: voice || topic ? '' : content, starter_topic: topic,
      result: {}, has_input_audio: voice, has_output_audio: false, blob: voice ? content : null, preview };
    if (!previous) setLocals(old => [...old, local]);
    else setLocals(old => old.map(t => t.id === rid ? { ...t, status: 'sending' } : t));
    autoIds.current.add(rid); nearBottom.current = true;
    try {
      if (!destination) {
        destination = (await api('/conversations', { method: 'POST' })).id;
        if (topic && draft) sessionStorage.setItem(`talky:draft:${user.id}:${destination}`, draft);
        setLocals(old => old.map(t => t.id === rid ? { ...t, conversation_id: destination } : t));
        onCreated(destination); void onRefresh();
      }
      const received = await api(`/conversations/${destination}/turns/${rid}${voice ? '/voice' : topic ? '/starter' : ''}`, voice ? { method: 'PUT', body: content } : json('PUT', topic ? { topic } : { text: content }));
      setLocals(old => old.map(t => t.id === rid ? { ...received, preview } : t));
      if (current.current === destination && !queuedOrProcessing(received)) requestRefresh.current?.(true);
      const draftKey = `talky:draft:${user.id}:${cid || 'new'}`;
      if (!voice && sessionStorage.getItem(draftKey) === content) sessionStorage.removeItem(draftKey);
      if (!voice && current.current === destination) setDraft(value => value === content ? '' : value);
      clearClip?.();
    } catch (err) {
      const rejected = [400, 401, 403, 404, 409, 410, 413, 422, 429].includes(err.status);
      setLocals(old => old.map(t => t.id === rid ? { ...t, conversation_id: destination,
        status: rejected ? 'failed' : 'unconfirmed', error_message: rejected ? err.message : null,
        failure: rejected ? null : err.message } : t));
    } finally { inFlight.current = false; }
  }
  function pending(turn) {
    if (turn.starter_topic) {
      const preview = queuedOrProcessing(turn) && turn.starter_preview;
      return <article className="message assistant-message" key={turn.id}>
        <span className="message-label"><Mark/>Talky</span>
        {preview && <p lang="en">{preview}</p>}
        <p role="status">{turn.status === 'failed' ? turn.error_message || '대화를 시작하지 못했어요. 새 대화에서 다시 시도해 주세요.'
          : turn.status === 'unconfirmed' ? '주제 선택의 접수 여부를 확인하지 못했어요.'
          : preview ? '대화를 시작하고 있어요…' : '주제에 맞는 첫 질문을 준비하고 있어요…'}</p>
        {turn.failure && <p className="error-text">{turn.failure}</p>}
        {turn.status === 'unconfirmed' && <button className="text-button" onClick={() => send({ starter_topic: turn.starter_topic }, null, null, turn)}>다시 확인하고 시작하기</button>}
      </article>;
    }
    const recognizing = turn.has_input_audio && !turn.input_text && !turn.result?.user_text && queuedOrProcessing(turn);
    const sendingAudio = turn.has_input_audio && turn.status === 'sending';
    return <article className="message user-message" key={turn.id}><span className="message-label">나</span><div className="user-bubble">{turn.input_text || <><Icon name="mic" size={18}/>보낸 음성{recognizing && <span className="muted"> · 문장을 인식하고 있어요<RecognitionDots/></span>}</>}</div>
      <p className="message-status" role="status">{turn.status === 'unconfirmed' ? '접수 여부를 확인하지 못했어요. 같은 요청으로 다시 확인할 수 있습니다.' : turn.status === 'sending' ? '보내는 중…' : turn.status === 'failed' ? turn.error_message || '처리 중 문제가 생겼어요. 잠시 후 다시 시도해 주세요.' : '답변을 준비하고 있어요…'}{sendingAudio && <RecognitionDots/>}</p>
      {turn.failure && <p className="error-text">{turn.failure}</p>}
      {turn.status === 'unconfirmed' && <button className="text-button" onClick={() => send(turn.blob || turn.input_text, turn.preview, null, turn)}>다시 확인하고 보내기</button>}
    </article>;
  }
  async function end() {
    setEnding(true); setError('');
    try {
      const report = await api(`/conversations/${cid}/report`, { method: 'POST' });
      if (current.current === cid) {
        setData(old => ({ ...old, report, ended_at: new Date().toISOString() }));
        requestRefresh.current?.(true);
      }
      void onRefresh();
    }
    catch (err) { setError(err.message); }
    finally { setEnding(false); }
  }
  return <section className="conversation-view">
    {updateAvailable && <div className="notice" role="status">새 기능이 업데이트됐어요. 보내지 않은 녹음이 있다면 먼저 보내 주세요. <button className="text-button" onClick={() => window.location.reload()}>최신 화면 불러오기</button></div>}
    <header className="conversation-header">
      <div className="conversation-heading">
        <span className="section-kicker">영어 회화</span>
        {title === null ? <div className="conversation-title">
          <h1>{data?.title && data.title !== 'New Conversation' ? data.title : '새로운 대화'}</h1>
          {(!cid || data) && <button className="quiet" onClick={() => {
            setTitle(data?.title === 'New Conversation' ? '' : data?.title || '');
            setTitleError('');
          }}>제목 수정</button>}
        </div> : <form className="conversation-title-editor" onSubmit={saveTitle}>
          <label className="sr-only" htmlFor="conversation-title">대화 제목</label>
          <input id="conversation-title" autoFocus value={title} onChange={event => setTitle(event.target.value)}
            maxLength={100} required disabled={savingTitle} placeholder="대화 제목"
            onKeyDown={event => { if (event.key === 'Escape' && !savingTitle) setTitle(null); }}/>
          <button className="primary" disabled={savingTitle || !title.trim()}>저장</button>
          <button type="button" className="quiet" disabled={savingTitle} onClick={() => setTitle(null)}>취소</button>
          <Notice>{titleError}</Notice>
        </form>}
      </div>
      {cid && data && <div className="header-actions">
        <button className="quiet" disabled={outstanding || ending || !messages.length || Boolean(data.report)} onClick={end}>{ending ? '돌아보는 중…' : data.ended_at && !data.report ? '보고서 다시 만들기' : '대화 마치기'}</button>
        <details className="conversation-menu">
          <summary aria-label="대화 관리"><Icon name="more"/></summary>
          <div className="conversation-menu-panel">
            <button type="button" className="danger" onClick={async () => {
              if (!window.confirm(`‘${data.title || '새로운 대화'}’ 대화와 학습 기록을 삭제할까요? 이 작업은 되돌릴 수 없습니다.`)) return;
              try { await api(`/conversations/${cid}`, { method: 'DELETE' }); onCreated(null); await onRefresh(); }
              catch (err) { setError(err.message); }
            }}>대화 삭제</button>
          </div>
        </details>
      </div>}
    </header>
    <div className="chat-scroll" ref={scroll} onScroll={() => { const el = scroll.current; nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120; }}><div className="chat-content"><Notice>{error}</Notice>
      {loading && <p className="muted" role="status">대화를 불러오고 있어요…</p>}
      {!loading && !messages.length && !turns.length && <div className="empty-conversation"><div className="empty-mark"><Mark/></div><h2>오늘은 어떤 이야기를 해볼까요?</h2><p>주제를 고르면 Talky가 먼저 말을 걸어요.<br/> 아래에서 직접 이야기하며 시작해도 좋아요.</p><div className="starter-prompts" aria-label="AI가 먼저 시작할 대화 주제">{[['daily','오늘의 일상'],['travel','여행'],['food','음식'],['hobbies','취미'],['work','일과 학교'],['random','아무 주제나'],['opinion-transfer','선택과 이유']].map(([topic,label]) => <button key={topic} disabled={outstanding || inFlight.current || savingTitle} onClick={() => { void unlockAudio().catch(() => {}); void send({ starter_topic: topic }); }}>{label}<span aria-hidden="true">↗</span></button>)}</div></div>}
      {messages.map((message, index) => {
        const turn = turns.find(t => t.result?.[message.role === 'user' ? 'user_message_id' : 'assistant_message_id'] === message.id);
        const reply = turn ? messages.find(m => m.id === turn.result?.assistant_message_id) : messages[index + 1]?.role === 'assistant' ? messages[index + 1] : null;
        const correction = message.better_expression || turn?.result?.better_expression || reply?.better_expression;
        return message.role === 'user' ? <article key={message.id} className="message user-message"><span className="message-label">나</span><div className="user-bubble">{message.content}</div><EnglishExpression value={message.english_expression} feedback={message.english_expression && correction} original={message.content}/>{!message.english_expression && <ExpressionFeedback value={correction} original={message.content}/>}</article>
        : <article key={message.id} className="message assistant-message"><span className="message-label"><Mark/>Talky</span>{turn ? <AudioReply turn={turn} autoPlay={autoIds.current.has(turn.id) && !played.current.has(turn.id)} onPlayed={id => played.current.add(id)}/> : <p className="muted">저장된 답변</p>}<details className="message-disclosure" open={turn?.starter_topic === 'opinion-transfer'}><summary>자막 보기</summary><p lang="en">{message.content}</p></details><KoreanReply message={message} generating={['queued', 'processing'].includes(turn?.status)}/></article>;
      })}
      {pendingTurns(turns).map(pending)}
      {data?.report && <Report key={cid} report={data.report} rating={data.rating} onSave={body => api(`/conversations/${cid}/rating`, json('PUT', body))}/>}
      <div ref={bottom}/>
    </div></div>
    {!data?.ended_at && <Composer key={cid || 'new'} disabled={outstanding || ending || loading || (!cid && savingTitle) || Boolean(cid && !data)} onSend={send} draft={draft} setDraft={updateDraft} mode={mode} setMode={setMode}/>}
    {data?.ended_at && !data.report && <div className="ended-note" role="status">대화를 마쳤어요. 위의 버튼으로 보고서를 다시 만들 수 있습니다.</div>}
  </section>;
}

export default function App() {
  const [user, setUser] = useState(undefined);
  const [error, setError] = useState('');
  const [list, setList] = useState([]);
  const [page, setPage] = useState(0);
  const [entryUrl] = useState(() => {
    const url = new URL(location.href);
    if (url.searchParams.has('practice')) {
      if (url.searchParams.has('testPayment')) {
        url.searchParams.delete('practice');
        url.searchParams.set('learning', '1');
      } else url.search = '?learning=1';
    } else {
      for (const key of ['opinionStart', 'fromExam', 'returnLesson']) url.searchParams.delete(key);
    }
    return url;
  });
  const params = entryUrl.searchParams;
  const [paymentReturn, setPaymentReturn] = useState(() => params.has('testPayment'));
  const [cid, setCid] = useState(params.get('c'));
  const [view, setView] = useState(params.has('learning') ? 'learning' : params.has('exam') ? 'exam' : 'chat');
  const [learningAttempt, setLearningAttempt] = useState(params.get('lesson'));
  const [learningCards, setLearningCards] = useState(params.has('cards'));
  const [cardId, setCardId] = useState(params.get('card'));
  const [reviewId, setReviewId] = useState(params.get('review'));
  const [navOpen, setNavOpen] = useState(false);
  const menuDialog = useRef(null);
  const menuButton = useRef(null);
  const shell = useRef(null);
  const shelfVisited = useRef(false);
  useEffect(() => {
    if (!navOpen) return;
    const dialog = menuDialog.current;
    if (!dialog) return;
    dialog.showModal();
    const mobile = window.matchMedia('(max-width: 700px)');
    const resize = () => { if (!mobile.matches) setNavOpen(false); };
    mobile.addEventListener('change', resize);
    return () => {
      mobile.removeEventListener('change', resize);
      dialog.close();
      menuButton.current?.focus();
    };
  }, [navOpen, user]);
  useEffect(() => {
    const viewport = window.visualViewport;
    const el = shell.current;
    if (!viewport || !el) return;
    function resize() {
      if (viewport.scale === 1 && window.innerHeight - viewport.height > 100) {
        el.style.setProperty('--keyboard-height', viewport.height + 'px');
      } else el.style.removeProperty('--keyboard-height');
    }
    resize();
    viewport.addEventListener('resize', resize);
    return () => viewport.removeEventListener('resize', resize);
  }, [user]);
  async function checkLogin() {
    setError('');
    try { setUser(await api('/auth/me')); }
    catch (err) { if (err.status === 401) setUser(null); else setError(err.message); }
  }
  useEffect(() => {
    if (entryUrl.href !== location.href) history.replaceState(history.state, '', entryUrl);
    void checkLogin();
    const expired = () => setUser(null);
    window.addEventListener('talky:unauthorized', expired);
    return () => window.removeEventListener('talky:unauthorized', expired);
  }, []);
  async function refresh() {
    if (!user) return;
    try { setList(await api(`/conversations?offset=${page * 50}`)); }
    catch (err) { setError(err.message); }
  }
  useEffect(() => { setList([]); if (user) void refresh(); }, [user?.id, page]);
  useEffect(() => {
    if (!learningCards || !user) shelfVisited.current = false;
    else if (!reviewId && !shelfVisited.current) {
      shelfVisited.current = true;
      void api('/learning/cards/visits', { method: 'POST' }).catch(() => {});
    }
  }, [learningCards, reviewId, user?.id]);
  const updateListTitle = useCallback((id, title) => {
    setList(items => items.some(item => item.id === id && item.title !== title)
      ? items.map(item => item.id === id ? { ...item, title } : item)
      : items);
  }, []);
  function choose(id) { setCid(id); openView('chat'); const url = new URL(location.href); if (id) url.searchParams.set('c', id); else url.searchParams.delete('c'); history.replaceState({}, '', url); }
  function openView(next) {
    setPaymentReturn(false);
    setView(next); setNavOpen(false); setLearningAttempt(null); setLearningCards(false);
    setCardId(null); setReviewId(null);
    const url = new URL(location.href);
    for (const param of ['exam', 'tts', 'learning', 'lesson', 'cards', 'card', 'review', 'testPayment', 'checkoutOrder', 'orderId', 'paymentKey', 'amount', 'code', 'message']) url.searchParams.delete(param);
    if (next !== 'chat') url.searchParams.set(next, '1');
    history.replaceState({}, '', url);
  }
  function openLearningAttempt(id) {
    setLearningAttempt(id);
    const url = new URL(location.href);
    if (id) url.searchParams.set('lesson', id);
    else url.searchParams.delete('lesson');
    history.replaceState({}, '', url);
  }
  function showLearningCards(open) {
    setLearningCards(open);
    const url = new URL(location.href);
    if (open) url.searchParams.set('cards', '1');
    else {
      setCardId(null);
      setReviewId(null);
      for (const key of ['cards', 'card', 'review']) url.searchParams.delete(key);
    }
    history.replaceState({}, '', url);
  }
  function cardRoute(key, id) {
    if (key === 'card') setCardId(id);
    else setReviewId(id);
    const url = new URL(location.href);
    if (id) url.searchParams.set(key, id);
    else url.searchParams.delete(key);
    history.replaceState({}, '', url);
  }
  if (user === undefined) return <main className="loading-screen"><div className="brand"><Mark/>talky.</div><p role="status">대화를 준비하고 있어요…</p><Notice>{error}</Notice>{error && <button className="primary" onClick={checkLogin}>다시 연결</button>}</main>;
  if (!user && view === 'exam') return <main className="guest-layout"><header className="guest-header"><a className="brand" href="/"><Mark/>talky.</a><button className="quiet" onClick={() => openView('chat')}>로그인으로 돌아가기</button></header><Exam/></main>;
  if (!user) return <Auth learningLogin={view === 'learning'} onGuest={() => openView('exam')} onLogin={value => { setUser(value); setList([]); }}/>;
  const destinations = [
    { id: 'chat', icon: 'chat', label: '영어 회화', mobile: '자유대화' },
    { id: 'exam', icon: 'book', mobileIcon: 'exam', label: '스피킹 모의고사', mobile: '모의고사' },
    { id: 'learning', icon: 'book', label: '회화 학습', mobile: '회화 학습' },
  ];
  function navigationButton(item, mobile = false) {
    return <button key={item.id} className={view === item.id ? 'selected' : ''}
      aria-current={view === item.id ? 'page' : undefined}
      onClick={() => { if (!mobile || view !== item.id) openView(item.id); }}>
      <Icon name={(mobile && item.mobileIcon) || item.icon}/>{mobile ? item.mobile : item.label}
    </button>;
  }
  const sidebar = <>
    <a className="brand" href="/" onClick={e => { e.preventDefault(); choose(null); }}>
      <Mark/>talky<span className="brand-period">.</span>
    </a>
    <button className="primary new-conversation" onClick={() => choose(null)}>
      <Icon name="plus" size={18}/>새 대화
    </button>
    {!navOpen && <nav aria-label="학습 메뉴">{destinations.map(item => navigationButton(item))}</nav>}
    <section className="history">
      <h2>내 대화</h2><Notice>{error}</Notice>
      {!list.length && <p className="empty-history">새로운 이야기를 시작해 보세요.</p>}
      <div className="history-list">{list.map(item => <button key={item.id}
        className={cid === item.id && view === 'chat' ? 'active' : ''} onClick={() => choose(item.id)}>
        <Icon name="chat" size={16}/><span>{!item.title || item.title === 'New Conversation' ? '새로운 대화' : item.title}</span>
        {item.ended_at && <span className="sr-only">종료됨</span>}
      </button>)}</div>
      {(page > 0 || list.length === 50) && <div className="history-pages">
        <button disabled={!page} onClick={() => setPage(page - 1)}>이전</button><span>{page + 1}</span>
        <button disabled={list.length < 50} onClick={() => setPage(page + 1)}>다음</button>
      </div>}
    </section>
    <footer className="sidebar-footer">
      <span className="user-avatar">{(user.name || '나')[0].toUpperCase()}</span><span>{user.name}</span>
      <button className="icon-button" aria-label="로그아웃" onClick={async () => {
        try {
          await api('/auth/logout', { method: 'POST' });
          setUser(null); setCid(null); setList([]); openView('chat');
        } catch (err) { setError(err.message); }
      }}><Icon name="logout" size={18}/></button>
    </footer>
  </>;
  return <div className="app-shell" ref={shell}>
    <nav className="mobile-navigation" aria-label="주요 메뉴">
      {destinations.map(item => navigationButton(item, true))}
      <button ref={menuButton} aria-haspopup="dialog" aria-expanded={navOpen} onClick={() => setNavOpen(true)}>
        <Icon name="more"/>내 메뉴
      </button>
    </nav>
    {navOpen ? <dialog className="mobile-drawer" aria-label="내 메뉴" ref={menuDialog}
      onCancel={() => setNavOpen(false)} onClick={event => {
        if (event.target === event.currentTarget) setNavOpen(false);
      }}>
      <div className="sidebar">
        <button className="quiet drawer-close" onClick={() => setNavOpen(false)}>닫기</button>
        {sidebar}
      </div>
    </dialog> : <aside id="sidebar" className="sidebar">{sidebar}</aside>}
    <main className="workspace">{view === 'learning' && paymentReturn && <TestPayment key={user.id} userId={user.id}/>}
    {view === 'chat' ? <Conversation cid={cid} onCreated={choose} onRefresh={refresh} onTitleChange={updateListTitle} user={user}/> :
    view === 'learning' ? (learningCards ? (reviewId && cardId ?
      <Learning attemptId={reviewId} reviewCardId={cardId} onNavigate={() => cardRoute('review', null)}/> :
      <ExpressionCards cardId={cardId} onSelect={id => cardRoute('card', id)} onReview={id => cardRoute('review', id)}
        onBack={() => showLearningCards(false)}/>) :
      <Learning key={user.id} attemptId={learningAttempt} onNavigate={openLearningAttempt} onCards={() => showLearningCards(true)}/>) : <Exam/>}</main></div>;
}
