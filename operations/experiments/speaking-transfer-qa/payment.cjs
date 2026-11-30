// Run after npm --prefix frontend run build. All checkout requests are fulfilled locally.
const assert = require('node:assert/strict');
const { createServer } = require('node:http');
const { readFile } = require('node:fs/promises');
const path = require('node:path');
const { createRequire } = require('node:module');
const { chromium } = createRequire(path.resolve('.cache/transfer-qa/browser/qa.cjs'))('playwright-core');

async function run() {
  const server = createServer(async (req, res) => {
    const pathname = new URL(req.url, 'http://localhost').pathname;
    const file = pathname === '/' ? 'index.html' : pathname.slice(1);
    if (file !== 'index.html' && !/^assets\/[\w.-]+$/.test(file)) { res.writeHead(404).end(); return; }
    try {
      const data = await readFile(path.join('frontend/dist', file));
      res.setHeader('Content-Type', ({ '.js':'text/javascript', '.css':'text/css', '.html':'text/html' })[path.extname(file)] || 'application/octet-stream');
      res.end(data);
    } catch { res.writeHead(404).end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch({ channel: 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    const id = 'server-issued-order';
    let enabled = false, latest = null, pass = 'none', mode = 'success', interrupted = false;
    const calls = [], submissions = [];
    const sdkUrl = 'https://js.tosspayments.com/v2/standard';
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.href === sdkUrl) return route.fulfill({ contentType: 'text/javascript', body: `
        window.TossPayments = key => ({ payment: user => ({ requestPayment: async options => {
          if (key !== 'test_ck_fixture' || user.customerKey !== 'fixture-user' || options.orderId !== '${id}'
              || options.method !== 'CARD' || options.amount.currency !== 'KRW' || options.amount.value !== 4900)
            throw Error('invalid SDK request');
          const url = new URL(options.${mode === 'success' ? 'successUrl' : 'failUrl'});
          ${mode === 'success' ? "url.searchParams.set('orderId', options.orderId); url.searchParams.set('paymentKey','fixture-key'); url.searchParams.set('amount','4900');"
             : "url.searchParams.set('code','" + mode + "');"}
          location.assign(url);
        } }) });
      ` });
      if (url.origin !== origin) throw Error('Unexpected external request ' + url.origin);
      if (!url.pathname.startsWith('/api/')) return route.continue();
      let body, status = 200;
      const api = url.pathname;
      calls.push([api, route.request().method()]);
      if (api === '/api/auth/me') body = { id:'fixture-user', name:'테스트' };
      else if (api === '/api/conversations') body = [];
      else if (api === '/api/learning/pilot-pass') body = { status:pass, remaining:pass === 'active' ? 3 : 0 };
      else if (api === '/api/payments/test') body = { enabled, clientKey:enabled ? 'test_ck_fixture' : null, latest, amount:4900, orderName:'테스트 연습권' };
      else if (route.request().method() === 'PUT') {
        assert.notEqual(api.split('/').pop(), id);
        submissions.push(api);
        body = latest = { status:'pending', orderId:id, amount:4900 };
      } else {
        assert.ok(api.startsWith('/api/payments/test/orders/' + id + '/'));
        const action = api.split('/').pop();
        if (action === 'confirm') {
          assert.deepEqual(route.request().postDataJSON(), { amount:4900, paymentKey:'fixture-key' });
          latest.status = 'paid'; pass = 'active';
          if (!interrupted) { interrupted = true; return route.abort('failed'); }
        } else if (action === 'refund') { latest.status = 'refunded'; pass = 'revoked'; }
        else if (action === 'cancel') latest.status = 'canceled';
        else if (action === 'fail') latest.status = 'failed';
        else assert.equal(action, 'sync');
        body = latest;
      }
      return route.fulfill({ status, json:body });
    });
    const entry = origin + '/?practice=1';
    const buy = page.getByRole('button', { name:'4,900원 테스트 결제' });
    const status = text => page.getByText('테스트 주문 · ' + text, { exact:true }).waitFor();
    await page.goto(entry);
    await page.getByText(/테스트 결제 키가 없어/).waitFor();
    assert.equal(await buy.count(), 0);
    assert.equal(await page.locator('input').count(), 0);
    assert.equal(await page.getByRole('link', { name:'무료 모의고사 열기' }).getAttribute('href'), '/?exam=1');
    enabled = true;
    await page.reload();
    await buy.waitFor();
    await buy.evaluate(b => { b.click(); b.click(); });
    await page.locator('section[aria-label="테스트 결제"] [role=alert]').waitFor();
    assert.equal(submissions.length, 1);
    await page.reload();
    await status('승인 완료');
    await page.getByText(/남은 회차 3회/).waitFor();
    assert.equal(new URL(page.url()).searchParams.has('paymentKey'), false);
    await page.reload();
    await status('승인 완료');
    assert.equal(calls.filter(([p]) => p.endsWith('/confirm')).length, 2);
    await page.getByRole('button', { name:'주문 상태 재확인' }).click();
    await page.getByRole('button', { name:'테스트 주문 환불' }).click();
    await page.getByRole('button', { name:'이용권 유지' }).click();
    assert.equal(calls.filter(([p]) => p.endsWith('/refund')).length, 0);
    await page.getByRole('button', { name:'테스트 주문 환불' }).click();
    await page.getByRole('button', { name:'테스트 전액 환불 확인' }).click();
    await status('전액 환불 완료');
    await page.getByText(/남은 회차 0회/).waitFor();
    for (const [error, label] of [['PAY_PROCESS_CANCELED','주문 취소'], ['PAY_PROCESS_ABORTED','승인 실패']]) {
      mode = error;
      await page.reload(); await buy.click(); await status(label);
      assert.equal(new URL(page.url()).searchParams.has('testPayment'), false);
    }
    await page.setViewportSize({ width:320, height:700 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    console.log('Mobile Chrome ' + browser.version() + ': disabled keys, free entry, duplicate click, callback loss/reload, sync, refund, cancel, fail and 320px overflow passed.');
  } finally { await browser.close(); await new Promise(resolve => server.close(resolve)); }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
