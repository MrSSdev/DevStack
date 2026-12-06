'use strict';
// Only this fixed service and the packaged browser run in the browser unit.
// The project supplies page actions over its session socket, never JS or CDP.
const fs = require('node:fs');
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
  const state = { page, context, posts: [], failed: [], updates: 0, tls: null };
  function failure(url, reason) {
    state.failed.push({ path: new URL(url).pathname.slice(0, 200), reason });
    if (state.failed.length > 12) state.failed.shift();
  }
  page.on('requestfailed', req => failure(req.url(), req.failure()?.errorText));
  page.on('response', response => {
    if (response.status() >= 400) failure(response.url(), response.status());
    const url = new URL(response.url());
    if (url.origin === origin && response.request().method() === 'POST') {
      state.posts.push({ path: url.pathname, status: response.status() });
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
    case 'fill':
      await page.getByLabel(string(req.label), { exact: true }).fill(string(req.value, 8192));
      return true;
    case 'click':
      await page.getByRole('button', { name: string(req.button), exact: true }).click();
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
      return { ...snapshot, url: page.url(), tls: tab.tls, updates: tab.updates, posts: tab.posts, failed: tab.failed,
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
          const response = JSON.stringify({ value });
          if (Buffer.byteLength(response) > 32768) throw Error('Page value too large');
          channel.write(response + '\n');
        } catch (err) {
          // Client diagnostics stay on the private socket. Never journal page data.
          channel.write(JSON.stringify({ error: String(err.message).slice(0, 600) }) + '\n');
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
