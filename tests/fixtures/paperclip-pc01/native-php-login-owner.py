"""Credential-free installed PC-01 native PHP regression; disposable CI only."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from threading import Event
from unittest.mock import patch
from uuid import uuid4

ROOT = Path('/run/devstack-native-php-ci')
INSTALLED = Path('/opt/devstack')
POLICY = Path('/etc/devstack/paperclip-pc01.json')
SLUG = 'executor-accept-paperclip-a'


def main():
    assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
    assert Path(__file__).resolve() == ROOT / 'owner.py'
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    assert 'VERSION_ID="26.04"' in Path('/etc/os-release').read_text()
    sys.path.insert(0, str(INSTALLED / 'daemon'))
    import paperclip_pc01 as pilot
    import paperclip_native_exec as native
    from paperclip_project_cap import read as read_cap
    from project_executor_sessions import Journal, PendingNativeStart, SESSION_STATE, identifier, lookup, paperclip_run, registry_lock

    fixture = pilot.json_object(pilot.protected_bytes(ROOT / 'installed.json', 4096))
    assert pilot.json_object((INSTALLED / 'core-release.json').read_bytes())['revision'] == fixture['revision']
    project = identifier(fixture['project'])
    developer = pwd.getpwuid(fixture['developer_uid'])
    checkout = Path(developer.pw_dir) / 'projects' / SLUG
    assert not checkout.is_symlink() and (checkout / 'artisan').is_file()
    assert next(Path('/workspace').iterdir(), None) is None

    requested = pilot.json_object(sys.stdin.buffer.readline(16_385))
    assert set(requested) == {'identity', 'ticket', 'connectUrl', 'runnerVersion', 'originPort', 'leaseExpiresAt'}
    # Preserve the already acquired fixture lease, including time spent preparing.
    expiry = requested['leaseExpiresAt']
    assert type(expiry) is int
    boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    remaining_ns = expiry * 1_000_000 - time.time_ns()
    assert 120 * 10**9 < remaining_ns <= 240 * 10**9
    lease_deadline_ns = boot_ns + remaining_ns
    identity = requested['identity']
    task = pilot.NativeTaskAssignment(str(uuid4()), str(uuid4()), identity['environmentLeaseId'],
                                      'installed-native-php', identity['runId'], str(uuid4()),
                                      str(uuid4()), str(uuid4()), read_only=False)
    generation = str(uuid4())
    port = requested['originPort']
    assert type(port) is int and 1024 < port < 65536
    account = pwd.getpwnam('devstack-native-php-ci')
    host = native.RunnerHost(ROOT / 'paperclip-runnerd', fixture['digest'], account.pw_uid, account.pw_gid,
                      ROOT / 'private', ROOT / 'private/codex', ROOT / 'private/runner')
    assert not (host.codex_home / 'auth.json').exists()
    config = ('model_provider = "native-ci"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n'
              'check_for_update_on_startup = false\nallow_login_shell = true\nproject_doc_max_bytes = 0\n'
              '[model_providers.native-ci]\nname = "Local deterministic CI"\n'
              f'base_url = "http://127.0.0.1:{port}/v1"\n'
              'wire_api = "responses"\nrequires_openai_auth = false\n'
              '[analytics]\nenabled = false\n'
              '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n')
    with (host.codex_home / 'config.toml').open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        os.fchown(file.fileno(), account.pw_uid, account.pw_gid)
        file.write(config)

    def controller(*args):
        return json.loads(subprocess.check_output(
            ['/usr/bin/python3', '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'), *args],
            timeout=25))

    policy = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': task.company_id,
              'agent_id': task.agent_id, 'projects': {task.project_id: project}, 'late_write_issue_ids': []}
    with POLICY.open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(policy, file)
    try:
        granted = controller('grant', 'developer', project, uuid4().hex, pilot.AGENT, '--services', '')
        sid = granted['session_id']
        with registry_lock():
            revision = read_cap(project)['revision']
        controller('set-paperclip-project-cap', project, revision, 'developer')
        reservation = PendingNativeStart(task, generation, deadline=time.monotonic() + 15,
                                         lease_deadline_ns=lease_deadline_ns)
        count = 0

        def synthetic_start(current, *, deadline):
            nonlocal count
            count += 1
            return count == 1 and current == generation and time.monotonic() < deadline

        # One synthetic value reaches the trusted App Server via the existing
        # bounded configured-environment projection. Never record or log other
        # values. This fixture does not change the executor's launch policy.
        sentinel = 'DEVSTACK_TEST_UNRELATED'
        sentinel_value = 'devstack-native-php-fixture'
        witnessed = Event()
        spawn = native.spawn_runner
        runner_pid = None

        def spawn_fixture(argv, cwd, environment, runner_account):
            nonlocal runner_pid
            # Use the real stock Runner with remaining budget beyond the old
            # ceiling, but stop it immediately after the normal smoke.
            assert 120_000 < int(argv[argv.index('--max-runtime-ms') + 1]) <= 240_000
            assert 'PAPERCLIP_CONFIGURED_ENV_KEYS' not in environment and sentinel not in environment
            child = spawn(argv, cwd, {**environment, sentinel: sentinel_value,
                                    'PAPERCLIP_CONFIGURED_ENV_KEYS': json.dumps([sentinel])}, runner_account)
            runner_pid = child.pid
            return child

        def confirm_app_environment():
            assert runner_pid is not None
            # The launcher has verified the connected relay is an exact stock
            # App Server child before invoking this observation.
            pids = set()
            for children in Path(f'/proc/{runner_pid}/task').glob('*/children'):
                try:
                    pids.update(children.read_text().split())
                except FileNotFoundError:
                    pass
            for pid in pids:
                try:
                    app = Path('/proc') / pid
                    if (os.path.samefile(app / 'exe', native.CODEX)
                            and b'app-server' in (app / 'cmdline').read_bytes().split(b'\0')
                            and native.process_parent(pid) == runner_pid):
                        if f'{sentinel}={sentinel_value}'.encode() in (app / 'environ').read_bytes().split(b'\0'):
                            witnessed.set()
                except FileNotFoundError:
                    pass

        # No managed auth: the existing synthetic transport only accepts the
        # exact loopback PRP connect route.
        with patch.object(native, 'spawn_runner', spawn_fixture):
            with native.launch_runner(reservation, synthetic_start, host, ticket=requested['ticket'],
                                      connect_url=requested['connectUrl'], identity=identity,
                                      version=requested['runnerVersion'], observe_handoff=confirm_app_environment) as runner:
                with registry_lock():
                    session = lookup(Journal(), sid)
                    marker = paperclip_run(session)
                    assert marker is not None and marker['run_id'] == task.run_id
                    assert marker['deadline'] == lease_deadline_ns
                    cgroup = Path('/sys/fs/cgroup' + session.cgroup)
                print(json.dumps({'kind': 'runner', 'pid': runner.pid}), flush=True)
                assert sys.stdin.buffer.readline(16) in (b'stop\n', b'')
                assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()

        # The production launcher reaps its exact App Server and fences the
        # executor first. Only then may the owner acknowledge settlement.
        receipt = reservation.stop()
        assert (receipt['run_id'], receipt['settlement'], receipt['outcome']) == (task.run_id, 'confirmed', 'stopped')
        assert not cgroup.exists()
        assert not (SESSION_STATE / ('session-' + sid) / 'paperclip-lease.sock').exists()
        with registry_lock():
            assert paperclip_run(lookup(Journal(), sid)) is None
        assert runner.poll() is not None and count == 1
        assert witnessed.is_set(), 'synthetic input was not confirmed in the stock App Server'
        assert not (host.codex_home / 'auth.json').exists()
        print(json.dumps({'kind': 'settled'}), flush=True)
    finally:
        try:
            controller('grant', 'none', project, pilot.AGENT)
        finally:
            POLICY.unlink()


if __name__ == '__main__':
    main()
