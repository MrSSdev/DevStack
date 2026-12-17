'use strict';
const assert = require('node:assert/strict');
const { randomBytes, randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.AI_FIXTURE_PLAYWRIGHT ?? '/opt/devstack-tools/current/playwright/node_modules/playwright');

const [mode, project] = process.argv.slice(2);
const origin = 'https://devstack.local';
const paperclipState = '/api/paperclip/admin/state';
const localAgent = 'local-llama-cpp';
const allServices = ['dependencies', 'browser', 'private_mail'];
const remainingServices = ['dependencies', 'private_mail'];
const fixtureHeader = 'x-devstack-ai-fixture';

async function assertPanelHasNoControls(page) {
  const access = page.getByRole('region', { name: 'Dostęp do projektu', exact: true });
  const sessions = page.getByRole('region', { name: 'Aktywne wykonania', exact: true });
  assert.equal(await access.count(), 0);
  assert.equal(await sessions.getByRole('button').count(), 0);
  const tabs = page.getByRole('navigation', { name: 'Sekcje rozszerzenia', exact: true });
  assert.equal(await tabs.getByRole('button', { name: 'Historia', exact: true }).count(), 1);
  assert.equal(await tabs.getByRole('button', { name: 'Przegląd', exact: true, pressed: true }).count(), 1);
  assert.equal(await page.getByRole('region', { name: 'Dostawcy i modele', exact: true }).count(), 0);
  assert.equal(await page.getByLabel('Agent', { exact: true }).count(), 0);
  assert.equal(await page.getByRole('heading', { name: 'Zadanie dla modelu' }).count(), 0);
  assert.equal(await page.getByLabel('Model', { exact: true }).count(), 0);
  assert.equal(await page.getByRole('textbox', { name: 'Polecenie' }).count(), 0);
  assert.equal(await page.getByRole('button', { name: /Wyślij do modelu|Anuluj odpowiedź/ }).count(), 0);
}

async function exercise(browser, mobile) {
  const context = await browser.newContext({ viewport: mobile ? { width: 360, height: 800 } : { width: 1366, height: 900 },
    isMobile: mobile, hasTouch: mobile, serviceWorkers: 'allow' });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(45000);
    const errors = [], unexpected = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (request.headers()[fixtureHeader] === '1') return;
      const pathname = new URL(request.url()).pathname;
      if (pathname === '/api/paperclip/admin/organizations' && request.method() === 'GET') return;
      if (pathname === '/api/paperclip/admin/panel' && request.method() === 'POST' &&
          request.postData() === JSON.stringify({ action: 'overview' })) return;
      if (pathname.startsWith('/api/ai/') ||
          (pathname.startsWith('/api/paperclip/admin/') && (pathname !== paperclipState || request.method() !== 'GET'))) {
        unexpected.push([request.method(), pathname]);
      }
    });

    const passwordless = mode === 'passwordless';
    // Chromium trusts the installed fixture CA through NSS. Use the page's
    // network stack and session, and distinguish deliberate fixture probes.
    async function probe(endpoint, data, csrf) {
      return page.evaluate(async ({ endpoint, data, csrf, fixtureHeader }) => {
        const headers = { [fixtureHeader]: '1' };
        if (data !== undefined) Object.assign(headers, { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf });
        const response = await fetch(endpoint, { method: data === undefined ? 'GET' : 'POST',
          headers, body: data === undefined ? undefined : JSON.stringify(data) });
        return { status: response.status, body: await response.json() };
      }, { endpoint, data, csrf, fixtureHeader });
    }
    async function result(endpoint) {
      const { status, body } = await probe(endpoint);
      assert.equal(status, 200, endpoint);
      assert.equal(body.ok, true, endpoint);
      return body.result;
    }
    async function post(endpoint, data, csrf) {
      const { status, body } = await probe(endpoint, data, csrf);
      assert.equal(status, 200, [endpoint, body.error]);
      assert.equal(body.ok, true, endpoint);
      return body.result;
    }
    async function checkPanel() {
      const integration = page.getByRole('region', { name: 'Integracja Paperclip', exact: true });
      const sessions = page.getByRole('region', { name: 'Aktywne wykonania', exact: true });
      await integration.getByText(passwordless ?
        'Stan połączenia i blokady niedostępny.' : 'Brak aktywnych sesji', { exact: true }).waitFor();
      if (!passwordless) {
        await integration.getByText('Zablokowane', { exact: true }).waitFor();
        assert.equal(await integration.getByRole('status', { name: 'Gotowość modeli' }).count(), 0);
        await integration.getByText('Blokada lokalna (DevStack)', { exact: true }).waitFor();
      }
      await sessions.getByText(passwordless ? 'Stan nieznany' : 'Brak aktywnych sesji.', { exact: true }).waitFor();
      await assertPanelHasNoControls(page);
    }
    await page.goto(origin);
    if (!passwordless) {
      await page.locator('input[type=password]').fill(process.env.AI_FIXTURE_PASSWORD);
      await page.getByRole('button', { name: 'Zaloguj się' }).click();
    }
    if (mobile) await page.getByRole('button', { name: 'Otwórz menu' }).click();
    const observed = page.waitForResponse(async response => {
      if (new URL(response.url()).pathname !== paperclipState || response.request().method() !== 'GET') return false;
      if (passwordless) return response.status() === 403;
      if (response.status() !== 200) return false;
      return (await response.json()).result?.integration?.state === 'blocked';
    });
    await page.getByRole('navigation', { name: 'Rozszerzenia' }).getByRole('button', { name: 'Paperclip', exact: true }).click();
    await page.getByRole('heading', { name: 'Paperclip', exact: true }).waitFor();
    assert.equal(new URL(page.url()).hash, '#/extensions/local-ai');
    const { status: sessionStatus, body: session } = await probe('/api/session');
    assert.equal(sessionStatus, 200);
    const { authenticated, password_required: passwordRequired, csrf } = session;
    assert.equal(authenticated, true);
    assert.equal(passwordRequired, !passwordless);
    assert.match(csrf, /^[0-9a-f]{64}$/);
    const paperclip = await (await observed).json();
    await checkPanel();

    if (passwordless) {
      assert.equal(paperclip.ok, false);
      assert.equal(paperclip.error, 'Wymagane logowanie hasłem administratora.');
      assert.equal(paperclip.result, undefined);
      for (const [endpoint, data] of [
        ['/api/paperclip/admin/projects', { action: 'connect' }],
        ['/api/qwen', { action: 'start', id: randomBytes(32).toString('hex') }],
        ['/api/qwen', { action: 'add', name: 'Test', model: 'test', revision: randomBytes(32).toString('hex') }],
        ['/api/qwen', { action: 'remove', id: randomBytes(32).toString('hex') }],
        ['/api/paperclip/admin/access', { project_id: project, profile: 'developer',
          previous_revision: randomBytes(16).toString('hex') }],
        ['/api/paperclip/admin/stop', { project_id: project, session_id: randomBytes(16).toString('hex'),
          run_id: randomUUID() }],
      ]) {
        const { status, body } = await probe(endpoint, data, csrf);
        assert.equal(status, 403, endpoint);
        assert.equal(body.ok, false, endpoint);
        assert.equal(body.error, 'Wymagane logowanie hasłem i żądanie z panelu DevStack.', endpoint);
        assert.equal(body.result, undefined, endpoint);
      }
      console.log('PASS E2.5 passwordless Paperclip state, access and Stop refused while the real panel has no controls');
    } else {
      assert.equal(paperclip.ok, true);
      assert.deepEqual(paperclip.result.integration, { state: 'blocked', reason: 'disabled' });
      assert.equal(paperclip.result.default_project_access, 'none');
      assert.deepEqual(paperclip.result.projects, []);
      assert.deepEqual(paperclip.result.active, { state: 'confirmed', runs: [] });
      assert.equal(paperclip.result.capabilities.project_profile_write, false);
      assert.equal(paperclip.result.capabilities.stop_exact_run, false);

      // These fixture requests share the real browser login. The Paperclip page
      // has its own admin boundary and does not present local adapter grants.
      const snapshot = () => result('/api/ai/state');
      const assigned = async () => (await snapshot()).sessions.find(row => row.agent_id === localAgent &&
        row.project_id === project && !['finished', 'failed'].includes(row.state));
      async function change(profile, previous, services) {
        return post('/api/ai/profile', { agent: localAgent, project, profile, previous,
          generation: randomBytes(16).toString('hex'), ...(services ? { services } : {}) }, csrf);
      }
      const local = await snapshot();
      assert.equal(local.admin, true);
      const localProject = local.projects.find(row => row.id === project);
      assert.ok(localProject);
      if (mode === 'offline') {
        assert.equal(local.availability.state, 'offline');
        assert.deepEqual(local.availability.models, []);
        console.log('PASS E2.5 offline local provider stays diagnostic; the Paperclip page requires its own integration');
      } else if (mode === 'unavailable-workspace') {
        assert.equal(localProject.developer_available, false);
        assert.deepEqual(localProject.available_services, []);
        const prior = await assigned();
        assert.equal(prior.profile, 'developer');
        assert.deepEqual(prior.services, allServices);
        assert.equal((await assigned()).session_id, prior.session_id);
        console.log('PASS E2.5 broken local Tools detected without presenting its legacy grant in the Paperclip panel');
      } else if (mode === 'unavailable-browser') {
        assert.equal(localProject.developer_available, true);
        assert.deepEqual(localProject.available_services, remainingServices);
        const prior = await assigned();
        assert.deepEqual(prior.services, allServices);
        assert.equal((await change('none', prior.session_id)).state, 'revoked');
        assert.equal((await change('developer', null, remainingServices)).state, 'authorized');
        assert.deepEqual((await assigned()).services, remainingServices);
        await checkPanel();
        console.log('PASS E2.5 fresh installed local grant omits unavailable Chromium and exposes no Paperclip service controls');
      } else {
        assert.equal(mode, 'authenticated');
        assert.equal(local.availability.state, 'ready');
        assert.ok(local.availability.models.includes('fixture-text-model'));
        let row = await change('read-only', null);
        assert.equal((await assigned()).session_id, row.session_id);
        const prior = row.session_id;
        row = await change('read-only', prior);
        assert.notEqual(row.session_id, prior);
        assert.equal((await assigned()).session_id, row.session_id);
        await checkPanel();
        assert.equal((await assigned()).state, 'authorized');
        const stopped = await post('/api/ai/stop', { project, agent: localAgent, session: row.session_id }, csrf);
        assert.equal(stopped.session_id, row.session_id);
        assert.equal(stopped.state, 'finished');
        assert.equal(await assigned(), undefined);
        row = await change('developer', null, allServices);
        assert.deepEqual((await assigned()).services, allServices);
        const restricted = await change('developer', row.session_id, remainingServices);
        assert.equal((await assigned()).session_id, restricted.session_id);
        assert.deepEqual((await assigned()).services, remainingServices);
        assert.equal((await change('none', restricted.session_id)).state, 'revoked');
        assert.equal(await assigned(), undefined);
        assert.equal((await snapshot()).sessions.find(row => row.session_id === restricted.session_id).reason, 'revoked');
        await page.evaluate(() => navigator.serviceWorker.ready);
        await page.reload();
        await page.getByRole('heading', { name: 'Paperclip', exact: true }).waitFor();
        await page.waitForFunction(() => !!navigator.serviceWorker.controller);
        await checkPanel();
        const { status: manifestStatus, body: manifest } = await probe('/manifest.webmanifest');
        assert.equal(manifestStatus, 200);
        assert.equal(manifest.display, 'standalone');
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        const results = path.join(process.env.RUNNER_TEMP, 'ai-panel-evidence');
        fs.mkdirSync(results, { recursive: true });
        await page.screenshot({ path: path.join(results, mobile ? 'mobile.png' : 'desktop.png') });
        console.log('PASS E2.5 installed Chromium', mobile ? '360x800' : '1366x900',
          'password-bound Paperclip panel, scoped local API replacement/stop/revoke, chat absence, PWA worker and reflow');
      }
    }
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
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
