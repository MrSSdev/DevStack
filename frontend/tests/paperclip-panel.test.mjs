import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, ws: false } })
after(() => server.close())
const { paperclipServiceState, selectedServiceChange, isPaperclipSnapshot, paperclipExecutionObserved,
  confirmsCapChange, confirmedStopOutcome, paperclipOwnerRecoveryAvailable, confirmsPaperclipOwnerRecovery } =
  await server.ssrLoadModule('/src/lib/paperclip-panel.ts')

const browserConsentControl = (candidate, integration) => {
  const state = paperclipServiceState(candidate, integration, 'browser')
  return state && { action: state.action, consent: state.consent, effective: state.effective }
}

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

test('requires the new exact cap and verified drain before confirming withdrawal', () => {
  const change = { project_id: target.project_id, previous_revision: 'before', profile: 'none' }
  const receipt = { state: 'confirmed', project_id: target.project_id, cap: { profile: 'none', revision: 'after' }, drain: 'confirmed' }
  assert.equal(confirmsCapChange(receipt, change, 'developer'), true)
  assert.equal(confirmsCapChange({ ...receipt, drain: 'not_required' }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, cap: { ...receipt.cap, revision: 'before' } }, change, 'developer'), false)
  assert.equal(confirmsCapChange({ ...receipt, project_id: 'c'.repeat(32) }, change, 'developer'), false)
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
