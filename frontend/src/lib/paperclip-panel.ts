import type { AccessProfile } from '@/components/ai-panel/project-access'

export const paperclipPanelUrl = 'https://paperclip.local/'

export const paperclipRoutes = {
  state: '/api/paperclip/admin/state',
  history: '/api/paperclip/admin/state?view=history',
  access: '/api/paperclip/admin/access',
  stop: '/api/paperclip/admin/stop',
  maintenance: '/api/paperclip/admin/maintenance',
  mapping: '/api/paperclip/admin/mapping',
} as const

export const paperclipServices = ['dependencies', 'browser', 'private_mail', 'mariadb'] as const
export type PaperclipService = typeof paperclipServices[number]
export type PaperclipCap = { profile: AccessProfile; revision: string; services?: readonly PaperclipService[] }
type Consent = 'on' | 'off'
type PaperclipServiceState = {
  consent: Consent | 'unknown'
  supported: boolean | null
  effective: 'active' | 'inactive' | 'unknown'
  set_consent: [] | [Consent]
}
export type PaperclipProject = {
  paperclip_company_id?: string
  project_id: string
  name: string
  cap: PaperclipCap | null
  access: { state: 'confirmed'; profile: AccessProfile } | { state: 'unknown' | 'recovery_required' }
  set_cap_profiles: AccessProfile[]
  native_grant?: 'inactive' | 'authorized' | 'unknown'
  browser?: unknown
  private_mail?: unknown
  native_workspace?: boolean
  dependencies?: unknown
  mariadb?: unknown
}
export type RunTarget = Readonly<{ project_id: string | null; session_id: string; run_id: string }>
export type PaperclipRun = RunTarget & { state: 'starting' | 'running' | 'stopping' | 'recovery_required'; can_stop: boolean
  profile?: unknown; executor?: unknown }
export type ProjectCapChange = Readonly<{ project_id: string; previous_revision: string } & (
  { profile: AccessProfile; services?: never; activation_revision?: never } |
  { profile: 'developer'; services: readonly PaperclipService[]; activation_revision?: never } |
  { profile: 'read-only' | 'developer'; services?: never; activation_revision: string }
)>
export type AdmissionChange = Readonly<{ action: 'enable' | 'disable'; previous_revision: string }>
export type MappingChange = Readonly<{ project_id: string; paperclip_project_id: string | null; paperclip_company_id?: string; previous_revision: string }>
export type PaperclipMapping = Readonly<{ revision: string; needs_revoke: boolean; projects: readonly {
  project_id: string; name: string; paperclip_project_id: string | null; paperclip_company_id?: string; needs_revoke?: boolean
}[] }>
export type PaperclipSnapshot = {
  owner_recovery_available?: unknown

  mapping?: unknown
  admission?: unknown
  integration: { state: 'blocked' | 'unknown' | 'verified'; reason?: unknown; channel?: unknown; channels?: unknown }
  projects: PaperclipProject[]
  active: { state: 'confirmed'; runs: PaperclipRun[] } | { state: 'unknown' }
}

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
export function paperclipOwnerRecoveryAvailable(snapshot: PaperclipSnapshot | undefined): boolean {
  return snapshot?.owner_recovery_available === true
}

export function confirmsPaperclipOwnerRecovery(value: unknown): boolean {
  return record(value) && Object.keys(value).length === 2 && value.ok === true &&
    record(value.result) && Object.keys(value.result).length === 1 && value.result.state === 'confirmed'
}

const nonempty = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
const localId = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)
const runId = (value: unknown): value is string =>
  typeof value === 'string' && value !== '00000000-0000-0000-0000-000000000000' &&
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)
export const isPaperclipProjectId = runId

export function paperclipSessionAccess(profile: unknown) {
  return profile === 'developer' ? 'Odczyt i zapis' : profile === 'read-only' ? 'Tylko odczyt' : 'Nieznany'
}

export const settlementLabels = {
  stopped: 'Zakończono lokalne wykonanie',
  revoked: 'Cofnięto dostęp',
  'timed-out': 'Upłynął czas wykonania',
  'probe-failed': 'Kontrola wykonania nie powiodła się',
  passed: 'Potwierdzono operację lokalną',
  recovery_required: 'Wymaga odzyskania',
}
type HistoricalSession = RunTarget & { profile: 'developer' | 'read-only' } & (
  { outcome: 'recovery_required' } |
  { outcome: Exclude<keyof typeof settlementLabels, 'recovery_required'>; recorded_at: number }
)
export type PaperclipHistory = { sessions: HistoricalSession[] }
export function isPaperclipHistory(value: unknown): value is PaperclipHistory {
  return record(value) && Object.keys(value).length === 1 && Array.isArray(value.sessions) &&
    value.sessions.every(row => record(row) && sessionScope(row) && localId(row.session_id) &&
      runId(row.run_id) && (row.profile === 'developer' || row.profile === 'read-only') &&
      typeof row.outcome === 'string' && Object.hasOwn(settlementLabels, row.outcome) &&
      (row.outcome === 'recovery_required' ? Object.keys(row).length === 5 :
        Object.keys(row).length === 6 && typeof row.recorded_at === 'number' && Number.isSafeInteger(row.recorded_at) &&
        row.recorded_at > 0 && row.recorded_at <= 8640000000000000)) &&
    distinct(value.sessions.map(row => row.run_id))
}

export function paperclipMapping(snapshot: PaperclipSnapshot | undefined): PaperclipMapping | undefined {
  if (paperclipAdmission(snapshot)?.mode !== 'off' || snapshot?.active.state !== 'confirmed' || snapshot.active.runs.length) return
  const mapping = snapshot.mapping
  if (!record(mapping) || typeof mapping.revision !== 'string' || !/^[0-9a-f]{64}$/.test(mapping.revision) ||
      typeof mapping.needs_revoke !== 'boolean' || !Array.isArray(mapping.projects) ||
      !mapping.projects.every(item => record(item) && localId(item.project_id) && nonempty(item.name) &&
        (item.paperclip_company_id === undefined || runId(item.paperclip_company_id)) &&
        (item.needs_revoke === undefined || typeof item.needs_revoke === 'boolean') &&
        (item.paperclip_project_id === null || isPaperclipProjectId(item.paperclip_project_id))) ||
      !distinct(mapping.projects.map(item => item.project_id))) return
  return { revision: mapping.revision, needs_revoke: mapping.needs_revoke, projects: mapping.projects }
}

export function confirmsMapping(value: unknown, change: MappingChange): boolean {
  return record(value) && value.state === 'confirmed' && value.project_id === change.project_id &&
    value.paperclip_project_id === change.paperclip_project_id && value.paperclip_company_id === change.paperclip_company_id
}

const profile = (value: unknown): value is AccessProfile =>
  value === 'none' || value === 'read-only' || value === 'developer'
const cap = (value: unknown): value is PaperclipCap => record(value) && profile(value.profile) && nonempty(value.revision)
const distinct = (values: readonly unknown[]) => new Set(values).size === values.length

function sameSelection(value: unknown, selection: readonly PaperclipService[]) {
  return Array.isArray(value) && value.length === selection.length && selection.every((item, index) => value[index] === item)
}

function serviceSelection(value: unknown): value is readonly PaperclipService[] {
  return Array.isArray(value) &&
    sameSelection(value, paperclipServices.filter(service => value.includes(service)))
}

function serviceState(value: unknown): value is PaperclipServiceState {
  return record(value) && (value.consent === 'on' || value.consent === 'off' || value.consent === 'unknown') &&
    (value.supported === null || typeof value.supported === 'boolean') &&
    (value.effective === 'active' || value.effective === 'inactive' || value.effective === 'unknown') &&
    Array.isArray(value.set_consent) && (value.set_consent.length === 0 || (value.set_consent.length === 1 &&
      (value.set_consent[0] === 'on' || value.set_consent[0] === 'off')))
}

function project(value: unknown): value is PaperclipProject {
  if (!record(value) || !localId(value.project_id) || !nonempty(value.name) ||
      (value.paperclip_company_id !== undefined && !runId(value.paperclip_company_id)) ||
      (value.cap !== null && !cap(value.cap)) || !record(value.access) ||
      !Array.isArray(value.set_cap_profiles) || !value.set_cap_profiles.every(profile) || !distinct(value.set_cap_profiles)) return false
  if (value.native_grant !== undefined && value.native_grant !== 'inactive' &&
      value.native_grant !== 'authorized' && value.native_grant !== 'unknown') return false
  const access = value.access
  return access.state === 'unknown' || access.state === 'recovery_required' || (access.state === 'confirmed' && profile(access.profile))
}

function sessionScope(value: Record<string, unknown>) {
  return localId(value.project_id) || (value.project_id === null && value.profile === 'read-only')
}

function run(value: unknown): value is PaperclipRun {
  return record(value) && sessionScope(value) && localId(value.session_id) && runId(value.run_id) &&
    typeof value.can_stop === 'boolean' &&
    (value.state === 'starting' || value.state === 'running' || value.state === 'stopping' || value.state === 'recovery_required')
}

export function isPaperclipSnapshot(value: unknown): value is PaperclipSnapshot {
  if (!record(value) || !record(value.integration) || !record(value.active) || !Array.isArray(value.projects) ||
      !value.projects.every(project) || !distinct(value.projects.map(item => item.project_id))) return false
  const { integration, active } = value
  if (integration.state !== 'blocked' && integration.state !== 'unknown' && integration.state !== 'verified') return false
  return active.state === 'unknown' || (active.state === 'confirmed' && Array.isArray(active.runs) &&
    active.runs.every(run) && distinct(active.runs.map(item => item.session_id)) && distinct(active.runs.map(item => item.run_id)))
}

// A recent channel heartbeat cannot attest an executing task.
export function paperclipExecutionObserved(snapshot: PaperclipSnapshot | undefined): boolean {
  return snapshot?.integration.state === 'verified' && snapshot.integration.reason !== 'disabled' &&
    snapshot.active.state === 'confirmed' && snapshot.active.runs.some(run => run.state === 'running')
}

export function paperclipExecutionState(snapshot: PaperclipSnapshot | undefined): 'running' | 'idle' | 'unknown' {
  if (paperclipExecutionObserved(snapshot)) return 'running'
  return snapshot?.active.state === 'confirmed' && snapshot.active.runs.length === 0 ? 'idle' : 'unknown'
}

export function paperclipAdmission(snapshot: PaperclipSnapshot | undefined):
  { mode: 'open' | 'draining' | 'off'; change?: AdmissionChange } | undefined {
  const state = snapshot?.admission
  if (!record(state) || !localId(state.revision) ||
      (state.mode !== 'open' && state.mode !== 'draining' && state.mode !== 'off')) return
  const { action, mode } = state
  if (action === null) return { mode }
  if ((action === 'enable' && mode === 'off') || (action === 'disable' && mode !== 'off')) {
    return { mode, change: { action, previous_revision: state.revision } }
  }
}

export function nativeGrantChange(snapshot: PaperclipSnapshot, project: PaperclipProject): ProjectCapChange | undefined {
  const { cap } = project
  const admission = snapshot.admission
  if (project.native_grant !== 'inactive' || !cap || !localId(cap.revision) || cap.profile === 'none' ||
      !record(admission) || admission.mode !== 'open' || !localId(admission.revision) ||
      snapshot.active.state !== 'confirmed' || snapshot.active.runs.some(run => run.project_id === project.project_id)) return
  return { project_id: project.project_id, previous_revision: cap.revision, profile: cap.profile,
    activation_revision: admission.revision }
}

export function confirmsNativeGrant(value: unknown, change: ProjectCapChange) {
  return typeof change.activation_revision === 'string' && record(value) && value.state === 'confirmed' &&
    value.project_id === change.project_id && cap(value.cap) && value.cap.profile === change.profile &&
    value.cap.revision === change.previous_revision && value.drain === 'not_required' && value.grant === 'authorized'
}

export function confirmsAdmission(value: unknown, change: AdmissionChange) {
  return record(value) && value.state === 'confirmed' && localId(value.revision) &&
    (change.action === 'enable' ? value.mode === 'open' && value.revision !== change.previous_revision : value.mode === 'off')
}

export function samePaperclipRun(left: RunTarget, right: RunTarget) {
  return left.project_id === right.project_id && left.session_id === right.session_id && left.run_id === right.run_id
}

const profileRank: Record<AccessProfile, number> = { none: 0, 'read-only': 1, developer: 2 }

export function capChangeNeedsDrain(previous: AccessProfile, next: AccessProfile) {
  return next === 'none' || profileRank[next] < profileRank[previous]
}

export function paperclipServiceState(project: PaperclipProject, integration: PaperclipSnapshot['integration'],
  service: PaperclipService) {
  const { cap } = project
  const observation = project[service]
  if (cap?.profile !== 'developer' || !localId(cap.revision) || !serviceSelection(cap.services) ||
      !serviceState(observation) || observation.consent !== (cap.services.includes(service) ? 'on' : 'off')) return
  const blocked = integration.state === 'blocked' || integration.reason === 'disabled'
  if (observation.effective === 'active' && (observation.consent !== 'on' || blocked)) return
  const [action] = observation.set_consent
  if ((action === 'on' && (blocked || observation.supported !== true)) ||
      (action === observation.consent && project.access.state !== 'recovery_required')) return
  const selection = action && paperclipServices.filter(item =>
    item === service ? action === 'on' : cap.services?.includes(item))
  if (selection && !serviceSelection(selection)) return
  const proposed = selection ?? cap.services
  if (project.native_workspace !== true && (proposed.includes('mariadb') || proposed.includes('dependencies')) &&
      (proposed.includes('browser') || proposed.includes('private_mail'))) return
  return { action, selection, consent: observation.consent, supported: observation.supported, effective: observation.effective }
}

export function selectedServiceChange(project: PaperclipProject, integration: PaperclipSnapshot['integration'],
  change: ProjectCapChange) {
  if (!serviceSelection(change.services)) return
  const matches = paperclipServices.flatMap(service => {
    const current = paperclipServiceState(project, integration, service)
    return current?.action && current.selection && sameSelection(change.services, current.selection)
      ? [{ service, action: current.action, consent: current.consent }] : []
  })
  if (matches.length === 1) return matches[0]
}

export function confirmsCapChange(value: unknown, change: ProjectCapChange, previous: AccessProfile,
  service?: { action: Consent; consent: Consent }) {
  if (!record(value) || value.state !== 'confirmed' || value.project_id !== change.project_id || !cap(value.cap) ||
      value.cap.profile !== change.profile) return false
  if (change.services) {
    return service !== undefined && localId(value.cap.revision) &&
      (service.action === service.consent || value.cap.revision !== change.previous_revision) &&
      sameSelection(value.cap.services, change.services) &&
      (value.drain === 'confirmed' || (service.action === 'on' && value.drain === 'not_required'))
  }
  return (change.profile === previous || value.cap.revision !== change.previous_revision) &&
    (value.drain === 'confirmed' || (!capChangeNeedsDrain(previous, change.profile) && value.drain === 'not_required'))
}

const outcomeLabels = {
  stopped: 'Zatrzymano uruchomienie', passed: 'Uruchomienie zakończone pomyślnie',
  revoked: 'Cofnięto dostęp w trakcie uruchomienia', 'timed-out': 'Upłynął limit czasu uruchomienia',
  'probe-failed': 'Uruchomienie zakończone niepowodzeniem',
}

export function confirmedStopOutcome(value: unknown, target: RunTarget) {
  if (!record(value) || value.settlement !== 'confirmed' || value.project_id !== target.project_id ||
      value.session_id !== target.session_id || value.run_id !== target.run_id || typeof value.outcome !== 'string' ||
      !Object.hasOwn(outcomeLabels, value.outcome)) return undefined
  return { stopped: value.outcome === 'stopped', label: outcomeLabels[value.outcome as keyof typeof outcomeLabels] }
}

export type PaperclipCompany = { id: string; name: string; prefix: string; revision: string }
export type PaperclipDirectory = { state: string; companies?: PaperclipCompany[] }
const directoryRevision = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)

function isCompanyList(rows: unknown): rows is PaperclipCompany[] {
  return Array.isArray(rows) && rows.every(row => record(row) && isPaperclipProjectId(row.id) &&
    nonempty(row.name) && typeof row.prefix === 'string' && /^[a-zA-Z0-9_-]{1,48}$/.test(row.prefix) &&
    directoryRevision(row.revision)) && distinct(rows.map(row => row.id))
}

export function companyDirectory(reply: PaperclipDirectory): PaperclipCompany[] | string {
  if (reply.state === 'connect') return 'Połącz konto właściciela Paperclip w ustawieniach udostępniania projektu.'
  if (reply.state === 'denied') return 'Brak uprawnień do odczytu organizacji Paperclip.'
  const rows = reply.companies
  if (reply.state !== 'ready' || !isCompanyList(rows)) return 'Nie potwierdzono listy organizacji Paperclip.'
  return rows.length ? rows : 'Brak dostępnych organizacji. Utwórz organizację w Paperclip.'
}

export type NativeOrganization = PaperclipCompany & {
  source: 'none' | 'manual' | 'project' | 'default'
  active: boolean
  mapped: boolean
}
type UnavailableDirectory = 'offline' | 'denied' | 'blocked' | 'connect' | 'unconfirmed'
export type NativeDirectory = { state: 'ready'; revision: string; companies: NativeOrganization[]; localOnly?: boolean } |
  { state: UnavailableDirectory }

function isNativeOrganization(row: PaperclipCompany & Partial<NativeOrganization>): row is NativeOrganization {
  return typeof row.active === 'boolean' && typeof row.mapped === 'boolean' &&
    ((row.source === 'none' && !row.mapped) || (row.source === 'project' && row.mapped) ||
      row.source === 'manual' || row.source === 'default')
}

export function nativeDirectory(reply: unknown): NativeDirectory {
  if (record(reply)) {
    const { state, revision, companies, localOnly } = reply
    if (state === 'ready' && directoryRevision(revision) && isCompanyList(companies) &&
        companies.every(isNativeOrganization) && distinct(companies.map(row => row.prefix.toUpperCase())) &&
        (localOnly === undefined || typeof localOnly === 'boolean') && (!localOnly || companies.every(row => !row.active))) {
      return { state, revision, companies, localOnly }
    }
    if (state === 'offline' || state === 'denied' || state === 'blocked' || state === 'connect') return { state }
  }
  return { state: 'unconfirmed' }
}

export function nativeOrganizationAction(row: NativeOrganization) {
  if (row.mapped) return
  if (row.source === 'none' && row.active) return 'attach'
  if (row.source === 'manual') return 'detach'
}

export function nativeOrganizationOutcome(reply: unknown) {
  if (record(reply) && Object.keys(reply).length === 1) {
    const { state } = reply
    if (state === 'confirmed' || state === 'stale' || state === 'busy' || state === 'mapped' ||
        state === 'offline' || state === 'denied' || state === 'blocked' || state === 'connect') return state
  }
  return 'unconfirmed'
}

export type AgentDraft = { id: string; name: string; role: string }
export type SubscriptionChoice = { label: string; mode: 'shared' | 'delegated' | 'responsible_user'; target: string; revision: string }
export type AgentSetupPreview = { name: string; role: string; model: string; approval: boolean; bound: boolean; choices: SubscriptionChoice[] }

export function agentDrafts(reply: unknown): AgentDraft[] | undefined {
  if (record(reply) && reply.state === 'drafts' && Array.isArray(reply.drafts) &&
      reply.drafts.every(row => record(row) && runId(row.id) && nonempty(row.name) && nonempty(row.role)) &&
      distinct(reply.drafts.map(row => row.id))) return reply.drafts
}

export function agentSetupPreview(reply: unknown, draft: AgentDraft): AgentSetupPreview | undefined {
  if (!record(reply) || reply.state !== 'preview') return
  const { name, role, model, approval, bound, choices } = reply
  if (name === draft.name && role === draft.role && nonempty(model) && typeof approval === 'boolean' &&
      typeof bound === 'boolean' && Array.isArray(choices) && choices.length && (!bound || choices.length === 1) &&
      choices.every(row => record(row) && nonempty(row.label) &&
        (row.mode === 'shared' || row.mode === 'delegated' || (bound && row.mode === 'responsible_user')) &&
        directoryRevision(row.target) && directoryRevision(row.revision)) && distinct(choices.map(row => row.target)) &&
      distinct(choices.map(row => row.mode + ':' + row.label))) {
    return { name, role, model, approval, bound, choices }
  }
}

const setupStates = ['ready', 'preparing', 'verifying', 'approval', 'approval_missing', 'failed', 'paused', 'draft', 'unconfirmed',
  'conflict', 'unsupported', 'connection', 'blocked', 'denied', 'offline', 'stale', 'busy'] as const
export type AgentSetupState = typeof setupStates[number]
export function agentSetupState(reply: unknown): AgentSetupState {
  return record(reply) && Object.keys(reply).length === 1 && setupStates.some(state => state === reply.state)
    ? reply.state as AgentSetupState : 'unconfirmed'
}
