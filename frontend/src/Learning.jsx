import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';
import { playAudio, playbackMessage, recordingMessage, startCapture } from './audio.js';
import './learning.css';

const steps = ['한 문장으로 요청하기', '짧게 주고받기', '달라진 상황에 대응하기', '내 이야기를 이어가기', '의견과 이유 나누기'];
const hints = ['뜻', '문장 시작', '예문'];
const pending = new Set(['queued', 'processing']);
const messages = {
  queued: '녹음을 받았어요. 처리 순서를 기다리고 있어요.',
  processing: '녹음을 확인하고 있어요.',
  discarded: '새로 녹음해 주세요.',
};
const failures = {
  speech_not_detected: '목소리를 인식하지 못했어요. 마이크 가까이에서 다시 녹음해 주세요.',
  expired: '녹음을 처리하거나 확인할 시간이 지났어요. 다시 녹음해 주세요.',
};

function learningApi(signal, path, options = {}, timeout = 8000) {
  return withDeadline(signal, timeout, requestSignal => api(path, { ...options, signal: requestSignal }));
}

export default function Learning({ attemptId, onNavigate }) {
  return <LearningScreen key={attemptId || 'home'} attemptId={attemptId} onNavigate={onNavigate}/>;
}

function LearningScreen({ attemptId, onNavigate }) {
  const [data, setData] = useState(null);
  const [turn, setTurn] = useState(null);
  const [complete, setComplete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const [playing, setPlaying] = useState(false);
  const [recording, setRecording] = useState('idle');
  const [clip, setClip] = useState(null);
  const heading = useRef(null);
  const scope = useRef(null);
  const capture = useRef(null);
  const captureRequest = useRef(0);
  const playback = useRef(null);
  const startKey = useRef(null);
  const attemptPath = `/learning/attempts/${encodeURIComponent(attemptId)}`;
  const screen = !attemptId ? 'home' : complete ? 'result' : 'lesson';

  function update(attempt) {
    setPollError('');
    setData(attempt);
    setTurn(attempt.turn);
    setComplete(attempt.completed);
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    void learningApi(controller.signal, attemptId ? attemptPath : '/learning').then(value => {
      if (controller.signal.aborted) return;
      if (attemptId) update(value);
      else setData(value);
    }, err => { if (!controller.signal.aborted) setError(err.message); });
    return () => {
      controller.abort();
      capture.current?.cancel();
      capture.current = null;
      playback.current?.();
      playback.current = null;
    };
  }, [attemptId]);

  useEffect(() => { heading.current?.focus(); }, [screen]);

  useEffect(() => {
    if (!turn || (!pending.has(turn.status) && turn.status !== 'confirm')) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    async function poll() {
      try {
        const next = await learningApi(signal, `/learning/turns/${turn.id}`);
        if (signal.aborted) return;
        setPollError('');
        setTurn(next);
        if (next.result?.outcome === 'achieved') setComplete(true);
      } catch (err) {
        if (!signal.aborted) setPollError(err.message);
      } finally {
        if (!signal.aborted) timer = setTimeout(poll, turn.status === 'confirm' ? 5000 : 1000);
      }
    }
    timer = setTimeout(poll, turn.status === 'confirm' ? 5000 : 700);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [turn?.id, turn?.status]);

  async function run(action) {
    const signal = scope.current.signal;
    setBusy(true);
    setError('');
    try { await action(signal); }
    catch (err) { if (!signal.aborted) setError(err.message); }
    finally { if (!signal.aborted) setBusy(false); }
  }

  function start() {
    startKey.current ||= crypto.randomUUID();
    return run(async signal => {
      const next = await learningApi(signal, `/learning/starts/${startKey.current}`, json('PUT', { lesson: 'cafe' }));
      if (!signal.aborted) onNavigate(next.id);
    });
  }

  function showHint() {
    return run(async signal => {
      const next = await learningApi(signal, `${attemptPath}/hints/${data.hints.length + 1}`, { method: 'PUT' });
      if (!signal.aborted) update(next);
    });
  }

  async function play() {
    const controller = new AbortController();
    let stop;
    const cancel = () => { controller.abort(); stop?.(); };
    playback.current = cancel;
    setPlaying(true);
    setError('');
    try {
      await withDeadline(controller.signal, 8000, async signal => {
        stop = await playAudio(`/api${attemptPath}/clerk-audio`, () => {
          if (playback.current === cancel) skipPlayback();
        }, { signal });
        if (signal.aborted) stop();
      });
    } catch (err) {
      if (playback.current === cancel && !controller.signal.aborted) {
        skipPlayback();
        const message = err.name === 'TimeoutError' ? err.message : playbackMessage(err);
        setError(`${message} 위 영어 대사를 읽고 연습을 이어갈 수 있어요.`);
      }
    }
  }

  function skipPlayback() {
    playback.current?.();
    playback.current = null;
    setPlaying(false);
  }

  async function finish() {
    const active = capture.current;
    if (!active) return;
    capture.current = null;
    const signal = scope.current.signal;
    setRecording('finishing');
    try {
      const blob = await active.stop();
      if (!signal.aborted) setClip({ blob, id: crypto.randomUUID() });
    } catch (err) {
      if (!signal.aborted) setError(recordingMessage(err));
    } finally {
      if (!signal.aborted) setRecording('idle');
    }
  }

  async function begin() {
    const signal = scope.current.signal;
    const request = ++captureRequest.current;
    setClip(null);
    setRecording('requesting');
    setError('');
    skipPlayback();
    try {
      const active = await startCapture(finish, data.record_seconds);
      if (signal.aborted || request !== captureRequest.current) active.cancel();
      else {
        capture.current = active;
        setRecording('recording');
      }
    } catch (err) {
      if (!signal.aborted && request === captureRequest.current) {
        setError(recordingMessage(err));
        setRecording('idle');
      }
    }
  }

  function cancelMicrophoneRequest() {
    captureRequest.current++;
    setRecording('idle');
  }

  function submit() {
    return run(async signal => {
      try {
        const next = await learningApi(signal, `${attemptPath}/turns/${clip.id}`, { method: 'PUT', body: clip.blob }, 30000);
        if (!signal.aborted) {
          setPollError('');
          setClip(null);
          setTurn(next);
          if (next.result?.outcome === 'achieved') setComplete(true);
        }
      } catch (err) {
        if (err.status === 400 && !signal.aborted) setClip(null);
        if (err.status === 409 && !signal.aborted) {
          const updated = await learningApi(signal, attemptPath);
          if (!signal.aborted) {
            setClip(null);
            update(updated);
          }
        }
        if (err.name === 'TimeoutError') throw new Error('응답이 늦어지고 있어요. 같은 녹음을 다시 보내 접수 상태를 확인해 주세요.');
        throw err;
      }
    });
  }

  function confirm(accept) {
    return run(async signal => {
      const next = await learningApi(signal, `${attemptPath}/turns/${turn.id}/confirmation`, json('PUT', { accept }));
      if (!signal.aborted) {
        setPollError('');
        setTurn(next);
        if (next.result?.outcome === 'achieved') setComplete(true);
      }
    });
  }

  const locked = busy || pending.has(turn?.status) || turn?.status === 'confirm';
  const feedback = recording === 'requesting' ? '마이크 권한을 확인하고 있어요.'
    : recording === 'recording' ? '녹음 중이에요.' : recording === 'finishing' ? '녹음을 준비하고 있어요.'
    : clip ? '녹음이 준비됐어요.' : turn?.status === 'failed'
      ? failures[turn.result?.error_code] || '녹음을 처리하지 못했어요. 다시 녹음해 주세요.'
      : turn?.result?.guidance || messages[turn?.status];
  const title = screen === 'result' ? '원하는 음료를 주문했어요!' : screen === 'lesson' ? '카페에서 주문하기' : '회화 학습';

  return <section className="learning">
    <div>
      {attemptId && <button className="learn-back" onClick={() => onNavigate(null)}>‹ 회화 학습</button>}
      <h1 className="learn-title" ref={heading} tabIndex={-1}>{title}</h1>
      {screen === 'home' && <>
        <p className="learn-intro">오늘은 카페에서 영어로 한마디 해봐요.</p>
        <article className="learn-card">
          <Scene label="1단계 · 한 문장으로 요청하기"/>
          <div className="learn-body">
            <h2>카페에서 음료 주문하기</h2>
            <p>점원의 인사를 듣고, 원하는 음료를 주문해요.</p>
            {data?.completed && <p className="learn-done">✓ 카페 수업 완료</p>}
            {data && <div className="learn-actions">
              <button className="learn-action" disabled={busy} onClick={data.active_id ? () => onNavigate(data.active_id) : start}>
                {data.active_id ? '연습 이어하기' : data.completed ? '다시 도전하기' : '▶ 연습 시작'}
              </button>
              {data.result_id && <button className="learn-secondary" onClick={() => onNavigate(data.result_id)}>마지막 결과 보기</button>}
            </div>}
          </div>
        </article>
      </>}
      {screen === 'lesson' && data && <>
        <p className="learn-intro">원하는 음료를 영어로 주문해 보세요.</p>
        <article className="learn-card">
          <Scene label="카페 점원" lesson/>
          <div className="learn-body">
            <h2 className="learn-bubble" lang="en">{data.line}</h2>
            <button className="learn-secondary" disabled={playing || recording !== 'idle'} onClick={play}>
              {playing ? '재생 중…' : '점원 대사 듣기'}
            </button>
            {playing && <button className="learn-secondary" onClick={skipPlayback}>음성 건너뛰기</button>}
            <details className="learn-hint">
              <summary>녹음 및 데이터 처리 안내</summary>
              <p>보낸 녹음은 주문을 전사하고 평가하는 데 사용해요. 원본은 암호화해 저장하고 전사가 끝나거나 작업이 최종 실패 또는 만료되면 삭제 대기열에 넣어요.</p>
              <p>거절한 전사와 확인 시간이 지난 전사, 작업이 최종 실패한 전사는 지워요. 유효한 전사와 피드백, 평가 근거와 완료 기록은 계정에 남아요.</p>
              {data.processing_providers &&
                <p>현재 음성 인식에는 {data.processing_providers.stt}, 주문 평가가 필요한 경우에는 {data.processing_providers.evaluation}을 사용해요.</p>}
            </details>
            <div className="learn-actions">
              {clip && <button className="learn-action" disabled={locked} onClick={submit}>녹음 보내기</button>}
              <button className={clip ? 'learn-secondary' : 'learn-action'}
                disabled={locked || recording === 'finishing'}
                onClick={recording === 'requesting' ? cancelMicrophoneRequest : recording === 'recording' ? finish : begin}>
                {recording === 'requesting' ? '마이크 요청 취소' : recording === 'recording' ? '녹음 끝내기' : clip ? '다시 녹음' : '말하기'}
              </button>
            </div>
            {data.hints.map(item => <p className="learn-hint" key={item.label}><strong>{item.label}</strong> <span lang={item.lang}>{item.text}</span></p>)}
            {data.hints.length < hints.length && <button className="learn-secondary"
                disabled={locked} onClick={showHint}>{hints[data.hints.length]} 힌트 열기</button>}
            {turn?.status === 'confirm' && <div className="learn-hint">
              <p>이렇게 들렸어요. 맞게 들렸나요?</p>
              <p lang={/[가-힣]/.test(turn.transcript) ? 'ko' : 'en'}>{turn.transcript}</p>
              <div className="learn-actions">
                <button className="learn-secondary" disabled={busy} onClick={() => confirm(false)}>재녹음</button>
                <button className="learn-secondary" disabled={busy} onClick={() => confirm(true)}>전사 확인</button>
              </div>
            </div>}
            {turn?.status === 'evaluated' && turn.result?.suggested_expression &&
              <p className="learn-hint" lang="en">{turn.result.suggested_expression}</p>}
            <p role="status">{feedback}</p>
          </div>
        </article>
      </>}
      {screen === 'result' && <article className="learn-card learn-body">
        <span className="learn-medal" aria-hidden="true">★</span>
        <p role="status">카페에서 원하는 음료를 영어로 주문했어요. {turn?.hints_used ? '도움받아 완료' : '혼자 해냄'}</p>
        {turn?.result?.suggested_expression && <p className="learn-hint" lang="en">{turn.result.suggested_expression}</p>}
        <div className="learn-actions">
          <button className="learn-action" onClick={() => onNavigate(null)}>학습 홈</button>
          <button className="learn-secondary" disabled={busy} onClick={start}>다시 도전하기</button>
        </div>
      </article>}
      {!data && !error && <p role="status">수업을 불러오고 있어요…</p>}
      {(error || pollError) && <p className="learn-error" role="alert">{error || pollError}</p>}
      {!data && error && <button className="learn-secondary" onClick={() => window.location.reload()}>다시 불러오기</button>}
    </div>
    <aside className="learn-card learn-route" aria-labelledby="learning-route">
      <h2 id="learning-route">학습 여정</h2>
      <ol>{steps.map((step, index) => <li key={step} aria-current={index === 0 ? 'step' : undefined}>
        <span aria-hidden="true">{index + 1}</span>
        <div><strong>{step}</strong><small>{index ? '준비 중' :
          (complete || (screen === 'home' && data?.completed)) ? '✓ 카페 수업 완료' : '카페에서 주문하기'}</small></div>
      </li>)}</ol>
    </aside>
  </section>;
}

function Scene({ label, lesson }) {
  return <div className={`learn-scene${lesson ? ' learn-scene-short' : ''}`}><span>{label}</span></div>;
}
