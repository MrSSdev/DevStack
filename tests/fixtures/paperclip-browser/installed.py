"""Disposable browser reference. This fixture is never installed with Core."""

import json
import os
from pathlib import Path
import re
import runpy
import secrets
import subprocess
import sys
import tempfile
from uuid import uuid4
from unittest.mock import patch


SLUG = 'executor-accept-paperclip-a'
BROWSER_AGENT = 'browser-reference-fixture'
INSTALLED_DAEMON = Path('/opt/devstack/daemon')
REQUEST_FIELDS = ('schema', 'session_id', 'project_id', 'generation', 'agent_id', 'profile')
PROOF = b'fixed browser homepage opened\n'


def browser_eligible(session, expected, marker, run_id, *, enabled=False):
    """Reference preflight under the registry lock after trusted run verification."""
    import paperclip_pc01 as pilot
    import paperclip_project_cap as caps
    import project_executor_sessions as sessions
    from project_browser import available
    from project_workspace import tools_release

    if enabled is not True or expected['profile'] != 'developer' or expected['agent_id'] != pilot.AGENT:
        return False
    entry = session.entry
    if (session.request() != expected or entry['state'] != 'authorized'
            or (entry['binding'] or {}).get('services') != ['browser']
            or marker['run_id'] != pilot.uuid(run_id)
            or entry.get('paperclip_binding') != marker['paperclip_binding']
            or not sessions.permitted(session)):
        return False
    cap = caps.read(expected['project_id'])
    if not caps.allows(cap, 'developer', revision=marker['cap_revision'], binding=marker['paperclip_binding']):
        return False
    with tools_release() as (release, _lock):
        return available(release)


def policy_reference(project):
    """Use the actual installed cap and permit with a synthetic admitted-run tuple."""
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(INSTALLED_DAEMON))
    import paperclip_pc01 as pilot
    import paperclip_project_cap as caps
    import project_executor_sessions as sessions
    from project_pilot import registered

    assert os.geteuid() == 0
    sessions.check_installation()
    spec, verified, _developer = registered(SLUG)
    assert spec['isolated'] and verified == project and not pilot.CONFIG.exists()
    with tempfile.TemporaryDirectory(prefix='paperclip-browser-reference-', dir='/run') as work:
        # Only this interpreter loads the synthetic scope. No broker accepts it.
        pilot.CONFIG = Path(work) / 'scope.json'
        pilot.CONFIG.touch(mode=0o600, exist_ok=False)
        pilot.CONFIG.write_text(json.dumps({
            'api_port': 3443, 'api_cert_sha256': '0' * 64,
            'company_id': str(uuid4()), 'agent_id': str(uuid4()),
            'projects': {str(uuid4()): project}, 'late_write_issue_ids': [],
        }))

        def change(profile):
            with sessions.update_read_lock(), sessions.registry_lock():
                current = caps.read(project)
                return caps.set_cap(project, current['revision'], profile)

        def check(*, enabled=False, revision=None, other_run=False):
            with sessions.registry_lock():
                session = sessions.lookup(sessions.Journal(), expected['session_id'])
                cap = caps.read(project)
                marker = {'run_id': run_id, 'paperclip_binding': cap['binding'],
                          'cap_revision': cap['revision'] if revision is None else revision}
                return browser_eligible(session, expected, marker, str(uuid4()) if other_run else run_id,
                                        enabled=enabled)

        def issue(profile, *selection):
            grant = sessions.main(['grant', profile, project, secrets.token_hex(16), pilot.AGENT, *selection])
            assert grant['state'] == 'authorized'
            return {key: grant[key] for key in REQUEST_FIELDS}

        run_id = str(uuid4())
        expected = issue('developer', '--services', 'browser')
        try:
            assert not check(enabled=True), 'Unset cap authorized browser'
            old = change('read-only')['cap']['revision']
            assert not check(enabled=True), 'Read-only cap authorized browser'
            change('developer')
            assert not check(), 'Browser was enabled by default'
            assert not check(enabled=True, revision=old), 'Stale cap authorized browser'
            assert not check(enabled=True, other_run=True), 'Wrong run authorized browser'
            assert check(enabled=True), 'Approved Developer browser preflight failed'
            with patch('project_browser.available', return_value=False):
                assert not check(enabled=True), 'Unavailable browser authorized'
            expected = issue('developer', '--services', '')
            assert not check(enabled=True), 'Grant without browser authorized'
            expected = issue('read-only')
            assert not check(enabled=True), 'Read-only grant authorized browser'
        finally:
            assert change('none')['drain'] == 'confirmed'
        assert not check(enabled=True), 'Withdrawn grant authorized browser'
    print('PASS browser preflight with installed cap and exact grant under a synthetic run tuple', flush=True)


def installed_browser(support, project):
    command, grant_cli = support['run'], support['session_command']
    grant = grant_cli('grant', 'developer', project, secrets.token_hex(16), BROWSER_AGENT,
                      '--services', 'browser')
    assert grant['state'] == 'authorized'
    sid = grant['session_id']
    source = (INSTALLED_DAEMON / 'ai_project_tools.py').read_text()
    worker = f'''
import os, signal
from pathlib import Path
assert os.getuid() != 0 and Path.cwd() == Path('/workspace')
assert not Path('/run/programmer/package-leaf.pem').exists()
assert not Path('/opt/devstack-mailpit/mailpit').exists()
tools = {{'__name__': 'fixed_browser_fixture'}}
exec({source!r}, tools)
assert tools['execute_one']('project_browser', {{}}) == 'opened'
print({PROOF.decode().strip()!r}, flush=True)
signal.alarm(35)
signal.pause()
'''
    slots = ('profile', 'project_id', 'generation', 'agent_id', 'session_id')
    unit = support['executor_unit'](sid)
    companion = f'devstack-browser-{sid}.service'
    with tempfile.TemporaryFile() as output, subprocess.Popen([
        'sudo', '/usr/bin/python3', '-I', '-S', str(support['SESSION_CLI']), 'start', '--agent',
        *(grant[key] for key in slots), '--', '/usr/bin/python3', '-I', '-S', '-c', worker,
    ], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT) as process:
        try:
            def opened():
                data = os.pread(output.fileno(), 4096, 0)
                assert process.poll() is None, data.decode(errors='replace')
                return PROOF in data.splitlines(keepends=True)

            support['until'](opened, timeout=30)
            groups = []
            for service in (unit, companion):
                cgroup = command('systemctl', 'show', '--property=ControlGroup', '--value', service).stdout.strip()
                assert cgroup == f'/system.slice/{service}'
                path = Path('/sys/fs/cgroup' + cgroup) / 'cgroup.events'
                assert 'populated 1' in path.read_text().splitlines()
                groups.append(path)
            assert grant_cli('stop', sid)['reason'] == 'stopped'
            assert process.wait(timeout=10) != 0
            support['session_cleanup'](sid)
            for path in groups:
                assert not path.exists() or 'populated 0' in path.read_text().splitlines()
        finally:
            grant_cli('grant', 'none', project, BROWSER_AGENT)
            if process.poll() is None:
                process.wait(timeout=10)
    print('PASS fixed installed Programmer browser homepage and exact worker and companion drain', flush=True)


def main():
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    if len(sys.argv) == 3 and sys.argv[1] == '--policy-reference':
        assert re.fullmatch(r'[0-9a-f]{32}', sys.argv[2])
        policy_reference(sys.argv[2])
        return
    assert len(sys.argv) == 1 and os.geteuid() != 0
    support = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'project-activation-smoke.py'))
    checkout = support['PROJECTS'] / SLUG
    assert not os.path.lexists(checkout) and SLUG not in support['registry']()
    try:
        support['create'](SLUG, laravel=True, starter_kit='none', local_mail=False)
        project = support['wait_installer'](SLUG)
        assert support['pilot']('activate', SLUG)['project_id'] == project
        (checkout / 'routes/web.php').write_text(
            "<?php\nuse Illuminate\\Support\\Facades\\Route;\n"
            "Route::get('/', static fn() => response('DevStack browser reference'));\n")
        support['run']('sudo', '--preserve-env=GITHUB_ACTIONS,RUNNER_ENVIRONMENT', '/usr/bin/python3', '-I', '-S',
                       str(Path(__file__).resolve()), '--policy-reference', project, timeout=60)
        installed_browser(support, project)
    finally:
        if SLUG in support['registry']():
            support['delete'](SLUG)


if __name__ == '__main__':
    main()
