import os
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import paperclip_native_exec as native


class NativeExecTransportTests(unittest.TestCase):
    def pair(self):
        worker, checkout = (self.enterContext(peer) for peer in socket.socketpair())
        for peer in (worker, checkout):
            peer.settimeout(2)
        return worker, checkout

    def test_only_the_fixed_environment_is_configured(self):
        path = Path('/run/native-runner/native-exec.sock')
        config = tomllib.loads(native.app_environment(path))
        self.assertEqual(config, {'default': 'devstack', 'include_local': False, 'environments': [{
            'id': 'devstack', 'program': '/usr/bin/python3',
            'args': ['-I', '-S', '/opt/devstack/daemon/paperclip_native_exec.py', '--receive', str(path)],
        }]})
        for endpoint in (None, 9, Path('native-exec.sock'), Path('/run/other.sock')):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                native.app_environment(endpoint)

    def test_ordinary_child_has_no_descriptor_and_dedicated_relay_gets_cloexec(self):
        app, worker = self.pair()
        sender, receiver = self.pair()
        expected = os.readlink(f'/proc/self/fd/{app.fileno()}')
        # Deliberately make the harmless source endpoint inheritable to
        # prove spawn closes even an inadvertently open caller descriptor.
        os.set_inheritable(app.fileno(), True)
        code = """
import os, subprocess, sys
def absent(fd, expected):
    try:
        return os.readlink('/proc/self/fd/' + fd) != expected
    except FileNotFoundError:
        return True
assert absent(*sys.argv[1:])
probe = "import os, sys; assert not os.path.exists('/proc/self/fd/' + sys.argv[1])"
subprocess.run([sys.executable, '-c', probe, sys.argv[1]], check=True)
"""
        child = native.spawn_runner([sys.executable, '-c', code, str(app.fileno()), expected],
                                    Path.cwd(), {'PATH': '/usr/bin:/bin'}, {})
        self.assertEqual(child.wait(timeout=3), 0)
        self.assertEqual(socket.send_fds(sender, [b'S'], [app.fileno()]), 1)
        with socket.socket(fileno=native.receive_app_descriptor(receiver)) as relay:
            self.assertFalse(os.get_inheritable(relay.fileno()))
            relay.sendall(b'harmless')
            self.assertEqual(worker.recv(8), b'harmless')

    def test_only_a_dedicated_child_of_the_expected_app_is_admitted(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        endpoint = root / native.RELAY_SOCKET
        script = root / 'relay.py'
        script.write_text("""
import socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
    peer.connect(sys.argv[2])
    assert peer.recv(1) == b'x'
""")
        runner = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
        host = SimpleNamespace(uid=os.getuid(), gid=os.getgid())
        fake_app = "import subprocess, sys; subprocess.run(sys.argv[2:], check=True)"
        with (patch.object(native, 'PYTHON', sys.executable), patch.object(native, 'CODEX', Path(sys.executable)),
              patch.object(native, 'INSTALLED_RELAY', str(script)), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server):
            server.bind(str(endpoint))
            server.listen()
            server.settimeout(3)
            argv = native.relay_arguments(endpoint)
            ordinary = subprocess.Popen(argv)
            peer, _ = server.accept()
            with peer:
                with self.assertRaisesRegex(ValueError, 'not the pinned App Server child'):
                    native.verify_relay_peer(peer, endpoint, host, runner)
                peer.sendall(b'x')
            self.assertEqual(ordinary.wait(timeout=3), 0)
            app = subprocess.Popen([sys.executable, '-c', fake_app, 'app-server', *argv])
            peer, _ = server.accept()
            with peer:
                native.verify_relay_peer(peer, endpoint, host, runner)
                peer.sendall(b'x')
            self.assertEqual(app.wait(timeout=3), 0)

    def test_bridge_passes_std_io_and_fences_an_app_copy_on_exit(self):
        worker, checkout = self.pair()
        app, owner = self.pair()
        with native.app_stream(worker, owner):
            survivor = self.enterContext(closing(app.dup()))
            app.settimeout(2)
            app.sendall(b'{"method":"test"}\n')
            app.shutdown(socket.SHUT_WR)
            self.assertEqual(checkout.recv(65536), b'{"method":"test"}\n')
            self.assertEqual(checkout.recv(1), b'')
            checkout.sendall(b'{"result":{}}\n')
            self.assertEqual(app.recv(65536), b'{"result":{}}\n')
        self.assertEqual(survivor.recv(1), b'')
        self.assertEqual(checkout.recv(1), b'')

    @unittest.skipIf(os.geteuid() == 0, 'requires an unprivileged test peer')
    def test_unprivileged_peer_is_refused(self):
        worker, _ = self.pair()
        with self.assertRaisesRegex(ValueError, 'Unverified native Exec Server peer'):
            native.root_peer(worker)

    def test_stock_exec_argv_uses_the_required_checkout_mount(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        exe = root / 'codex'
        exe.write_bytes(b'abc')
        digest = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
        with (patch.object(native, 'CODEX', exe), patch.object(native, 'CODEX_DIGEST', digest),
              patch('project_isolation_preflight.protected_control'),
              patch('project_isolation_preflight.protected_parents')):
            command = native.checkout_command(12, 13, readonly=False)
            readonly = native.checkout_command(12, 13, readonly=True)
            exe.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Unverified stock Codex executable'):
                native.checkout_command(12, 13, readonly=False)
        self.assertEqual(command[0], '/usr/bin/bwrap')
        for flag in ('--unshare-net', '--unshare-pid', '--disable-userns', '--clearenv'):
            self.assertIn(flag, command)
        bind = command.index('--bind-fd')
        self.assertEqual(command[bind:bind + 3], ['--bind-fd', '12', '/workspace'])
        self.assertNotIn('--bind-fd', readonly)
        self.assertEqual(readonly[bind:bind + 3], ['--ro-bind-fd', '12', '/workspace'])
        self.assertEqual(readonly[:bind], command[:bind])
        self.assertEqual(readonly[bind + 3:], command[bind + 3:])
        seccomp = command.index('--seccomp')
        self.assertEqual(command[seccomp + 1], '13')
        self.assertEqual(command[-4:], ['/opt/pc01-codex', 'exec-server', '--listen', 'stdio'])
