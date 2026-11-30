// Run against the QA API serving the current frontend build and a dedicated worker.
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { execFileSync } = require('node:child_process');
const { createRequire } = require('node:module');
const tools = createRequire(require('node:path').resolve('.cache/transfer-qa/browser/qa.cjs'));
const { chromium } = tools('playwright-core');
const origin = 'http://127.0.0.1:54125';
const marker = 'QA_SYNTHETIC_EXAM_ONLY';

async function run() {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    page.setDefaultTimeout(90000);
    const account = { login_name: 'qa-' + randomUUID().slice(0, 12), password: randomUUID().slice(0, 16) };
    assert.equal((await page.request.post(origin + '/api/auth/register', { data: account })).status(), 201);
    const token = execFileSync('.cache/transfer-qa/venv/bin/python', [
      'operations/experiments/speaking-transfer-qa/seed_report.py',
    ], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: '.', POSTGRES_HOST: '127.0.0.1',
      POSTGRES_PORT: '54121', POSTGRES_USER: 'qa', POSTGRES_DB: 'transfer_flow_test',
      MOCK_EXAM_SET_DIR: '.cache/transfer-qa/sets' },
    });
    const recovery = token.trim();
    let checking = false;
    const leaks = [], faults = [], cookieChecks = [], initialReferrers = [];
    page.on('pageerror', error => faults.push(error.name));
    page.on('request', req => {
      if (!req.url().startsWith(origin + '/api/') || req.url().includes('/api/exam/')) return;
      if (!checking) {
        if ((req.headers().referer || '').includes(recovery)) initialReferrers.push(new URL(req.url()).pathname);
        return;
      }
      cookieChecks.push(req.headerValue('cookie').then(value => (value || '').includes('talky_exam=')));
      if ([req.url(), req.headers().referer || '', req.postData() || ''].some(s => s.includes(marker) || s.includes(recovery))) {
        leaks.push(new URL(req.url()).pathname);
      }
    });
    await page.goto(origin + '/?exam=' + encodeURIComponent(recovery));
    const action = page.getByRole('button', { name: '로그인하고 의견과 이유 수업 시작' });
    await action.waitFor();
    checking = true;
    await action.click();
    await page.locator('#login-name').fill(account.login_name);
    await page.locator('input[type=password]').fill(account.password);
    await page.getByRole('button', { name: '로그인', exact: true }).click();
    const lessonInput = page.getByLabel('글로 답하기');
    await lessonInput.fill('I would plant vegetables because we could share the harvest with our neighbors.');
    const lessonReceipt = page.waitForResponse(r => r.url().endsWith('/text') && r.request().method() === 'PUT');
    await page.getByRole('button', { name: '답변 보내기', exact: true }).click();
    const lesson = await lessonReceipt;
    assert.equal(lesson.status(), 200);
    console.log('lesson receipt', (await lesson.json()).status);
    const transfer = page.getByRole('button', { name: '새 상황에서 자유대화로 연습하기' });
    const chats = [], openings = [];
    async function loseFirstResponse(route, receipts) {
      const response = await route.fetch();
      assert(response.ok());
      receipts.push((await response.json()).id);
      return receipts.length === 1 ? route.abort('failed') : route.fulfill({ response });
    }
    await page.route('**/api/conversations', route => route.request().method() === 'POST'
      ? loseFirstResponse(route, chats) : route.continue());
    await page.route('**/api/conversations/*/turns/*/starter', route => loseFirstResponse(route, openings));
    for (let i = 0; i < 3; i++) {
      await transfer.click();
      if (i < 2) await page.getByRole('alert').filter({ hasText: '서버에 연결하지' }).waitFor();
    }
    console.log('lesson completed');
    const open = page.locator('.assistant-message').filter({ hasText: /park or the beach/i });
    await open.waitFor({ state: 'attached' });
    await open.locator('summary').filter({ hasText: '자막 보기' }).click();
    assert(await open.getByText(/park or the beach/i).isVisible());
    console.log('new topic visible');
    await page.getByRole('button', { name: '텍스트', exact: true }).click();
    const answer = 'I would choose the park because there are shaded tables.';
    await page.getByLabel('보낼 메시지').fill(answer);
    const replyReceipt = page.waitForResponse(r => /\/conversations\/[^/]+\/turns\/[^/]+$/.test(r.url()) && r.request().method() === 'PUT');
    await page.getByRole('button', { name: '메시지 보내기' }).click();
    const reply = await replyReceipt;
    assert.equal(reply.status(), 200);
    const turn = await reply.json();
    assert.equal(turn.input_text, answer);
    const receipt = await page.request.get(origin + '/api/turns/' + turn.id);
    assert.equal(receipt.status(), 200);
    assert.equal((await receipt.json()).input_text, answer);
    assert.equal(chats.length, 3);
    assert.equal(openings.length, 2);
    assert.equal(new Set(chats).size, 1);
    assert.equal(new Set(openings).size, 1);
    console.log('lost POST and starter replies retried; unique conversation and starter', 1, 1);
    assert.deepEqual(leaks, []);
    assert.deepEqual(faults, []);
    assert(cookieChecks.length > 0);
    assert.equal((await Promise.all(cookieChecks)).includes(true), false);
    assert.deepEqual(initialReferrers, []);
    console.log('first answer persisted', turn.status, 'exam marker leaks', leaks.length, 'page errors', faults.length);
  } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
