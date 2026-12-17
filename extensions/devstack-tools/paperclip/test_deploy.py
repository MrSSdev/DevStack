"""Local unit checks. No system changes, service connections or passwords."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import deploy
import install


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = Mock()
        self.enterContext(patch.object(deploy, 'routing', self.manager, create=True))
        self.enterContext(patch.object(deploy, 'SYSTEM', self.home))
        scripts = self.home / 'scripts'
        scripts.mkdir()
        self.enterContext(patch.object(deploy, 'SCRIPTS', scripts))
        for name in (*deploy.SOCKETS, *(s.replace('.socket', '-instance.service') for s in deploy.SOCKETS),
                     'paperclip-qwen-service.conf', 'paperclip-qwen-socket.conf'):
            (scripts / name).write_bytes(b'# fixture')
        self.enterContext(patch.object(deploy.os, 'chown'))
        self.enterContext(patch.object(deploy.os, 'fchown'))
        self.system = self.enterContext(patch.object(deploy, 'system'))

    def test_preflight_precedes_changes_to_tools(self):
        for result in (b'Paperclip already provisioned', b'unknown'):
            with patch.object(install, 'installer', return_value=['checked']), \
                    patch.object(install, 'run', return_value=Mock(stdout=result)) as run, \
                    patch.object(install.os, 'getuid', return_value=1000), patch.object(install.os, 'umask'), \
                    patch.object(install.sys, 'argv', ['install.py', '--with-deps']):
                if result == b'unknown':
                    with self.assertRaises(SystemExit):
                        install.main()
                else:
                    install.main()
                self.assertEqual(run.call_args_list[0].args, ('checked', 'preflight'))
                if result == b'unknown':
                    self.assertEqual(run.call_count, 1)
                else:
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(run.call_args_list[1].args[1].name, 'install.sh')

    def test_scoped_bootstrap(self):
        deploy.units()
        core = self.home / deploy.UNITS['core']
        self.assertIn('PAPERCLIP_DEVSTACK_NATIVE_SLOTS=2', core.read_text())
        self.assertIn('pg_isready -q -t 2 -h /run/paperclip-sdk-check-db -p 17432', core.read_text())
        self.assertIn('PrivateNetwork=yes', (self.home / deploy.UNITS['db']).read_text())
        self.assertNotIn('@PG@', (self.home / deploy.UNITS['db']).read_text())
        for role in ('core', 'tls'):
            override = (self.home / (deploy.UNITS[role] + '.d') / 'bootstrap.conf').read_text()
            self.assertIn('PrivateNetwork=yes', override)
        self.assertIn('JoinsNamespaceOf=' + core.name, override)
        self.assertNotIn(deploy.UNITS['bridge'], self.system.call_args.args)
        for disabled in (False, True):
            config = deploy.application(disabled)
            self.assertIs(config['auth']['disableSignUp'], disabled)
            self.assertEqual(config['server']['host'], '127.0.0.1')
            self.assertEqual(config['auth']['publicBaseUrl'], 'https://paperclip.local')

    def test_existing_unit_refused(self):
        existing = self.home / deploy.UNITS['db']
        existing.write_bytes(b'preserve')
        with self.assertRaises(FileExistsError):
            deploy.units()
        self.assertEqual(existing.read_bytes(), b'preserve')
        self.system.assert_not_called()

    def test_missing_enrollment_receipt_keeps_network_private(self):
        deploy.units()
        self.system.return_value = '500'
        with patch.object(deploy, 'run', return_value=Mock(returncode=0, stdout=b'{}')):
            with self.assertRaises(ValueError):
                deploy.enroll(b'')
        self.assertTrue((self.home / (deploy.UNITS['core'] + '.d') / 'bootstrap.conf').exists())
        self.assertFalse(any(deploy.UNITS['bridge'] in call.args for call in self.system.call_args_list))

    def test_published_install_never_reopens_a_fence_on_repeat(self):
        control = Mock()
        receipt = self.home / 'installed.json'
        receipt.write_bytes(b'{}')
        control.private.return_value = dict(version=1, commit=deploy.COMMIT, entrypoint='e', bundle='b',
                                            runner='r', policy='id')
        control.pc.load_policy.return_value = {'native_environment_id': 'id'}
        with patch.object(deploy, 'pp', control, create=True), patch.object(deploy, 'panels', create=True), \
                patch.object(deploy, 'RECEIPT', receipt), patch.object(deploy, 'digest', side_effect=['e','b','r']):
            self.assertTrue(deploy.installed())
        control.admin.maintenance.assert_not_called()
        self.system.assert_not_called()

    def test_pg_uses_only_local_peer(self):
        (self.home / 'pgdata').mkdir()
        with patch.object(deploy, 'DATA', self.home), patch.object(deploy, 'run') as command:
            command.return_value = Mock(stdout=b'', stderr=b'')
            deploy.initdb()
            self.assertTrue(all(call.kwargs['user'] == deploy.ACCOUNT for call in command.call_args_list))
            self.assertIn(b'NOSUPERUSER NOCREATEDB NOCREATEROLE', command.call_args_list[1].kwargs['data'])
        self.assertEqual((self.home / 'pgdata/pg_hba.conf').read_text().splitlines(),
                         ['local paperclip "paperclip-sdk-check" peer', 'local all all reject'])


if __name__ == '__main__':
    unittest.main()
