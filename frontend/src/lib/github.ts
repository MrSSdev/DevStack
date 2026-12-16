export type Repository = { id: number; name: string }
export type Access = 'read' | 'write' | 'ask'
export type RepositoryRow = Repository & { access: Access | 'none'; available: boolean }
export type RepositoryChange = { revision: string; row: RepositoryRow; access: Access | 'none' }
export type AccessDraft = { revision: string; changes: Record<number, Access | 'none'> }
export type Connection = {
  state: 'disconnected' | 'pending' | 'ready' | 'unavailable'
  configured?: boolean
  revision: string
  message: string
  owner?: string
  manage_url?: string
  create_url?: string
  catalogue_revision?: string
  repositories: Repository[]
}
export type Approval = {
  id: string; revision: string; issue: string; expires_in: number; repositories: string[]
}
export type ProjectAccess = Connection & {
  editable: boolean
  settling?: boolean
  selected: (Repository & { access: Access })[]
  pending?: Approval
}

function repositories(rows: Repository[]) {
  return Array.isArray(rows) && rows.every(row => Number.isSafeInteger(row?.id) && row.id > 0 &&
    typeof row.name === 'string' && row.name.length > 0) && new Set(rows.map(row => row.id)).size === rows.length
}

export function validConnection(data: Connection) {
  return ['disconnected', 'pending', 'ready', 'unavailable'].includes(data?.state) &&
    (data.configured === undefined || data.configured === true || data.configured === false && data.state === 'disconnected') &&
    typeof data.message === 'string' && typeof data.revision === 'string' && data.revision.length > 0 &&
    (data.owner == null || typeof data.owner === 'string') && repositories(data.repositories)
}

// A repository choice is bound to the exact catalogue, not the longer-lived
// installation revision. New or renamed repositories never inherit a choice.
export function creationCatalogue(data: Connection | undefined, draft?: AccessDraft) {
  const revision = data?.catalogue_revision
  if (!data || !validConnection(data) || data.state !== 'ready' ||
      typeof revision !== 'string' || !/^[0-9a-f]{64}$/.test(revision)) return
  const stale = draft !== undefined && draft.revision !== revision
  const changes = draft && !stale ? draft.changes : {}
  const rows = data.repositories.map(repo => ({ ...repo, value: changes[repo.id] ?? 'none' }))
  const selected = rows.filter(row => row.value !== 'none')
  const repositories = selected.map(({ id, value }) => ({ id, access: value }))
  const choice = repositories.length ? { revision, repositories } : undefined
  const createUrl = data.create_url === 'https://github.com/new' ? data.create_url : undefined
  return { revision, stale, changes, rows, selected, choice, createUrl }
}

export function validProject(data: ProjectAccess) {
  if (!validConnection(data) || typeof data.editable !== 'boolean' || !repositories(data.selected) ||
      (data.settling !== undefined && typeof data.settling !== 'boolean') ||
      data.selected.some(row => !['read', 'write', 'ask'].includes(row.access))) return false
  const approval = data.pending
  return approval == null || ([approval.id, approval.revision, approval.issue].every(field =>
    typeof field === 'string' && field.length > 0) && Number.isFinite(approval.expires_in) &&
    Array.isArray(approval.repositories) && approval.repositories.length > 0 &&
    approval.repositories.every(name => typeof name === 'string' && name.length > 0))
}

// Core can withdraw the saved scope or complete its Stop even when Tools is absent.
// Never copy catalogue entries or request a new assignment in this path.
export function withdrawal(slug: string, project: ProjectAccess | undefined, confirmed?: string, retryStop = false) {
  if (!project || project.revision !== confirmed || !(retryStop ? project.settling : project.selected.length)) return
  const repositories = retryStop ? project.selected.map(({ id, access }) => ({ id, access })) : []
  return { slug, revision: project.revision, repositories }
}

// Keep saved entries visible for withdrawal even when the live catalogue is incomplete.
export function repositoryRows(project: ProjectAccess) {
  const catalogue = new Map(project.repositories.map(row => [row.id, row.name]))
  const selected = project.selected.map(row => {
    const available = catalogue.get(row.id) === row.name
    catalogue.delete(row.id)
    return { ...row, available }
  })
  return [...selected, ...Array.from(catalogue, ([id, name]) => ({ id, name, access: 'none' as const, available: true }))]
}

export function repositorySelection(rows: RepositoryRow[]) {
  const assigned = rows.filter(row => row.access !== 'none')
  // save_policy validates every retained identity on an expansion, but
  // always permits withdrawal or narrowing of the existing scope.
  const restricted = assigned.some(row => !row.available)
  const levels = { none: 0, read: 1, ask: 2, write: 3 }
  const canAssign = (row: RepositoryRow | undefined, access: Access) =>
    !restricted || levels[access] <= levels[row?.access ?? 'none']
  const names = new Set(assigned.map(row => row.name.toLowerCase()))
  const remaining = restricted ? [] : rows.filter(row => row.available && !names.has(row.name.toLowerCase()))
  return { assigned, remaining, restricted, canAssign }
}

// The API replaces the whole policy. Change one entry only, using the
// revision and exact target that the user saw when opening the dialog.
export function repositoryUpdate(project: ProjectAccess, { revision, row, access }: RepositoryChange) {
  if (revision !== project.revision || row.access === access) return
  const { assigned, remaining, canAssign } = repositorySelection(repositoryRows(project))
  const current = (row.access === 'none' ? remaining : assigned).find(item =>
    item.id === row.id && item.name === row.name && item.access === row.access)
  if (!current || (access !== 'none' &&
    (project.state !== 'ready' || !project.editable || !current.available || !row.available || !canAssign(current, access)))) return
  const repositories = project.selected.flatMap(item => {
    const level = item.id === row.id ? access : item.access
    return level === 'none' ? [] : [{ id: item.id, access: level }]
  })
  if (row.access === 'none' && access !== 'none') repositories.push({ id: row.id, access })
  return { revision, repositories }
}

// This badge describes the saved project assignment. Paperclip admission
// and the active execution are checked separately by the controller.
export function githubStatus(project: ProjectAccess | undefined, failed: boolean) {
  if (failed || !project || project.pending || project.state === 'unavailable' || project.state === 'pending') return 'problem'
  if (!project.selected.length) return 'inactive'
  return project.state === 'ready' && project.editable && repositoryRows(project).every(row => row.available)
    ? 'ready' : 'problem'
}

export function manageLink(raw?: string) {
  if (typeof raw !== 'string') return
  try {
    const url = new URL(raw)
    if (url.origin === 'https://github.com' && !url.username && !url.password &&
        /^\/(?:settings|apps|organizations|orgs)\//.test(url.pathname)) return url.href
  } catch { /* No action for an unconfirmed address. */ }
}

export function submitManifest(form?: { url: string; manifest: string }) {
  if (!form || typeof form.url !== 'string' || typeof form.manifest !== 'string' || !form.manifest ||
      !/^https:\/\/github\.com\/settings\/apps\/new\?state=[a-zA-Z0-9_-]+$/.test(form.url)) {
    throw new Error('Nie potwierdzono formularza połączenia z GitHub.')
  }
  const post = document.createElement('form')
  post.method = 'post'
  post.action = form.url
  const input = document.createElement('input')
  input.type = 'hidden'
  input.name = 'manifest'
  input.value = form.manifest
  post.append(input)
  document.body.append(post)
  try { post.submit() } finally { post.remove() }
}
