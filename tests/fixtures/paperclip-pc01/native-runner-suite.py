"""Run the selected, installed Native Runner test cases on a hosted guest."""

import json
import os
from pathlib import Path
import shutil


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

    for scenario in ('completed', 'stopped', 'revoked'):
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
        completed = admin(
            'systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--unit=devstack-native-runner-ci-' + scenario,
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
        if completed.returncode != 0 or not report.is_file():
            raise AssertionError(f'Native Runner {scenario} did not complete its installed test')
        evidence = json.loads(report.read_bytes())
        selected = [case for result in evidence['testResults'] for case in result['assertionResults']
                    if 'rechecks DevStack task authority' in case['fullName']]
        assert evidence['success'] and evidence['numPassedTests'] == 1 and len(selected) == 1
        assert selected[0]['status'] == 'passed', f'Native Runner {scenario} was not exercised'
        assert source_text.read_bytes() == (b'after\n' if scenario == 'completed' else b'before\n')
        with (Path(os.environ['PC01_EVIDENCE_DIR']) / 'native-runner.jsonl').open('a') as evidence_file:
            evidence_file.write(json.dumps({'scenario': scenario, 'worker': 'systemd', 'cgroupDrained': True}) + '\n')
        print(f'PASS installed native Runner {scenario}, confirmed cgroup drain', flush=True)
