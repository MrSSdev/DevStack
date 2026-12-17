import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { isPaperclipHistory, paperclipServiceState, selectedServiceChange, isPaperclipSnapshot, paperclipExecutionObserved, paperclipExecutionState,
  nativeDirectory, nativeOrganizationAction, nativeOrganizationOutcome, agentDrafts, agentSetupPreview, agentSetupState,
  confirmsCapChange, confirmedStopOutcome, paperclipMapping, confirmsMapping, nativeGrantChange, confirmsNativeGrant, paperclipOwnerRecoveryAvailable, confirmsPaperclipOwnerRecovery } =
  await server.ssrLoadModule('/src/lib/paperclip-panel.ts')

const browserConsentControl = (candidate, integration) => {
  const state = paperclipServiceState(candidate, integration, 'browser')
  return state && { action: state.action, consent: state.consent, effective: state.effective }
}

const target = { project_id: 'a'.repeat(32), session_id: 'b'.repeat(32), run_id: '40000000-0000-4000-8000-000000000001' }
test('Agent setup validates draft identity, fixed bindings, exact subscription targets and explicit results', () => {
  const draft = { id: target.run_id, name: 'Tester', role: 'qa' }
  const drafts = rows => agentDrafts({ state: 'drafts', drafts: rows })
  assert.deepEqual(drafts([draft]), [draft])
  for (const bad of [null, [draft, draft], [{ ...draft, id: '../agents' }], [{ ...draft, role: '' }]]) {
    assert.equal(drafts(bad), undefined)
  }
  const one = { label: 'Firma', mode: 'shared', target: '1'.repeat(64), revision: '2'.repeat(64) }
  const two = { ...one, mode: 'delegated', target: '3'.repeat(64), revision: '4'.repeat(64) }
  const personalDefault = { ...two, mode: 'responsible_user' }
  const preview = { state: 'preview', name: draft.name, role: draft.role, model: 'model', approval: true, bound: true, choices: [one] }
  const parse = row => agentSetupPreview({ ...preview, ...row }, draft)
  assert.deepEqual(parse({}).choices, [one])
  assert.deepEqual(parse({ choices: [personalDefault] }).choices, [personalDefault])
  assert.deepEqual(parse({ bound: false, choices: [one, two] }).choices, [one, two])
  for (const bad of [{ name: 'Inny' }, { role: 'engineer' }, { model: '' }, { approval: 1 }, { bound: null },
    { choices: [] }, { choices: [one, two] }, { bound: false, choices: [one, one] },
    { bound: false, choices: [one, { ...two, mode: one.mode }] },
    { bound: false, choices: [personalDefault] }, { bound: false, choices: [one, personalDefault] },
    { choices: [{ ...one, mode: 'router' }] }, { choices: [{ ...one, revision: '' }] }, { choices: [{ ...one, target: '?' }] }]) {
    assert.equal(parse(bad), undefined)
  }
  assert.equal(agentSetupState({ state: 'ready' }), 'ready')
  for (const bad of [{ state: 'ready', extra: true }, { state: 'toString' }, null, { state: 'added' }]) {
    assert.equal(agentSetupState(bad), 'unconfirmed')
  }
})

test('Native enrollment requires a consistent revisioned directory and never detaches a project or default', () => {
  const row = { id: target.run_id, name: 'Firma', prefix: 'AAA', revision: 'a'.repeat(64), source: 'none', active: true, mapped: false }
  const list = { state: 'ready', revision: 'b'.repeat(64), companies: [row] }
  const read = company => nativeDirectory({ ...list, companies: [company] })
  for (const [source, active, mapped, action] of [
    ['none', true, false, 'attach'], ['none', false, false, undefined],
    ['manual', true, false, 'detach'], ['manual', false, false, 'detach'], ['manual', true, true, undefined],
    ['project', true, true, undefined], ['default', true, false, undefined], ['default', true, true, undefined],
  ]) {
    const result = read({ ...row, source, active, mapped })
    assert.equal(result.state, 'ready')
    assert.equal(nativeOrganizationAction(result.companies[0]), action)
  }
  const local = { ...row, active: false, source: 'manual', prefix: 'ID-1234abcd' }
  assert.equal(nativeDirectory({ ...list, localOnly: true, companies: [local] }).localOnly, true)
  assert.equal(nativeDirectory({ ...list, companies: [] }).state, 'ready')
  for (const patch of [{ active: 1 }, { revision: '' }, { name: ' ' }, { prefix: '../' }, { id: '' },
    { source: 'project' }, { mapped: true }, { mapped: null }, { source: 'unknown' }]) {
    assert.equal(read({ ...row, ...patch }).state, 'unconfirmed')
  }
  for (const patch of [{ revision: 'not-a-revision' }, { companies: [row, row] }, { localOnly: true }, { localOnly: 'false' },
    { companies: [row, { ...row, prefix: 'aaa', id: '40000000-0000-4000-8000-000000000002' }] }]) {
    assert.equal(nativeDirectory({ ...list, ...patch }).state, 'unconfirmed')
  }
  for (const state of ['confirmed', 'stale', 'blocked', 'denied', 'offline', 'connect', 'mapped', 'busy']) {
    assert.equal(nativeOrganizationOutcome({ state }), state)
  }
  for (const reply of [null, {}, { state: 'confirmed', company: target.run_id }, { state: 'ready' }, { state: ['confirmed'] }]) {
    assert.equal(nativeOrganizationOutcome(reply), 'unconfirmed')
  }
})

test('local history separates interrupted cleanup, technical settlement and unknown task results', () => {
  const receipt = { ...target, profile: 'developer', outcome: 'stopped', recorded_at: 1700000000000 }
  const recovery = { ...target, profile: 'read-only', outcome: 'recovery_required' }
  assert.ok(isPaperclipHistory({ sessions: [receipt] }))
  assert.ok(isPaperclipHistory({ sessions: [recovery] }))
  for (const row of [{ ...receipt, outcome: 'succeeded' }, { ...receipt, can_stop: true },
    { ...recovery, recorded_at: 10 }, { ...receipt, run_id: 'unknown' }]) {
    assert.equal(isPaperclipHistory({ sessions: [row] }), false)
  }
  assert.equal(isPaperclipHistory({ sessions: [receipt, recovery] }), false)
})

const run = { ...target, state: 'running', can_stop: true }
const project = { project_id: target.project_id, name: 'Fixture', cap: null, access: { state: 'unknown' }, set_cap_profiles: [] }
const snapshot = { integration: { state: 'verified' }, projects: [project], active: { state: 'confirmed', runs: [run] } }

test('Chat has an explicit null Stop target and cannot advertise project access', () => {
  const chat = { ...run, project_id: null, profile: 'read-only' }
  const status = row => isPaperclipSnapshot({ ...snapshot, active: { state: 'confirmed', runs: [row] } })
  assert.equal(status(chat), true)
  assert.equal(status({ ...chat, project_id: undefined }), false)
  assert.equal(status({ ...chat, profile: 'developer' }), false)
  const receipt = { ...target, project_id: null, outcome: 'stopped', settlement: 'confirmed' }
  assert.ok(confirmedStopOutcome(receipt, chat))
  assert.equal(confirmedStopOutcome(receipt, target), undefined)
  const row = { ...target, project_id: null, outcome: 'stopped', profile: 'read-only', recorded_at: 1700000000000 }
  assert.ok(isPaperclipHistory({ sessions: [row] }))
  assert.equal(isPaperclipHistory({ sessions: [{ ...row, profile: 'developer' }] }), false)
})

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

test('shows observed execution only for a verified running session, independent of the local block', () => {
  assert.equal(paperclipExecutionObserved(snapshot), true)
  assert.equal(paperclipExecutionObserved({ ...snapshot,
    admission: { mode: 'draining', revision: 'd'.repeat(32), action: 'disable' } }), true)
  assert.equal(paperclipExecutionObserved(undefined), false)
  assert.equal(paperclipExecutionObserved({ ...snapshot, active: { state: 'unknown' } }), false)
  assert.equal(paperclipExecutionObserved({ ...snapshot, active: { state: 'confirmed', runs: [] } }), false)
  for (const state of ['starting', 'stopping', 'recovery_required']) {
    assert.equal(paperclipExecutionObserved({ ...snapshot, active: { state: 'confirmed', runs: [{ ...run, state }] } }), false)
  }
  for (const integration of [{ state: 'unknown' }, { state: 'blocked', reason: 'disabled' },
    { state: 'verified', reason: 'disabled' }]) {
    assert.equal(paperclipExecutionObserved({ ...snapshot, integration }), false)
  }
})

test('distinguishes confirmed empty execution from an unknown Paperclip snapshot', () => {
  const idle = { ...snapshot, integration: { state: 'unknown' }, active: { state: 'confirmed', runs: [] } }
  assert.equal(paperclipExecutionState(idle), 'idle')
  assert.equal(paperclipExecutionState({ ...idle, admission: { mode: 'off' } }), 'idle')
  assert.equal(paperclipExecutionState(snapshot), 'running')
  assert.equal(paperclipExecutionState({ ...snapshot, integration: { state: 'unknown' } }), 'unknown')
  assert.equal(paperclipExecutionState({ ...snapshot, active: { state: 'unknown' } }), 'unknown')
  assert.equal(paperclipExecutionState(undefined), 'unknown')
})

test('requires the new exact cap and verified drain before confirming withdrawal', () => {
  const change = { project_id: target.project_id, previous_revision: 'before', profile: 'none' }
  const receipt = { state: 'confirmed', project_id: target.project_id, cap: { profile: 'none', revision: 'after' }, drain: 'confirmed' }
  assert.equal(confirmsCapChange(receipt, change, 'developer'), true)
  assert.equal(confirmsCapChange({ ...receipt, drain: 'not_required' }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, cap: { ...receipt.cap, revision: 'before' } }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, project_id: 'c'.repeat(32) }, change, 'developer'), false)
})

test('MariaDB is a separate Developer consent and cannot be combined with a pilot service', () => {
  const candidate = { ...project, cap: { profile: 'developer', revision: 'b'.repeat(32), services: [] },
    mariadb: { supported: true, consent: 'off', effective: 'inactive', set_consent: ['on'] } }
  const action = cap => paperclipServiceState({ ...candidate, cap }, { state: 'unknown' }, 'mariadb')
  assert.deepEqual(action(candidate.cap).selection, ['mariadb'])
  assert.deepEqual(action({ ...candidate.cap, services: ['dependencies'] }).selection, ['dependencies', 'mariadb'])
  const withDb = { ...candidate, cap: { ...candidate.cap, services: ['mariadb'] }, dependencies: candidate.mariadb }
  const packages = input => paperclipServiceState(input, { state: 'unknown' }, 'dependencies')
  assert.deepEqual(packages(withDb).selection, ['dependencies', 'mariadb'])
  assert.equal(packages({ ...withDb, dependencies: { ...candidate.mariadb, supported: false } }), undefined)
  assert.equal(packages({ ...withDb, cap: { ...candidate.cap, services: ['browser'] } }), undefined)
  const native = { ...withDb, native_workspace: true, cap: { ...candidate.cap, services: ['browser', 'private_mail', 'mariadb'] } }
  assert.deepEqual(packages(native).selection, ['dependencies', 'browser', 'private_mail', 'mariadb'])
  assert.equal(packages({ ...native, native_workspace: false }), undefined)
  assert.equal(packages({ ...native, cap: { ...candidate.cap, services: ['private_mail', 'browser'] } }), undefined)
  assert.equal(action({ ...candidate.cap, profile: 'read-only' }), undefined)
  assert.equal(action({ ...candidate.cap, services: ['browser'] }), undefined)
  assert.equal(action({ ...candidate.cap, services: ['private_mail', 'mariadb'] }), undefined)
})

test('uses only a valid exact browser action for the saved Developer cap or recovery', () => {
  const control = candidate => browserConsentControl(candidate, { state: 'unknown' })
  const developer = { ...project, cap: { profile: 'developer', revision: 'b'.repeat(32), services: [] },
    browser: { supported: true, consent: 'off', effective: 'unknown', set_consent: ['on'] } }
  assert.equal(isPaperclipSnapshot({ ...snapshot, projects: [developer] }), true)
  assert.deepEqual(control(developer), { action: 'on', consent: 'off', effective: 'unknown' })
  assert.equal(control({ ...developer, cap: { ...developer.cap, profile: 'read-only' } }), undefined)
  assert.equal(control({ ...developer, cap: { ...developer.cap, revision: 'old' } }), undefined)
  assert.equal(control({ ...developer, browser: { ...developer.browser, consent: 'unknown' } }), undefined)
  const sameConsent = { ...developer, browser: { ...developer.browser, set_consent: ['off'] } }
  assert.equal(control(sameConsent), undefined)
  assert.equal(control({ ...sameConsent, access: { state: 'recovery_required' } })?.action, 'off')
  for (const actions of [['on', 'off'], ['dependencies']]) {
    const invalid = { ...developer, browser: { ...developer.browser, set_consent: actions } }
    assert.equal(isPaperclipSnapshot({ ...snapshot, projects: [invalid] }), true)
    assert.equal(control(invalid), undefined)
  }
})

test('filters contradictory browser observations and keeps a genuine withdrawal action', () => {
  const developer = { ...project, cap: { profile: 'developer', revision: 'b'.repeat(32), services: [] },
    browser: { supported: true, consent: 'off', effective: 'active', set_consent: ['on'] } }
  const blocked = { state: 'blocked', reason: 'disabled' }
  assert.equal(browserConsentControl(developer, { state: 'unknown' }), undefined)
  const activation = { ...developer, browser: { ...developer.browser, effective: 'inactive' } }
  assert.equal(browserConsentControl(activation, blocked), undefined)
  assert.equal(browserConsentControl(activation, { state: 'unknown', reason: 'disabled' }), undefined)
  const withdrawal = { ...developer, cap: { ...developer.cap, services: ['browser'] },
    browser: { supported: true, consent: 'on', effective: 'unknown', set_consent: ['off'] } }
  assert.deepEqual(browserConsentControl(withdrawal, blocked), { action: 'off', consent: 'on', effective: 'unknown' })
  assert.equal(browserConsentControl({ ...withdrawal, browser: { ...withdrawal.browser, effective: 'active' } }, blocked), undefined)
})

test('confirms the explicit browser selection and requires drain for withdrawal and retry', () => {
  const before = 'b'.repeat(32), after = 'c'.repeat(32)
  const change = { project_id: target.project_id, previous_revision: before, profile: 'developer', services: [] }
  const receipt = { state: 'confirmed', project_id: target.project_id,
    cap: { profile: 'developer', revision: after, services: [] }, drain: 'confirmed' }
  assert.equal(confirmsCapChange(receipt, change, 'developer', { action: 'off', consent: 'on' }), true)
  assert.equal(confirmsCapChange({ ...receipt, drain: 'not_required' }, change, 'developer', { action: 'off', consent: 'on' }), false)
  for (const services of [['browser'], ['dependencies'], undefined]) {
    assert.equal(confirmsCapChange({ ...receipt, cap: { ...receipt.cap, services } }, change, 'developer', { action: 'off', consent: 'on' }), false)
  }
  const sameRevision = { ...receipt, cap: { ...receipt.cap, revision: before } }
  assert.equal(confirmsCapChange(sameRevision, change, 'developer', { action: 'off', consent: 'on' }), false)
  assert.equal(confirmsCapChange(sameRevision, change, 'developer', { action: 'off', consent: 'off' }), true)
  const enabled = { ...receipt, cap: { ...receipt.cap, services: ['browser'] }, drain: 'not_required' }
  assert.equal(confirmsCapChange(enabled, { ...change, services: ['browser'] }, 'developer', { action: 'on', consent: 'off' }), true)
})

test('accepts only the changed service against the full observed selection', () => {
  const selection = ['browser', 'private_mail']
  const current = { ...project, cap: { profile: 'developer', revision: 'b'.repeat(32), services: selection },
    browser: { supported: true, consent: 'on', effective: 'inactive', set_consent: ['off'] },
    private_mail: { supported: false, consent: 'on', effective: 'unknown', set_consent: ['off'] } }
  const integration = { state: 'unknown' }
  const change = { project_id: target.project_id, profile: 'developer',
    previous_revision: current.cap.revision, services: ['browser'] }
  assert.deepEqual(selectedServiceChange(current, integration, change),
    { service: 'private_mail', consent: 'on', action: 'off' })
  assert.equal(selectedServiceChange(current, integration, { ...change, services: [] }), undefined)
  assert.equal(selectedServiceChange({ ...current, cap: { ...current.cap, services: undefined } }, integration, change), undefined)
  const receipt = { state: 'confirmed', project_id: target.project_id, drain: 'confirmed',
    cap: { profile: 'developer', revision: 'c'.repeat(32), services: ['browser'] } }
  const operation = selectedServiceChange(current, integration, change)
  assert.equal(confirmsCapChange(receipt, change, 'developer', operation), true)
  assert.equal(confirmsCapChange({ ...receipt, drain: 'not_required' }, change, 'developer', operation), false)
  assert.equal(confirmsCapChange({ ...receipt, cap: { ...receipt.cap, services: [] } }, change, 'developer', operation), false)
})

test('accepts Stop outcomes only for the exact observed run and confirmed settlement', () => {
  const receipt = { ...target, settlement: 'confirmed', outcome: 'stopped' }
  assert.equal(confirmedStopOutcome(receipt, target)?.stopped, true)
  assert.equal(confirmedStopOutcome({ ...receipt, outcome: 'passed' }, target)?.stopped, false)
  assert.equal(confirmedStopOutcome({ ...receipt, settlement: 'unconfirmed' }, target), undefined)
  assert.equal(confirmedStopOutcome({ ...receipt, run_id: '40000000-0000-4000-8000-000000000002' }, target), undefined)
})

test('local owner recovery accepts only explicit capability and exact credential-free receipt', () => {
  assert.equal(paperclipOwnerRecoveryAvailable(undefined), false)
  assert.equal(paperclipOwnerRecoveryAvailable(snapshot), false)
  assert.equal(paperclipOwnerRecoveryAvailable({...snapshot, settings: {owner_recovery_available: true}}), false)
  assert.equal(paperclipOwnerRecoveryAvailable({...snapshot, owner_recovery_available: 'true'}), false)
  assert.equal(paperclipOwnerRecoveryAvailable({...snapshot, owner_recovery_available: true}), true)
  assert.equal(confirmsPaperclipOwnerRecovery({ok:true,result:{state:'confirmed'}}), true)
  assert.equal(confirmsPaperclipOwnerRecovery({ok:true}), false)
  assert.equal(confirmsPaperclipOwnerRecovery({ok:false,result:{state:'confirmed'}}), false)
  assert.equal(confirmsPaperclipOwnerRecovery({ok:true,result:{state:'confirmed',email:'fixture@example.test'}}), false)
  assert.equal(confirmsPaperclipOwnerRecovery({ok:true,result:{state:'confirmed'},token:'fixture'}), false)
})

test('mapping requires a confirmed stopped fence and exact project and receipt identifiers', () => {
  const local = { project_id: target.project_id, name: 'New Laravel project', paperclip_project_id: target.run_id }
  const mapping = { revision: 'f'.repeat(64), needs_revoke: false, projects: [local] }
  const admissible = { ...snapshot, admission: { mode: 'off', revision: 'e'.repeat(32), action: 'enable' },
    active: { state: 'confirmed', runs: [] }, mapping }
  assert.deepEqual(paperclipMapping(admissible), mapping)
  const independent = { ...mapping, projects: [{ ...local, needs_revoke: true },
    { ...local, project_id: target.session_id, paperclip_project_id: null }] }
  assert.deepEqual(paperclipMapping({ ...admissible, mapping: independent }), independent)
  assert.equal(paperclipMapping({ ...admissible, mapping: { ...mapping,
    projects: [{ ...local, needs_revoke: 'false' }] } }), undefined)
  assert.equal(paperclipMapping({ ...admissible, active: { state: 'unknown' } }), undefined)
  assert.equal(paperclipMapping({ ...admissible, active: snapshot.active }), undefined)
  assert.equal(paperclipMapping({ ...admissible, admission: { ...admissible.admission, mode: 'open' } }), undefined)
  assert.equal(paperclipMapping({ ...admissible, mapping: { ...mapping, projects: [local, local] } }), undefined)
  assert.equal(paperclipMapping({ ...admissible, mapping: { ...mapping,
    projects: [{ ...local, paperclip_project_id: 'a-project-slug' }] } }), undefined)
  const unlink = { project_id: local.project_id, paperclip_project_id: null, previous_revision: mapping.revision }
  const scoped = { ...unlink, paperclip_project_id: target.run_id, paperclip_company_id: '40000000-0000-4000-8000-000000000044' }
  assert.ok(confirmsMapping({ state: 'confirmed', ...scoped }, scoped))
  for (const company of [undefined, null, target.run_id]) {
    assert.equal(confirmsMapping({ state: 'confirmed', ...scoped, paperclip_company_id: company }, scoped), false)
  }
  assert.equal(paperclipMapping({ ...admissible, mapping: { ...mapping,
    projects: [{ ...local, paperclip_company_id: 'missing' }] } }), undefined)
  assert.ok(confirmsMapping({ state: 'confirmed', ...unlink }, unlink))
  assert.equal(confirmsMapping({ state: 'confirmed', project_id: local.project_id }, unlink), false)
  assert.equal(confirmsMapping({ state: 'confirmed', ...unlink, project_id: target.session_id }, unlink), false)
})

test('native activation is the exact current cap and open fence, not a pending or active run', () => {
  const cap = {profile:'developer', revision:'d'.repeat(32)}
  const candidate = {...project,cap,native_grant:'inactive'}
  const admission = {mode:'open',revision:'f'.repeat(32)}
  const ready = {...snapshot,admission,active:{state:'confirmed',runs:[]}}
  const change = nativeGrantChange(ready,candidate)
  assert.deepEqual(change,{project_id:project.project_id,profile:cap.profile,previous_revision:cap.revision,
    activation_revision:admission.revision})
  assert.equal(nativeGrantChange({...ready,admission:{...admission,mode:'off'}},candidate),undefined)
  assert.equal(nativeGrantChange({...ready,active:snapshot.active},candidate),undefined)
  assert.equal(nativeGrantChange(ready,{...candidate,native_grant:'authorized'}),undefined)
  const receipt = {state:'confirmed',project_id:project.project_id,cap,drain:'not_required',grant:'authorized'}
  assert.ok(confirmsNativeGrant(receipt,change))
  assert.equal(confirmsNativeGrant({...receipt,cap:{...cap,revision:'e'.repeat(32)}},change),false)
  assert.equal(confirmsNativeGrant({...receipt,grant:'unknown'},change),false)
})
