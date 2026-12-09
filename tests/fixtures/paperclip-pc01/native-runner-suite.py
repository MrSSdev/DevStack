"""Run the selected, installed Native Runner test cases on a hosted guest."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess


INSTALLED_STAGES = {
    'activation-setup', 'provider-initialize', 'core-submit', 'current-authority', 'denial-controls',
    'authority-restore', 'pre-start-stop', 'activation', 'worker-release', 'worker-stop',
    'worker-settlement', 'native-result',
}
INSTALLED_FAILURES = {
    'assertion', 'filesystem', 'activation-refused', 'worker-exit', 'type-error', 'runtime-error', 'unclassified',
}


def selected_failure(assertion):
    messages = assertion.get('failureMessages')
    if not isinstance(messages, list):
        return 'unmarked', 'unclassified'
    category = 'unclassified'
    for message in messages[:8]:
        if not isinstance(message, str):
            continue
        # The marker must be the error title. Stack frames, causes and
        # assertion diffs can include arbitrary application text.
        title, separator, _ = message[:257].partition('\n')
        if not separator and len(title) > 256:
            continue
        title = title.strip()
        marker = re.fullmatch(r'(?:Error: )?PC01_NATIVE_FAILURE ([a-z-]+) ([a-z-]+)', title)
        if marker and marker[1] in INSTALLED_STAGES and marker[2] in INSTALLED_FAILURES:
            return marker[1], marker[2]
        if re.match(r'(?:Error: )?Test timed out in [0-9]+ms\b', title):
            category = 'test-timeout'
        elif re.match(r'(?:Error: )?Hook timed out in [0-9]+ms\b', title):
            category = 'hook-timeout'
        elif category == 'unclassified' and title.startswith('AssertionError:'):
            category = 'assertion'
        elif category == 'unclassified' and title.startswith('TypeError:'):
            category = 'type-error'
    return 'unmarked', category


def last_observed_stage(report):
    try:
        fd = os.open(report.with_name('pc01-native-stage'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb', buffering=0) as marker:
            if not stat.S_ISREG(os.fstat(marker.fileno()).st_mode):
                return None
            label = marker.read(64).decode('ascii')
    except (OSError, UnicodeError):
        return None
    return label if label in INSTALLED_STAGES else None


# Only retain structured status: raw Vitest messages and service output may
# include arbitrary application text and must not go into the CI artifact.
def record_case_status(admin, scenario, report, *, run_exit, client_timeout=False):
    data = {'scenario': scenario, 'systemd_run_exit': run_exit, 'client_timeout': client_timeout,
            'vitest_report': 'missing'}
    evidence = None
    if report.is_file():
        try:
            candidate = json.loads(report.read_bytes())
            if (isinstance(candidate, dict) and type(candidate.get('success')) is bool
                    and all(type(candidate.get(key)) is int and candidate[key] >= 0
                            for key in ('numPassedTests', 'numFailedTests'))
                    and isinstance(candidate.get('testResults'), list)
                    and all(isinstance(suite, dict) and isinstance(suite.get('assertionResults'), list)
                            and all(isinstance(case, dict) and isinstance(case.get('fullName'), str)
                                    and isinstance(case.get('status'), str)
                                    for case in suite['assertionResults'])
                            for suite in candidate['testResults'])):
                evidence = candidate
        except (OSError, UnicodeError, ValueError):
            pass
        data['vitest_report'] = 'valid' if evidence is not None else 'invalid'
    if evidence is not None:
        for key in ('success', 'numPassedTests', 'numFailedTests', 'numPendingTests'):
            value = evidence.get(key)
            if (key == 'success' and type(value) is bool) or (key != 'success' and type(value) is int):
                data[key] = value
        matches = [case for result in evidence['testResults'] for case in result['assertionResults']
                   if 'rechecks DevStack task authority' in case['fullName']]
        data['vitest_selected_count'] = len(matches)
        if len(matches) == 1:
            status = matches[0]['status']
            data['vitest_selected_status'] = status if status in {
                'passed', 'failed', 'pending', 'skipped', 'todo', 'disabled',
            } else 'unknown'
            if status == 'failed':
                data['vitest_failure_stage'], data['vitest_failure_category'] = selected_failure(matches[0])

    if (run_exit != 0 or evidence is None or not evidence['success']
            or data.get('vitest_selected_status') != 'passed') and data.get('vitest_failure_stage', 'unmarked') == 'unmarked':
        stage = last_observed_stage(report)
        if stage is not None:
            data['vitest_last_observed_stage'] = stage

    if run_exit != 0 or evidence is None:
        # Without --collect, systemd retains failed transient units for this
        # exact-unit read. A collected or unavailable unit is not a success.
        unit = 'devstack-native-runner-ci-' + scenario + '.service'
        try:
            props = admin('systemctl', 'show', '--no-pager', '-p', 'LoadState', '-p', 'Transient',
                          '-p', 'ActiveState', '-p', 'Result', '-p', 'ExecMainCode',
                          '-p', 'ExecMainStatus', '--', unit, check=False, timeout=5)
        except (OSError, subprocess.SubprocessError):
            props = None
        data['unit_status'] = 'unavailable'
        if props is not None and props.returncode == 0:
            pairs = dict(line.split('=', 1) for line in props.stdout.splitlines() if '=' in line)
            if pairs.get('LoadState') == 'loaded' and pairs.get('Transient') == 'yes':
                state = pairs.get('ActiveState')
                # A merely inactive unit can have default zero process fields.
                main_exited = pairs.get('ExecMainCode') in {'1', '2', '3'}
                if state != 'failed' and not (state == 'inactive' and main_exited):
                    data['unit_status'] = 'not-final'
                else:
                    if pairs.get('Result') in {'success', 'exit-code', 'signal', 'core-dump', 'timeout',
                                               'resources', 'protocol', 'watchdog', 'start-limit-hit', 'oom-kill'}:
                        data['unit_status'] = pairs['Result']
                    if main_exited:
                        data['ExecMainCode'] = int(pairs['ExecMainCode'])
                        status = pairs.get('ExecMainStatus', '')
                        if status.isascii() and status.isdigit() and len(status) <= 5:
                            data['ExecMainStatus'] = int(status)

    with (Path(os.environ['PC01_EVIDENCE_DIR']) / 'native-runner-status.jsonl').open('a') as out:
        out.write(json.dumps(data, sort_keys=True) + '\n')
    print('Native Runner status: ' + json.dumps(data, sort_keys=True), flush=True)
    return evidence


def run_cases(work, node, local, fixture):
    root = Path(os.environ['PAPERCLIP_DEVSTACK_FIXTURE_ROOT'])
    assert root == Path('/run/devstack-native-runner-ci') and root.is_dir()
    assert os.environ.get('PC01_WORKLOAD_CODEX') == os.environ.get('PC01_CODEX_PRIVATE_STATE') == '1'
    support, admin = fixture['SUPPORT'], fixture['admin']
    controller = support['session_command']
    source = work / 'native-paperclip'
    server = source / 'server'
    checkout = fixture['PROJECTS'] / fixture['A']
    assert (checkout / 'pc01-marker.txt').read_bytes() == b'devstack-pc01:project-a\n'
    revision = json.loads(Path('/opt/devstack/core-release.json').read_bytes())['revision']
    assert revision == os.environ['EVENT_TOPIC']

    shutil.copyfile(fixture['HERE'] / 'native-runner-application.php', checkout / 'pc01-codex-test.php')
    npm = checkout / 'pc01-native-test'
    npm.mkdir()
    (npm / 'package.json').write_text(json.dumps({
        'name': 'native-runner-fixture', 'scripts': {'test': '/usr/bin/php8.5 ../pc01-codex-test.php npm-child'},
    }))
    (checkout / 'pc01-codex-before.txt').write_bytes(b'before\n')

    for scenario in ('completed', 'stopped', 'revoked', 'stop-before-start'):
        policy = fixture['POLICY']
        if admin('test', '-e', policy, check=False).returncode == 0:
            controller('grant', 'none', local, fixture['AGENT'])
            admin('unlink', policy)
        source_text = checkout / 'pc01-codex.txt'
        source_text.write_bytes(b'before\n')
        # uutils install cannot replace an existing file from a stdin pipe.
        pending = root / 'installed.next.json'
        fixture['write_config'](pending, json.dumps({
            'revision': revision, 'project': local, 'scenario': scenario, 'developer_home': str(Path.home()),
        }))
        admin('/usr/bin/mv', '-T', '--', pending, root / 'installed.json')
        test_dir = work / f'native-{scenario}'
        test_dir.mkdir(mode=0o700)
        report = test_dir / 'vitest.json'
        print(f'Run installed native Runner case {scenario}', flush=True)
        stop_first = scenario == 'stop-before-start'
        if stop_first:
            cursor = fixture['worker_journal_cursor']()
            checkpoint = fixture['controller_checkpoint']()
        try:
            completed = admin(
                'systemd-run', '--quiet', '--wait', '--pipe', '--unit=devstack-native-runner-ci-' + scenario,
                '--working-directory=' + str(server), f'--property=User={os.getuid()}', '--property=PrivateNetwork=yes',
                '--property=KillMode=control-group', '--property=RuntimeMaxSec=110s',
                '--', '/usr/bin/env', '-i', 'PATH=' + str(Path(node).parent) + ':/usr/bin:/bin',
                'HOME=' + str(test_dir), 'TMPDIR=' + str(test_dir), 'LANG=C.UTF-8', 'NO_COLOR=1',
                'PAPERCLIP_TEST_POSTGRES_TEMPLATE=0', f'PAPERCLIP_DEVSTACK_FIXTURE_ROOT={root}',
                f'PAPERCLIP_DEVSTACK_INSTALLED_CASE={scenario}',
                node, server / 'node_modules/vitest/vitest.mjs', 'run', '--config', server / 'vitest.config.ts',
                '--root', server, 'src/services/native-runtime/plugin-runner-release-resume.integration.test.ts',
                '-t', 'rechecks DevStack task authority', '--reporter=json', '--outputFile', report,
                check=False, timeout=120,
            )
        except subprocess.TimeoutExpired:
            record_case_status(admin, scenario, report, run_exit=None, client_timeout=True)
            raise AssertionError(f'Native Runner {scenario}: systemd-run client timed out') from None
        evidence = record_case_status(admin, scenario, report, run_exit=completed.returncode)
        if completed.returncode != 0:
            raise AssertionError(f'Native Runner {scenario}: systemd-run exited {completed.returncode}')
        if evidence is None:
            raise AssertionError(f'Native Runner {scenario}: Vitest report missing or invalid')
        selected = [case for result in evidence['testResults'] for case in result['assertionResults']
                    if 'rechecks DevStack task authority' in case['fullName']]
        assert evidence['success'] and evidence['numPassedTests'] == 1 and len(selected) == 1
        assert selected[0]['status'] == 'passed', f'Native Runner {scenario} was not exercised'
        assert source_text.read_bytes() == (b'after\n' if scenario == 'completed' else b'before\n')
        evidence = {'scenario': scenario}
        if stop_first:
            assert not fixture['worker_starts_since'](cursor)
            assert fixture['controller_checkpoint']() == checkpoint
            assert admin('test', '!', '-e', policy, check=False).returncode == 0
            evidence.update(workerStarts=0, delayedApprovalRefused=True, controllerUnchanged=True)
            print('PASS installed native Runner Stop before activation, no worker start', flush=True)
        else:
            evidence.update(worker='systemd', cgroupDrained=True)
            print(f'PASS installed native Runner {scenario}, confirmed cgroup drain', flush=True)
        with (Path(os.environ['PC01_EVIDENCE_DIR']) / 'native-runner.jsonl').open('a') as evidence_file:
            evidence_file.write(json.dumps(evidence) + '\n')
