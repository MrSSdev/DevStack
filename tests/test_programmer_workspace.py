import io
import tempfile
from types import SimpleNamespace
from pathlib import Path
import socket
import struct
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_browser
import project_workspace as workspace
from project_executor import sandbox_argv


class WorkspaceTests(unittest.TestCase):
    def test_developer_argv_refuses_the_host_network(self):
        with patch('project_executor.os.stat'), patch('project_executor.os.path.samestat', return_value=True):
            with self.assertRaisesRegex(ValueError, 'own network namespace'):
                sandbox_argv(3, None, None, None, {'profile': 'developer', 'argv': ['/bin/sh']})

    def test_browser_unit_uses_its_session_identity_and_private_endpoint(self):
        session = SimpleNamespace(session_id='00' * 16, unit='devstack-executor-session-fixture.service')
        with tempfile.TemporaryDirectory() as directory, \
                patch('project_browser.pwd.getpwnam', side_effect=KeyError), \
                patch('project_browser.grp.getgrnam', side_effect=KeyError), \
                patch('project_browser.subprocess.run') as run:
            def publish_socket(*args, **kwargs):
                path = Path(directory, 'browser-channel/endpoint/control.sock')
                with socket.socket(socket.AF_UNIX) as listener:
                    listener.bind(str(path))
                    path.chmod(0o666)
            run.side_effect = publish_socket
            endpoint = project_browser.start_browser(session, Path(directory), 'owned.test', '/tools', 4)
            args = run.call_args.args[0]
            self.assertIn('--property=DynamicUser=yes', args)
            self.assertIn('--property=User=dsb-' + 'a' * 26, args)
            self.assertIn('--property=BindsTo=' + session.unit, args)
            self.assertIn('--property=After=' + session.unit, args)
            self.assertIn('--property=BindPaths=' + str(endpoint) + ':/run/browser', args)
            self.assertEqual(endpoint.parent.stat().st_mode & 0o777, 0o700)

    def test_package_destination_requires_only_public_unicast_answers(self):
        # DNS policy only. No network connection is attempted.
        for answers in ([], ['127.0.0.1'], ['1.1.1.1', '10.0.0.1'], ['169.254.1.1'], ['224.0.0.1']):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                workspace.package_address(answers)
        self.assertEqual(workspace.package_address(['1.1.1.1']), '1.1.1.1')

    def test_command_gets_pipes_and_cannot_write_the_terminal_protocol(self):
        script = ("import os,stat,sys; "
                  "assert all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in range(3)); "
                  "sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(23)")
        client, worker = socket.socketpair()
        with client, worker, client.makefile('rb') as stream:
            client.sendall(b'shell input')
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(workspace.execute(worker, [sys.executable, '-I', '-c', script]), 23)
            length = int.from_bytes(workspace.receive(stream, 4), 'big')
            self.assertEqual(workspace.receive(stream, length), b'shell input')

    def test_stream_relays_binary_output_and_exit_code(self):
        client, worker = socket.socketpair()

        def respond():
            with worker, worker.makefile('rb') as stream:
                length = int.from_bytes(workspace.receive(stream, 4), 'big')
                request = workspace.receive(stream, length)
                worker.sendall(struct.pack('!I', length) + request + struct.pack('!Ii', 0, 17))

        thread = threading.Thread(target=respond)
        thread.start()
        payload = b'with a NUL\0and newline\n'
        with client, patch.object(workspace.os, 'read', return_value=b''), \
                patch.object(workspace.sys, 'stdout') as out:
            out.buffer = io.BytesIO()
            self.assertEqual(workspace.stream_terminal(client, payload), 17)
            self.assertEqual(out.buffer.getvalue(), payload)
        thread.join(1)
        self.assertFalse(thread.is_alive())
