// Run from frontend with Playwright on NODE_PATH. All requests stay in the fixture.
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { chromium } = require('playwright')
const origin = 'https://devstack.local'
const panel = '/api/paperclip/admin/panel'
const org = { id: '40000000-0000-4000-8000-000000000001', name: 'Firma', prefix: 'AAA', revision: 'a'.repeat(64),
  status: 'active', owned: true, agents: 0, projects: 0, approval: false }
const second = { ...org, id: '40000000-0000-4000-8000-000000000002', name: 'Studio', prefix: 'BBB', revision: 'b'.repeat(64) }
const entry = 'Uruchom-Qwen4-35B-Original-Q5-Vulkan.cmd'
const model = 'qwen4-35b-a3b-original-q5'
const data = 'synthetic data for drag and drop'
const candidate = { entry, name: model, model, script: 'configs\\Qwen4-35B-Original-Q5-Vulkan.ps1', revision: 'c'.repeat(64),
  sha: createHash('sha256').update(data).digest('hex') }
const row = { entry, id: 'd'.repeat(64), model, name: 'Qwen4-35B-A3B', valid: true }

async function check(browser, assets, width, theme) {
  const context = await browser.newContext({ viewport: { width, height: width < 400 ? 720 : 900 },
    colorScheme: theme, hasTouch: true, serviceWorkers: 'block' })
  const page = await context.newPage()
  page.setDefaultTimeout(10000)
  const errors = [], sent = []
  page.on('pageerror', e => errors.push(e.message))
  const status = { state: 'offline', can_start: true, candidates: [candidate], launchers: [] }
  const fixture = {
    '/api/session': { authenticated: true, csrf: 'panel-fixture', password_required: true },
    '/api/state': { services: {}, projects: [], preferences: { theme } },
    '/api/extensions': [{ id: 'qwen', menu: { label: 'llama.cpp', icon: 'cpu', order: 91 } },
      { id: 'local-ai', menu: { label: 'Paperclip', icon: 'paperclip', order: 90 } }],
    '/api/notifications/poll': { items: [], unread: 0, categories: [], push_categories: [] },
    '/api/qwen': status,
  }
  await context.route('**/*', async route => {
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    if (url.origin !== origin) { errors.push(url.origin); return route.abort() }
    if (req.method() === 'POST' && !path.startsWith('/api/notifications/')) {
      const body = req.postDataJSON()
      if (req.headers()['x-csrf-token'] !== 'panel-fixture') errors.push('csrf')
      const reply = result => route.fulfill({ json: { ok: true, result } })
      if (path === panel && body.action === 'overview') return reply({ state: 'overview', version: 'test',
        authorization: 'authorized', groups: ['companies', 'agents', 'connections'], companies: [org, second] })
      if (path === panel && body.action === 'scope') return reply({ state: 'scope', company: body.company, roles: ['general'],
        agents: [], providers: [], connections: [], localModels: [row], native: false, models: [], efforts: [],
        issues: [], runs: [], adapters: ['process'] })
      sent.push({ path, body })
      if (path === '/api/qwen') {
        if (body.action === 'add') status.launchers = [row]
        if (body.action === 'remove') status.launchers = []
        if (body.action === 'start') Object.assign(status, { state: 'ready', can_start: false, can_stop: true,
          models: [model], slots: { total: 1, busy: 0 } })
        if (body.action === 'stop') Object.assign(status, { state: 'offline', can_start: true, can_stop: false })
        return reply({ state: 'confirmed' })
      }
      return reply({ state: 'added' })
    }
    if (path.startsWith('/api/')) return route.fulfill({ json: { ok: true, result: fixture[path] || {} } })
    const file = assets.get(path === '/' ? 'index.html' : path.slice(1))
    if (!file) return route.fulfill({ status: 404 })
    const contentType = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' :
      path.endsWith('.svg') ? 'image/svg+xml' : 'text/html'
    return route.fulfill({ contentType, body: Buffer.from(file.type === 'chunk' ? file.code : file.source) })
  })
  const button = name => page.getByRole('button', { name, exact: true })
  const shot = async name => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    if (process.env.PANEL_SHOTS) await page.screenshot({path: process.env.PANEL_SHOTS + '/' + width + '-' + theme + '-' + name + '.png'})
  }
  await page.goto(origin + '/#/extensions/qwen')
  await page.getByText('Dodaj pierwszy launcher', { exact: false }).waitFor()
  const drop = button('Przeciągnij .cmd lub wybierz plik')
  assert.equal(await drop.count(), 0)
  const transfer = await page.evaluateHandle(({ entry, data }) => {
    const value = new DataTransfer()
    value.items.add(new File([data], entry))
    return value
  }, { entry, data })
  await page.getByText('Modele lokalne', { exact: true }).dispatchEvent('drop', { dataTransfer: transfer })
  assert.equal(await drop.count(), 0)
  await button('Dodaj launcher').tap()
  await page.getByRole('dialog', { name: 'Dodaj launcher' }).getByRole('button', { name: 'Przeciągnij .cmd lub wybierz plik' }).waitFor()
  await drop.dispatchEvent('drop', { dataTransfer: transfer })
  const input = page.getByLabel('Nazwa modelu')
  await input.waitFor()
  await page.getByText('C:\\AI\\launcher\\' + entry, { exact: false }).waitFor()
  assert.equal(await input.inputValue(), model)
  await input.fill(row.name)
  await shot('dodaj-launcher')
  assert.deepEqual(sent, [])
  await button('Dodaj do listy').tap()
  await button('Dodaj do Paperclip').waitFor()
  await drop.waitFor({ state: 'detached' })
  await page.getByText(row.name, { exact: true }).dispatchEvent('drop', { dataTransfer: transfer })
  assert.equal(await drop.count(), 0)
  assert.equal(await page.locator('input[type="file"][accept=".cmd"]').count(), 0)
  assert.deepEqual(sent.pop(), { path: '/api/qwen', body: { action: 'add', revision: candidate.revision, name: row.name, model } })
  await shot('llama')
  await button('Uruchom').tap()
  await button('Zatrzymaj serwer').waitFor()
  assert.deepEqual(sent.pop(), { path: '/api/qwen', body: { action: 'start', id: row.id } })
  await button('Zatrzymaj serwer').tap()
  await button('Zatrzymaj').tap()
  await button('Zatrzymaj serwer').waitFor({ state: 'hidden' })
  assert.deepEqual(sent.pop(), { path: '/api/qwen', body: { action: 'stop' } })
  // Closing a console outside DevStack is a read-only transition, even without focus.
  Object.assign(status, { state: 'loading', can_start: false, models: [], launcher_id: row.id })
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await page.getByText('Ładowanie modelu', { exact: true }).waitFor()
  assert.ok(await button('Uruchom').isDisabled())
  Object.assign(status, { state: 'offline', can_start: true, launcher_id: null })
  await page.getByText('Wyłączony lub niedostępny', { exact: true }).waitFor({ timeout: 4500 })
  assert.ok(await button('Uruchom').isEnabled())
  assert.deepEqual(sent, [])
  await button('Dodaj do Paperclip').tap()
  const name = page.getByLabel('Nazwa agenta')
  await name.waitFor()
  assert.ok(page.url().endsWith('#/extensions/local-ai'))
  assert.equal(await name.inputValue(), row.name)
  await shot('agent-lokalny')
  await name.fill('Mój agent')
  await page.getByLabel('Organizacja Paperclip').selectOption(second.id)
  await page.getByRole('dialog').getByText(/Studio · Krok/).waitFor()
  assert.equal(await name.inputValue(), 'Mój agent')
  for (let i=0; i<4; i++) await button('Dalej').tap()
  await page.getByRole('dialog').getByText(model, { exact: true }).waitFor()
  assert.deepEqual(sent, [])
  await button('Utwórz agenta').tap()
  await name.waitFor({ state: 'hidden' })
  assert.deepEqual(sent.pop(), { path: panel, body: { action: 'llama', launcher: row.id, name: 'Mój agent',
    company: second.id, companyRevision: second.revision } })
  await page.goto(origin + '/#/extensions/qwen')
  await button('Usuń ' + row.name).tap()
  await button('Anuluj').tap()
  assert.deepEqual(sent, [])
  await button('Usuń ' + row.name).tap()
  await button('Usuń wpis').tap()
  await page.getByText('Dodaj pierwszy launcher', { exact: false }).waitFor()
  assert.deepEqual(sent, [{ path: '/api/qwen', body: { action: 'remove', id: row.id } }])
  await button('Dodaj launcher').tap()
  await page.getByLabel('Launcher na komputerze').selectOption(candidate.revision)
  assert.equal(await input.inputValue(), model)
  assert.deepEqual(errors, [])
  await context.close()
}

async function main() {
  const { build } = await import('vite')
  const bundle = await build({ build: { write: false } })
  const assets = new Map(bundle.output.map(file => [file.fileName, file]))
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true })
  try {
    for (const width of [320,390,1024,1440]) for (const theme of ['dark','light']) {
      await check(browser, assets, width, theme)
      console.log('PASS llama.cpp and Process', width, theme)
    }
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
