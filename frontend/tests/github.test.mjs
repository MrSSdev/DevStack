import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { creationCatalogue, validConnection, validProject, githubStatus, repositoryRows, repositorySelection, repositoryUpdate,
  manageLink, submitManifest, withdrawal } =
  await server.ssrLoadModule('/src/lib/github.ts')
const { GitHubChoice, GitHubProject } = await server.ssrLoadModule('/src/components/github-view.tsx')
const render = (component, props) => renderToStaticMarkup(createElement(component, props))

const repo = { id: 11, name: 'fixture/code' }
const docs = { id: 12, name: 'fixture/docs' }
const project = { state: 'ready', message: '', revision: 'v1', repositories: [repo, docs],
  selected: [{ ...repo, access: 'ask' }], editable: true }

test('both project forms show compact assignment buttons and keep the catalogue inside the dialog', () => {
  const repositories = Array.from({ length: 29 }, (_, i) => ({ id: i + 100, name: 'team/code-' + i }))
  const data = { ...project, catalogue_revision: 'c'.repeat(64), repositories: [repo, ...repositories] }
  const existing = render(GitHubProject, { project: { data } })
  assert.match(existing, /fixture\/code/)
  assert.match(existing, /aria-haspopup="dialog"/)
  assert.match(existing, /Odczyt i zapis za zgodą/)
  assert.match(existing, /lucide-eye/)
  assert.match(existing, /lucide-pencil/)
  assert.doesNotMatch(existing, /team\/code-|Zapisz dostęp|Cofnij dostęp|<select/)
  const github = { available: true, enabled: true, data, catalogue: creationCatalogue(data) }
  const empty = render(GitHubChoice, { github })
  assert.match(empty, /Nie dodano jeszcze/)
  assert.doesNotMatch(empty, /<fieldset|team\/code-|fixture\/code/)
  for (const form of [existing, empty]) assert.match(form, /Dodaj repozytorium/)
  github.catalogue = creationCatalogue(data, { revision: data.catalogue_revision, changes: { [repo.id]: 'read' } })
  const draft = render(GitHubChoice, { github })
  assert.match(draft, /fixture\/code/)
  assert.match(draft, /lucide-eye/)
  assert.doesNotMatch(draft, /team\/code-|Zgoda na zapis|lucide-pencil|<select/)
})

test('a dialog changes only the selected entry while sending the complete scope', () => {
  const { assigned, remaining } = repositorySelection(repositoryRows(project))
  assert.deepEqual(assigned.map(row => row.id), [repo.id])
  assert.deepEqual(remaining.map(row => row.id), [docs.id])
  assert.deepEqual(repositoryUpdate(project, { revision: 'v1', row: remaining[0], access: 'read' }), {
    revision: 'v1', repositories: [{ id: repo.id, access: 'ask' }, { id: docs.id, access: 'read' }],
  })
  const both = { ...project, revision: 'v2', selected: [...project.selected, { ...docs, access: 'read' }] }
  assert.deepEqual(repositorySelection(repositoryRows(both)).remaining, [])
  assert.deepEqual(repositoryUpdate(both, { revision: 'v2', row: assigned[0], access: 'write' }), {
    revision: 'v2', repositories: [{ id: repo.id, access: 'write' }, { id: docs.id, access: 'read' }],
  })
  assert.deepEqual(repositoryUpdate(both, { revision: 'v2', row: assigned[0], access: 'none' }), {
    revision: 'v2', repositories: [{ id: docs.id, access: 'read' }],
  })
})

test('saving checks the same revision, repository identity, previous permission and availability', () => {
  const [saved, candidate] = repositoryRows(project)
  const edit = { revision: 'v1', row: saved, access: 'write' }
  assert.equal(repositoryUpdate(project, { ...edit, revision: 'old' }), undefined)
  assert.equal(repositoryUpdate(project, { ...edit, access: 'ask' }), undefined)
  assert.equal(repositoryUpdate(project, { ...edit, row: { ...saved, access: 'read' } }), undefined)
  assert.equal(repositoryUpdate(project, { ...edit, row: { ...candidate, name: 'another/name' } }), undefined)
  for (const data of [{ ...project, state: 'unavailable' }, { ...project, editable: false }, { ...project, repositories: [] }]) {
    assert.equal(repositoryUpdate(data, edit), undefined)
    assert.equal(repositoryUpdate(data, { ...edit, row: candidate }), undefined)
    assert.deepEqual(repositoryUpdate(data, { ...edit, access: 'none' }), { revision: 'v1', repositories: [] })
  }
})

test('one missing assignment blocks all expansion while other permissions can still be reduced or revoked', () => {
  const extra = { id: 13, name: 'fixture/new' }
  for (const [access, allowed] of [['read', ['none']], ['ask', ['none', 'read']], ['write', ['none', 'read', 'ask']]]) {
    const data = { ...project, repositories: [docs, extra], selected: [...project.selected, { ...docs, access }] }
    const rows = repositoryRows(data)
    const { remaining, restricted, canAssign } = repositorySelection(rows)
    assert.equal(restricted, true)
    assert.deepEqual(remaining, [])
    const html = render(GitHubProject, { project: { data } })
    assert.match(html, /najpierw cofnij dostęp do repozytoriów spoza aktualnej listy/)
    assert.doesNotMatch(html, /Dodaj repozytorium|fixture\/new/)
    assert.equal(repositoryUpdate(data, { revision: 'v1', row: rows[2], access: 'read' }), undefined)
    for (const level of ['none', 'read', 'ask', 'write']) {
      if (level !== 'none') assert.equal(canAssign(rows[1], level), level === access || allowed.includes(level))
      const update = repositoryUpdate(data, { revision: 'v1', row: rows[1], access: level })
      if (!allowed.includes(level)) assert.equal(update, undefined)
      else assert.deepEqual(update.repositories, [
        { id: repo.id, access: 'ask' }, ...(level === 'none' ? [] : [{ id: docs.id, access: level }]),
      ])
    }
  }
})

test('missing assignments remain revocable and a namesake cannot silently replace them', () => {
  const data = { ...project, repositories: [{ ...docs, name: repo.name.toUpperCase() }] }
  const html = render(GitHubProject, { project: { data } })
  assert.match(html, /Poza aktualną listą/)
  assert.match(html, /aria-haspopup="dialog"/)
  assert.doesNotMatch(html, /Dodaj repozytorium|FIXTURE\/CODE|<select/)
  const [saved, replacement] = repositoryRows(data)
  assert.equal(repositoryUpdate(data, { revision: 'v1', row: replacement, access: 'read' }), undefined)
  assert.deepEqual(repositoryUpdate(data, { revision: 'v1', row: saved, access: 'none' }), { revision: 'v1', repositories: [] })
})

test('failed reads require refresh but confirmed unavailable state retains withdrawal', () => {
  const data = { ...project, state: 'unavailable', editable: false, repositories: [] }
  const failed = render(GitHubProject, { project: { data, failed: true } })
  assert.match(failed, /fixture\/code/)
  assert.match(failed, /Przed zmianą lub cofnięciem dostępu odśwież/)
  assert.match(failed, /<button[^>]*aria-haspopup="dialog"[^>]* disabled=""/)
  assert.doesNotMatch(failed, /Dodaj repozytorium|Możesz cofnąć|<select/)
  const unavailable = render(GitHubProject, { project: { data, failed: false } })
  assert.match(unavailable, /Możesz cofnąć/)
  assert.doesNotMatch(unavailable, /Przed zmianą lub cofnięciem|<button[^>]*aria-haspopup="dialog"[^>]* disabled=""/)
  const [row] = repositoryRows(data)
  assert.deepEqual(repositoryUpdate(data, { revision: data.revision, row, access: 'none' }),
    { revision: 'v1', repositories: [] })
})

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
