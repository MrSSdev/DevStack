import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { AiPanel, AgentSessions, ProjectAccess, ProviderModelStatus } =
  await server.ssrLoadModule('/src/components/ai-panel/index.tsx')
const { HistoryCard } = await server.ssrLoadModule('/src/components/ai-panel/agent-sessions.tsx')
const ready = value => ({ state: 'ready', value })
const render = (component, props) => renderToStaticMarkup(createElement(component, props))

const projectAccess = {
  agents: [{ id: 'agent-a', name: 'Agent A' }, { id: 'agent-b', name: 'Agent B' }],
  selectedAgentId: 'agent-a',
  onAgentChange() {},
  projects: ready([{ id: 'project-a', name: 'Projekt A', access: ready('read-only'),
    developerAvailable: true, availableServices: [] }]),
  selectedProjectId: 'project-a',
  onProjectChange() {},
  onRequestProfileChange() {},
}
const session = { id: 'session-a', agentName: 'Agent A', projectName: 'Projekt A' }

test('renders labeled sections and distinguishes unavailable reads from confirmed empty lists', () => {
  const panel = render(AiPanel, {
    status: createElement(ProviderModelStatus, { providers: { state: 'offline' } }),
    projectAccess: createElement(ProjectAccess, { ...projectAccess, projects: { state: 'loading' } }),
    agentSessions: { sessions: ready([]) },
  })
  for (const label of ['Panel AI', 'Dostawcy i modele', 'Dostęp do projektu', 'Aktywne wykonania']) {
    assert.match(panel, new RegExp(label))
  }
  assert.match(panel, /role="status"[^>]*>Poza siecią/)
  assert.match(panel, /role="status"[^>]*>Odczytywanie…/)
  assert.match(panel, /Brak aktywnych sesji/)
  assert.doesNotMatch(panel, /Odśwież historię/)
  assert.match(render(HistoryCard, {}), /aria-label="Historia".*Odśwież historię/)
  assert.doesNotMatch(panel, /Brak dostawców|Brak projektów|Zatrzymaj sesję/)
  assert.match(render(ProviderModelStatus, { providers: ready([]) }), /Brak dostawców/)
  assert.match(render(ProjectAccess, { ...projectAccess, projects: ready([]) }), /Brak projektów/)
  assert.match(render(AgentSessions, { sessions: { state: 'unknown' } }), /Stan nieznany/)
  assert.match(render(AgentSessions, { sessions: { state: 'error' } }), /role="alert"/)
})

test('separates ready providers from their model inventory and model availability', () => {
  const html = render(ProviderModelStatus, { providers: ready([
    { id: 'a', name: 'Dostawca A', state: 'ready', models: ready([
      { id: 'one', name: 'Model A', state: 'ready' },
      { id: 'two', name: 'Model B', state: 'unknown' },
      { id: 'three', name: 'Model C', state: 'error', message: '<nieudany odczyt>' },
    ]) },
    { id: 'b', name: 'Dostawca B', state: 'ready', models: ready([]) },
    { id: 'c', name: 'Dostawca C', state: 'offline' },
    { id: 'd', name: 'Dostawca D', state: 'ready', models: { state: 'loading' } },
  ]) })
  assert.match(html, /aria-label="Modele"/)
  assert.match(html, /Model A.*Gotowe.*Model B.*Stan nieznany.*Model C.*Błąd odczytu/)
  assert.match(html, /role="alert"[^>]*>&lt;nieudany odczyt&gt;/)
  assert.match(html, /Dostawca B.*Brak modeli u tego dostawcy/)
  assert.match(html, /Dostawca C.*Poza siecią/)
  assert.match(html, /Dostawca D.*Odczytywanie…/)
})

test('renders exactly the supported profiles and leaves the confirmed profile unchanged while pending', () => {
  const html = render(ProjectAccess, {
    ...projectAccess,
    projects: ready([{
      ...projectAccess.projects.value[0], profileChange: { state: 'pending', profile: 'developer' },
    }]),
  })
  assert.deepEqual([...html.matchAll(/type="radio"[^>]* value="([^"]+)"/g)].map(([, value]) => value),
    ['none', 'read-only', 'developer'])
  assert.match(html, /Potwierdzony profil.*?>Tylko odczyt</)
  assert.match(html, /<select[^>]*>.*<option value="agent-a" selected="">Agent A<\/option><option value="agent-b">Agent B<\/option>/)
  assert.doesNotMatch(html, /type="checkbox"/)
  assert.match(html, /<fieldset disabled=""/)
  assert.match(html, /Oczekiwanie na potwierdzenie profilu „Deweloper”/)
  assert.doesNotMatch(render(ProjectAccess, { ...projectAccess, selectedProjectId: 'removed-project' }), /Potwierdzony profil|Zleć zmianę/)
  assert.doesNotMatch(render(ProjectAccess, { ...projectAccess, onRequestProfileChange: undefined }), /Zleć zmianę/)
})

test('displays confirmed Developer services and the unavailable integrations', () => {
  const html = render(ProjectAccess, { ...projectAccess, projects: ready([{
    ...projectAccess.projects.value[0], access: ready('developer'),
    availableServices: ['dependencies', 'browser'], services: ['dependencies'],
  }]) })
  assert.match(html, /type="checkbox"[^>]*checked=""[^>]*>Pobieranie publicznych zależności/)
  assert.match(html, /type="checkbox"[^>]*disabled=""[^>]*>Prywatna poczta testowa \(niedostępna\)/)
  assert.match(html, /Niedostępne: uwierzytelniony odczyt GitHub, zapis GitHub i zewnętrzne API/)
})

test('a broken Developer workspace keeps the confirmed profile and Read-only option visible', () => {
  const html = render(ProjectAccess, { ...projectAccess, projects: ready([{
    ...projectAccess.projects.value[0], access: ready('developer'), developerAvailable: false,
    services: ['browser'],
  }]) })
  const radios = [...html.matchAll(/<input type="radio"[^>]*>/g)].map(([input]) => input)
  assert.doesNotMatch(radios[1], /disabled/)
  assert.match(radios[2], /disabled=""/)
  assert.match(radios[2], /checked=""/)
  assert.match(html, /Potwierdzony profil.*?>Deweloper</)
  assert.match(html, /Sprawdź publikację DevStack Tools/)
  assert.match(html, /Zarządzana przeglądarka \(przyznana, obecnie niedostępna\)/)
})

test('gates stop by session state and host-provided stop capability', () => {
  function withStop(state, stop) {
    return render(AgentSessions, { onRequestStop() {}, sessions: ready([{ ...session, state, stop }]) })
  }
  assert.match(withStop('running', { state: 'available' }), /aria-haspopup="dialog".*Zatrzymaj sesję/)
  for (const state of ['finished', 'failed', 'unknown', 'stopping']) {
    assert.doesNotMatch(withStop(state, { state: 'available' }), /Zatrzymaj sesję/)
  }
  const pending = withStop('running', { state: 'pending' })
  assert.match(pending, /Działa.*Oczekiwanie na potwierdzenie zatrzymania/)
  assert.doesNotMatch(pending, /Zatrzymaj sesję|Zakończona/)
  assert.match(withStop('recovery_required', { state: 'error', canRetry: true }), /role="alert".*Zatrzymaj sesję/)
  assert.doesNotMatch(withStop('running', { state: 'error', canRetry: false }), /Zatrzymaj sesję/)
})
