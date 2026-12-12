import json
from contextlib import nullcontext, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions
import project_isolation_preflight as preflight


PROJECT, SIBLING, UNKNOWN, SESSION, GENERATION = (char * 32 for char in 'abcde')
REMOTE = '10000000-0000-4000-8000-000000000001'
ISSUE = '10000000-0000-4000-8000-000000000002'
RUN = '10000000-0000-4000-8000-000000000003'
SECOND_AGENT = 'paperclip-other-fixture'
POLICY = {'projects': {REMOTE: PROJECT, RUN: SIBLING}, 'api_port': 3443,
          'api_cert_sha256': 'f' * 64, 'company_id': REMOTE, 'agent_id': ISSUE, 'config_stamp': (1, 2, 3, 4, 5)}
BINDING = caps.project_binding(PROJECT, POLICY)
LOAD_POLICY = pilot.load_policy
REQUEST = {'schema': 1, 'project_id': PROJECT, 'session_id': SESSION,
           'generation': GENERATION, 'agent_id': pilot.AGENT, 'profile': 'developer'}


class ProjectCap(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sessions'
        self.enterContext(patch.object(sessions, 'SESSION_STATE', self.base))
        self.enterContext(patch.object(sessions, 'private_directory', side_effect=Path.lstat))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=self.open_file))
        self.enterContext(patch.object(pilot, 'load_policy', return_value=POLICY))
        self.enterContext(patch.object(caps, 'registered', return_value=(
            {'isolated': True, 'slug': 'executor-accept-paperclip-a'}, PROJECT, None)))
        self.browser_enrollment = caps.browser_enrollment
        self.fixed_browser_checkout = caps.fixed_browser_checkout
        self.mail_enrolled = caps.mail_enrolled
        self.enterContext(patch.object(caps, 'mail_enrolled', return_value=True))
        self.enterContext(patch.object(caps, 'browser_enrollment', side_effect=lambda *_: nullcontext()))

    @staticmethod
    def open_file(path, _maximum):
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)

    def configure(self, profile='developer', project=PROJECT):
        expected = caps.read(project)['revision']
        return caps.set_cap(project, expected, profile)['cap']['revision']

    def test_mapped_ordinary_checkout_cap_without_fixture_services(self):
        import paperclip_admin as panel

        ordinary = {'isolated': True, 'slug': 'ordinary-workspace', 'settings': {'local_mail': True}}
        account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir='/home/test')
        with patch.object(caps, 'registered', return_value=(ordinary, PROJECT, account)), \
                patch.object(panel, 'registered', return_value=(ordinary, PROJECT, account)), \
                patch.object(caps, 'fixed_browser_checkout', side_effect=self.fixed_browser_checkout), \
                patch.object(caps, 'mail_enrolled', side_effect=self.mail_enrolled):
            policy = {**POLICY, 'browser_issue_ids': [ISSUE], 'mail_issue_ids': [RUN]}
            view = {'capabilities': {}}
            with patch.object(pilot, 'load_policy', return_value=policy):
                revision = self.configure()
                cap = caps.read(PROJECT)
                self.assertTrue(caps.allows(cap, 'developer', binding=BINDING, revision=revision))
                panel.observe_projects(view, policy, caps, browser_available=True)
                row = next(row for row in view['projects'] if row['project_id'] == PROJECT)
                self.assertEqual(row['cap']['profile'], 'developer')
                self.assertEqual(row['set_cap_profiles'], list(panel.CAP_PROFILES))
                for field in ('browser', 'private_mail'):
                    self.assertIs(row[field]['supported'], False)
                    self.assertFalse(row[field]['set_consent'])
                with self.assertRaisesRegex(ValueError, 'outside the managed Paperclip mapping'):
                    self.configure(project=UNKNOWN)
                with patch.object(caps, 'drain') as drain:
                    self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['drain'], 'confirmed')
                drain.assert_called_once_with(PROJECT, 'none', BINDING)
        with patch.object(caps, 'registered', return_value=({**ordinary, 'isolated': False}, PROJECT, account)), \
                self.assertRaisesRegex(ValueError, 'registered isolated checkout'):
            self.configure()

    def test_real_remap_disables_old_cap_while_leaving_unmapped_checkout_denied(self):
        original = self.configure()
        moved = {**POLICY, 'projects': {ISSUE: PROJECT, RUN: SIBLING}}
        with patch.object(pilot, 'load_policy', return_value=moved):
            cap = caps.read(PROJECT)
            self.assertEqual(cap['profile'], 'none')
            self.assertNotEqual(cap['revision'], original)
            self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING))
            self.assertFalse(caps.allows(cap, 'developer', binding=cap['binding']))
        with patch.object(pilot, 'load_policy', return_value={**POLICY, 'projects': {}}):
            cap = caps.read(PROJECT)
            self.assertIsNone(cap['binding'])
            self.assertEqual(cap['profile'], 'none')
            with self.assertRaisesRegex(ValueError, 'outside the managed Paperclip mapping'):
                self.configure()
            with patch.object(caps, 'drain') as drain:
                self.assertEqual(caps.set_cap(PROJECT, cap['revision'], 'none')['drain'], 'confirmed')
            drain.assert_called_once_with(PROJECT, 'none', None)

    def test_browser_consent_is_explicit_and_scope_bound(self):
        default_revision = self.configure()
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='browser'))
        with self.assertRaises(ValueError):
            caps.set_cap(PROJECT, default_revision, 'read-only', services=['browser'])
        enabled = caps.set_cap(PROJECT, default_revision, 'developer', services=['browser'])
        revision = enabled['cap']['revision']
        self.assertNotEqual(revision, default_revision)
        self.assertTrue(caps.allows(caps.read(PROJECT), 'developer', revision=revision, binding=BINDING, service='browser'))
        self.assertFalse(caps.allows(caps.read(PROJECT), 'read-only', binding=BINDING, service='browser'))
        replacement = {**POLICY, 'config_stamp': (7, 8, 9, 10, 11)}
        with patch.object(pilot, 'load_policy', return_value=replacement):
            view = caps.read(PROJECT)
            self.assertEqual(view['profile'], 'none')
            self.assertFalse(caps.allows(view, 'developer', binding=view['binding'], service='browser'))

    def test_browser_eligibility_loss_after_preflight_keeps_cap_and_allows_withdrawal(self):
        import paperclip_admin as panel
        import project_browser
        import project_workspace

        revision = self.configure()
        target = {'project_id': PROJECT, 'previous_revision': revision, 'profile': 'developer', 'services': ['browser']}
        supported = {**POLICY, 'browser_issue_ids': [ISSUE]}
        with patch.object(pilot, 'load_policy', return_value=supported), \
                patch.object(caps, 'browser_enrollment', self.browser_enrollment), \
                patch.object(caps, 'fixed_browser_checkout', side_effect=[True, False]), \
                patch.object(project_browser, 'available', return_value=True), \
                patch.object(project_workspace, 'tools_release', side_effect=lambda: nullcontext((self.base, None))), \
                patch.object(panel, 'require_admin_mode'), patch.object(panel, 'stop_scope_lock', return_value=nullcontext()), \
                patch.object(panel, 'registered', side_effect=caps.registered):
            def commit(argv, *, timeout):
                self.assertEqual(argv[-5:], [PROJECT, revision, 'developer', '--services', 'browser'])
                with self.assertRaisesRegex(ValueError, 'enrollment is unavailable'):
                    caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
                return Mock(returncode=2, stdout='')

            with patch.object(sessions, 'run', side_effect=commit) as delegated:
                self.assertEqual(panel.access(target), {'state': 'unconfirmed', 'project_id': PROJECT})
                delegated.assert_called_once()
            self.assertEqual(caps.read(PROJECT)['revision'], revision)
            self.assertFalse(caps.state_path(PROJECT, '.pending').exists())
        enabled = caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
        with patch.object(caps, 'browser_enrollment', side_effect=AssertionError('withdrawal must not need readiness')), \
                patch.object(caps, 'drain'):
            receipt = caps.set_cap(PROJECT, enabled['cap']['revision'], 'developer', services=[])
        self.assertEqual(receipt['drain'], 'confirmed')

    def test_mail_enrollment_change_at_commit_preserves_browser_and_allows_withdrawal(self):
        import paperclip_admin as panel
        import project_workspace

        revision = caps.set_cap(PROJECT, self.configure(), 'developer', services=['browser'])['cap']['revision']
        target = {'project_id': PROJECT, 'previous_revision': revision, 'profile': 'developer',
                  'services': ['browser', 'private_mail']}
        policy = {**POLICY, 'mail_issue_ids': [ISSUE]}
        spec = {'isolated': True, 'slug': 'executor-accept-paperclip-a', 'settings': {'local_mail': True}}
        with patch.object(pilot, 'load_policy', return_value=policy), \
                patch.object(caps, 'mail_enrolled', self.mail_enrolled), \
                patch.object(project_workspace, 'private_mail_files', side_effect=[(self.base,), ()]), \
                patch.object(caps, 'registered', return_value=(spec, PROJECT, None)), \
                patch.object(panel, 'registered', side_effect=caps.registered), \
                patch.object(panel, 'require_admin_mode'), patch.object(panel, 'stop_scope_lock', return_value=nullcontext()), \
                patch.object(caps, 'browser_enrollment', side_effect=AssertionError('browser selection is unchanged')):
            def commit(argv, *, timeout):
                self.assertEqual(argv[-5:], [PROJECT, revision, 'developer', '--services', 'browser,private_mail'])
                with self.assertRaisesRegex(ValueError, 'inbox enrollment is unavailable'):
                    caps.set_cap(PROJECT, revision, 'developer', services=target['services'])
                return Mock(returncode=2, stdout='')

            with patch.object(sessions, 'run', side_effect=commit) as delegated:
                self.assertEqual(panel.access(target), {'state': 'unconfirmed', 'project_id': PROJECT})
                delegated.assert_called_once()
            self.assertEqual(caps.read(PROJECT)['revision'], revision)
            self.assertEqual(caps.read(PROJECT)['services'], ['browser'])
            self.assertFalse(caps.state_path(PROJECT, '.pending').exists())

        enabled = caps.set_cap(PROJECT, revision, 'developer', services=target['services'])
        with patch.object(caps, 'mail_enrolled', side_effect=AssertionError('withdrawal must not need readiness')), \
                patch.object(caps, 'browser_enrollment', side_effect=AssertionError('browser selection is unchanged')), \
                patch.object(caps, 'drain') as drain:
            result = caps.set_cap(PROJECT, enabled['cap']['revision'], 'developer', services=['browser'])
        drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'private_mail'})
        self.assertEqual(result['drain'], 'confirmed')
        self.assertEqual(caps.read(PROJECT)['services'], ['browser'])

    def test_browser_reduction_fences_and_recovers_without_lowering_profile(self):
        revision = caps.set_cap(PROJECT, caps.read(PROJECT)['revision'], 'developer',
                                services=['browser'])['cap']['revision']

        def interrupt(project, profile, binding, *, removed_services):
            self.assertEqual(removed_services, {'browser'})
            self.assertEqual(profile, 'developer')
            self.assertTrue(caps.read(project)['draining'])
            self.assertFalse(caps.allows(caps.read(project), profile, binding=binding, service='browser'))
            self.assertFalse(caps.allows_running(project, profile, binding, service='browser'))
            self.assertTrue(caps.allows_running(project, profile, binding))
            raise OSError('interrupted drain')

        with patch.object(caps, 'drain', side_effect=interrupt), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'developer', services=[])
        with self.assertRaisesRegex(caps.StaleRevision, 'explicit service recovery'):
            caps.set_cap(PROJECT, revision, 'developer')
        with patch.object(caps, 'drain') as drain:
            receipt = caps.set_cap(PROJECT, revision, 'developer', services=[])
        drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'browser'})
        self.assertEqual((receipt['cap']['profile'], receipt['drain']), ('developer', 'confirmed'))
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='browser'))
        self.assertTrue(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING))

    def test_private_mail_withdrawal_keeps_browser_consent_and_fences_stale_mail(self):
        revision = self.configure()
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='private_mail'))
        revision = caps.set_cap(PROJECT, revision, 'developer',
                                services=['browser', 'private_mail'])['cap']['revision']
        self.assertTrue(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='private_mail'))
        self.assertFalse(caps.allows(caps.read(PROJECT), 'read-only', binding=BINDING, service='private_mail'))

        def interrupted(project, profile, binding, *, removed_services):
            self.assertEqual(removed_services, {'private_mail'})
            self.assertFalse(caps.allows_running(project, profile, binding, service='private_mail'))
            self.assertTrue(caps.allows_running(project, profile, binding, service='browser'))
            raise OSError('interrupted mail-only drain')

        with patch.object(caps, 'drain', side_effect=interrupted), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
        with self.assertRaisesRegex(caps.StaleRevision, 'explicit service recovery'):
            caps.set_cap(PROJECT, revision, 'developer')
        with patch.object(caps, 'drain') as drain:
            result = caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
        drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'private_mail'})
        self.assertEqual(result['drain'], 'confirmed')
        self.assertTrue(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='browser'))
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING, service='private_mail'))

    def test_upgrade_resumes_legacy_cap_intent_without_browser_consent(self):
        version = self.configure()
        previous = {'profile': 'developer', 'revision': version, 'binding': BINDING}
        next_version = '8' * 32
        update = {'profile': 'read-only', 'revision': next_version, 'binding': BINDING}
        caps.state_path(PROJECT, '.json').write_bytes(sessions.encoded(previous))
        caps.state_path(PROJECT, '.pending').write_bytes(sessions.encoded({
            'before': previous, 'after': update, 'expected_revision': version,
        }))
        self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING, service='browser'))
        with patch.object(caps, 'drain') as drain:
            receipt = caps.set_cap(PROJECT, version, 'read-only')
        drain.assert_called_once_with(PROJECT, 'read-only', BINDING)
        self.assertEqual(receipt['cap'], {'profile': 'read-only', 'revision': next_version})
        self.assertNotIn('services', caps.read(PROJECT))

    def test_default_deny_and_unmapped_project(self):
        initial = caps.read(PROJECT)
        self.assertEqual((initial['profile'], initial['binding'], initial['draining']), ('none', BINDING, False))
        self.assertFalse(caps.allows(initial, 'read-only', binding=BINDING))
        with self.assertRaisesRegex(ValueError, 'outside the managed'):
            self.configure(project=UNKNOWN)
        self.assertIsNone(caps.read(UNKNOWN)['binding'])

    def test_repeat_none_revalidates_drain_without_changing_cap_revision(self):
        with patch.object(caps, 'drain'):
            revision = self.configure('none')
        with patch.object(caps, 'drain') as drain:
            result = caps.set_cap(PROJECT, revision, 'none')
        drain.assert_called_once_with(PROJECT, 'none', BINDING)
        self.assertEqual(result['cap']['revision'], revision)
        self.assertEqual(result['drain'], 'confirmed')
        with patch.object(caps, 'drain', side_effect=OSError('unconfirmed cleanup')), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'none')
        self.assertEqual(caps.read(PROJECT)['profile'], 'none')

    def test_stale_revision_and_sibling_remain_independent(self):
        first = self.configure()
        sibling = self.configure('read-only', SIBLING)
        with patch.object(caps, 'drain') as drain:
            lowered = self.configure('read-only')
            drain.assert_called_once_with(PROJECT, 'read-only', BINDING)
        with self.assertRaises(caps.StaleRevision):
            caps.set_cap(PROJECT, first, 'none')
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING))
        self.assertTrue(caps.allows(caps.read(PROJECT), 'read-only', revision=lowered, binding=BINDING))
        self.assertTrue(caps.allows(caps.read(SIBLING), 'read-only', revision=sibling,
                                    binding=caps.project_binding(SIBLING, POLICY)))

    def test_interruption_after_fence_retries_exact_change(self):
        revision = self.configure()

        def interrupted(project, profile, binding):
            self.assertEqual((project, profile), (PROJECT, 'read-only'))
            self.assertFalse(caps.allows(caps.read(project), 'read-only', revision=revision, binding=binding))
            self.assertFalse(caps.allows_running(project, 'developer', binding))
            raise OSError('artificial interruption before drain')

        with patch.object(caps, 'drain', side_effect=interrupted), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'read-only')
        self.assertTrue(caps.read(PROJECT)['draining'])
        with self.assertRaises(caps.StaleRevision):
            caps.set_cap(PROJECT, revision, 'developer')
        with patch.object(caps, 'drain') as drain:
            receipt = caps.set_cap(PROJECT, revision, 'read-only')
        drain.assert_called_once_with(PROJECT, 'read-only', BINDING)
        self.assertEqual(receipt['drain'], 'confirmed')
        self.assertFalse(caps.read(PROJECT)['draining'])

    def test_incomplete_intent_stays_fenced_for_manual_recovery(self):
        revision = self.configure()
        encode = sessions.encoded

        def interrupted(data):
            if isinstance(data, dict) and 'before' in data:
                raise OSError('intent payload was not written')
            return encode(data)

        with patch.object(sessions, 'encoded', side_effect=interrupted), patch.object(caps, 'drain') as drain, \
                self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'none')
        drain.assert_not_called()
        self.assertEqual(caps.state_path(PROJECT, '.pending').read_bytes(), b'')
        with self.assertRaises(json.JSONDecodeError):
            caps.read(PROJECT)
        with self.assertRaises(json.JSONDecodeError):
            caps.set_cap(PROJECT, revision, 'none')

    def test_cap_write_failure_keeps_fence_even_after_drain(self):
        revision = self.configure()
        with patch.object(sessions, 'replace_private', side_effect=OSError), patch.object(caps, 'drain') as drain, \
                self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'none')
        drain.assert_called_once_with(PROJECT, 'none', BINDING)
        self.assertTrue(caps.read(PROJECT)['draining'])
        self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING))
        with patch.object(caps, 'drain'):
            self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['cap']['profile'], 'none')

    def test_commit_before_final_sync_failure_is_confirmed_and_recoverable(self):
        initial = caps.read(PROJECT)['revision']
        sync = sessions.sync_directory
        pending = caps.state_path(PROJECT, '.pending')
        committed = caps.state_path(PROJECT, '.json')
        saved_intent = []

        def interrupted(directory):
            if directory == pending.parent and committed.exists():
                if pending.exists():
                    saved_intent.append(pending.read_bytes())
                else:
                    raise OSError('final fence removal was not synced')
            return sync(directory)

        with patch.object(sessions, 'sync_directory', side_effect=interrupted):
            receipt = caps.set_cap(PROJECT, initial, 'developer')
        self.assertEqual(receipt['state'], 'confirmed')
        self.assertTrue(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING))
        pending.write_bytes(saved_intent[0])  # Simulate an old fence visible after crash recovery.
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer', binding=BINDING))
        self.assertEqual(caps.set_cap(PROJECT, initial, 'developer'), receipt)

    def test_replacement_denies_old_cap_and_grant_after_reapproval(self):
        policy_file = self.base.parent / 'policy.json'
        payload = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        payload['late_write_issue_ids'] = []
        policy_file.write_bytes(sessions.encoded(payload))
        with patch.object(pilot, 'CONFIG', policy_file), patch.object(pilot, 'load_policy', side_effect=LOAD_POLICY), \
                patch.object(preflight, 'protected_parents'):
            previous = self.configure()
            old_binding = caps.read(PROJECT)['binding']
            new_policy = policy_file.with_suffix('.replacement')
            new_policy.write_bytes(policy_file.read_bytes())
            new_policy.replace(policy_file)
            view = caps.read(PROJECT)
            self.assertEqual(view['profile'], 'none')
            self.assertNotEqual(view['revision'], previous)
            self.assertNotEqual(view['binding'], old_binding)
            with self.assertRaises(caps.StaleRevision):
                caps.set_cap(PROJECT, previous, 'developer')
            with patch.object(caps, 'drain'):
                revision = self.configure()
            current = SimpleNamespace(request=lambda: REQUEST,
                                      entry={'state': 'authorized', 'paperclip_binding': old_binding})
            invocation = {'cap_revision': revision, 'paperclip_binding': view['binding']}
            with patch.object(sessions, 'lookup', return_value=current), patch.object(sessions, 'permitted', return_value=True), \
                    patch.object(sessions, 'paperclip_run', return_value=None):
                with self.assertRaisesRegex(sessions.SessionError, 'cap does not permit'):
                    sessions.dispatch(None, SESSION, PROJECT, GENERATION, pilot.AGENT, 'developer', paperclip=invocation)
            journal = SimpleNamespace(generation=lambda _: {'request': REQUEST, 'paperclip_binding': old_binding})
            with self.assertRaisesRegex(sessions.SessionError, 'different Paperclip grant binding'):
                sessions.start(journal, PROJECT, GENERATION, pilot.AGENT, profile='developer')

    def test_interrupted_reduction_can_be_narrowed_after_mapping_disappears(self):
        revision = self.configure()
        with patch.object(caps, 'drain', side_effect=OSError), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'read-only')
        with patch.object(pilot, 'load_policy', side_effect=FileNotFoundError):
            view = caps.read(PROJECT)
            self.assertEqual((view['profile'], view['draining']), ('none', True))
            with self.assertRaises(caps.StaleRevision):
                caps.set_cap(PROJECT, revision, 'none')
            with patch.object(caps, 'drain') as drain:
                resolved = caps.set_cap(PROJECT, view['revision'], 'none')
            drain.assert_called_once_with(PROJECT, 'none', None)
            self.assertEqual((resolved['cap']['profile'], resolved['drain']), ('none', 'confirmed'))

    def test_generic_launcher_refuses_reserved_identity_before_lookup(self):
        with patch.object(sessions, 'lookup') as lookup:
            with self.assertRaisesRegex(sessions.SessionError, 'authenticated Paperclip dispatch'):
                sessions.dispatch(None, SESSION, PROJECT, GENERATION, pilot.AGENT, 'developer')
        lookup.assert_not_called()

    def test_revoke_drains_all_managed_identities_and_no_other_grants(self):
        revision = self.configure()
        permitted = {agent: {'request': {**REQUEST, 'agent_id': agent}}
                     for agent in (pilot.AGENT, SECOND_AGENT)}
        journal = SimpleNamespace(records={
            'primary': {**permitted[pilot.AGENT], 'state': 'running'},
            'secondary': {**permitted[SECOND_AGENT], 'state': 'starting'},
            'ordinary': {'request': {**REQUEST, 'agent_id': 'ordinary'}, 'state': 'running'},
            'sibling': {'request': {**REQUEST, 'project_id': SIBLING}, 'state': 'running'},
        })

        def revoke(_journal, project, agent):
            self.assertEqual(project, PROJECT)
            self.assertTrue(caps.read(project)['draining'])
            del permitted[agent]

        with patch.object(pilot, 'MANAGED_GRANT_AGENTS', {pilot.AGENT, SECOND_AGENT}), \
                patch.object(sessions, 'Journal', return_value=journal), \
                patch.object(sessions, 'permit_lock', side_effect=nullcontext), \
                patch.object(sessions, 'permit_path', side_effect=lambda project, agent: (project, agent)), \
                patch.object(sessions, 'read_permit', side_effect=lambda key: permitted.get(key[1])), \
                patch.object(sessions, 'require_tracked_resources') as tracked, \
                patch.object(sessions, 'revoke_agent', side_effect=revoke) as drain:
            self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['drain'], 'confirmed')
        self.assertEqual(drain.call_args_list, [call(journal, PROJECT, SECOND_AGENT), call(journal, PROJECT, pilot.AGENT)])
        tracked.assert_called_once_with(journal, project_id=PROJECT)

    def test_release_fences_old_revision_even_after_cap_restored(self):
        revision = self.configure()
        with patch.object(caps, 'drain'):
            self.configure('read-only')
        live_revision = self.configure()
        current = SimpleNamespace(request=lambda: REQUEST, entry={
            'state': 'starting', 'invocation': 'f' * 32, 'paperclip_binding': BINDING})
        marker = {'mode': 'probe', 'run_id': RUN, 'deadline': 1, 'cap_revision': revision, 'paperclip_binding': BINDING}
        api = SimpleNamespace(policy=POLICY, run=RUN)
        broker, worker = socket.socketpair()
        wrapper = Mock()
        with broker, worker, patch.object(pilot, 'admission_locks', side_effect=lambda *_: nullcontext()), \
                patch.object(pilot, 'peer_gone', return_value=False), patch.object(pilot, 'seconds_left', return_value=1), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'lookup', return_value=current), \
                patch.object(sessions, 'paperclip_run', return_value=marker), \
                patch.object(sessions, 'permitted', return_value=True):
            diagnostic = StringIO()
            with redirect_stderr(diagnostic), self.assertRaisesRegex(pilot.Refused, 'cap revision changed'):
                pilot.release_probe(wrapper, api, (ISSUE, REMOTE), broker, REQUEST, marker, '0' * 32)
            self.assertEqual(diagnostic.getvalue(),
                             f'DevStack PC-01 release refused: cap-revision-changed run {RUN} session {SESSION}\n')
            worker.setblocking(False)
            with self.assertRaises(BlockingIOError):
                worker.recv(1)
            marker['cap_revision'] = live_revision
            pilot.release_probe(wrapper, api, (ISSUE, REMOTE), broker, REQUEST, marker, '0' * 32)
            self.assertEqual(worker.recv(1), b'+')

    def test_common_dispatch_refuses_a_missing_or_stale_cap_before_unit_lookup(self):
        revision = self.configure()
        current = SimpleNamespace(request=lambda: REQUEST, entry={'state': 'authorized', 'paperclip_binding': BINDING},
                                  observe=Mock(return_value=('active', 'f' * 32)))
        arguments = (None, SESSION, PROJECT, GENERATION, pilot.AGENT, 'developer')
        with patch.object(sessions, 'lookup', return_value=current), \
                patch.object(sessions, 'permitted', return_value=True), \
                patch.object(sessions, 'paperclip_run', return_value=None):
            with self.assertRaises(ValueError):
                sessions.dispatch(*arguments, paperclip={'cap_revision': None})
            with self.assertRaisesRegex(sessions.SessionError, 'cap does not permit'):
                sessions.dispatch(*arguments, paperclip={'cap_revision': caps.INITIAL_REVISION, 'paperclip_binding': BINDING})
            current.observe.assert_not_called()
            with self.assertRaisesRegex(sessions.SessionError, 'Previous executor unit'):
                sessions.dispatch(*arguments, paperclip={'cap_revision': revision, 'paperclip_binding': BINDING})
            current.observe.assert_called_once()

    def test_periodic_reconciliation_stops_over_cap_marked_worker_after_interruption(self):
        revision = self.configure()
        with patch.object(caps, 'drain', side_effect=OSError), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'read-only')
        session = SimpleNamespace(request=lambda: REQUEST, entry={'state': 'running', 'paperclip_binding': BINDING})
        invocation = {'mode': 'probe', 'run_id': RUN, 'deadline': 1, 'cap_revision': revision, 'paperclip_binding': BINDING}
        with patch.object(sessions, 'paperclip_run', return_value=invocation), \
                patch.object(sessions, 'permitted', return_value=True), patch.object(sessions, 'stop') as stop:
            self.assertEqual(sessions.refresh(None, session), stop.return_value)
        stop.assert_called_once_with(None, session, 'revoked')


if __name__ == '__main__':
    unittest.main()
