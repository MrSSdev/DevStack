"""Separate installed runtime and authenticated browser gates on the disposable Programmer runner."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import ssl
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
CHAT_ENABLED_BASE = '893c7e8c7cf60934bec74e9a7b09ff659f3259bc'
sys.path.insert(0, str(ROOT / 'fixtures/llama_cpp'))
from server import MODEL, serve_fixture

support = runpy.run_path(str(ROOT / 'project-activation-smoke.py'))
until = support['until']
base = 'https://devstack.local'
legacy_base = 'https://devstack.test'
manager_site = '/etc/nginx/sites-available/devstack-manager.conf'
config_file = '/etc/devstack/server.json'
project_path = Path.home() / 'projects/programmer-livewire'
marker = project_path / 'resources/css/ai-local.css'
helper = ROOT / 'ai-installed-recovery.py'

OFFLINE_PROCESS_SAMPLE = r'''
import json, os, pathlib, re, subprocess

def main_pid(unit):
    p = subprocess.run(['/usr/bin/systemctl', 'show', '-p', 'MainPID', '--value', unit],
                       capture_output=True, text=True, timeout=1, check=True)
    return int(p.stdout.strip())

def proc_read(name, default=''):
    try:
        return pathlib.Path('/proc', name).read_text().strip()
    except OSError:
        return default

def wait_kind(pid):
    if pid == 0:
        return 'absent'
    raw = proc_read(f'{pid}/wchan')
    return next((label for label, marker in [('file_lock', 'lock'), ('unix_io', 'unix'),
                 ('event_wait', 'poll'), ('sleep', 'sleep')] if marker in raw),
                'other' if raw not in ('', '0') else 'unavailable')

daemon = main_pid('devstackd.service')
master = main_pid('php8.5-fpm.service')
workers = [int(p) for p in proc_read(f'{master}/task/{master}/children').split() if p.isdecimal()]
manager = []
for pid in workers:
    try:
        if pathlib.Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0', 1)[0].strip() == b'php-fpm: pool devstack-manager':
            manager.append(wait_kind(pid))
    except OSError:
        pass
holder = 'none'
try:
    st = pathlib.Path('/var/lib/devstack/project-operations.lock').stat()
    for row in pathlib.Path('/proc/locks').read_text().splitlines():
        match = re.fullmatch(r'\d+:\s+FLOCK\s+\S+\s+\S+\s+(-?\d+)\s+([0-9a-f]+):([0-9a-f]+):(\d+)\s+.*', row)
        if match and (int(match[2], 16), int(match[3], 16), int(match[4])) == (
                os.major(st.st_dev), os.minor(st.st_dev), st.st_ino):
            holder = 'devstackd' if int(match[1]) == daemon else 'other'
            break
except OSError:
    holder = 'unavailable'
print(json.dumps({'manager_workers': len(manager), 'manager_wait': sorted(manager),
                  'daemon_wait': wait_kind(daemon), 'project_lock': holder}, sort_keys=True))
'''

OFFLINE_AVAILABILITY_SAMPLE = r'''
import json, socket
try:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2.5)
        sock.connect('/run/devstack/control.sock')
        sock.sendall(b'{"op":"ai_availability","data":{}}\n')
        with sock.makefile('rb') as wire:
            result = json.loads(wire.readline(16384))
    print('ok' if isinstance(result, dict) and result.get('ok') is True else 'refused')
except TimeoutError:
    print('deadline')
except OSError:
    print('unreachable')
except ValueError:
    print('invalid_sample')
'''


def sudo(*args, **kwargs):
    return subprocess.run(['sudo', *map(str, args)], check=True, **kwargs)


def offline_diagnostic_command(name, argv, *, timeout=4):
    start = time.monotonic()
    try:
        result = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, check=False, timeout=timeout)
        if result.returncode:
            value = f'exit:{result.returncode}'
            if name in ('http_static', 'http_session'):
                value += ' ' + offline_diagnostic_value(name, result.stdout.strip())
        else:
            value = offline_diagnostic_value(name, result.stdout.strip())
    except subprocess.TimeoutExpired:
        value = 'deadline'
    except OSError:
        value = 'unavailable'
    elapsed = round((time.monotonic() - start) * 1000)
    # Each child can report only the expected status/timing or a fixed enum;
    # never let its stderr, HTTP content, credentials, or process names through.
    print(f'DIAG installed offline {name} elapsed_ms={elapsed} outcome={value}', flush=True)


def offline_diagnostic_value(name, value):
    if value not in ('deadline', 'unavailable'):
        if name in ('http_static', 'http_session'):
            if re.fullmatch(r'[0-9]{3}(?: [0-9]+\.[0-9]{6}){3}', value) is None:
                value = 'invalid_sample'
        elif name == 'unix_availability':
            if value not in ('ok', 'refused', 'unreachable', 'invalid_sample'):
                value = 'invalid_sample'
        else:
            states = {'absent', 'file_lock', 'unix_io', 'event_wait', 'sleep', 'other', 'unavailable'}
            try:
                row = json.loads(value)
                if (set(row) != {'manager_workers', 'manager_wait', 'daemon_wait', 'project_lock'}
                        or type(row['manager_workers']) is not int or not isinstance(row['manager_wait'], list)
                        or not 0 <= row['manager_workers'] == len(row['manager_wait']) <= 16
                        or not all(item in states for item in row['manager_wait'])
                        or row['daemon_wait'] not in states
                        or row['project_lock'] not in {'none', 'devstackd', 'other', 'unavailable'}):
                    raise ValueError('unexpected sample')
                value = json.dumps(row, sort_keys=True)
            except (TypeError, ValueError, KeyError):
                value = 'invalid_sample'
    return value


def offline_request_observer(done, cert):
    # Do not keep PHP warm during the existing idle period. Only inspect the
    # machine and issue controls after an original authenticated request stalls.
    if done.wait(4):
        return
    py = ['/usr/bin/python3', '-I', '-S', '-B', '-c']
    offline_diagnostic_command('processes_while_pending',
                               ['/usr/bin/sudo', '-n', *py, OFFLINE_PROCESS_SAMPLE])
    if done.is_set():
        return
    curl = ['/usr/bin/curl', '--disable', '--noproxy', '*', '--silent', '--output', '/dev/null',
            '--cacert', str(cert), '--max-time', '3', '--write-out',
            '%{http_code} %{time_connect} %{time_appconnect} %{time_starttransfer}']
    with ThreadPoolExecutor(max_workers=3) as pool:
        pool.submit(offline_diagnostic_command, 'http_static', [*curl, base + '/manifest.webmanifest'])
        pool.submit(offline_diagnostic_command, 'http_session', [*curl, base + '/api/session'])
        pool.submit(offline_diagnostic_command, 'unix_availability',
                    ['/usr/bin/sudo', '-n', '-u', 'devstackweb', *py, OFFLINE_AVAILABILITY_SAMPLE])


class Panel:
    def __init__(self, origin=base):
        self.origin = origin
        cert = Path(os.environ['RUNNER_TEMP']) / 'programmer-public-ca.pem'
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()),
                                   HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
        self.csrf = self.request('/api/session')['csrf']

    def request(self, path, body=None, *, status=200, headers=None):
        request_headers = {'Origin': self.origin, 'Content-Type': 'application/json',
                           'X-CSRF-Token': getattr(self, 'csrf', '')}
        request_headers.update(headers or {})
        req = Request(self.origin + path, headers=request_headers,
                      data=None if body is None else json.dumps(body).encode())
        try:
            reply = self.opener.open(req, timeout=45)
        except HTTPError as exc:
            reply = exc
        with reply:
            payload = json.load(reply)
            assert reply.status == status, (path, reply.status, payload.get('error'))
            return payload.get('result', payload)

    def browser_status(self, origin, path):
        # The retired vhost returns an Nginx response, not the PHP JSON API.
        try:
            reply = self.opener.open(origin + path, timeout=15)
        except HTTPError as exc:
            reply = exc
        with reply:
            return reply.status

    def snapshot(self):
        return self.request('/api/ai/state')

    def login(self, password):
        self.csrf = self.request('/api/login', {'password': password})['csrf']

    def profile(self, project, profile, previous=None):
        return self.request('/api/ai/profile', {'project': project, 'profile': profile, 'previous': previous,
                                                'generation': secrets.token_hex(16)})

    def stop(self, row):
        return self.request('/api/ai/stop', {'project': row['project_id'], 'session': row['session_id']})

    def available(self, state):
        return until(lambda: self.snapshot()['availability']['state'] == state, timeout=20)


def verify_offline(panel, fixture, *, diagnose):
    before = time.monotonic()
    fixture.stop()
    fixture.server_close()
    if not diagnose:
        panel.available('offline')
        return
    print(f'DIAG installed offline listener_closed_ms={round((time.monotonic() - before) * 1000)}', flush=True)
    done = Event()
    cert = Path(os.environ['RUNNER_TEMP']) / 'programmer-public-ca.pem'
    observer = Thread(target=offline_request_observer, args=(done, cert), daemon=True)
    observer.start()
    start = time.monotonic()
    try:
        panel.available('offline')
    finally:
        done.set()
        print(f'DIAG installed offline availability_elapsed_ms={round((time.monotonic() - start) * 1000)}',
              flush=True)
        observer.join(timeout=9)


def session_data(row):
    return {'project': row['project_id'], 'session': row['session_id']}


def chat_data(row):
    return {**session_data(row), 'prompt': 'Exercise the assigned synthetic Laravel project.', 'model': MODEL}


class InstalledAdapter:
    def __init__(self, process):
        self.process = process

    def request(self, method, data, *, rejected=False):
        self.process.stdin.write(json.dumps({'method': method, 'data': data}) + '\n')
        self.process.stdin.flush()
        assert select.select([self.process.stdout], [], [], 45)[0], ('Installed adapter timed out', method)
        reply = json.loads(self.process.stdout.readline())
        if rejected:
            assert reply.get('error'), (method, reply)
            return reply['error']
        assert 'result' in reply, (method, reply)
        return reply['result']

    def chat(self, row, **kwargs):
        return self.request('chat', chat_data(row), **kwargs)

    def cancel(self, row, response, **kwargs):
        return self.request('cancel', {**session_data(row), 'response': response}, **kwargs)

    def response(self, row):
        return self.request('response', session_data(row))

    def finished(self, row, expected):
        def done():
            response = self.response(row)
            return response if response['state'] in ('complete', 'cancelled', 'failed') else None
        response = until(done, timeout=260)
        assert response['state'] == expected, response
        return response


@contextmanager
def installed_adapter():
    with subprocess.Popen(['sudo', 'env', 'DEVSTACK_E2E_ISOLATED=1', '/usr/bin/python3', '-I', '-S', str(helper),
                           'adapter'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        try:
            yield InstalledAdapter(process)
        finally:
            process.stdin.close()
            try:
                assert process.wait(timeout=10) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                raise


@contextmanager
def endpoint(port):
    before = sudo('cat', config_file, capture_output=True).stdout
    config = json.loads(before)
    config['llama_cpp'] = {'host': '127.0.0.1', 'port': port}
    # The source is the freshly installed root-only config on a disposable runner.
    def write(value):
        sudo('/usr/bin/python3', '-I', '-S', '-c',
             'import os,sys,tempfile; fd,name=tempfile.mkstemp(dir="/etc/devstack"); '
             'f=os.fdopen(fd,"wb"); f.write(sys.stdin.buffer.read()); f.close(); os.replace(name,sys.argv[1])',
             config_file, input=value)
    try:
        write(json.dumps(config).encode())
        yield
    finally:
        write(before)


@contextmanager
def hide_installed(path):
    parked = path.with_name('.' + path.name + '-ai-fixture-' + secrets.token_hex(8))
    sudo('test', '-e', path)
    sudo('mv', '-T', path, parked)
    try:
        yield
    finally:
        sudo('mv', '-T', parked, path)


def run_remaining_services(grant, *, tools_available):
    workload = r'''
import pathlib, shutil, socket, subprocess, sys, time

def curl(url):
    return subprocess.run(['/usr/bin/curl', '--fail', '--silent', '--max-time', '6',
                           '-o', '/dev/null', url]).returncode == 0

assert pathlib.Path('composer.json').is_file()
subprocess.run(['/usr/bin/git', 'status', '--short'], check=True, stdout=subprocess.DEVNULL)
assert curl('https://registry.npmjs.org/is-number/latest')
for attempt in range(30):
    if curl('http://127.0.0.1:8025/api/v1/messages'):
        break
    time.sleep(.2)
else:
    raise AssertionError('Private Mailpit unavailable')
mail_cli = shutil.which('devstack-mail')
assert bool(mail_cli) == (sys.argv[1] == 'tools')
if mail_cli:
    subprocess.run([mail_cli, 'status'], check=True, stdout=subprocess.DEVNULL)
with socket.socket(socket.AF_UNIX) as peer:
    assert peer.connect_ex('/run/programmer/browser/control.sock') != 0
'''
    sudo('/usr/bin/python3', '-I', '-S', support['SESSION_CLI'], 'start', '--agent',
         *(grant[key] for key in ('profile', 'project_id', 'generation', 'agent_id', 'session_id')),
         '--', '/usr/bin/python3', '-I', '-S', '-c', workload, 'tools' if tools_available else 'core',
         stdin=subprocess.DEVNULL, timeout=120)
    assert support['session_command']('status', grant['session_id'])['state'] == 'authorized'
    support['session_cleanup'](grant['session_id'])


def workspace_availability(panel, fixture, project, other, password):
    tools = Path('/opt/devstack-tools')
    current = tools / 'current'
    modules = (current / 'playwright/node_modules').resolve(strict=True)
    # The independent panel driver uses Playwright Core while the managed
    # Playwright package's metadata is parked.
    browser_env = {**os.environ, 'AI_FIXTURE_PASSWORD': password,
                   'AI_FIXTURE_PLAYWRIGHT': str(modules / 'playwright-core')}
    remaining = ['dependencies', 'private_mail']

    def project_state():
        snapshot = panel.snapshot()
        entry = next(item for item in snapshot['projects'] if item['id'] == project)
        grant = next(row for row in snapshot['sessions'] if row['project_id'] == project and
                     row['state'] == 'authorized')
        return entry, grant

    def request_profile(previous, services):
        return panel.request('/api/ai/profile', {
            'agent': 'local-llama-cpp', 'project': project, 'profile': 'developer',
            'previous': previous['session_id'], 'generation': secrets.token_hex(16), 'services': services,
        }, status=422)

    original = panel.profile(project, 'developer')
    state, grant = project_state()
    assert state['developer_available']
    assert state['available_services'] == grant['services'] == ['dependencies', 'browser', 'private_mail']

    sudo('test', '-L', current)
    with hide_installed(current):
        state, grant = project_state()
        assert not state['developer_available'] and state['available_services'] == []
        invalid = request_profile(original, remaining)
        assert 'Developer workspace is unavailable' in invalid['error'], invalid
        assert project_state()[1]['session_id'] == original['session_id']
        subprocess.run(['node', str(ROOT / 'ai-installed-browser.cjs'), 'unavailable-workspace', project],
                       check=True, timeout=90, env=browser_env)
        readonly = panel.profile(other, 'read-only')
        try:
            fixture.scenario = 'project-read'
            panel.available('ready')
            with installed_adapter() as adapter:
                adapter.chat(readonly)
                assert json.loads(adapter.finished(readonly, 'complete')['tools'][0]['result'])['name']
        finally:
            panel.stop(readonly)
    print('PASS E2.2 broken Tools publication refused Developer replacement, preserved its grant and allowed a real Read-only read', flush=True)

    with hide_installed(tools):
        state, _ = project_state()
        assert state['developer_available'] and state['available_services'] == remaining
        core = panel.profile(project, 'developer', original['session_id'])
        assert project_state()[1]['services'] == remaining
        run_remaining_services(core, tools_available=False)
    assert project_state()[1]['services'] == remaining
    print('PASS E2.2 without Tools, Developer completed real Git, dependency and private mail work', flush=True)

    original = panel.profile(project, 'developer', core['session_id'])
    with hide_installed(modules / 'playwright/package.json'):
        state, grant = project_state()
        assert state['developer_available'] and state['available_services'] == remaining
        assert 'browser' in grant['services']
        stale = request_profile(original, ['dependencies', 'browser'])
        assert 'unavailable' in stale['error'], stale
        assert project_state()[1]['session_id'] == original['session_id']
        subprocess.run(['node', str(ROOT / 'ai-installed-browser.cjs'), 'unavailable-browser', project],
                       check=True, timeout=150, env=browser_env)
        state, grant = project_state()
        assert state['available_services'] == grant['services'] == remaining
        run_remaining_services(grant, tools_available=True)
    state, grant = project_state()
    assert 'browser' in state['available_services'] and grant['services'] == remaining
    assert panel.stop(grant)['state'] == 'finished'
    print('PASS E2.2 with only Chromium unavailable, Developer completed real Git, dependency and private mail work', flush=True)
    print('PASS E2.2 stale browser enable refused, existing policy retained, fresh grant stayed restricted', flush=True)


def runtime(panel, fixture, project, other):
    # Root can reach the mode-0660 socket but is not the authenticated PHP peer.
    # The installed daemon rejects the connection before reading a request.
    sudo('/usr/bin/python3', '-I', '-S', '-c',
         'import json,socket; s=socket.socket(socket.AF_UNIX); s.settimeout(5); '
         's.connect("/run/devstack/control.sock"); reply=json.load(s.makefile()); '
         'assert reply == {"ok":False,"error":"Unauthorized local process"}')
    print('PASS E2.4a installed daemon rejects a non-panel Unix peer', flush=True)
    status = panel.snapshot()
    assert status['admin'] and status['agents'] == [{'id': 'local-llama-cpp', 'name': 'Lokalny llama.cpp'}]
    panel.available('loading')
    panel.available('ready')
    fixture.scenario = 'unknown-health'
    panel.available('unknown')
    fixture.scenario = 'text'
    panel.available('ready')
    row = panel.profile(project, 'developer')
    direct_chat_denied(panel, fixture, row)
    with installed_adapter() as adapter:
        exercise_adapter(panel, adapter, fixture, row, project, other)


def direct_chat_denied(panel, fixture, row):
    fixture.scenario = 'project'
    assert not marker.exists()
    calls = [
        ('ai_chat', '/api/ai/chat', chat_data(row)),
        ('ai_cancel', '/api/ai/cancel', {**session_data(row), 'response': secrets.token_hex(16)}),
        ('ai_response', f"/api/ai/response/{row['project_id']}/{row['session_id']}", None),
    ]
    for op, path, body in calls:
        assert panel.request(path, body, status=404) == {'ok': False, 'error': 'Nieznana operacja API.'}
        # Exercise the same authorized Unix peer used by the installed PHP panel.
        wire = json.dumps({'op': op, 'data': body if body is not None else session_data(row)}) + '\n'
        reply = sudo('-u', 'devstackweb', '/usr/bin/python3', '-I', '-S', '-c',
                     'import socket,sys; s=socket.socket(socket.AF_UNIX); s.settimeout(5); '
                     's.connect("/run/devstack/control.sock"); s.sendall(sys.stdin.buffer.read()); '
                     'sys.stdout.buffer.write(s.makefile("rb").readline())',
                     input=wire.encode(), capture_output=True, timeout=10).stdout
        assert json.loads(reply) == {'ok': False, 'error': 'Nieobslugiwana operacja.'}, (op, reply)
    assert not fixture.chat_requested.is_set() and not marker.exists()
    assert support['session_command']('status', row['session_id'])['state'] == 'authorized'
    print('PASS direct chat, response and cancel refused at HTTP and Unix RPC; no inference or tool run', flush=True)


@contextmanager
def historical_chat_vhost():
    # The fixture runs only in the disposable hosted VM. The old updater and
    # its auth policy require the old browser origin, not merely the old code.
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
    assert os.getuid() != 0 and Path('/proc/1/comm').read_text().strip() == 'systemd'
    directory = Path(sudo('/usr/bin/mktemp', '-d', '/var/backups/devstack-ai-chat.XXXXXXXX',
                          capture_output=True, text=True).stdout.strip())
    backup = directory / 'manager.before.conf'
    modules = [directory / name for name in ('panel_routing.py', 'project_isolation_preflight.py')]
    script = '''
from pathlib import Path
import subprocess
import sys
backup, operation = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(backup.parent))
from panel_routing import update_manager_site

changed = update_manager_site(operation, backup)
if operation == 'legacy-site' and not changed:
    raise ValueError('The fixture must start with private Runner ingress.')
subprocess.run(['/usr/sbin/nginx', '-t'], check=True, timeout=15)
subprocess.run(['/usr/bin/systemctl', 'reload', 'nginx'], check=True, timeout=15)
'''
    def route(operation):
        sudo('/usr/bin/python3', '-I', '-S', '-B', '-c', script, backup, operation, timeout=40)

    try:
        # Keep the known installed helper available for failure cleanup even
        # while the older release (which has no such helper) is installed.
        for module in modules:
            sudo('/usr/bin/install', '-m', '0600', Path('/opt/devstack/daemon') / module.name, module)
        route('legacy-site')
        yield backup
    finally:
        if subprocess.run(['sudo', '/usr/bin/test', '-f', str(backup)], check=False).returncode == 0:
            route('restore-site')
        sudo('/usr/bin/rm', '-f', '--', backup, *modules)
        sudo('/usr/bin/rmdir', '--', directory)


def exact_chat_upgrade(panel, project, password):
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    source = ROOT.parent
    target = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    assert target != CHAT_ENABLED_BASE
    subprocess.run(['git', 'merge-base', '--is-ancestor', CHAT_ENABLED_BASE, target], cwd=source, check=True)
    checkout = support['DEV_SOURCE']
    assert not checkout.exists() and not checkout.is_symlink()

    def installed_revision(expected):
        record = json.loads(sudo('cat', '/opt/devstack/core-release.json', capture_output=True).stdout)
        assert (record['source'], record['revision']) == ('git', expected), record

    def build(revision):
        subprocess.run(['git', 'switch', '--detach', revision], cwd=checkout, check=True)
        subprocess.run(['bash', 'scripts/build-frontend.sh'], cwd=checkout, check=True, timeout=180)
        subprocess.run(['python3', 'scripts/core-release.py', 'verify-revision', revision], cwd=checkout, check=True)

    def apply(revision):
        result = subprocess.run(['sudo', 'bash', 'scripts/apply-update.sh', '--expected-sha', revision],
                                cwd=checkout, capture_output=True, text=True, timeout=120)
        print(result.stdout + result.stderr, end='', flush=True)
        return result

    def apply_historical():
        unit = '/etc/systemd/system/devstackd.service'
        tracked = 'scripts/devstackd.service'
        current = subprocess.check_output(['git', 'show', f'{target}:{tracked}'], cwd=source)
        historical = subprocess.check_output(['git', 'show', f'{CHAT_ENABLED_BASE}:{tracked}'], cwd=source)
        flags = (b'NotifyAccess=main\n', b'WatchdogSec=180s\n', b'WatchdogSignal=SIGKILL\n')
        assert all(current.splitlines(keepends=True).count(line) == 1 for line in flags)
        assert b''.join(line for line in current.splitlines(keepends=True) if line not in flags) == historical

        def verify_unit(expected):
            sudo('test', '-f', unit)
            sudo('test', '!', '-L', unit)
            assert sudo('stat', '-c', '%u:%g:%a:%h', unit, capture_output=True).stdout == b'0:0:644:1\n'
            assert sudo('cat', unit, capture_output=True).stdout == expected
            assert sudo('systemctl', 'show', '-p', 'FragmentPath', '--value', 'devstackd.service',
                        capture_output=True).stdout.strip() == unit.encode()

        def replace_unit(content):
            temp = sudo('mktemp', '/etc/systemd/system/.devstackd-chat-ci.XXXXXXXX',
                        capture_output=True, text=True).stdout.strip()
            try:
                sudo('tee', temp, input=content, capture_output=True)
                sudo('chmod', '0644', temp)
                sudo('mv', '-T', '--', temp, unit)
            finally:
                sudo('rm', '-f', '--', temp)
            sudo('systemctl', 'daemon-reload')

        verify_unit(current)
        assert sudo('cat', '/opt/devstack/' + tracked, capture_output=True).stdout == current
        assert sudo('systemctl', 'show', '-p', 'DropInPaths', '--value', 'devstackd.service',
                    capture_output=True).stdout.strip() == b''
        try:
            replace_unit(historical)
            verify_unit(historical)
            apply(CHAT_ENABLED_BASE).check_returncode()
        except BaseException:
            installed_revision(target)
            observed = sudo('cat', unit, capture_output=True).stdout
            if observed == historical:
                verify_unit(historical)
                replace_unit(current)
            verify_unit(current)
            sudo('systemctl', 'start', 'devstackd.service')
            raise

    installed_revision(target)
    assert panel.browser_status(legacy_base, '/api/session') == 404
    print(f'Checking exact direct-chat upgrade {CHAT_ENABLED_BASE} -> {target}', flush=True)
    subprocess.run(['git', 'worktree', 'add', '--detach', str(checkout), CHAT_ENABLED_BASE], cwd=source, check=True)
    with ExitStack() as cleanup:
        cleanup.callback(subprocess.run, ['git', 'worktree', 'remove', '--force', str(checkout)],
                         cwd=source, check=True)
        build(CHAT_ENABLED_BASE)
        private_before = cleanup.enter_context(historical_chat_vhost())
        apply_historical()
        installed_revision(CHAT_ENABLED_BASE)
        legacy = Panel(legacy_base)
        legacy.login(password)
        build(target)

        with serve_fixture(scenario='paced-text') as fixture, endpoint(fixture.server_address[1]):
            legacy.available('ready')
            assert legacy.snapshot()['admin'] and not marker.exists()
            prior = legacy.profile(project, 'developer')
            stale_body = chat_data(prior)
            response_path = f"/api/ai/response/{project}/{prior['session_id']}"
            accepted = legacy.request('/api/ai/chat', stale_body)
            assert accepted['state'] == 'accepted' and fixture.stream_started.wait(5)
            assert legacy.request(response_path)['state'] == 'streaming'

            blocked = apply(target)
            assert blocked.returncode and 'could not be confirmed idle' in blocked.stderr, blocked
            installed_revision(CHAT_ENABLED_BASE)
            assert legacy.request(response_path)['state'] == 'streaming'
            cancel_body = {**session_data(prior), 'response': accepted['response_id']}
            assert legacy.request('/api/ai/cancel', cancel_body)['state'] == 'cancelled'
            assert fixture.disconnected.wait(5)
            assert support['session_command']('status', prior['session_id'])['state'] == 'authorized'
            closed = legacy.stop(prior)
            assert closed['state'] == 'finished' and closed['reason'] == 'stopped'
            support['session_cleanup'](prior['session_id'])
            before_swap = support['session_command']('status', prior['session_id'])
            assert (before_swap['session_id'], before_swap['state'], before_swap['reason']) == (
                prior['session_id'], 'finished', 'stopped')

            fixture.chat_requested.clear()
            fixture.scenario = 'project'
            apply(target).check_returncode()
            installed_revision(target)
            # Verify cutover before cleanup can restore the historical fixture's snapshot.
            sudo('/usr/bin/cmp', '-s', '--', private_before, manager_site)
            assert legacy.browser_status(legacy_base, '/') == 404
            assert legacy.browser_status(legacy_base, '/api/session') == 404
            subprocess.run(['/usr/bin/python3', '-I', '-B', '-c',
                            "import sys; sys.path.insert(0, '/opt/devstack/daemon'); "
                            "from paperclip_native_exec import require_local_prp_name; require_local_prp_name()"],
                           check=True, timeout=10)
            # The historical and canonical cookie jars are not shared. The
            # canonical client that logged in before the fixture retains its session.
            assert panel.snapshot()['admin'], 'The canonical client should retain its authenticated session'
            for path, body in [('/api/ai/chat', stale_body), ('/api/ai/cancel', cancel_body), (response_path, None)]:
                assert panel.request(path, body, status=404) == {'ok': False, 'error': 'Nieznana operacja API.'}
            after_swap = support['session_command']('status', prior['session_id'])
            assert after_swap == before_swap, (before_swap, after_swap)

            fresh = Panel()
            fresh.login(password)
            assert fresh.snapshot()['admin']
            fresh.available('ready')
            row = fresh.profile(project, 'developer')
            assert row['state'] == 'authorized'
            # Bind the same legacy payload to a live grant. Refusal must not
            # depend on the old session having ended before the swap.
            assert panel.request('/api/ai/chat', {**stale_body, 'session': row['session_id']}, status=404) == {
                'ok': False, 'error': 'Nieznana operacja API.'}
            assert not fixture.chat_requested.is_set() and not marker.exists()
            stopped = fresh.stop(row)
            assert (stopped['session_id'], stopped['state'], stopped['reason']) == (row['session_id'], 'finished', 'stopped')
            support['session_cleanup'](row['session_id'])
            row = fresh.profile(project, 'read-only')
            assert fresh.profile(project, 'none', row['session_id'])['state'] == 'revoked'
            assert support['session_command']('status', row['session_id'])['reason'] == 'revoked'
            support['session_cleanup'](row['session_id'])
    print(f'PASS installed AI upgrade {CHAT_ENABLED_BASE} -> {target}: idle guard, terminal receipt, '
          'stale requests refused before inference or tools, and fresh grant, stop and revoke', flush=True)


def exercise_adapter(panel, adapter, fixture, row, project, other):
    assert adapter.chat({**row, 'project_id': other}, rejected=True) == 'No matching local agent session'
    fixture.scenario = 'paced-text'
    adapter.chat(row)
    until(lambda: adapter.response(row)['text'] == 'Hello')
    assert adapter.response(row)['state'] == 'streaming'
    fixture.release_finish.set()
    assert adapter.finished(row, 'complete')['text'] == 'Hello from the fixture.'
    for scenario, expected in [('text', 'complete'), ('model-error', 'failed'), ('malformed', 'failed'),
                               ('aborted', 'failed'), ('timeout', 'failed'), ('tool', 'failed')]:
        fixture.scenario = scenario
        adapter.chat(row)
        reply = adapter.finished(row, expected)
        if scenario == 'text':
            assert reply['text'] == 'Hello from the fixture.' and not reply['tools']
        if scenario == 'timeout':
            assert reply['error'] == 'io_timeout', reply
    fixture.scenario = 'slow'
    fixture.disconnected.clear()
    fixture.stream_started.clear()
    first = adapter.chat(row)['response_id']
    assert fixture.stream_started.wait(5) and adapter.response(row)['state'] == 'streaming'
    assert adapter.cancel(row, first)['response_id'] == first
    assert adapter.finished(row, 'cancelled') and fixture.disconnected.wait(4)
    assert support['session_command']('status', row['session_id'])['state'] == 'authorized'
    fixture.scenario = 'paced-text'
    fixture.release_finish.clear()
    successor = adapter.chat(row)['response_id']
    assert first != successor
    assert adapter.cancel(row, first, rejected=True) == 'Selected response is no longer active'
    assert adapter.response(row)['state'] == 'streaming'
    fixture.release_finish.set()
    assert adapter.finished(row, 'complete')['response_id'] == successor
    print('PASS E2.4a delayed cancel refused while successor response completed on the same grant', flush=True)
    print('PASS E2.4a installed discovery, streamed text, model/protocol errors, timeout and transport cancellation', flush=True)

    sibling = support['session_command']('grant', 'developer', other, secrets.token_hex(16), 'unaffected')
    sibling_proc = subprocess.Popen(['sudo', '/usr/bin/python3', '-I', '-S', support['SESSION_CLI'], 'start', '--agent',
                                     *(sibling[key] for key in ('profile', 'project_id', 'generation', 'agent_id', 'session_id')),
                                     '--', '/usr/bin/sleep', '900'], stdin=subprocess.DEVNULL)
    def sibling_running():
        return sibling_proc.poll() is None and support['session_command']('status', sibling['session_id'])['state'] == 'running'
    try:
        until(sibling_running, timeout=100)
        assert not marker.exists()
        fixture.scenario = 'paced-text'
        fixture.release_finish.clear()
        sudo('env', 'DEVSTACK_E2E_ISOLATED=1', '/usr/bin/python3', '-I', '-S', helper,
             'cancel', row['session_id'], sibling['session_id'], timeout=30)
        assert sibling_running()
        # A controlled reader deliberately delays closing this fixture grant.
        # It holds only the existing shared permit lock used by inference.
        permit = Path('/run/devstack-agent-permits') / (project + '.local-llama-cpp.permit')
        receipt = permit.with_suffix('.withdrawn')
        reader = subprocess.Popen(['sudo', '/usr/bin/python3', '-I', '-S', '-c',
                                   'import fcntl,sys; f=open(sys.argv[1],"rb"); fcntl.flock(f,fcntl.LOCK_SH); '
                                   'print("ready",flush=True); sys.stdin.buffer.read(1)', str(permit)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            assert select.select([reader.stdout], [], [], 5)[0] and reader.stdout.readline() == b'ready\n'
            for _ in range(2):
                panel.request('/api/ai/stop', {'project': project, 'session': row['session_id']}, status=422)
                assert support['session_command']('status', row['session_id'], success=False)['state'] == 'recovery_required'
                sudo('test', '-f', receipt)
                assert sibling_running()
        finally:
            reader.stdin.close()
            reader.wait(timeout=5)
            reader.stdout.close()
        sudo('env', 'DEVSTACK_E2E_ISOLATED=1', '/usr/bin/python3', '-I', '-S', helper,
             'boot', row['session_id'], timeout=30)
        assert panel.stop(row)['state'] == 'finished' and sibling_running()
        sudo('test', '!', '-e', receipt)
        row = panel.profile(project, 'developer')
        print('PASS E2.4a two withdrawals retained the exact busy receipt until reader release, sibling stayed running', flush=True)
        for action in ('stop', 'revoke'):
            fixture.scenario = 'late-project'
            for event in (fixture.tool_deltas, fixture.release_finish, fixture.late_finish):
                event.clear()
            adapter.chat(row)
            assert fixture.tool_deltas.wait(5)
            if action == 'stop':
                assert panel.stop(row)['state'] == 'finished'
            else:
                assert panel.profile(project, 'none', row['session_id'])['state'] == 'revoked'
            adapter.chat(row, rejected=True)
            row = panel.profile(project, 'developer')
            fixture.release_finish.set()
            assert fixture.late_finish.wait(5)
            assert not marker.exists() and sibling_running()
        print('PASS E2.4a both pending withdrawals, late fixture finishes, stale dispatch refused and sibling running', flush=True)

        row = panel.profile(project, 'read-only', row['session_id'])
        fixture.scenario = 'project'
        adapter.chat(row)
        adapter.finished(row, 'failed')
        assert not marker.exists()
        fixture.scenario = 'project-read'
        for _ in range(2):
            adapter.chat(row)
            read = adapter.finished(row, 'complete')
            assert json.loads(read['tools'][0]['result'])['name']
            assert support['session_command']('status', row['session_id'])['state'] == 'authorized'
        print('PASS E2.4a repeated managed RO source reads and refused write batch', flush=True)

        row = panel.profile(project, 'developer', row['session_id'])
        fixture.scenario = 'project'
        adapter.chat(row)
        work = adapter.finished(row, 'complete')
        assert [item['tool'] for item in work['tools']] == ['project_write', 'project_read', 'project_build',
                                                             'project_test', 'project_browser']
        assert marker.read_text() == work['tools'][1]['result'] and (project_path / 'public/build/manifest.json').is_file()
        print('PASS E2.4a installed Developer model tools edited and read Laravel source, built assets, ran PHP tests and opened managed Chromium', flush=True)
        support['session_cleanup'](row['session_id'])
        fixture.scenario = 'project-read'
        adapter.chat(row)
        assert json.loads(adapter.finished(row, 'complete')['tools'][0]['result'])['name']
        assert support['session_command']('status', row['session_id'])['state'] == 'authorized'
        print('PASS E2.2 second model tool response used the same Developer grant', flush=True)

        package = project_path / 'package.json'
        original = package.read_bytes()
        script = project_path / '.programmer/ai-build-check.cjs'
        started = project_path / '.programmer/ai-in-build'
        delayed = project_path / '.programmer/ai-after-build'
        try:
            data = json.loads(original)
            data['scripts']['build'] = 'node .programmer/ai-build-check.cjs && ' + data['scripts']['build']
            package.write_text(json.dumps(data))
            script.write_text("const fs=require('fs');fs.writeFileSync('.programmer/ai-in-build','1');"
                              "setTimeout(()=>fs.writeFileSync('.programmer/ai-after-build','1'),15000)")
            fixture.scenario = 'project'
            for action in ('stop', 'revoke'):
                adapter.chat(row)
                def in_build():
                    work = adapter.response(row)
                    assert work['state'] in ('streaming', 'executing'), (action, work['state'], work['error'])
                    return started.exists() and work['state'] == 'executing'
                until(in_build, timeout=90)
                if action == 'stop':
                    assert panel.stop(row)['state'] == 'finished'
                else:
                    assert panel.profile(project, 'none', row['session_id'])['state'] == 'revoked'
                support['session_cleanup'](row['session_id'])
                adapter.finished(row, 'failed')
                assert sibling_running()
                started.unlink()
                if action == 'stop':
                    row = panel.profile(project, 'developer')
            time.sleep(15.5)
            assert not delayed.exists()
            print('PASS E2.4a active stop and revoke synchronously removed runtime resources and prevented later writes', flush=True)
        finally:
            package.write_bytes(original)
            script.unlink(missing_ok=True)
            started.unlink(missing_ok=True)
            delayed.unlink(missing_ok=True)
    finally:
        support['session_command']('stop', sibling['session_id'])
        sibling_proc.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('gate', choices=('runtime', 'panel'))
    gate = parser.parse_args().gate
    assert os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted' and os.getuid() != 0
    assert project_path.is_dir() and Path('/proc/1/comm').read_text().strip() == 'systemd'
    registry = json.loads(sudo('cat', support['REGISTRY'], capture_output=True).stdout)
    project, other = (registry[key]['project_id'] for key in ('programmer-livewire', 'programmer-neighbor'))
    password = secrets.token_urlsafe(24)
    try:
        with serve_fixture(loading_checks=2, slow_delay=3) as fixture, endpoint(fixture.server_address[1]):
            panel = Panel()
            assert panel.snapshot()['admin'] is False
            payload = {'project': project, 'profile': 'developer', 'previous': None, 'generation': secrets.token_hex(16)}
            panel.request('/api/ai/profile', payload, status=403)
            if gate == 'panel':
                subprocess.run(['node', str(ROOT / 'ai-installed-browser.cjs'), 'passwordless', project],
                               check=True, timeout=90)
            sudo('php', '/opt/devstack/scripts/configure-auth.php', '--password',
                 input=(password + '\n' + password + '\n').encode(), stdout=subprocess.DEVNULL)
            panel.request('/api/ai/profile', payload, status=401)
            panel.login(password)
            for headers in ({'Origin': 'https://wrong.invalid'}, {'X-CSRF-Token': 'invalid'}):
                panel.request('/api/ai/profile', payload, status=403, headers=headers)
            if gate == 'runtime':
                exact_chat_upgrade(panel, project, password)
                runtime(panel, fixture, project, other)
            else:
                workspace_availability(panel, fixture, project, other, password)
                subprocess.run(['node', str(ROOT / 'ai-installed-browser.cjs'), 'authenticated', project],
                               check=True, timeout=300, env={**os.environ, 'AI_FIXTURE_PASSWORD': password})
            verify_offline(panel, fixture, diagnose=(
                gate == 'runtime' and os.environ.get('PROGRAMMER_TOOLS_MODE') == 'upgrade'))
            if gate == 'panel':
                subprocess.run(['node', str(ROOT / 'ai-installed-browser.cjs'), 'offline', project],
                               check=True, timeout=90, env={**os.environ, 'AI_FIXTURE_PASSWORD': password})
            print('PASS installed fixture unreachable after listener shutdown', flush=True)
    finally:
        support['session_command']('grant', 'none', project, 'local-llama-cpp')
        sudo('php', '/opt/devstack/scripts/configure-auth.php', '--no-password', '--i-understand-local-risk',
             stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
