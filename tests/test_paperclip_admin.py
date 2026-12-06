import json
from contextlib import ExitStack, nullcontext
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_maintenance as maintenance
import paperclip_admin as panel
import paperclip_project_cap as project_caps

PROJECT = 'a' * 32
SIBLING = 'b' * 32
SESSION = 'c' * 32
RUN = 'a8106704-279d-454c-a24c-fb0100b87963'
SUCCESSOR = 'e03bff3d-8568-4715-a282-d0422f0665c7'
TARGET = {'project_id': PROJECT, 'session_id': SESSION, 'run_id': RUN}
POLICY = {'projects': {'synthetic-board-project': PROJECT}, 'private_field': 'omit-me'}
GRANT = {'state': 'authorized', 'request': {'project_id': PROJECT, 'agent_id': panel.pc01.AGENT, 'profile': 'developer'}}
LIVE = {**GRANT, 'state': 'running'}
MARKER = {'run_id': RUN, 'deadline': 1000, 'mode': 'late-write'}
REVISION = 'e' * 32
NEXT_REVISION = 'f' * 32
BINDING = '1' * 64
CAP_REQUEST = {'project_id': PROJECT, 'profile': 'read-only', 'previous_revision': REVISION}
RECHECK_BOUND_WORKER = panel.recheck_bound_worker


class PaperclipAdminTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))
        scope = ExitStack()
        self.addCleanup(scope.close)
        self.admin = scope.enter_context(patch.object(panel, 'require_admin_mode'))
        self.scope = scope.enter_context(patch.object(panel.sessions, 'registry_lock', side_effect=lambda **_: nullcontext()))
        self.policy = scope.enter_context(patch.object(panel, 'pilot_policy', return_value=POLICY))
        self.hot = scope.enter_context(patch.object(panel, 'hot_records', return_value={SESSION: GRANT}))
        self.marker = scope.enter_context(patch.object(panel.sessions, 'paperclip_run', return_value=None))
        self.resources = scope.enter_context(patch.object(panel.sessions, 'resource_units', return_value=set()))
        self.ready = scope.enter_context(patch.object(panel, 'live_worker', return_value=True))
        self.permit = scope.enter_context(patch.object(panel.sessions, 'permitted', return_value=True))
        self.recheck = scope.enter_context(patch.object(panel, 'recheck_bound_worker', side_effect=lambda *_: self.permit()))
        self.current = scope.enter_context(patch.object(panel.time, 'clock_gettime_ns', return_value=900))
        self.receipt = scope.enter_context(patch.object(panel.pc01, 'read_settlement', return_value=None))
        self.evidence = scope.enter_context(patch.object(panel, 'settlement_evidence', return_value=None))
        self.controller = scope.enter_context(patch.object(panel.sessions, 'run'))
        self.caps = scope.enter_context(patch.object(panel, 'cap_controller', return_value=None))
        scope.enter_context(patch.object(panel, 'registered', return_value=({'isolated': True, 'slug': 'fixture'}, {}, None)))

    def bind_run(self):
        self.hot.return_value = {SESSION: LIVE}
        self.marker.return_value = MARKER
        self.resources.return_value = {panel.sessions.UNIT_PREFIX + SESSION + '.service'}

    def test_disabled_idle_and_unavailable_distinct(self):
        state = panel.snapshot({})
        self.assertEqual(state['integration'], {'state': 'unknown'})
        self.assertEqual(state['active'], {'state': 'confirmed', 'runs': []})
        self.assertEqual(state['projects'], [{'project_id': PROJECT, 'name': 'fixture', 'cap': None,
                                              'access': {'state': 'unknown'}, 'set_cap_profiles': [],
                                              'browser': {'consent': 'unknown', 'effective': 'unknown', 'supported': None, 'set_consent': []},
                                              'private_mail': {'consent': 'unknown', 'effective': 'unknown',
                                                               'supported': None, 'set_consent': []}}])
        self.assertNotIn('omit-me', json.dumps(state))
        self.policy.return_value = None
        self.assertEqual(panel.snapshot({})['integration'], {'state': 'blocked', 'reason': 'disabled'})
        self.resources.return_value = {'unattributed-unit.service'}
        state = panel.snapshot({})
        self.assertEqual(state['integration'], {'state': 'unknown'})
        self.assertEqual(state['active'], {'state': 'unknown'})

    def test_legacy_run_has_exact_stop_but_cannot_verify_current_policy(self):
        self.bind_run()
        state = panel.snapshot({})
        self.assertEqual(state['integration'], {'state': 'unknown'})
        self.assertEqual(state['executors'], {'model_free': 'unknown', 'qwen': 'unknown', 'codex': 'unknown'})
        self.assertEqual(state['active']['runs'], [{**TARGET, 'state': 'running', 'can_stop': True, 'profile': 'developer'}])
        self.assertTrue(state['capabilities']['stop_exact_run'])
        self.assertFalse(state['capabilities']['project_profile_write'])
        self.policy.return_value = {**POLICY, 'private_field': 'replacement-policy-same-mapping'}
        replacement = panel.snapshot({})
        self.assertEqual(replacement['integration'], {'state': 'unknown'})
        self.assertEqual(replacement['active'], state['active'])
        self.ready.return_value = False
        self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})

    def test_replaced_or_expired_marker_is_unconfirmed(self):
        self.bind_run()
        self.marker.side_effect = [MARKER, {**MARKER, 'run_id': SUCCESSOR}]
        self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})
        self.marker.side_effect = None
        self.current.return_value = MARKER['deadline']
        self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})

    def test_admin_mode_is_checked_before_any_state_or_stop(self):
        self.admin.side_effect = ValueError('administrator required')
        for action, args in [(panel.snapshot, {}), (panel.stop, TARGET)]:
            with self.assertRaisesRegex(ValueError, 'administrator required'):
                action(args)
        self.hot.assert_not_called()
        self.controller.assert_not_called()

    def test_stop_does_not_call_controller_for_wrong_project_run_or_fields(self):
        self.bind_run()
        for target in [{**TARGET, 'project_id': SIBLING}, {**TARGET, 'run_id': SUCCESSOR}]:
            self.assertEqual(panel.stop(target), {**target, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'})
        with self.assertRaises(ValueError):
            panel.stop({**TARGET, 'profile': 'none'})
        self.controller.assert_not_called()

    def test_historical_stop_is_fenced_from_the_successor(self):
        self.bind_run()
        self.marker.return_value = {**MARKER, 'run_id': SUCCESSOR}
        self.evidence.return_value = {**TARGET, 'settlement': 'confirmed', 'outcome': 'revoked', 'reason': 'private'}
        self.assertEqual(panel.stop(TARGET), {**TARGET, 'settlement': 'confirmed', 'outcome': 'revoked'})
        self.controller.assert_not_called()

    def test_wrong_session_on_confirmed_receipt_is_stale(self):
        self.evidence.return_value = {**TARGET, 'settlement': 'confirmed', 'outcome': 'stopped'}
        wrong = {**TARGET, 'session_id': 'd' * 32}
        self.assertEqual(panel.stop(wrong), {**wrong, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'})
        self.controller.assert_not_called()

    def test_prepared_and_unreadable_storage_do_not_claim_staleness(self):
        wrong = {**TARGET, 'session_id': 'd' * 32}
        self.evidence.return_value = {**TARGET, 'settlement': 'prepared', 'outcome': 'stopped'}
        unavailable = {**wrong, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'unavailable'}
        self.assertEqual(panel.stop(wrong), unavailable)
        self.evidence.side_effect = panel.pc01.Refused('invalid protected settlement')
        self.assertEqual(panel.stop(wrong), unavailable)
        self.controller.assert_not_called()

    def test_busy_scope_waits_before_checking_the_tuple_and_never_guesses(self):
        self.bind_run()
        self.scope.side_effect = [BlockingIOError('busy'), nullcontext()]
        with patch.object(panel.time, 'sleep') as wait:
            self.assertEqual(panel.stop({**TARGET, 'project_id': SIBLING})['reason'], 'stale')
        wait.assert_called_once()
        self.scope.side_effect = BlockingIOError('busy')
        with patch.object(panel.time, 'sleep'):
            self.assertEqual(panel.stop(TARGET)['reason'], 'unavailable')
        self.controller.assert_not_called()

    def test_stop_requires_durable_receipt_even_when_cli_reports_success(self):
        self.bind_run()
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout='successful-looking-stdout')
        self.assertEqual(panel.stop(TARGET), {**TARGET, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'unavailable'})
        self.controller.assert_called_once_with(['/usr/bin/python3', '-I', '-S', str(panel.sessions.INSTALLED),
                                                 'stop-paperclip', SESSION, RUN], timeout=24)
        self.receipt.return_value = {**TARGET, 'settlement': 'confirmed', 'outcome': 'stopped'}
        self.assertEqual(panel.stop(TARGET), {**TARGET, 'settlement': 'confirmed', 'outcome': 'stopped'})

    def test_bound_runtime_verification_requires_live_grant_binding_and_cap_revision(self):
        self.bind_run()
        caps = self.caps.return_value = Mock()
        caps.project_binding.return_value = BINDING
        cap = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'draining': False}
        caps.records.return_value = (cap, None)
        caps.snapshot.return_value = cap
        caps.mail_enrolled.return_value = False
        caps.allows.side_effect = lambda item, profile, *, revision, binding, service=None: (
            profile == item['profile'] and revision == item['revision'] and binding == item['binding'])
        self.hot.return_value = {SESSION: {**LIVE, 'paperclip_binding': BINDING}}
        self.marker.return_value = {**MARKER, 'paperclip_binding': BINDING, 'cap_revision': REVISION}
        view = panel.snapshot({})
        self.assertEqual(view['integration'], {'state': 'verified'})
        self.assertEqual(view['projects'][0]['access'], {'state': 'confirmed', 'profile': 'developer'})
        self.assertEqual(view['projects'][0]['cap'], {'profile': 'developer', 'revision': REVISION, 'services': []})
        self.assertNotIn(BINDING, json.dumps(view))
        self.permit.return_value = False
        withdrawn = panel.snapshot({})
        self.assertEqual(withdrawn['integration'], {'state': 'unknown'})
        self.assertTrue(withdrawn['active']['runs'][0]['can_stop'])
        self.permit.return_value = True
        self.marker.return_value = {**self.marker.return_value, 'cap_revision': NEXT_REVISION}
        self.assertEqual(panel.snapshot({})['integration'], {'state': 'unknown'})
        self.marker.return_value = {**self.marker.return_value, 'cap_revision': REVISION}
        self.hot.return_value = {SESSION: {**LIVE, 'paperclip_binding': '2' * 64}}
        self.assertEqual(panel.snapshot({})['projects'][0]['access'], {'state': 'unknown'})

    def test_cap_projection_omits_profile_recovery_for_pending_service_change(self):
        caps = self.caps.return_value = Mock()
        caps.project_binding.return_value = BINDING
        caps.snapshot.side_effect = project_caps.snapshot
        caps.needs_service_selection.side_effect = project_caps.needs_service_selection
        before = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'services': ['browser']}
        after = {**before, 'revision': NEXT_REVISION, 'services': []}
        for saved in (before, after):
            caps.records.return_value = (saved, {'before': before, 'after': after})
            view = panel.snapshot({})
            self.assertEqual(view['projects'][0]['access'], {'state': 'recovery_required'})
            self.assertEqual(view['projects'][0]['set_cap_profiles'], [])
            self.assertFalse(view['capabilities']['project_profile_write'])
            self.assertFalse(view['capabilities']['revoke_and_drain'])
        caps.records.return_value = (before, {'before': before, 'after': {**after, 'profile': 'read-only'}})
        view = panel.snapshot({})
        self.assertEqual(view['projects'][0]['set_cap_profiles'], ['read-only'])
        self.assertTrue(view['capabilities']['project_profile_write'])
        caps.records.return_value = (before, {'before': before, 'after': after})
        caps.project_binding.return_value = '2' * 64
        self.assertEqual(panel.snapshot({})['projects'][0]['set_cap_profiles'], ['none'])

    def test_checkout_and_worker_must_both_survive_final_probe(self):
        worker = Mock(session_id=SESSION, entry={'invocation': '9' * 32})
        with patch.object(panel.time, 'monotonic', return_value=1):
            self.controller.return_value = subprocess.CompletedProcess([], 2)
            self.assertFalse(RECHECK_BOUND_WORKER(worker, MARKER, 2))
            self.ready.assert_not_called()
            self.controller.return_value = subprocess.CompletedProcess([], 0)
            self.ready.return_value = False
            self.assertFalse(RECHECK_BOUND_WORKER(worker, MARKER, 2))
            self.ready.assert_called_once_with(worker, MARKER, timeout=0.8)
            self.ready.return_value = True
            self.assertTrue(RECHECK_BOUND_WORKER(worker, MARKER, 2))

    def test_access_stale_is_typed_and_receipt_must_match(self):
        self.caps.return_value = Mock()
        self.controller.return_value = subprocess.CompletedProcess([], 3, stderr='fixed stale diagnostic')
        self.assertEqual(panel.access(CAP_REQUEST), {'state': 'stale', 'project_id': PROJECT})
        self.controller.assert_called_once_with(['/usr/bin/python3', '-I', '-S', str(panel.sessions.INSTALLED),
                                                 'set-paperclip-project-cap', PROJECT, REVISION, 'read-only'],
                                                timeout=24)
        self.controller.return_value = subprocess.CompletedProcess([], 2, stderr='revision changed')
        self.assertEqual(panel.access(CAP_REQUEST), {'state': 'unconfirmed', 'project_id': PROJECT})
        receipt = {'state': 'confirmed', 'project_id': PROJECT, 'cap': {'profile': 'read-only',
                                                                     'revision': NEXT_REVISION},
                   'drain': 'confirmed'}
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        self.assertEqual(panel.access(CAP_REQUEST), receipt)
        self.controller.return_value = subprocess.CompletedProcess([], 0,
                                                                     stdout=json.dumps({**receipt, 'project_id': SIBLING}))
        self.assertEqual(panel.access(CAP_REQUEST), {'state': 'unconfirmed', 'project_id': PROJECT})

    def test_access_refuses_without_controller_admin_or_exact_fields(self):
        self.assertEqual(panel.access(CAP_REQUEST), {'state': 'unconfirmed', 'project_id': PROJECT})
        for body in ({**CAP_REQUEST, 'scope': 'all'}, {**CAP_REQUEST, 'profile': 'services'}):
            with self.assertRaises(ValueError):
                panel.access(body)
        self.admin.side_effect = ValueError('administrator required')
        with self.assertRaisesRegex(ValueError, 'administrator required'):
            panel.access(CAP_REQUEST)
        self.controller.assert_not_called()

    def test_mail_status_requires_exact_current_cap_and_live_capture(self):
        self.bind_run()
        caps = self.caps.return_value = Mock()
        cap = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'draining': False,
               'services': ['browser', 'private_mail']}
        caps.records.return_value = (cap, None)
        caps.snapshot.return_value = cap
        caps.mail_enrolled.return_value = True
        self.hot.return_value = {SESSION: {**LIVE, 'paperclip_binding': BINDING}}
        self.marker.return_value = {**MARKER, 'paperclip_binding': BINDING, 'cap_revision': REVISION,
                                    'mode': panel.pc01.MAIL_MODE}
        with patch.object(panel, 'mail_capture_live', return_value=False) as observed:
            row = panel.snapshot({})['projects'][0]
            self.assertEqual(row['private_mail']['effective'], 'unknown')
            observed.return_value = True
            self.assertEqual(panel.snapshot({})['projects'][0]['private_mail'], {
                'consent': 'on', 'supported': True, 'effective': 'active', 'set_consent': ['off']})
            caps.allows.return_value = False
            observed.reset_mock()
            self.assertEqual(panel.snapshot({})['projects'][0]['private_mail']['effective'], 'unknown')
            observed.assert_not_called()

    def test_inbox_withdrawal_requires_exact_preserved_selection_and_drain(self):
        caps = self.caps.return_value = Mock()
        caps.read.return_value = {'profile': 'developer', 'revision': REVISION,
                                  'services': ['browser', 'private_mail']}
        caps.records.return_value = (None, None)
        target = {**CAP_REQUEST, 'profile': 'developer', 'services': ['browser']}
        receipt = {'state': 'confirmed', 'project_id': PROJECT,
                   'cap': {'profile': 'developer', 'revision': NEXT_REVISION, 'services': ['browser']},
                   'drain': 'confirmed'}
        self.assertEqual(panel.access({**target, 'services': []})['state'], 'unconfirmed')
        self.controller.assert_not_called()
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            **receipt, 'drain': 'not_required'}))
        self.assertEqual(panel.access(target)['state'], 'unconfirmed')
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        self.assertEqual(panel.access(target), receipt)

    def test_explicit_browser_access_returns_only_matching_controller_receipt(self):
        self.caps.return_value = Mock()
        self.caps.return_value.read.return_value = {'profile': 'developer', 'revision': REVISION, 'services': ['browser']}
        self.caps.return_value.records.return_value = (None, None)
        target = {**CAP_REQUEST, 'profile': 'developer', 'services': []}
        receipt = {'state': 'confirmed', 'project_id': PROJECT,
                   'cap': {'profile': 'developer', 'revision': NEXT_REVISION, 'services': []}, 'drain': 'confirmed'}
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        self.assertEqual(panel.access(target), receipt)
        self.assertEqual(self.controller.call_args.args[0][-2:], ['--services', ''])
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            **receipt, 'cap': {**receipt['cap'], 'services': ['browser']}}))
        self.assertEqual(panel.access(target)['state'], 'unconfirmed')
        for body in ({**target, 'services': ['mail']}, {**target, 'profile': 'read-only'}):
            with self.assertRaises(ValueError):
                panel.access(body)
