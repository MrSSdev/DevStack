'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('/opt/devstack-tools/current/playwright/node_modules/playwright');

const [mode, project] = process.argv.slice(2);
const origin = 'https://devstack.test';

async function exercise(browser, mobile) {
  const context = await browser.newContext({ viewport: mobile ? { width: 360, height: 800 } : { width: 1366, height: 900 },
    isMobile: mobile, hasTouch: mobile, serviceWorkers: 'allow' });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(45000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(origin);
    if (mode !== 'passwordless') {
      await page.locator('input[type=password]').fill(process.env.AI_FIXTURE_PASSWORD);
      await page.getByRole('button', { name: 'Zaloguj się' }).click();
    }
    if (mobile) await page.getByRole('button', { name: 'Otwórz menu' }).click();
    await page.getByRole('navigation', { name: 'Rozszerzenia' }).getByRole('button', { name: 'AI', exact: true }).click();
    await page.getByRole('heading', { name: 'Panel AI' }).waitFor();
    assert.equal(new URL(page.url()).hash, '#/extensions/local-ai');
    if (mode === 'passwordless') {
      await page.getByText(/sesje i rozmowy wymagają/).waitFor();
      assert.equal(await page.getByRole('button', { name: 'Zleć zmianę profilu' }).count(), 0);
      console.log('PASS E2.5 historical passwordless operator sees the refusal on the installed route');
      return;
    }
    if (mode === 'offline') {
      await page.getByText('Poza siecią', { exact: true }).waitFor();
      assert.ok(await page.getByRole('button', { name: 'Wyślij do modelu' }).isDisabled());
      console.log('PASS E2.5 installed offline provider and disabled send');
      return;
    }
    await page.getByLabel('Projekt', { exact: true }).selectOption(project);
    const browserJson = url => page.evaluate(async path => {
      const response = await fetch(path);
      if (!response.ok) throw new Error('Installed endpoint returned ' + response.status);
      return response.json();
    }, url);
    const snapshot = async () => (await browserJson('/api/ai/state')).result;
    const responseState = async row => (await browserJson('/api/ai/response/' + project + '/' + row.session_id)).result.state;
    const assigned = async () => (await snapshot()).sessions.find(s => s.project_id === project &&
      !['finished', 'failed'].includes(s.state));
    async function change(label) {
      await page.getByRole('radio', { name: label, exact: true }).check();
      const receipt = page.waitForResponse(r => r.url() === origin + '/api/ai/profile' && r.request().method() === 'POST');
      await page.getByRole('button', { name: 'Zleć zmianę profilu' }).click();
      const res = await receipt;
      assert.equal(res.status(), 200);
      await page.getByRole('status').filter({ hasText: 'Potwierdzony profil' }).getByText(label, { exact: true }).waitFor();
      return (await res.json()).result;
    }
    const row = await change('Tylko odczyt');
    assert.equal((await assigned()).session_id, row.session_id);
    async function startResponse() {
      await page.getByLabel('Polecenie').fill('Show stream progress for my assigned project.');
      await page.getByRole('button', { name: 'Wyślij do modelu' }).click();
      await page.getByText('Hello', { exact: true }).waitFor();
      await page.getByRole('status').filter({ hasText: 'Odbieranie odpowiedzi' }).waitFor();
    }
    await startResponse();
    await page.getByRole('button', { name: 'Zatrzymaj sesję' }).click();
    const dialog = page.getByRole('alertdialog');
    await dialog.getByText(row.session_id, { exact: true }).waitFor();
    await dialog.getByRole('button', { name: 'Anuluj' }).click();
    assert.equal((await assigned()).state, 'authorized');
    await page.getByRole('button', { name: 'Zatrzymaj sesję' }).click();
    const stopped = page.waitForResponse(r => r.url() === origin + '/api/ai/stop');
    assert.equal(await responseState(row), 'streaming');
    await dialog.getByRole('button', { name: 'Potwierdź zatrzymanie' }).click();
    assert.equal((await (await stopped).json()).result.session_id, row.session_id);
    await page.getByRole('status').filter({ hasText: 'Potwierdzony profil' }).getByText('Brak dostępu', { exact: true }).waitFor();
    assert.equal(await assigned(), undefined);
    const developer = await change('Deweloper');
    assert.equal((await assigned()).profile, 'developer');
    await startResponse();
    assert.equal(await responseState(developer), 'streaming');
    await change('Brak dostępu');
    assert.equal(await assigned(), undefined);
    assert.equal((await snapshot()).sessions.find(s => s.session_id === developer.session_id).reason, 'revoked');
    await page.getByText('fixture-text-model', { exact: true }).first().waitFor();
    await page.evaluate(() => navigator.serviceWorker.ready);
    await page.reload();
    await page.getByRole('heading', { name: 'Panel AI' }).waitFor();
    await page.waitForFunction(() => !!navigator.serviceWorker.controller);
    const manifest = await browserJson('/manifest.webmanifest');
    assert.equal(manifest.display, 'standalone');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const results = path.join(process.env.RUNNER_TEMP, 'ai-panel-evidence');
    fs.mkdirSync(results, { recursive: true });
    await page.screenshot({ path: path.join(results, mobile ? 'mobile.png' : 'desktop.png') });
    assert.deepEqual(errors, []);
    console.log('PASS E2.5 installed Chromium', mobile ? '360x800' : '1366x900',
      'real login, project assignment, confirmed profiles, exact session stop/cancel, revoke, PWA worker and reflow');
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: '/opt/google/chrome/chrome', chromiumSandbox: true });
  try {
    await exercise(browser, false);
    if (mode === 'authenticated') await exercise(browser, true);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
