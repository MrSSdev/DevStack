const { test, expect } = require('@playwright/test');
const { connect } = require('/run/programmer/browser.cjs');
const fs = require('node:fs');
const { randomUUID } = require('node:crypto');

const origin = 'https://' + process.env.DEVSTACK_PROJECT_DOMAIN;
test.setTimeout(90000);

test('trusted Chromium profile, Livewire save, CSS hot update and reset delivery', async () => {
  const session = await connect();
  const run = (op, args) => session.run(op, args);
  const state = () => run('state');
  const password = randomUUID();
  const email = 'programmer@example.test';
  try {
    for (const path of ['https://programmer-neighbor.test/', 'https://devstack.local/', 'https://devstack.test/',
                        'http://127.0.0.1:8025/', 'file:///etc/passwd']) {
      await expect(run('open', { path })).rejects.toThrow('Origin outside grant');
    }
    await expect(run('cdp')).rejects.toThrow('Unsupported browser operation');
    expect(await run('open', { path: '/register' })).toMatch(/^TLS/);
    const initial = await state();
    expect(initial.secure && initial.sandbox).toBe(true);
    console.log('Chromium', initial.version, 'attested namespace/renderer sandbox, private profile, pipe and', initial.tls);
    for (const [label, value] of [['Name', 'Fixture Programmer'], ['Email address', email],
                                  ['Password', password], ['Confirm password', password]]) {
      await run('fill', { label, value });
    }
    await run('click', { button: 'Create account' });
    await expect.poll(async () => (await state()).url).toBe(origin + '/dashboard');
    await run('open', { path: '/settings/profile' });
    await run('fill', { label: 'Name', value: 'Programmer Saved' });
    const before = await state();
    const update = new URL(before.updatePath, origin);
    expect(update.origin).toBe(origin);
    await run('click', { button: 'Save' });
    await expect.poll(() => run('visible', { text: 'Saved.' })).toBe(true);
    expect((await state()).posts).toContainEqual({ path: update.pathname, status: 200 });
    await run('reload');
    expect(await run('value', { label: 'Name' })).toBe('Programmer Saved');
    console.log('Livewire profile save', update.pathname, 'HTTP 200, saved name survived reload');

    await run('fresh');
    await run('open', { path: '/login' });
    const prior = await state();
    const file = 'resources/css/app.css';
    const original = fs.readFileSync(file);
    try {
      fs.appendFileSync(file, '\n:root { --programmer-observed: live; }\n');
      const hotState = () => run('state', { css: '--programmer-observed' });
      await expect.poll(async () => (await hotState()).css,
                        { timeout: 15000 }).toBe('live');
      const hot = await hotState();
      expect(hot.created).toBe(prior.created);
      expect(hot.updates).toBeGreaterThan(prior.updates);
      console.log('Vite HMR observed in Chromium', {
        before: prior.updates, after: hot.updates, documentTimeOrigin: hot.created,
        computed: hot.css,
      });
    } finally {
      fs.writeFileSync(file, original);
    }
    await run('open', { path: '/forgot-password' });
    await run('fill', { label: 'Email Address', value: email });
    await run('click', { button: 'Email password reset link' });
    await expect.poll(() => run('visible', { text: 'A reset link will be sent if the account exists.' })).toBe(true);
    console.log('PASS: trusted browser profile saved; HMR updated the same document; browser requested reset mail');
  } catch (error) {
    const info = await state().catch(() => null);
    if (info) console.error('Owned fixture browser', info.url, info.failed);
    throw error;
  } finally {
    session.close();
  }
});
