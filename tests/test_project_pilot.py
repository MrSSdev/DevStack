from pathlib import Path
import errno
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_pilot as pilot
from project_lifecycle import Component, LifecycleError, parse_snapshot
from project_runtime_identity import account_name


class RegisteredPilotTests(unittest.TestCase):
    def setUp(self):
        self.key = '1' * 32
        self.cfg = {'dev_user': 'ubuntu', 'projects_dir': '/home/ubuntu/projects'}
        self.project = {'project_id': self.key, 'path': '/home/ubuntu/projects/isolation-test',
                        'domain': 'isolation-test.test', 'webroot': 'public',
                        'https': True, 'database': False, 'local_mail': True}
        self.account = SimpleNamespace(pw_name='ubuntu', pw_uid=1000, pw_gid=1000,
                                       pw_dir='/home/ubuntu')

    def spec(self, *, for_hosting=False, **changes):
        with patch.object(pilot, 'read_control_json',
                          side_effect=[self.cfg, {'isolation-test': {**self.project, **changes}}]), \
             patch.object(pilot.pwd, 'getpwnam', return_value=self.account):
            return pilot.registered('isolation-test', for_hosting=for_hosting)

    def test_pending_publication_allows_hosting_recovery_but_blocks_executor_lookup(self):
        state = {'isolation_id': self.key, 'isolation_publish_pending': True}
        with self.assertRaisesRegex(ValueError, 'isolation publication has not completed'):
            self.spec(**state)
        spec, key, _ = self.spec(for_hosting=True, **state)
        self.assertTrue(spec['isolated'])
        self.assertEqual(key, self.key)

    def test_only_confirmed_missing_or_old_backend_is_unsupported(self):
        installed = {'package': 'installed', 'version': '0.9.0', 'binary': 'ordinary-root-owned'}
        missing = {'package': 'not-found', 'version': None, 'binary': 'missing'}
        with patch.object(pilot, 'package_info', return_value=missing), \
             patch.object(pilot.subprocess, 'run') as command, \
             self.assertRaises(pilot.UnsupportedIsolationBackend):
            pilot.require_backend()
        command.assert_not_called()
        with patch.object(pilot, 'package_info', return_value=installed), \
             patch.object(pilot.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)), \
             self.assertRaises(pilot.UnsupportedIsolationBackend):
            pilot.require_backend()
        with patch.object(pilot, 'package_info', return_value=installed), \
             patch.object(pilot.subprocess, 'run', return_value=subprocess.CompletedProcess([], 2)), \
             self.assertRaises(subprocess.CalledProcessError):
            pilot.require_backend()
        for package in ({**missing, 'package': 'unknown'}, {**installed, 'binary': 'missing'}):
            with self.subTest(package=package), patch.object(pilot, 'package_info', return_value=package), \
                 self.assertRaises(ValueError) as raised:
                pilot.require_backend()
            self.assertNotIsInstance(raised.exception, pilot.UnsupportedIsolationBackend)

    def test_eligible_backend_still_requires_safe_binary_and_no_capabilities(self):
        installed = {'package': 'installed', 'version': '0.13.1', 'binary': 'ordinary-root-owned'}
        with patch.object(pilot, 'package_info', return_value=installed) as info, \
             patch.object(pilot.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)), \
             patch.object(pilot.os, 'getxattr', side_effect=OSError(errno.ENODATA, 'no capabilities')) as xattr:
            pilot.require_backend()
            xattr.assert_called_once_with('/usr/bin/bwrap', 'security.capability')
            xattr.side_effect = None
            xattr.return_value = b'capability'
            with self.assertRaisesRegex(ValueError, 'file capabilities'):
                pilot.require_backend()
            info.return_value = {**installed, 'binary': 'review-required'}
            with self.assertRaisesRegex(ValueError, 'binary requires review'):
                pilot.require_backend()

    def test_existing_mail_setting_not_rewritten(self):
        spec, key, account = self.spec()
        self.assertEqual(key, self.key)
        self.assertTrue(spec['settings']['local_mail'])
        self.assertEqual(account, self.account)
        for changes in ({'database': True}, {'https': False}, {'webroot': 'web'},
                        {'overrides': 'client_max_body_size 32m;'},
                        {'isolation_id': '2' * 32},
                        {'project_id': 'bad'}, {'path': '/tmp/other'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.spec(**changes)

    def test_smtp_needs_both_activation_and_existing_local_mail_opt_in(self):
        with patch.object(pilot, 'journal'):
            for changes, enabled in (({}, False), ({'isolation_id': self.key}, True),
                                     ({'isolation_id': self.key, 'local_mail': False}, False)):
                spec, key, _ = self.spec(**changes)
                runtime = pilot.plan_for(spec, key).runtime
                self.assertEqual(runtime.smtp_socket is not None, enabled)
                if enabled:
                    self.assertEqual(runtime.smtp_socket, runtime.sockets.parent / 'smtp/smtp.sock')

    def test_smtp_opt_in_for_isolated_laravel_mariadb(self):
        registration = dict(engine='laravel', database=True, isolation_id=self.key,
                            isolated_database_owner='b' * 32)
        with patch.object(pilot, 'journal'):
            for mail in (False, True):
                spec, key, _ = self.spec(**registration, local_mail=mail)
                self.assertTrue(spec['isolated_database'])
                runtime = pilot.plan_for(spec, key).runtime
                self.assertEqual(runtime.smtp_socket, runtime.sockets.parent / 'smtp/smtp.sock' if mail else None)
            with self.assertRaises(ValueError):
                self.spec(**registration, local_mail=1)

    def test_registered_units_use_exact_registration(self):
        user = account_name('p', self.key)
        component = Component('php', user, Path('/unused/php.sock'), self.key)
        self.assertEqual(component.runtime_directory, 'devstack-pilot-' + self.key + '-php')
        values = {'Id': component.unit, 'LoadState': 'loaded', 'ActiveState': 'active',
                  'Transient': 'yes', 'User': '', 'Description': component.description}
        def result():
            return subprocess.CompletedProcess([], 0, stdout=''.join(
                f'{k}={v}\n' for k,v in values.items()), stderr='')
        self.assertEqual(parse_snapshot(result(), component), 'active')
        values['User'] = 'root'  # A unit started by an earlier pilot build.
        self.assertEqual(parse_snapshot(result(), component), 'active')
        values['User'] = user
        with self.assertRaises(LifecycleError):
            parse_snapshot(result(), component)
        with self.assertRaises(ValueError):
            Component('php', user, Path('/unused/php.sock'), '../other').unit

    def test_private_writable_selection_has_no_fallback(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'storage').mkdir()
            source = pilot.PrivateSources(root)
            try:
                with self.assertRaises(ValueError):
                    source.bind('storage', writable=True, optional=True)
                source.writable['storage'] = os.open(root / 'storage', pilot.DIR_FLAGS)
                args = source.bind('storage', writable=True)
                self.assertEqual(args[0], '--bind-fd')
                self.assertEqual(args[2], str(root / 'storage'))
                self.assertFalse(os.get_inheritable(int(args[1])))
                with self.assertRaises(ValueError):
                    source.bind('', writable=True)
            finally:
                source.close()

    def test_host_mount_namespace_is_refused_before_mount(self):
        spec, key, account = self.spec()
        identity = {'uid': 900, 'gid': 901}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            path.chmod(0o711)
            # Unit tests run without privileges: simulate the namespace stat
            # results rather than trying to inspect PID 1 on the runner.
            real_stat = os.stat
            namespace_stat = real_stat('/proc/self/ns/mnt')
            def simulated_stat(target, *args, **kwargs):
                if target in ('/proc/self/ns/mnt', '/proc/1/ns/mnt'):
                    return namespace_stat
                return real_stat(target, *args, **kwargs)
            with patch.object(pilot, 'require_backend'), \
                 patch.object(pilot.os, 'geteuid', return_value=0), \
                 patch.object(pilot, 'registered', return_value=(spec,key,account)), \
                 patch.object(pilot, 'journal', return_value=path), \
                 patch.object(pilot, 'verify_binding', return_value=identity), \
                 patch.object(pilot, 'runtime_dir', return_value=path), \
                 patch.object(pilot, 'protected_parents'), \
                 patch.object(pilot, 'protected_control'), \
                 patch.object(pilot.os, 'stat', side_effect=simulated_stat), \
                 patch.object(pilot, 'mount_command') as mount:
                with self.assertRaisesRegex(ValueError, 'PrivateMounts'):
                    pilot.launch(key, 'php')
                mount.assert_not_called()


if __name__ == '__main__':
    unittest.main()
