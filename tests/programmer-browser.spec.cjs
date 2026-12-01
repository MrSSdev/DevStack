const { test, expect } = require('@playwright/test');
const fs = require('node:fs');
const { randomUUID } = require('node:crypto');

const origin = 'https://' + process.env.DEVSTACK_PROJECT_DOMAIN;
test.use({
  channel: 'chromium',
  baseURL: origin,
  launchOptions: { chromiumSandbox: true },
  screenshot: 'only-on-failure',
});
test.setTimeout(90000);

test('registered profile, CSS hot update and password-reset delivery', async ({ page, browser }) => {
  const control = await browser.newBrowserCDPSession();
  const { arguments: flags } = await control.send('Browser.getBrowserCommandLine');
  await control.detach();
  expect(flags).toContain('--remote-debugging-pipe');
  expect(flags.some(flag => /^--(?:no-sandbox|ignore-certificate-errors|remote-debugging-port)(?:=|$)/.test(flag))).toBe(false);
  expect(flags.find(flag => flag.startsWith('--user-data-dir='))).toMatch(/^--user-data-dir=\/tmp\//);
  await page.goto('chrome://sandbox');
  await expect(page.locator('body')).toContainText(/Seccomp-BPF sandbox\s+Yes/i);
  console.log('Chromium reports active Seccomp-BPF sandbox, private profile and debugging pipe');
  page.on('requestfailed', req =>
    console.log('Browser request failed', new URL(req.url()).pathname, req.failure()?.errorText));
  const response = await page.goto('/register');
  expect(response.ok()).toBeTruthy();
  expect((await response.securityDetails()).protocol).toMatch(/^TLS/);
  expect(await page.evaluate(() => isSecureContext)).toBe(true);
  const email = 'programmer@example.test';
  const password = randomUUID();
  await page.getByLabel('Name', { exact: true }).fill('Fixture Programmer');
  await page.getByLabel('Email address', { exact: true }).fill(email);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByLabel('Confirm password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Create account' }).click();
  await expect(page).toHaveURL(origin + '/dashboard');

  await page.goto('/settings/profile');
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill('Programmer Saved');
  const advertised = await page.locator('script[data-update-uri]').getAttribute('data-update-uri');
  const endpoint = new URL(advertised, origin);
  expect(endpoint.origin).toBe(origin);
  const update = page.waitForResponse(r =>
    r.request().method() === 'POST' && r.url() === endpoint.href);
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  expect((await update).ok()).toBeTruthy();
  await expect(page.getByText('Saved.', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Programmer Saved');

  // A reload or a new document would lose the sentinel. Observe Vite's
  // websocket update as well as the resulting CSS in the original page.
  const socketPage = await browser.newPage();
  const connection = socketPage.waitForEvent('websocket', {
    predicate: ws => new URL(ws.url()).port === '5174',
  });
  await socketPage.goto(origin + '/login');
  const ws = await connection;
  const token = randomUUID();
  await socketPage.evaluate(value => { window.hmrDocument = value; }, token);
  const updateFrame = ws.waitForEvent('framereceived', {
    predicate: ({ payload }) => {
      try { return JSON.parse(payload).type === 'update'; } catch { return false; }
    },
  });
  const css = 'resources/css/app.css';
  const original = fs.readFileSync(css);
  try {
    fs.appendFileSync(css, '\n:root { --programmer-observed: live; }\n');
    await updateFrame;
    await expect.poll(() => socketPage.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue('--programmer-observed').trim()
    )).toBe('live');
    expect(await socketPage.evaluate(() => window.hmrDocument)).toBe(token);
  } finally {
    fs.writeFileSync(css, original);
  }
  await socketPage.goto(origin + '/forgot-password');
  await socketPage.getByLabel('Email Address').fill(email);
  await socketPage.getByRole('button', { name: 'Email password reset link' }).click();
  await expect(socketPage.getByText('A reset link will be sent if the account exists.')).toBeVisible();
  await socketPage.close();
  console.log('Chromium', browser.version(), 'verified TLS, Livewire update, CSS hot update and reset request');
});
