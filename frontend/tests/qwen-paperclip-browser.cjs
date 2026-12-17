// From frontend/ with Playwright available on NODE_PATH and Chromium installed:
// node tests/qwen-paperclip-browser.cjs
// Build in memory and intercept everything, including assets. No running DevStack is needed.
const assert = require('node:assert/strict')
const { chromium } = require('playwright')

const origin = 'https://devstack.local'
const catalog = '/api/paperclip/admin/projects'
const hire = '/api/paperclip/admin/add-qwen'
const title = 'Dodaj Qwen w Paperclip'
const first = { id: '40000000-0000-4000-8000-000000000001', name: 'Firma', prefix: 'AAA', revision: 'a'.repeat(64) }
const second = { id: '40000000-0000-4000-8000-000000000002', name: 'Firma', prefix: 'BBB', revision: 'b'.repeat(64) }

async function check(browser, assets, width, theme) {
  const context = await browser.newContext({
    viewport: { width, height: 640 }, colorScheme: theme, isMobile: true, hasTouch: true, serviceWorkers: 'block',
  })
  const page = await context.newPage()
  page.setDefaultTimeout(5000)
  const errors = [], sent = [], unexpected = []
  page.on('pageerror', error => errors.push(error.message))
  const fixture = {
    '/api/session': { authenticated: true, csrf: 'panel-fixture', password_required: true },
    '/api/state': { services: {}, projects: [], preferences: { theme } },
    '/api/extensions': [{ id: 'qwen', menu: { label: 'Qwen', icon: 'cpu', order: 91 } }],
    '/api/notifications/poll': { items: [], unread: 0, categories: [], push_categories: [] },
    '/api/qwen': { state: 'offline', can_start: true },
    [catalog]: { state: 'ready', companies: [first] },
  }
  let reads = 0, response, hold
  await context.route('**/*', async route => {
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    if (url.origin !== origin) {
      unexpected.push(url.origin)
      return route.abort()
    }
    if (req.method() === 'POST' && path === hire) {
      sent.push({ body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] })
      if (hold) await hold
      return response ? route.fulfill(response) : route.abort()
    }
    if (path === catalog && req.method() === 'GET' && !url.search) reads++
    else if (path.startsWith('/api/paperclip/') ||
      (req.method() !== 'GET' && !path.startsWith('/api/notifications/'))) unexpected.push(req.method() + ' ' + path)
    if (path.startsWith('/api/')) return route.fulfill({ json: { ok: true, result: fixture[path] || {} } })
    const file = assets.get(path === '/' ? 'index.html' : path.slice(1))
    if (!file) return route.fulfill({ status: 404 })
    const contentType = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : 'text/html'
    return route.fulfill({ contentType, body: Buffer.from(file.type === 'chunk' ? file.code : file.source) })
  })
  await page.goto(origin + '/#/extensions/qwen')
  const open = page.getByRole('button', { name: title, exact: true })
  const dialog = page.getByRole('dialog', { name: title, exact: true })
  const button = name => dialog.getByRole('button', { name, exact: true })
  const select = dialog.getByRole('combobox', { name: 'Organizacja', exact: true })
  const confirm = button('Potwierdź dodanie')
  const close = async name => {
    await button(name).tap()
    await dialog.waitFor({ state: 'hidden' })
  }
  await page.getByText('Wyłączony lub niedostępny', { exact: true }).waitFor()
  assert.equal(reads, 0)
  await open.tap()
  assert.equal(await select.inputValue(), '')
  assert.ok(await confirm.isDisabled())
  await select.selectOption({ label: 'Firma · AAA' })
  await close('Anuluj')
  for (const companies of [[], [first, first], [{ ...first, revision: '' }]]) {
    fixture[catalog].companies = companies
    await open.tap()
    await dialog.getByRole('alert').waitFor()
    assert.equal(await confirm.count(), 0)
    await close('Zamknij')
  }
  assert.equal(sent.length, 0)
  fixture[catalog].companies = [first, second]
  for (const [state, expected] of Object.entries({
    added: 'Dodano agenta', approval: 'czeka na zatwierdzenie', existing: 'jest już w tej organizacji',
    offline: 'Brak połączenia', stale: 'Dane organizacji', unsupported: 'jest niedostępne',
    conflict: 'Konflikt konfiguracji', unconfirmed: 'Nie potwierdzono', network: 'Nie potwierdzono',
    malformed: 'Nie potwierdzono', denied: 'Nie potwierdzono',
  })) {
    const before = sent.length
    response = state === 'network' ? null : state === 'denied' ? { status: 403, json: { ok: false, error: 'RAW' } }
      : { json: { ok: true, result: state === 'malformed' ? { state: 'added', extra: 'RAW' } : { state } } }
    await open.tap()
    assert.equal(await select.inputValue(), '')
    assert.ok(await confirm.isDisabled())
    await select.selectOption({ label: 'Firma · BBB' })
    assert.ok(await confirm.isEnabled())
    assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth))
    assert.equal(sent.length, before)
    let release
    if (state === 'added') hold = new Promise(resolve => { release = resolve })
    await confirm.tap()
    if (hold) {
      assert.ok(await button('Dodawanie…').isDisabled())
      await page.keyboard.press('Escape')
      assert.ok(await dialog.isVisible())
      release()
      hold = undefined
    }
    await dialog.getByText(expected).waitFor()
    assert.doesNotMatch(await dialog.innerText(), /RAW|40000000-/)
    assert.equal(await confirm.count(), 0)
    const link = dialog.getByRole('link', { name: 'Otwórz Paperclip' })
    const target = state === 'approval' ? 'BBB/approvals/pending' : state === 'stale' ? '' : 'BBB/agents/all'
    assert.equal(await link.getAttribute('href'), 'https://paperclip.local/' + target)
    if (state === 'stale') {
      fixture[catalog].companies = [first]
      await button('Odśwież listę').tap()
      assert.equal(await select.inputValue(), '')
      assert.ok(await confirm.isDisabled())
      assert.equal(await select.getByText('Firma · BBB').count(), 0)
      await close('Anuluj')
      fixture[catalog].companies = [first, second]
    } else await close('Zamknij')
    assert.deepEqual(sent.slice(before), [{
      body: { company: second.id, company_revision: second.revision }, csrf: 'panel-fixture',
    }])
  }
  assert.deepEqual(errors, [])
  assert.deepEqual(unexpected, [])
  await context.close()
}

async function main() {
  const { build } = await import('vite')
  const bundle = await build({ build: { write: false } })
  const assets = new Map(bundle.output.map(file => [file.fileName, file]))
  const browser = await chromium.launch({ channel: 'chromium', headless: true })
  try {
    await check(browser, assets, 320, 'dark')
    await check(browser, assets, 390, 'light')
    console.log('Qwen in Paperclip dialog OK')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
