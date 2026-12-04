import assert from 'node:assert/strict';
import { after, afterEach, beforeEach, test } from 'node:test';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
for (const key of ['window', 'document', 'HTMLElement', 'sessionStorage']) globalThis[key] = dom.window[key];
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const React = await import('react');
const { createRoot } = await import('react-dom/client');
const vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, logLevel: 'error' });
const { default: Learning } = await vite.ssrLoadModule('/src/Learning.jsx');
const response = body => Response.json(body);
const button = text => [...document.querySelectorAll('button')].find(item => item.textContent === text);
let root;
beforeEach(() => { root = createRoot(document.querySelector('#root')); });
afterEach(async () => { await React.act(async () => root.unmount()); });
after(async () => { await vite.close(); dom.window.close(); });

function App({ initialId }) {
  const [attemptId, onNavigate] = React.useState(initialId);
  return React.createElement(Learning, { attemptId, onNavigate });
}

const stages = ['cafe', 'cafe-stage-two', 'station-trip', 'hotel-change', 'community-plan'].map((lesson_id, index) => ({
  stage: index + 1, lesson_id, title: ['카페 주문', '주문 마무리', '운행 취소', '호텔 경험', '의견 조율'][index],
  scene: '장면', goal: '상대에게 답해 보세요.', available: index === 0, completed: false, active_id: null, result_id: null,
}));
const home = { stages, recommended_stage: 1, route: [stages[0]], next_lesson: 'cafe' };
const detail = (stage, extra = {}) => ({ ...stages[stage - 1], stages, id: 'attempt', hints: [], line: 'Your turn.',
  completed_actions: [], question_id: 'first', success: '목표를 달성했어요', ...extra });
const render = initialId => React.act(async () => root.render(React.createElement(App, { initialId })));
const click = text => React.act(async () => { assert.ok(button(text), text); button(text).click(); });
test('the journey starts at one and offers a single new lesson through each sequential unlock', async () => {
  const starts = [];
  let current = 1;
  const progress = () => stages.map(item => ({ ...item, available: item.stage <= current, completed: item.stage < current }));
  globalThis.fetch = async (url, options) => {
    if (url === '/api/learning') return response({ ...home, stages: progress(), recommended_stage: current });
    if (url.startsWith('/api/learning/starts/')) {
      starts.push(JSON.parse(options.body).lesson);
      return response(detail(current));
    }
    assert.equal(url, '/api/learning/attempts/attempt');
    return response(detail(current, { stages: progress() }));
  };
  await render();
  for (const item of stages) {
    assert.equal(document.querySelector('.learning select'), null);
    assert.equal(document.querySelectorAll('.learn-route li').length, 5);
    assert.equal(document.querySelectorAll('.learn-route button').length, 0);
    assert.match(document.querySelector('.learn-route [aria-current]').textContent, new RegExp(item.stage + '단계'));
    await click(current === 1 ? '▶ 연습 시작' : '수업 시작');
    assert.equal(document.querySelector('h1').textContent, item.title);
    current++;
    await click('‹ 회화 학습');
  }
  assert.deepEqual(starts, stages.map(item => item.lesson_id));
});

test('locked historical attempts remain readable without starting or replaying a locked stage', async () => {
  const progress = stages.map(item => item.stage === 4 ? { ...item, active_id: 'open', result_id: 'done', completed: true } : item);
  const reads = [];
  globalThis.fetch = async url => {
    reads.push(url);
    if (url === '/api/learning') return response({ ...home, stages: progress });
    if (url.endsWith('/open')) return response(detail(4, { stages: progress, line: 'Any questions?' }));
    assert.ok(url.endsWith('/done'));
    return response(detail(4, { stages: progress, completed: true, completion: 'independent', next_stage: stages[4] }));
  };
  await render();
  await click('기존 수업 이어하기');
  assert.equal(document.querySelector('.learn-bubble').textContent, 'Any questions?');
  await click('‹ 회화 학습');
  await click('수업 결과 보기');
  assert.match(document.body.textContent, /4단계 완료/);
  assert.equal(button('다시 도전하기'), undefined);
  assert.equal(button('다음 5단계 · 의견 조율'), undefined);
  assert.equal(reads.filter(url => url.includes('/starts/')).length, 0);
});

test('an unlocked next stage opens from a result with its existing attempt id', async () => {
  const next = { ...stages[4], available: true, active_id: 'opened' };
  globalThis.fetch = async url => {
    if (url.endsWith('/opened')) return response(detail(5, { stages }));
    assert.ok(url.endsWith('/finished'));
    return response(detail(4, { stages, completed: true, next_stage: next }));
  };
  await render('finished');
  await click('다음 5단계 · 의견 조율');
  assert.equal(document.querySelector('h1').textContent, stages[4].title);
});

test('a stage text answer is addressed to its question and a changed question clears the previous draft', async () => {
  let submitted = false;
  globalThis.fetch = async (url, options) => {
    if (url === '/api/learning/attempts/attempt') return response(detail(3, submitted ? { question_id: 'second', line: 'Which train?' } : {}));
    assert.match(url, /^\/api\/learning\/attempts\/attempt\/turns\/[^/]+\/text\?question=first$/);
    assert.deepEqual(JSON.parse(options.body), { text: 'Is there another train?' });
    submitted = true;
    return response({ id: 'answer', status: 'evaluated', question_id: 'first', result: { question_changed: true } });
  };
  await render('attempt');
  const input = document.querySelector('textarea');
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(input, 'Is there another train?');
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await click('답변 보내기');
  assert.ok(submitted);
  await React.act(async () => { await new Promise(resolve => setTimeout(resolve, 1100)); });
  assert.equal(document.querySelector('.learn-bubble').textContent, 'Which train?');
  assert.equal(document.querySelector('textarea').value, '');
  assert.equal(button('답변 보내기').disabled, true);
});

test('stage one can resume an earlier review while its next new scene remains available', async () => {
  const shop = { ...stages[0], lesson_id: 'shop', title: '모자 고르기' };
  const review = { ...stages[0], active_id: 'reviewing', completed: true, result_id: 'previous' };
  globalThis.fetch = async url => {
    if (url === '/api/learning') return response({ ...home, stages: [{ ...review, completed: false }, ...stages.slice(1)],
      route: [review, shop], next_lesson: 'shop' });
    assert.equal(url, '/api/learning/attempts/reviewing');
    return response(detail(1, { question_id: null }));
  };
  await render();
  assert.ok(button('연습 시작'));
  await click('연습 이어하기');
  assert.equal(document.querySelector('h1').textContent, stages[0].title);
});

test('the last stage result shows the completed actions and the home path', async () => {
  globalThis.fetch = async () => response(detail(5, { completed: true, completed_actions: ['절충안', '역할 분담'],
    completion: 'independent', next_stage: null }));
  await render('finished');
  assert.match(document.body.textContent, /5단계 완료/);
  assert.match(document.body.textContent, /절충안, 역할 분담/);
  assert.ok(button('학습 홈'));
  assert.doesNotMatch(document.body.textContent, /다음 6단계/);
});

test('graduation keeps navigation active, refreshes to the prepared level and loads an owned report on demand', async () => {
  let ready = false;
  let starts;
  let reportReads = 0;
  const previous = stages.map(item => ({ ...item, completed: true, result_id: 'stage-' + item.stage }));
  const newer = stages.map(item => ({ ...item, lesson_id: 'generated-' + item.stage, title: '새 수업 ' + item.stage }));
  globalThis.fetch = async (url, options) => {
    if (url === '/api/learning') return response(ready
      ? { level: 2, stages: newer, route: [], reports: [{ level: 1 }], preparation: null }
      : { ...home, level: 1, stages: previous, reports: [], preparation: { level: 2, status: 'queued' } });
    if (url === '/api/learning/reports/1') {
      reportReads++;
      return response({ level: 1, learned: [{ text: '대안을 물어봤어요.' }], utterances: [{ stage: 3, quote: 'Is there another train?' }] });
    }
    if (url.startsWith('/api/learning/starts/')) {
      starts = JSON.parse(options.body);
      return response({ id: 'generated' });
    }
    assert.equal(url, '/api/learning/attempts/generated');
    return response(detail(1, { level: 2, lesson_id: 'generated-1', stages: newer }));
  };
  await render();
  assert.match(document.querySelector('[role=status]').textContent, /Level 2 구성을 진행하고 있어요/);
  assert.equal(button('내 표현 카드').disabled, false);
  assert.ok(document.querySelector('.learn-level-finish.is-new'));
  await React.act(async () => root.render(null));
  await render();
  assert.equal(document.querySelector('.learn-level-finish.is-new'), null);
  ready = true;
  await React.act(async () => { window.dispatchEvent(new window.Event('focus')); });
  assert.match(document.querySelector('h1').textContent, /Level 2/);
  assert.equal(document.querySelector('.learn-lessons'), null);
  assert.equal(reportReads, 0);
  const summary = document.querySelector('summary');
  for (const expected of [true, false, true]) {
    await React.act(async () => { summary.click(); await new Promise(resolve => setTimeout(resolve, 10)); });
    assert.equal(summary.parentElement.open, expected);
  }
  assert.equal(reportReads, 1);
  assert.match(document.body.textContent, /Is there another train/);
  await click('수업 시작');
  assert.deepEqual(starts, { lesson: 'generated-1', level: 2 });
  assert.ok(document.querySelector('textarea'));
});

test('failed preparation retries the same level and retains its card navigation', async () => {
  let retried = false;
  globalThis.fetch = async (url, options) => {
    if (url.endsWith('/levels/3/retry')) {
      assert.equal(options.method, 'POST');
      retried = true;
      return response({});
    }
    assert.equal(url, '/api/learning');
    return response({ level: 2, stages: [], reports: [], preparation: { level: 3, status: retried ? 'processing' : 'failed' } });
  };
  await render();
  await click('다시 구성하기');
  assert.match(document.querySelector('[role=status]').textContent, /Level 3/);
  assert.ok(button('내 표현 카드'));
});

test('generated expressions can be saved on the next question and reopened on the result', async () => {
  const sources = [{ kind: 'feedback', id: 'turn-1', expression: 'Could we try …?', saved_id: null },
    { kind: 'feedback', id: 'turn-2', expression: 'I suggest …', saved_id: null }];
  let done = false;
  globalThis.fetch = async (url, options) => {
    if (url === '/api/learning/cards') {
      assert.deepEqual(JSON.parse(options.body), { attempt_id: 'generated', source_id: 'turn-1', kind: 'feedback' });
      sources[0].saved_id = 'saved';
      return response({ id: 'saved' });
    }
    assert.equal(url, '/api/learning/attempts/generated');
    return response(detail(2, { id: 'generated', level: 2, completed: done, card_sources: done ? sources : sources.slice(0, 1) }));
  };
  await render('generated');
  assert.match(document.querySelector('[aria-label="연습한 표현"]').textContent, /Could we try/);
  await click('표현 카드로 저장');
  assert.ok(button('저장됨').disabled);
  done = true;
  await React.act(async () => root.render(null));
  await render('generated');
  const expressions = document.querySelector('[aria-label="연습한 표현"]');
  assert.equal(expressions.querySelectorAll('button').length, 2);
  assert.equal(expressions.querySelectorAll('button:disabled').length, 1);
});
