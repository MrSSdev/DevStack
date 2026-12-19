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
  app_slug?: string
  installation_id?: number
  manage_url?: string
  create_url?: string
  catalogue_revision?: string
  repositories: Repository[]
}
export type Approval = {
  id: string; revision: string; context: string; expires_in: number; repositories: string[]
}
export type ProjectAccess = Connection & {
  editable: boolean
  selected: (Repository & { access: Access })[]
  pending?: Approval
  pending_requests?: Approval[]
}

function repositories(rows: Repository[]) {
  return Array.isArray(rows) && rows.every(row => Number.isSafeInteger(row?.id) && row.id > 0 &&
    typeof row.name === 'string' && row.name.length > 0) && new Set(rows.map(row => row.id)).size === rows.length
}

export function validConnection(data: Connection) {
  return ['disconnected', 'pending', 'ready', 'unavailable'].includes(data?.state) &&
    (data.configured === undefined || data.configured === true || data.configured === false && data.state === 'disconnected') &&
    typeof data.message === 'string' && typeof data.revision === 'string' && data.revision.length > 0 &&
    (data.app_slug == null || typeof data.app_slug === 'string') &&
    (data.installation_id == null || Number.isSafeInteger(data.installation_id) && data.installation_id > 0) &&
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

export function pendingRequests(data?: ProjectAccess): Approval[] {
  return data?.pending_requests ?? (data?.pending ? [data.pending] : [])
}

export function validProject(data: ProjectAccess) {
  if (!validConnection(data) || typeof data.editable !== 'boolean' || !repositories(data.selected) ||
      data.selected.some(row => !['read', 'write', 'ask'].includes(row.access))) return false
  const queue = pendingRequests(data)
  return Array.isArray(queue) && queue.every(approval =>
    typeof approval?.revision === 'string' && /^[a-f0-9]{64}$/.test(approval.revision) &&
    approval.id === 'op-' + approval.revision.slice(0, 32) &&
    typeof approval.context === 'string' && /^[a-f0-9]{1,64}$/.test(approval.context) &&
    Number.isFinite(approval.expires_in) && approval.expires_in >= 0 && approval.expires_in <= 900 &&
    Array.isArray(approval.repositories) && approval.repositories.length === 1 &&
    typeof approval.repositories[0] === 'string' && approval.repositories[0].length > 0) &&
    new Set(queue.map(row => row.id)).size === queue.length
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
  // The server checks every retained name and ID. Never carry a renamed
  // repository into a replacement policy, even when changing a different row.
  const restricted = assigned.some(row => !row.available)
  const canRemove = (target: RepositoryRow, editable: boolean) =>
    assigned.length === 1 || editable && assigned.every(row => row.id === target.id || row.available)
  const names = new Set(assigned.map(row => row.name.toLowerCase()))
  const remaining = restricted ? [] : rows.filter(row => row.available && !names.has(row.name.toLowerCase()))
  return { assigned, remaining, restricted, canRemove }
}

// The API replaces the whole policy. Change one entry only, using the
// revision and exact target that the user saw when opening the dialog.
export function repositoryUpdate(project: ProjectAccess, { revision, row, access }: RepositoryChange) {
  if (revision !== project.revision || row.access === access) return
  const { assigned, remaining, restricted, canRemove } = repositorySelection(repositoryRows(project))
  const current = (row.access === 'none' ? remaining : assigned).find(item =>
    item.id === row.id && item.name === row.name && item.access === row.access)
  const editable = project.state === 'ready' && project.editable
  if (!current || current.available !== row.available) return
  if (access === 'none' ? !canRemove(current, editable) : !editable || restricted || !current.available) return
  const repositories = project.selected.flatMap(item => {
    const level = item.id === row.id ? access : item.access
    return level === 'none' ? [] : [{ id: item.id, access: level }]
  })
  if (row.access === 'none' && access !== 'none') repositories.push({ id: row.id, access })
  return { revision, repositories }
}

export function githubStatus(project: ProjectAccess | undefined, failed: boolean) {
  if (failed || !project || pendingRequests(project).length || project.state === 'unavailable' || project.state === 'pending') return 'problem'
  if (!project.selected.length) return 'inactive'
  return project.state === 'ready' && project.editable && repositoryRows(project).every(row => row.available)
    ? 'ready' : 'problem'
}

export function manageLink(raw?: string) {
  if (typeof raw !== 'string') return
  try {
    const url = new URL(raw)
    if (url.origin === 'https://github.com' && !url.username && !url.password && !url.search && !url.hash &&
        /^\/(?:settings\/installations\/[1-9][0-9]*|apps\/[a-z0-9-]+\/installations\/new)$/.test(url.pathname)) return url.href
  } catch { /* No action for an unconfirmed address. */ }
}

export function submitManifest(form?: { url: string; manifest: string }) {
  if (!form || typeof form.url !== 'string' || typeof form.manifest !== 'string' || !form.manifest ||
      !/^https:\/\/github\.com\/settings\/apps\/new\?state=[a-f0-9]{64}$/.test(form.url)) {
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
