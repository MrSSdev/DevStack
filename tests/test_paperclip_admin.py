import json
import socket
import tempfile
from contextlib import ExitStack, nullcontext
from pathlib import Path
import os
import tempfile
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


class PaperclipMappingTest(unittest.TestCase):
    def setUp(self):
        scope = self.enterContext(ExitStack())
        self.admin = scope.enter_context(patch.object(panel, 'require_admin_mode'))
        scope.enter_context(patch.object(panel.sessions, 'update_read_lock', return_value=nullcontext()))
        scope.enter_context(patch.object(maintenance, 'operation_lock', return_value=nullcontext()))
        self.fence = {'mode': 'off', 'revision': REVISION, 'targets': []}
        scope.enter_context(patch.object(maintenance, 'read', return_value=self.fence))
        self.inventory = scope.enter_context(patch.object(maintenance, 'inventory', return_value=[]))
        scope.enter_context(patch.object(panel.sessions, 'Journal'))
        self.receipts = scope.enter_context(patch.object(panel.sessions, 'boot_receipts', return_value=[]))
        self.permits = scope.enter_context(patch.object(panel.sessions, 'read_permit', return_value=GRANT))
        self.caps = scope.enter_context(patch.object(panel, 'cap_controller')).return_value
        self.caps.records.return_value = (project_caps.INITIAL, None)
        self.caps.native_workspace_policy.side_effect = project_caps.native_workspace_policy
        self.policy = {'projects': {}, 'company_id': SUCCESSOR, 'agent_id': RUN,
                       'config_stamp': (1, 2, 3, 4, 5), 'api_port': 17443, 'api_cert_sha256': BINDING}
        self.loader = scope.enter_context(patch.object(panel.pc01, 'load_policy', side_effect=lambda: self.policy))
        self.isolated = {'project_id': PROJECT, 'isolation_id': PROJECT, 'engine': 'laravel',
                         'engine_status': 'ready', 'db_name': '', 'db_user': ''}
        scope.enter_context(patch.object(panel, 'read_control_json', return_value={'new-project': self.isolated}))
        scope.enter_context(patch.object(panel, 'registered', return_value=(
            {'slug': 'new-project', 'isolated': True}, PROJECT, None)))
        self.saved = scope.enter_context(patch.object(panel.sessions, 'replace_private', side_effect=self.replace))

    def replace(self, path, payload):
        self.assertEqual(path, panel.pc01.CONFIG)
        self.policy = {**json.loads(payload), 'config_stamp': (1, 1 + self.policy['config_stamp'][1], 3, 4, len(payload))}

    def change(self, remote=RUN, revision=None):
        return panel.mapping({'project_id': PROJECT, 'paperclip_project_id': remote,
                              'previous_revision': revision or panel.mapping_revision(self.policy, self.fence)})

    def test_create_unlink_and_old_revision_rejected_without_grant(self):
        base = self.policy.copy()
        prior = panel.mapping_revision(base, self.fence)
        self.assertEqual('confirmed', self.change()['state'])
        self.assertEqual({RUN: PROJECT}, self.policy['projects'])
        self.assertEqual({k: v for k, v in base.items() if k not in ('projects', 'config_stamp')},
                         {k: v for k, v in self.policy.items() if k not in ('projects', 'config_stamp')})
        previous_binding = project_caps.project_binding(PROJECT, self.policy)
        self.assertIsNotNone(previous_binding)
        self.assertEqual({'state': 'stale'}, self.change(SUCCESSOR, prior))
        self.assertEqual('confirmed', self.change(SUCCESSOR)['state'])
        self.assertNotEqual(previous_binding, project_caps.project_binding(PROJECT, self.policy))
        self.assertEqual('confirmed', self.change(None)['state'])
        self.assertIsNone(project_caps.project_binding(PROJECT, self.policy))

    def test_first_and_last_native_mapping_without_a_default_organization(self):
        self.policy['native_environment_id'] = self.policy.pop('agent_id')
        self.policy.update(company_id=None, late_write_issue_ids=[], project_companies={}, project_revisions={})
        self.permits.return_value = None
        self.caps.read.return_value = {'revision': REVISION}
        view = panel.mapping_view(self.policy, self.fence, self.caps)
        self.assertNotIn('paperclip_company_id', view['projects'][0])
        request = {'project_id': PROJECT, 'paperclip_project_id': RUN,
                   'previous_revision': view['revision']}
        self.assertEqual(panel.mapping(request, scoped=True)['state'], 'blocked')
        request['paperclip_company_id'] = SUCCESSOR
        self.assertEqual(panel.mapping(request)['state'], 'blocked')
        self.saved.assert_not_called()
        self.fence['mode'] = 'open'
        request['previous_revision'] = panel.mapping_revision(self.policy, self.fence)
        self.assertEqual(panel.mapping(request, scoped=True)['cap_revision'], REVISION)
        self.assertIsNone(self.policy['company_id'])
        self.assertEqual(self.policy['project_companies'], {RUN: SUCCESSOR})
        self.assertTrue(panel.pc01.company_enrolled(self.policy, SUCCESSOR))
        self.assertIsNotNone(project_caps.project_binding(None, self.policy))
        self.assertEqual(panel.mapping(request, scoped=True)['state'], 'stale')
        unlink = {'project_id': PROJECT, 'paperclip_project_id': None,
                  'previous_revision': panel.mapping_revision(self.policy, self.fence)}
        with patch.object(panel, 'owner_settled', return_value=False) as idle:
            self.assertEqual(panel.mapping(unlink, scoped=True)['state'], 'blocked')
            self.assertEqual(self.policy['projects'], {RUN: PROJECT})
            idle.return_value = True
            self.assertEqual(panel.mapping(unlink, scoped=True)['state'], 'confirmed')
        for field in ('projects', 'project_companies', 'project_revisions'):
            self.assertEqual(self.policy[field], {})
        self.assertIsNone(self.policy['company_id'])
        self.assertFalse(panel.pc01.company_enrolled(self.policy, SUCCESSOR))
        self.assertIsNone(project_caps.project_binding(None, self.policy))

    def test_scoped_board_change_keeps_busy_sibling_and_fences_chat_and_target(self):
        self.policy['native_environment_id'] = self.policy.pop('agent_id')
        self.policy.update(late_write_issue_ids=[], projects={SUCCESSOR: SIBLING})
        self.fence['mode'] = 'open'
        before = project_caps.project_binding(SIBLING, self.policy)
        request = {'project_id': PROJECT, 'paperclip_project_id': RUN, 'paperclip_company_id': SUCCESSOR,
                   'previous_revision': panel.mapping_revision(self.policy, self.fence)}
        self.permits.return_value = None
        self.assertEqual(panel.mapping(request)['state'], 'blocked')
        for target in (PROJECT, None):
            self.inventory.return_value = [{'project_id': target}]
            self.assertEqual(panel.mapping(request, scoped=True)['state'], 'blocked')
        self.inventory.return_value = [{'project_id': SIBLING}]
        self.caps.read.return_value = {'revision': REVISION}
        self.assertEqual(panel.mapping(request, scoped=True)['cap_revision'], REVISION)
        self.assertEqual(before, project_caps.project_binding(SIBLING, self.policy))
        self.assertEqual(self.fence['mode'], 'open')

    def test_team_mapping_preserves_sibling_and_fences_environment_change(self):
        self.policy['native_environment_id'] = self.policy.pop('agent_id')
        self.test_native_mapping_preserves_other_idle_grants_and_rejects_stale_unlink()
        before = project_caps.project_binding(SIBLING, self.policy)
        self.policy['native_environment_id'] = SUCCESSOR
        self.assertNotEqual(before, project_caps.project_binding(SIBLING, self.policy))

    def test_native_mapping_preserves_other_idle_grants_and_rejects_stale_unlink(self):
        self.policy['late_write_issue_ids'] = []
        self.policy['projects'] = {SUCCESSOR: SIBLING}
        original = project_caps.project_binding(SIBLING, self.policy)
        cap = dict(project_caps.INITIAL, profile='developer', binding=original, revision=REVISION)
        self.caps.records.side_effect = lambda local: (cap if local == SIBLING else project_caps.INITIAL, None)
        self.receipts.return_value = [Path('sibling.permit')]
        idle = dict(GRANT, request=dict(GRANT['request'], project_id=SIBLING, session_id=SESSION),
                    paperclip_binding=original, nonce=REVISION)
        self.permits.return_value = dict(idle, state='starting', invocation=NEXT_REVISION)
        records, markers = {SESSION: idle}, {}
        self.enterContext(patch.object(panel, 'pilot_records', return_value=(records, markers)))
        for conflict in (dict(idle, state='running'), dict(idle, nonce=NEXT_REVISION)):
            records[SESSION] = conflict
            self.assertEqual('blocked', self.change()['state'])
        records[SESSION] = idle
        markers[SESSION] = MARKER
        self.assertEqual('blocked', self.change()['state'])
        markers.clear()
        before = panel.mapping_revision(self.policy, self.fence)
        self.assertEqual('confirmed', self.change()['state'])
        self.assertEqual('stale', self.change(None, before)['state'])
        added = project_caps.project_binding(PROJECT, self.policy)
        third = '40000000-0000-4000-8000-000000000003'
        third_local = 'd' * 32
        record = dict(self.isolated, project_id=third_local, isolation_id=third_local)
        with (patch.object(panel, 'registered', return_value=({'isolated': True, 'slug': 'orchard'}, third_local, None)),
              patch.object(panel, 'read_control_json', return_value={'orchard': record})):
            self.assertEqual('confirmed', panel.mapping({
                'project_id': third_local, 'paperclip_project_id': third,
                'previous_revision': panel.mapping_revision(self.policy, self.fence)})['state'])
        self.assertEqual({SUCCESSOR: SIBLING, RUN: PROJECT, third: third_local}, self.policy['projects'])
        self.assertEqual(added, project_caps.project_binding(PROJECT, self.policy))
        self.assertEqual('blocked', panel.mapping({
            'project_id': SIBLING, 'paperclip_project_id': None,
            'previous_revision': panel.mapping_revision(self.policy, self.fence)})['state'])
        self.assertEqual('confirmed', self.change(None)['state'])
        self.assertNotIn(RUN, self.policy['project_revisions'])
        self.assertEqual('confirmed', self.change()['state'])
        self.assertNotEqual(added, project_caps.project_binding(PROJECT, self.policy))
        self.assertEqual(original, project_caps.project_binding(SIBLING, self.policy))
        self.assertEqual('developer', project_caps.snapshot(SIBLING, cap, None, original)['profile'])
        self.caps.records.side_effect = None
        self.assertEqual('blocked', panel.mapping({
            'project_id': SIBLING, 'paperclip_project_id': None,
            'previous_revision': panel.mapping_revision(self.policy, self.fence)})['state'])

    def test_company_change_requires_withdrawal_and_never_transfers_a_grant(self):
        company = '40000000-0000-4000-8000-000000000022'
        def link():
            return panel.mapping({'project_id': PROJECT, 'paperclip_project_id': RUN,
                                  'paperclip_company_id': company,
                                  'previous_revision': panel.mapping_revision(self.policy, self.fence)})

        self.assertEqual('blocked', link()['state'])  # legacy pilot
        self.policy['native_environment_id'] = self.policy.pop('agent_id')
        self.policy.update(late_write_issue_ids=[], projects={SUCCESSOR: SIBLING, RUN: PROJECT})
        sibling = project_caps.project_binding(SIBLING, self.policy)
        before = project_caps.project_binding(PROJECT, self.policy)
        saved = dict(project_caps.INITIAL, binding=before, profile='developer', revision=REVISION,
                     services=['dependencies', 'browser'])
        self.caps.records.side_effect = lambda local: (saved if local == PROJECT else project_caps.INITIAL, None)
        self.assertEqual('blocked', link()['state'])
        self.saved.assert_not_called()
        self.caps.records.side_effect = None
        self.assertEqual(link(), {'state': 'confirmed', 'project_id': PROJECT, 'paperclip_project_id': RUN,
                                  'paperclip_company_id': company})
        self.assertEqual(self.policy['project_companies'], {RUN: company, SUCCESSOR: SUCCESSOR})
        self.assertEqual(panel.mapping_view(self.policy, self.fence, self.caps)['projects'][0]['paperclip_company_id'],
                         company)
        self.assertEqual(self.change()['state'], 'blocked')
        after = project_caps.project_binding(PROJECT, self.policy)
        self.assertNotEqual(before, after)
        current = project_caps.snapshot(PROJECT, saved, None, after)
        self.assertEqual(current['profile'], 'none')
        self.assertFalse(current.get('services'))
        # The local inventory is already idle. Owner cleanup can still be pending.
        import paperclip_native_owner as owner
        with (tempfile.TemporaryDirectory() as work, patch.object(owner, 'RUNTIME', Path(work)),
              patch.object(panel, 'protected_parents'), patch.object(panel, 'protected_control'),
              patch.object(owner, 'load_qualification_record') as record):
            record.return_value = {'state': 'drain_pending'}
            with patch.object(owner, 'native_task_resources_present', return_value=False):
                self.assertEqual(self.change(None)['state'], 'blocked')
            record.return_value = {'state': 'settled'}
            with patch.object(owner, 'native_task_resources_present', return_value=True):
                self.assertEqual(self.change(None)['state'], 'blocked')
            self.assertTrue(panel.pc01.company_enrolled(self.policy, company))
            with patch.object(owner, 'native_task_resources_present', return_value=False):
                self.assertEqual(self.change(None)['state'], 'confirmed')
        self.assertNotIn('project_companies', self.policy)
        self.assertFalse(panel.pc01.company_enrolled(self.policy, company))
        self.assertEqual(self.change()['state'], 'confirmed')
        self.assertNotEqual(before, project_caps.project_binding(PROJECT, self.policy))
        self.assertEqual(sibling, project_caps.project_binding(SIBLING, self.policy))

    def test_mapping_shows_only_affected_native_row_and_blocks_pending_intent(self):
        self.policy.update(late_write_issue_ids=[], projects={RUN: PROJECT, SUCCESSOR: SIBLING})
        self.caps.records.side_effect = lambda local: ({'profile': 'read-only' if local == PROJECT else 'none'}, None)
        view = panel.mapping_view(self.policy, self.fence, self.caps)
        self.assertFalse(view['needs_revoke'])
        self.assertTrue(view['projects'][0]['needs_revoke'])
        self.assertEqual('blocked', self.change(None)['state'])
        self.caps.records.side_effect = lambda local: (project_caps.INITIAL, {} if local == SIBLING else None)
        self.assertEqual('blocked', self.change(None)['state'])
        self.saved.assert_not_called()

    def test_admission_stop_inventory_cap_and_permit_all_must_be_clear(self):
        self.fence['mode'] = 'open'
        self.assertEqual({'state': 'blocked'}, self.change())
        self.fence['mode'] = 'off'
        self.inventory.return_value = [TARGET]
        self.assertEqual({'state': 'blocked'}, self.change())
        self.inventory.return_value = []
        self.caps.records.return_value = ({'profile': 'developer'}, None)
        self.assertEqual({'state': 'blocked'}, self.change())
        self.caps.records.return_value = (project_caps.INITIAL, {})
        self.assertEqual({'state': 'blocked'}, self.change())
        self.caps.records.return_value = (project_caps.INITIAL, None)
        self.receipts.return_value = [Path(PROJECT + '.' + panel.pc01.AGENT + '.permit')]
        self.assertEqual({'state': 'blocked'}, self.change())
        self.saved.assert_not_called()

    def test_noop_after_possible_failed_directory_sync_confirms_only_after_resync(self):
        self.policy['projects'][RUN] = PROJECT
        with patch.object(panel.sessions, 'sync_directory', side_effect=[OSError('fsync'), None]) as sync:
            self.assertEqual({'state': 'unconfirmed'}, self.change())
            self.assertEqual('confirmed', self.change()['state'])
        self.assertEqual([call.args for call in sync.call_args_list], [(panel.pc01.CONFIG.parent,)] * 2)
        self.saved.assert_not_called()

    def test_mapping_requires_protected_native_policy_and_ready_isolation(self):
        self.isolated['isolation_publish_pending'] = True
        self.assertEqual({'state': 'blocked'}, self.change())
        self.isolated.pop('isolation_publish_pending')
        self.policy['codex_subscription'] = {}
        self.assertEqual({'state': 'blocked'}, self.change())
        del self.policy['codex_subscription']
        self.policy['projects'][RUN] = SIBLING
        self.assertEqual({'state': 'duplicate'}, self.change())
        self.admin.side_effect = ValueError('authentication required')
        with self.assertRaises(ValueError):
            self.change()
        self.saved.assert_not_called()

    def test_only_the_protected_isolated_database_reservation_is_mappable(self):
        self.isolated.update(database=True, db_name='fixture', db_user='fixture')
        self.assertEqual(self.change()['state'], 'blocked')
        self.isolated['isolated_database_owner'] = REVISION
        with patch.object(panel.sessions, 'installed_core') as core:
            proof = core.return_value._registered_isolated_database
            proof.return_value = {'reservation_id': NEXT_REVISION}
            self.assertEqual(self.change()['state'], 'blocked')
            self.assertEqual(panel.mapping_view(self.policy, self.fence, self.caps)['projects'], [])
            proof.return_value = {'reservation_id': REVISION}
            self.assertEqual(self.change()['state'], 'confirmed')
            proof.assert_called_with('new-project', project_id=PROJECT)

    def test_panel_mapping_list_contains_only_local_choice_and_remote_id(self):
        row = panel.mapping_view(self.policy, self.fence, self.caps)
        self.assertEqual(row['projects'], [{'project_id': PROJECT, 'name': 'new-project', 'paperclip_project_id': None}])
        self.assertEqual(set(row), {'projects', 'revision', 'needs_revoke'})
        self.fence['mode'] = 'draining'
        self.assertIsNone(panel.mapping_view(self.policy, self.fence, self.caps))


class PaperclipHistoryTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(panel.sessions, 'SESSION_STATE', directory / 'sessions'))
        self.enterContext(patch.object(panel.sessions, 'registry_lock', side_effect=lambda **_: nullcontext()))
        self.enterContext(patch.object(panel.sessions, 'private_directory'))
        self.enterContext(patch.object(panel.sessions, 'private_file',
                                       side_effect=lambda path, _: os.open(path, os.O_RDONLY | os.O_NOFOLLOW)))
        self.enterContext(patch('project_isolation_preflight.protected_parents'))
        self.enterContext(patch.object(panel, 'require_admin_mode'))
        self.hot = self.enterContext(patch.object(panel, 'pilot_records', return_value=({}, {})))
        self.path = panel.pc01.ledger_path(RUN)
        self.receipt = {**TARGET, 'profile': 'developer', 'agent_id': panel.pc01.AGENT, 'generation': REVISION,
                        'state': 'authorized', 'reason': None, 'schema': 1, 'settlement': 'confirmed', 'outcome': 'stopped'}

    def history(self):
        return panel.snapshot({'view': 'history'})['sessions']

    def test_exact_persistent_history_distinguishes_successor_and_recovery(self):
        self.assertEqual(self.history(), [])
        self.path.parent.mkdir()
        self.path.touch()
        self.path.with_name('subscription-' + RUN).write_text('not a run')
        self.assertEqual(self.history(), [])
        self.path.write_bytes(panel.sessions.encoded(self.receipt))
        other = self.path.with_name(SUCCESSOR)
        other.write_bytes(panel.sessions.encoded(dict(self.receipt, run_id=SUCCESSOR, outcome='revoked')))
        os.utime(self.path, (100, 100))
        self.assertEqual([row['run_id'] for row in self.history()], [SUCCESSOR, RUN])
        self.hot.return_value = ({SESSION: LIVE}, {SESSION: {**MARKER, 'run_id': SUCCESSOR}})
        expected = {**TARGET, 'profile': 'developer', 'outcome': 'stopped', 'recorded_at': 100000}
        self.assertEqual(self.history(), [expected])
        self.hot.return_value[0][SESSION] = dict(LIVE, state='recovery_required')
        recovery = {**TARGET, 'run_id': SUCCESSOR, 'profile': 'developer', 'outcome': 'recovery_required'}
        self.assertEqual(self.history(), [recovery, expected])
        self.assertEqual(json.loads(self.path.read_bytes()), self.receipt)

    def test_refuse_partial_or_mismatched_history_without_changing_records(self):
        self.path.parent.mkdir()
        for bad in [dict(self.receipt, run_id=SUCCESSOR), dict(self.receipt, settlement='prepared'),
                    dict(self.receipt, outcome='succeeded'), dict(self.receipt, extra=True)]:
            self.path.write_bytes(panel.sessions.encoded(bad))
            with self.assertRaises((ValueError, panel.sessions.SessionError)):
                self.history()
            self.assertEqual(json.loads(self.path.read_bytes()), bad)

    def test_display_limit_is_not_retention(self):
        self.path.parent.mkdir()
        for index in range(25):
            run = '40000000-0000-4000-8000-%012d' % index
            path = self.path.with_name(run)
            path.write_bytes(panel.sessions.encoded(dict(self.receipt, run_id=run)))
            os.utime(path, (100 + index, 100 + index))
        rows = self.history()
        self.assertEqual([row['recorded_at'] for row in rows], list(range(124000, 104000, -1000)))
        self.assertEqual(len(list(self.path.parent.iterdir())), 25)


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

    def test_idle_channel_is_advisory_only_and_requires_a_stable_view(self):
        self.policy.return_value = dict(POLICY, native_environment_id=RUN, company_id=SUCCESSOR)
        with patch.object(panel, 'idle_channel_observed', return_value=False) as observed:
            before = panel.snapshot({})
            observed.return_value = 2
            after = panel.snapshot({})
            self.assertEqual(after['integration'].pop('channels'), 2)
            self.assertEqual(after['integration'].pop('channel'), 'recent')
            self.assertEqual(after, before)
            self.assertEqual(after['integration']['state'], 'unknown')
            self.assertEqual(after['executors']['codex'], 'unknown')
            self.assertFalse(after['capabilities']['stop_exact_run'])
            with patch.object(maintenance, 'read', side_effect=[maintenance.INITIAL, dict(maintenance.INITIAL, mode='off')]):
                self.assertNotIn('channel', panel.snapshot({})['integration'])
            observed.reset_mock()
            self.bind_run()
            active = panel.snapshot({})
            observed.assert_called_once()
            self.assertNotIn('channel', active['integration'])

    def test_channel_timeout_does_not_hide_the_idle_state(self):
        self.policy.return_value = dict(POLICY, native_environment_id=RUN, company_id=SUCCESSOR)
        with (patch('paperclip_native_owner.enrolled_settings', return_value={'core_unit': 'fixture.service'}),
              patch('paperclip_native_lifetime.recent_channel', side_effect=subprocess.TimeoutExpired('fixture', .5))):
            state = panel.snapshot({})
        self.assertEqual(state['integration'], {'state': 'unknown'})
        self.assertEqual(state['active'], {'state': 'confirmed', 'runs': []})

    def test_chat_snapshot_and_stop_do_not_select_a_project(self):
        target = dict(TARGET, project_id=None)
        self.policy.return_value = dict(projects={}, native_environment_id=RUN, late_write_issue_ids=[],
                                        company_id=SUCCESSOR, api_port=17443, api_cert_sha256=BINDING,
                                        config_stamp=(1, 2, 3, 4, 5))
        binding = project_caps.project_binding(None, self.policy.return_value)
        self.hot.return_value = {SESSION: dict(LIVE, paperclip_binding=binding,
                                  request=dict(GRANT['request'], project_id=None, profile='read-only'))}
        self.marker.return_value = dict(MARKER, mode='native-exec', native_chat=True,
                                        paperclip_binding=binding, cap_revision=binding[:32])
        self.caps.return_value = project_caps
        with (patch.object(panel.pc01, 'load_policy', return_value=self.policy.return_value),
              patch.object(project_caps, 'browser_runtime_available', return_value=False)):
            state = panel.snapshot({})
        self.assertEqual(state['projects'], [])
        self.assertEqual(state['integration'], {'state': 'verified'})
        self.assertEqual(state['active']['runs'], [{**target, 'state': 'running', 'can_stop': True,
                                                   'profile': 'read-only', 'executor': 'native_runner'}])
        self.assertEqual(panel.stop(TARGET)['reason'], 'stale')
        self.controller.assert_not_called()
        self.receipt.return_value = dict(target, settlement='confirmed', outcome='stopped')
        self.assertEqual(panel.stop(target), self.receipt.return_value)
        self.controller.assert_called_once()

    def test_lost_owner_keeps_exact_stop_without_claiming_live_services(self):
        self.bind_run()
        self.hot.return_value = {SESSION: dict(LIVE, state='recovery_required')}
        self.ready.return_value = False
        self.marker.return_value = dict(MARKER, mode='native-exec', native_task_id=SUCCESSOR, native_lease_id=RUN,
                                        native_owner_unit='fixture', deadline=1)
        with patch.object(panel.sessions, 'native_host_state', return_value='owner-lost') as host:
            state = panel.snapshot({})
            self.assertEqual(state['active'], {'state': 'confirmed', 'runs': [
                {**TARGET, 'profile': 'developer', 'can_stop': True, 'state': 'recovery_required'}]})
            self.assertEqual(state['integration']['state'], 'unknown')
            self.assertEqual(state['projects'][0]['access']['state'], 'unknown')
            self.recheck.assert_not_called()
            host.side_effect = ['owner-lost', 'drained']
            self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})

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
        for action, args in [(panel.snapshot, {}), (panel.snapshot, {'view': 'history'}), (panel.stop, TARGET)]:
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

    def test_fenced_native_drain_keeps_sibling_stop_but_never_claims_service_access(self):
        self.bind_run()
        sibling = 'f' * 32
        self.hot.return_value[sibling] = dict(LIVE, request=dict(LIVE['request'], project_id=SIBLING))
        draining = dict(MARKER, mode='native-exec', native_host_fence=True, native_lease_id=SUCCESSOR)
        self.marker.side_effect = lambda worker: draining if worker.session_id == SESSION else dict(MARKER, run_id=SUCCESSOR)
        self.ready.side_effect = lambda worker, marker: worker.session_id == sibling
        with patch.object(panel.sessions, 'native_host_state', return_value='stopping') as host, \
                patch.object(panel.sessions, 'native_lease_socket', return_value=None) as lease:
            view = panel.snapshot({})
            self.assertEqual(view['active'], {'state': 'confirmed', 'runs': [
                {**TARGET, 'profile': 'developer', 'state': 'stopping', 'can_stop': False},
                {'project_id': SIBLING, 'session_id': sibling, 'run_id': SUCCESSOR,
                 'profile': 'developer', 'state': 'running', 'can_stop': True}]})
            self.assertEqual(view['integration']['state'], 'unknown')
            self.assertEqual(view['projects'][0]['access']['state'], 'unknown')
            lease.return_value = object()
            self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})
            lease.return_value = None
            host.side_effect = ['stopping', 'drained']
            self.assertEqual(panel.snapshot({})['active'], {'state': 'unknown'})

    def test_native_stop_waits_for_exact_receipt_without_stopping_again(self):
        self.bind_run()
        self.marker.return_value = dict(MARKER, mode='native-exec', native_task_id=SUCCESSOR)
        self.controller.side_effect = panel.sessions.SessionError('Native Runner host drain is unconfirmed')
        pending = dict(TARGET, settlement='unconfirmed', outcome=None, reason='pending')
        self.assertEqual(panel.stop(TARGET), pending)
        query = dict(TARGET, view='settlement')
        self.marker.return_value = dict(MARKER, run_id=SUCCESSOR)
        self.assertEqual(panel.snapshot(query), pending)
        confirmed = dict(TARGET, settlement='confirmed', outcome='stopped')
        self.receipt.return_value = dict(confirmed, project_id=SIBLING)
        self.assertEqual(panel.snapshot(query)['reason'], 'stale')
        self.receipt.return_value = dict(confirmed, profile='developer')
        self.assertEqual(panel.snapshot(query), confirmed)
        self.receipt.assert_called_with(RUN, SESSION)
        self.controller.assert_called_once()
        self.scope.assert_called_once()
        with self.assertRaises(ValueError):
            panel.snapshot(dict(query, extra=True))
        self.admin.side_effect = ValueError('administrator required')
        with self.assertRaisesRegex(ValueError, 'administrator required'):
            panel.snapshot(query)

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
        caps.dependency_tools.return_value = nullcontext()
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
        from paperclip_native_exec import MODE
        self.assertEqual(view['executors']['model_free'], 'verified')
        self.assertNotIn('executor', view['active']['runs'][0])
        self.marker.return_value = {**self.marker.return_value, 'mode': MODE}
        native = panel.snapshot({})
        self.assertEqual(native['active']['runs'][0], {
            **TARGET, 'profile': 'developer', 'state': 'running', 'can_stop': True, 'executor': 'native_runner'})
        self.assertEqual(native['executors'], {'model_free': 'unknown', 'codex': 'unknown', 'qwen': 'unknown'})
        self.permit.return_value = False
        withdrawn = panel.snapshot({})
        self.assertNotIn('executor', withdrawn['active']['runs'][0])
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
        caps.dependency_tools.return_value = nullcontext()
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

    def test_native_activation_uses_only_fixed_revision_bound_controller_path(self):
        target = {**CAP_REQUEST, 'activation_revision': REVISION}
        receipt = {'state': 'confirmed', 'project_id': PROJECT, 'cap': {
            'profile': 'read-only', 'revision': REVISION}, 'drain': 'not_required', 'grant': 'authorized'}
        self.caps.return_value = Mock()
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        self.assertEqual(panel.access(target), receipt)
        self.controller.assert_called_once_with(['/usr/bin/python3', '-I', '-S', str(panel.sessions.INSTALLED),
                                                'activate-paperclip-project-grant', PROJECT, REVISION, REVISION,
                                                'read-only'], timeout=24)
        for received in ({**receipt, 'project_id': SIBLING}, {**receipt, 'grant': 'missing'},
                         {**receipt, 'cap': {'profile': 'read-only', 'revision': NEXT_REVISION}}):
            self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(received))
            self.assertEqual(panel.access(target), {'state': 'unconfirmed', 'project_id': PROJECT})
        self.controller.reset_mock()
        for bad in ({**target, 'agent_id': 'other'}, {**target, 'profile': 'none'},
                    {**target, 'services': []}, {**target, 'activation_revision': 'invalid'}):
            with self.assertRaises((ValueError, panel.sessions.SessionError)):
                panel.access(bad)
        self.controller.assert_not_called()

    def test_native_activation_does_not_replace_active_or_duplicate_idle_grant(self):
        from types import SimpleNamespace
        import project_isolation_preflight

        journal = SimpleNamespace(records={}, base=Path('/synthetic-session-state'))
        fence = {'mode': 'open', 'revision': REVISION}
        cap = {'profile': 'developer', 'revision': NEXT_REVISION, 'draining': False, 'binding': BINDING}
        worker = Mock(runtime_directory='not-real', output=Path('/synthetic-session-state/not-real-output'),
                      record=Path('/synthetic-session-state/not-real-record'))
        worker.observe.return_value = ('absent', None)
        entry = {**GRANT, 'binding': {'services': []}, 'paperclip_binding': BINDING}
        with (patch.object(panel.sessions, 'update_read_lock', nullcontext),
              patch.object(maintenance, 'read', return_value=fence),
              patch.object(panel.sessions, 'protected_parents'),
              patch.object(project_isolation_preflight, 'protected_control'),
              patch.object(panel.pc01, 'load_policy', return_value=POLICY),
              patch.object(project_caps, 'read', return_value=cap),
              patch.object(project_caps, 'project_binding', return_value=BINDING),
              patch.object(project_caps, 'require_project'),
              patch.object(panel.sessions, 'Journal', return_value=journal),
              patch.object(panel.sessions, 'DurableSession', return_value=worker),
              patch.object(panel.sessions, 'verified_binding'),
              patch.object(panel.sessions, 'lookup', return_value=worker),
              patch.object(panel.sessions, 'read_permit', return_value=None) as permit,
              patch.object(panel.sessions, 'start', return_value={'state': 'authorized', 'session_id': SESSION}) as start):
            with self.assertRaises(project_caps.StaleRevision):
                panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, NEXT_REVISION, 'developer')
            with self.assertRaises(panel.sessions.SessionError):
                panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'read-only')
            fence['mode'] = 'off'
            with self.assertRaisesRegex(panel.sessions.SessionError, 'admissions are closed'):
                panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'developer')
            fence['mode'] = 'open'
            start.assert_not_called()
            self.assertEqual(panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'developer')['grant'],
                             'authorized')
            self.assertEqual(start.call_args.args[1], PROJECT)
            self.assertEqual(start.call_args.args[3], panel.pc01.AGENT)
            self.assertEqual(start.call_args.kwargs, {'profile': 'developer', 'services': []})

            start.reset_mock()
            permit.return_value = entry
            journal.records = {SESSION: entry}
            self.assertEqual(panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'developer')['grant'],
                             'authorized')
            start.assert_not_called()
            cap['services'] = ['mariadb']
            with patch.object(project_caps, 'require_database') as verify:
                panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'developer')
                verify.assert_called_once_with(PROJECT, BINDING)
                self.assertEqual(start.call_args.kwargs, {'profile': 'developer', 'services': ['mariadb']})
            start.reset_mock()
            cap['services'] = []
            self.marker.return_value = MARKER
            with self.assertRaisesRegex(panel.sessions.SessionError, 'already has work'):
                panel.sessions.activate_paperclip_grant(PROJECT, NEXT_REVISION, REVISION, 'developer')
            start.assert_not_called()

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
        caps.dependency_tools.return_value = nullcontext()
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

    def test_native_inbox_only_for_verified_current_worker_with_live_listeners(self):
        from paperclip_native_exec import MODE
        self.bind_run()
        caps = self.caps.return_value = Mock()
        caps.native_workspace_policy.return_value = True
        caps.dependency_tools.return_value = nullcontext()
        services = ['dependencies', 'browser', 'private_mail', 'mariadb']
        cap = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'draining': False,
               'services': services}
        caps.records.return_value = (cap, None)
        caps.snapshot.return_value = cap
        self.hot.return_value = {SESSION: {**LIVE, 'paperclip_binding': BINDING, 'binding': {'services': services}}}
        self.marker.return_value = {**MARKER, 'paperclip_binding': BINDING, 'cap_revision': REVISION, 'mode': MODE}
        with (patch.object(panel, 'mail_capture_live', return_value=True) as observed,
              patch.object(panel, 'browser_companion', return_value=True),
              patch('project_workspace.private_mail_files', return_value=('fixture',))):
            def state():
                return panel.snapshot({})['projects'][0]['private_mail']['effective']
            self.assertEqual(state(), 'active')
            self.assertTrue(observed.call_args.kwargs['native'])
            observed.return_value = False
            self.assertEqual(state(), 'unknown')
            observed.reset_mock()
            caps.allows.return_value = False
            self.assertEqual(state(), 'unknown')
            observed.assert_not_called()

    def test_native_mail_requires_both_owned_listeners_in_private_network(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket() as smtp, socket.socket() as http:
            process = Path(temp)
            for directory in ('net', 'ns', 'fd'):
                (process / directory).mkdir()
            (process / 'ns/net').touch()
            table = process / 'net/tcp'
            for name, sock in (('smtp', smtp), ('http', http)):
                (process / 'fd' / name).symlink_to(f'/proc/self/fd/{sock.fileno()}')

            def row(port, name):
                inode = (process / 'fd' / name).stat().st_ino
                return f'0: 0100007F:{port:04X} - 0A - - - - - {inode}\n'
            table.write_text(row(1025, 'smtp') + row(8025, 'http'))
            self.assertTrue(panel.native_mail_listening(process, float('inf')))
            self.assertFalse(panel.native_mail_listening(process, 0))
            table.write_text(row(8025, 'http'))
            self.assertFalse(panel.native_mail_listening(process, float('inf')))
            table.write_text(row(8025, 'http') + '0: 0100007F:0401 - 0A - - - - - 0\n')
            self.assertFalse(panel.native_mail_listening(process, float('inf')))

    def test_packages_and_database_require_two_separate_confirmations(self):
        caps = self.caps.return_value = Mock()
        cap = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'services': []}
        caps.read.return_value = cap
        caps.records.return_value = (None, None)
        caps.project_binding.return_value = BINDING
        target = {**CAP_REQUEST, 'profile': 'developer', 'services': ['dependencies', 'mariadb']}
        self.assertEqual(panel.access(target)['state'], 'unconfirmed')
        cap['services'] = ['mariadb']
        caps.dependency_tools.side_effect = ValueError('missing release')
        self.assertEqual(panel.access(target)['state'], 'unconfirmed')
        self.controller.assert_not_called()
        caps.dependency_tools.side_effect = None
        caps.dependency_tools.return_value = nullcontext()
        receipt = {'state': 'confirmed', 'project_id': PROJECT, 'drain': 'not_required',
                   'cap': {'profile': 'developer', 'revision': NEXT_REVISION, 'services': target['services']}}
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        self.assertEqual(panel.access(target), receipt)
        self.assertEqual(self.controller.call_args.args[0][-2:], ['--services', 'dependencies,mariadb'])

    def test_native_inbox_requires_single_change_and_current_supported_publication(self):
        caps = self.caps.return_value = Mock()
        caps.native_workspace_policy.return_value = True
        caps.dependency_tools.return_value = nullcontext()
        caps.project_binding.return_value = BINDING
        caps.records.return_value = (None, None)
        caps.read.return_value = {'profile': 'developer', 'revision': REVISION,
                                  'binding': BINDING, 'services': ['dependencies', 'browser', 'mariadb']}
        services = ['dependencies', 'browser', 'private_mail', 'mariadb']
        target = {**CAP_REQUEST, 'profile': 'developer', 'services': services}
        receipt = {'state': 'confirmed', 'project_id': PROJECT, 'drain': 'not_required',
                   'cap': {'profile': 'developer', 'revision': NEXT_REVISION, 'services': services}}
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        with patch('project_workspace.private_mail_files', return_value=()) as files:
            self.assertEqual(panel.access(target)['state'], 'unconfirmed')
            self.controller.assert_not_called()
            files.return_value = ('mailpit',)
            self.assertEqual(panel.access(target), receipt)
        self.assertEqual(self.controller.call_args.args[0][-2:], ['--services', ','.join(services)])

    def test_mariadb_consent_only_for_isolated_native_project(self):
        caps = self.caps.return_value = Mock()
        caps.dependency_tools.return_value = nullcontext()
        caps.read.return_value = {'profile': 'developer', 'revision': REVISION, 'binding': BINDING, 'services': []}
        caps.records.return_value = (None, None)
        caps.project_binding.return_value = BINDING
        target = {**CAP_REQUEST, 'profile': 'developer', 'services': ['mariadb']}
        self.assertEqual(panel.access({**target, 'services': ['browser', 'mariadb']})['state'], 'unconfirmed')
        for invalid in ({'profile': 'read-only'}, {'services': ['mariadb', 'browser']}):
            with self.assertRaises(ValueError):
                panel.access({**target, **invalid})
        self.assertEqual(panel.access(target)['state'], 'unconfirmed')
        self.controller.assert_not_called()
        receipt = {'state': 'confirmed', 'project_id': PROJECT, 'drain': 'not_required',
                   'cap': {'profile': 'developer', 'revision': NEXT_REVISION, 'services': ['mariadb']}}
        self.controller.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(receipt))
        with patch.object(panel, 'registered', return_value=({'isolated_database': True}, PROJECT, None)):
            self.assertEqual(panel.access(target), receipt)
            self.assertEqual(self.controller.call_args.args[0][-2:], ['--services', 'mariadb'])

    def test_inbox_withdrawal_requires_exact_preserved_selection_and_drain(self):
        caps = self.caps.return_value = Mock()
        caps.dependency_tools.return_value = nullcontext()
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
