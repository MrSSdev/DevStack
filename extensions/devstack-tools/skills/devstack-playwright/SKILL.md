---
name: devstack-playwright
description: Use for end-to-end tests and interactive verification of local DevStack web apps, including registration, password reset, and other flows that send local mail.
---

# DevStack Playwright

## Managed Programmer terminal

Run `/opt/devstack-tools/bin/playwright test` from the registered checkout.
Use the session client to connect to its dedicated Chromium instance inside a CommonJS test.

```js
const { connect } = require('/run/programmer/browser.cjs');
const browser = await connect();
try {
  await browser.run('open', { path: '/login' });
  await browser.run('fill', { label: 'Email address', value: 'fixture@example.test' });
  expect((await browser.run('state')).secure).toBe(true);
} finally {
  browser.close();
}
```

Import `expect` from `@playwright/test` in the spec. The session supports
`open`, `fill`, `click` by button name, `visible` by text, `value` by field
label, `reload`, `fresh` and `state`. Start the app on loopback port 8000
and Vite on 5173. For Laravel use
`php -S 127.0.0.1:8000 -t public /run/programmer/laravel-router.php`
so the app generates HTTPS URLs behind the session listener. The browser reaches the registered HTTPS origin and its
Vite endpoint on port 5174. Report a missing client or unavailable socket
as a browser dependency failure.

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
