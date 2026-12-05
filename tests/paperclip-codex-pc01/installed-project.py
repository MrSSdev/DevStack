"""Provision one authorized fixture on the hosted disposable installation."""
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import subprocess
import sys


SLUG = 'executor-accept-native-codex'
AGENT = 'native-codex-ci'
PHP_TEST = r'''<?php
namespace Tests\Unit;

use PHPUnit\Framework\TestCase;

final class Pc100NativeSmokeTest extends TestCase
{
    public function testInstalledMarker(): void
    {
        $root = dirname(__DIR__, 2);
        self::assertSame("before\nafter\n", file_get_contents($root . '/fixture.txt'));
        self::assertSame(7, file_put_contents($root . '/pc100-test-proof.txt', "passed\n", LOCK_EX));
    }
}
'''


def main():
    if (os.getuid() == 0 or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or Path('/proc/1/comm').read_text().strip() != 'systemd'):
        raise SystemExit('Expected a disposable hosted runner')
    source, paperclip, digest, broker = sys.argv[1:]
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise SystemExit('Invalid runner digest')
    source = Path(source).resolve()
    paperclip = Path(paperclip).resolve()
    fixture = Path(__file__).resolve().parent
    support = runpy.run_path(str(source / 'tests/project-activation-smoke.py'))
    project = support['PROJECTS'] / SLUG
    assert SLUG not in support['registry']() and not os.path.lexists(project)
    revision = json.loads(Path('/opt/devstack/core-release.json').read_text())['revision']
    print(f'Installed DevStack revision {revision}', flush=True)
    approved = None
    try:
        support['create'](SLUG, laravel=True, starter_kit='none', local_mail=False)
        approved = support['wait_installer'](SLUG)
        support['run']('sudo', '/usr/bin/python3', '-I', '/opt/devstack/daemon/project_pilot.py', 'activate', SLUG)
        project.chmod(0o700)
        marker = project / 'fixture.txt'
        (project / 'tests/Unit/Pc100NativeSmokeTest.php').write_text(PHP_TEST)
        proof = project / 'pc100-test-proof.txt'
        for trigger in ('ro', 'revoke', 'lifecycle'):
            marker.write_bytes(b'before\n')
            generation = secrets.token_hex(16)
            profile = 'read-only' if trigger == 'ro' else 'developer'
            selection = () if trigger == 'ro' else ('--services', '')
            grant = support['session_command']('grant', profile, approved, generation, AGENT, *selection)
            sid = grant['session_id']
            assert grant['state'] == 'authorized'
            try:
                subprocess.run(['sudo', '/usr/bin/env', 'GITHUB_ACTIONS=true', 'RUNNER_ENVIRONMENT=github-hosted',
                                '/usr/bin/python3', '-I', '-S', broker, approved, sid, generation, str(os.getuid()),
                                str(os.getgid()), os.environ['PATH'],
                                str(fixture.parent / 'paperclip-codex-wire/isolated-ci.sh'), shutil.which('node'),
                                '--import', str(paperclip / 'packages/paperclip-runner/node_modules/tsx/dist/loader.mjs'),
                                str(fixture / 'prototype.mts'), str(paperclip), str(source), digest,
                                '--installed-' + trigger], check=True, timeout=140)
                assert marker.read_bytes() == (b'before\nafter\n' if trigger == 'lifecycle' else b'before\n')
                if trigger == 'lifecycle':
                    assert proof.read_bytes() == b'passed\n'
                    print('Pinned PHP project_test ran the checkout PHPUnit test and produced its marker', flush=True)
                    proof.unlink()
                else:
                    assert not proof.exists()
                print(f'Marker verified after installed {trigger} scenario', flush=True)
                support['session_cleanup'](sid)
            finally:
                support['session_command']('grant', 'none', approved, AGENT)
                support['session_cleanup'](sid)
    finally:
        if approved and support['registry']().get(SLUG, {}).get('project_id') == approved:
            support['delete'](SLUG)


if __name__ == '__main__':
    main()
