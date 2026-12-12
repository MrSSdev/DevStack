"""Credential-free installed PC-01 native PHP regression; disposable CI only."""
import hashlib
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
    from project_executor_sessions import (
        Journal, PendingNativeStart, SESSION_STATE, identifier, lookup, paperclip_run, permit_path,
        read_permit, registry_lock
    )

    fixture = pilot.json_object(pilot.protected_bytes(ROOT / 'installed.json', 4096))
    assert pilot.json_object((INSTALLED / 'core-release.json').read_bytes())['revision'] == fixture['revision']
    project = identifier(fixture['project'])
    developer = pwd.getpwuid(fixture['developer_uid'])
    checkout = Path(developer.pw_dir) / 'projects' / SLUG
    assert not checkout.is_symlink() and (checkout / 'artisan').is_file()
    assert next(Path('/workspace').iterdir(), None) is None

    assert len(sys.argv) == 2 and sys.argv[1] in {'setup', 'run-1', 'run-2', 'cleanup'}
    phase = sys.argv[1]
    grant_file = ROOT / 'grant.json'
    first_file = ROOT / 'first-settlement.json'

    def controller(*args):
        return json.loads(subprocess.check_output(
            ['/usr/bin/python3', '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'), *args],
            timeout=25))

    def store(path, value):
        with path.open('x') as file:
            os.fchmod(file.fileno(), 0o600)
            json.dump(value, file)

    def read(path):
        return pilot.json_object(pilot.protected_bytes(path, 8192))

    permit = permit_path(project, pilot.AGENT)
    def permit_digest():
        # The real systemd launcher republishes the permit with the current
        # invocation. Compare exactly the authorization fields permitted()
        # checks, not the execution bookkeeping in the whole file.
        entry = read_permit(permit)
        assert entry is not None, 'The fixture grant disappeared'
        keys = ('request', 'nonce', 'identity', 'binding', 'paperclip_binding')
        grant_identity = {key: entry.get(key) for key in keys}
        return hashlib.sha256(json.dumps(grant_identity, sort_keys=True).encode()).hexdigest()

    if phase == 'setup':
        assert not grant_file.exists() and not permit.exists()
        scope = {name: str(uuid4()) for name in ('companyId', 'environmentId', 'agentId', 'projectId')}
        policy = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': scope['companyId'],
                  'agent_id': scope['agentId'], 'projects': {scope['projectId']: project}, 'late_write_issue_ids': []}
        store(POLICY, policy)
        try:
            granted = controller('grant', 'developer', project, uuid4().hex, pilot.AGENT, '--services', '')
            with registry_lock():
                revision = read_cap(project)['revision']
            cap = controller('set-paperclip-project-cap', project, revision, 'developer')
            store(grant_file, {**scope, 'sid': granted['session_id'], 'generation': granted['generation'],
                               'permitHash': permit_digest(), 'capRevision': cap['cap']['revision']})
        except Exception:
            controller('grant', 'none', project, pilot.AGENT)
            POLICY.unlink()
            raise
        print(json.dumps(scope), flush=True)
        return
    if phase == 'cleanup':
        assert grant_file.is_file()
        controller('grant', 'none', project, pilot.AGENT)
        assert not permit.exists()
        POLICY.unlink()
        return

    grant = read(grant_file)
    sid = grant['sid']
    assert permit_digest() == grant['permitHash']
    index = int(phase[-1])
    previous = read(first_file) if index == 2 else None
    if index == 1:
        assert not first_file.exists()

    def run_turn(index, previous=None):
        requested = pilot.json_object(sys.stdin.buffer.readline(16_385))
        assert set(requested) == {'identity', 'ticket', 'connectUrl', 'runnerVersion', 'originPort', 'leaseExpiresAt', 'issueId'}
        # Preserve the already acquired fixture lease, including time spent preparing.
        expiry = requested['leaseExpiresAt']
        assert type(expiry) is int
        boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        remaining_ns = expiry * 1_000_000 - time.time_ns()
        assert 0 < remaining_ns <= 60 * 10**9
        lease_deadline_ns = boot_ns + remaining_ns
        identity = requested['identity']
        issue = pilot.uuid(requested['issueId'])
        task = pilot.NativeTaskAssignment(grant['companyId'], grant['environmentId'], identity['environmentLeaseId'],
                                          identity['normalizedSessionId'], identity['runId'], issue,
                                          grant['agentId'], grant['projectId'], read_only=False)
        if previous is not None:
            assert previous['run_id'] != task.run_id and previous['lease_id'] != task.lease_id
            assert previous['environment_session_id'] != task.task_id
            assert previous['issue_id'] != task.issue_id
        generation = str(uuid4())
        port = requested['originPort']
        assert type(port) is int and 1024 < port < 65536
        account = pwd.getpwnam('devstack-native-php-ci')
        home = ROOT / f'private-{index}'
        host = native.RunnerHost(ROOT / 'paperclip-runnerd', fixture['digest'], account.pw_uid, account.pw_gid,
                                 home, home / 'codex', home / 'runner')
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

        with registry_lock():
            _, authorized, revision = PendingNativeStart.project_grant(task)
            assert authorized.session_id == sid and revision == grant['capRevision']
            prepared_grant = PendingNativeStart.grant_identity(authorized, revision)
        reservation = PendingNativeStart(task, generation, deadline=time.monotonic() + 15,
                                         lease_deadline_ns=lease_deadline_ns, prepared_grant=prepared_grant)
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
                if previous is not None:
                    # Historical Stop must not drain the currently live run.
                    assert controller('stop-paperclip', sid, previous['run_id']) == previous['receipt']
                    with registry_lock():
                        assert paperclip_run(lookup(Journal(), sid)) == marker
                print(json.dumps({'kind': 'runner', 'runId': task.run_id}), flush=True)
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
        assert receipt['session_id'] == sid and receipt['generation'] == grant['generation']
        assert permit_digest() == grant['permitHash']
        if previous is None:
            store(first_file, {'run_id': task.run_id, 'receipt': receipt, 'lease_id': task.lease_id,
                               'environment_session_id': task.task_id, 'issue_id': task.issue_id})
        else:
            assert controller('stop-paperclip', sid, previous['run_id']) == previous['receipt']
        print(json.dumps({'kind': 'settled', 'runId': task.run_id}), flush=True)

    run_turn(index, previous=previous)


if __name__ == '__main__':
    main()
