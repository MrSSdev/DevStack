import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { isPaperclipSnapshot, confirmsCapChange, confirmedStopOutcome } =
  await server.ssrLoadModule('/src/lib/paperclip-panel.ts')

const target = { project_id: 'a'.repeat(32), session_id: 'b'.repeat(32), run_id: '40000000-0000-4000-8000-000000000001' }
const run = { ...target, state: 'running', can_stop: true }
const project = { project_id: target.project_id, name: 'Fixture', cap: null, access: { state: 'unknown' }, set_cap_profiles: [] }
const snapshot = { integration: { state: 'verified' }, projects: [project], active: { state: 'confirmed', runs: [run] } }

test('accepts the current read/Stop subset and rejects ambiguous or unsupported snapshots', () => {
  assert.equal(isPaperclipSnapshot(snapshot), true)
  assert.equal(isPaperclipSnapshot({ ...snapshot, integration: { state: 'blocked', reason: 'disabled' },
    active: { state: 'unknown' }, default_project_access: 'none' }), true)
  assert.equal(isPaperclipSnapshot({ ...snapshot, integration: { state: 'configured' } }), false)
  assert.equal(isPaperclipSnapshot({ ...snapshot, active: { state: 'confirmed' } }), false)
  assert.equal(isPaperclipSnapshot({ ...snapshot, projects: [{ ...project, set_cap_profiles: ['unrestricted'] }] }), false)
  assert.equal(isPaperclipSnapshot({ ...snapshot, projects: [project, project] }), false)
  const successor = { ...run, run_id: '40000000-0000-4000-8000-000000000002' }
  assert.equal(isPaperclipSnapshot({ ...snapshot, active: { state: 'confirmed', runs: [run, successor] } }), false)
})

test('requires the new exact cap and verified drain before confirming withdrawal', () => {
  const change = { project_id: target.project_id, previous_revision: 'before', profile: 'none' }
  const receipt = { state: 'confirmed', project_id: target.project_id, cap: { profile: 'none', revision: 'after' }, drain: 'confirmed' }
  assert.equal(confirmsCapChange(receipt, change, 'developer'), true)
  assert.equal(confirmsCapChange({ ...receipt, drain: 'not_required' }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, cap: { ...receipt.cap, revision: 'before' } }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, project_id: 'c'.repeat(32) }, change, 'developer'), false)
})

test('accepts Stop outcomes only for the exact observed run and confirmed settlement', () => {
  const receipt = { ...target, settlement: 'confirmed', outcome: 'stopped' }
  assert.equal(confirmedStopOutcome(receipt, target)?.stopped, true)
  assert.equal(confirmedStopOutcome({ ...receipt, outcome: 'passed' }, target)?.stopped, false)
  assert.equal(confirmedStopOutcome({ ...receipt, settlement: 'unconfirmed' }, target), undefined)
  assert.equal(confirmedStopOutcome({ ...receipt, run_id: '40000000-0000-4000-8000-000000000002' }, target), undefined)
})
