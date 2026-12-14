"""Disposable Core/Runner qualification fixture with synthetic credentials only."""
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from types import SimpleNamespace


FAKE_APP = r'''#!/usr/bin/python3 -I
import json, os, sys, time
from pathlib import Path
assert sys.argv[1:] == ["app-server", "--disable", "apps"]
assert list(Path.cwd().iterdir()) == []
home = Path(os.environ["CODEX_HOME"])
assert not (home / "environments.toml").exists()
assert json.loads((home / "auth.json").read_text())["tokens"]["account_id"] == "fixture-account"
init = json.loads(sys.stdin.readline())
assert init["method"] == "initialize"
print(json.dumps({"id": init["id"], "result": {}}), flush=True)
assert json.loads(sys.stdin.readline()) == {"method": "initialized"}
req = json.loads(sys.stdin.readline())
assert req["method"] == "thread/start"
assert req["params"] == {"approvalPolicy":"never","sandbox":"read-only","ephemeral":True,
                          "model":"fixture-model","environments":[]}
mode = (home.parents[3] / 'mode').read_text()
if mode == 'timeout':
    time.sleep(60)
if mode in ('writeback-retry', 'writeback-exhausted'):
    auth_file = home / 'auth.json'
    auth = json.loads(auth_file.read_text())
    auth['last_refresh'] = '2021-01-01T00:00:00Z'
    auth['tokens']['refresh_token'] = 'fixture-rotated'
    auth_file.write_text(json.dumps(auth))
thread_id = "00000000-0000-4000-8000-000000000001"
reply = {"model": "fixture-other-model" if mode == 'failed-model' else "fixture-model", "approvalPolicy": "never",
         "sandbox": {"type": "readOnly", "networkAccess": False},
         "thread": {"id": thread_id, "projectId": None, "ephemeral": True, "turns": []}}
print(json.dumps({"id": req["id"], "result": reply}), flush=True)
assert sys.stdin.read() == ""
if mode == "shutdown-frame":
    print(json.dumps({"method": "mcpServer/startupStatus/updated", "params": {
        "threadId": thread_id, "name": "codex_apps", "status": "cancelled",
        "error": None, "failureReason": None}}), flush=True)
'''


def main():
    scratch, runner, company, agent, mode, evidence = sys.argv[1:]
    scratch = Path(scratch).resolve(strict=True)
    runner = Path(runner).resolve(strict=True)
    if not os.getuid() or scratch.stat().st_mode & 0o077:
        raise ValueError('Fixture needs an unprivileged private directory')
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'daemon'))
    import paperclip_native_owner as owner
    import project_isolation_preflight as isolation
    owner.RUNTIME = scratch / 'runtime'
    owner.RUNTIME.mkdir(mode=0o700, exist_ok=mode == 'requalify')
    # The synthetic App Server sees this fixture-only control alongside its
    # isolated per-attempt directory. Production gets no mode parameter.
    (scratch / 'mode').write_text(mode)
    owner.native.CODEX = scratch / 'fake-app'
    if mode != 'requalify':
        owner.native.CODEX.write_text(FAKE_APP)
        owner.native.CODEX.chmod(0o500)
    owner.native.CODEX_DIGEST = hashlib.sha256(owner.native.CODEX.read_bytes()).hexdigest()
    settings = {'runner_user': 'runner', 'core_user': 'core', 'runner': str(runner), 'version': 'fixture',
                'digest': 'sha256:' + hashlib.sha256(runner.read_bytes()).hexdigest()}
    owner.load_settings = lambda: settings
    owner.load_policy = lambda: {'company_id': company, 'agent_id': agent}
    owner.expected_core = lambda *_: None  # Disconnected synthetic socket peer.
    owner.verify_local_profile = lambda: None
    owner.pwd = SimpleNamespace(getpwnam=lambda name: SimpleNamespace(
        pw_uid=os.getuid() if name == 'runner' else 0, pw_gid=os.getgid()))
    owner.protected_parents = isolation.protected_parents = lambda path: path.resolve(strict=True)
    owner.protected_control = isolation.protected_control = lambda path, **_: path.stat()
    def private_file(path, maximum):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not stat.S_ISREG(info.st_mode) or info.st_size > maximum):
            os.close(fd)
            raise ValueError('Unprotected fixture journal')
        return fd
    owner.private_file = private_file
    if mode == 'timeout':
        import time
        deadline = owner.qualification_deadline
        owner.qualification_deadline = lambda admission: min(deadline(admission), time.monotonic() + 0.6)

    children = []
    probes = []
    attempts = 0
    popen = subprocess.Popen
    refuse_first_spawn = mode in ('spawn-refused', 'spawn-eagain')

    def spawn(*args, **kwargs):
        nonlocal refuse_first_spawn, attempts
        # The real systemd owner drops credentials. This fixture already runs
        # unprivileged and cannot call setgroups(2).
        for key in ('user', 'group', 'extra_groups'):
            kwargs.pop(key, None)
        # The preflight precedes staging and is not the qualification
        # launch. Exercise the real binary and target failures at exec.
        if args[0] == [str(runner), 'reap-lineage', '--capabilities']:
            if 'CODEX_HOME' in kwargs['env'] or (kwargs['cwd'] / 'codex' / 'auth.json').exists():
                raise ValueError('Runner probe after credential staging')
            probe = popen(*args, **kwargs)
            probes.append(probe)
            return probe
        if args[0][1] == '--projectless-qualification':
            attempts += 1
            if len(probes) != attempts or probes[-1].poll() != 0:
                raise ValueError('Missing successful preflight')
        if refuse_first_spawn:
            if args[0][1] != '--projectless-qualification':
                raise ValueError('Expected qualification launch')
            refuse_first_spawn = False
            if mode == 'spawn-eagain':
                raise BlockingIOError(errno.EAGAIN, 'Synthetic fork unavailable')
            # Exercise a real synchronous exec refusal from Popen.
            return popen([str(scratch / 'absent-runner'), *args[0][1:]], **kwargs)
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    denied_post_drain = False

    def processes_drained():
        nonlocal denied_post_drain
        if any(child.poll() is None for child in children + probes):
            raise ValueError('Fixture Runner is still alive')
        if mode == 'post-drain-unconfirmed' and not denied_post_drain:
            record = owner.load_qualification_record()
            if record and record['state'] == 'drain_pending':
                denied_post_drain = True
                raise PermissionError(errno.EACCES, 'Synthetic first post-Runner cgroup check denied')
        if evidence == 'kernel-cgroup':
            path = Path('/proc/self/cgroup').read_text(encoding='ascii').strip()
            if not path.startswith('0::/') or 'pc01-qual-test-' not in Path(path[4:]).name:
                raise ValueError('Missing disposable cgroup')
            owner.assert_cgroup_members(Path('/sys/fs/cgroup') / path[4:], str(os.getpid()))

    subprocess.Popen = spawn
    owner.assert_qualification_cgroup_idle = processes_drained
    if mode == 'cleanup-unconfirmed':
        settle = owner.qualification_settlement
        first_settle = True

        def refuse_once(settings, params):
            nonlocal first_settle
            if params['kind'] == 'settle' and first_settle:
                first_settle = False
                if evidence != 'kernel-cgroup':
                    raise ValueError('Synthetic missing cgroup proof')
                with popen(['/usr/bin/sleep', '5']) as lingering:
                    try:
                        return settle(settings, params)
                    finally:
                        lingering.terminate()
            return settle(settings, params)

        owner.qualification_settlement = refuse_once
    with socket.socket(socket.AF_UNIX) as server:
        if mode == 'requalify':
            (scratch / 'owner.sock').unlink()
        server.bind(str(scratch / 'owner.sock'))
        server.listen(1)
        print('ready', flush=True)
        connections = 2 if mode in ('lost-stopped', 'lost-stopped-revoked', 'lost-settle', 'post-drain-unconfirmed') else 1
        for _ in range(connections):
            peer, _ = server.accept()
            with peer:
                owner.serve(peer, settings)
    processes_drained()
    refused = mode in ('spawn-refused', 'spawn-eagain')
    if refuse_first_spawn or len(probes) != attempts or len(children) != 2 * (attempts - int(refused)):
        raise RuntimeError('Expected one successful capability probe per qualification attempt')
    resources = sum(path.name != owner.QUALIFICATION_RECORD for path in owner.RUNTIME.iterdir())
    if resources:
        raise RuntimeError('Fixture owner did not preserve the expected settlement state')
    expected_failures = {
        'current': None,
        'requalify': None,
        'failed-model': {'phase': 'thread_start', 'appServerShutdown': 'confirmed'},
        'shutdown-frame': {'phase': 'shutdown', 'appServerShutdown': 'unconfirmed',
                           'detail': 'notification_mcp_startup'},
    }
    if mode in expected_failures:
        record = owner.load_qualification_record()
        if (record['state'] != 'settled' or record['failure'] != expected_failures[mode]
                or (record['receipt'] is None) != (mode not in ('current', 'requalify'))):
            raise RuntimeError('Fixture owner did not retain the expected qualification outcome')
    print(json.dumps({'processes': len(children), 'resources': resources}), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    main()
