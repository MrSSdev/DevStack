"""Disposable CI experiment for a fixed TLS forwarder in the Codex cgroup."""

from contextlib import contextmanager
import http.client
from http import HTTPStatus
import json
import os
from pathlib import Path
import pwd
import select
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time


ROOT = Path('/run/devstack-pc01-transport-ci')
ORIGIN_DIR = ROOT / 'origin'
ORIGIN = ORIGIN_DIR / 'tls.sock'
CERT = ORIGIN_DIR / 'cert.pem'
KEY = ORIGIN_DIR / 'key.pem'
HELPER = ROOT / 'transport.py'
PROXYD = '/usr/lib/systemd/systemd-socket-proxyd'
APP_IDENTITY = 'devstack-pc01-codex'
RELAY_IDENTITY = 'nobody'
ADDRESS = ('127.0.0.1', 43143)
HOST = 'pc01-transport.invalid'
CANARY = 'pc01 synthetic transport canary'
TRANSPORT_UNIT = 'devstack-pc01-transport-probe.service'
REFERENCE_UNIT = 'devstack-pc01-transport-reference.service'


def start():
    """Launch the fixed relay in a standalone disposable systemd unit."""
    assert os.geteuid() == 0
    assert not os.path.samestat(os.stat('/proc/self/ns/net'), os.stat('/proc/1/ns/net'))
    relay = pwd.getpwnam(RELAY_IDENTITY)
    origin = ORIGIN.lstat()
    assert stat.S_ISSOCK(origin.st_mode) and origin.st_gid == relay.pw_gid
    assert stat.S_IMODE(origin.st_mode) == 0o660
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(ADDRESS)
        listener.listen(4)
        forwarder = subprocess.Popen(
            ['/usr/bin/python3', '-I', '-S', __file__, 'relay', str(listener.fileno())],
            pass_fds=(listener.fileno(),), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, user=relay.pw_uid, group=relay.pw_gid, extra_groups=[],
            cwd='/', env={'PATH': '/usr/bin:/bin'})
    assert forwarder.wait() == 0


def exec_relay(descriptor):
    assert os.geteuid() == pwd.getpwnam(RELAY_IDENTITY).pw_uid != 0
    os.dup2(int(descriptor), 3, inheritable=True)
    if int(descriptor) != 3:
        os.close(int(descriptor))
    # Activation takes only this private listener. The target is a fixed
    # operator-owned synthetic Unix endpoint, with no DNS or IP egress.
    os.execve(PROXYD, [PROXYD, '--connections-max=4', str(ORIGIN)],
              {'LISTEN_PID': str(os.getpid()), 'LISTEN_FDS': '1'})


def client():
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    assert os.geteuid() == pwd.getpwnam(APP_IDENTITY).pw_uid != 0
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile=CERT)
    with socket.create_connection(ADDRESS, timeout=4) as raw, tls.wrap_socket(raw, server_hostname=HOST) as stream:
        stream.sendall(f'GET /https HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n'.encode())
        response = http.client.HTTPResponse(stream)
        response.begin()
        assert response.status == 200 and response.read() == CANARY.encode()
    with connect(f'wss://{HOST}/wss', sock=socket.create_connection(ADDRESS, timeout=4),
                 ssl=tls, proxy=None, open_timeout=4, close_timeout=2, ping_interval=None) as ws:
        ws.send(CANARY)
        assert ws.recv(timeout=4) == CANARY
        print('synthetic TLS ready', flush=True)
        try:
            ws.recv(timeout=30)
        except ConnectionClosed:
            print('synthetic TLS closed', flush=True)
        else:
            raise AssertionError('Unexpected message on the held TLS connection')


def line(process, timeout):
    if not select.select([process.stdout], [], [], timeout)[0]:
        raise AssertionError('Timed out waiting for synthetic transport evidence')
    result = process.stdout.readline(4096)
    assert result.endswith(b'\n'), result
    return result.rstrip(b'\n')


def witness(app_pid, reference_pid):
    group = Path('/sys/fs/cgroup/system.slice') / TRANSPORT_UNIT
    relay = pwd.getpwnam(RELAY_IDENTITY)
    proxy = Path(PROXYD).resolve()
    deadline = time.monotonic() + 4
    forwarders = []
    while not forwarders and time.monotonic() < deadline:
        members = (group / 'cgroup.procs').read_text().split()
        assert app_pid in members and reference_pid not in members
        forwarders = [pid for pid in members if Path('/proc', pid, 'exe').resolve() == proxy]
        if not forwarders:
            time.sleep(0.02)
    relay_pid, = forwarders
    assert Path('/proc', relay_pid).stat().st_uid == relay.pw_uid != 0
    app_net = Path('/proc', app_pid, 'ns/net')
    reference_net = Path('/proc', reference_pid, 'ns/net')
    assert os.path.samestat(app_net.stat(), Path('/proc', relay_pid, 'ns/net').stat())
    assert len({app_net.stat().st_ino, reference_net.stat().st_ino, Path('/proc/self/ns/net').stat().st_ino}) == 3

    def in_namespace(namespace, *argv):
        return subprocess.check_output(['/usr/bin/nsenter', '--net=' + namespace, '--', *argv], text=True, timeout=4)

    def listeners(namespace):
        return in_namespace(namespace, '/usr/bin/ss', '-H', '-ltn', 'sport = :' + str(ADDRESS[1])).splitlines()

    def private_loopback(namespace):
        links = json.loads(in_namespace(namespace, '/usr/sbin/ip', '-j', 'link', 'show'))
        assert [interface['ifname'] for interface in links] == ['lo']
        for family in ('-4', '-6'):
            routes = in_namespace(namespace, '/usr/sbin/ip', family, 'route', 'show', 'default')
            assert not routes.strip()

    # Hold the test application namespace across systemd stop so disappearance of
    # the listener can be checked even after its owning process has exited.
    with app_net.open('rb') as pinned:
        namespace = f'/proc/{os.getpid()}/fd/{pinned.fileno()}'
        private_loopback(namespace)
        private_loopback(str(reference_net))
        listener, = listeners(namespace)
        assert listener.split()[3] == f'{ADDRESS[0]}:{ADDRESS[1]}'
        assert not listeners(str(reference_net))
        assert not listeners('/proc/self/ns/net')
        app = pwd.getpwnam(APP_IDENTITY)
        with subprocess.Popen([
            '/usr/bin/nsenter', '--net=' + namespace, '--',
            '/usr/bin/setpriv', '--reuid', str(app.pw_uid), '--regid', str(app.pw_gid),
            '--clear-groups', '--no-new-privs', '/usr/bin/python3', '-I', str(HELPER), 'client',
        ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0) as probe:
            try:
                assert line(probe, 6) == b'synthetic TLS ready'
                print(json.dumps({'https_verified': True, 'wss_verified': True, 'relay_pid': int(relay_pid),
                                  'listener_only_in_probe_namespace': True,
                                  'probe_and_reference_loopback_only': True}), flush=True)
                assert sys.stdin.readline() == 'confirmed\n'
                assert line(probe, 5) == b'synthetic TLS closed'
                assert probe.wait(timeout=5) == 0
                assert not listeners(namespace) and not Path('/proc', relay_pid).exists()
                print(json.dumps({'connection_closed': True, 'listener_removed': True}), flush=True)
            finally:
                if probe.poll() is None:
                    probe.kill()


def admin(*argv):
    return subprocess.run(['sudo', *map(str, argv)], check=True, timeout=10)


@contextmanager
def origin():
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import unix_serve

    assert not ROOT.exists()
    admin('install', '-d', '-m', '0755', ROOT)
    server = thread = None
    try:
        admin('install', '-o', str(os.getuid()), '-g', str(os.getgid()), '-d', '-m', '0755', ORIGIN_DIR)
        admin('install', '-m', '0644', __file__, HELPER)
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'ec', '-noenc',
                        '-pkeyopt', 'ec_paramgen_curve:P-256', '-days', '1', '-subj', '/CN=' + HOST,
                        '-addext', 'subjectAltName=DNS:' + HOST, '-out', CERT, '-keyout', KEY],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        CERT.chmod(0o644)
        KEY.chmod(0o600)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(CERT, KEY)

        def request(connection, incoming):
            if incoming.path == '/https':
                return connection.respond(HTTPStatus.OK, CANARY)
            if incoming.path != '/wss':
                return connection.respond(HTTPStatus.NOT_FOUND, 'Unknown synthetic test path')

        def ws(session):
            assert session.recv(timeout=4) == CANARY
            session.send(CANARY)
            try:
                session.recv(timeout=30)
            except ConnectionClosed:
                pass

        server = unix_serve(ws, str(ORIGIN), ssl=tls, process_request=request, ping_interval=None)
        admin('chgrp', str(pwd.getpwnam(RELAY_IDENTITY).pw_gid), ORIGIN)
        ORIGIN.chmod(0o660)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield
    finally:
        if server is not None:
            server.shutdown()
        if thread is not None:
            thread.join(timeout=4)
            assert not thread.is_alive()
        admin('rm', '-f', HELPER, ORIGIN, CERT, KEY)
        admin('rmdir', ORIGIN_DIR, ROOT)


@contextmanager
def observe(app_pid, reference_pid):
    with subprocess.Popen(['sudo', '/usr/bin/python3', '-I', str(HELPER), 'witness',
                           str(app_pid), str(reference_pid)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as worker:
        try:
            before = json.loads(line(worker, 8))

            def confirm():
                worker.stdin.write(b'confirmed\n')
                before.update(json.loads(line(worker, 8)))
                assert worker.wait(timeout=5) == 0

            yield before, confirm
        finally:
            if worker.poll() is None:
                worker.stdin.close()
                worker.wait(timeout=10)


def exercise():
    """Component evidence only. Never alter the managed executor's unit."""
    def run(unit, *arguments):
        admin('systemd-run', '--quiet', '--collect', '--service-type=exec', f'--unit={unit}',
              '--property=PrivateNetwork=yes', '--property=NoNewPrivileges=yes',
              '--property=KillMode=control-group', '--property=RuntimeMaxSec=45s', *arguments)
        pid = subprocess.check_output(
            ['systemctl', 'show', '--property=MainPID', '--value', unit], text=True, timeout=4).strip()
        assert pid.isdecimal() and int(pid) > 0
        return pid

    with origin():
        try:
            reference = run(REFERENCE_UNIT, '/usr/bin/sleep', '45')
            app = run(TRANSPORT_UNIT, '/usr/bin/python3', '-I', '-S', HELPER, 'start')
            with observe(app, reference) as (evidence, confirm):
                admin('systemctl', 'stop', TRANSPORT_UNIT)
                confirm()
            return evidence
        finally:
            for unit in (TRANSPORT_UNIT, REFERENCE_UNIT):
                if subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=4).returncode == 0:
                    admin('systemctl', 'stop', unit)


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['start']:
            start()
        case ['relay', fd]:
            exec_relay(fd)
        case ['witness', app_pid, reference_pid]:
            witness(app_pid, reference_pid)
        case ['client']:
            client()
        case _:
            raise SystemExit('Unexpected transport fixture command')
