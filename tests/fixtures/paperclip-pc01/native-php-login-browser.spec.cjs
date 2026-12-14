const { test, expect } = require('@playwright/test');
const { connect } = require('/run/programmer/browser.cjs');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const origin = 'https://' + process.env.DEVSTACK_PROJECT_DOMAIN;
const recipient = 'native-inbox@example.test';
const mail = (...args) => JSON.parse(execFileSync('/opt/devstack-tools/bin/devstack-mail', args, { stdio: ['ignore', 'pipe', 'ignore'] }));

test('Laravel form, Vite and signed link in the private session', async () => {
  // Keep the entire report (including signed URLs) inside the test session.
  const stage = name => fs.writeFileSync('/tmp/native-ui-stage', name + '\n');
  stage('browser');
  const page = await connect();
  const run = (op, args) => page.run(op, args);
  try {
    for (const path of ['https://native-mapped-workspace.test/', 'http://127.0.0.1:8025/', 'https://devstack.local/']) {
      await expect(run('open', { path })).rejects.toThrow('Origin outside grant');
    }
    stage('inbox');
    expect(mail('search', '--to', recipient).messages).toHaveLength(0);
    stage('form');
    expect(await run('open', { path: '/native-form' })).toMatch(/^TLS/);
    const file = 'resources/css/app.css';
    const original = fs.readFileSync(file, 'utf8');
    const state = () => run('state', { css: '--native-paperclip' });
    stage('styles');
    await expect.poll(async () => (await state()).css).toBe('ready');
    stage('websocket');
    await expect.poll(() => fs.existsSync('/tmp/native-vite-connected')).toBe(true);
    const before = await state();
    expect(before.secure && before.sandbox).toBe(true);
    try {
      stage('hmr');
      fs.writeFileSync(file, original.replace('--native-paperclip: ready;', '--native-paperclip: hot;'));
      await expect.poll(async () => (await state()).updates).toBeGreaterThan(before.updates);
      stage('css');
      await expect.poll(async () => (await state()).css).toBe('hot');
      const hot = await state();
      expect(hot.created).toBe(before.created);
      expect(hot.updates).toBeGreaterThan(before.updates);
    } finally {
      fs.writeFileSync(file, original);
    }
    stage('submit');
    await run('fill', { label: 'Email', value: recipient });
    await run('click', { button: 'Send' });
    stage('delivery');
    const found = mail('wait', '--to', recipient, '--subject', 'Native form', '--timeout', '6');
    stage('message');
    const { links } = mail('get', found.message.id, '--origin', origin).message;
    // Keep the signed value inside this process and its own companion.
    if (links.length !== 1 || new URL(links[0]).origin !== origin ||
        new URL(links[0]).pathname !== '/native-confirm') throw Error('Missing matching link');
    stage('verification');
    await run('open', { path: links[0] });
    expect(await run('visible', { text: 'Confirmed' })).toBe(true);
  } finally {
    page.close();
  }
});
