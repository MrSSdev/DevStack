'use strict';
const assert = require('node:assert/strict');
const { randomBytes, randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.AI_FIXTURE_PLAYWRIGHT ?? '/opt/devstack-tools/current/playwright/node_modules/playwright');

const [mode, project] = process.argv.slice(2);
const origin = 'https://devstack.test';
const paperclipState = '/api/paperclip/admin/state';
const localAgent = 'local-llama-cpp';
const allServices = ['dependencies', 'browser', 'private_mail'];
const remainingServices = ['dependencies', 'private_mail'];

async function assertPanelHasNoControls(page) {
  const access = page.getByRole('region', { name: 'Dostęp do projektu', exact: true });
  const sessions = page.getByRole('region', { name: 'Sesje agentów', exact: true });
  assert.equal(await access.getByLabel('Projekt', { exact: true }).count(), 0);
  assert.equal(await access.getByRole('radio').count(), 0);
  assert.equal(await access.getByRole('checkbox').count(), 0);
  assert.equal(await access.getByRole('button').count(), 0);
  assert.equal(await sessions.getByRole('button').count(), 0);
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
  const api = context.request;
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(45000);
    const errors = [], unexpected = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      const pathname = new URL(request.url()).pathname;
      if (pathname.startsWith('/api/ai/') ||
          (pathname.startsWith('/api/paperclip/admin/') && (pathname !== paperclipState || request.method() !== 'GET'))) {
        unexpected.push([request.method(), pathname]);
      }
    });

    const passwordless = mode === 'passwordless';
    async function result(endpoint) {
      const response = await api.get(origin + endpoint);
      assert.equal(response.status(), 200, endpoint);
      const body = await response.json();
      assert.equal(body.ok, true, endpoint);
      return body.result;
    }
    async function post(endpoint, data, csrf, status = 200) {
      const response = await api.post(origin + endpoint, { data, headers: { Origin: origin, 'X-CSRF-Token': csrf } });
      const body = await response.json();
      assert.equal(response.status(), status, [endpoint, body.error]);
      assert.equal(body.ok, status === 200, endpoint);
      return body.result;
    }
    async function checkPanel() {
      const integration = page.getByRole('region', { name: 'Integracja Paperclip', exact: true });
      const access = page.getByRole('region', { name: 'Dostęp do projektu', exact: true });
      const sessions = page.getByRole('region', { name: 'Sesje agentów', exact: true });
      await integration.getByRole('status').getByText(passwordless ? 'Stan nieznany' : 'Zablokowana', { exact: true }).waitFor();
      await access.getByText(passwordless ? 'Stan nieznany' : 'Brak projektów.', { exact: true }).waitFor();
      await sessions.getByText(passwordless ? 'Stan nieznany' : 'Brak sesji agentów.', { exact: true }).waitFor();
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
    await page.getByRole('navigation', { name: 'Rozszerzenia' }).getByRole('button', { name: 'AI', exact: true }).click();
    await page.getByRole('heading', { name: 'Panel AI' }).waitFor();
    assert.equal(new URL(page.url()).hash, '#/extensions/local-ai');
    const { authenticated, password_required: passwordRequired, csrf } = await (await api.get(origin + '/api/session')).json();
    assert.equal(authenticated, true);
    assert.equal(passwordRequired, !passwordless);
    const paperclip = await (await observed).json();
    await checkPanel();

    if (passwordless) {
      assert.equal(paperclip.ok, false);
      assert.equal(paperclip.result, undefined);
      await post('/api/paperclip/admin/access', { project_id: project, profile: 'developer',
        previous_revision: randomBytes(16).toString('hex') }, csrf, 403);
      await post('/api/paperclip/admin/stop', { project_id: project, session_id: randomBytes(16).toString('hex'),
        run_id: randomUUID() }, csrf, 403);
      console.log('PASS E2.5 passwordless Paperclip state, access and Stop refused while the real panel has no controls');
    } else {
      assert.equal(paperclip.ok, true);
      assert.deepEqual(paperclip.result.integration, { state: 'blocked', reason: 'disabled' });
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
        await page.getByRole('heading', { name: 'Panel AI' }).waitFor();
        await page.waitForFunction(() => !!navigator.serviceWorker.controller);
        await checkPanel();
        const manifest = await (await api.get(origin + '/manifest.webmanifest')).json();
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
