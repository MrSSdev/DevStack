const { test, expect } = require('@playwright/test');
const { connect } = require('/run/programmer/browser.cjs');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const origin = 'https://' + process.env.DEVSTACK_PROJECT_DOMAIN;
const recipient = 'native-inbox@example.test';
const mail = (...args) => JSON.parse(execFileSync('devstack-mail', args, { stdio: ['ignore', 'pipe', 'ignore'] }));

test('Laravel form, Vite and signed link in the private session', async () => {
  const page = await connect();
  const run = (op, args) => page.run(op, args);
  try {
    for (const path of ['https://native-mapped-workspace.test/', 'http://127.0.0.1:8025/', 'https://devstack.local/']) {
      await expect(run('open', { path })).rejects.toThrow('Origin outside grant');
    }
    expect(mail('search', '--to', recipient).messages).toHaveLength(0);
    expect(await run('open', { path: '/native-form' })).toMatch(/^TLS/);
    const file = 'resources/css/app.css';
    const original = fs.readFileSync(file);
    const state = () => run('state', { css: '--native-paperclip' });
    const before = await state();
    expect(before.secure && before.sandbox).toBe(true);
    try {
      fs.appendFileSync(file, '\n:root { --native-paperclip: hot; }\n');
      await expect.poll(async () => (await state()).css).toBe('hot');
      const hot = await state();
      expect(hot.created).toBe(before.created);
      expect(hot.updates).toBeGreaterThan(before.updates);
    } finally {
      fs.writeFileSync(file, original);
    }
    await run('fill', { label: 'Email', value: recipient });
    await run('click', { button: 'Send' });
    const found = mail('wait', '--to', recipient, '--subject', 'Native form', '--timeout', '6');
    const { links } = mail('get', found.message.id, '--origin', origin).message;
    // Keep the signed value inside this process and its own companion.
    if (links.length !== 1 || new URL(links[0]).origin !== origin ||
        new URL(links[0]).pathname !== '/native-confirm') throw Error('Missing matching link');
    await run('open', { path: links[0] });
    expect(await run('visible', { text: 'Confirmed' })).toBe(true);
  } finally {
    page.close();
  }
});
