"""Hosted CI only: SIGKILL the exact accepted native owner, not its Python cleanup."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path('/run/devstack-native-php-ci')
INSTALLED = Path('/opt/devstack')
POLICY = Path('/etc/devstack/paperclip-pc01.json')
SOCK = 'devstack-paperclip-native.socket'
TEMPLATE = 'devstack-paperclip-native@.service'
UNITROOT = Path('/run/systemd/system')
SOCKETPATH = '/run/devstack-paperclip-native.sock'
EXEC = '/usr/bin/python3'
SYS = '/usr/bin/systemctl'


def controller(*args, expected_exit=0):
    completed = subprocess.run([EXEC, '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'), *args],
                               stdout=subprocess.PIPE, timeout=20)
    assert completed.returncode == expected_exit, f'Unexpected controller exit: {completed.returncode}'
    return json.loads(completed.stdout)


def fixture():
    source = ROOT / 'mapped/installed.json'
    assert source.is_file() and source.stat().st_uid == 0 and not source.is_symlink()
    config = json.loads(source.read_text())
    assert config['revision'] == json.loads((INSTALLED / 'core-release.json').read_text())['revision']
    assert config['slug'] == 'native-mapped-workspace'
    return config['project']


def bounded(check, seconds=10):
    until = time.monotonic() + seconds
    while True:
        if result := check():
            return result
        if time.monotonic() >= until:
            raise TimeoutError('Native crash fixture did not reach its bounded checkpoint')
        time.sleep(0.05)


def owner():
    from paperclip_native_lifetime import Watchdog, require_lifetime_owner
    from paperclip_pc01 import AGENT, NativeTaskAssignment
    from paperclip_project_cap import read as read_cap
    from project_executor_sessions import PendingNativeStart

    watchdog = Watchdog.from_environment(required=True)
    watchdog.heartbeat()
    lifetime_owner = require_lifetime_owner()
    values = [str(uuid4()) for _ in range(7)]
    company, environment, lease, run, issue, agent, remote_project = values
    project = fixture()
    assignment = NativeTaskAssignment(company, environment, lease, 'ci-owner-crash', run, issue, agent,
                                      remote_project, read_only=False)
    assert not POLICY.exists() and not POLICY.is_symlink()
    with POLICY.open('x') as policy:
        json.dump({'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': company, 'agent_id': agent,
                   'projects': {remote_project: project}, 'late_write_issue_ids': []}, policy)
    granted = controller('grant', 'developer', project, uuid4().hex, AGENT, '--services', '')
    sid = granted['session_id']
    controller('set-paperclip-project-cap', project, read_cap(project)['revision'], 'developer')
    generation = str(uuid4())
    reservation = PendingNativeStart(assignment, generation, deadline=time.monotonic() + 15,
                                     lease_deadline_ns=None, lifetime_owner=lifetime_owner)
    with reservation.exec_server(lambda supplied, **_: supplied == generation) as app:
        # No model or account. A dummy host-side child occupies a separate
        # process group, but the actual executor is stock Exec Server. Use
        # the real durable once-only host launch fence before SIGKILL.
        def spawn(runtime_ms):
            assert runtime_ms == 0
            return subprocess.Popen(['/usr/bin/sleep', '120'], start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        child = reservation.launch_native_runner(app, spawn)
        session = reservation._native_session
        print(json.dumps({'owner': lifetime_owner, 'pid': os.getpid(), 'child': child.pid,
                          'run': run, 'sid': sid, 'executor': session.unit}), flush=True)
        # A normal return would run context-manager cleanup and invalidate
        # this crash test. Only the controlling test may SIGKILL the owner.
        time.sleep(90)
        raise AssertionError('The fixture owner was not killed')


def populated(cgroup):
    try:
        return 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
    except FileNotFoundError:
        return False


def check():
    from paperclip_native_exec import CODEX
    from paperclip_native_lifetime import CGROUP_ROOT, OWNER_SLICE, lifetime_owner_stopped, verify_lifetime_owner
    from paperclip_pc01 import AGENT, read_settlement, settlement_entry
    from project_executor_sessions import (Journal, UNIT_PREFIX, identifier, lookup, native_host_state,
                                           paperclip_run, permit_path, read_permit, registry_lock)

    # Load the *installed* socket and owner template in the hosted CI
    # guest. Only differences are access for the root test harness,
    # credential-free entrypoint, and an output channel for its evidence.
    files = {UNITROOT / SOCK: (INSTALLED / 'scripts' / SOCK).read_text().replace('SocketGroup=devstack-paperclip', 'SocketGroup=root'),
             UNITROOT / TEMPLATE: (INSTALLED / 'scripts/devstack-paperclip-native-instance.service').read_text()
             .replace(f'ExecStart={EXEC} -I -S {INSTALLED}/daemon/paperclip_native_owner.py',
                      f'ExecStart={EXEC} -I -S {ROOT}/crash.py owner')
             .replace('StandardOutput=journal', 'StandardOutput=socket')}
    assert f'ExecStart={EXEC} -I -S {ROOT}/crash.py owner' in files[UNITROOT / TEMPLATE]
    assert not any(path.exists() or path.is_symlink() for path in (*files, Path(SOCKETPATH), POLICY))
    for name in (SOCK, TEMPLATE):
        assert not any((d / name).exists() or (d / name).is_symlink()
                       for d in (Path('/etc/systemd/system'), Path('/usr/lib/systemd/system')))
    created = []
    owner_unit = ''
    try:
        for path, content in files.items():
            with path.open('x') as unit:
                created.append(path)
                unit.write(content)
        subprocess.run([SYS, 'daemon-reload'], check=True, timeout=15)
        subprocess.run([SYS, 'start', SOCK], check=True, timeout=15)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(35)
            conn.connect(SOCKETPATH)
            with conn.makefile('rb', buffering=0) as frames:
                info = json.loads(frames.readline(1024))
                owner_unit, invocation = info['owner']
                assert owner_unit.startswith('devstack-paperclip-native@') and owner_unit.endswith('.service')
                exe = info['executor']
                assert exe == UNIT_PREFIX + identifier(info['sid']) + '.service'
                owner_group = CGROUP_ROOT / (OWNER_SLICE + owner_unit).lstrip('/')
                executor_group = CGROUP_ROOT / 'system.slice' / exe
                def exec_server_present():
                    for pid in (executor_group / 'cgroup.procs').read_text().split():
                        try:
                            process = Path('/proc') / pid
                            if ((process / 'exe').samefile(CODEX)
                                    and b'exec-server' in (process / 'cmdline').read_bytes().split(b'\0')):
                                return True
                        except FileNotFoundError:
                            continue
                    return False

                bounded(exec_server_present)
                verify_lifetime_owner(owner_unit, invocation, pid=info['pid'])
                # Avoid a stale numeric PID: the exact systemd owner must
                # still match after opening its kernel process handle.
                pidfd = os.pidfd_open(info['pid'])
                try:
                    verify_lifetime_owner(owner_unit, invocation, pid=info['pid'])
                    assert populated(owner_group) and populated(executor_group)
                    assert str(info['child']) in (owner_group / 'cgroup.procs').read_text().split()
                    assert read_settlement(info['run'], info['sid']) is None
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                finally:
                    os.close(pidfd)
                assert frames.read(1) == b''
        bounded(lambda: not populated(owner_group) and not populated(executor_group), 10)
        bounded(lambda: lifetime_owner_stopped(owner_unit, invocation))
        # The CLI returns a JSON result and exits 2 for an intentionally
        # fenced recovery_required session. Exit 2 alone is also a generic
        # error, so require JSON for this exact session and project.
        result = controller('status', info['sid'], expected_exit=2)
        assert (result['session_id'], result['project_id'], result['agent_id'], result['state'], result['reason']) == (
            info['sid'], fixture(), AGENT, 'recovery_required', 'cleanup-unconfirmed')
        with registry_lock():
            session = lookup(Journal(), info['sid'])
            marker = paperclip_run(session)
            assert marker['run_id'] == info['run'] and marker['deadline'] is None
            assert native_host_state(session.record, marker) == 'owner-lost'
            assert read_permit(permit_path(session.request()['project_id'], AGENT)) is None
            assert settlement_entry(info['run'], info['sid']) is None
            assert read_settlement(info['run'], info['sid']) is None
        failed = subprocess.run([EXEC, '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'),
                                 'stop-paperclip', info['sid'], info['run']],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        assert failed.returncode != 0 and read_settlement(info['run'], info['sid']) is None
        print('PASS native accepted-owner SIGKILL: EOF; owner and executor cgroups drained; same run fenced for recovery without settlement or replay')
    finally:
        if owner_unit:
            subprocess.run([SYS, 'stop', owner_unit], check=True, timeout=20)
        subprocess.run([SYS, 'stop', SOCK], check=True, timeout=20)
        for path in created:
            path.unlink()
        subprocess.run([SYS, 'daemon-reload'], check=True, timeout=15)
        if POLICY.exists():
            POLICY.unlink()


if __name__ == '__main__':
    assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
    assert Path(__file__).resolve() == ROOT / 'crash.py'
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    assert 'VERSION_ID="26.04"' in Path('/etc/os-release').read_text()
    assert len(sys.argv) == 2 and sys.argv[1] in ('check', 'owner')
    sys.path.insert(0, str(INSTALLED / 'daemon'))
    (check if sys.argv[1] == 'check' else owner)()
