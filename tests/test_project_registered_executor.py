from contextlib import ExitStack, nullcontext
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_pilot as pilot
import project_registered_executor as executor
from project_data_views import PublicationError, validate_shared_tree

KEY = '1' * 32
SESSION = '2' * 32
GENERATION = '3' * 32
REQUEST = {
    'schema': 1, 'project_id': KEY, 'session_id': SESSION, 'generation': GENERATION,
    'agent_id': 'admin-proof', 'profile': executor.PROFILE,
}


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {'dev_user': 'ubuntu', 'projects_dir': '/home/ubuntu/projects'}
        self.record = {'project_id': KEY, 'isolation_id': KEY, 'path': '/home/ubuntu/projects/proof',
                       'domain': 'proof.test', 'webroot': 'public', 'https': True, 'database': False,
                       'engine': 'laravel', 'engine_status': 'ready', 'db_name': '', 'db_user': ''}
        self.nss = SimpleNamespace(pw_name='ubuntu', pw_dir='/home/ubuntu', pw_uid=1500, pw_gid=1501)

    def resolve(self, records, **runtime_changes):
        pair = Mock(identity={'uid': 2000, 'gid': 2001}, units=('php', 'http'))
        pair.status.return_value = runtime_changes.get('status', 'running')
        link = SimpleNamespace(lstat=lambda: SimpleNamespace(st_uid=runtime_changes.get('uid', 0)))
        core = Mock()
        core.site_path.return_value = core.site_link_path.return_value = link
        core.project_host_configs.return_value = ['ordinary', 'isolated', 'pool']
        core.isolated_route_matches.return_value = runtime_changes.get('route', True)
        with patch.object(pilot, 'read_control_json', side_effect=[self.cfg, records]), \
             patch.object(pilot, 'protected_parents'), \
             patch.object(pilot.pwd, 'getpwnam', return_value=self.nss), \
             patch.object(executor, 'read_control_json', return_value=records), \
             patch.object(executor, 'installed_core', return_value=core), \
             patch.object(executor, 'protected_parents'), \
             patch.object(executor, 'legacy_socket_exists', return_value=runtime_changes.get('legacy', False)), \
             patch.object(executor, 'pair_for', return_value=pair), \
             patch.object(executor, 'run', return_value=SimpleNamespace(returncode=0)), \
             patch.object(executor, 'runtime_invocation', side_effect=['a' * 32, 'b' * 32]):
            return executor.current_registration(KEY)

    def test_current_registered_profile(self):
        current = self.resolve({'proof': self.record})
        self.assertEqual(current.path, Path(self.record['path']))
        self.assertEqual(current.developer, (1500, 1501))
        self.assertEqual(current.pilot, (2000, 2001))

    def test_missing_legacy_recreated_invalid_and_duplicate(self):
        for records in ({}, {'proof': {'path': self.record['path']}},
                        {'proof': {**self.record, 'project_id': '4' * 32}},
                        {'proof': {**self.record, 'project_id': 'invalid'}},
                        {'proof': self.record, 'other': self.record}):
            with self.subTest(records=records), self.assertRaisesRegex(ValueError, 'registration'):
                self.resolve(records)

    def test_unsupported_or_incomplete_hosting(self):
        for changes in ({'path': '/tmp/proof'}, {'database': True}, {'https': False},
                        {'webroot': 'other'}, {'isolation_id': '4' * 32}, {'engine': 'none'},
                        {'engine_status': 'configuring'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.resolve({'proof': {**self.record, **changes}})
        ordinary = {k: v for k, v in self.record.items() if k != 'isolation_id'}
        with self.assertRaisesRegex(ValueError, 'does not have isolated HTTPS'):
            self.resolve({'proof': ordinary})
        for changes in ({'legacy': True}, {'route': False}, {'uid': 1000},
                        {'status': 'stopped'}, {'status': 'degraded'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.resolve({'proof': self.record}, **changes)
        self.nss.pw_uid = 0
        with self.assertRaisesRegex(ValueError, 'developer account'):
            self.resolve({'proof': self.record})

    def test_request_rejects_unbound_profile_and_launcher_inputs(self):
        session = executor.RegisteredSession(Path('/unused'), SESSION)
        for changes in ({'schema': True}, {'project_id': '../sibling'}, {'session_id': KEY},
                        {'agent_id': '../agent'}, {'profile': 'write-cli'}, {'generation': KEY + '/'},
                        {'argv': ['/usr/bin/sh']}, {'path': '/home'}, {'uid': 0}, {'unit': 'nginx'}):
            with self.subTest(changes=changes), patch.object(
                    executor, 'read_control_json', return_value={**REQUEST, **changes}):
                with self.assertRaises(ValueError):
                    session.request()
        with patch.object(executor, 'read_control_json', return_value=REQUEST):
            self.assertEqual(session.request(), REQUEST)


class NativeCheckoutTests(unittest.TestCase):
    def test_mariadb_launch_requires_same_reservation_and_live_fpm_socket(self):
        from paperclip_native_exec import MODE

        work = Path('/unused')
        session = SimpleNamespace(request=lambda: {'profile': 'developer', 'project_id': KEY}, record=work)
        binding = {'path': '/home/example/projects/dashboard', 'database_owner': SESSION, 'services': ['mariadb']}
        marker = {'mode': MODE, 'paperclip_binding': 'a' * 64, 'cap_revision': GENERATION}
        core = Mock()
        core._isolated_mariadb_pin.return_value = nullcontext((44, 'witness'))
        select = core._paperclip_isolated_database_selection
        mapping = object()
        node = os.stat(os.devnull)
        with (ExitStack() as resources,
              patch.object(executor, 'checkout_binding', side_effect=lambda *_: nullcontext((91, binding, mapping))),
              patch.object(executor, 'PinnedProject', return_value=nullcontext(SimpleNamespace(fds=[]))),
              patch.object(executor, 'validate_shared_tree'), patch.object(executor, 'mount_id', return_value=123),
              patch.object(executor.os, 'fstat', return_value=node),
              patch.object(executor.os.path, 'lexists', return_value=False),
              patch.object(executor, 'mapped_view', return_value=92),
              patch.object(executor, 'installed_core', return_value=core),
              patch('paperclip_pc01.require_worker_window'),
              patch('paperclip_native_exec.prepare_checkout') as prepare):
            select.return_value = {'reservation_id': GENERATION}
            with self.assertRaisesRegex(ValueError, 'reservation changed'):
                executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
            core._isolated_mariadb_pin.assert_not_called()
            select.return_value = {'reservation_id': SESSION}
            core._require_project_fpm_database.side_effect = ValueError('stale socket')
            with self.assertRaisesRegex(ValueError, 'stale socket'):
                executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
            prepare.assert_not_called()
            core._require_project_fpm_database.side_effect = None
            executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
            select.assert_called_with('dashboard', project_id=KEY, profile='developer', services=['mariadb'],
                                      binding=marker['paperclip_binding'], revision=GENERATION)
            core._require_project_fpm_database.assert_called_with('dashboard', KEY, 'witness')
            prepare.assert_called_once_with(resources, 92, mapping, marker, readonly=False, mariadb_fd=44)
            prepare.reset_mock()
            binding['services'] = ['dependencies', 'mariadb']
            cap = dict(profile='developer', binding=marker['paperclip_binding'], revision=GENERATION,
                       services=['mariadb'], draining=False)
            with (patch('paperclip_project_cap.read', return_value=cap),
                  patch('paperclip_project_cap.require_dependencies', return_value=nullcontext(('tools', 42))) as tools):
                with self.assertRaisesRegex(ValueError, 'Stale native'):
                    executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
                tools.assert_not_called()
                prepare.assert_not_called()
                cap['services'] = binding['services']
                executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
                prepare.assert_called_once_with(resources, 92, mapping, marker, readonly=False, mariadb_fd=44,
                                                workspace=(session, work, binding, 'tools', 42))

    def test_native_developer_requires_an_exact_service_selection(self):
        from paperclip_native_exec import MODE

        source_fd, view_fd = 91, 92
        node = os.stat(os.devnull)
        work = Path('/unused')
        mapping, launcher = object(), object()
        for profile, binding, has_resources, allowed in (
                ('developer', {'services': []}, True, True),
                ('read-only', {}, True, True),
                ('developer', {}, True, False),
                ('developer', {'services': ['browser']}, True, False),
                ('read-only', {'services': ['dependencies']}, True, False),
                ('developer', {'services': ['dependencies', 'browser']}, True, False),
                ('developer', {'services': ['mariadb']}, True, False),
                ('read-only', {'database_owner': SESSION, 'services': ['mariadb']}, True, False),
                ('read-only', {'database_owner': SESSION}, True, True),
                ('developer', {'services': []}, False, False)):
            with self.subTest(profile=profile, binding=binding, has_resources=has_resources):
                session = SimpleNamespace(request=lambda: {'profile': profile, 'project_id': KEY}, record=work)
                pinned = SimpleNamespace(fds=[])
                marker = {'mode': MODE}
                resources = object() if has_resources else None
                with (patch.object(executor, 'checkout_binding',
                                   side_effect=lambda *_: nullcontext((source_fd, binding, mapping))),
                      patch.object(executor, 'PinnedProject', return_value=nullcontext(pinned)),
                      patch.object(executor, 'validate_shared_tree'),
                      patch.object(executor, 'mount_id', return_value=123),
                      patch.object(executor.os, 'fstat', return_value=node),
                      patch.object(executor.os.path, 'lexists', return_value=False),
                      patch.object(executor, 'mapped_view', return_value=view_fd) as mapped_view,
                      patch('paperclip_pc01.require_worker_window'),
                      patch('paperclip_native_exec.prepare_checkout', return_value=launcher) as prepare):
                    if allowed:
                        readonly = profile == 'read-only'
                        self.assertIs(executor.launch_checkout(
                            session, work, binding, 6, paperclip=marker, resources=resources), launcher)
                        mapped_view.assert_called_once_with(source_fd, work / 'workspace', mapping,
                                                            readonly=readonly, executable=not readonly)
                        prepare.assert_called_once_with(resources, view_fd, mapping, marker, readonly=readonly)
                    else:
                        with self.assertRaisesRegex(ValueError, 'exact supported service selection'):
                            executor.launch_checkout(session, work, binding, 6, paperclip=marker, resources=resources)
                        mapped_view.assert_not_called()
                        prepare.assert_not_called()


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / 'ubuntu/projects/proof'
        self.root.mkdir(parents=True)
        self.parent = self.root / executor.marker_directory(GENERATION)
        self.parent.mkdir(mode=0o700)
        self.marker = self.parent / executor.MARKER
        self.marker.write_bytes(executor.marker_bytes(GENERATION))
        self.developer = (os.getuid(), os.getgid())
        self.registration = executor.Registration(self.root, self.developer, (2100, 2101),
                                                   ('proof.test', False), ('a' * 32, 'b' * 32))
        self.enterContext(patch.object(executor, 'SOURCE_HOME', home))

    def test_representative_layout_is_outside_the_projection(self):
        for name in ('.agents/skills', 'public', 'node_modules/.bin', 'vendor/bin'):
            directory = self.root / name
            directory.mkdir(parents=True)
            (directory / 'link').symlink_to('/outside')
        (self.root / '.git').write_text('gitdir: /outside')
        (self.root / '.env').write_text('SYNTHETIC_SECRET=not-for-the-proof')
        os.mkfifo(self.root / 'unsupported')
        with executor.source_descriptors(self.registration, GENERATION) as fds:
            self.assertEqual(len(fds), 3)
            self.assertTrue(os.path.samestat(os.fstat(fds[-1]), self.marker.stat()))

    def test_selected_symlink_hardlink_special_file_owner_acl_and_mount(self):
        backup = self.parent / 'backup'
        self.marker.rename(backup)
        for create in (lambda: self.marker.symlink_to(backup), lambda: os.link(backup, self.marker),
                       lambda: os.mkfifo(self.marker)):
            create()
            with self.assertRaisesRegex(ValueError, 'Unsafe registered proof metadata'):
                with executor.source_descriptors(self.registration, GENERATION):
                    self.fail('Opened an unapproved source')
            self.marker.unlink()
        backup.rename(self.marker)
        with patch.object(executor, 'has_xattr', return_value=True):
            with self.assertRaisesRegex(ValueError, 'Unsupported registered proof permissions'):
                with executor.source_descriptors(self.registration, GENERATION):
                    self.fail('Accepted ACL')
        with patch.object(executor, 'reject_nested_mounts', side_effect=ValueError('Nested project mount')):
            with self.assertRaisesRegex(ValueError, 'Nested project mount'):
                with executor.source_descriptors(self.registration, GENERATION):
                    self.fail('Accepted nested mount')
        with self.assertRaisesRegex(ValueError, 'Unsafe registered proof metadata'):
            foreign = executor.Registration(self.root, (65534, 65534), self.registration.pilot,
                                             self.registration.routing, self.registration.invocations)
            with executor.source_descriptors(foreign, GENERATION):
                self.fail('Accepted foreign owner')

    def test_replaced_component_is_not_reopened_for_read(self):
        with executor.source_descriptors(self.registration, GENERATION) as original:
            reference = executor.source_reference(original)
            self.parent.rename(self.parent.with_suffix('.old'))
            self.parent.mkdir(mode=0o700)
            self.marker.write_bytes(executor.marker_bytes(GENERATION))
            with executor.source_descriptors(self.registration, GENERATION) as replacement:
                self.assertNotEqual(executor.source_reference(replacement), reference)
                self.assertNotEqual(os.fstat(replacement[-1]).st_ino, os.fstat(original[-1]).st_ino)

    def test_live_binding_ignores_unrelated_checkout_changes_only(self):
        with executor.source_descriptors(self.registration, GENERATION) as fds:
            before = executor.source_reference(fds, live=True)
            (self.root / 'unrelated').mkdir()
            self.assertEqual(executor.source_reference(fds, live=True), before)
            self.marker.write_bytes(b'changed contents')
            self.assertNotEqual(executor.source_reference(fds, live=True), before)

    def test_checkout_binding_tolerates_edits_but_refuses_another_root_or_invocation(self):
        request = {**REQUEST, 'profile': executor.CHECKOUT_RW}
        session = Mock(identity_slot='s')
        account = {'uid': 2400, 'gid': 2401, 'account': 'session'}
        identity = (request, self.registration, account, Mock())
        self.enterContext(patch.object(executor, 'registered_identity', return_value=identity))
        self.enterContext(patch.object(executor, 'runtime_dir', side_effect=lambda key, kind: Path('/') / kind))
        info = self.root.stat()
        stamps = {kind: {'project_id': KEY, 'invocation': invocation,
                         'root': [info.st_dev, info.st_ino]}
                  for kind, invocation in zip(('php', 'http'), self.registration.invocations)}
        self.enterContext(patch.object(executor, 'read_control_json',
                                       side_effect=lambda path: stamps[path.parts[1]]))
        with executor.checkout_binding(session, None) as (root, binding, _):
            (self.root / 'ordinary-edit').mkdir()
            with executor.checkout_binding(session, binding) as (second, current, _):
                self.assertTrue(os.path.samestat(os.fstat(root), os.fstat(second)))
                self.assertEqual(binding, current)
            self.root.rename(self.root.with_suffix('.saved'))
            self.root.mkdir()
            for expected in (None, binding):
                with self.assertRaisesRegex(ValueError, 'active hosting registration'):
                    with executor.checkout_binding(session, expected):
                        self.fail('Rebound to a replacement checkout')
        self.root.rmdir()
        self.root.with_suffix('.saved').rename(self.root)
        stamps['http']['invocation'] = 'c' * 32
        with self.assertRaisesRegex(ValueError, 'active hosting registration'):
            with executor.checkout_binding(session, binding):
                self.fail('Accepted a stale hosting receipt')

    def test_checkout_accepts_package_links_only_when_all_names_are_inside(self):
        package = self.root / 'package-file'
        package.write_bytes(b'package fixture')
        os.link(package, self.root / 'package-bin')
        owner = SimpleNamespace(developer=self.developer)
        with executor.checkout_descriptor(self.registration) as fd:
            device = executor.mount_id(fd)
            validate_shared_tree(fd, owner, device, checkout=True)
            with patch('project_data_views.MAX_CHECKOUT_ENTRIES', 2), self.assertRaisesRegex(
                    PublicationError, 'exceeds entry limit'):
                validate_shared_tree(fd, owner, device, checkout=True)
            with self.assertRaises(PublicationError):
                validate_shared_tree(fd, owner, device)
            os.link(package, self.root.parent / 'adjacent-fixture')
            with self.assertRaisesRegex(PublicationError, 'outside the registered checkout'):
                validate_shared_tree(fd, owner, device, checkout=True)

    def test_component_replacement_after_the_pinned_read_blocks_enrollment(self):
        session = Mock(record=Path('/unused'))
        session.request.return_value = REQUEST
        account = {'account': 'session', 'uid': 2300, 'gid': 2301}

        def replace_after_read(fd, owner, expected):
            self.assertEqual(self.marker.read_bytes(), expected)
            self.parent.rename(self.parent.with_suffix('.old'))
            self.parent.mkdir(mode=0o700)
            self.marker.write_bytes(expected)
            self.assertNotEqual(os.fstat(fd).st_ino, self.marker.stat().st_ino)

        with patch.object(executor, 'current_registration', return_value=self.registration), \
             patch.object(executor, 'verify_binding', return_value=account), \
             patch.object(executor, 'IdMapping', return_value=SimpleNamespace(runtime_uid=2300,
                                                                              runtime_gid=2301)), \
             patch.object(executor, 'match_as_developer', side_effect=replace_after_read):
            with self.assertRaisesRegex(ValueError, 'source changed during verification'):
                executor.verified_binding(session, enroll=True)

    def test_binding_covers_restart_identity_source_generation_profile_and_session(self):
        account = {'account': 'session', 'uid': 2300, 'gid': 2301}
        original = executor.binding_for(REQUEST, self.registration, [[3, 4]], account)
        for key in ('project_id', 'generation', 'session_id', 'agent_id', 'profile'):
            self.assertNotEqual(original, executor.binding_for(
                {**REQUEST, key: 'changed'}, self.registration, [[3, 4]], account))
        self.assertNotEqual(original, executor.binding_for(REQUEST, self.registration, [[3, 5]], account))
        self.assertNotEqual(original, executor.binding_for(REQUEST, self.registration, [[3, 4]],
                                                          {**account, 'uid': 2400}))
        with tempfile.NamedTemporaryFile() as other_boot:
            with patch.object(executor, 'BOOT', Path(other_boot.name)):
                with self.assertRaisesRegex(ValueError, 'boot identity unavailable'):
                    executor.binding_for(REQUEST, self.registration, [[3, 4]], account)
                other_boot.write(b'12345678-1234-4234-8234-123456789abc\n')
                other_boot.flush()
                self.assertNotEqual(original, executor.binding_for(
                    REQUEST, self.registration, [[3, 4]], account))


if __name__ == '__main__':
    unittest.main()
