import { useCallback, useEffect, useRef, useState } from 'react'
import { request } from './api'
import { isPaperclipProjectId, nativeDirectory, nativeOrganizationOutcome, paperclipPanelUrl, type NativeDirectory,
  type NativeOrganization, type PaperclipCompany } from './paperclip-panel'
import { inform } from '@/components/ui/toast'

export type Company = PaperclipCompany & {
  owned: boolean; status: string; description: string | null; approval: boolean; projects: number; agents: number
}
export type Account = {
  draftAdapters?: string[]; id: string; revision: string; name: string; scope: 'personal' | 'shared'; status: string; method: string
  available: boolean; provider: string; slug: string; manage: boolean; default: boolean; routed: boolean
}
export type Provider = {
  draftAdapters?: string[]; slug: string; name: string; key: string; method: string; provider: string; scopes: string[]; direct: boolean
}
export type LocalModel = { id: string; name: string; model: string }
export type Agent = {
  harness?: string | null
  id: string; revision: string; name: string; role: string; title: string | null; manager: string | null; budget: number
  status: string; lifecycle: string; failed: boolean; owner: boolean; draft: boolean; codex: boolean
  adapter: string; provider?: string; model?: string; method?: string; mode?: string; connection?: string; environment?: string
}
export type RunInfo = { id: string; agent: string; started?: string; status: string; workspaceError: boolean }
export type Scope = {
  state: 'scope'; company: string; providers: Provider[]; connections: Account[]; agents: Agent[]; roles: string[]
  localModels?: LocalModel[]; runnerDrafts?: string[]; draftAdapters?: string[]; adapters: string[]; models: string[]; efforts: string[]; native: boolean; issues: string[]; runs: RunInfo[]
}
type Overview = {
  state: 'overview'; version: string | null; authorization: string; groups: string[]; companies: Company[]
}
type Result = { state: string; company?: string }
type Command = { action: string; [key: string]: unknown }

export const messages: Record<string, string> = {
  ready: 'Paperclip potwierdził kwalifikację agenta.',
  confirmed: 'Potwierdzono zmianę w Paperclip.',
  added: 'Dodano agenta Process. Sprawdź kwalifikację na liście agentów.',
  existing: 'Agent Process dla tego modelu jest już w tej organizacji.',
  approval: 'Zatrudnienie czeka na zatwierdzenie.',
  approval_missing: 'Brakuje wniosku o zatrudnienie. Sprawdź zatwierdzenia w Paperclip. Nie twórz drugiego agenta.',
  preparing: 'Paperclip przygotowuje wykonawcę.',
  verifying: 'Paperclip sprawdza model i środowisko.',
  paused: 'Agent jest wstrzymany.',
  pausing: 'Paperclip wstrzymuje agenta.',
  resuming: 'Paperclip wznawia agenta.',
  failed: 'Kwalifikacja wymaga uwagi. Otwórz szczegóły w Paperclip.',
  saved: 'Zapisano wstrzymany szkic w Paperclip. Kwalifikacja nie została uruchomiona.',
  draft: 'Paperclip zapisał szkic. Dokończ jego konfigurację zamiast tworzyć kolejnego agenta.',
  offline: 'Brak połączenia z Paperclip.',
  connect: 'Połącz konto właściciela Paperclip.',
  denied: 'Brak uprawnień właściciela. Sprawdź autoryzację i członkostwo.',
  incompatible: 'Nie potwierdzono zgodności API. Sprawdź ustawienia integracji.',
  blocked: 'Operacja zablokowana. Sprawdź podłączenie organizacji, środowisko i blokadę lokalną.',
  unsupported: 'Taka konfiguracja nie jest obsługiwana przez integrację.',
  invalid: 'Sprawdź dane formularza.',
  connection: 'Wybrane połączenie jest niedostępne lub niezgodne z adapterem.',
  ambiguous: 'Połączenia mają takie same nazwy. Zmień nazwę jednego z nich przed wyborem.',
  mapped: 'Sprawdź powiązania projektów i odłącz organizację od Native.',
  conflict: 'Wpis już istnieje lub konfiguracja się zmieniła. Sprawdź aktualną listę.',
  busy: 'Operacja w toku. Poczekaj na jej zakończenie.',
  stale: 'Dane zmieniły się. Odśwież widok przed kolejną zmianą.',
  unconfirmed: 'Nie potwierdzono wyniku. Sprawdź listę i ewentualny szkic przed kolejnym zapisem.',
}
export const message = (state: string) => Object.hasOwn(messages, state) ? messages[state] : messages.unconfirmed
export const methodName = (value?: string) => value === 'subscription' ? 'Subskrypcja' : value === 'api_key' ? 'API Key' : '—'
export const scopeName = (account: Account) => account.scope === 'shared' ? 'Organizacja' : 'Osobiste'
export const companyUrl = (company: Company) => paperclipPanelUrl + encodeURIComponent(company.prefix) + '/'
export const labelOf = (item: Account) => item.name + ' · ' + scopeName(item)
export const outcomes = ['saved', 'confirmed', 'added', 'existing', 'ready', 'approval', 'preparing', 'verifying', 'paused', 'pausing', 'resuming']
export function command(csrf: string, body: Command, signal = AbortSignal.timeout(30000)) {
  return request<Result>('POST', '/api/paperclip/admin/panel', csrf, body, signal)
}
function failure(error: unknown) {
  return error && typeof error === 'object' && 'status' in error && error.status === 403 ? 'denied' : 'unconfirmed'
}

// A malformed administrative response must never take down the local Stop UI.
const text = (value: unknown) => typeof value === 'string'
const strings = (list: unknown): list is string[] => Array.isArray(list) && list.every(text)
const optional = (value: unknown) => value == null || text(value)
const adaptersValid = (value: unknown) => value === undefined || strings(value)
const stamp = (value: unknown) => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
function isOverview(reply: Result): reply is Overview {
  const view = reply as Overview
  return view.state === 'overview' && optional(view.version) && strings(view.groups) &&
    ['authorized', 'connect', 'denied'].includes(view.authorization) &&
    Array.isArray(view.companies) && view.companies.every(c => c && isPaperclipProjectId(c.id) &&
      stamp(c.revision) && text(c.name) && text(c.prefix) && text(c.status) && optional(c.description) &&
      typeof c.owned === 'boolean' && Number.isInteger(c.agents) && Number.isInteger(c.projects))
}
function isScope(reply: Result): reply is Scope {
  const view = reply as Scope
  return view.state === 'scope' && (view.localModels === undefined || (Array.isArray(view.localModels) &&
    view.localModels.every(m => m && stamp(m.id) && text(m.name) && text(m.model)))) && adaptersValid(view.draftAdapters) && typeof view.native === 'boolean' &&
    adaptersValid(view.runnerDrafts) && [view.issues, view.roles, view.models, view.efforts, view.adapters].every(strings) &&
    Array.isArray(view.connections) && view.connections.every(a => a && isPaperclipProjectId(a.id) &&
      stamp(a.revision) && adaptersValid(a.draftAdapters) && [a.name, a.provider, a.slug, a.scope, a.method, a.status].every(text)) &&
    Array.isArray(view.providers) && view.providers.every(p => p && strings(p.scopes) && adaptersValid(p.draftAdapters) &&
      [p.slug, p.key, p.name, p.provider, p.method].every(text)) &&
    Array.isArray(view.agents) && view.agents.every(a => a && isPaperclipProjectId(a.id) &&
      stamp(a.revision) && [a.name, a.role, a.status, a.lifecycle, a.adapter].every(text) &&
      [a.provider, a.title, a.environment, a.model, a.method, a.mode, a.harness].every(optional)) &&
    Array.isArray(view.runs) && view.runs.every(r => r && isPaperclipProjectId(r.id) &&
      isPaperclipProjectId(r.agent) && optional(r.started) && text(r.status))
}

export function adapterName(adapter: string) {
  const name = adapter.replace(/_local$/, '').replaceAll('_', ' ')
  return name === 'opencode' ? 'OpenCode' : name.charAt(0).toUpperCase() + name.slice(1)
}

export function useDraftModels(csrf: string, company: string, adapter?: string) {
  const [inventory, setInventory] = useState<{ adapter: string; models?: string[] }>()
  const [revision, retry] = useState(0)
  useEffect(() => {
    setInventory(undefined)
    if (!adapter) return
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(29000)])
    void command(csrf, { action: 'models', company, adapter }, signal).then(reply => {
      if (controller.signal.aborted) return
      if (reply.state === 'models' && reply.company === company && 'adapter' in reply && reply.adapter === adapter &&
          'models' in reply && strings(reply.models)) setInventory({ adapter, models: reply.models })
      else setInventory({ adapter })
    }).catch(() => { if (!controller.signal.aborted) setInventory({ adapter }) })
    return () => controller.abort()
  }, [csrf, company, adapter, revision])
  const current = inventory?.adapter === adapter ? inventory : undefined
  return { models: current?.models, failed: !!current && !current.models, refresh: () => retry(i => i + 1) }
}

export function usePaperclipAdmin(csrf: string) {
  const [overview, setOverview] = useState<Overview>()
  const [directory, setDirectory] = useState<NativeDirectory>()
  const [scope, setScope] = useState<Scope>()
  const [error, setError] = useState('')
  const [scopeError, setScopeError] = useState('')
  const [selected, setSelected] = useState('')
  const [notice, setNotice] = useState('')
  const [pending, setPending] = useState(false)
  const [epoch, setEpoch] = useState(0)
  const [reloadScope, setReloadScope] = useState(0)
  const [poll, setPoll] = useState(0)
  const lock = useRef(false)
  const refresh = () => setEpoch(i => i + 1)
  const refreshScope = useCallback(() => setReloadScope(i => i + 1), [])
  const company = overview?.companies.find(c => c.id === selected)
  const current = scope?.company === selected && company?.owned ? scope : undefined
  useEffect(() => {
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)])
    void command(csrf, { action: 'overview' }, signal).then(reply => {
      if (controller.signal.aborted) return
      if (!isOverview(reply)) { setError(reply.state || 'unconfirmed'); return }
      setError('')
      const result = reply
      setOverview(result)
      setSelected(id => result.companies.some(c => c.id === id) ? id :
        result.companies.find(c => c.owned && c.status === 'active')?.id ?? result.companies[0]?.id ?? '')
    }).catch(e => { if (!controller.signal.aborted) { setError(failure(e)) } })
    void request('GET', '/api/paperclip/admin/organizations', undefined, undefined, signal)
      .then(reply => { if (!controller.signal.aborted) setDirectory(nativeDirectory(reply)) })
      .catch(e => { if (!controller.signal.aborted) setDirectory({ state: failure(e) }) })
    return () => controller.abort()
  }, [epoch, csrf])

  useEffect(() => {
    if (!company?.owned) { setScope(undefined); return }
    const controller = new AbortController()
    if (scope?.company !== company.id) setScopeError('')
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(25000)])
    void command(csrf, { action: 'scope', company: company.id }, signal).then(reply => {
      if (controller.signal.aborted) return
      if (isScope(reply) && reply.company === company.id) {
        setScope(reply)
        setScopeError('')
      } else setScopeError(reply.state || 'unconfirmed')
    }).catch(e => { if (!controller.signal.aborted) { setScopeError(failure(e)) } })
    return () => controller.abort()
  }, [company, csrf, reloadScope])

  useEffect(() => {
    const back = () => { if (!document.hidden && !lock.current) refreshScope() }
    window.addEventListener('focus', back)
    return () => window.removeEventListener('focus', back)
  }, [])
  useEffect(() => {
    if (poll <= 0) return
    const id = setTimeout(() => { refreshScope(); setPoll(i => i - 1) }, 3000)
    return () => clearTimeout(id)
  }, [poll])

  function select(id: string) {
    setNotice('')
    setPoll(0)
    setSelected(id)
  }
  function report(state: string) {
    // Successful lifecycle messages describe the instant of the response.
    // Keep the roster authoritative when subsequent reads advance the state.
    setNotice(outcomes.includes(state) ? '' : state)
    if (outcomes.includes(state)) inform(message(state))
    setPoll(['unconfirmed', 'preparing', 'verifying', 'approval_missing', 'added', 'pausing', 'resuming'].includes(state) ? 3 : 0)
    refresh()
  }
  async function submit(body: Command, org?: Company): Promise<Result> {
    if (lock.current) return { state: 'busy' }
    if (error || (org && scopeError && !['archive', 'company-edit'].includes(body.action))) {
      return { state: error || scopeError }
    }
    lock.current = true
    setPending(true)
    try {
      const result = await command(csrf, org ? { ...body, company: org.id, companyRevision: org.revision } : body)
      if (result.state === 'confirmed' && result.company) setSelected(result.company)
      report(result.state)
      return result
    } catch (e) {
      const state = failure(e)
      report(state)
      return { state }
    } finally { lock.current = false; setPending(false) }
  }
  async function enroll(org: NativeOrganization, revision: string, action: 'attach' | 'detach') {
    if (lock.current) return
    lock.current = true
    setPending(true)
    try {
      const outcome = nativeOrganizationOutcome(await request('POST', '/api/paperclip/admin/organizations',
        csrf, { action, company: org.id, company_revision: org.revision, revision }, AbortSignal.timeout(30000)))
      report(outcome)
    } catch (e) { report(failure(e)) }
    finally { lock.current = false; setPending(false) }
  }
  return { csrf, overview, directory, scope: current, company, pending, error, scopeError, notice, select,
    setNotice, refresh, refreshScope, submit, enroll, report }
}

export type Admin = ReturnType<typeof usePaperclipAdmin>
