// From the repository root, install playwright-core and axe-core as described in README.md.
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const tools = createRequire(require('node:path').resolve('.cache/transfer-qa/browser/qa.cjs'));
const { chromium } = tools('playwright-core');

async function run() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    console.log('Chrome', browser.version());
    let findings = 0;
    for (const failed of [false, true]) {
      const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
      await page.route('**/api/**', async route => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/auth/me') return route.fulfill({ status: 401, json: {} });
        if (path === '/api/exam/quota') return route.fulfill({ json: { allowed: true } });
        assert.equal(path, '/api/exam/session');
        return failed ? route.fulfill({ status: 503, json: { detail: 'QA 결과 조회 실패' } }) :
          route.fulfill({ json: { recovery_token: 'qa-local', report: { status: 'completed',
            payload: { items: [{ question_number: 11, score: 2 }] } } } });
      });
      await page.goto('http://127.0.0.1:54119/?exam');
      const target = failed ? page.getByRole('alert').filter({ hasText: 'QA 결과 조회 실패' }) :
        page.locator('summary').filter({ hasText: 'Q11' });
      await target.waitFor();
      if (!failed) {
        for (let i = 0; i < 24 && !await target.evaluate(el => el === document.activeElement); i++) {
          await page.keyboard.press('Tab');
        }
        assert(await target.evaluate(el => el === document.activeElement), 'Q11 keyboard focus');
        await page.keyboard.press('Enter');
        assert(await target.evaluate(el => el.parentElement.open), 'Q11 keyboard expansion');
      }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'horizontal overflow');
      await page.addScriptTag({ path: tools.resolve('axe-core/axe.min.js') });
      const violations = await page.evaluate(async () => (await axe.run(document, {
        runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
      })).violations.map(v => ({ rule: v.id, selectors: v.nodes.map(n => n.target) })));
      console.log(failed ? 'error' : 'report', JSON.stringify(violations));
      findings += violations.length;
      await page.close();
    }
    if (findings) process.exitCode = 1;
  } finally {
    await browser.close();
  }
}
run().catch(err => { console.error(err); process.exitCode = 1; });
