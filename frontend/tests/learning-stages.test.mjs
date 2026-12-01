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
  scene: '장면', goal: '상대에게 답해 보세요.', available: true, completed: false, active_id: null, result_id: null,
}));
const home = { stages, recommended_stage: 1, route: [stages[0]], next_lesson: 'cafe' };
const detail = (stage, extra = {}) => ({ ...stages[stage - 1], id: 'attempt', hints: [], line: 'Your turn.',
  completed_actions: [], question_id: 'first', success: '목표를 달성했어요', ...extra });
const render = initialId => React.act(async () => root.render(React.createElement(App, { initialId })));
const click = text => React.act(async () => { assert.ok(button(text), text); button(text).click(); });
const choose = stage => React.act(async () => {
  const select = document.querySelector('select');
  select.value = String(stage);
  select.dispatchEvent(new window.Event('change', { bubbles: true }));
});

test('first visit browses all five stages without starting and can start each stage independently', async () => {
  const starts = [];
  let stage;
  globalThis.fetch = async (url, options) => {
    if (url === '/api/learning') return response(home);
    if (url.startsWith('/api/learning/starts/')) {
      const { lesson } = JSON.parse(options.body);
      starts.push(lesson);
      stage = stages.find(item => item.lesson_id === lesson).stage;
      return response(detail(stage));
    }
    assert.equal(url, '/api/learning/attempts/attempt');
    return response(detail(stage));
  };
  await render();
  assert.equal(document.querySelector('select').value, '1');
  assert.equal(document.querySelectorAll('select option').length, 5);
  for (const item of stages) {
    await choose(item.stage);
    assert.equal(starts.length, item.stage - 1);
    await click(item.stage === 1 ? '▶ 연습 시작' : '수업 시작');
    assert.equal(document.querySelector('h1').textContent, item.title);
    await click('‹ 회화 학습');
  }
  assert.deepEqual(starts, stages.map(item => item.lesson_id));
  assert.doesNotMatch(document.body.textContent, /준비 중/);
});

test('a returning learner can resume, inspect a past result, and open the next stage without creating an attempt', async () => {
  const resumed = { ...stages[3], active_id: 'open', result_id: 'done', completed: true };
  const reads = [];
  globalThis.fetch = async url => {
    reads.push(url);
    if (url === '/api/learning') return response({ ...home, recommended_stage: 4, stages: stages.map(s => s.stage === 4 ? resumed : s) });
    if (url.endsWith('/open')) return response(detail(4, { question_id: 'second', line: 'Any questions?' }));
    assert.ok(url.endsWith('/done'));
    return response(detail(4, { completed: true, completion: 'independent', next_stage: stages[4] }));
  };
  await render();
  assert.equal(document.querySelector('select').value, '4');
  await click('수업 이어하기');
  assert.equal(document.querySelector('.learn-bubble').textContent, 'Any questions?');
  await click('‹ 회화 학습');
  await click('수업 결과 보기');
  assert.match(document.body.textContent, /4단계 완료/);
  await click('다음 5단계 · 의견 조율');
  assert.equal(document.querySelector('select').value, '5');
  assert.ok(button('수업 시작'));
  assert.equal(reads.filter(url => url.includes('/starts/')).length, 0);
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
