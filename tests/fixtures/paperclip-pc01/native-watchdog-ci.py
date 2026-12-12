"""Disposable user-systemd witness for the watchdog and BindsTo graph.

This does not call installed DevStack, Paperclip, or a provider. The related
installed fixture checks the journal after stock Exec Server owner death.
"""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'daemon'))
from paperclip_native_lifetime import Watchdog


WATCHDOG_US = 2_000_000


def child(path):
    watchdog = Watchdog.from_environment(watchdog_usec=WATCHDOG_US)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(1)
        server.settimeout(0.1)
        while True:
            if watchdog is not None:
                watchdog.heartbeat()
            try:
                peer, _ = server.accept()
            except TimeoutError:
                continue
            with peer:
                peer.sendall(b'fixture-ready')


def systemctl(*args, check=True):
    return subprocess.run(['systemctl', '--user', *args], check=check, timeout=8,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def state(unit):
    data = systemctl('show', '-p', 'ActiveState', '-p', 'MainPID', '-p', 'InvocationID',
                     '-p', 'ControlGroup', '-p', 'Result', '--', unit, check=False)
    return dict(line.split('=', 1) for line in data.stdout.splitlines())


def wait_for(predicate):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.05)
    raise AssertionError('Fixture did not reach its expected systemd state')


def ready(path):
    try:
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(0.2)
            peer.connect(str(path))
            return peer.recv(64) == b'fixture-ready'
    except OSError:
        return False


def populated(group):
    cgroup = Path('/sys/fs/cgroup') / group.lstrip('/')
    try:
        rows = (cgroup / 'cgroup.events').read_text().splitlines()
    except FileNotFoundError:
        return None if cgroup.exists() else False
    witness = [row for row in rows if row.startswith('populated ')]
    if witness == ['populated 1']:
        return True
    return False if witness == ['populated 0'] else None


def start(unit, path, *, watchdog=False, parent=None):
    properties = ['--property=KillMode=control-group', '--property=Restart=no']
    if watchdog:
        properties += ['--property=WatchdogSec=2s', '--property=WatchdogSignal=SIGKILL', '--property=NotifyAccess=main']
    if parent:
        properties += ['--property=BindsTo=' + parent, '--property=After=' + parent]
    subprocess.run(['systemd-run', '--user', '--quiet', '--unit', unit, *properties,
                    sys.executable, '-I', '-S', '-B', str(Path(__file__).resolve()), str(path)],
                   check=True, timeout=8)
    wait_for(lambda: ready(path))
    info = state(unit)
    assert info['ActiveState'] == 'active' and int(info['MainPID']) > 1 and populated(info['ControlGroup']) is True
    return info


def signal_exact(unit, info, signum):
    fd = os.pidfd_open(int(info['MainPID']))
    try:
        assert state(unit) == info
        signal.pidfd_send_signal(fd, signum)
    finally:
        os.close(fd)


def scenario(role, signum, *, after_drain=False):
    prefix = 'devstack-watchdog-fixture-' + uuid4().hex
    controller, owner, executor, successor = [f'{prefix}-{name}.service' for name in ('core', 'owner', 'exec', 'next')]
    with tempfile.TemporaryDirectory(prefix='pc-watchdog-') as tmp:
        base = Path(tmp)
        try:
            c = start(controller, base / 'c', watchdog=True)
            o = start(owner, base / 'o', watchdog=True, parent=controller)
            e = start(executor, base / 'e', parent=owner)
            if after_drain:
                systemctl('stop', executor)
                wait_for(lambda: populated(e['ControlGroup']) is False and state(executor).get('MainPID') == '0')
            target, witness = (controller, c) if role == 'controller' else (owner, o)
            signal_exact(target, witness, signum)
            expected = 'watchdog' if signum == signal.SIGSTOP else 'signal'
            wait_for(lambda: state(target).get('Result') == expected)
            wait_for(lambda: populated(o['ControlGroup']) is False and populated(e['ControlGroup']) is False)
            assert not ready(base / 'e') and state(executor).get('MainPID') == '0'
            if role == 'owner':
                assert ready(base / 'c')
            # A fresh authored start has a different invocation/socket. The
            # stopped executor stays drained. No unit requests its restart.
            next_info = start(successor, base / 'next')
            assert next_info['InvocationID'] != e['InvocationID'] and not ready(base / 'e')
            phase = 'after drain' if after_drain else 'before drain'
            print(f'PASS {role} {expected} {phase}: private socket drained; fresh invocation only', flush=True)
        finally:
            systemctl('stop', successor, executor, owner, controller, check=False)
            systemctl('reset-failed', successor, executor, owner, controller, check=False)


if __name__ == '__main__':
    if len(sys.argv) == 2:
        child(sys.argv[1])
    else:
        assert len(sys.argv) == 1 and os.geteuid() != 0
        for name in ('controller', 'owner'):
            for sig in (signal.SIGKILL, signal.SIGSTOP):
                scenario(name, sig)
                scenario(name, sig, after_drain=True)
