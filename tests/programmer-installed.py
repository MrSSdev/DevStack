"""Synthetic installed entry-point acceptance on the disposable Ubuntu runner."""
from email.message import EmailMessage
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import shlex
import smtplib
import socket
import sqlite3
import ssl
import subprocess
import sys
import time
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener

tests = Path(__file__).resolve().parent
support = runpy.run_path(str(tests / 'project-activation-smoke.py'))
projects, cli = support['PROJECTS'], support['SESSION_CLI']
grant_cli, until = support['session_command'], support['until']
slug, neighbor = 'programmer-livewire', 'programmer-neighbor'
project = projects / slug
agent = 'programmer-fixture'
slots = ('profile', 'project_id', 'generation', 'agent_id', 'session_id')


def command(receipt, *argv):
    return ['sudo', '/usr/bin/python3', '-I', '-S', cli, 'start', '--agent',
            *(receipt[k] for k in slots), '--', *map(str, argv)]


def grant(profile, registration=None):
    receipt = grant_cli('grant', profile, registration or project_id, secrets.token_hex(16), agent)
    assert receipt['state'] == 'authorized', receipt
    return receipt


def service_selection(receipt, sibling_is_running):
    test_agent = 'service-policy-fixture'
    slots = ('dependencies', 'browser', 'private_mail')
    workload = r'''
import pathlib, socket, subprocess, sys, time

def curl(*args):
    return subprocess.run(['/usr/bin/curl', '--fail', '--silent', '--max-time', '6',
                           '-o', '/dev/null', *args]).returncode == 0

enabled = sys.argv[1]
assert curl('https://registry.npmjs.org/is-number/latest') == (enabled == 'dependencies')
if enabled != 'dependencies':
    assert not curl('--resolve', 'registry.npmjs.org:443:127.60.0.5', 'https://registry.npmjs.org/is-number/latest')
else:
    archive = 'https://api.github.com/repos/laravel/livewire-starter-kit/zipball/8e54da01418915757eb9f6e4bbb4f5213651bb17'
    assert curl('-H', 'Accept: application/vnd.github+json', archive)
    assert not curl('-H', 'Authorization: Bearer synthetic-fixture', archive)
    assert not curl(archive + '?access_token=synthetic-fixture')

browser = pathlib.Path('/run/programmer/browser/control.sock')
if enabled == 'browser':
    subprocess.run(['/usr/bin/node', '-e', "require('/run/programmer/browser.cjs').connect()"
                    ".then(async b => { await b.run('state'); process.exit(0) })"
                    ".catch(e => { console.error(e); process.exit(1) })"], check=True, timeout=30)
else:
    with socket.socket(socket.AF_UNIX) as client:
        assert not browser.exists() and client.connect_ex(str(browser)) != 0

if enabled == 'private_mail':
    for attempt in range(30):
        if curl('http://127.0.0.1:8025/api/v1/messages'):
            break
        time.sleep(.2)
    else:
        raise AssertionError('Private Mailpit unavailable')
else:
    for port in (1025, 8025):
        with socket.socket() as peer:
            assert peer.connect_ex(('127.0.0.1', port)) != 0

# Disabling services never disables normal checkout access or project tools.
assert pathlib.Path('composer.json').is_file()
subprocess.run(['/usr/bin/git', 'status', '--short'], stdout=subprocess.DEVNULL, check=True)
'''
    identity = lambda row: subprocess.check_output(command(row, '/usr/bin/id', '-u'),
                                                    stdin=subprocess.DEVNULL, timeout=90).strip()
    try:
        for service in slots:
            selection = grant_cli('grant', 'developer', project_id, secrets.token_hex(16), test_agent,
                                  '--services', service)
            assert selection['state'] == 'authorized'
            if service == slots[0]:
                owned_uid, other_uid = identity(receipt), identity(selection)
                assert owned_uid != other_uid and min(int(owned_uid), int(other_uid)) >= 1500000000
                wrong = {**selection, 'agent_id': receipt['agent_id']}
                assert subprocess.run(command(wrong, '/usr/bin/true'), stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=20).returncode == 2
            subprocess.run(command(selection, '/usr/bin/python3', '-I', '-S', '-c', workload, service),
                           stdin=subprocess.DEVNULL, check=True, timeout=120)
            assert grant_cli('status', selection['session_id'])['state'] == 'authorized'
            support['session_cleanup'](selection['session_id'])
            print(f'PASS E2.2 terminal policy enabled only {service}', flush=True)
        assert grant_cli('stop', receipt['session_id'])['state'] == 'finished'
        assert grant_cli('status', selection['session_id'])['state'] == 'authorized'
        assert sibling_is_running()
    finally:
        grant_cli('grant', 'none', project_id, test_agent)
    assert sibling_is_running()
    print('PASS E2.2 peer-checked distinct identities, exact stop and pair revoke preserved independent grants', flush=True)


def alive(sid):
    row = grant_cli('status', sid, success=None)
    if row['state'] in ('failed', 'finished', 'recovery_required'):
        raise AssertionError(row)
    return row['state'] == 'running'


def inspect_browser(sid):
    unit = 'devstack-browser-' + sid + '.service'
    pid = subprocess.check_output(['systemctl', 'show', '-P', 'MainPID', unit], text=True).strip()
    assert pid.isdecimal() and int(pid) > 1
    def proc_data(relative):
        return subprocess.check_output(['sudo', 'cat', f'/proc/{pid}/{relative}'], text=True)
    assert {line.split(':')[0].strip() for line in proc_data('net/dev').splitlines()[2:]} == {'lo'}
    listeners = {line.split()[1] for line in proc_data('net/tcp').splitlines()[1:]
                 if line.split()[3] == '0A'}
    assert listeners == {'0100007F:01BB', '0100007F:1436'}, listeners
    assert int(next(line.split()[1] for line in proc_data('status').splitlines()
                    if line.startswith('CapEff:')), 16) == 0
    for hidden in (sibling, private, Path('/run/devstack/control.sock'), Path('/workspace')):
        assert subprocess.run(['sudo', 'test', '!', '-e', f'/proc/{pid}/root{hidden}']).returncode == 0
    endpoint = Path('/run', support['executor_unit'](sid).removesuffix('.service'),
                    'browser-channel', 'endpoint', 'control.sock')
    with socket.socket(socket.AF_UNIX) as foreign:
        try:
            foreign.connect(str(endpoint))
        except PermissionError:
            pass
        else:
            raise AssertionError('An unrelated developer identity reached the browser transport')
    return unit, pid, endpoint


def verify_browser_stopped(unit, pid, endpoint):
    assert subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode
    assert not Path('/proc', pid).exists() and not endpoint.parent.exists()
    try:
        assert not Path('/sys/fs/cgroup/system.slice', unit, 'cgroup.procs').read_text().strip()
    except FileNotFoundError:
        pass


assert os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted' and os.getuid() != 0
assert not project.exists() and not (projects / neighbor).exists()
accepted = support['create'](neighbor, laravel=True, starter_kit='none', local_mail=True)
neighbor_id = support['wait_installer'](neighbor, expected_job_id=accepted['job_id'])
assert support['pilot']('activate', neighbor)['project_id'] == neighbor_id
other = None
neighbor_task = None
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
    accepted = support['create'](slug, laravel=True, starter_kit='none', local_mail=True)
    project_id = support['wait_installer'](slug, expected_job_id=accepted['job_id'])
    assert support['pilot']('activate', slug)['project_id'] == project_id
    origin = 'https://devstack.local'
    dashboard = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()),
                             HTTPSHandler(context=ssl.create_default_context(cafile=sys.argv[2])))
    with dashboard.open(origin + '/api/session', timeout=10) as response:
        session = json.load(response)
    assert session['authenticated']
    request = Request(origin + '/api/extensions/instructions',
                      data=json.dumps({'extension': 'devstack-tools', 'action': 'sync',
                                       'project': project_id}).encode(),
                      headers={'Content-Type': 'application/json', 'Origin': origin,
                               'X-CSRF-Token': session['csrf']})
    with dashboard.open(request, timeout=15) as response:
        assert json.load(response)['ok']
    print('PASS: Instruction Manager accepted sync through the installed dashboard', flush=True)
    until(lambda: all((project / '.agents/skills' / name / 'SKILL.md').is_file()
                      for name in ('devstack-playwright', 'devstack-mail')), timeout=60)
    fixture = project / '.programmer'
    fixture.mkdir(mode=0o700)
    for path in (tests / 'programmer-browser.spec.cjs', tests / 'programmer-workspace.sh'):
        shutil.copyfile(path, fixture / path.name)
    shutil.copyfile(sys.argv[1], fixture / 'starter.bundle')

    other = grant('developer', neighbor_id)
    keep_mail = """
import pathlib, smtplib, subprocess, time
from email.message import EmailMessage
for _ in range(60):
    status = subprocess.run(['devstack-mail', 'status'], capture_output=True, text=True)
    if status.returncode == 0:
        break
    time.sleep(.1)
else:
    print(pathlib.Path('/proc/self/uid_map').read_text(), pathlib.Path('/opt/devstack-mailpit/VERSION').stat().st_uid)
    print(pathlib.Path('/tmp/devstack-mailpit.log').read_text()[-1200:])
    raise AssertionError(status.stdout)
msg = EmailMessage()
msg['From'], msg['To'], msg['Subject'] = 'sibling@example.test', 'programmer@example.test', 'Neighbor only'
msg.set_content('Same recipient, independent session mailbox.')
with smtplib.SMTP('127.0.0.1', 1025, timeout=5) as smtp:
    smtp.send_message(msg)
subprocess.run(['devstack-mail', 'wait', '--to', msg['To'], '--subject', msg['Subject']],
               check=True, stdout=subprocess.DEVNULL)
pathlib.Path('.mail-ready').touch()
time.sleep(1200)
"""
    neighbor_task = subprocess.Popen(command(other, '/usr/bin/python3', '-I', '-c', keep_mail),
                                     stdin=subprocess.DEVNULL)
    def neighbor_ready():
        if neighbor_task.poll() is not None:
            raise AssertionError('Neighbor mailbox terminal exited before readiness')
        return (sibling.parent / '.mail-ready').exists() and alive(other['session_id'])
    until(neighbor_ready, timeout=90)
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

    browser_errors = []
    for action in ('stop', 'revoke'):
        active = grant('developer')
        log = project / ('.programmer/' + action)
        workload = 'while :; do echo live >> "$1"; sleep .15; done'
        if action == 'revoke':
            workload = '''
set -eu
ready=0
for _ in $(seq 1 50); do
    if devstack-mail status >/tmp/mail-status; then ready=1; break; fi
    sleep .1
done
cat /tmp/mail-status
test "$ready" = 1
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
        browser_marker = project / '.programmer' / ('browser-' + action)
        browser_owner = """
const fs = require('node:fs');
(async () => {
  const { connect } = require('/run/programmer/browser.cjs');
  const browser = await connect();
  const info = await browser.run('state');
  if (!info.sandbox) throw Error('Browser sandbox was not active');
  fs.writeFileSync(process.argv[1], 'live browser');
  setInterval(() => {}, 10000);
})().catch(err => { fs.writeFileSync(process.argv[1], 'browser failed: ' + err.message); process.exitCode = 1; });
"""
        workload = 'node -e ' + shlex.quote(browser_owner) + ' ' + shlex.quote(
            '/workspace/.programmer/' + browser_marker.name) + ' &\n' + workload
        args = command(active, '/bin/sh', '-c', workload,
                       'check', '/workspace/.programmer/' + action)
        task = subprocess.Popen(args, stdin=subprocess.DEVNULL)
        try:
            def started():
                if task.poll() is not None:
                    raise AssertionError(f'{action} workload exited before readiness: {task.returncode}')
                return log.exists() and browser_marker.exists() and alive(active['session_id'])
            until(started, timeout=90)
            marker = browser_marker.read_text()
            browser = None
            if marker == 'live browser':
                browser = inspect_browser(active['session_id'])
            else:
                browser_errors.append(f'{action}: {marker}')
                print('Browser lifecycle precondition:', browser_errors[-1], flush=True)
            if action == 'stop':
                units = [support['executor_unit'](active['session_id'])]
                if browser:
                    units.append(browser[0])
                for unit in units:
                    group = Path('/sys/fs/cgroup/system.slice', unit)
                    sample = {}
                    for name in ('memory.current', 'memory.peak', 'memory.max',
                                 'pids.current', 'pids.max', 'cpu.stat', 'cpu.max'):
                        try:
                            sample[name] = (group / name).read_text().strip()
                        except OSError:
                            continue
                    print('Programmer resource sample', unit, json.dumps(sample), flush=True)
                assert grant_cli('stop', active['session_id'])['reason'] == 'stopped'
            else:
                assert grant_cli('grant', 'none', project_id, agent)['state'] == 'revoked'
            assert task.wait(timeout=15) != 0
            if browser:
                verify_browser_stopped(*browser)
                print('PASS: ' + action + ' synchronously removed active sandboxed browser and session socket', flush=True)
        finally:
            if task.poll() is None:
                grant_cli('stop', active['session_id'])
                task.wait(timeout=15)
        size = log.stat().st_size
        time.sleep(.4)
        assert log.stat().st_size == size
        support['session_cleanup'](active['session_id'])
    print('PASS: stop drained a live terminal writer; revoke terminated an active DevStack Mail wait', flush=True)

    quiet = grant('developer')
    sid = quiet['session_id']
    ready = fixture / 'quiet-ready'
    argv = command(quiet, '/bin/sh', '-c', 'sleep 120 & touch .programmer/quiet-ready; wait')
    # Record the PID before exec of the real CLI. Its stdin is normally closed.
    cli_proc = subprocess.Popen(['sudo', '/bin/sh', '-c', 'echo "$$"; exec "$@"', 'owned', *argv[1:]],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    try:
        pid = int(cli_proc.stdout.readline())
        until(lambda: ready.exists() and alive(sid))
        companion = inspect_browser(sid)
        subprocess.run(['sudo', 'kill', '-KILL', '--', str(pid)], check=True)
        cli_proc.wait(timeout=10)
        # Observe the kernel/manager before issuing any cleanup command.
        groups = [Path('/sys/fs/cgroup/system.slice', unit)
                  for unit in (support['executor_unit'](sid), companion[0])]
        until(lambda: all(not group.exists() for group in groups), timeout=12)
        verify_browser_stopped(*companion)
        print('PASS: abrupt terminal CLI loss drained its quiet shell, child and private browser', flush=True)
    finally:
        grant_cli('stop', sid, success=None)
        cli_proc.wait(timeout=10)
    support['session_cleanup'](sid)

    # Both are ordinary owned sleep fixtures. A retained journal ID has no
    # terminal socket left; another ID is entirely unknown to the registry.
    for owned_sid, reason in ((sid, 'cgroup-still-populated'), (secrets.token_hex(16), 'Untracked executor')):
        unit = 'devstack-browser-' + owned_sid + '.service'
        subprocess.run(['sudo', 'systemd-run', '--quiet', '--collect', '--unit=' + unit,
                        '/usr/bin/sleep', '60'], check=True)
        try:
            denied = grant_cli('grant', 'none', project_id, 'recovery-fixture', success=False)
            assert reason in denied, denied
            if owned_sid == sid:
                # Make the closed fixture's entire record directory empty only
                # in this administration process's private mount namespace.
                record = support['SESSION_ROOT'] / ('session-' + sid)
                check = subprocess.run(
                    ['sudo', 'unshare', '--mount', '--propagation', 'private', '/bin/sh', '-c',
                     'mount -t tmpfs -o size=1M,mode=0700 tmpfs "$1" || exit 90; shift; exec "$@"',
                     'owned-record', str(record), '/usr/bin/python3', '-I', '-S', cli,
                     'grant', 'none', project_id, 'recovery-fixture'],
                    capture_output=True, text=True, timeout=15)
                assert check.returncode == 2 and reason in check.stderr, check
            assert subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0
            assert neighbor_task.poll() is None and alive(other['session_id'])
        finally:
            subprocess.run(['sudo', 'systemctl', 'stop', '--', unit], check=True)
    print('PASS: recovery detected a populated companion without a terminal socket and preserved unknown and sibling units',
          flush=True)

    receipt = grant('developer')
    result = subprocess.run(command(receipt, '/bin/bash', '.programmer/programmer-workspace.sh',
                                    sibling, private), stdin=subprocess.DEVNULL, timeout=1000)
    if result.returncode:
        print(f'Programmer workload returned {result.returncode} before persistence checks', file=sys.stderr, flush=True)
    assert grant_cli('status', receipt['session_id'])['state'] == 'authorized'
    support['session_cleanup'](receipt['session_id'])
    try:
        with sqlite3.connect(f'file:{project}/database/database.sqlite?mode=ro', uri=True) as db:
            assert db.execute('SELECT name FROM users WHERE email=?',
                              ('persistence@example.test',)).fetchone() == ('Persistent Fixture',)
            if result.returncode == 0:
                assert db.execute('SELECT name FROM users WHERE email=?',
                                  ('programmer@example.test',)).fetchone() == ('Programmer Saved',)
    except (sqlite3.Error, AssertionError) as error:
        if result.returncode:
            raise AssertionError(
                f'Programmer workload returned {result.returncode} before SQLite verification. '
                'See the first failing workspace stage above.'
            ) from error
        raise
    persisted = """set -eu
test -s .env && test -s database/database.sqlite
test -s public/build/manifest.json && test -s vendor/autoload.php
git log -1 --format=%s | grep -Fx 'Load profile assets from the local project'
php artisan config:show programmer | grep -F registered-checkout
"""
    subprocess.run(command(receipt, '/bin/sh', '-c', persisted),
                   stdin=subprocess.DEVNULL, timeout=120, check=True)
    support['session_cleanup'](receipt['session_id'])
    assert all(p.read_text() == 'owned test marker\n' for p in (private, sibling))
    assert 'programmer@example.test' not in json.dumps(support['mailpit']()).lower()
    assert neighbor_task.poll() is None and alive(other['session_id'])
    print('PASS: same grant reopened the checkout and preserved local Git commit, dependencies, configuration and SQLite data', flush=True)
    service_selection(receipt, lambda: neighbor_task.poll() is None and alive(other['session_id']))
    print('PASS: host mailbox, sibling session and private credential fixture stayed isolated after cleanup', flush=True)
    assert not browser_errors, browser_errors
    assert result.returncode == 0, f'Programmer workload returned {result.returncode}'
finally:
    if other is not None:
        grant_cli('stop', other['session_id'])
    if neighbor_task is not None:
        neighbor_task.wait(timeout=15)
    private.unlink()
