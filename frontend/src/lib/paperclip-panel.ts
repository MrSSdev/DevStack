import type { AccessProfile } from '@/components/ai-panel/project-access'

export const paperclipRoutes = {
  state: '/api/paperclip/admin/state',
  access: '/api/paperclip/admin/access',
  stop: '/api/paperclip/admin/stop',
} as const

export type PaperclipCap = { profile: AccessProfile; revision: string }
type BrowserConsent = 'on' | 'off'
type BrowserSelection = readonly [] | readonly ['browser']
type PaperclipBrowser = {
  consent: BrowserConsent | 'unknown'
  effective: 'active' | 'inactive' | 'unknown'
  set_consent: [] | [BrowserConsent]
}
export type PaperclipProject = {
  project_id: string
  name: string
  cap: PaperclipCap | null
  access: { state: 'confirmed'; profile: AccessProfile } | { state: 'unknown' | 'recovery_required' }
  set_cap_profiles: AccessProfile[]
  browser?: unknown
}
export type RunTarget = Readonly<{ project_id: string; session_id: string; run_id: string }>
export type PaperclipRun = RunTarget & { state: 'starting' | 'running' | 'stopping' | 'recovery_required'; can_stop: boolean }
export type ProjectCapChange = Readonly<{ project_id: string; previous_revision: string } & (
  { profile: AccessProfile; services?: never } | { profile: 'developer'; services: BrowserSelection }
)>
export type PaperclipSnapshot = {
  integration: { state: 'blocked' | 'unknown' | 'verified'; reason?: unknown }
  projects: PaperclipProject[]
  active: { state: 'confirmed'; runs: PaperclipRun[] } | { state: 'unknown' }
}

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const nonempty = (value: unknown): value is string => typeof value === 'string' && value.trim().length > 0
const localId = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)
const runId = (value: unknown): value is string =>
  typeof value === 'string' && value !== '00000000-0000-0000-0000-000000000000' &&
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)
const profile = (value: unknown): value is AccessProfile =>
  value === 'none' || value === 'read-only' || value === 'developer'
const cap = (value: unknown): value is PaperclipCap => record(value) && profile(value.profile) && nonempty(value.revision)
const distinct = (values: readonly unknown[]) => new Set(values).size === values.length

function browserState(value: unknown): value is PaperclipBrowser {
  return record(value) && (value.consent === 'on' || value.consent === 'off' || value.consent === 'unknown') &&
    (value.effective === 'active' || value.effective === 'inactive' || value.effective === 'unknown') &&
    Array.isArray(value.set_consent) && (value.set_consent.length === 0 || (value.set_consent.length === 1 &&
      (value.set_consent[0] === 'on' || value.set_consent[0] === 'off')))
}

function project(value: unknown): value is PaperclipProject {
  if (!record(value) || !localId(value.project_id) || !nonempty(value.name) ||
      (value.cap !== null && !cap(value.cap)) || !record(value.access) ||
      !Array.isArray(value.set_cap_profiles) || !value.set_cap_profiles.every(profile) || !distinct(value.set_cap_profiles)) return false
  const access = value.access
  return access.state === 'unknown' || access.state === 'recovery_required' || (access.state === 'confirmed' && profile(access.profile))
}

function run(value: unknown): value is PaperclipRun {
  return record(value) && localId(value.project_id) && localId(value.session_id) && runId(value.run_id) &&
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

export function samePaperclipRun(left: RunTarget, right: RunTarget) {
  return left.project_id === right.project_id && left.session_id === right.session_id && left.run_id === right.run_id
}

const profileRank: Record<AccessProfile, number> = { none: 0, 'read-only': 1, developer: 2 }

export function capChangeNeedsDrain(previous: AccessProfile, next: AccessProfile) {
  return next === 'none' || profileRank[next] < profileRank[previous]
}

export function browserConsentControl(project: PaperclipProject, integration: PaperclipSnapshot['integration']) {
  const { cap, browser } = project
  if (cap?.profile !== 'developer' || !localId(cap.revision) || !browserState(browser) || browser.consent === 'unknown') return
  const blocked = integration.state === 'blocked' || integration.reason === 'disabled'
  if (browser.effective === 'active' && (browser.consent !== 'on' || blocked)) return
  const [action] = browser.set_consent
  if (!action || (blocked && action === 'on') ||
      (action === browser.consent && project.access.state !== 'recovery_required')) return
  return { action, consent: browser.consent, effective: browser.effective }
}

export function confirmsCapChange(value: unknown, change: ProjectCapChange, previous: AccessProfile,
  previousConsent?: BrowserConsent) {
  if (!record(value) || value.state !== 'confirmed' || value.project_id !== change.project_id || !cap(value.cap) ||
      value.cap.profile !== change.profile) return false
  if (change.services) {
    const { services } = value.cap as PaperclipCap & { services?: unknown }
    const requested = change.services.length ? 'on' : 'off'
    return previousConsent !== undefined && localId(value.cap.revision) &&
      (previousConsent === requested || value.cap.revision !== change.previous_revision) &&
      Array.isArray(services) && services.length === change.services.length &&
      (services.length === 0 || services[0] === 'browser') &&
      (value.drain === 'confirmed' || (requested === 'on' && value.drain === 'not_required'))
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
