"""Synthetic installed entry-point acceptance on the disposable Ubuntu runner."""
from email.message import EmailMessage
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import shlex
import smtplib
import sqlite3
import subprocess
import sys
import time

tests = Path(__file__).resolve().parent
support = runpy.run_path(str(tests / 'project-activation-smoke.py'))
projects, cli = support['PROJECTS'], support['SESSION_CLI']
rpc, grant_cli, until = support['rpc'], support['session_command'], support['until']
slug, neighbor = 'programmer-livewire', 'programmer-neighbor'
project = projects / slug
agent = 'programmer-fixture'
slots = ('profile', 'project_id', 'generation', 'agent_id', 'session_id')


def command(receipt, *argv):
    return ['sudo', '/usr/bin/python3', '-I', '-S', cli, 'start', '--agent',
            *(receipt[k] for k in slots), '--', *map(str, argv)]


def grant(profile):
    receipt = grant_cli('grant', profile, project_id, secrets.token_hex(16), agent)
    assert receipt['state'] == 'authorized', receipt
    return receipt


def alive(sid):
    row = grant_cli('status', sid, success=None)
    if row['state'] in ('failed', 'finished', 'recovery_required'):
        raise AssertionError(row)
    return row['state'] == 'running'


assert os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted' and os.getuid() != 0
assert not project.exists() and not (projects / neighbor).exists()
support['create'](neighbor)
private = Path.home() / '.programmer-synthetic-credential'
sibling = projects / neighbor / '.programmer-synthetic-neighbor'
for marker in (private, sibling):
    with marker.open('x') as stream:
        stream.write('owned test marker\n')
try:
    message = EmailMessage()
    message['From'] = 'fixture@example.test'
    message['To'] = 'outside-mailbox@example.test'
    message['Subject'] = 'Host fixture'
    message.set_content('Synthetic mail owned by the acceptance runner.')
    with smtplib.SMTP('127.0.0.1', 1025, timeout=5) as mail:
        mail.send_message(message)
    assert 'outside-mailbox@example.test' in json.dumps(support['mailpit']()).lower()
    support['create'](slug, laravel=True, starter_kit='none', local_mail=True)
    project_id = support['wait_installer'](slug)
    assert support['pilot']('activate', slug)['project_id'] == project_id
    rpc('extension_operation', extension='devstack-tools', action='sync', project=project_id)
    until(lambda: all((project / '.agents/skills' / name / 'SKILL.md').is_file()
                      for name in ('devstack-playwright', 'devstack-mail')), timeout=60)
    fixture = project / '.programmer'
    fixture.mkdir(mode=0o700)
    for path in (tests / 'programmer-browser.spec.cjs', tests / 'programmer-workspace.sh'):
        shutil.copyfile(path, fixture / path.name)
    shutil.copyfile(sys.argv[1], fixture / 'starter.bundle')

    ro = grant('read-only')
    denied = subprocess.run(command(ro, '/bin/true'), capture_output=True, text=True, timeout=15)
    assert denied.returncode and 'requires a developer grant' in denied.stderr, denied
    assert grant_cli('grant', 'none', project_id, agent)['state'] == 'revoked'
    denied = subprocess.run(command(ro, '/bin/true'), capture_output=True, text=True, timeout=15)
    assert denied.returncode and 'no longer available' in denied.stderr, denied
    print('PASS: read-only and withdrawn grants refused terminal dispatch', flush=True)

    # util-linux script gives the actual installed CLI a caller-owned PTY.
    tty = grant('developer')
    subprocess.run(['script', '-qefc', shlex.join(command(tty, '/bin/sh', '-c',
                    'test -t 0 && test -t 1 && echo "PASS: interactive Programmer terminal"')),
                    '/dev/null'], stdin=subprocess.DEVNULL, timeout=120, check=True)

    for action in ('stop', 'revoke'):
        active = grant('developer')
        log = project / ('.programmer/' + action)
        workload = 'while :; do echo live >> "$1"; sleep .15; done'
        if action == 'revoke':
            workload = '''
set -eu
until devstack-mail status >/dev/null; do sleep .1; done
devstack-mail wait --to never-arrives@example.test --timeout 120 >/tmp/owned-mail-wait &
waiting=$!
while kill -0 "$waiting"; do
    if tr '\\0' ' ' <"/proc/$waiting/cmdline" | grep -q 'mail/cli.py wait'; then break; fi
    sleep .05
done
kill -0 "$waiting"
echo waiting > "$1"
wait "$waiting"
'''
        args = command(active, '/bin/sh', '-c', workload,
                       'check', '/workspace/.programmer/' + action)
        with subprocess.Popen(args, stdin=subprocess.DEVNULL) as task:
            until(lambda: log.exists() and alive(active['session_id']), timeout=90)
            if action == 'stop':
                assert grant_cli('stop', active['session_id'])['reason'] == 'stopped'
            else:
                assert grant_cli('grant', 'none', project_id, agent)['state'] == 'revoked'
            assert task.wait(timeout=15) != 0
        size = log.stat().st_size
        time.sleep(.4)
        assert log.stat().st_size == size
        support['session_cleanup'](active['session_id'])
    print('PASS: stop drained a live terminal writer; revoke terminated an active DevStack Mail wait', flush=True)

    receipt = grant('developer')
    result = subprocess.run(command(receipt, '/bin/bash', '.programmer/programmer-workspace.sh',
                                    sibling, private), stdin=subprocess.DEVNULL, timeout=1000)
    assert result.returncode == 0, result.returncode
    assert grant_cli('status', receipt['session_id'])['state'] == 'finished'
    support['session_cleanup'](receipt['session_id'])
    with sqlite3.connect(f'file:{project}/database/database.sqlite?mode=ro', uri=True) as db:
        assert db.execute('SELECT name FROM users WHERE email=?',
                          ('programmer@example.test',)).fetchone() == ('Programmer Saved',)
    assert all(p.read_text() == 'owned test marker\n' for p in (private, sibling))
    assert 'programmer@example.test' not in json.dumps(support['mailpit']()).lower()
    print('PASS: persisted SQLite profile, private Mailpit and intact neighboring fixtures', flush=True)
finally:
    private.unlink()
