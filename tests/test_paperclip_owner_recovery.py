"""Synthetic DevStack-side acceptance of the password-authorized owner bridge."""
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import devstackd
import paperclip_admin as panel


CURRENT = 'fixture-current-devstack'
NEW = 'fixture-new-paperclip'
REQUEST = {'devstack_password': CURRENT, 'email': 'new.owner@example.test', 'new_password': NEW}


class PaperclipOwnerRecovery(unittest.TestCase):
    def test_existing_admin_mode_and_independent_password_gate_precede_launcher(self):
        for state in ('fresh-auth-required', 'throttled', 'unconfirmed'):
            with (patch.object(panel, 'require_admin_mode'),
                  patch.object(panel, 'enrolled_recovery', return_value=__import__('contextlib').nullcontext(3)),
                  patch.object(panel, 'verify_recovery_password', return_value=state) as verify,
                  patch.object(panel.subprocess, 'Popen') as launch):
                self.assertEqual(panel.recover_owner(REQUEST), {'state': state})
                verify.assert_called_once_with(CURRENT.encode())
                launch.assert_not_called()
        with (patch.object(panel, 'require_admin_mode', side_effect=ValueError('not password mode')),
              patch.object(panel, 'verify_recovery_password') as verify,
              patch.object(panel.subprocess, 'Popen') as launch):
            reply = devstackd.handle(json.dumps({'op': 'paperclip_admin_recover_owner', 'data': REQUEST}).encode())
            self.assertEqual(json.loads(reply), {'ok': True, 'result': {'state': 'unconfirmed'}})
            verify.assert_not_called()
            launch.assert_not_called()

    def test_local_daemon_never_relays_private_error_or_unknown_selector(self):
        private_error = f'not public: {CURRENT} / {NEW}'
        with patch.object(panel, 'recover_owner', side_effect=RuntimeError(private_error)), redirect_stderr(io.StringIO()) as err:
            reply = devstackd.handle(json.dumps({'op': 'paperclip_admin_recover_owner', 'data': REQUEST}).encode())
        self.assertNotIn(CURRENT, reply.decode() + err.getvalue())
        self.assertNotIn(NEW, reply.decode() + err.getvalue())
        self.assertEqual(json.loads(reply), {'ok': True, 'result': {'state': 'unconfirmed'}})
        with patch.object(panel, 'require_admin_mode'), patch.object(panel, 'enrolled_recovery') as enrolled:
            for data in ({**REQUEST, 'owner_user_id': 'not permitted'}, {**REQUEST, 'path': '/tmp/not-allowed'},
                         {**REQUEST, 'new_password': 'x' * 129}, {**REQUEST, 'email': 'wrong alias!'}):
                with self.assertRaises(ValueError):
                    panel.recover_owner(data)
            enrolled.assert_not_called()

    def test_only_one_authenticated_recovery_and_stop_rpc_does_not_wait(self):
        slot = threading.BoundedSemaphore(1)
        entered, finish = threading.Event(), threading.Event()

        def recovery(data):
            self.assertEqual(data, REQUEST)
            entered.set()
            return {'state': 'confirmed' if finish.wait(3) else 'unconfirmed'}

        def send(op, data, uid=None):
            client, server = socket.socketpair()
            self.addCleanup(client.close)
            self.addCleanup(server.close)
            client.settimeout(1)
            client.sendall(json.dumps({'op': op, 'data': data}).encode() + b'\n')
            devstackd.serve_client(server, os.getuid() if uid is None else uid, slot)
            return client

        def receive(client):
            with client.makefile('rb') as reply:
                return json.loads(reply.readline())

        with (patch.object(panel, 'recover_owner', side_effect=recovery) as perform,
              patch.dict(devstackd.OPS, {'ai_stop': lambda data: {'stopped': data['session']}})):
            try:
                denied = send('paperclip_admin_recover_owner', REQUEST, os.getuid() + 1)
                self.assertEqual(receive(denied), {'ok': False, 'error': 'Unauthorized local process'})
                perform.assert_not_called()
                first = send('paperclip_admin_recover_owner', REQUEST)
                self.assertTrue(entered.wait(1))
                stopped = send('ai_stop', {'session': 'fixture-executor'})
                self.assertEqual(receive(stopped), {'ok': True, 'result': {'stopped': 'fixture-executor'}})
                second = send('paperclip_admin_recover_owner', REQUEST)
                self.assertEqual(receive(second), {'ok': True, 'result': {'state': 'unconfirmed'}})
                perform.assert_called_once_with(REQUEST)
            finally:
                finish.set()
            self.assertEqual(receive(first), {'ok': True, 'result': {'state': 'confirmed'}})
            self.assertTrue(slot.acquire(timeout=1))
            slot.release()

    def test_disconnect_does_not_cancel_worker_or_hold_recovery_slot(self):
        slot = threading.BoundedSemaphore(1)
        entered, finish, completed = threading.Event(), threading.Event(), threading.Event()

        def recovery(_):
            entered.set()
            if finish.wait(3):
                completed.set()
            return {'state': 'unconfirmed'}

        with patch.object(panel, 'recover_owner', side_effect=recovery):
            client, server = socket.socketpair()
            with client, server:
                client.sendall(json.dumps({'op': 'paperclip_admin_recover_owner', 'data': REQUEST}).encode() + b'\n')
                devstackd.serve_client(server, os.getuid(), slot)
                try:
                    self.assertTrue(entered.wait(1))
                    client.close()
                    self.assertFalse(slot.acquire(blocking=False))
                finally:
                    finish.set()
                self.assertTrue(slot.acquire(timeout=1))
                self.assertTrue(completed.is_set())
                slot.release()

    def test_missing_and_untrusted_launchers_are_not_advertised(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / 'fake'
            with (patch.object(panel, 'recovery_verifier_available'),
                  patch.object(panel, 'protected_parents'),
                  patch.object(panel, 'RECOVERY_LAUNCHER', helper)):
                self.assertFalse(panel.owner_recovery_available())
                helper.symlink_to('/usr/bin/true')
                self.assertFalse(panel.owner_recovery_available())
                helper.unlink()
                helper.write_text('fixture')
                helper.chmod(0o777)
                self.assertFalse(panel.owner_recovery_available())

    def test_exact_piped_helper_receives_only_new_secret_and_readonly_enrollment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            enrollment = root / 'enrollment.json'
            enrollment.write_text('{"owner_user_id":"synthetic-fixed-owner"}')
            helper = root / 'recover-owner'
            fixture = r'''
import json, os, sys
assert len(sys.argv) == 1
assert set(os.environ) <= {'PATH', 'LANG', 'DEVSTACK_OWNER_RECOVERY_ENROLLMENT_FD', 'LC_CTYPE'}
auth = os.fdopen(int(os.environ['DEVSTACK_OWNER_RECOVERY_ENROLLMENT_FD']))
assert json.load(auth) == {'owner_user_id': 'synthetic-fixed-owner'}
assert json.load(sys.stdin) == {'email': 'new.owner@example.test', 'new_password': 'fixture-new-paperclip'}
sys.stdout.write('{"state":"confirmed"}\n')
'''
            helper.write_text('#!' + sys.executable + '\n' + fixture, encoding='utf-8')
            helper.chmod(0o700)

            @contextmanager
            def fixture_enrollment():
                with enrollment.open('rb') as stream:
                    yield stream.fileno()

            with (patch.object(panel, 'require_admin_mode'),
                  patch.object(panel, 'enrolled_recovery', fixture_enrollment),
                  patch.object(panel, 'verify_recovery_password', return_value='confirmed') as verify,
                  patch.object(panel, 'RECOVERY_LAUNCHER', helper)):
                self.assertEqual(panel.recover_owner(REQUEST), {'state': 'confirmed'})
                verify.assert_called_once_with(CURRENT.encode())
                helper.write_text('#!' + sys.executable + '\nprint("extra and private")\n')
                self.assertEqual(panel.recover_owner(REQUEST), {'state': 'unconfirmed'})

    def test_available_requires_exact_nonmutating_launcher_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            enrollment = root / 'enrollment.json'
            enrollment.write_text('{"owner_user_id":"synthetic-fixed-owner"}')
            helper = root / 'recover-owner'
            (root / 'probe_dependency.py').write_text('ready = True\n')
            fixture = r'''
import json, os, sys
assert sys.argv[1:] == ['--probe']
assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
assert sys.pycache_prefix == '/dev/null'
sys.path.insert(0, os.path.dirname(__file__))
import probe_dependency
assert probe_dependency.ready
assert sys.stdin.read() == ''
assert json.load(os.fdopen(int(os.environ['DEVSTACK_OWNER_RECOVERY_ENROLLMENT_FD']))) == {
    'owner_user_id': 'synthetic-fixed-owner',
}
sys.stdout.write('{"state":"available"}\n')
'''
            helper.write_text('#!' + sys.executable + '\n' + fixture, encoding='utf-8')
            helper.chmod(0o700)

            @contextmanager
            def fixture_enrollment():
                with enrollment.open('rb') as stream:
                    yield stream.fileno()

            with (patch.object(panel, 'recovery_verifier_available'),
                  patch.object(panel, 'enrolled_recovery', fixture_enrollment),
                  patch.object(panel, 'RECOVERY_LAUNCHER', helper),
                  patch.object(panel, '_recovery_probe', (None, False))):
                self.assertTrue(panel.owner_recovery_available())
                self.assertTrue(panel.owner_recovery_available())
                self.assertFalse((root / '__pycache__').exists())
                helper.write_text('#!' + sys.executable + '\nprint("unconfirmed")\n')
                self.assertFalse(panel.owner_recovery_available())

    def test_snapshot_preserves_stock_shape_unless_recovery_is_verified(self):
        stock_keys = {'integration', 'admission', 'projects', 'active',
                      'default_project_access', 'executors', 'capabilities'}
        with (patch.object(panel, 'require_admin_mode'),
              patch.object(panel, 'cap_controller', return_value=None),
              patch.object(panel, 'pilot_policy', return_value=None),
              patch.object(panel.sessions, 'registry_lock', side_effect=BlockingIOError),
              patch.object(panel, 'recovery_verifier_available', side_effect=FileNotFoundError)):
            stock = panel.snapshot({})
            self.assertEqual(set(stock), stock_keys)
            with patch.object(panel, 'owner_recovery_available') as probe:
                for unavailable in (False, None, 'true', 1):
                    probe.return_value = unavailable
                    self.assertEqual(panel.snapshot({}), stock)
                probe.return_value = True
                self.assertEqual(panel.snapshot({}), {**stock, 'owner_recovery_available': True})

    def test_native_password_units_have_same_astral_limit(self):
        self.assertEqual(panel.recovery_credentials({'email': 'new.owner@example.test',
            'new_password': '🔒' * 64})['new_password'], '🔒' * 64)
        for password in ('🔒' * 65, '🔒' * 3, 'x' * 7, 'abcdefgh\u007f'):
            with self.assertRaises(ValueError):
                panel.recovery_credentials({'email': 'new.owner@example.test', 'new_password': password})

    def test_root_verifier_uses_fixed_php_and_second_protected_throttle(self):
        with (patch.object(panel, 'recovery_verifier_available') as available,
              patch.object(panel.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run):
            self.assertEqual(panel.verify_recovery_password(CURRENT.encode()), 'confirmed')
            available.assert_called_once_with()
            args = run.call_args.args[0]
            options = run.call_args.kwargs
            self.assertEqual(args[:3], ['/usr/bin/php8.5', '-n', '-r'])
            self.assertEqual(args[4:], ['--', '/opt/devstack/security.php'])
            self.assertEqual(Path(args[5]), panel.RECOVERY_SECURITY)
            self.assertIn('require $argv[1];', args[3])
            self.assertIn('devstack_password_valid($password)', args[3])
            self.assertIn('devstack_login_limit(reserve: true, path: $limit)', args[3])
            self.assertNotIn(CURRENT, repr(args) + repr(options['env']))
            self.assertEqual(options['input'], CURRENT.encode())
            self.assertEqual(options['stderr'], subprocess.DEVNULL)


if __name__ == '__main__':
    unittest.main()
