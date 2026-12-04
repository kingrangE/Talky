import React, { useEffect, useRef, useState } from 'react';
import PilotReview from './PilotReview.jsx';
import { api, json, withDeadline } from './api.js';
import { playAudio, playbackMessage, recordingMessage, startCapture } from './audio.js';
import { RecognitionDots, RecordingWave } from './RecordingIndicators.jsx';
import { SaveExpression } from './ExpressionCards.jsx';
import './learning.css';

const steps = ['한 문장으로 요청하기', '짧게 주고받기', '달라진 상황에 대응하기', '내 이야기를 이어가기', '의견과 이유 나누기'];
const completionLabels = { assisted: '도움받아 완료', independent: '혼자 해냄' };
const pending = new Set(['queued', 'processing']);
const turnStatuses = new Set([...pending, 'confirm', 'evaluated', 'discarded', 'failed']);
const catalogUnavailable = '회화 학습을 연결하고 있어요. 잠시 후 다시 시도해 주세요.';
const variants = { help: '도움', basic: '기본', challenge: '도전' };
const messages = {
  queued: '녹음을 받았어요. 처리 순서를 기다리고 있어요.',
  processing: '음성을 인식하고 있어요.',
  discarded: '새로 녹음해 주세요.',
};
const failures = {
  speech_not_detected: '목소리를 인식하지 못했어요. 마이크 가까이에서 다시 녹음해 주세요.',
  expired: '녹음을 처리하거나 확인할 시간이 지났어요. 다시 녹음해 주세요.',
  uncertain: '말한 뜻을 확인하기 어려웠어요. 다시 녹음해 주세요.',
  question_changed: '질문이 바뀌었어요. 현재 질문을 다시 확인해 주세요.',
};

const advances = turn => turn?.result?.outcome === 'achieved' || turn?.result?.question_changed;
const questionQuery = id => id ? `?question=${encodeURIComponent(id)}` : '';

function learningApi(signal, path, options = {}, timeout = 8000) {
  return withDeadline(signal, timeout, requestSignal => api(path, { ...options, signal: requestSignal }));
}

function TranscriptConfirmation({ transcript, busy, onConfirm }) {
  const [draft, setDraft] = useState(null);
  const editor = useRef(null);
  const editing = draft !== null;
  const value = editing ? draft.trim() : transcript;
  const unsupported = /\p{L}/u.test(value) && !/[\p{Script=Latin}\p{Script=Hangul}]/u.test(value);
  const tooLong = editing && draft.length > 4000;

  useEffect(() => {
    if (!editing) return;
    const element = editor.current;
    element.focus();
    const selection = window.getSelection();
    selection?.collapse(element, element.childNodes.length);
  }, [editing]);

  function cancelEdit() {
    editor.current.textContent = transcript;
    setDraft(null);
  }
  return <div className="learn-hint">
    <p>{unsupported ? '한국어 또는 영어로 인식하지 못했어요. 문장을 수정하거나 다시 녹음해 주세요.'
      : '이렇게 들렸어요. 맞게 들렸나요?'}</p>
    <p ref={editor} className="learn-transcript" lang={unsupported ? 'und' : /[가-힣]/.test(value) ? 'ko' : 'en'}
      role={editing ? 'textbox' : undefined} aria-label={editing ? '수정할 문장' : undefined}
      aria-multiline={editing ? true : undefined} aria-disabled={editing && busy ? true : undefined}
      contentEditable={editing && !busy ? 'plaintext-only' : undefined} suppressContentEditableWarning
      onInput={event => setDraft(event.currentTarget.innerText ?? event.currentTarget.textContent)}>
      {transcript}
    </p>
    {tooLong && <p role="alert">문장을 4,000자 이하로 줄여 주세요.</p>}
    <div className="learn-actions">
      <button className="learn-secondary" disabled={busy} onClick={() => onConfirm(false)}>다시 녹음할게요!</button>
      <button className="learn-secondary" disabled={busy}
        onClick={editing ? cancelEdit : () => setDraft(transcript)}>
        {editing ? '수정 취소' : '제가 수정할게요!'}
      </button>
      <button className="learn-action" disabled={busy || !value || unsupported || tooLong}
        onClick={() => onConfirm(true, editing ? value : undefined)}>
        {editing ? '이렇게 제출할게요!' : '맞아요!'}
      </button>
    </div>
  </div>;
}

function LevelFinish({ level, completionId }) {
  const [animate, setAnimate] = useState(false);
  useEffect(() => {
    if (!completionId) return;
    const key = `talky:level-finish:${completionId}`;
    try {
      if (window.localStorage.getItem(key)) return;
      window.localStorage.setItem(key, '1');
      setAnimate(true);
    } catch { /* The completion message also works with storage disabled. */ }
  }, [completionId]);
  return <p className={`learn-level-finish${animate ? ' is-new' : ''}`}>
    <span className="learn-level-star" aria-hidden="true">★</span>Level {level}의 5단계를 모두 마쳤어요!
  </p>;
}

const reportSections = [
  ['learned', '배운 내용'], ['utterances', '내가 말한 문장'], ['recommendations', '다음 연습'],
  ['weak_points', '더 연습할 점'], ['vocabulary', '어휘'], ['grammar', '문법'],
];

function LevelReport({ level }) {
  const [open, setOpen] = useState(false);
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!open || report) return;
    const controller = new AbortController();
    setError('');
    learningApi(controller.signal, `/learning/reports/${level}`).then(value => {
      if (!controller.signal.aborted) setReport(value);
    }, err => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [open, report, retry, level]);
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Level {level} 리포트</summary>
    {open && (report ? <>
      {reportSections.map(([key, label]) => report[key]?.length > 0 && <section key={key}>
        <h3>{label}</h3>
        <ul>{report[key].map((item, index) => <li key={index}>
          {key === 'utterances' ? <>{item.stage}단계 · <q lang="en">{item.quote}</q></> : item.text}
          {item.situation && <p>{item.situation}</p>}
          {item.example && <p lang="en">{item.example}</p>}
        </li>)}</ul>
      </section>)}
      {!reportSections.some(([key]) => report[key]?.length) && <p>보관된 발화 기록이 없어요.</p>}
    </> : error ? <><p role="alert">{error}</p><button className="learn-secondary" onClick={() => setRetry(value => value + 1)}>리포트 다시 불러오기</button></> : <p role="status">리포트를 불러오고 있어요.</p>)}
  </details>;
}

export default function Learning(props) {
  return <LearningScreen key={props.attemptId || 'home'} {...props}/>;
}

function LearningScreen({ attemptId, onNavigate, onCards, reviewCardId }) {
  const [journey, setJourney] = useState(null);
  const [data, setData] = useState(null);
  const [turn, setTurn] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const [playing, setPlaying] = useState(false);
  const [recording, setRecording] = useState('idle');
  const [clip, setClip] = useState(null);
  const [sendingAudio, setSendingAudio] = useState(false);
  const [textAnswer, setTextAnswer] = useState('');
  const textRequest = useRef(null);
  const [lastTextId, setLastTextId] = useState(null);
  const draftKey = `talky:opinion-answer:${attemptId}`;
  const actionPending = useRef(false);
  const finishedHere = useRef(false);
  const opinion = data?.lesson_id === 'opinion-reason';
  const textAllowed = opinion || (!reviewCardId && data?.question_id && (data.stage >= 2 || data.level > 1));
  const heading = useRef(null);
  const reportsHeading = useRef(null);
  const scope = useRef(null);
  const capture = useRef(null);
  const captureRequest = useRef(0);
  const playback = useRef(null);
  const startKey = useRef(null);
  const cardRead = useRef(0);
  const attemptPath = `/learning/attempts/${encodeURIComponent(attemptId)}`;
  const review = Boolean(reviewCardId);
  const screen = !attemptId ? 'home' : data?.completed ? 'result' : 'lesson';
  const followupOpen = data?.followup?.state === 'open';
  const catalogAttempt = Boolean(data?.lesson_id && (data.lesson_id !== 'cafe' || data.version > 1));
  const awaitingResult = advances(turn) && (screen === 'lesson' || followupOpen);

  function requireFollowup(value) {
    if (followupOpen && !value.followup) {
      throw new Error('선택 연습을 연결하고 있어요. 잠시 후 다시 시도해 주세요.');
    }
  }

  function requireTurn(value) {
    requireFollowup(value);
    if (!turnStatuses.has(value.status) || (data?.question_id && value.question_id !== data.question_id)) {
      throw new Error(catalogUnavailable);
    }
  }

  function update(attempt) {
    requireFollowup(attempt);
    if (catalogAttempt && !attempt.lesson_id) throw new Error(catalogUnavailable);
    if (data?.question_id && data.question_id !== attempt.question_id) {
      skipPlayback();
      setClip(null);
      setTextAnswer('');
      setLastTextId(null);
      textRequest.current = null;
      sessionStorage.removeItem(draftKey);
    }
    if (attempt.completed) {
      if (data && !data.completed) finishedHere.current = true;
      sessionStorage.removeItem(draftKey);
    }
    setPollError('');
    setData(attempt);
    setTurn(attempt.completed ? attempt.followup?.turn : attempt.turn);
  }

  function unavailable(err) {
    if (!review || err.status !== 404) return false;
    scope.current.abort();
    capture.current?.cancel();
    capture.current = null;
    skipPlayback();
    setData(null);
    setTurn(null);
    setClip(null);
    setError('이 말하기 복습을 열 수 없어요. 카드로 돌아가 확인해 주세요.');
    return true;
  }

  useEffect(() => {
    const controller = new AbortController();
    scope.current = controller;
    void learningApi(controller.signal, attemptId ? attemptPath : '/learning').then(value => {
      if (controller.signal.aborted) return;
      if ((value.review_card_id ?? null) !== (reviewCardId ?? null)) {
        setError('이 활동을 열 수 없어요.');
      } else if (attemptId) {
        update(value);
        if (value.lesson_id === 'opinion-reason' || value.question_id && (value.stage >= 2 || value.level > 1)) {
          const saved = JSON.parse(sessionStorage.getItem(draftKey));
          if (saved && saved.question === (value.question_id ?? undefined) && !value.completed && (!value.turn || value.turn.id === saved.id)) {
            setLastTextId(saved.id);
            setTextAnswer(saved.text);
            if (!value.turn) textRequest.current = saved;
          } else sessionStorage.removeItem(draftKey);
        }
      }
      else setData(value);
    }, err => { if (!controller.signal.aborted && !unavailable(err)) setError(err.message); });
    return () => {
      controller.abort();
      capture.current?.cancel();
      capture.current = null;
      playback.current?.();
      playback.current = null;
    };
  }, [attemptId, reviewCardId]);

  useEffect(() => { heading.current?.focus(); }, [screen, data?.title]);

  useEffect(() => {
    if (!turn || (!awaitingResult && !pending.has(turn.status) && turn.status !== 'confirm')) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;
    const delay = turn.status === 'confirm' ? 5000 : pending.has(turn.status) && !turn.transcript ? 400 : 1000;
    async function poll() {
      try {
        const next = awaitingResult ? turn : await learningApi(signal, `/learning/turns/${turn.id}`);
        requireTurn(next);
        if (advances(next)) {
          const attempt = await learningApi(signal, attemptPath);
          if (!signal.aborted) update(attempt);
        } else if (!signal.aborted) {
          setPollError('');
          setTurn(next);
        }
      } catch (err) {
        if (!signal.aborted && !unavailable(err)) setPollError(err.message);
      } finally {
        if (!signal.aborted) timer = setTimeout(poll, delay);
      }
    }
    timer = setTimeout(poll, delay);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [turn?.id, turn?.status, Boolean(turn?.transcript), awaitingResult, attemptPath, followupOpen, catalogAttempt, data?.question_id]);

  async function run(action) {
    if (actionPending.current) return;
    actionPending.current = true;
    const signal = scope.current.signal;
    setBusy(true);
    setError('');
    try { await action(signal); }
    catch (err) {
      if (!signal.aborted && err.status === 409 && data?.question_id) {
        try {
          const updated = await learningApi(signal, attemptPath);
          if (!signal.aborted) update(updated);
        } catch (refreshError) {
          if (!signal.aborted) setPollError(refreshError.message);
        }
      }
      if (!signal.aborted && !unavailable(err)) setError(err.message);
    }
    finally { actionPending.current = false; if (!signal.aborted) setBusy(false); }
  }

  function start(lesson, variant) {
    const level = data?.level;
    if (startKey.current?.lesson !== lesson || startKey.current?.level !== level) startKey.current = { lesson, level, id: crypto.randomUUID() };
    const { id } = startKey.current;
    return run(async signal => {
      const next = await learningApi(signal, `/learning/starts/${id}`, json('PUT', { lesson, variant, level }));
      if (signal.aborted) return;
      if (lesson === 'opinion-reason' && next.lesson_id !== lesson) throw new Error(catalogUnavailable);
      if (variant && !variants[next.variant]) throw new Error(catalogUnavailable);
      if (variant && next.variant !== variant) {
        setData(value => ({ ...value, next_course: { ...value.next_course, active_id: next.id, active_variant: next.variant } }));
        setError(`이미 ${variants[next.variant]} 난이도 수업이 열려 있어요. 확인 후 이어서 연습해 주세요.`);
        return;
      }
      onNavigate(next.id);
    });
  }

  function enter(lesson) {
    if (lesson.active_id) onNavigate(lesson.active_id);
    else void start(lesson.lesson_id, lesson.selected);
  }

  function chooseVariant(variant) {
    return run(async signal => {
      const offer = await learningApi(signal, '/learning/stage-two/selection', json('PUT', { variant }));
      if (!signal.aborted) setData(value => ({ ...value, next_course: offer }));
    });
  }

  function showHint() {
    return run(async signal => {
      const path = `${attemptPath}/hints/${data.hints.length + 1}${questionQuery(data.question_id)}`;
      const next = await learningApi(signal, path, { method: 'PUT' });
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
        const query = followupOpen ? '?followup=true' : questionQuery(data.question_id);
        stop = await playAudio(`/api${attemptPath}/clerk-audio${query}`, () => {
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
      if (!signal.aborted) {
        const recording = { blob, id: crypto.randomUUID(), question: data.question_id, followup: followupOpen };
        setClip(recording);
        void submit(recording);
      }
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
      const active = await startCapture(null, data.record_seconds);
      if (signal.aborted || request !== captureRequest.current) active.cancel();
      else {
        capture.current = active;
        const settled = () => { if (!signal.aborted && capture.current === active) void finish(); };
        void active.finished.then(settled, settled);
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

  function submit(clip) {
    return run(async signal => {
      setSendingAudio(true);
      try {
        const params = new URLSearchParams({ review_transcript: 'true' });
        if (clip.followup) params.set('followup', 'true');
        else if (clip.question) params.set('question', clip.question);
        const path = `${attemptPath}/turns/${clip.id}?${params}`;
        const next = await learningApi(signal, path, { method: 'PUT', body: clip.blob }, 30000);
        if (!signal.aborted) {
          requireTurn(next);
          setPollError('');
          setClip(null);
          setTurn(next);
        }
      } catch (err) {
        if (err.status === 400 && !signal.aborted) setClip(null);
        if (err.status === 409 && !signal.aborted && !data.question_id) {
          const updated = await learningApi(signal, attemptPath);
          if (!signal.aborted) {
            update(updated);
            setClip(null);
          }
        }
        if (err.name === 'TimeoutError') throw new Error('응답이 늦어지고 있어요. 같은 녹음을 다시 보내 접수 상태를 확인해 주세요.');
        throw err;
      } finally {
        if (!signal.aborted) setSendingAudio(false);
      }
    });
  }

  function submitText(event) {
    event.preventDefault();
    const text = textAnswer.trim();
    if (!text || locked || recording !== 'idle') return;
    if (textRequest.current?.text !== text) textRequest.current = { id: crypto.randomUUID(), text, question: data.question_id ?? undefined };
    setLastTextId(textRequest.current.id);
    sessionStorage.setItem(draftKey, JSON.stringify(textRequest.current));
    return run(async signal => {
      const next = await learningApi(signal, `${attemptPath}/turns/${textRequest.current.id}/text${questionQuery(data.question_id)}`, json('PUT', { text }), 30000);
      if (!signal.aborted) {
        requireTurn(next);
        textRequest.current = null;
        setTurn(next);
      }
    });
  }

  function confirm(accept, transcript) {
    return run(async signal => {
      const next = await learningApi(signal, `${attemptPath}/turns/${turn.id}/confirmation`, json('PUT', { accept, transcript }));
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
  const failedFeedback = turn?.id && turn.id === lastTextId
    ? '글로 쓴 답변을 평가하지 못했어요. 내용을 확인하고 다시 보내 주세요.'
    : textAllowed && turn?.result?.error_code !== 'speech_not_detected'
      ? '답변을 평가하지 못했어요. 글이나 말로 다시 답해 주세요.'
      : failures[turn?.result?.error_code] || '녹음을 처리하지 못했어요. 다시 녹음해 주세요.';
  const recognizing = pending.has(turn?.status) && !turn.transcript && turn.id !== lastTextId;
  const feedback = recording === 'requesting' ? '마이크 권한을 확인하고 있어요.'
    : recording === 'recording' ? '녹음 중이에요.' : recording === 'finishing' ? '녹음을 준비하고 있어요.'
    : clip ? (sendingAudio ? '녹음을 보내고 있어요.' : '같은 녹음을 다시 보낼 수 있어요.') : turn?.status === 'failed'
      ? failedFeedback
      : pending.has(turn?.status) && turn.transcript ? '답변을 평가하고 있어요.'
      : recognizing ? messages[turn.status]
      : turn?.result?.guidance || (textAllowed && pending.has(turn?.status) ? '답변을 처리하고 있어요.' : messages[turn?.status]);
  const stage = !opinion && (!attemptId || !data?.stage || data.stage === 1) && data?.stage_completion;
  const offer = data?.next_course;
  const level = data?.level ?? 1;
  const levelHome = attemptId ? journey : data;
  const preparation = levelHome?.preparation;
  const preparing = preparation?.status === 'queued' || preparation?.status === 'processing';
  const finalResult = screen === 'result' && data.stage === 5 && !review;
  const [refreshError, setRefreshError] = useState('');
  useEffect(() => {
    if (!attemptId || review || !data?.stage || (data.stages && !finalResult)) return;
    const controller = new AbortController();
    learningApi(controller.signal, '/learning').then(value => {
      if (!controller.signal.aborted) { setJourney(value); setRefreshError(''); }
    }, err => { if (!controller.signal.aborted) setRefreshError(err.message); });
    return () => controller.abort();
  }, [attemptId, review, data?.stage, data?.stages, data?.completed, data?.followup?.state, finalResult]);

  useEffect(() => {
    if (!preparing) return;
    const controller = new AbortController();
    let timer;
    let reading = false;
    async function refresh() {
      if (reading || controller.signal.aborted) return;
      clearTimeout(timer);
      reading = true;
      try {
        const value = await learningApi(controller.signal, '/learning');
        if (!controller.signal.aborted) {
          (attemptId ? setJourney : setData)(value);
          setRefreshError('');
        }
      } catch (err) { if (!controller.signal.aborted) setRefreshError(err.message); }
      finally {
        reading = false;
        if (!controller.signal.aborted) timer = setTimeout(refresh, 3000);
      }
    }
    timer = setTimeout(refresh, 3000);
    window.addEventListener('focus', refresh);
    return () => { controller.abort(); clearTimeout(timer); window.removeEventListener('focus', refresh); };
  }, [preparing, preparation?.level, attemptId]);

  const routeStages = data?.stages ?? journey?.stages;
  const routeLevel = data?.stages ? level : journey?.level ?? level;
  const stages = routeLevel === level ? routeStages : null;
  const graduation = levelHome?.preparation?.level === level + 1 || levelHome?.reports?.some(report => report.level === level);
  const showFinish = graduation && (finalResult || !attemptId);
  const completionId = levelHome?.level === level
    ? levelHome.stages?.find(item => item.stage === 5)?.result_id
    : finalResult && finishedHere.current ? data.id : null;
  const reports = levelHome?.reports;
  const currentStage = routeStages?.find(item => item.available && !item.completed);
  const generated = level > 1;
  const first = stages?.find(item => item.stage === 1);
  const current = first?.active_id ? first : data?.route?.find(lesson => lesson.lesson_id === data.next_lesson);
  const next = data?.next_stage?.available ? data.next_stage : null;
  const stageOneLabel = first ? (first.completed ? '1단계 완료' : '1단계 확인 완료')
    : followupOpen ? '1단계 확인 완료' : '1단계 완료';
  const canRetry = !data?.stage || (!generated && data.stage === 1) || stages?.some(item => item.stage === data.stage && item.available);
  const isCheck = data?.lesson_id === "dessert-check";
  const feedbackCard = data?.card_sources?.find(source => source.kind === 'feedback' && !source.expression);
  function syncCardSources() {
    const { signal } = scope.current;
    const read = ++cardRead.current;
    void learningApi(signal, attemptPath).then(attempt => {
      if (!signal.aborted && read === cardRead.current) {
        setData(value => value?.card_sources && attempt.card_sources ? {
          ...value,
          card_sources: value.card_sources.map(source =>
            attempt.card_sources.find(item => item.kind === source.kind && item.id === source.id) ?? source),
        } : value);
      }
    }, err => { if (!signal.aborted) unavailable(err); });
  }
  useEffect(() => {
    if (!attemptId) return;
    window.addEventListener('focus', syncCardSources);
    return () => window.removeEventListener('focus', syncCardSources);
  }, [attemptId, reviewCardId]);
  const displayedHints = (examplesOnly = false) => (data.hints ?? []).map((item, index) => {
    const source = data.card_sources?.find(card => card.kind === 'example' && card.hint_index === index);
    if (examplesOnly && !source) return null;
    return <div className="learn-hint" key={item.label}>
      <p><strong>{item.label}</strong> <span lang={item.lang}>{item.text}</span></p>
      {source && <SaveExpression key={source.id} attemptId={attemptId} source={source} onSaved={syncCardSources}/>}
    </div>;
  });
  const practiced = data?.card_sources?.filter(source => source.kind === 'feedback' && source.expression);
  const practicedExpressions = practiced?.length > 0 && <section className="learn-followup" aria-label="연습한 표현">
    <h2>연습한 표현</h2>
    {practiced.map(source => <div className="learn-hint" key={source.id}>
      <p lang="en">{source.expression}</p>
      <SaveExpression attemptId={attemptId} source={source} onSaved={syncCardSources}/>
    </div>)}
  </section>;
  const title = screen === "result" ? data.success : screen === "lesson" ? data?.title || "수업" : generated ? `Level ${level} 회화 학습` : "회화 학습";
  const sceneDialogue = (line, label) => <>
    <h2 className="learn-bubble" lang="en">{line}</h2>
    <button className="learn-secondary" disabled={playing || recording !== "idle"} onClick={play}>
      {playing ? "재생 중…" : label}
    </button>
    {playing && <button className="learn-secondary" onClick={skipPlayback}>음성 건너뛰기</button>}
  </>;
  const recorder = <div className="learn-actions">
    {clip && !busy && <button className="learn-action" disabled={locked} onClick={() => submit(clip)}>
      다시 보내기
    </button>}
    <button className={clip ? "learn-secondary" : "learn-action"}
      disabled={locked || recording === "finishing"}
      onClick={recording === "requesting" ? cancelMicrophoneRequest : recording === "recording" ? finish : begin}>
      {recording === "requesting" ? "마이크 요청 취소" : recording === "recording" ? "녹음 끝내기" : clip ? "다시 녹음" : "말하기"}
    </button>
    {recording === 'recording' && <RecordingWave capture={capture.current}/>}
  </div>;
  const turnFeedback = <>
    {turn?.status === 'confirm' && <TranscriptConfirmation key={turn.id} transcript={turn.transcript}
      busy={busy} onConfirm={confirm}/>}
    {pending.has(turn?.status) && turn.transcript && <div className="learn-hint">
      <strong>이번 답변</strong>
      <p lang={/[가-힣]/.test(turn.transcript) ? 'ko' : 'en'}>{turn.transcript}</p>
    </div>}
    {turn?.status === "evaluated" && turn.result?.suggested_expression &&
      <details className="learn-hint" key={turn.id}>
        <summary>추천 표현 보기</summary>
        <p lang="en">{turn.result.suggested_expression}</p>
      </details>}
    <p role="status">{feedback}{(recognizing || sendingAudio) && <RecognitionDots/>}</p>
  </>;
  const course = offer && <article className="learn-card learn-body learn-course">
    <h2>{offer.title}</h2>
    <p>{variants[offer.recommended]} 추천 · {offer.reason}</p>
    {offer.active_variant && <p>열린 수업의 난이도는 {variants[offer.active_variant]}이에요. 선택을 바꾸면 다음 새 수업에 적용돼요.</p>}
    <div className="learn-actions">
      <div className="learn-variants" role="group" aria-label="난이도">
        {Object.entries(variants).map(([id, label]) => <button key={id} className="learn-secondary"
          aria-pressed={offer.selected === id} disabled={busy} onClick={() => chooseVariant(id)}>{label}</button>)}
      </div>
      <button className="learn-action" disabled={busy} onClick={() => enter(offer)}>
        {offer.active_id ? '2단계 수업 이어하기' : offer.result_id ? '2단계 수업 다시 시작' : '2단계 수업 시작'}
      </button>
      {offer.result_id && offer.result_id !== data.id && <button className="learn-secondary"
        onClick={() => onNavigate(offer.result_id)}>2단계 수업 결과 보기</button>}
    </div>
  </article>;

  return <section className={review || opinion ? "learning learn-review" : "learning"}>
    <div>
      <nav className="learn-menu" aria-label="회화 학습 메뉴">
        {attemptId && <button className="learn-back" onClick={() => onNavigate(null)}>
          {review ? '‹ 카드로 돌아가기' : '‹ 회화 학습'}
        </button>}
        {!review && <button className="learn-secondary" onClick={onCards}>내 표현 카드</button>}
        {(screen === 'home' || finalResult) && reports?.length > 0 && <button className="learn-secondary mobile-report-link"
          onClick={() => reportsHeading.current?.focus()}>학습 리포트</button>}
      </nav>
      <h1 className="learn-title" ref={heading} tabIndex={-1}>{title}</h1>
      {showFinish && <LevelFinish key={level} level={level} completionId={completionId}/>}
      {preparation && (screen === 'home' || (finalResult && preparation.level === level + 1)) && <div className="learn-card learn-body learn-course">
        {preparing ? <p role="status">Level {preparation.level} 구성을 진행하고 있어요 <RecognitionDots/></p> : <>
          <p>Level {preparation.level}을 구성하지 못했어요.</p>
          <button className="learn-secondary" disabled={busy} onClick={() => run(async signal => {
            await learningApi(signal, `/learning/levels/${preparation.level}/retry`, { method: 'POST' });
            const value = await learningApi(signal, '/learning');
            if (!signal.aborted) (attemptId ? setJourney : setData)(value);
          })}>다시 구성하기</button>
        </>}
      </div>}
      {refreshError && <p role="alert" className="learn-error">{refreshError}</p>}
      {finalResult && levelHome?.level > level && <button className="learn-action" onClick={() => onNavigate(null)}>Level {levelHome.level} 학습으로 이동</button>}
      {screen === "home" && data && <>
        {!generated && (!stages || currentStage?.stage === 1) && current && <article className="learn-card">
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
        {currentStage && (generated || currentStage.stage > 1) && !(currentStage.stage === 2 && offer) && <article className="learn-card">
          <Scene label={currentStage.scene || currentStage.title} id={currentStage.lesson_id}/>
          <div className="learn-body">
            <h2>{currentStage.title}</h2>
            <p>{currentStage.goal}</p>
            <div className="learn-actions">
              <button className="learn-action" disabled={busy} onClick={() => enter(currentStage)}>
                {currentStage.active_id ? '수업 이어하기' : '수업 시작'}
              </button>
              {currentStage.result_id && <button className="learn-secondary" onClick={() => onNavigate(currentStage.result_id)}>수업 결과 보기</button>}
            </div>
          </div>
        </article>}
        {!showFinish && stages?.length === 5 && stages.every(item => item.completed) && <p className="learn-done">5단계까지 모두 완료했어요.</p>}
        {stage && <article className="learn-card learn-body">
          <h2>{stageOneLabel}</h2>
          <p className="learn-done">{completionLabels[stage.result]}</p>
          <button className="learn-secondary" onClick={() => onNavigate(stage.attempt_id)}>
            {first && !first.completed ? '1단계 결과와 선택 연습 보기' : '1단계 결과 보기'}
          </button>
        </article>}
        {(!stages || currentStage?.stage === 2) && course}
        {!generated && <section className="learn-card learn-body learn-lessons" aria-label="1단계 장면">
          <h2>1단계 장면</h2>
          <ol>{data.route?.map(lesson => <li key={lesson.lesson_id}>
            <strong>{lesson.title}</strong>
            {lesson.available && !lesson.completed && lesson.lesson_id !== current?.lesson_id && <button className="learn-secondary" disabled={busy} onClick={() => enter(lesson)}>연습 시작</button>}
            {lesson.completed && <div className="learn-actions">
              <button className="learn-secondary" disabled={busy} onClick={() => enter(lesson)}>
                {lesson.active_id ? "복습 이어하기" : "복습하기"}
              </button>
              <button className="learn-secondary" onClick={() => onNavigate(lesson.result_id)}>수업 결과 보기</button>
            </div>}
            <small>{lesson.completed ? "완료" : lesson.available ? "연습 가능" : "앞 수업 완료 후 열려요"}</small>
          </li>)}</ol>
        </section>}
      </>}
      {screen === "lesson" && data && <>
        <p className="learn-intro">{generated && `Level ${level} · `}{data.stage && `${data.stage}단계 · `}{data.goal}</p>
        {data.variant && <p className="learn-intro">난이도 {variants[data.variant]}</p>}
        <article className="learn-card">
          <Scene label={data.role} id={data.lesson_id} lesson/>
          <div className="learn-body">
            {sceneDialogue(data.line, opinion ? "상대방 질문 듣기" : data.lesson_id === "directions" ? "지나가는 사람 대사 듣기" : (generated || data.stage >= 3) ? "상대방 대사 듣기" : "점원 대사 듣기")}
            {recorder}
            {textAllowed && <form className="learn-actions" onSubmit={submitText}>
              <label htmlFor="opinion-answer">글로 답하기</label>
              <textarea id="opinion-answer" value={textAnswer} maxLength={4000} disabled={locked || recording !== 'idle' || !!clip} onChange={e => setTextAnswer(e.target.value)}/>
              <button className="learn-secondary" disabled={!textAnswer.trim() || locked || recording !== 'idle' || !!clip}>답변 보내기</button>
            </form>}
            {displayedHints()}
            {data.hints.length < (data.hint_labels?.length ?? 0) && <button className="learn-secondary"
                disabled={locked} onClick={showHint}>{data.hint_labels[data.hints.length]} 힌트 열기</button>}
            {data.completed_actions?.length > 0 && <p>완료 · {data.completed_actions.join(', ')}</p>}
            {turnFeedback}
            {practicedExpressions}
          </div>
        </article>
      </>}
      {screen === "result" && <article className="learn-card learn-body">
        <span className={finalResult ? "learn-medal learn-final-medal" : "learn-medal"} aria-hidden="true">★</span>
        {data.stage > 1 && <p className="learn-done">{data.stage}단계 완료</p>}
        {stage && <p className="learn-done">{stageOneLabel} · {completionLabels[stage.result]}</p>}
        {(!isCheck || stage?.attempt_id !== data.id) && <p>{stage ? '이번 장면 · ' : ''}{completionLabels[data.completion]}</p>}
        {data.completed_actions?.length > 0 && <p>{data.variant && `난이도 ${variants[data.variant]} · `}{data.completed_actions.join(', ')}</p>}
        <p role="status">{data.turn?.result?.guidance}</p>
        {data.turn?.result?.suggested_expression && <div className="learn-hint">
          <p lang="en">{data.turn.result.suggested_expression}</p>
          {feedbackCard && <SaveExpression key={feedbackCard.id} attemptId={attemptId} source={feedbackCard} onSaved={syncCardSources}/>}
        </div>}
        {practicedExpressions}
        {data.pilot && <PilotReview answers={data.review_answers}/>}
        {displayedHints(!review)}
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
          {!review && next && !(next.stage === 2 && offer) && <button className="learn-action" disabled={busy}
            onClick={() => enter(next)}>다음 {next.stage}단계 · {next.title}</button>}
          <button className={next ? "learn-secondary" : "learn-action"} onClick={() => onNavigate(null)}>{review ? '카드로 돌아가기' : '학습 홈'}</button>
          {!review && !data.variant && !data.pilot && canRetry && <button className="learn-secondary" disabled={busy}
            onClick={() => start(data.lesson_id)}>다시 도전하기</button>}
        </div>
      </article>}
      {screen === 'result' && (next?.stage === 2 || !data.stage) && course}
      {(screen === 'home' || finalResult) && reports?.length > 0 && <section className="learn-card learn-body learn-course learn-level-reports">
        <h2 tabIndex={-1} ref={reportsHeading}>레벨별 학습 리포트</h2>
        {reports.map(report => <LevelReport key={report.level} level={report.level}/>)}
      </section>}
      {!data && !error && <p role="status">수업을 불러오고 있어요…</p>}
      {(error || pollError) && <p className="learn-error" role="alert">{error || pollError}</p>}
      {!data && error && <button className="learn-secondary" onClick={() => window.location.reload()}>다시 불러오기</button>}
    </div>
    {!review && !opinion && data && <aside className="learn-card learn-route" aria-labelledby="learning-route">
      <h2 id="learning-route">{data.level && `Level ${routeLevel} · `}학습 여정</h2>
      {routeStages ? <ol>{routeStages.map(item => <li key={item.stage} aria-current={item.stage === currentStage?.stage ? 'step' : undefined}>
        <span>{item.stage}<span className="sr-only">단계</span></span>
        <div>
          <strong>{routeLevel > 1 ? item.title : steps[item.stage - 1]}</strong>
          <small>{item.completed && '완료'}{item.completed && !item.available && ' · '}
            {item.available ? !item.completed && '현재 단계' : item.stage === 2 && routeLevel === 1
              ? '1단계 확인과 선택 연습을 마치면 열려요' : `${item.stage - 1}단계 완료 후 열려요`}</small>
          {screen === 'home' && (generated || item.stage > 1) && item.stage !== currentStage?.stage && <>
            {item.active_id && <button className="learn-secondary" onClick={() => onNavigate(item.active_id)}>기존 수업 이어하기</button>}
            {item.result_id && <button className="learn-secondary" onClick={() => onNavigate(item.result_id)}>수업 결과 보기</button>}
          </>}
        </div>
      </li>)}</ol> : <p>학습 홈에서 단계별 진행 상황을 확인해 주세요.</p>}
    </aside>}
  </section>;
}

const sceneIcons = {
  shop: "🧢", directions: "📍", "dessert-check": "🍰", "opinion-reason": "🌱",
  "station-trip": "🚉", "hotel-change": "🏨", "community-plan": "🌳",
};

function Scene({ label, lesson, id }) {
  const icon = sceneIcons[id] || (id?.startsWith('level-') ? '💬' : null);
  return <div className={`learn-scene${lesson ? " learn-scene-short" : ""}`} data-lesson={id}>
    {icon && <div className="learn-scene-icon" aria-hidden="true">{icon}</div>}
    <span>{label}</span>
  </div>;
}
