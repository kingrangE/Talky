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
