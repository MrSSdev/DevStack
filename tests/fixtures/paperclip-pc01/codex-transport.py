"""Disposable CI experiment for a fixed TLS forwarder in the Codex cgroup."""

from contextlib import contextmanager
import http.client
from http import HTTPStatus
import json
import os
from pathlib import Path
import pwd
import re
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
MANAGED_UNIT = re.compile(r'devstack-executor-session-([a-f0-9]{32})\.service')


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


def owned_witness(unit, run, app_pid, executor_pid):
    match = MANAGED_UNIT.fullmatch(unit)
    assert match and app_pid.isdecimal() and executor_pid.isdecimal()
    record = Path('/var/lib/devstack/executor-sessions') / ('session-' + match[1])
    marker = json.loads((record / 'paperclip-pc01.json').read_text())
    assert (marker['run_id'], marker['mode']) == (run, 'codex-fixture')
    group = Path('/sys/fs/cgroup/system.slice') / unit
    proxy = Path(PROXYD).resolve()
    startup_deadline = time.monotonic() + 3
    while True:
        members = (group / 'cgroup.procs').read_text().split()
        assert {app_pid, executor_pid} <= set(members), 'The observed App Server or executor left the exact cgroup'
        forwarders = [pid for pid in members if Path('/proc', pid, 'exe').resolve() == proxy]
        if forwarders:
            relay_pid, = forwarders
            break
        assert time.monotonic() < startup_deadline, 'The stock relay did not become ready in the exact cgroup'
        time.sleep(0.02)
    assert Path('/proc', relay_pid).stat().st_uid == pwd.getpwnam(RELAY_IDENTITY).pw_uid != 0
    app_net = Path('/proc', app_pid, 'ns/net')
    executor_net = Path('/proc', executor_pid, 'ns/net')
    assert os.path.samestat(app_net.stat(), Path('/proc', relay_pid, 'ns/net').stat())
    assert len({app_net.stat().st_ino, executor_net.stat().st_ino, Path('/proc/self/ns/net').stat().st_ino}) == 3
    assert Path('/proc', app_pid, 'root/opt/pc01-fixture-ca.pem').is_file()
    assert not Path('/proc', app_pid, 'root/opt/devstack-pc01-codex/tls-fixture').exists()
    assert not Path('/proc', executor_pid, 'root/opt/pc01-fixture-ca.pem').exists()
    endpoint = f'{ADDRESS[0]}:{ADDRESS[1]}'
    # Keep the namespace alive across settlement, independently of the
    # managed processes. The observer has no command or release channel.
    with app_net.open('rb') as pinned:
        namespace = f'/proc/{os.getpid()}/fd/{pinned.fileno()}'
        private_loopback(namespace)
        private_loopback(str(executor_net))
        listener, = listeners(namespace)
        assert listener.split()[3] == endpoint
        assert not listeners(str(executor_net)) and not listeners('/proc/self/ns/net')

        def connections():
            lines = in_namespace(namespace, '/usr/bin/ss', '-H', '-tnp', 'state', 'established').splitlines()
            return [row for row in lines if endpoint in row.split()]

        deadline = time.monotonic() + 5
        while True:
            rows = connections()
            if all(any(f'pid={pid},' in row for row in rows) for pid in (app_pid, relay_pid)):
                break
            assert time.monotonic() < deadline, 'No live stock App Server connection through the fixed relay'
            time.sleep(0.03)
        print(json.dumps({'relay_pid': int(relay_pid), 'stock_app_connection_observed': True,
                          'listener_only_in_app_namespace': True,
                          'app_and_executor_loopback_only': True, 'private_key_outside_checkout_and_app': True}),
              flush=True)
        assert sys.stdin.readline() == 'confirmed\n'
        assert not connections() and not listeners(namespace)
        assert all(not Path('/proc', pid).exists() for pid in (app_pid, executor_pid, relay_pid))
        assert not (Path('/run') / unit.removesuffix('.service') / 'tls/origin.sock').exists()
        print(json.dumps({'connection_removed': True, 'listener_removed': True, 'origin_socket_removed': True}),
              flush=True)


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


def observe(app_pid, reference_pid):
    return observe_process(HELPER, 'witness', app_pid, reference_pid)


def observe_owned(unit, run, app_pid, executor_pid):
    return observe_process(__file__, 'owned-witness', unit, run, app_pid, executor_pid)


@contextmanager
def observe_process(helper, *arguments):
    with subprocess.Popen(['sudo', '/usr/bin/python3', '-I', str(helper), *map(str, arguments)],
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
        case ['owned-witness', unit, run, app_pid, executor_pid]:
            owned_witness(unit, run, app_pid, executor_pid)
        case ['client']:
            client()
        case _:
            raise SystemExit('Unexpected transport fixture command')
