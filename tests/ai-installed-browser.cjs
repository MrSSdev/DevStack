'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.AI_FIXTURE_PLAYWRIGHT ?? '/opt/devstack-tools/current/playwright/node_modules/playwright');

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
      assert.equal(await page.getByLabel('Agent', { exact: true }).inputValue(), 'local-llama-cpp');
      assert.ok(await page.getByRole('button', { name: 'Wyślij do modelu' }).isDisabled());
      console.log('PASS E2.5 installed offline provider and disabled send');
      return;
    }
    await page.getByLabel('Agent', { exact: true }).selectOption('local-llama-cpp');
    await page.getByLabel('Projekt', { exact: true }).selectOption(project);
    const browserJson = url => page.evaluate(async path => {
      const response = await fetch(path);
      if (!response.ok) throw new Error('Installed endpoint returned ' + response.status);
      return response.json();
    }, url);
    const snapshot = async () => (await browserJson('/api/ai/state')).result;
    const responseFor = async row => (await browserJson('/api/ai/response/' + project + '/' + row.session_id)).result;
    async function adminRequest(op, data) {
      return page.evaluate(async ({ op, data }) => {
        const { csrf } = await (await fetch('/api/session')).json();
        const response = await fetch('/api/ai/' + op, { method: 'POST', headers: {
          'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(data) });
        return { status: response.status, result: (await response.json()).result };
      }, { op, data });
    }
    const assigned = async () => (await snapshot()).sessions.find(s => s.project_id === project &&
      !['finished', 'failed'].includes(s.state));
    async function change(label, services) {
      await page.getByRole('radio', { name: label, exact: true }).check();
      const receipt = page.waitForResponse(r => r.url() === origin + '/api/ai/profile' && r.request().method() === 'POST');
      await page.getByRole('button', { name: 'Zleć zmianę profilu' }).click();
      const res = await receipt;
      assert.equal(res.status(), 200);
      if (services) assert.deepEqual(res.request().postDataJSON().services, services);
      await page.getByRole('status').filter({ hasText: 'Potwierdzony profil' }).getByText(label, { exact: true }).waitFor();
      return (await res.json()).result;
    }
    if (mode === 'unavailable-workspace') {
      await page.getByText(/Sprawdź publikację DevStack Tools/).waitFor();
      const developer = page.getByRole('radio', { name: 'Deweloper', exact: true });
      assert.ok(await developer.isChecked() && await developer.isDisabled());
      assert.ok(await page.getByRole('button', { name: 'Zleć zmianę profilu' }).isDisabled());
      await page.getByRole('radio', { name: 'Tylko odczyt', exact: true }).check();
      assert.ok(await page.getByRole('button', { name: 'Zleć zmianę profilu' }).isEnabled());
      console.log('PASS E2.5 broken Tools publication disables Developer selection and keeps Read-only available');
      return;
    }
    if (mode === 'unavailable-browser') {
      const granted = page.getByRole('checkbox', { name: /Zarządzana przeglądarka.*przyznana, obecnie niedostępna/ });
      await granted.waitFor();
      assert.ok(await granted.isChecked() && await granted.isDisabled());
      await change('Brak dostępu');
      await page.getByRole('radio', { name: 'Deweloper', exact: true }).check();
      const unavailable = page.getByRole('checkbox', { name: 'Zarządzana przeglądarka (niedostępna)' });
      assert.ok(await unavailable.isDisabled() && !await unavailable.isChecked());
      await change('Deweloper', ['dependencies', 'private_mail']);
      assert.deepEqual((await assigned()).services, ['dependencies', 'private_mail']);
      console.log('PASS E2.5 fresh Developer form omitted unavailable Chromium and retained selectable defaults');
      return;
    }
    let row = await change('Tylko odczyt');
    assert.equal((await assigned()).session_id, row.session_id);
    await page.getByRole('radio', { name: 'Deweloper', exact: true }).check();
    assert.ok(await page.getByRole('checkbox', { name: 'Zarządzana przeglądarka', exact: true }).isChecked());
    const prior = row.session_id;
    const replaced = await adminRequest('profile', { project, profile: 'read-only', previous: prior,
      generation: require('node:crypto').randomBytes(16).toString('hex') });
    assert.equal(replaced.status, 200);
    row = replaced.result;
    assert.notEqual(row.session_id, prior);
    await page.getByText(row.session_id, { exact: true }).waitFor();
    assert.ok(await page.getByRole('radio', { name: 'Tylko odczyt' }).isChecked());
    assert.ok(await page.getByRole('button', { name: 'Zleć zmianę profilu' }).isDisabled());
    async function startResponse() {
      await page.getByLabel('Polecenie').fill('Show stream progress for my assigned project.');
      const send = page.getByRole('button', { name: 'Wyślij do modelu' });
      await send.and(page.locator(':enabled')).waitFor();
      for (let attempt = 0; ; attempt++) {
        try {
          await send.click({ timeout: 5000 });
          break;
        } catch (error) {
          // On a narrow viewport, a real notification can cover Send.
          const message = String(error);
          if (attempt === 2 || !message.includes('toast-host') || !message.includes('intercepts pointer events')) throw error;
          const close = page.locator('[data-slot="toast"]:not([data-ending-style])')
            .getByRole('button', { name: 'Zamknij powiadomienie', exact: true });
          for (let remaining = await close.count(); remaining > 0 && await close.count(); remaining--) {
            await close.first().click();
          }
        }
      }
      await page.getByText('Hello', { exact: true }).waitFor();
      await page.getByRole('status').filter({ hasText: 'Odbieranie odpowiedzi' }).waitFor();
    }
    await startResponse();
    const first = (await responseFor(row)).response_id;
    const cancelled = page.waitForResponse(r => r.url() === origin + '/api/ai/cancel');
    await page.getByRole('button', { name: 'Anuluj odpowiedź' }).click();
    const receipt = await cancelled;
    assert.equal(receipt.status(), 200);
    assert.equal(receipt.request().postDataJSON().response, first);
    await page.getByRole('status').filter({ hasText: 'Anulowano odbiór odpowiedzi' }).waitFor();
    await startResponse();
    const next = await responseFor(row);
    assert.notEqual(next.response_id, first);
    assert.equal((await adminRequest('cancel', { project, session: row.session_id, response: first })).status, 422);
    assert.equal((await responseFor(row)).state, 'streaming');
    await page.getByRole('button', { name: 'Zatrzymaj sesję' }).click();
    const dialog = page.getByRole('alertdialog');
    await dialog.getByText(row.session_id, { exact: true }).waitFor();
    await dialog.getByRole('button', { name: 'Anuluj' }).click();
    assert.equal((await assigned()).state, 'authorized');
    await page.getByRole('button', { name: 'Zatrzymaj sesję' }).click();
    const stopped = page.waitForResponse(r => r.url() === origin + '/api/ai/stop');
    assert.equal((await responseFor(row)).state, 'streaming');
    await dialog.getByRole('button', { name: 'Potwierdź zatrzymanie' }).click();
    assert.equal((await (await stopped).json()).result.session_id, row.session_id);
    await page.getByRole('status').filter({ hasText: 'Potwierdzony profil' }).getByText('Brak dostępu', { exact: true }).waitFor();
    assert.equal(await assigned(), undefined);
    await change('Deweloper', ['dependencies', 'browser', 'private_mail']);
    assert.equal((await assigned()).profile, 'developer');
    const browserPermission = page.getByRole('checkbox', { name: 'Zarządzana przeglądarka' });
    assert.ok(await browserPermission.isChecked());
    await browserPermission.uncheck();
    const edited = page.waitForResponse(r => r.url() === origin + '/api/ai/profile' && r.request().method() === 'POST');
    await page.getByRole('button', { name: 'Zleć zmianę profilu' }).click();
    const editedReply = await edited;
    assert.equal(editedReply.status(), 200);
    assert.deepEqual(editedReply.request().postDataJSON().services, ['dependencies', 'private_mail']);
    const restricted = (await editedReply.json()).result;
    await page.getByText(restricted.session_id, { exact: true }).waitFor();
    assert.deepEqual((await assigned()).services, ['dependencies', 'private_mail']);
    await startResponse();
    assert.equal((await responseFor(restricted)).state, 'streaming');
    await change('Brak dostępu');
    assert.equal(await assigned(), undefined);
    assert.equal((await snapshot()).sessions.find(s => s.session_id === restricted.session_id).reason, 'revoked');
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
      'real login, same-profile successor resets draft, exact response cancel and stale refusal, session stop/revoke, PWA worker and reflow');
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
