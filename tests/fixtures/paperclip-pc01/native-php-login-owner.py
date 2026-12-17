"""Credential-free installed PC-01 native PHP regression; disposable CI only."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import select
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from threading import Event
from unittest.mock import patch
from uuid import uuid4

ROOT = Path('/run/devstack-native-php-ci')
INSTALLED = Path('/opt/devstack')
POLICY = Path('/etc/devstack/paperclip-pc01.json')
SEQUENCE = ROOT / 'mapped' / 'sequence.json'


def write_policy(path, policy):
    with path.open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(policy, file)


def main():
    assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
    assert Path(__file__).resolve() == ROOT / 'owner.py'
    assert len(sys.argv) == 2 and sys.argv[1] in ('fixture', 'mariadb', 'mapped', 'mapped-next', 'cleanup-mapped', 'runner-kill', 'runner-wedge')
    scenario = sys.argv[1]
    kind = scenario if scenario in ('fixture', 'mariadb') else 'mapped'
    case_root = ROOT / scenario
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    assert 'VERSION_ID="26.04"' in Path('/etc/os-release').read_text()
    sys.path.insert(0, str(INSTALLED / 'daemon'))
    import paperclip_pc01 as pilot
    import paperclip_native_exec as native
    from paperclip_project_cap import project_binding, read as read_cap
    from project_executor_sessions import (
        Journal, PendingNativeStart, SESSION_STATE, SessionError, encoded, identifier, lookup,
        native_lease_path, paperclip_run, permit_path, read_permit, registry_lock,
    )
    from project_pilot import registered

    fixture = pilot.json_object(pilot.protected_bytes(ROOT / kind / 'installed.json', 4096))
    assert pilot.json_object((INSTALLED / 'core-release.json').read_bytes())['revision'] == fixture['revision']
    project = identifier(fixture['project'])
    developer = pwd.getpwuid(fixture['developer_uid'])
    slug = fixture['slug']
    assert (slug in pilot.CHECKOUTS) == (kind == 'fixture')
    with registry_lock():
        spec, registered_id, registry_owner = registered(None, project_id=project)
        assert spec['isolated'] and spec['slug'] == slug and registered_id == project and registry_owner == developer
    checkout = Path(developer.pw_dir) / 'projects' / slug
    assert not checkout.is_symlink() and (checkout / 'artisan').is_file()
    assert next(Path('/workspace').iterdir(), None) is None

    def controller(*args):
        return json.loads(subprocess.check_output(
            ['/usr/bin/python3', '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'), *args],
            timeout=25))

    def remove_fixture_grant():
        controller('grant', 'none', project, pilot.AGENT)
        assert read_permit(permit_path(project, pilot.AGENT)) is None
        with registry_lock():
            revision = read_cap(project)['revision']
        revoked = controller('set-paperclip-project-cap', project, revision, 'none')
        assert revoked['cap']['profile'] == 'none' and revoked['drain'] == 'confirmed'
        POLICY.unlink()
        if scenario in ('mapped', 'mapped-next', 'cleanup-mapped'):
            SEQUENCE.unlink(missing_ok=True)

    def saved_sequence():
        return pilot.json_object(pilot.protected_bytes(SEQUENCE, 8192))

    # The outer disposable hosted fixture may clean up if the test controller
    # fails after the first successful turn, before its successor can start.
    if scenario == 'cleanup-mapped':
        saved = saved_sequence()
        current = pilot.json_object(pilot.protected_bytes(POLICY, 4096))
        assert saved['project_id'] == project
        assert (current['company_id'], current['native_environment_id']) == (saved['company_id'], saved['environment_id'])
        assert list(current['projects'].values()) == [project]
        remove_fixture_grant()
        return

    requested = pilot.json_object(sys.stdin.buffer.readline(16_385))
    assert set(requested) == {'identity', 'ticket', 'connectUrl', 'runnerVersion', 'originPort', 'leaseExpiresAt', 'scope'}
    # Preserve the already acquired fixture lease, including time spent preparing.
    expiry = requested['leaseExpiresAt']
    lifetime_owner = None
    watchdog = None
    if kind != 'fixture':
        from paperclip_native_lifetime import Watchdog, require_lifetime_owner
        assert expiry is None
        lifetime_owner = require_lifetime_owner()
        watchdog = Watchdog.from_environment(required=True)
        watchdog.heartbeat()
        lease_deadline_ns = None
    else:
        assert type(expiry) is int
        boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        remaining_ns = expiry * 1_000_000 - time.time_ns()
        assert 120 * 10**9 < remaining_ns <= 240 * 10**9
        lease_deadline_ns = boot_ns + remaining_ns
    identity = requested['identity']
    scope = requested['scope']
    assert set(scope) == {'companyId', 'environmentId', 'issueId', 'runId', 'agentId', 'projectId'}
    assert scope['runId'] == identity['runId']
    task = pilot.NativeTaskAssignment(pilot.uuid(scope['companyId']), pilot.uuid(scope['environmentId']),
                                      identity['environmentLeaseId'], pilot.uuid(identity['normalizedSessionId']), scope['runId'],
                                      pilot.uuid(scope['issueId']), pilot.uuid(scope['agentId']),
                                      pilot.uuid(scope['projectId']), read_only=False)
    generation = str(uuid4())
    port = requested['originPort']
    assert type(port) is int and 1024 < port < 65536
    wedge = scenario == 'runner-wedge'
    assert (requested['connectUrl'] is None) == wedge
    # Keep launch_runner's synthetic-only contract. In the wedge case replace
    # its unused fixture dial arguments below with the existing private listener.
    connect_url = (f'ws://127.0.0.1:{port}/durableRecovery/connect' if wedge else requested['connectUrl'])
    account = pwd.getpwnam('devstack-native-php-ci')
    home = case_root / 'private'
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
    config += 'view_image = ' + ('true' if scenario == 'mariadb' else 'false') + '\n'
    with (host.codex_home / 'config.toml').open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        os.fchown(file.fileno(), account.pw_uid, account.pw_gid)
        file.write(config)

    policy = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': task.company_id,
              'agent_id': task.agent_id, 'projects': {task.project_id: project}, 'late_write_issue_ids': []}
    if scenario in ('mapped', 'mapped-next'):
        del policy['agent_id']
        policy['native_environment_id'] = task.environment_id
    previous = None
    permit_file = permit_path(project, pilot.AGENT)

    def grant_authority_digest():
        permit = read_permit(permit_file)
        assert permit is not None, 'The fixture grant disappeared'
        # Match the controller's permitted() contract. A launch republishes
        # its transient state and systemd invocation without changing authority.
        fields = ('request', 'nonce', 'identity', 'binding', 'paperclip_binding')
        authority = {'cap_revision': read_cap(project)['revision'],
                     'permit': {key: permit[key] for key in fields}}
        return sha256(encoded(authority)).hexdigest()

    if scenario == 'mapped-next':
        previous = saved_sequence()
        assert (previous['project_id'], previous['company_id'], previous['environment_id']) == (
            project, task.company_id, task.environment_id)
        assert previous['agent_id'] != task.agent_id
        assert pilot.json_object(pilot.protected_bytes(POLICY, 4096)) == policy
        assert all(previous[key] != value for key, value in {
            'run_id': task.run_id, 'task_id': task.task_id, 'lease_id': task.lease_id,
            'issue_id': task.issue_id, 'runner_id': identity['runnerInstanceId'],
        }.items())
    else:
        write_policy(POLICY, policy)

    keep_grant = False
    try:
        if scenario == 'mariadb':
            assert spec.get('isolated_database') is True
            with registry_lock():
                revision = read_cap(project)['revision']
            cap_revision = controller('set-paperclip-project-cap', project, revision, 'developer',
                                      '--services', 'dependencies,browser,private_mail,mariadb')['cap']['revision']
            sid = controller('grant', 'developer', project, uuid4().hex, pilot.AGENT,
                             '--services', 'dependencies,browser,private_mail,mariadb')['session_id']
        elif previous is None:
            granted = controller('grant', 'developer', project, uuid4().hex, pilot.AGENT, '--services', '')
            sid = granted['session_id']
            with registry_lock():
                revision = read_cap(project)['revision']
            cap_revision = controller('set-paperclip-project-cap', project, revision, 'developer')['cap']['revision']
        else:
            sid, cap_revision = previous['session_id'], previous['cap_revision']
        with registry_lock():
            bound = project_binding(project, pilot.load_policy())
            cap = read_cap(project)
            permit = read_permit(permit_path(project, pilot.AGENT))
            assert bound and cap['binding'] == bound and cap['profile'] == 'developer'
            assert cap['revision'] == cap_revision
            if scenario == 'mariadb':
                assert cap['services'] == permit['binding']['services'] == ['dependencies', 'browser', 'private_mail', 'mariadb']
                identifier(permit['binding']['database_owner'])
            assert permit['paperclip_binding'] == bound and permit['binding']['path'] == str(checkout)
            assert (permit['request']['project_id'], permit['request']['session_id']) == (project, sid)
            expected_authority = grant_authority_digest()
            grant_generation = permit['request']['generation']
            if previous is not None:
                assert expected_authority == previous['grant_authority']
                assert grant_generation == previous['generation']
        reservation = PendingNativeStart(task, generation, deadline=time.monotonic() + 15,
                                         lease_deadline_ns=lease_deadline_ns, lifetime_owner=lifetime_owner)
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
            runtime_ms = int(argv[argv.index('--max-runtime-ms') + 1])
            assert (runtime_ms == 0 if kind != 'fixture' else 120_000 < runtime_ms <= 240_000)
            assert 'PAPERCLIP_CONFIGURED_ENV_KEYS' not in environment and sentinel not in environment
            if wedge:
                native.require_local_prp_name()
                switch = argv.index('--connect-url')
                assert argv[switch + 1] == connect_url
                argv = [*argv[:switch], '--listen-address', '127.0.0.1', '--listen-port', str(native.PRIVATE_PRP_PORT),
                        '--listen-path', native.private_prp_path(task.run_id), *argv[switch + 2:]]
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
        def wait_command():
            until = time.monotonic() + 65
            while watchdog is not None and not select.select([sys.stdin], [], [], watchdog.poll_seconds)[0]:
                assert time.monotonic() < until, 'No disposition from fixture controller'
                watchdog.heartbeat()
            return sys.stdin.buffer.readline(24)

        with patch.object(native, 'spawn_runner', spawn_fixture):
            with native.launch_runner(reservation, synthetic_start, host, ticket=requested['ticket'],
                                      connect_url=connect_url, identity=identity,
                                      version=requested['runnerVersion'], observe_handoff=confirm_app_environment) as runner:
                with registry_lock():
                    session = lookup(Journal(), sid)
                    marker = paperclip_run(session)
                    assert marker is not None and marker['run_id'] == task.run_id
                    assert marker['deadline'] == lease_deadline_ns
                    cgroup = Path('/sys/fs/cgroup' + session.cgroup)
                    lease_path = native_lease_path(marker)
                    if lifetime_owner is not None:
                        owner_unit, invocation = lifetime_owner
                        assert (marker['native_owner_unit'], marker['native_owner_invocation']) == lifetime_owner
                        output = subprocess.check_output(['/usr/bin/systemctl', 'show', session.unit,
                            '--property=BindsTo,After,RuntimeMaxUSec'], text=True, timeout=3)
                        properties = dict(line.split('=', 1) for line in output.splitlines())
                        assert properties['RuntimeMaxUSec'] == 'infinity'
                        assert owner_unit in properties['BindsTo'].split() and owner_unit in properties['After'].split()
                print(json.dumps({'kind': 'runner', 'pid': runner.pid, 'runId': task.run_id}), flush=True)
                if wedge:
                    until = time.monotonic() + 6
                    while not native.owns_prp_listener(runner):
                        assert runner.poll() is None and time.monotonic() < until
                        time.sleep(0.025)
                    print(json.dumps({'kind': 'ingress-ready'}), flush=True)
                command = wait_command()
                assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
                if previous is not None and command == b'check-stale\n':
                    # The second real tool already ran. A historical Stop must
                    # return its own receipt without retiring this Runner or lease.
                    assert witnessed.is_set() and runner.poll() is None and lease_path.is_socket()
                    assert controller('stop-paperclip', sid, previous['run_id']) == previous['receipt']
                    with registry_lock():
                        assert paperclip_run(lookup(Journal(), sid)) == marker
                        assert grant_authority_digest() == expected_authority
                    assert runner.poll() is None and lease_path.is_socket()
                    assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
                    assert pilot.read_settlement(task.run_id, sid) is None
                    print(json.dumps({'kind': 'stale-stop-observed', 'runId': task.run_id}), flush=True)
                    command = wait_command()
                if scenario == 'mariadb':
                    from paperclip_admin import mail_capture_live
                    assert command == b'withdraw-mail\n' and runner.poll() is None
                    assert mail_capture_live(session, time.monotonic() + 2, native=True)
                    # Read only aggregate counters for this disposable task.
                    browser_group = cgroup.parent / ('devstack-browser-' + sid + '.service')
                    for role, group in (('executor', cgroup), ('browser', browser_group)):
                        peak = int((group / 'memory.peak').read_text())
                        cpu = dict(line.split() for line in (group / 'cpu.stat').read_text().splitlines())
                        usage = int(cpu['usage_usec'])
                        processes = len((group / 'cgroup.procs').read_text().splitlines())
                        tasks = int((group / 'pids.current').read_text())
                        assert min(peak, usage, processes, tasks) > 0
                        task_peak = group / 'pids.peak'
                        high = int(task_peak.read_text()) if task_peak.exists() else 'unavailable'
                        print(f'Native {role} peak_bytes={peak} cpu_usec={usage} processes_now={processes} '
                              f'tasks_now={tasks} peak_tasks={high}', file=sys.stderr, flush=True)
                    # Remove just mail while the stock turn still awaits its model.
                    # The owner cannot confirm drain until it leaves launch_runner.
                    withdrawal = ('set-paperclip-project-cap', project, cap_revision, 'developer',
                                  '--services', 'dependencies,browser,mariadb')
                    first = subprocess.run(['/usr/bin/python3', '-I', '-S',
                                            str(INSTALLED / 'daemon/project_executor_sessions.py'), *withdrawal],
                                           capture_output=True, timeout=25)
                    assert first.returncode == 2 and not first.stdout
                    assert first.stderr.strip() == b'DevStack executor: Native Runner host drain is unconfirmed'
                    assert reservation.native_stop_requested() and read_permit(permit_file) is None
                    assert not lease_path.exists() and pilot.read_settlement(task.run_id, sid) is None
                elif scenario in ('runner-kill', 'runner-wedge'):
                    assert command == scenario.encode('ascii') + b'\n'
                    assert runner.poll() is None and witnessed.is_set()
                    fault = signal.SIGKILL if scenario == 'runner-kill' else signal.SIGSTOP
                    pidfd = os.pidfd_open(runner.pid)
                    try:
                        process = Path('/proc') / str(runner.pid)
                        assert (process / 'exe').samefile(host.binary)
                        assert (process / 'cgroup').read_bytes() == Path('/proc/self/cgroup').read_bytes()
                        signal.pidfd_send_signal(pidfd, fault)
                        if fault == signal.SIGSTOP:
                            until = time.monotonic() + 2
                            while not any(row.startswith('State:\tT') for row in (process / 'status').read_text().splitlines()):
                                assert time.monotonic() < until
                                time.sleep(0.01)
                    finally:
                        os.close(pidfd)
                    print(json.dumps({'kind': 'runner-fault-observed', 'fault': scenario}), flush=True)
                    if wedge:
                        # SIGSTOP is just the fault injection. Keep the scope,
                        # process and executor alive until the controller's
                        # authenticated ingress reports failure and retires it.
                        assert wait_command() == b'ingress-failed\n'
                        assert runner.poll() is None
                        assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
                else:
                    assert command in (b'stop\n', b'')

        # The production launcher reaps its exact App Server and fences the
        # executor first. Only then may the owner acknowledge settlement.
        receipt = reservation.stop()
        expected = 'revoked' if scenario == 'mariadb' else 'stopped'
        assert (receipt['run_id'], receipt['settlement'], receipt['outcome']) == (task.run_id, 'confirmed', expected)
        assert not cgroup.exists() and not lease_path.exists()
        assert (receipt['session_id'], receipt['generation']) == (sid, grant_generation)
        assert not (SESSION_STATE / ('session-' + sid) / 'paperclip-lease.sock').exists()
        with registry_lock():
            assert paperclip_run(lookup(Journal(), sid)) is None
        assert runner.poll() is not None and count == 1
        assert witnessed.is_set(), 'synthetic input was not confirmed in the stock App Server'
        assert not (host.codex_home / 'auth.json').exists()
        if scenario == 'mariadb':
            assert not (cgroup.parent / ('devstack-browser-' + sid + '.service')).exists()
            assert not (Path('/run') / session.runtime_directory / 'browser-channel').exists()
            result = controller(*withdrawal)
            assert result['drain'] == 'confirmed' and result['cap']['services'] == ['dependencies', 'browser', 'mariadb']
            assert not mail_capture_live(session, time.monotonic() + 2, native=True)
            result = controller('set-paperclip-project-cap', project, result['cap']['revision'], 'developer',
                                '--services', 'mariadb')
            assert result['drain'] == 'confirmed' and result['cap']['services'] == ['mariadb']
            assert read_permit(permit_file) is None
            result = controller('set-paperclip-project-cap', project, result['cap']['revision'], 'developer', '--services', '')
            assert result['drain'] == 'confirmed' and result['cap']['services'] == []
        if scenario == 'fixture':
            setting = checkout / 'config/devstack_native_fixture.php'
            database = checkout / 'database/devstack-native-fixture.sqlite'
            for restored in (setting, database):
                info = restored.lstat()
                assert stat.S_ISREG(info.st_mode)
                assert (info.st_uid, info.st_gid) == (developer.pw_uid, developer.pw_gid)
            assert setting.read_bytes() == b"<?php return ['label' => 'native-edited'];\n"
            sqlite = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
            try:
                assert sqlite.execute('SELECT value FROM fixture').fetchall() == [(203,)]
            finally:
                sqlite.close()
        if scenario.startswith('runner-'):
            assert runner.returncode == -signal.SIGKILL
        if scenario == 'mapped-next':
            assert pilot.read_settlement(previous['run_id'], sid) == previous['receipt']
            with registry_lock():
                assert grant_authority_digest() == expected_authority
            # Replace only the disposable protected config. Do not update the
            # old cap and permit: a different UUID must not inherit them.
            replacement = str(uuid4())
            scratch = POLICY.with_name('.native-map-ci-' + uuid4().hex)
            write_policy(scratch, {**policy, 'projects': {replacement: project}})
            try:
                scratch.replace(POLICY)
            finally:
                scratch.unlink(missing_ok=True)
            with registry_lock():
                assert read_cap(project)['profile'] == 'none'
            for remote, reason in ((task.project_id, 'outside the approved mapping'),
                                   (replacement, 'cap does not allow')):
                run = str(uuid4())
                try:
                    PendingNativeStart(replace(task, project_id=remote, run_id=run), str(uuid4()),
                                       deadline=time.monotonic() + 5,
                                       lease_deadline_ns=time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 5 * 10**9)
                except SessionError as exc:
                    assert reason in str(exc), str(exc)
                else:
                    raise AssertionError('Remapped native task gained access without a new cap')
                assert not pilot.ledger_path(run).exists()
            print(json.dumps({'kind': 'mapping-fenced'}), flush=True)
        if scenario == 'mapped':
            with registry_lock():
                assert read_cap(project)['revision'] == cap_revision
                assert grant_authority_digest() == expected_authority
            write_policy(SEQUENCE, {
                'project_id': project, 'company_id': task.company_id, 'agent_id': task.agent_id,
                'environment_id': task.environment_id, 'session_id': sid, 'generation': grant_generation,
                'cap_revision': cap_revision, 'grant_authority': expected_authority, 'receipt': receipt,
                'run_id': task.run_id, 'task_id': task.task_id, 'lease_id': task.lease_id,
                'issue_id': task.issue_id, 'runner_id': identity['runnerInstanceId'],
            })
            keep_grant = True
        print(json.dumps({'kind': 'settled', 'runId': task.run_id}), flush=True)
    finally:
        if not keep_grant:
            remove_fixture_grant()


if __name__ == '__main__':
    main()
