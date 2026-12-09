"""Disposable installed test owner. Stdin belongs to the same fixed CI task."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path('/run/devstack-native-runner-ci')
INSTALLED = Path('/opt/devstack')
SLUG = 'executor-accept-paperclip-a'
CODEX_HOME = ROOT / 'private' / 'codex'
PRODUCTION_POLICY = Path('/etc/devstack/paperclip-pc01.json')


def send(kind, **fields):
    print(json.dumps({'kind': kind, **fields}), flush=True)


def main():
    assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
    assert Path(__file__).resolve() == ROOT / 'owner.py'
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    assert 'VERSION_ID="26.04"' in Path('/etc/os-release').read_text()
    sys.path.insert(0, str(INSTALLED / 'daemon'))
    import paperclip_pc01 as pilot
    from paperclip_native_exec import RunnerHost, launch_runner
    from paperclip_project_cap import read as read_cap
    from project_executor_sessions import (
        Journal, PendingNativeStart, SESSION_STATE, SessionError, identifier, lookup,
        paperclip_run, permitted, registry_lock,
    )

    fixture = pilot.json_object(pilot.protected_bytes(ROOT / 'installed.json', 4096))
    release = pilot.json_object((INSTALLED / 'core-release.json').read_bytes())
    assert release['revision'] == fixture['revision']
    assert isinstance(fixture['digest'], str) and fixture['digest'].startswith('sha256:')
    profile = fixture['profile']
    assert profile in ('developer', 'read-only')
    read_only = profile == 'read-only'
    expected_content = 'before\n' if read_only else 'after\n'
    project = identifier(fixture['project'])
    developer = pwd.getpwuid(fixture['developer_uid'])
    checkout = Path(developer.pw_dir) / 'projects' / SLUG
    assert not checkout.is_symlink() and (checkout / 'native-stdio.txt').read_text() == 'before\n'
    assert next(Path('/workspace').iterdir(), None) is None

    requested = pilot.json_object(sys.stdin.buffer.readline(16_385))
    assert set(requested) == {'identity', 'ticket', 'connectUrl', 'runnerVersion', 'originPort'}
    identity = requested['identity']
    task = pilot.NativeTaskAssignment(str(uuid4()), str(uuid4()), identity['environmentLeaseId'],
                                      'installed-native-stdio', identity['runId'], str(uuid4()),
                                      str(uuid4()), str(uuid4()), read_only=read_only)
    generation = str(uuid4())
    port = requested['originPort']
    assert type(port) is int and 1024 < port < 65536
    account = pwd.getpwnam('devstack-native-runner-ci')
    host = RunnerHost(ROOT / 'paperclip-runnerd', fixture['digest'], account.pw_uid,
                      account.pw_gid, ROOT / 'private', CODEX_HOME, ROOT / 'private' / 'runner')
    codex_config = (
        'model_provider = "native-ci"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n'
        'check_for_update_on_startup = false\nallow_login_shell = false\nproject_doc_max_bytes = 0\n'
        '[model_providers.native-ci]\nname = "Local deterministic CI"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\n'
        'wire_api = "responses"\nrequires_openai_auth = false\n'
        '[analytics]\nenabled = false\n'
        '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n'
    )
    config = CODEX_HOME / 'config.toml'
    with config.open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        os.fchown(file.fileno(), account.pw_uid, account.pw_gid)
        file.write(codex_config)

    def controller(*args):
        return json.loads(subprocess.check_output(
            ['/usr/bin/python3', '-I', '-S', str(INSTALLED / 'daemon/project_executor_sessions.py'), *args],
            timeout=25))

    policy = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': task.company_id,
              'agent_id': task.agent_id, 'projects': {task.project_id: project}, 'late_write_issue_ids': []}
    # A CI-owned policy for a new project. Existing installations are refused.
    with PRODUCTION_POLICY.open('x') as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(policy, file)
    try:
        grant_options = () if read_only else ('--services', '')
        granted = controller('grant', profile, project, uuid4().hex, pilot.AGENT, *grant_options)
        sid = granted['session_id']
        with registry_lock():
            revision = read_cap(project)['revision']
        controller('set-paperclip-project-cap', project, revision, 'developer')
        if read_only:
            try:
                PendingNativeStart(task, generation, deadline=time.monotonic() + 15)
            except SessionError as exc:
                assert str(exc) == 'Native Runner project cap does not allow the requested access'
            else:
                raise AssertionError('Developer ceiling admitted the read-only pilot')
            assert not pilot.ledger_path(task.run_id).exists()
            with registry_lock():
                revision = read_cap(project)['revision']
            controller('set-paperclip-project-cap', project, revision, profile)
            with registry_lock():
                assert read_cap(project)['profile'] == profile
        reservation = PendingNativeStart(task, generation, deadline=time.monotonic() + 15)
        count = 0

        def synthetic_start(current, *, deadline):
            # Core's authorization transaction is covered by its separate
            # integration suite. This disposable test injects one current grant.
            nonlocal count
            count += 1
            with registry_lock(blocking=False):
                return count == 1 and current == generation and time.monotonic() < deadline

        with launch_runner(reservation, synthetic_start, host, ticket=requested['ticket'],
                           connect_url=requested['connectUrl'], identity=identity,
                           version=requested['runnerVersion']) as runner:
            with registry_lock():
                session = lookup(Journal(), sid)
                marker = paperclip_run(session)
                assert marker is not None and marker['run_id'] == task.run_id
                cgroup = Path('/sys/fs/cgroup' + session.cgroup)
            send('runner', pid=runner.pid)
            # Channel EOF also takes the same exact Stop path.
            command = sys.stdin.buffer.readline(16)
            assert command in (b'stop\n', b'')
            assert (checkout / 'native-stdio.txt').read_text() == expected_content
            assert (cgroup / 'cgroup.events').exists()
            assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
            receipt = reservation.stop()
            assert (receipt['run_id'], receipt['settlement'], receipt['outcome']) == (task.run_id, 'confirmed', 'stopped')
            assert not cgroup.exists()
            assert not (SESSION_STATE / ('session-' + sid) / 'paperclip-lease.sock').exists()
            with registry_lock():
                session = lookup(Journal(), sid)
                assert session.entry['state'] == 'authorized' and permitted(session) and paperclip_run(session) is None
        assert runner.poll() is not None and count == 1
        assert (checkout / 'native-stdio.txt').read_text() == expected_content
        send('settled')
    finally:
        try:
            controller('grant', 'none', project, pilot.AGENT)
        finally:
            PRODUCTION_POLICY.unlink()


if __name__ == '__main__':
    main()
