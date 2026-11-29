import React, { useEffect, useRef, useState } from 'react';
import { api, json, withDeadline } from './api.js';
import { playAudio, playbackMessage, recordingMessage, startCapture } from './audio.js';
import './learning.css';

const steps = ['한 문장으로 요청하기', '짧게 주고받기', '달라진 상황에 대응하기', '내 이야기를 이어가기', '의견과 이유 나누기'];
const completionLabels = { assisted: '도움받아 완료', independent: '혼자 해냄' };
const pending = new Set(['queued', 'processing']);
const turnStatuses = new Set([...pending, 'confirm', 'evaluated', 'discarded', 'failed']);
const catalogUnavailable = '회화 학습을 연결하고 있어요. 잠시 후 다시 시도해 주세요.';
const messages = {
  queued: '녹음을 받았어요. 처리 순서를 기다리고 있어요.',
  processing: '녹음을 확인하고 있어요.',
  discarded: '새로 녹음해 주세요.',
};
const failures = {
  speech_not_detected: '목소리를 인식하지 못했어요. 마이크 가까이에서 다시 녹음해 주세요.',
  expired: '녹음을 처리하거나 확인할 시간이 지났어요. 다시 녹음해 주세요.',
  uncertain: '말한 뜻을 확인하기 어려웠어요. 다시 녹음해 주세요.',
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
  const screen = !attemptId ? 'home' : data?.completed ? 'result' : 'lesson';
  const followupOpen = data?.followup?.state === 'open';
  const catalogAttempt = Boolean(data?.lesson_id && (data.lesson_id !== 'cafe' || data.version > 1));
  const awaitingResult = turn?.result?.outcome === 'achieved' && (screen === 'lesson' || followupOpen);

  function requireFollowup(value) {
    if (followupOpen && !value.followup) {
      throw new Error('선택 연습을 연결하고 있어요. 잠시 후 다시 시도해 주세요.');
    }
  }

  function requireTurn(value) {
    requireFollowup(value);
    if (!turnStatuses.has(value.status)) throw new Error(catalogUnavailable);
  }

  function update(attempt) {
    requireFollowup(attempt);
    if (catalogAttempt && !attempt.lesson_id) throw new Error(catalogUnavailable);
    setPollError('');
    setData(attempt);
    setTurn(attempt.completed ? attempt.followup?.turn : attempt.turn);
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

  useEffect(() => { heading.current?.focus(); }, [screen, data?.title]);

  useEffect(() => {
    if (!turn || (!awaitingResult && !pending.has(turn.status) && turn.status !== 'confirm')) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    async function poll() {
      try {
        const next = awaitingResult ? turn : await learningApi(signal, `/learning/turns/${turn.id}`);
        requireTurn(next);
        if (next.result?.outcome === 'achieved') {
          const attempt = await learningApi(signal, attemptPath);
          if (!signal.aborted) update(attempt);
        } else if (!signal.aborted) {
          setPollError('');
          setTurn(next);
        }
      } catch (err) {
        if (!signal.aborted) setPollError(err.message);
      } finally {
        if (!signal.aborted) timer = setTimeout(poll, turn.status === 'confirm' ? 5000 : 1000);
      }
    }
    timer = setTimeout(poll, turn.status === 'confirm' ? 5000 : 700);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [turn?.id, turn?.status, awaitingResult, attemptPath, followupOpen, catalogAttempt]);

  async function run(action) {
    const signal = scope.current.signal;
    setBusy(true);
    setError('');
    try { await action(signal); }
    catch (err) { if (!signal.aborted) setError(err.message); }
    finally { if (!signal.aborted) setBusy(false); }
  }

  function start(lesson) {
    if (startKey.current?.lesson !== lesson) startKey.current = { lesson, id: crypto.randomUUID() };
    const { id } = startKey.current;
    return run(async signal => {
      const next = await learningApi(signal, `/learning/starts/${id}`, json('PUT', { lesson }));
      if (!signal.aborted) onNavigate(next.id);
    });
  }

  function enter(lesson) {
    if (lesson.active_id) onNavigate(lesson.active_id);
    else void start(lesson.lesson_id);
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
        stop = await playAudio(`/api${attemptPath}/clerk-audio${followupOpen ? '?followup=true' : ''}`, () => {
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
        const path = `${attemptPath}/turns/${clip.id}${followupOpen ? '?followup=true' : ''}`;
        const next = await learningApi(signal, path, { method: 'PUT', body: clip.blob }, 30000);
        if (!signal.aborted) {
          requireTurn(next);
          setPollError('');
          setClip(null);
          setTurn(next);
        }
      } catch (err) {
        if (err.status === 400 && !signal.aborted) setClip(null);
        if (err.status === 409 && !signal.aborted) {
          const updated = await learningApi(signal, attemptPath);
          if (!signal.aborted) {
            update(updated);
            setClip(null);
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
        requireTurn(next);
        setPollError('');
        setTurn(next);
      }
    });
  }

  function skipFollowup() {
    return run(async signal => {
      skipPlayback();
      const next = await learningApi(signal, `${attemptPath}/followup/skip`, { method: 'PUT' });
      if (!signal.aborted) {
        setClip(null);
        update(next);
      }
    });
  }

  const locked = busy || awaitingResult || pending.has(turn?.status) || turn?.status === 'confirm';
  const feedback = recording === 'requesting' ? '마이크 권한을 확인하고 있어요.'
    : recording === 'recording' ? '녹음 중이에요.' : recording === 'finishing' ? '녹음을 준비하고 있어요.'
    : clip ? '녹음이 준비됐어요.' : turn?.status === 'failed'
      ? failures[turn.result?.error_code] || '녹음을 처리하지 못했어요. 다시 녹음해 주세요.'
      : turn?.result?.guidance || messages[turn?.status];
  const current = data?.route?.find(lesson => lesson.lesson_id === data.next_lesson);
  const stage = data?.stage_completion;
  const isCheck = data?.lesson_id === "dessert-check";
  const title = screen === "result" ? data.success : screen === "lesson" ? data?.title || "수업" : "회화 학습";
  const sceneDialogue = (line, label) => <>
    <h2 className="learn-bubble" lang="en">{line}</h2>
    <button className="learn-secondary" disabled={playing || recording !== "idle"} onClick={play}>
      {playing ? "재생 중…" : label}
    </button>
    {playing && <button className="learn-secondary" onClick={skipPlayback}>음성 건너뛰기</button>}
  </>;
  const recorder = <div className="learn-actions">
    {clip && <button className="learn-action" disabled={locked} onClick={submit}>녹음 보내기</button>}
    <button className={clip ? "learn-secondary" : "learn-action"}
      disabled={locked || recording === "finishing"}
      onClick={recording === "requesting" ? cancelMicrophoneRequest : recording === "recording" ? finish : begin}>
      {recording === "requesting" ? "마이크 요청 취소" : recording === "recording" ? "녹음 끝내기" : clip ? "다시 녹음" : "말하기"}
    </button>
  </div>;
  const turnFeedback = <>
    {turn?.status === "confirm" && <div className="learn-hint">
      <p>이렇게 들렸어요. 맞게 들렸나요?</p>
      <p lang={/[가-힣]/.test(turn.transcript) ? "ko" : "en"}>{turn.transcript}</p>
      <div className="learn-actions">
        <button className="learn-secondary" disabled={busy} onClick={() => confirm(false)}>재녹음</button>
        <button className="learn-secondary" disabled={busy} onClick={() => confirm(true)}>전사 확인</button>
      </div>
    </div>}
    {turn?.status === "evaluated" && turn.result?.suggested_expression &&
      <p className="learn-hint" lang="en">{turn.result.suggested_expression}</p>}
    <p role="status">{feedback}</p>
  </>;

  return <section className="learning">
    <div>
      {attemptId && <button className="learn-back" onClick={() => onNavigate(null)}>‹ 회화 학습</button>}
      <h1 className="learn-title" ref={heading} tabIndex={-1}>{title}</h1>
      {screen === "home" && data && <>
        {current && <article className="learn-card">
          <Scene label={current.scene} id={current.lesson_id}/>
          <div className="learn-body">
            <h2>{current.title}</h2>
            <p>{current.goal}</p>
            <div className="learn-actions">
              <button className="learn-action" disabled={busy} onClick={() => enter(current)}>
                {current.active_id ? "연습 이어하기" : current.lesson_id === "dessert-check" ? "확인 시작" : "▶ 연습 시작"}
              </button>
            </div>
          </div>
        </article>}
        {stage && <article className="learn-card learn-body">
          <h2>1단계 완료</h2>
          <p className="learn-done">{completionLabels[stage.result]}</p>
          <button className="learn-secondary" onClick={() => onNavigate(stage.attempt_id)}>1단계 결과 보기</button>
        </article>}
        <section className="learn-card learn-body learn-lessons" aria-label="1단계 장면">
          <h2>1단계 장면</h2>
          <ol>{data.route?.map(lesson => <li key={lesson.lesson_id}>
            <strong>{lesson.title}</strong>
            {lesson.completed && <div className="learn-actions">
              <button className="learn-secondary" disabled={busy} onClick={() => enter(lesson)}>
                {lesson.active_id ? "복습 이어하기" : "복습하기"}
              </button>
              <button className="learn-secondary" onClick={() => onNavigate(lesson.result_id)}>수업 결과 보기</button>
            </div>}
            <small>{lesson.completed ? "완료" : lesson.available ? "연습 가능" : "앞 수업 완료 후 열려요"}</small>
          </li>)}</ol>
        </section>
      </>}
      {screen === "lesson" && data && <>
        <p className="learn-intro">{data.goal}</p>
        <article className="learn-card">
          <Scene label={data.role} id={data.lesson_id} lesson/>
          <div className="learn-body">
            {sceneDialogue(data.line, data.lesson_id === "directions" ? "지나가는 사람 대사 듣기" : "점원 대사 듣기")}
            <details className="learn-hint">
              <summary>녹음 및 데이터 처리 안내</summary>
              <p>보낸 녹음을 전사하고 평가해요. 원본은 암호화해 저장하고 전사가 끝나거나 작업이 최종 실패 또는 만료되면 삭제 대기열에 넣어요.</p>
              <p>거절한 전사와 확인 시간이 지난 전사, 작업이 최종 실패한 전사는 지워요. 유효한 전사와 피드백, 평가 근거와 완료 기록은 계정에 남아요.</p>
              {data.processing_providers &&
                <p>현재 음성 인식에는 {data.processing_providers.stt}, 평가가 필요한 경우에는 {data.processing_providers.evaluation}을 사용해요.</p>}
            </details>
            {recorder}
            {data.hints.map(item => <p className="learn-hint" key={item.label}><strong>{item.label}</strong> <span lang={item.lang}>{item.text}</span></p>)}
            {data.hints.length < (data.hint_labels?.length ?? 0) && <button className="learn-secondary"
                disabled={locked} onClick={showHint}>{data.hint_labels[data.hints.length]} 힌트 열기</button>}
            {turnFeedback}
          </div>
        </article>
      </>}
      {screen === "result" && <article className="learn-card learn-body">
        <span className="learn-medal" aria-hidden="true">★</span>
        {stage && <p className="learn-done">1단계 완료 · {completionLabels[stage.result]}</p>}
        {(!isCheck || stage?.attempt_id !== data.id) && <p>{stage ? '이번 장면 · ' : ''}{completionLabels[data.completion]}</p>}
        <p role="status">{data.turn?.result?.guidance}</p>
        {data.turn?.result?.suggested_expression && <p className="learn-hint" lang="en">{data.turn.result.suggested_expression}</p>}
        {data.followup && <section className="learn-followup" aria-labelledby="learn-followup-title">
          <h2 id="learn-followup-title">선택 연습</h2>
          {followupOpen && <>
            <p>{data.followup.goal}</p>
            {sceneDialogue(data.followup.line, "후속 질문 듣기")}
            {recorder}
            {turnFeedback}
            <button className="learn-secondary" disabled={locked || recording !== "idle"} onClick={skipFollowup}>선택 연습 건너뛰기</button>
          </>}
          {data.followup.state === "skipped" && <p>선택 연습을 건너뛰었어요.</p>}
          {data.followup.state === "answered" && <p>선택 연습 완료 · {data.followup.turn.result.guidance}</p>}
        </section>}
        <div className="learn-actions">
          <button className="learn-action" onClick={() => onNavigate(null)}>학습 홈</button>
          <button className="learn-secondary" disabled={busy} onClick={() => start(data.lesson_id)}>다시 도전하기</button>
        </div>
      </article>}
      {!data && !error && <p role="status">수업을 불러오고 있어요…</p>}
      {(error || pollError) && <p className="learn-error" role="alert">{error || pollError}</p>}
      {!data && error && <button className="learn-secondary" onClick={() => window.location.reload()}>다시 불러오기</button>}
    </div>
    <aside className="learn-card learn-route" aria-labelledby="learning-route">
      <h2 id="learning-route">학습 여정</h2>
      <ol>{steps.map((step, index) => <li key={step} aria-current={index === 0 ? "step" : undefined}>
        <span aria-hidden="true">{index + 1}</span>
        <div><strong>{step}</strong><small>{index ? "준비 중" : stage ? "✓ 1단계 완료" : "1단계 연습"}</small></div>
      </li>)}</ol>
    </aside>
  </section>;
}

const sceneIcons = { shop: "🧢", directions: "📍", "dessert-check": "🍰" };

function Scene({ label, lesson, id }) {
  return <div className={`learn-scene${lesson ? " learn-scene-short" : ""}`} data-lesson={id}>
    {sceneIcons[id] && <div className="learn-scene-icon" aria-hidden="true">{sceneIcons[id]}</div>}
    <span>{label}</span>
  </div>;
}
