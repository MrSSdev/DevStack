---
name: devstack-playwright
description: Use for end-to-end tests and interactive verification of local DevStack web apps, including registration, password reset, and other flows that send local mail.
---

# DevStack Playwright

## Managed Programmer terminal

Run `/opt/devstack-tools/bin/playwright test` from the registered checkout.
Use the session client in a repeatable CommonJS spec. Leave Playwright's own
browser fixtures, standalone CLI, traces and videos off. If the socket or
a required operation is unavailable, report it and stop that check.

For Laravel run
`php -S 127.0.0.1:8000 -t public /run/programmer/laravel-router.php`.
Keep the assigned database settings. Use the existing SQLite file or, with
MariaDB granted, the project connection via `/run/mysqld/mysqld.sock`.
Do not print the environment, change credentials or reset existing data.
For mail follow the managed DevStack Mail skill when assigned.

For Vite merge these server settings into the project's config. Use the
session domain from `process.env.DEVSTACK_PROJECT_DOMAIN` as `host`.

```js
const server = {
  host: '127.0.0.1', port: 5173, strictPort: true, allowedHosts: [host],
  cors: { origin: 'https://' + host }, origin: 'https://' + host + ':5174',
  hmr: { protocol: 'wss', host, clientPort: 5174 },
};
```

```js
const { test, expect } = require('@playwright/test');
const { connect } = require('/run/programmer/browser.cjs');
const fs = require('node:fs');
test('synthetic dashboard', async () => {
  const page = await connect();
  const run = (op, args) => page.run(op, args);
  try {
    await run('open', { path: '/dashboard' });
    for (const [width, height] of [[1440, 900], [768, 1024], [360, 800]]) {
      await run('viewport', { width, height });
      const target = { role: 'heading', name: 'Dashboard' };
      await expect.poll(async () => (await run('inspect', { target })).visible).toBe(true);
      const png = await run('screenshot');
      fs.writeFileSync('/tmp/dashboard-' + width + '.png', png, { mode: 0o600, flag: 'wx' });
    }
  } finally { page.close(); }
});
```

Use a fresh filename per test. With Codex, call `view_image` on each session
PNG while the executor is live. Compare layout, clipping, navigation and
tap targets. Report what you actually saw. Never paste pixels as base64.
Capture synthetic, non-private pages only. Avoid account, mail, verification,
reset and signed links. Input masking alone cannot anonymize page content.
Keep reports private. Never log the entire page, inbox, form fields or URLs.

- `open` accepts a project path. Use `back`, `forward`, `reload` or `fresh`
  (new context). `state` includes viewport, TLS, sandbox, POST statuses,
  failed requests, JS error classes and console error locations. Confirm HMR
  by polling `state` with `{css: '--your-property'}` for the updated value,
  an increased `updates` count and unchanged `created`. Restore test edits.
- Discover controls via `outline` (32 visible entries per `offset`).
  Use `{target}` with an exact `{role, name}`, `{label}`, `{testId}` or
  `{text}` and optional zero-based `index`. `inspect` returns visibility,
  enabled, box, checked and expanded state. Poll after Livewire/Flux changes.
- Use `click` on links and buttons, `fill` with `value`, `check` with boolean
  `checked`, `select` with the option's `label`, `press` with `key` and
  `scroll` with a target or pixel deltas `{x,y}`. Existing `click` by
  `button`, `fill` and `value` by label, and `visible` by text also work.
- `viewport` takes integer dimensions 240–2560. `screenshot` returns a PNG
  Buffer for the viewport, `{fullPage: true}` or `{target}`. For large
  pages capture sections (12 megapixels and 4 MiB per image).

## Trusted developer session

- Use the registered application's local origin and its normal browser flows.
  Run tests with `/opt/devstack-tools/bin/playwright test` from the project.
  In the Playwright config select Chromium with `channel: 'chromium'`.
- For interactive inspection use `/opt/devstack-tools/bin/playwright-cli`
  with a unique named session. Close that session when finished. Keep TLS
  verification enabled and use the project's normal DevStack certificate.
- Use an ephemeral test account and a unique recipient per worker and retry.
  Record the test start before triggering registration. If the project uses
  local mail and the trusted developer session is authorized to read it,
  use the [DevStack Mail skill](../devstack-mail/SKILL.md) for verification or
  reset messages.
- Keep credentials, messages and private URLs out of logs and artifacts.
  Disable traces, video and captures for the portion of the flow that receives
  or navigates with a signed URL.
