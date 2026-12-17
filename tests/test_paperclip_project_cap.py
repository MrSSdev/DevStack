import json
from contextlib import nullcontext, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_pc01 as pilot
import paperclip_maintenance as admission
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
        self.enterContext(patch.object(sessions, 'private_directory', side_effect=self.directory))
        self.enterContext(patch.object(sessions, 'PERMITS', self.base.parent / 'permits'))
        self.enterContext(patch.object(sessions, 'resource_units', return_value=set()))
        self.enterContext(patch.object(sessions, 'read_control_json', side_effect=lambda path: json.loads(path.read_bytes())))
        self.enterContext(patch.object(admission, 'STATE', self.base.parent / 'admission.json'))
        self.enterContext(patch.object(admission, 'protected_parents'))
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
    def directory(path):
        mode = path.lstat().st_mode
        if not stat.S_ISDIR(mode) or stat.S_IMODE(mode) != 0o700:
            raise sessions.SessionError('Invalid protected session directory')

    @staticmethod
    def open_file(path, _maximum):
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)

    def configure(self, profile='developer', project=PROJECT):
        expected = caps.read(project)['revision']
        return caps.set_cap(project, expected, profile)['cap']['revision']

    def test_first_cap_publishes_journal_before_native_grant_gate(self):
        path = self.base / 'journal.json'
        self.assertFalse(self.base.exists())
        revision = self.configure()
        self.assertEqual(sessions.Journal(self.base, recover=False).records, {})
        self.assertEqual(path.read_bytes(), sessions.encoded({'schema': 1, 'records': {}}))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sessions.boot_receipts(), [])

        class ReachedStart(Exception):
            pass

        def start(journal, project, _, agent, *, profile, services):
            self.assertEqual(journal.records, {})
            self.assertEqual(journal.path, path)
            self.assertEqual((project, agent, profile, services), (PROJECT, pilot.AGENT, 'developer', []))
            raise ReachedStart

        real_journal = sessions.Journal
        with (patch.object(sessions, 'native_registry_lock', return_value=nullcontext()),
              patch.object(sessions, 'protected_parents'),
              patch.object(preflight, 'protected_control'),
              patch.object(sessions, 'Journal', side_effect=lambda: real_journal(self.base)),
              patch.object(sessions, 'start', side_effect=start) as requested):
            with self.assertRaises(caps.StaleRevision):
                sessions.activate_paperclip_grant(PROJECT, caps.INITIAL_REVISION, caps.INITIAL_REVISION, 'developer')
            requested.assert_not_called()
            with self.assertRaises(ReachedStart):
                sessions.activate_paperclip_grant(PROJECT, revision, caps.INITIAL_REVISION, 'developer')
            requested.assert_called_once()
        self.assertEqual(sessions.boot_receipts(), [])

    def test_first_cap_never_initializes_over_untracked_evidence(self):
        unchanged = self.base.parent / 'admission.json'
        boot = sessions.PERMITS / 'withdrawn-fixture'
        boot.parent.mkdir(mode=0o700)
        boot.write_bytes(b'protected boot evidence')
        with self.assertRaisesRegex(sessions.SessionError, 'boot-local permissions remain'):
            self.configure()
        self.assertEqual(boot.read_bytes(), b'protected boot evidence')
        self.assertFalse(self.base.exists())
        boot.unlink()

        pending = {**admission.INITIAL, 'mode': 'draining', 'revision': 'a' * 32, 'targets': None}
        payload = sessions.encoded(pending)
        unchanged.write_bytes(payload)
        with self.assertRaisesRegex(sessions.SessionError, 'admission evidence'):
            self.configure()
        self.assertEqual(unchanged.read_bytes(), payload)
        self.assertFalse(self.base.exists())
        unchanged.unlink()

        with patch.object(sessions, 'resource_units', return_value={sessions.UNIT_PREFIX + SESSION + '.service'}):
            with self.assertRaisesRegex(sessions.SessionError, 'Untracked executor resources'):
                self.configure()
        self.assertFalse(self.base.exists())

    def test_existing_orphan_or_unsafe_root_is_not_reinitialized(self):
        self.base.mkdir(mode=0o700)
        caps.state_directory().mkdir(mode=0o700)
        prior = caps.state_path(SIBLING, '.json')
        prior.write_bytes(sessions.encoded(caps.INITIAL))
        with self.assertRaisesRegex(sessions.SessionError, 'journal requires administrator recovery'):
            self.configure()
        self.assertEqual(prior.read_bytes(), sessions.encoded(caps.INITIAL))
        self.assertEqual(list(self.base.iterdir()), [caps.state_directory()])
        self.base.chmod(0o755)
        with self.assertRaisesRegex(sessions.SessionError, 'Invalid protected session directory'):
            self.configure()
        self.assertFalse((self.base / 'journal.json').exists())

    def test_unparseable_protected_journal_does_not_allow_a_new_cap(self):
        journal = sessions.Journal(self.base)
        journal.commit(journal.hot, journal.archive)
        journal.path.write_bytes(b'{malformed fixture')
        self.assertEqual(journal.path.stat().st_mode & 0o777, 0o600)
        prior = journal.path.stat().st_ino, journal.path.read_bytes()
        with self.assertRaises(json.JSONDecodeError):
            self.configure()
        self.assertFalse(caps.state_directory().exists())
        self.assertEqual((journal.path.stat().st_ino, journal.path.read_bytes()), prior)

    def test_cap_preparation_does_not_recover_a_prepared_index(self):
        journal = sessions.Journal(self.base)
        journal.allocate_number()
        journal.index.rename(journal.prepared)
        prior = journal.prepared.stat().st_ino, journal.prepared.read_bytes()
        with self.assertRaisesRegex(sessions.SessionError, 'journal requires administrator recovery'):
            sessions.Journal(self.base, recover=False)
        self.configure()
        self.assertFalse(journal.index.exists())
        self.assertEqual((journal.prepared.stat().st_ino, journal.prepared.read_bytes()), prior)

    def test_first_cap_preserves_established_hot_and_index_checkpoint(self):
        journal = sessions.Journal(self.base)
        journal.commit(journal.hot, journal.archive)
        journal.allocate_number()
        journal.save(SESSION, {'request': REQUEST, 'nonce': '1' * 32, 'state': 'reserved', 'binding': None,
                               'invocation': None, 'identity': None, 'reason': None})
        saved = {path: (path.stat().st_ino, path.read_bytes()) for path in (journal.path, journal.index)}
        self.configure()
        for path, (inode, bytes_) in saved.items():
            self.assertEqual((path.stat().st_ino, path.read_bytes()), (inode, bytes_))
        loaded = sessions.Journal(self.base, recover=False)
        self.assertEqual(loaded.next_id, sessions.AGENT_FIRST + 1)
        self.assertEqual(loaded.records[SESSION]['request'], REQUEST)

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

    def test_native_companions_are_opt_in_and_fixed_pilots_never_grant_them(self):
        policy = {**POLICY, 'late_write_issue_ids': []}
        services = ['dependencies', 'browser', 'private_mail', 'mariadb']
        with (patch.object(pilot, 'load_policy', return_value=policy) as load,
              patch.object(caps, 'dependency_tools', side_effect=lambda: nullcontext(('release', 9))),
              patch.object(caps, 'require_database'),
              patch('project_browser.available', return_value=False) as browser,
              patch('project_workspace.private_mail_files', return_value=()) as mail):
            revision = self.configure()
            self.assertEqual(caps.native_services(caps.read(PROJECT)), [])
            for available, message in ((False, 'browser'), (True, 'Mailpit')):
                browser.return_value = available
                with self.assertRaisesRegex(ValueError, message):
                    caps.set_cap(PROJECT, revision, 'developer', services=services)
                self.assertEqual(caps.read(PROJECT)['revision'], revision)
            mail.return_value = ('mailpit',)
            with self.assertRaises(ValueError):
                caps.set_cap(PROJECT, revision, 'read-only', services=['private_mail'])
            enabled = caps.set_cap(PROJECT, revision, 'developer', services=services)
            self.assertEqual(caps.native_services(caps.read(PROJECT)), services)
            browser.assert_called_with('release')
            for field in ('browser_issue_ids', 'mail_issue_ids', 'late_write_issue_ids'):
                load.return_value = {**policy, field: [ISSUE]}
                self.assertEqual(caps.native_services({'services': ['browser', 'private_mail']}), [])
                with self.assertRaisesRegex(ValueError, 'native project'):
                    with caps.require_dependencies(PROJECT, BINDING, services):
                        self.fail('unexpected native enrollment')
            load.return_value = policy
            browser.return_value = False
            mail.return_value = ()
            with patch.object(caps, 'drain') as drain:
                caps.set_cap(PROJECT, enabled['cap']['revision'], 'developer', services=['dependencies', 'mariadb'])
            drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'browser', 'private_mail'})
            self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING, service=tuple(services)))

    def test_native_packages_require_tools_and_stop_on_partial_withdrawal(self):
        revision = self.configure()
        with patch('project_workspace.tools_release', return_value=nullcontext((None, None))):
            with self.assertRaisesRegex(ValueError, 'Tools'):
                caps.set_cap(PROJECT, revision, 'developer', services=['dependencies'])
        self.assertEqual(caps.read(PROJECT)['revision'], revision)
        services = ['dependencies', 'mariadb']
        release = Path('/opt/devstack-tools/releases/release-aaaaaaaa')
        valid = dict(state='active', publication='releases/release-aaaaaaaa', tools=[{'installed': True}])
        with (patch('project_workspace.tools_release', return_value=nullcontext((release, 9))),
              patch('extension_manifest.discover_one', return_value=valid) as check,
              patch.object(caps, 'require_database')):
            for invalid in ({'state': 'absent'}, {'state': 'busy'}, {**valid, 'publication': 'releases/release-bbbbbbbb'},
                            {**valid, 'tools': [{'installed': False}]}):
                check.return_value = invalid
                with self.assertRaisesRegex(ValueError, 'Tools'):
                    caps.set_cap(PROJECT, revision, 'developer', services=services)
                self.assertEqual(caps.read(PROJECT)['revision'], revision)
            check.return_value = valid
            enabled = caps.set_cap(PROJECT, revision, 'developer', services=services)
        service = sessions.worker_service({'binding': {'services': services}}, 'native-exec')
        self.assertTrue(caps.allows_running(PROJECT, 'developer', BINDING, service=service))
        with patch.object(caps, 'drain') as drain:
            caps.set_cap(PROJECT, enabled['cap']['revision'], 'developer', services=['mariadb'])
        drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'dependencies'})
        self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING, service=service))
        self.assertTrue(caps.allows_running(PROJECT, 'developer', BINDING, service='mariadb'))

    def test_mariadb_requires_isolated_enrollment_and_withdrawal_fences_native_execution(self):
        revision = self.configure()
        for profile, services in (('read-only', ['mariadb']), ('developer', ['browser', 'mariadb']),
                                  ('developer', ['mariadb'])):
            with self.assertRaises(ValueError):
                caps.set_cap(PROJECT, revision, profile, services=services)
        self.assertEqual(caps.read(PROJECT)['revision'], revision)
        spec = {'isolated': True, 'isolated_database': True, 'slug': 'dashboard'}
        with (patch.object(caps, 'registered', return_value=(spec, PROJECT, None)),
              patch.object(sessions, 'installed_core') as core):
            core.return_value._isolated_mariadb_pin.return_value = nullcontext((44, 'socket'))
            verify = core.return_value._require_project_fpm_database
            verify.side_effect = ValueError('stale socket')
            with self.assertRaisesRegex(ValueError, 'stale socket'):
                caps.set_cap(PROJECT, revision, 'developer', services=['mariadb'])
            verify.side_effect = None
            receipt = caps.set_cap(PROJECT, revision, 'developer', services=['mariadb'])
            verify.assert_called_with('dashboard', PROJECT, 'socket')
        self.assertTrue(caps.allows_running(PROJECT, 'developer', BINDING, service='mariadb'))
        with patch.object(caps, 'drain') as drain:
            result = caps.set_cap(PROJECT, receipt['cap']['revision'], 'developer', services=[])
            drain.assert_called_once_with(PROJECT, 'developer', BINDING, removed_services={'mariadb'})
        self.assertEqual(result['drain'], 'confirmed')
        self.assertFalse(caps.allows_running(PROJECT, 'developer', BINDING, service='mariadb'))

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

    def test_emergency_withdrawal_supersedes_interrupted_service_change_without_preflight(self):
        revision = self.configure()
        revision = caps.set_cap(PROJECT, revision, 'developer', services=['browser'])['cap']['revision']
        with patch.object(caps, 'drain', side_effect=OSError), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'developer', services=[])
        with patch.object(caps, 'registered', side_effect=ValueError), patch.object(caps, 'drain') as drain:
            with self.assertRaises(caps.StaleRevision):
                caps.set_cap(PROJECT, 'e' * 32, 'none')
            self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['drain'], 'confirmed')
            drain.assert_called_once_with(PROJECT, 'none', BINDING, removed_services={'browser'})
        self.assertEqual(caps.read(PROJECT)['profile'], 'none')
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

    def test_explicit_native_company_can_chat_but_cannot_claim_project_access(self):
        path = self.base.parent / 'policy.json'
        empty = dict(api_port=3443, api_cert_sha256='f' * 64, native_environment_id=RUN, company_id=None,
                     late_write_issue_ids=[], projects={}, project_companies={}, project_revisions={})
        scope = dict(companyId=ISSUE, agentId=REMOTE, environmentId=RUN)
        task = pilot.NativeTaskAssignment(ISSUE, RUN, REMOTE, 'task', RUN, ISSUE, REMOTE, REMOTE)
        with (patch.object(pilot, 'CONFIG', path), patch.object(preflight, 'protected_parents'),
              patch.object(pilot, 'load_policy', side_effect=LOAD_POLICY)):
            path.write_bytes(sessions.encoded(dict(empty, native_companies=[ISSUE])))
            policy = pilot.load_policy()
            self.assertTrue(pilot.native_enrolled(policy, scope))
            self.assertFalse(pilot.native_enrolled(policy, dict(scope, environmentId=REMOTE)))
            self.assertFalse(pilot.native_enrolled(policy, dict(scope, companyId=REMOTE)))
            self.assertIsNone(caps.project_binding(PROJECT, policy))
            chat = caps.read(None)
            self.assertEqual(caps.native_services(chat), [])
            self.assertTrue(caps.allows(chat, 'read-only', binding=chat['binding']))
            self.assertFalse(caps.allows(chat, 'developer', binding=chat['binding']))
            with self.assertRaisesRegex(sessions.SessionError, 'outside'):
                sessions.PendingNativeStart.project_grant(task, preparing=True)

            mapped = dict(empty, projects={REMOTE: PROJECT}, project_companies={REMOTE: REMOTE},
                          project_revisions={REMOTE: [1, 2, 3, 4, 5]})
            path.write_bytes(sessions.encoded(mapped))
            self.configure()
            original = caps.read(PROJECT)
            path.write_bytes(sessions.encoded(dict(mapped, native_companies=[REMOTE, ISSUE])))
            self.assertEqual(caps.read(PROJECT), original)
            self.assertFalse(caps.allows(chat, 'read-only', binding=original['binding']))
            for preparing in (True, False):
                with self.assertRaisesRegex(sessions.SessionError, 'outside'):
                    sessions.PendingNativeStart.project_grant(task, preparing=preparing)
            path.write_bytes(sessions.encoded(mapped))
            self.assertFalse(pilot.native_enrolled(pilot.load_policy(), scope))
            self.assertEqual(caps.read(PROJECT), original)
            path.write_bytes(sessions.encoded(dict(empty, native_companies=[REMOTE])))
            self.assertTrue(pilot.native_enrolled(pilot.load_policy(), dict(scope, companyId=REMOTE)))
            self.assertIsNone(caps.project_binding(PROJECT, pilot.load_policy()))
            path.write_bytes(sessions.encoded(empty))
            with self.assertRaisesRegex(ValueError, 'conversation enrollment unavailable'):
                caps.read(None)

    def test_persistent_native_pair_revision_requires_exact_policy_and_instance(self):
        path = self.base.parent / 'policy.json'
        payload = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        payload['late_write_issue_ids'] = []
        stamps = {remote: list(POLICY['config_stamp']) for remote in payload['projects']}
        with (patch.object(pilot, 'CONFIG', path), patch.object(preflight, 'protected_parents'),
              patch.object(pilot, 'load_policy', side_effect=LOAD_POLICY)):
            path.write_bytes(sessions.encoded(dict(payload, project_revisions=stamps)))
            self.configure()
            original = caps.read(PROJECT)
            self.assertEqual(BINDING, original['binding'])
            replacement = path.with_suffix('.next')
            replacement.write_bytes(sessions.encoded(dict(payload, projects={REMOTE: PROJECT},
                                                         project_revisions={REMOTE: stamps[REMOTE]})))
            replacement.replace(path)
            self.assertEqual(original, caps.read(PROJECT))
            for key, changed in [('company_id', ISSUE), ('agent_id', RUN), ('api_port', 9443),
                                 ('api_cert_sha256', '1' * 64)]:
                path.write_bytes(sessions.encoded(dict(payload, project_revisions=stamps, **{key: changed})))
                self.assertEqual('none', caps.read(PROJECT)['profile'])
            for bad in [None, {}, {REMOTE: stamps[REMOTE]}, dict(stamps, extra=stamps[REMOTE]),
                        {**stamps, REMOTE: [1, 2, False, 4, 5]}, {**stamps, REMOTE: 'x'}]:
                path.write_bytes(sessions.encoded(dict(payload, project_revisions=bad)))
                with self.assertRaises(pilot.Refused):
                    LOAD_POLICY()
            path.write_bytes(sessions.encoded(dict(payload, project_revisions=stamps, late_write_issue_ids=[RUN])))
            with self.assertRaises(pilot.Refused):
                LOAD_POLICY()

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

    def test_withdrawing_one_service_drains_only_intersecting_grants(self):
        revision = self.configure()
        enabled = caps.set_cap(PROJECT, revision, 'developer', services=['browser', 'private_mail'])
        revision = enabled['cap']['revision']

        def grant(agent, services, project=PROJECT):
            return {'request': {**REQUEST, 'agent_id': agent, 'project_id': project},
                    'state': 'running', 'paperclip_binding': BINDING, 'binding': {'services': services}}

        selected = ['browser', 'private_mail']
        running = grant(pilot.AGENT, selected)
        other = grant(SECOND_AGENT, ['browser'])
        journal = SimpleNamespace(records={
            'running': running, 'unaffected': other,
            'ordinary': grant('ordinary', selected), 'sibling': grant(SECOND_AGENT, selected, SIBLING),
        })
        permits = {pilot.AGENT: running, SECOND_AGENT: other}

        def revoke(current, project, agent):
            self.assertIs(current, journal)
            self.assertEqual((project, agent), (PROJECT, pilot.AGENT))
            self.assertFalse(caps.allows_running(project, 'developer', BINDING, service='private_mail'))
            self.assertTrue(caps.allows_running(project, 'developer', BINDING, service='browser'))
            if running['state'] == 'running':
                running['state'] = 'stopping'
                raise sessions.SessionError('drain pending')
            running['state'] = 'finished'
            del permits[agent]

        with (patch.object(pilot, 'MANAGED_GRANT_AGENTS', {pilot.AGENT, SECOND_AGENT}),
              patch.object(sessions, 'Journal', return_value=journal),
              patch.object(sessions, 'permit_lock', side_effect=nullcontext),
              patch.object(sessions, 'permit_path', side_effect=lambda project, agent: (project, agent)),
              patch.object(sessions, 'read_permit', side_effect=lambda key: permits.get(key[1])),
              patch.object(sessions, 'require_tracked_resources') as tracked,
              patch.object(sessions, 'revoke_agent', side_effect=revoke) as stop):
            with self.assertRaisesRegex(sessions.SessionError, 'drain pending'):
                caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
            self.assertTrue(caps.read(PROJECT)['draining'])
            tracked.assert_not_called()
            receipt = caps.set_cap(PROJECT, revision, 'developer', services=['browser'])
        self.assertEqual(receipt['drain'], 'confirmed')
        self.assertEqual(stop.call_count, 2)
        self.assertEqual(permits, {SECOND_AGENT: other})
        self.assertEqual(caps.read(PROJECT)['services'], ['browser'])
        tracked.assert_called_once_with(journal, project_id=PROJECT)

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
