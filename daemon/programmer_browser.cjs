'use strict';
// Only this fixed service and the packaged browser run in the browser unit.
// The project supplies page actions over its session socket, never JS or CDP.
const fs = require('node:fs');
const { once } = require('node:events');
const net = require('node:net');
const { execFileSync } = require('node:child_process');
// This process may be PID 1 in its private PID namespace. Exit explicitly
// on stop; systemd also drains every browser child with KillMode=control-group.
process.on('SIGTERM', () => process.exit(0));
const { chromium } = require('/opt/playwright/node_modules/playwright');
const origin = 'https://' + process.argv[2];
const vite = origin + ':5174';
const control = '/run/browser/control.sock';
const fixtureOnly = process.argv[3] === 'paperclip-fixture';

function string(value, limit = 2048) {
  if (typeof value !== 'string' || value.length > limit) throw Error('Invalid argument');
  return value;
}

async function openBrowser() {
  const browser = await chromium.launch({
    executablePath: '/opt/google/chrome/chrome', chromiumSandbox: true,
    args: ['--enable-automation'], handleSIGTERM: false,
  });
  try {
    const cdp = await browser.newBrowserCDPSession();
    const { arguments: flags } = await cdp.send('Browser.getBrowserCommandLine');
    await cdp.detach();
    if (!flags.includes('--remote-debugging-pipe') ||
        !flags.some(f => f.startsWith('--user-data-dir=/tmp/')) ||
        flags.some(f => /^--(?:no-sandbox|ignore-certificate-errors|remote-debugging-port)(?:=|$)/.test(f))) {
      throw Error('Browser launch policy mismatch');
    }
    const page = await browser.newPage();
    await page.goto('chrome://sandbox');
    await page.getByText('Seccomp-BPF sandbox', { exact: true }).waitFor();
    const info = await page.locator('body').innerText();
    const seccomp = /Seccomp-BPF sandbox\s+Yes/i.test(info);
    const pids = /PID namespaces\s+Yes/i.test(info);
    const network = /Network namespaces\s+Yes/i.test(info);
    if (!seccomp || !pids || !network) {
      throw Error(`Chromium sandbox attestation failed (seccomp=${seccomp}, PID=${pids}, network=${network})`);
    }
    await page.close();
    return browser;
  } catch (err) {
    await browser.close();
    throw err;
  }
}

// Keep project code and Playwright's selector language out of the protocol.
function locate(page, target) {
  if (!target || typeof target !== 'object') throw Error('Invalid target');
  let locator;
  if (target.role) locator = page.getByRole(string(target.role, 50),
    { exact: true, name: target.name === undefined ? undefined : string(target.name) });
  else if (target.label) locator = page.getByLabel(string(target.label), { exact: true });
  else if (target.testId) locator = page.getByTestId(string(target.testId));
  else locator = page.getByText(string(target.text), { exact: true });
  if (target.index === undefined) return locator;
  if (!Number.isInteger(target.index) || target.index < 0 || target.index > 999) throw Error('Invalid target');
  return locator.nth(target.index);
}

function publicPath(address) {
  if (!URL.canParse(address)) return '[blocked]';
  const url = new URL(address);
  if (![origin, vite].includes(url.origin)) return '[blocked]';
  return url.pathname.replace(/\/(?:reset-password|verify-email|email\/verify|signed|token)\/.*/i, '/[private]')
    .replace(/[^/]{32,}/g, '[redacted]').slice(0, 200);
}

async function screenshot(page, req) {
  const url = new URL(page.url());
  if (url.origin !== origin || url.search || url.hash || publicPath(url) !== url.pathname ||
      (req.fullPage !== undefined && typeof req.fullPage !== 'boolean') ||
      (req.fullPage && req.target !== undefined)) throw Error('Capture unavailable');
  const options = { type: 'png', animations: 'disabled', caret: 'hide', scale: 'css',
    mask: [page.locator('input:not([type=checkbox]):not([type=radio]), textarea, select, [contenteditable], [data-private], iframe')] };
  const element = req.target === undefined ? null : locate(page, req.target);
  const size = element ? await element.boundingBox() : req.fullPage ? await page.evaluate(() => ({
    width: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth, innerWidth),
    height: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, innerHeight),
  })) : page.viewportSize();
  if (!size || size.width > 4096 || size.height > 16384 || size.width * size.height > 12000000) {
    throw Error('Capture unavailable');
  }
  const bytes = element ? await element.screenshot(options)
    : await page.screenshot({ ...options, fullPage: req.fullPage });
  if (page.url() !== url.href || bytes.length > 4194304) throw Error('Capture unavailable');
  return bytes;
}

async function projectPage(browser) {
  const context = await browser.newContext({ serviceWorkers: 'block', acceptDownloads: false });
  await context.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (fixtureOnly) {
      return request.method() === 'GET' && url.href === origin + '/'
        ? route.continue() : route.abort('blockedbyclient');
    }
    return url.protocol === 'https:' && (url.origin === origin || url.origin === vite) && !url.username && !url.password
      ? route.continue() : route.abort('blockedbyclient');
  });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const state = { page, context, posts: [], failed: [], errors: [], updates: 0, tls: null };
  page.on('popup', popup => popup.close().catch(() => {}));
  function diagnostic(kind, location) {
    // No arbitrary console arguments, stack traces, signed URLs or form values.
    const source = location?.url?.startsWith('https://') ? publicPath(location.url) : undefined;
    state.errors.push({ kind, source, line: location?.lineNumber, column: location?.columnNumber });
    if (state.errors.length > 16) state.errors.shift();
  }
  page.on('pageerror', err => diagnostic(
    /^(Type|Syntax|Reference|Range|URI|Eval)?Error$/.test(err.name) ? err.name : 'Error', err.location));
  page.on('console', message => {
    if (message.type() === 'error') diagnostic('console.error', message.location());
  });
  function failure(url, reason) {
    state.failed.push({ path: publicPath(url), reason });
    if (state.failed.length > 12) state.failed.shift();
  }
  page.on('requestfailed', req => failure(req.url(), req.failure()?.errorText));
  page.on('response', response => {
    if (response.status() >= 400) failure(response.url(), response.status());
    const url = new URL(response.url());
    if (url.origin === origin && response.request().method() === 'POST') {
      state.posts.push({ path: publicPath(url), status: response.status() });
      if (state.posts.length > 16) state.posts.shift();
    }
  });
  page.on('websocket', ws => {
    if (new URL(ws.url()).origin !== vite.replace('https:', 'wss:')) return;
    ws.on('framereceived', ({ payload }) => {
      try { if (JSON.parse(payload).type === 'update') state.updates++; } catch {}
    });
  });
  return state;
}

async function action(tab, req, browser) {
  const page = tab.page;
  if (page.url() !== 'about:blank' && new URL(page.url()).origin !== origin) {
    throw Error('Page outside grant');
  }
  switch (req.op) {
    case 'open_fixture_home':
    case 'open': {
      const fixture = req.op === 'open_fixture_home';
      if (fixture && Object.keys(req).length !== 1) throw Error('Expected fixed fixture homepage');
      const url = new URL(fixture ? '/' : string(req.path), origin);
      if (url.protocol !== 'https:' || url.origin !== origin || url.username || url.password) throw Error('Origin outside grant');
      const response = await page.goto(url.href, { waitUntil: 'domcontentloaded' });
      if (!response?.ok() || new URL(page.url()).origin !== origin) throw Error('Project navigation failed');
      tab.tls = (await response.securityDetails())?.protocol;
      if (fixture) {
        if (page.url() !== url.href || (await page.title()) !== 'DevStack Paperclip browser fixture') return false;
        process.stderr.write('Paperclip fixed homepage awaiting readiness\n');
        await page.waitForFunction(() => document.documentElement.dataset.ready === 'yes', undefined, { timeout: 8000 });
        return true;
      }
      return tab.tls;
    }
    case 'viewport': {
      const { width, height } = req;
      if (![width, height].every(n => Number.isInteger(n) && n >= 240 && n <= 2560)) throw Error('Invalid viewport');
      await page.setViewportSize({ width, height });
      return page.viewportSize();
    }
    case 'screenshot':
      return screenshot(page, req);
    case 'outline': {
      const offset = req.offset ?? 0;
      if (!Number.isSafeInteger(offset) || offset < 0) throw Error('Invalid argument');
      return page.locator('main,nav,header,footer,section,dialog,h1,h2,h3,h4,h5,h6,a,button,input,textarea,select,label,[role],[data-testid]')
        .filter({ visible: true }).evaluateAll((nodes, start) => ({
          count: nodes.length,
          elements: nodes.slice(start, start + 32).map(node => {
            const { x, y, width, height } = node.getBoundingClientRect();
            const privateNode = node.closest('[data-private], [contenteditable]') || node.querySelector('[data-private], [contenteditable]');
            const label = privateNode ? '' : node.getAttribute('aria-label') || node.labels?.[0]?.innerText ||
              (node.matches('a,button,label,h1,h2,h3,h4,h5,h6') ? node.innerText : '');
            return { tag: node.localName, role: node.getAttribute('role')?.slice(0, 40),
              label: label?.trim().slice(0, 100), testId: node.getAttribute('data-testid')?.slice(0, 64),
              x, y, width, height };
          }),
        }), offset);
    }
    case 'inspect': {
      const node = locate(page, req.target);
      if (!await node.isVisible()) return { visible: false };
      return { visible: true, enabled: await node.isEnabled(), box: await node.boundingBox(),
        checked: await node.evaluate(el => el.matches('input[type=checkbox],input[type=radio]') ?
          el.checked : el.getAttribute('aria-checked')), expanded: await node.getAttribute('aria-expanded') };
    }
    case 'press':
      await locate(page, req.target).press(string(req.key, 60));
      return true;
    case 'check':
      if (typeof req.checked !== 'boolean') throw Error('Invalid argument');
      await locate(page, req.target).setChecked(req.checked);
      return true;
    case 'select':
      await locate(page, req.target).selectOption({ label: string(req.label) });
      return true;
    case 'scroll':
      if (req.target) await locate(page, req.target).scrollIntoViewIfNeeded();
      else {
        const { x = 0, y = 0 } = req;
        if (![x, y].every(n => Number.isInteger(n) && Math.abs(n) <= 16384)) throw Error('Invalid argument');
        await page.mouse.wheel(x, y);
      }
      return true;
    case 'back':
    case 'forward':
      if (req.op === 'back') await page.goBack({ waitUntil: 'domcontentloaded' });
      else await page.goForward({ waitUntil: 'domcontentloaded' });
      return new URL(page.url()).origin === origin;
    case 'fill':
      await locate(page, req.target ?? { label: req.label }).fill(string(req.value, 8192));
      return true;
    case 'click':
      await locate(page, req.target ?? { role: 'button', name: string(req.button) }).click();
      return true;
    case 'visible':
      return page.getByText(string(req.text), { exact: true }).isVisible();
    case 'value':
      return page.getByLabel(string(req.label), { exact: true }).inputValue();
    case 'reload':
      await page.reload({ waitUntil: 'domcontentloaded' });
      return true;
    case 'state': {
      const css = req.css ?? '--devstack-unused';
      if (!/^--[a-z][a-z0-9-]{0,80}$/.test(string(css, 82))) throw Error('Invalid CSS property');
      const snapshot = await page.evaluate(name => ({
        secure: isSecureContext, created: performance.timeOrigin,
        css: getComputedStyle(document.documentElement).getPropertyValue(name).trim(),
        updatePath: window.document.querySelector('script[data-update-uri]')?.dataset.updateUri,
      }), css);
      if (snapshot.updatePath) snapshot.updatePath = publicPath(new URL(snapshot.updatePath, origin));
      return { ...snapshot, url: origin + publicPath(page.url()), errors: tab.errors, viewport: page.viewportSize(), tls: tab.tls, updates: tab.updates, posts: tab.posts, failed: tab.failed,
               version: browser.version(), sandbox: true };
    }
    default: throw Error('Unsupported browser operation');
  }
}

let busy = false;
async function handle(channel) {
  if (busy) return channel.destroy();
  busy = true;
  let browser;
  try {
    browser = await openBrowser();
    if (channel.destroyed) return;
    let tab = await projectPage(browser);
    let pending = Buffer.alloc(0);
    for await (const chunk of channel) {
      pending = Buffer.concat([pending, chunk]);
      if (pending.length > 32768) throw Error('Request too large');
      let end;
      while ((end = pending.indexOf(10)) !== -1) {
        const req = JSON.parse(pending.subarray(0, end));
        pending = pending.subarray(end + 1);
        try {
          let value;
          if (fixtureOnly ? req.op !== 'open_fixture_home' : req.op === 'open_fixture_home') {
            throw Error('Unsupported browser operation for this session');
          }
          if (req.op === 'fresh') {
            await tab.context.close();
            tab = await projectPage(browser);
            value = true;
          } else {
            value = await action(tab, req, browser);
          }
          if (Buffer.isBuffer(value)) {
            // Keep each reply within the existing line budget. No host paths.
            for (let i = 0; i < value.length; i += 18432) {
              const png = value.subarray(i, i + 18432).toString('base64');
              if (channel.destroyed) return;
              if (!channel.write(JSON.stringify({ png }) + '\n')) await once(channel, 'drain');
            }
            value = { pngBytes: value.length };
          }
          const response = JSON.stringify({ value });
          if (Buffer.byteLength(response) > 32768) throw Error('Page value too large');
          channel.write(response + '\n');
        } catch (err) {
          // Client diagnostics stay on the private socket. Never journal page data.
          const safe = /^(Origin outside grant|Page outside grant|Unsupported browser operation( for this session)?|Invalid (argument|target|viewport|CSS property)|Capture unavailable|Project navigation failed|Page value too large|Expected fixed fixture homepage)$/;
          const error = safe.test(err.message) ? err.message : 'Browser action failed';
          channel.write(JSON.stringify({ error }) + '\n');
        }
      }
    }
  } catch (err) {
    if (!browser) {
      const lines = String(err.message).split('\n').filter(line => !line.includes('<launching>'));
      console.error('Browser initialization:', lines.map(line => line.slice(0, 480)).join('\n').slice(0, 2400));
    }
    if (!channel.destroyed) channel.end(JSON.stringify({ error: 'Browser session unavailable' }) + '\n');
  } finally {
    if (browser) await browser.close().catch(() => {});
    busy = false;
  }
}

const uid = process.getuid();
const gid = process.getgid();
if (uid === 0 || gid === 0) throw Error('Unprivileged browser identity required');
fs.writeFileSync('/tmp/passwd', `browser:x:${uid}:${gid}::/tmp/home:/usr/bin/false\n`, { flag: 'wx' });
fs.writeFileSync('/tmp/group', `browser:x:${gid}:\n`, { flag: 'wx' });
fs.mkdirSync('/tmp/home', { mode: 0o700, recursive: true });
execFileSync('/usr/bin/python3', ['-I', '-S', '/opt/trust.py'], { input: fs.readFileSync('/opt/ca.pem') });
net.createServer(channel => { channel.on('error', () => {}); void handle(channel); }).listen(control, () => fs.chmodSync(control, 0o666));
