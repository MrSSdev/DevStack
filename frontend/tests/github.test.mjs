import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { creationCatalogue, validConnection, validProject, githubStatus, repositoryRows, manageLink, submitManifest, withdrawal } =
  await server.ssrLoadModule('/src/lib/github.ts')

const repo = { id: 11, name: 'fixture/code' }
const docs = { id: 12, name: 'fixture/docs' }
const project = { state: 'ready', message: '', revision: 'v1', repositories: [repo, docs],
  selected: [{ ...repo, access: 'ask' }], editable: true }

test('new projects send only the explicit selections and the catalogue revision', () => {
  const revision = 'a'.repeat(64)
  const connection = { ...project, catalogue_revision: revision }
  const empty = creationCatalogue(connection)
  assert.equal(empty.choice, undefined)
  assert.equal(empty.createUrl, undefined)
  assert.deepEqual(empty.rows.map(row => row.value), ['none', 'none'])
  const draft = { revision, changes: { [repo.id]: 'ask', [docs.id]: 'read' } }
  assert.deepEqual(creationCatalogue(connection, draft).choice, {
    revision, repositories: [{ id: repo.id, access: 'ask' }, { id: docs.id, access: 'read' }],
  })
  draft.changes[repo.id] = 'none'
  assert.deepEqual(creationCatalogue(connection, draft).choice, { revision, repositories: [{ id: docs.id, access: 'read' }] })
  const updated = creationCatalogue({ ...connection, catalogue_revision: 'b'.repeat(64) }, draft)
  assert.equal(updated.stale, true)
  assert.equal(updated.choice, undefined)
  assert.deepEqual(updated.rows.map(row => row.value), ['none', 'none'])
})

test('only a current catalogue with the exact server opt-in exposes the GitHub creation link', () => {
  const url = 'https://github.com/new'
  const enabled = { ...project, catalogue_revision: 'a'.repeat(64), create_url: url }
  assert.equal(creationCatalogue(enabled).createUrl, url)
  for (const create_url of [null, 'https://example.test/new', url + '/', url + '?name=fixture', url + '#new']) {
    assert.equal(creationCatalogue({ ...enabled, create_url }).createUrl, undefined)
  }
  for (const catalogue_revision of [undefined, 'A'.repeat(64), 'f'.repeat(63), 'f'.repeat(65), 'z'.repeat(64)]) {
    assert.equal(creationCatalogue({ ...enabled, catalogue_revision }), undefined)
  }
  for (const state of ['unavailable', 'pending', 'disconnected']) {
    assert.equal(creationCatalogue({ ...enabled, state }), undefined)
  }
})

test('disabled local configuration cannot describe a connected GitHub installation', () => {
  const disabled = { ...project, state: 'disconnected', configured: false, repositories: [], selected: [] }
  assert.equal(validConnection(disabled), true)
  assert.equal(githubStatus(disabled, false), 'inactive')
  assert.equal(validConnection({ ...project, configured: false }), false)
  assert.equal(validConnection({ ...project, configured: 'true' }), false)
  assert.equal(validConnection({ ...project, repositories: [repo, repo] }), false)
})

test('a catalogue is not an assignment and an unknown or pending scope requires attention', () => {
  assert.equal(validProject(project), true)
  assert.equal(githubStatus(project, false), 'ready')
  assert.equal(githubStatus(project, true), 'problem')
  assert.equal(githubStatus({ ...project, editable: false }, false), 'problem')
  assert.equal(githubStatus({ ...project, selected: [] }, false), 'inactive')
  const pending = { id: 'request', revision: 'v2', issue: 'example', expires_in: 30, repositories: [repo.name] }
  assert.equal(validProject({ ...project, pending }), true)
  assert.equal(githubStatus({ ...project, pending }, false), 'problem')
  assert.equal(validProject({ ...project, pending: { ...pending, repositories: [] } }), false)
})

test('withdrawal keeps old entries visible and never transfers their rights by name or number', () => {
  const renamed = { ...project, repositories: [{ ...repo, name: 'fixture/new' }, { ...docs, name: repo.name }] }
  assert.deepEqual(repositoryRows(renamed), [
    { ...repo, access: 'ask', available: false },
    { ...docs, name: repo.name, access: 'none', available: true },
  ])
  assert.equal(githubStatus(renamed, false), 'problem')
  assert.equal(githubStatus({ ...project, state: 'unavailable', repositories: [] }, false), 'problem')
})

test('Core withdrawal submits only the confirmed project and an empty scope', () => {
  const unavailable = { ...project, state: 'unavailable', editable: false, repositories: [] }
  const empty = { ...unavailable, selected: [] }
  const expected = { slug: 'site', revision: 'v1', repositories: [] }
  assert.deepEqual(withdrawal('site', project, 'v1'), expected)
  assert.deepEqual(withdrawal('site', unavailable, 'v1'), expected)
  assert.equal(withdrawal('site', unavailable), undefined)
  assert.equal(withdrawal('site', { ...unavailable, revision: 'v2' }, 'v1'), undefined)
  assert.equal(withdrawal('site', empty, 'v1'), undefined)
  assert.equal(validProject({ ...empty, settling: 'false' }), false)
})

test('a pending Stop retries exactly the current saved scope without adding catalogue entries', () => {
  const selected = [{ ...docs, access: 'read' }, ...project.selected]
  const settling = { ...project, revision: 'v2', selected, settling: true, state: 'unavailable' }
  const expected = { slug: 'site', revision: 'v2', repositories: [{ id: 12, access: 'read' }, { id: 11, access: 'ask' }] }
  assert.deepEqual(withdrawal('site', settling, 'v2', true), expected)
  assert.deepEqual(withdrawal('site', { ...settling, selected: [] }, 'v2', true), { ...expected, repositories: [] })
  assert.deepEqual(withdrawal('site', settling, 'v2'), { ...expected, repositories: [] })
  assert.equal(withdrawal('site', settling, 'v1', true), undefined)
  assert.equal(withdrawal('site', project, 'v1', true), undefined)
})

test('only GitHub management pages and the exact manifest destination may be opened', () => {
  const address = 'https://github.com/apps/fixture/installations/new'
  assert.equal(manageLink(address), address)
  for (const url of ['https://example.test/apps/fixture', 'https://github.com@other.test/apps/fixture',
    'https://github.com/fixture/code', 'http://github.com/settings/apps/new?state=fixture']) {
    assert.equal(manageLink(url), undefined)
    assert.throws(() => submitManifest({ url, manifest: '{}' }), /formularza/)
  }
})
