// Run from the experiment worktree against its dedicated migrated QA database.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { createRequire } = require('node:module');
const tools = createRequire(require('node:path').resolve('.cache/transfer-qa/browser/qa.cjs'));
const { chromium } = tools('playwright-core');
const origin = 'http://127.0.0.1:54262';
const env = { ...process.env, POSTGRES_HOST: '127.0.0.1', POSTGRES_PORT: '54251',
  POSTGRES_DB: 'pilot_chrome_test', POSTGRES_USER: 'qa' };
const python = '.cache/transfer-qa/venv/bin/python';

async function run() {
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    page.setDefaultTimeout(120000);
    const account = { login_name: 'pilot-' + randomUUID().slice(0, 12), password: randomUUID().slice(0, 20) };
    const setup = await browser.newContext();
    assert.equal((await setup.request.post(origin + '/api/auth/register', { data: account })).status(), 201);
    const login = await setup.request.post(origin + '/api/auth/login', { data: account });
    assert.equal(login.status(), 200);
    const { id } = await login.json();
    await setup.close();
    const cli = action => JSON.parse(execFileSync(python, ['-m', 'app.pilot_pass', action, id], { env, encoding: 'utf8' }));
    assert.equal(cli('issue').remaining, 3);
    const db = () => JSON.parse(execFileSync(python, ['-c', [
      'import json,sys', 'from sqlalchemy import text', 'from app.db.postgres import get_engine',
      'with get_engine().connect() as c:',
      ' row=c.execute(text("SELECT count(a.id),count(a.completed_at),count(a.transfer_conversation_id) FROM pilot_passes p LEFT JOIN learning_attempts a ON a.pilot_pass_id=p.id WHERE p.user_id=:uid"),{"uid":sys.argv[1]}).one()',
      ' print(json.dumps(list(row)))',
    ].join('\n'), id], { env, encoding: 'utf8' }));
    const api = async path => {
      const response = await page.request.get(origin + '/api' + path);
      assert.equal(response.status(), 200);
      return response.json();
    };
    const remaining = async (count, attempts, complete, transfers, view = page) => {
      await view.getByText('남은 회차 ' + count + '회', { exact: false }).waitFor();
      assert.equal((await api('/learning/pilot-pass')).remaining, count);
      assert.equal(cli('status').remaining, count);
      const counts = db();
      assert.deepEqual(counts, [attempts, complete, transfers]);
      console.log('visible/API/CLI remaining', count, 'DB attempts/completed/linked', counts);
    };
    await page.goto(origin + '/?practice=1');
    await page.getByRole('link', { name: '로그인하고 이용권 확인' }).click();
    await page.locator('#login-name').fill(account.login_name);
    await page.locator('input[type=password]').fill(account.password);
    await page.getByRole('button', { name: '로그인', exact: true }).click();
    await remaining(3, 0, 0, 0);
    const start = page.getByRole('button', { name: '회차 시작 또는 이어하기' });
    await start.click();
    const input = page.getByLabel('글로 답하기');
    await input.fill('I would plant vegetables.');
    const aid = new URL(page.url()).searchParams.get('lesson');
    assert(aid);
    const send = page.getByRole('button', { name: '답변 보내기', exact: true });
    await send.click();
    await page.getByText('고른 식물을 심으면 어떤 점이 좋을지 이유를 하나 덧붙여 보세요.').first().waitFor();
    const attempt = () => api('/learning/attempts/' + aid);
    assert.equal((await attempt()).turn.result.outcome, 'retry');
    await page.getByRole('link', { name: /통합 연습과 이용권/ }).click();
    await remaining(3, 1, 0, 0);
    await start.click();
    await input.fill('Vegetables. We can share the harvest with our neighbors.');
    assert.equal(new URL(page.url()).searchParams.get('lesson'), aid);
    await send.click();
    const transfer = page.getByRole('button', { name: '새 상황에서 자유대화로 연습하기' });
    await transfer.waitFor();
    const result = await attempt();
    assert.equal(result.turn.result.outcome, 'achieved');
    assert(result.completed);
    console.log('actual model retry then achieved; resumed same attempt');
    const passView = await page.context().newPage();
    await passView.goto(origin + '/?practice=1');
    await remaining(2, 1, 1, 0, passView);
    await passView.close();
    await transfer.click();
    const open = page.locator('.assistant-message').filter({ hasText: /park or the beach/i });
    await open.getByText(/park or the beach/i).waitFor({ state: 'visible' });
    const chat = await api('/conversations/' + new URL(page.url()).searchParams.get('c'));
    assert.equal(chat.turns.filter(turn => turn.starter_topic === 'opinion-transfer').length, 1);
    await page.goto(origin + '/?practice=1');
    await remaining(2, 1, 1, 1);
    console.log('Chrome', browser.version(), 'transfer opening visible');
  } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
