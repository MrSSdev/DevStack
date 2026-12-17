"""Real acceptance of the installed isolated HTTPS and Mailpit integration."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import traceback
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

SLUG = 'isolation-livewire'
SIBLING = 'isolation-sibling'
BASE = f'https://{SLUG}.test'
PROJECTS = Path.home() / 'projects'
PROJECT = PROJECTS / SLUG
DEV_SOURCE = PROJECTS / 'devstack-source'
REGISTRY = '/var/lib/devstack/projects.json'
PILOT = '/opt/devstack/daemon/project_pilot.py'
SESSION_CLI = '/opt/devstack/daemon/project_executor_sessions.py'
SESSION_ROOT = Path('/var/lib/devstack/executor-sessions')
ROLLBACK_CLI = '/opt/devstack/scripts/apply-update.sh'
BASELINE_BACKUPS = Path('/var/backups/devstack')
HELPER_UNIT = '/etc/systemd/system/devstackd.service'
CACHE_DIRS = ('/opt/devstack/daemon/__pycache__', '/opt/devstack/framework-installers/__pycache__')
LEGACY_CACHE_MODULES = (
    'daemon/project_pilot.py', 'daemon/project_isolation_preflight.py', 'daemon/project_idmap.py',
    'daemon/project_mounts.py', 'daemon/project_access.py', 'daemon/project_data_views.py',
    'daemon/project_runtime.py', 'daemon/project_http.py', 'daemon/project_lifecycle.py',
    'daemon/project_runtime_identity.py', 'framework-installers/common.py',
)
FIXTURE_A, FIXTURE_B = 'executor-accept-a', 'executor-accept-b'
SUBJECT = 'DevStack isolated smoke ' + secrets.token_hex(8)
CA = '/usr/local/share/ca-certificates/devstack-activation.crt'
REGISTERED_EXECUTOR = Path(__file__).with_name('project-executor-registered-smoke.py').resolve()

RPC_CLIENT = '''
import socket, sys
with socket.socket(socket.AF_UNIX) as conn:
    conn.settimeout(35)
    conn.connect('/run/devstack/control.sock')
    conn.sendall(sys.stdin.buffer.read() + b'\\n')
    sys.stdout.buffer.write(conn.makefile('rb').readline())
'''

BLADE = '''
<!DOCTYPE html>
<html lang="en">
<head>
    <meta name="csrf-token" content="{{ csrf_token() }}">
    <meta name="session-cookie" content="{{ config('session.cookie') }}">
    @vite(['resources/css/app.css', 'resources/js/app.js'])
    @fluxAppearance
    @livewireStyles
</head>
<body>
    <h1>Isolation acceptance</h1>
    <livewire:isolation-counter />
    @livewireScripts
    @fluxScripts
</body>
</html>
'''

LIVEWIRE = r'''<?php

namespace App\Livewire;

use Illuminate\Support\Facades\DB;
use Livewire\Component;

class IsolationCounter extends Component
{
    public string $proof = 'waiting';

    public function increment(): void
    {
        abort_unless(session('isolated-proof') === 'session-persisted', 409);
        DB::statement('CREATE TABLE IF NOT EXISTS isolation_proof (n INTEGER)');
        DB::table('isolation_proof')->insert(['n' => 7]);
        $this->proof = 'incremented-' . DB::table('isolation_proof')->sum('n');
    }

    public function render()
    {
        return view('livewire.isolation-counter');
    }
}
'''

ROUTES = r'''

\Illuminate\Support\Facades\Route::get('/isolation-proof', function () {
    session(['isolated-proof' => 'session-persisted']);
    return view('isolation-proof');
});

\Illuminate\Support\Facades\Route::get('/isolation-redirect', function () {
    return redirect()->route('home');
});

\Illuminate\Support\Facades\Route::post('/isolation-upload', function (\Illuminate\Http\Request $request) {
    abort_unless(session('isolated-proof') === 'session-persisted', 409);
    return response()->json(['file' => $request->file('upload')->storeAs('', 'fixture.txt', 'public')]);
});

\Illuminate\Support\Facades\Route::get('/isolation-probe', function (\Illuminate\Http\Request $request) {
    $reachable = [];
    foreach ([80, 443, 3306, 6379, 8025] as $port) {
        $connection = @fsockopen('127.0.0.1', $port, $errno, $error, 0.3);
        $reachable[$port] = (bool) $connection;
        if ($connection) fclose($connection);
    }
    return response()->json([
        'uid' => posix_geteuid(),
        'request_uri' => $_SERVER['REQUEST_URI'],
        'scheme' => $request->getScheme(),
        'host' => $request->getHost(),
        'forwarded' => $request->header('X-Forwarded-For'),
        'reachable' => $reachable,
        'sibling' => file_exists(dirname(base_path()) . '/isolation-sibling/public/index.php'),
        'control' => file_exists('/run/devstack/control.sock'),
        'writable_source' => is_writable(base_path('routes/web.php')),
    ], 200, $request->boolean('accel') ? ['X-Accel-Redirect' => '/isolation-hidden'] : []);
});

\Illuminate\Support\Facades\Route::get('/isolation-mail', function (\Illuminate\Http\Request $request) {
    abort_unless(config('mail.default') === 'smtp' && config('mail.mailers.smtp.host') === '127.0.0.1'
        && (int) config('mail.mailers.smtp.port') === 1025, 409);
    $subject = $request->query('subject');
    \Illuminate\Support\Facades\Mail::raw('Laravel over private SMTP', function ($message) use ($subject) {
        $message->to('isolation@example.test')->subject($subject . ' Laravel');
    });
    return response()->json(['sendmail' => mail('isolation@example.test', $subject . ' PHP',
        'PHP mail over private SMTP', 'From: hello@isolation-livewire.test')]);
});

\Illuminate\Support\Facades\Route::get('/isolation-smtp-state', function () {
    $connection = @fsockopen('127.0.0.1', 1025, $errno, $error, 2);
    if (!$connection) return 'unavailable';
    stream_set_timeout($connection, 2);
    $banner = fgets($connection);
    fclose($connection);
    return str_starts_with((string) $banner, '220 ') ? 'ready' : 'unavailable';
});
'''

SIBLING_PHP = r'''<?php
$client = @fsockopen('127.0.0.1', 1025, $errno, $error, 1);
echo json_encode(['uid' => posix_geteuid(), 'smtp' => (bool) $client]);
'''


def run(*args, check=True, timeout=90, **kwargs):
    return subprocess.run(args, text=True, capture_output=True, check=check,
                          timeout=timeout, **kwargs)


def until(call, *, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = call()
        if result:
            return result
        time.sleep(0.25)
    raise AssertionError('Expected state did not become ready')


def rpc(op, *, success=True, **payload):
    result = run('sudo', '-u', 'devstackweb', '/usr/bin/python3', '-I', '-c', RPC_CLIENT,
                 input=json.dumps({'op': op, 'data': payload}))
    reply = json.loads(result.stdout)
    assert reply['ok'] == success, reply
    return reply['result'] if success else reply['error']


def pilot(action, slug=SLUG, *, success=True):
    result = run('sudo', '/usr/bin/python3', '-I', PILOT, action, slug, check=False, timeout=120)
    assert (result.returncode == 0) == success, (action, result.stdout, result.stderr)
    return json.loads(result.stdout) if success else result.stderr


def registry():
    return json.loads(run('sudo', 'cat', REGISTRY).stdout)


def read_status(path='/', *, slug=SLUG, headers=()):
    return read_https(f'https://{slug}.test{path}', headers=headers)


def read_https(url, *, headers=()):
    args = ['curl', '--silent', '--show-error', '--noproxy', '*', '--cacert', CA,
            '--max-time', '12', '-w', '\n%{http_code}']
    for header in headers:
        args += ['-H', header]
    response = run(*args, url, check=False)
    if response.returncode:
        return 0, response.stderr
    body, status = response.stdout.rsplit('\n', 1)
    return int(status), body


def http(path='/', *, slug=SLUG, headers=()):
    code, text = read_status(path, slug=slug, headers=headers)
    assert code == 200, (path, code, text[-3000:])
    return text


def wait_http(path='/', *, slug=SLUG):
    # A newly created vhost may briefly present the previous worker's
    # default certificate before Nginx applies its asynchronous reload.
    response = None

    def ready():
        nonlocal response
        response = read_status(path, slug=slug)
        return response if response[0] == 200 else None

    try:
        return until(ready)[1]
    except AssertionError:
        raise AssertionError((slug, path, response)) from None


def mailpit(path='/messages', *, ids=None):
    data = json.dumps({'IDs': ids}).encode() if ids is not None else None
    request = Request('http://127.0.0.1:8025/api/v1' + path, data=data,
                      method='DELETE' if ids is not None else 'GET',
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=5) as response:
        body = response.read()
    return json.loads(body) if ids is None else None


def test_messages():
    return [message for message in mailpit()['messages'] or []
            if message['Subject'] in (SUBJECT + ' Laravel', SUBJECT + ' PHP')]


def install_routes():
    with (PROJECT / 'routes/web.php').open('a') as stream:
        stream.write(ROUTES)
    (PROJECT / 'app/Livewire').mkdir(exist_ok=True)
    (PROJECT / 'app/Livewire/IsolationCounter.php').write_text(LIVEWIRE)
    (PROJECT / 'resources/views/isolation-proof.blade.php').write_text(BLADE)
    views = PROJECT / 'resources/views/livewire'
    views.mkdir(exist_ok=True)
    (views / 'isolation-counter.blade.php').write_text('''
        <div><flux:button wire:click="increment">Increment</flux:button>
        <span id="isolation-count">{{ $proof }}</span></div>
    ''')
    (PROJECT / 'storage/app/public').mkdir(exist_ok=True, parents=True)
    if not (PROJECT / 'public/storage').is_symlink():
        run('php', 'artisan', 'storage:link', cwd=PROJECT)


def browser_acceptance():
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=os.environ['DEVSTACK_CHROMIUM'])
        page = browser.new_page()
        page.context.route(re.compile(r'^https?://(?!isolation-livewire\.test(?:/|$))'),
                           lambda route: route.abort())
        home = page.goto(BASE)
        assert home.ok, home.status
        responses = []
        page.on('response', lambda response: responses.append(response))
        fixture = page.goto(BASE + '/isolation-proof')
        assert fixture.ok, fixture.status
        expect(page.get_by_role('heading', name='Isolation acceptance')).to_be_visible()
        with page.expect_response(lambda r: r.request.method == 'POST'
                                  and 'livewire' in urlparse(r.url).path) as update:
            page.get_by_role('button', name='Increment').click()
        assert update.value.ok, update.value.text()
        expect(page.locator('#isolation-count')).to_have_text('incremented-7')
        session_cookie = page.locator('meta[name=session-cookie]').get_attribute('content')
        assert session_cookie and any(cookie['name'] == session_cookie and cookie['httpOnly']
                                      for cookie in page.context.cookies())
        assets = [(urlparse(response.url).path, response.status) for response in responses]
        assert any('/build/assets/' in path and status == 200 for path, status in assets), assets
        assert any('/flux/' in path and path.endswith('.js') and status == 200
                   for path, status in assets), assets
        upload = page.evaluate('''async () => {
            const data = new FormData();
            data.append('upload', new File(['upload-proof'], 'proof.txt', {type: 'text/plain'}));
            const token = document.querySelector('meta[name=csrf-token]').content;
            const response = await fetch('/isolation-upload', {
                method: 'POST', headers: {'X-CSRF-TOKEN': token}, body: data,
            });
            return [response.status, await response.text()];
        }''')
        assert upload[0] == 200, upload
        assert json.loads(upload[1]) == {'file': 'fixture.txt'}
        asset = page.evaluate('''async () => {
            const response = await fetch('/storage/fixture.txt');
            return [response.status, await response.text()];
        }''')
        assert asset == [200, 'upload-proof'], asset
        browser.close()
    assert (PROJECT / 'storage/app/public/fixture.txt').stat().st_uid == os.getuid()
    run('php', '-r', '''
$db = new PDO("sqlite:database/database.sqlite");
if ((int)$db->query("SELECT sum(n) FROM isolation_proof")->fetchColumn() !== 7) exit(1);
$db->exec("INSERT INTO isolation_proof VALUES (3)");
''', cwd=PROJECT)


def create(slug, *, laravel=False, starter_kit='livewire', local_mail=None, https=True):
    return rpc('create', slug=slug, domain=slug + '.test', name=slug, webroot='public',
               database=False, https=https, local_mail=laravel if local_mail is None else local_mail,
               engine='laravel' if laravel else 'none',
               starter_kit=starter_kit if laravel else 'none', installer_options={})


def delete(slug):
    rpc('delete_project', slug=slug, confirmation=slug, delete_database=False)


def registered_executor(mode, project_id, generation):
    result = run('sudo', 'env', 'GITHUB_ACTIONS=true', 'RUNNER_ENVIRONMENT=github-hosted',
                 '/usr/bin/python3', '-I', str(REGISTERED_EXECUTOR), mode, project_id, generation,
                 check=False, timeout=160)
    print(result.stdout, end='', flush=True)
    assert result.returncode == 0, result.stderr


def panel_origin(*, legacy=False):
    return 'https://devstack.test' if legacy else 'https://devstack.local'


def wait_manager(*, legacy=False):
    # Historical fixtures opt in explicitly; never fall back from the active panel.
    url = panel_origin(legacy=legacy) + '/api/session'
    status = 0

    def dashboard():
        nonlocal status
        status, _ = read_https(url)
        return status == 200
    try:
        until(dashboard)
    except AssertionError:
        raise AssertionError(f'{url} did not become ready (last HTTP status: {status or "unavailable"})') from None
    # The static dashboard may be available before the helper socket.
    def ready():
        try:
            rpc('status')
            return True
        except (subprocess.SubprocessError, AssertionError, json.JSONDecodeError):
            return False
    until(ready)


def session_command(*args, success=True):
    proc = run('sudo', '/usr/bin/python3', '-I', '-S', SESSION_CLI, *args,
               check=False, timeout=60)
    if success is not None:
        assert (proc.returncode == 0) == success, (args[0], proc.stdout, proc.stderr)
    return json.loads(proc.stdout) if proc.stdout else proc.stderr


def session_running(sid):
    result = session_command('status', sid)
    return result if result['state'] == 'running' else None


def session_ended(sid):
    receipt = session_command('status', sid, success=None)
    assert isinstance(receipt, dict), receipt
    return receipt if receipt['state'] in ('finished', 'failed', 'recovery_required') else None


def executor_unit(sid):
    return 'devstack-executor-session-' + sid + '.service'


def session_cleanup(sid):
    unit = executor_unit(sid)
    assert not Path('/run', unit.removesuffix('.service')).exists()
    assert not any('/run/' + unit.removesuffix('.service') in line
                   for line in Path('/proc/self/mountinfo').read_text().splitlines())
    active = run('systemctl', 'is-active', unit, check=False)
    assert active.stdout.strip() in ('inactive', 'failed'), active
    assert run('sudo', 'test', '!', '-e', str(SESSION_ROOT / ('session-' + sid) / 'output')).returncode == 0


def check_missing_session_state(slugs, ids, grant, dispatch, unavailable):
    a, b = slugs
    boot = Path('/run/devstack-agent-permits')

    def permission(entry):
        return str(boot / (entry['project_id'] + '.' + entry['agent_id'] + '.permit'))

    def active(entry):
        return run('systemctl', 'is-active', '--quiet', executor_unit(entry['session_id']),
                   check=False).returncode == 0

    def fault_stop(sid, path):
        # Only this CLI sees the invalid control file. All systemd and boot
        # evidence, including the unaffected project's live worker, is real.
        script = 'mount --bind /dev/null "$1" || exit 90; shift; exec /usr/bin/python3 -I -S "$@"'
        result = run('sudo', 'unshare', '--mount', '--propagation', 'private', '/bin/sh', '-c',
                     script, 'unavailable-control', str(path), SESSION_CLI, 'stop', sid, check=False)
        assert result.returncode == 2 and not result.stdout and 'DevStack executor:' in result.stderr, result

    ancestor = grant(a, 'developer', 'exact-stop')
    parked = grant(a, 'read-only', 'exact-stop')
    live = grant(a, 'developer', 'live-stop')
    sibling = grant(b, 'read-only', 'exact-stop')
    for entry in (live, sibling):
        dispatch(entry)
        until(lambda: session_running(entry['session_id']))
    journal = SESSION_ROOT / 'journal.json'
    fault_stop(ancestor['session_id'], journal)
    assert session_command('status', parked['session_id'])['state'] == 'authorized'
    fault_stop(live['session_id'], journal)
    assert not active(live)
    unavailable(live)
    fault_stop(parked['session_id'], SESSION_ROOT.parent / 'project-operations.lock')
    unavailable(parked)
    assert active(sibling) and session_running(sibling['session_id'])
    assert session_command('stop', sibling['session_id'])['state'] == 'finished'
    for entry in (live, parked):
        assert session_command('status', entry['session_id'])['reason'] == 'revoked'
    print('PASS: exact stop with unreadable journal or inaccessible registry lock, independent live '
          'grant preserved, old session ID cannot withdraw its parked successor', flush=True)

    parked = {slug: grant(slug, 'read-only', 'missing-parked') for slug in slugs}
    running = {slug: grant(slug, 'developer', 'missing-live') for slug in slugs}
    for entry in running.values():
        dispatch(entry)
        until(lambda: session_running(entry['session_id']))

    # Stop the periodic observer so the scoped CLI is the first observer of
    # the missing directory. Restart the actual daemon during the same outage.
    saved = SESSION_ROOT.with_name('acceptance-saved-' + secrets.token_hex(16))
    foreign = executor_unit(secrets.token_hex(16))
    run('sudo', 'systemctl', 'stop', 'devstackd')
    try:
        run('sudo', 'systemd-run', '--quiet', '--collect', '--unit=' + foreign, '/usr/bin/sleep', '120')
        run('sudo', 'mv', '-T', str(SESSION_ROOT), str(saved))
        try:
            assert 'journal missing' in pilot('restart', a, success=False)
            assert not active(running[a]) and active(running[b])
            run('systemctl', 'is-active', '--quiet', foreign)
            for entry in (parked[a], running[a]):
                run('sudo', 'test', '!', '-e', permission(entry))
                run('sudo', 'test', '-f', permission(entry).removesuffix('.permit') + '.withdrawn')
            for entry in (parked[b], running[b]):
                run('sudo', 'test', '-f', permission(entry))
            run('sudo', 'systemctl', 'start', 'devstackd')
            wait_manager()
            assert not active(running[b])
            for entry in (parked[b], running[b]):
                run('sudo', 'test', '!', '-e', permission(entry))
                run('sudo', 'test', '-f', permission(entry).removesuffix('.permit') + '.withdrawn')
            run('systemctl', 'is-active', '--quiet', foreign)
            run('sudo', 'systemctl', 'stop', foreign)
            # All workers are gone now. Durable state is still unaccounted for.
            assert 'journal missing' in pilot('restart', a, success=False)
            assert 'journal missing' in session_command('grant', 'read-only', ids[b], secrets.token_hex(16),
                                                         'new-agent', success=False)
            run('sudo', 'test', '!', '-e', str(SESSION_ROOT))
        finally:
            run('sudo', 'mv', '-T', str(saved), str(SESSION_ROOT))
    finally:
        run('sudo', 'systemctl', 'stop', foreign, check=False)
        run('sudo', 'systemctl', 'start', 'devstackd')
        wait_manager()
    for entry in (*parked.values(), *running.values()):
        unavailable(entry)
        assert session_command('status', entry['session_id'])['reason'] == 'revoked'
    fresh = grant(b, 'read-only', 'missing-parked')
    assert dispatch(fresh)['state'] == 'starting'
    until(lambda: session_running(fresh['session_id']))
    assert session_command('stop', fresh['session_id'])['state'] == 'finished'
    print('PASS: absent state blocked hosting and new issuance, project revoke fenced parked and running '
          'targets only, daemon restart fenced the independent grants, unknown unit preserved, explicit reauthorization',
          flush=True)


def check_agent_grants(slugs, ids):
    a, b = slugs

    def grant(slug, profile, agent='alpha'):
        receipt = session_command('grant', profile, ids[slug], secrets.token_hex(16), agent)
        assert receipt['state'] == 'authorized', receipt
        return receipt

    def dispatch(receipt, *, success=True, **changes):
        request = {**receipt, **changes}
        return session_command('start', '--agent', *(request[k] for k in
                               ('profile', 'project_id', 'generation', 'agent_id', 'session_id')), success=success)

    def account(receipt):
        path = SESSION_ROOT / ('session-' + receipt['session_id']) / 'identity-s.json'
        return json.loads(run('sudo', 'cat', str(path)).stdout)

    def unavailable(receipt):
        error = dispatch(receipt, success=False)
        assert isinstance(error, str) and 'no longer available' in error, error

    assert session_command('grant', 'none', ids[a], 'alpha')['profile'] == 'none'
    assert 'Unknown executor session' in session_command(
        'start', '--agent', 'developer', ids[a], secrets.token_hex(16), 'alpha', secrets.token_hex(16),
        success=False)
    one, two = grant(a, 'developer'), grant(b, 'read-only')
    for change in ({'agent_id': 'other'}, {'project_id': ids[a]}, {'generation': one['generation']},
                   {'profile': 'developer'}, {'session_id': one['session_id']}):
        assert 'No matching agent grant' in dispatch(two, success=False, **change)
    raw = run('/usr/bin/python3', '-I', '-S', SESSION_CLI, 'grant', 'developer',
              ids[a], secrets.token_hex(16), 'alpha', check=False)
    assert raw.returncode and 'isolated root interpreter' in raw.stderr
    assert 'terminal receipt' in session_command('retire', one['session_id'], success=False)
    for receipt in (one, two):
        assert dispatch(receipt)['state'] == 'starting'
    for receipt in (one, two):
        until(lambda: session_running(receipt['session_id']))
    name = '.devstack-agent-' + one['generation']
    target = PROJECTS / a / name
    assert target.read_text() == ids[a] + ' ' + one['generation'] + '\n'
    assert (target.stat().st_uid, target.stat().st_gid) == (os.getuid(), os.getgid())
    assert not (PROJECTS / b / name).exists()
    assert not (PROJECTS / b / ('.devstack-agent-' + two['generation'])).exists()
    lower = grant(a, 'read-only')
    assert session_command('status', one['session_id'])['reason'] == 'revoked'
    unavailable(one)
    replay = session_command('grant', 'developer', ids[a], one['generation'], 'alpha')
    assert replay['session_id'] == one['session_id'] and replay['reason'] == 'revoked'
    assert 'another request' in session_command('grant', 'read-only', ids[a], two['generation'],
                                                'alpha', success=False)
    assert session_command('status', lower['session_id'])['state'] == 'authorized'
    assert session_running(two['session_id'])
    assert 'No matching agent grant' in dispatch(lower, success=False, profile='developer')
    assert session_command('grant', 'none', ids[b], 'alpha')['state'] == 'revoked'
    unavailable(two)
    assert session_command('status', lower['session_id'])['state'] == 'authorized'
    assert dispatch(lower)['state'] == 'starting'
    until(lambda: session_running(lower['session_id']))
    assert session_command('stop', lower['session_id'])['reason'] == 'stopped'
    unavailable(lower)
    print('PASS: installed agent default denial, tuple checks, direct developer write and RO denial, '
          'scoped downgrade, none, stop and sibling survival', flush=True)

    # These administrative invocations see the real persistent journal through
    # a read-only bind in a private mount namespace. PID 1 and /run stay live.
    readonly_state = r"""
set -eu
mount --bind "$1" "$1"
mount -o remount,bind,ro "$1"
shift
exec /usr/bin/python3 -I -S "$@"
"""
    neighbor = grant(b, 'read-only', 'fault-neighbor')
    for replacement, live in (('read-only', True), ('none', True), ('none', False)):
        previous = grant(a, 'developer', 'fault')
        if live:
            dispatch(previous)
            until(lambda: session_running(previous['session_id']))
        args = ['grant', replacement, ids[a]]
        if replacement != 'none':
            args.append(secrets.token_hex(16))
        args.append('fault')
        refused = run('sudo', 'unshare', '--mount', '--propagation', 'private', '/bin/sh', '-c',
                      readonly_state, 'read-only-journal', str(SESSION_ROOT), SESSION_CLI, *args, check=False)
        assert refused.returncode and not refused.stdout, (refused.stdout, refused.stderr)
        inactive = run('systemctl', 'is-active', executor_unit(previous['session_id']), check=False)
        assert inactive.stdout.strip() in ('inactive', 'failed')
        unavailable(previous)
        assert session_command('status', previous['session_id'])['reason'] == 'revoked'
        replay = session_command('grant', 'developer', ids[a], previous['generation'], 'fault')
        assert replay['state'] == 'finished' and replay['reason'] == 'revoked'
        assert session_command('status', neighbor['session_id'])['state'] == 'authorized'
    assert session_command('stop', neighbor['session_id'])['state'] == 'finished'
    explicit = grant(a, 'read-only', 'fault')
    assert dispatch(explicit)['state'] == 'starting'
    until(lambda: session_running(explicit['session_id']))
    assert session_command('stop', explicit['session_id'])['state'] == 'finished'
    print('PASS: read-only journal during developer downgrade and no-access revoke, live worker drained, '
          'stale dispatch denied after recovery, fresh explicit grant and independent neighbor', flush=True)

    check_missing_session_state(slugs, ids, grant, dispatch, unavailable)

    first, other = grant(a, 'developer', 'inventory'), grant(b, 'read-only', 'inventory')
    for item in (first, other):
        dispatch(item)
    for item in (first, other):
        until(lambda: session_running(item['session_id']))
    foreign = executor_unit(secrets.token_hex(16))
    run('sudo', 'systemd-run', '--quiet', '--collect', '--unit=' + foreign, '/usr/bin/sleep', '120')
    try:
        assert 'Untracked executor resources' in pilot('restart', a, success=False)
        assert session_command('status', first['session_id'])['reason'] == 'revoked'
        assert session_running(other['session_id'])
        run('systemctl', 'is-active', '--quiet', foreign)
        run('sudo', 'systemctl', 'restart', 'devstackd')
        wait_manager()
        assert session_command('status', other['session_id'], success=False)['reason'] == 'controller-restarted'
        run('systemctl', 'is-active', '--quiet', foreign)
    finally:
        run('sudo', 'systemctl', 'stop', foreign)
    until(lambda: run('systemctl', 'show', '-p', 'LoadState', '--value', foreign,
                      check=False).stdout.strip() == 'not-found')
    print('PASS: managed project restart refused after scoped drain; daemon restart drained remaining '
          'owned worker and preserved the unknown service', flush=True)

    sid = one['session_id']
    old = account(one)
    unit = 'devstack-accept-retirement-' + sid
    run('sudo', 'systemd-run', '--quiet', '--collect', '--service-type=exec', '--unit=' + unit,
        '/usr/bin/setpriv', '--reuid=' + str(old['uid']), '--regid=' + str(old['gid']),
        '--clear-groups', '/usr/bin/sleep', '60')
    try:
        assert 'credentials-still-in-use' in session_command('retire', sid, success=False)
    finally:
        run('sudo', 'systemctl', 'stop', unit)
    mount = Path('/run') / executor_unit(sid).removesuffix('.service')
    run('sudo', 'mkdir', '-m', '0700', str(mount))
    try:
        run('sudo', 'mount', '-t', 'tmpfs', 'tmpfs', str(mount))
        try:
            assert 'runtime-still-present' in session_command('retire', sid, success=False)
        finally:
            run('sudo', 'umount', str(mount))
    finally:
        run('sudo', 'rmdir', str(mount))
    with TemporaryDirectory(prefix='executor-id-', dir='/var/tmp') as temp:
        parent = Path(temp)
        parent.chmod(0o711)
        owned, permission = (parent / name for name in ('owned', 'permission'))
        for path in (owned, permission):
            path.write_text('ordinary retirement fixture')
            path.chmod(0o600)
        run('sudo', 'chown', f"{old['uid']}:{old['gid']}", str(owned))
        run('setfacl', '-m', f"u:{old['uid']}:r", str(permission))
        assert session_command('retire', sid)['reason'] == 'revoked'
        fresh = grant(a, 'read-only')
        replay = session_command('grant', 'developer', ids[a], one['generation'], one['agent_id'])
        assert replay['session_id'] == sid and replay['reason'] == 'revoked'
        assert session_command('grant', 'read-only', ids[a], fresh['generation'], fresh['agent_id']) == fresh
        print('PASS: hot and archived generation replay and tuple conflict preserve the successor grant', flush=True)
        new = account(fresh)
        for identity in (old, new):
            assert 1_500_000_000 <= identity['uid'] == identity['gid'] < 1_501_048_576
            assert run('getent', 'passwd', str(identity['uid']), check=False).returncode == 2
            assert run('getent', 'group', str(identity['gid']), check=False).returncode == 2
            assert not Path('/var/mail', identity['account']).exists()
            for source in ('/etc/subuid', '/etc/subgid'):
                assert all(line.partition(':')[0] != identity['account']
                           for line in Path(source).read_text().splitlines())
        assert new['uid'] != old['uid'] and new['gid'] != old['gid']
        # Exercise the kernel open, including the named ACL. A userspace
        # mode-bit predicate cannot establish the outcome of this operation.
        read_fixture = ("import errno, pathlib, sys\n"
                        "try: contents = pathlib.Path(sys.argv[1]).read_bytes()\n"
                        "except PermissionError as exc: sys.exit(13 if exc.errno == errno.EACCES else 2)\n"
                        "sys.exit(0 if contents == b'ordinary retirement fixture' else 2)")
        for path in (owned, permission):
            for who, expected in ((old, 0), (new, 13)):
                probe = run('sudo', 'setpriv', '--reuid=' + str(who['uid']), '--regid=' + str(who['gid']),
                            '--clear-groups', '/usr/bin/python3', '-I', '-S',
                            '-c', read_fixture, str(path), check=False)
                assert probe.returncode == expected, (who['uid'], who['gid'], probe.stderr,
                                                       run('getfacl', '-n', '-p', str(path)).stdout)
        assert session_command('status', sid)['reason'] == 'revoked'
        unavailable(one)
        # Five distinct live reservations can coexist; each has its own OS credentials.
        parked = [fresh] + [grant(b, 'read-only', 'pending-' + str(i)) for i in range(4)]
        allocated = [account(entry) for entry in parked]
        assert len({v['uid'] for v in allocated}) == len({v['gid'] for v in allocated}) == 5
        # Deliberately keep the grants pending across the actual daemon restart.
        run('sudo', 'systemctl', 'restart', 'devstackd')
        wait_manager()
        for entry in parked:
            assert session_command('status', entry['session_id'], success=False)['reason'] == 'controller-restarted'
            unavailable(entry)
    print('PASS: retirement refused with a live credential or runtime mount, retained owner and ACL '
          'reservations, fresh UID/GID, immutable receipt and daemon restart revocation', flush=True)

    stale = grant(b, 'read-only')
    original = PROJECTS / b
    with TemporaryDirectory(prefix='.agent-rename-', dir=PROJECTS) as temp:
        saved = Path(temp) / 'original'
        original.rename(saved)
        try:
            original.mkdir(mode=0o700)
            try:
                # Periodic reconciliation can observe the replacement before dispatch.
                dispatch(stale, success=False)
                assert session_command('status', stale['session_id'], success=False)['reason'] == 'binding-changed'
                assert not list(original.iterdir())
            finally:
                original.rmdir()
        finally:
            saved.rename(original)
    unavailable(stale)
    renewed = grant(b, 'read-only')
    assert dispatch(renewed)['state'] == 'starting'
    assert until(lambda: session_ended(renewed['session_id']))['reason'] == 'proof-passed'
    unavailable(renewed)
    print('PASS: replaced checkout invalidated the parked grant, explicit reauthorization completed', flush=True)

    def journal():
        return json.loads(run('sudo', 'cat', str(SESSION_ROOT / 'journal.json')).stdout)

    # Cross the real 64-record working set. Keep these leases parked so the
    # capacity check measures allocation and retirement independently of jobs.
    archive = journal()['archive']
    for _ in range(65):
        lease = grant(a, 'read-only', 'turnover')
        assert session_command('stop', lease['session_id'])['state'] == 'finished'
        if journal()['archive'] != archive:
            break
    else:
        raise AssertionError('Installed journal failed to rotate at capacity')
    assert session_command('status', sid)['reason'] == 'revoked'
    unavailable(one)
    print('PASS: installed controller issued past 64 reservations with retired replay protection', flush=True)
    aged = Path(__file__).with_name('project-executor-aged-smoke.py').resolve()
    benchmark = run('sudo', 'env', 'GITHUB_ACTIONS=true', 'RUNNER_ENVIRONMENT=github-hosted',
                    '/usr/bin/python3', '-I', '-S', str(aged), ids[a], check=False, timeout=120)
    print(benchmark.stdout, end='', flush=True)
    assert benchmark.returncode == 0, benchmark.stderr
    return one


def check_registered_checkouts():
    slugs = ('executor-accept-checkout-a', 'executor-accept-checkout-b')
    marker = '.devstack-checkout-fixture'
    host = Path('/var/tmp') / marker
    ids, generations, active = {}, {}, []
    with host.open('xb') as stream:
        stream.write(b'host fixture\n')

    def hosting(slug):
        root = PROJECTS / slug
        # During the asynchronous Nginx reload an old worker can still
        # point at the just-retired legacy FPM socket and briefly return 502.
        until(lambda: run('curl', '--silent', '--noproxy', '*', '--cacert', CA, '--max-time', '5',
                          '--output', '/dev/null', '--write-out', '%{http_code}',
                          '--resolve', slug + '.test:443:127.0.0.1', 'https://' + slug + '.test/up',
                          check=False).stdout == '200')
        return (registry()[slug], pilot('status', slug),
                run('getfacl', '-p', str(root), str(root / 'public'), str(root / 'storage')).stdout,
                run('sudo', 'sha256sum', f'/etc/devstack/certs/{slug}.pem',
                    f'/var/lib/devstack/isolated-{ids[slug]}.conf', str(root / '.env')).stdout)

    def start(slug, mode, generation, *, success=True):
        receipt = session_command('start', '--disposable-checkout', mode, ids[slug], generation,
                                  'checkout-fixture', success=success)
        active.append(receipt['session_id'])
        return receipt

    try:
        before = {}
        for slug in slugs:
            root = PROJECTS / slug
            assert not root.exists()
            accepted = create(slug, laravel=True, starter_kit='none', local_mail=False)
            ids[slug] = wait_installer(slug, expected_job_id=accepted['job_id'])
            assert pilot('activate', slug)['project_id'] == ids[slug]
            generation = generations[slug] = secrets.token_hex(16)
            (root / marker).write_text(ids[slug] + '\n')
            stem = '.devstack-checkout-' + generation
            for suffix in ('.edit', '.delete'):
                (root / (stem + suffix)).write_text(ids[slug] + ' ' + generation + '\n')
            before[slug] = hosting(slug)

        a, b = slugs
        rw = start(a, 'rw', generations[a])['session_id']
        ro = start(b, 'ro', generations[b])['session_id']
        for sid in (rw, ro):
            until(lambda: session_running(sid))
        for slug in slugs:
            root = PROJECTS / slug
            prefix = '.devstack-checkout-' + generations[slug]
            created, edited, deleted = (root / (prefix + suffix) for suffix in ('.new', '.edit', '.delete'))
            initial = (ids[slug] + ' ' + generations[slug] + '\n').encode('ascii')
            if slug == a:
                assert created.read_bytes() == initial and edited.read_bytes() == initial + b'edited\n'
                assert not deleted.exists()
                assert all((p.stat().st_uid, p.stat().st_gid) == (os.getuid(), os.getgid())
                           for p in (created, edited))
            else:
                assert not created.exists() and edited.read_bytes() == deleted.read_bytes() == initial
            assert (root / marker).read_text() == ids[slug] + '\n'
        assert host.read_bytes() == b'host fixture\n'
        previous = Path(SESSION_CLI).stat()
        blocked = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=DEV_SOURCE, check=False)
        assert blocked.returncode and 'could not be confirmed idle' in blocked.stderr, blocked
        assert os.path.samestat(previous, Path(SESSION_CLI).stat())
        assert session_command('stop', ro)['reason'] == 'stopped'
        assert until(lambda: session_ended(rw))['reason'] == 'proof-passed'
        for sid in (rw, ro):
            session_cleanup(sid)
        print('PASS: installed checkout RO/RW, two Laravel manifests, developer-visible CRUD, '
              'adjacent and host fixture denial, live update refused and sessions cleaned', flush=True)

        # Use only empty, developer-owned fixture directories. A new start
        # must also refuse the replacement while the pair serves the old inode.
        generation = secrets.token_hex(16)
        original = PROJECTS / b
        (original / ('.devstack-checkout-' + generation + '.edit')).touch()
        running = start(b, 'ro', generation)['session_id']
        until(lambda: session_running(running))
        with TemporaryDirectory(prefix='.checkout-renamed-', dir=PROJECTS) as temp:
            saved = Path(temp) / 'original'
            original.rename(saved)
            try:
                original.mkdir(mode=0o700)
                try:
                    assert session_command('status', running, success=False)['reason'] == 'binding-changed'
                    refused = start(b, 'rw', secrets.token_hex(16), success=False)
                    assert refused['reason'] == 'start-failed' and list(original.iterdir()) == []
                    session_cleanup(refused['session_id'])
                finally:
                    original.rmdir()
            finally:
                saved.rename(original)
        session_cleanup(running)
        retired = check_agent_grants(slugs, ids)
        assert all(hosting(slug) == before[slug] for slug in slugs)
        print('PASS: changed checkout revoked, fresh enrollment refused, original HTTPS, TLS, '
              'routing, registry, ACLs and Laravel configuration preserved', flush=True)
        return retired
    finally:
        for sid in active:
            session_command('stop', sid, success=None)
        for slug in ids:
            delete(slug)
        host.unlink()


def scaffold_log_category(tail):
    tail = tail.lower()
    if b'[plugin laravel:fonts]' in tail and b'connecttimeouterror' in tail:
        return 'frontend-fonts-network-timeout'
    if re.search(rb'npm (?:err!|error) code (?:etimedout|econnreset|eai_again)\b', tail):
        return 'npm-network-error'
    if b'composer' in tail and re.search(rb'curl error (?:6|7|28|56) while downloading\b', tail):
        return 'composer-network-error'
    if b'error during build' in tail:
        return 'frontend-build-error'
    return 'unclassified'


def report_scaffold_failure(phase, log):
    category = 'log-unavailable'
    if isinstance(log, str) and re.fullmatch(r'laravel-[A-Za-z0-9_-]{1,64}\.log', log):
        try:
            # Read only our disposable developer's validated log, never as root.
            path = Path.home() / '.cache/devstack/engines' / log
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600):
                    limit = 64 * 1024
                    stream.seek(max(0, info.st_size - limit))
                    category = scaffold_log_category(stream.read(limit))
        except OSError:
            pass
    # Native PHP captures stdout as the registered project ID.
    print(f'Laravel installer diagnostic: phase={phase} category={category}', file=sys.stderr, flush=True)


def wait_installer(slug, *, expected_job_id):
    def scaffolded():
        candidate = registry().get(slug)
        if candidate and candidate.get('engine_status') == 'ready':
            return candidate['project_id']
        job = json.loads(run('sudo', 'cat', '/var/lib/devstack/engine-job.json').stdout)
        if job['state'] == 'failed':
            if (isinstance(expected_job_id, str)
                    and re.fullmatch(r'[0-9a-f]{32}', expected_job_id)
                    and job.get('id') == expected_job_id and job.get('slug') == slug
                    and job.get('action') == 'create' and job.get('engine') == 'laravel'):
                phase = 'after-project-publish' if candidate else 'before-project-publish'
                try:
                    report_scaffold_failure(phase, job.get('log'))
                except OSError:
                    pass  # Diagnostics must not replace the original failure.
            raise AssertionError(job['message'])
        return None
    return until(scaffolded, timeout=650)


def auto_isolation_job(slug, *, https=True, expect='succeeded'):
    job_id = create(slug, laravel=True, starter_kit='none', local_mail=False, https=https)['job_id']

    def completed():
        job = rpc('notification_snapshot')['engine_job']
        if not job or job['id'] != job_id or job['state'] not in ('succeeded', 'failed'):
            return None
        assert job['state'] == expect, (slug, job['state'], job['message'])
        return job

    return until(completed, timeout=650)


def assert_no_paperclip_grant(project, *, pending=False, unmapped=False):
    assert not project.get('agent_grants')
    code = '''
import sys
sys.pycache_prefix = '/dev/null'
sys.path.insert(0, '/opt/devstack/daemon')
import paperclip_project_cap as caps
import project_executor_sessions as sessions
from paperclip_pc01 import AGENT
from project_pilot import registered, registry_lock
project = sys.argv[1]
with registry_lock():
    if sys.argv[2] == 'pending':
        try:
            registered(None, project_id=project)
        except ValueError as exc:
            assert str(exc) == 'Project isolation publication has not completed', str(exc)
        else:
            raise AssertionError('Executor accepted an unfinished isolated route')
    current, intent = caps.records(project)
    assert current['profile'] == 'none' and intent is None
    cap = caps.read(project)
    if sys.argv[3] == 'unmapped':
        assert cap['binding'] is None
    assert cap['profile'] == 'none'
    assert not any(caps.allows(cap, mode, binding=cap['binding']) for mode in ('read-only', 'developer'))
    assert sessions.read_permit(sessions.permit_path(project, AGENT)) is None
'''
    run('sudo', '/usr/bin/python3', '-I', '-S', '-B', '-c', code, project['project_id'],
        'pending' if pending else 'settled', 'unmapped' if unmapped else 'unchecked')


def backup_sqlite(source, target):
    with (closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as original,
          closing(sqlite3.connect(target)) as restored):
        original.backup(restored)
        assert restored.execute('PRAGMA integrity_check').fetchall() == [('ok',)]


def check_project_only_restore(source_slug):
    target_slug = 'isolation-project-restore'
    source, target = PROJECTS / source_slug, PROJECTS / target_slug
    route = 'routes/web.php'
    executable = 'restore-probe.sh'
    database = 'database/database.sqlite'
    extra = 'restore-note.txt'
    config = 'config/restore_probe.php'
    ref = 'refs/heads/backup-approved'
    assert target_slug not in registry() and not target.exists()
    assert not (source / '.git').exists()
    (source / executable).write_bytes(b'#!/bin/sh\nexit 0\n')
    (source / executable).chmod(0o755)
    (source / extra).write_bytes(b'project-only fixture\n')
    (source / config).write_text("<?php return ['label' => 'restored'];\n")
    with (source / route).open('a') as routes:
        routes.write(r"""
\Illuminate\Support\Facades\Route::get('/project-restore', static fn () => response()->json([
    'value' => \Illuminate\Support\Facades\DB::table('restore_probe')->value('value'),
    'label' => config('restore_probe.label'),
    'uid' => posix_geteuid(),
    'gid' => posix_getegid(),
    'host' => request()->getHost(),
]));
""")
    with closing(sqlite3.connect(source / database)) as db:
        with db:
            db.execute('CREATE TABLE restore_probe (value TEXT NOT NULL)')
            db.execute('INSERT INTO restore_probe VALUES (?)', ('snapshot-row',))
    run('git', 'init', '-b', 'backup-approved', cwd=source)
    run('git', 'add', '--', route, executable, cwd=source)
    run('git', 'commit', '-m', 'Approved synthetic restore fixture', cwd=source)
    revision = run('git', 'rev-parse', ref, cwd=source).stdout.strip()

    with TemporaryDirectory(prefix='devstack-project-backup-') as scratch:
        package = Path(scratch)
        assert stat.S_IMODE(package.stat().st_mode) == 0o700
        bundle, snapshot = package / 'approved.bundle', package / 'snapshot.sqlite'
        run('git', 'bundle', 'create', bundle, ref, cwd=source)
        backup_sqlite(source / database, snapshot)
        for relative in (extra, config):
            (package / Path(relative).name).write_bytes((source / relative).read_bytes())
        artifacts = [bundle, snapshot, package / extra, package / Path(config).name]
        for artifact in artifacts:
            artifact.chmod(0o600)
        manifest = package / 'SHA256SUMS'
        with manifest.open('x') as output:
            manifest.chmod(0o600)
            for artifact in artifacts:
                output.write(f'{sha256(artifact.read_bytes()).hexdigest()}  {artifact.name}\n')
        run('sha256sum', '--strict', '-c', manifest, cwd=package)
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in [*artifacts, manifest])

        try:
            auto_isolation_job(target_slug)
            original, fresh = registry()[source_slug], registry()[target_slug]
            assert fresh['project_id'] != original['project_id']
            assert pilot('deactivate', target_slug)['status'] == 'ordinary'
            assert not (target / '.git').exists()
            run('git', 'init', '-b', 'backup-approved', cwd=target)
            run('git', 'bundle', 'verify', bundle, cwd=target)
            run('git', 'fetch', bundle, ref, cwd=target)
            assert run('git', 'rev-parse', 'FETCH_HEAD', cwd=target).stdout.strip() == revision
            run('git', 'reset', '--mixed', revision, cwd=target)
            run('git', 'restore', '--', route, executable, cwd=target)
            for relative in (route, executable):
                assert (target / relative).read_bytes() == (source / relative).read_bytes()
            assert run('git', 'ls-files', '--stage', '--', executable, cwd=target).stdout.startswith('100755 ')
            for relative in (extra, config):
                restored = target / relative
                artifact = package / Path(relative).name
                restored.write_bytes(artifact.read_bytes())
                assert restored.read_bytes() == artifact.read_bytes()
            for relative in (database, extra):
                (target / relative).chmod(0o600)
            backup_sqlite(snapshot, target / database)
            with closing(sqlite3.connect(target / database)) as db:
                assert db.execute('SELECT value FROM restore_probe').fetchall() == [('snapshot-row',)]
            assert pilot('activate', target_slug)['isolated_https']
            pilot('start', target_slug)
            restored = registry()[target_slug]
            assert restored['isolation_id'] == restored['project_id'] == fresh['project_id']
            assert_no_paperclip_grant(restored, unmapped=True)
            result = json.loads(wait_http('/project-restore', slug=target_slug))
            assert (result['value'], result['label'], result['host']) == (
                'snapshot-row', 'restored', f'{target_slug}.test')
            assert result['uid'] > 0 and result['uid'] != os.getuid()
            assert result['gid'] > 0 and result['gid'] != os.getgid()
            for relative in (route, executable, database, extra, config):
                owner = (target / relative).stat()
                assert (owner.st_uid, owner.st_gid) == (os.getuid(), os.getgid())
            for relative in (database, extra):
                assert stat.S_IMODE((target / relative).stat().st_mode) == 0o600
            assert (target / executable).stat().st_mode & stat.S_IXUSR
            assert not (target / route).stat().st_mode & stat.S_IXUSR
        finally:
            if target_slug in registry():
                delete(target_slug)
    print('PASS: project-only Laravel/SQLite restore under a new isolated identity without a grant',
          flush=True)


def check_new_project_isolation():
    # This fixture makes a real host Nginx configuration check fail on the
    # disposable Actions runner. The existing Nginx workers stay live.
    assert os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
    probe = '/devstack-auto-route'
    probe_source = (
        "\n\\Illuminate\\Support\\Facades\\Route::get('/devstack-auto-route', "
        "static fn () => response()->json(['uid' => posix_geteuid(), 'host' => request()->getHost()]));\n"
    )

    def publish_probe(slug):
        project = PROJECTS / slug
        assert (project / 'artisan').is_file() and (project / 'database/database.sqlite').is_file()
        with (project / 'routes/web.php').open('a', encoding='utf-8') as routes:
            routes.write(probe_source)

    def isolated_host(slug, original):
        project = registry()[slug]
        assert project['isolation_id'] == original['project_id'] == project['project_id']
        assert project['engine_status'] == 'ready' and 'isolation_publish_pending' not in project
        assert not Path(f'/etc/php/8.5/fpm/pool.d/devstack-{slug}.conf').exists()
        assert not Path(f'/run/php/devstack-{slug}.sock').exists()
        assert pilot('status', slug)['status'] == 'running'
        response = json.loads(wait_http(probe, slug=slug))
        assert 0 < response['uid'] != os.getuid() and response['host'] == slug + '.test', response
        assert_no_paperclip_grant(project)

    ready = 'isolation-auto'
    job = auto_isolation_job(ready)
    supported = registry()[ready]
    assert supported['engine_status'] == 'ready' and 'Izolowane HTTPS aktywne.' in job['message']
    publish_probe(ready)
    isolated_host(ready, supported)
    check_project_only_restore(ready)
    delete(ready)
    print('PASS: new Laravel HTTPS creation uses the same certified host and no Paperclip grant', flush=True)

    ordinary = 'isolation-ordinary'
    job = auto_isolation_job(ordinary, https=False)
    unsupported = registry()[ordinary]
    assert unsupported['engine_status'] == 'ready' and 'Projekt bez izolowanego HTTPS.' in job['message']
    assert 'isolation_id' not in unsupported and 'isolation_publish_pending' not in unsupported
    publish_probe(ordinary)

    def ordinary_host():
        response = run('curl', '-fsS', '--noproxy', '*', '--max-time', '5',
                       f'http://{ordinary}.test{probe}', check=False)
        expected = json.dumps({'uid': os.getuid(), 'host': ordinary + '.test'}, separators=(',', ':'))
        return response.returncode == 0 and response.stdout == expected

    until(ordinary_host)
    assert_no_paperclip_grant(unsupported)
    delete(ordinary)
    print('PASS: unsupported HTTP creation openly retains ordinary hosting and no grant', flush=True)

    failed = 'isolation-failed'
    export_domains = ('sudo', '/usr/bin/python3', '-I', '-B', '/opt/devstack/scripts/list-domains.py', '--panel-domains-v2')
    invalid = '/etc/nginx/conf.d/devstack-ci-auto-isolation-invalid.conf'
    run('sudo', '/bin/bash', '-c', 'set -euC; umask 077; cat > "$1"', 'devstack-ci', invalid,
        input='devstack_ci_invalid_directive on;\n')
    try:
        job = auto_isolation_job(failed, expect='failed')
        project = registry()[failed]
        assert project['engine_status'] == 'failed' and 'Nie potwierdzono izolowanego HTTPS.' in job['message']
        assert project['isolation_id'] == project['project_id'] and project['isolation_publish_pending'] is True
        assert failed + '.test' not in run(*export_domains).stdout.splitlines()
        assert pilot('status', failed)['status'] == 'stopped'
        assert 'devstack_ci_invalid_directive' in pilot('activate', failed, success=False)
        assert pilot('status', failed)['status'] == 'stopped'
        assert not Path(f'/etc/nginx/sites-enabled/devstack-{failed}.conf').is_symlink()
        assert not Path(f'/etc/php/8.5/fpm/pool.d/devstack-{failed}.conf').exists()
        assert not Path(f'/run/php/devstack-{failed}.sock').exists()
        publish_probe(failed)
        assert read_status(probe, slug=failed)[0] != 200
        assert_no_paperclip_grant(project, pending=True)
        wait_manager()
    finally:
        run('sudo', 'rm', '--', invalid)

    certificate = f'/etc/devstack/certs/{failed}.pem'
    fingerprint = run('sudo', 'sha256sum', certificate).stdout
    run('sudo', 'systemctl', 'restart', 'devstackd')
    wait_manager()
    isolated_host(failed, project)
    assert run(*export_domains).stdout.splitlines().count(failed + '.test') == 1
    assert rpc('notification_snapshot')['engine_job']['state'] == 'failed'
    assert run('sudo', 'sha256sum', certificate).stdout == fingerprint
    delete(failed)
    print('PASS: real Nginx validation failure withheld the new host and AI, then recovery kept its ID and TLS', flush=True)


def start_timeout_fixture(project, generation):
    # Shorten only this test's manager-side enqueue. The installed worker
    # and its cleanup still run through the same systemd and journal paths.
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    program = '''
import json, os, pathlib, sys
assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
assert os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted'
assert 'microsoft' not in pathlib.Path('/proc/sys/kernel/osrelease').read_text().lower()
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as executor
executor.check_installation()
executor.RUNTIME_SECONDS = 8
with executor.update_read_lock(), executor.registry_lock():
    receipt = executor.start(executor.Journal(), *sys.argv[1:], 'fixture-agent')
print(json.dumps(receipt))
'''
    proc = run('sudo', 'env', 'RUNNER_ENVIRONMENT=github-hosted',
               '/usr/bin/python3', '-I', '-S', '-B', '-X', 'pycache_prefix=/dev/null',
               '-c', program, project, generation,
               check=False, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    receipt = json.loads(proc.stdout)
    assert receipt['state'] == 'starting', receipt
    return receipt['session_id']


def check_executor_sessions(baseline_id, session_source, old_services, earlier_seal):
    rejected = run('/usr/bin/python3', '-I', '-S', SESSION_CLI, 'status', 'a' * 32, check=False)
    assert rejected.returncode != 0 and 'isolated root interpreter' in rejected.stderr
    for op in ('executor_start', 'executor_stop', 'executor_status'):
        rpc(op, success=False)

    ids = {}
    keys = {}
    generations = {FIXTURE_A: [secrets.token_hex(16) for _ in range(3)],
                   FIXTURE_B: [secrets.token_hex(16) for _ in range(4)]}
    session_ids = set()
    try:
        for slug, markers in generations.items():
            accepted = create(slug, laravel=True, starter_kit='none', local_mail=False)
            key = keys[slug] = wait_installer(slug, expected_job_id=accepted['job_id'])
            assert pilot('activate', slug)['project_id'] == key
            for gen in markers:
                marker = PROJECTS / slug / ('devstack-executor-proof-' + gen)
                marker.mkdir(mode=0o700)
                proof = marker / 'source.txt'
                proof.write_text(f'DevStack executor proof {gen}\n', encoding='ascii')
                proof.chmod(0o600)
                assert (proof.stat().st_uid, proof.stat().st_gid) == (os.getuid(), os.getgid())

        def start_fixture(slug, index, *, success=True):
            receipt = session_command('start', '--disposable', keys[slug], generations[slug][index],
                                      'fixture-agent', success=success)
            if isinstance(receipt, dict):
                session_ids.add(receipt['session_id'])
            return receipt

        pairs = [(FIXTURE_A, 0), (FIXTURE_A, 1), (FIXTURE_B, 0)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            receipts = [pool.submit(start_fixture, *pair) for pair in pairs]
            for pair, future in zip(pairs, receipts):
                ids[pair] = future.result()['session_id']
            running = [pool.submit(until, lambda sid=sid: session_running(sid))
                       for sid in ids.values()]
            assert all(result.result()['state'] == 'running' for result in running)
        a, a2, b = ids.values()
        accounts = [json.loads(run('sudo', 'cat', str(
            SESSION_ROOT / ('session-' + sid) / 'identity-s.json')).stdout) for sid in (a, a2, b)]
        assert len({entry['uid'] for entry in accounts}) == len({entry['gid'] for entry in accounts}) == 3
        for sid in (a, a2, b):
            cgroup = run('systemctl', 'show', '-p', 'ControlGroup', '--value', executor_unit(sid)).stdout.strip()
            assert cgroup == '/system.slice/' + executor_unit(sid), cgroup
        assert start_fixture(FIXTURE_A, 0)['session_id'] == a
        installed = Path(SESSION_CLI).stat().st_ino
        source = PROJECTS / 'devstack-source'
        blocked = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=source, check=False)
        assert blocked.returncode and 'could not be confirmed idle' in blocked.stderr, blocked
        assert_rollback_refused(baseline_id, 'could not be confirmed idle')
        assert Path(SESSION_CLI).stat().st_ino == installed

        assert session_command('stop', a)['reason'] == 'stopped'
        assert session_command('stop', a)['reason'] == 'stopped'
        session_cleanup(a)
        assert session_running(a2) and session_running(b)
        assert pilot('status', FIXTURE_A)['status'] == pilot('status', FIXTURE_B)['status'] == 'running'
        assert pilot('deactivate', FIXTURE_A)['status'] == 'ordinary'
        assert session_command('status', a2)['reason'] == 'revoked'
        session_cleanup(a2)
        assert session_running(b)
        run('sudo', 'systemctl', 'kill', '--signal=SIGKILL', '--kill-whom=all', '--', executor_unit(b))
        receipt = until(lambda: session_ended(b))
        assert receipt['reason'] == 'proof-incomplete', receipt
        session_cleanup(b)

        reloaded = start_fixture(FIXTURE_B, 1)['session_id']
        until(lambda: session_running(reloaded))
        run('sudo', 'systemctl', 'restart', 'devstackd')
        wait_manager()
        assert session_command('status', reloaded, success=False)['reason'] == 'controller-restarted'
        assert start_fixture(FIXTURE_B, 1, success=False)['session_id'] == reloaded
        session_cleanup(reloaded)
        assert pilot('status', FIXTURE_B)['status'] == 'running'

        assert pilot('activate', FIXTURE_A)['isolated_https']
        with ThreadPoolExecutor(max_workers=2) as pool:
            contender = pool.submit(start_fixture, FIXTURE_A, 2, success=None)
            removal = pool.submit(delete, FIXTURE_A)
            raced = contender.result()
            removal.result()
        if isinstance(raced, dict):
            sid = raced['session_id']
            assert session_command('status', sid)['reason'] == 'revoked'
            session_cleanup(sid)
        else:
            assert 'registration no longer exists' in raced, raced
        assert (PROJECTS / FIXTURE_A / 'database/database.sqlite').is_file()
        create(FIXTURE_A)
        assert registry()[FIXTURE_A]['project_id'] != keys[FIXTURE_A]
        assert 'registration no longer exists' in session_command(
            'start', '--disposable', keys[FIXTURE_A], secrets.token_hex(16), 'fixture-agent', success=False)
        for account in accounts:
            assert run('getent', 'passwd', account['account']).stdout.rstrip().endswith(':/usr/sbin/nologin')
        assert pilot('status', FIXTURE_B)['status'] == 'running'

        timed = start_timeout_fixture(keys[FIXTURE_B], generations[FIXTURE_B][2])
        session_ids.add(timed)
        until(lambda: session_running(timed))
        timed_unit = executor_unit(timed)
        limit = run('systemctl', 'show', '-p', 'RuntimeMaxUSec', '--value', timed_unit)
        assert limit.stdout.strip() == '8s', limit
        receipt = until(lambda: session_ended(timed))
        assert receipt['reason'] == 'proof-incomplete', receipt
        session_cleanup(timed)

        def manager_timeout():
            event = run('sudo', 'journalctl', '--no-pager', '-u', timed_unit,
                        '--grep', "Service reached runtime time limit|Failed with result 'timeout'",
                        check=False)
            return event.stdout if event.returncode == 0 else None

        try:
            until(manager_timeout, timeout=8)
        except AssertionError:
            journal = run('sudo', 'journalctl', '--no-pager', '-u', timed_unit, '-n', '16', check=False)
            raise AssertionError((receipt, journal.stdout, journal.stderr)) from None
        print('PASS: three registered sessions, independent stop, cutover, crash, timeout, '
              'restart without replay, update refusal and delete/recreate race', flush=True)
        guarded_downgrade_and_reupgrade(baseline_id, keys[FIXTURE_B], generations[FIXTURE_B][3],
                                        generations[FIXTURE_B][1], reloaded)
        check_cached_session_predecessor(baseline_id, session_source, old_services, earlier_seal, keys[FIXTURE_B])
    finally:
        for sid in session_ids:
            session_command('stop', sid, success=None)
        for slug, markers in generations.items():
            if slug in registry():
                delete(slug)
            for gen in markers:
                marker = PROJECTS / slug / ('devstack-executor-proof-' + gen)
                if marker.is_dir():
                    (marker / 'source.txt').unlink()
                    marker.rmdir()


def assert_rollback_refused(baseline_id, reason):
    installed = Path(SESSION_CLI).stat().st_ino
    result = run('sudo', 'bash', ROLLBACK_CLI, '--rollback-baseline', baseline_id, check=False)
    assert result.returncode and reason in result.stderr, result
    assert Path(SESSION_CLI).stat().st_ino == installed


def unconfirmed_fixture(project):
    program = '''
import os, pathlib, secrets, sys
assert os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted'
assert 'microsoft' not in pathlib.Path('/proc/sys/kernel/osrelease').read_text().lower()
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as executor
executor.check_installation()
sid = secrets.token_hex(16)
with executor.registry_lock():
    executor.Journal().save(sid, {
        'request': {'schema': 1, 'session_id': sid, 'project_id': sys.argv[1],
                    'agent_id': 'fixture-agent', 'generation': secrets.token_hex(16),
                    'profile': executor.PROFILE},
        'nonce': secrets.token_hex(16), 'state': 'recovery_required',
        'binding': None, 'identity': None, 'invocation': None, 'reason': 'unit-unconfirmed',
    })
print(sid)
'''
    return run('sudo', 'env', 'RUNNER_ENVIRONMENT=github-hosted',
               '/usr/bin/python3', '-I', '-S', '-B', '-X', 'pycache_prefix=/dev/null',
               '-c', program, project).stdout.strip()


def guarded_downgrade_and_reupgrade(baseline_id, project, fresh_generation, prior_generation, sid):
    uncertain = unconfirmed_fixture(project)
    try:
        assert session_command('status', uncertain, success=False)['state'] == 'recovery_required'
        assert_rollback_refused(baseline_id, 'could not be confirmed idle')
    finally:
        assert session_command('stop', uncertain)['state'] == 'finished'

    foreign = executor_unit(secrets.token_hex(16))
    run('sudo', 'systemd-run', '--quiet', '--collect', '--unit=' + foreign,
        '--description=Untracked disposable acceptance unit', '/usr/bin/sleep', '60')
    try:
        assert_rollback_refused(baseline_id, 'Untracked executor resources')
        run('systemctl', 'is-active', '--quiet', foreign)
    finally:
        run('sudo', 'systemctl', 'stop', '--', foreign)
    until(lambda: run('systemctl', 'show', '-p', 'LoadState', '--value', foreign,
                      check=False).stdout.strip() == 'not-found')

    baseline = str(BASELINE_BACKUPS / baseline_id / 'installed')
    records = str(SESSION_ROOT / 'journal.json')
    cert = f'/etc/devstack/certs/{SLUG}.pem'
    database = str(PROJECT / 'database/database.sqlite')
    identity = str(SESSION_ROOT / ('session-' + sid) / 'identity-s.json')
    previous = session_command('status', sid, success=False)
    retained = json.loads(run('sudo', 'cat', identity).stdout)

    def evidence():
        return (run('sudo', 'sha256sum', REGISTRY, cert, database, records, identity).stdout,
                run('getent', 'passwd', retained['account']).stdout,
                run('getent', 'group', retained['account']).stdout)

    app_uid = json.loads(http('/isolation-probe'))['uid']
    original = evidence()
    # Instrument the actual root transaction only on the disposable runner.
    # DEBUG fires after the last idle check, immediately before the first
    # rename. The competing installed command must fail at the start guard.
    race = r'''
set -T
applier="$1"
backup="$2"
proof_project="$3"
proof_generation="$4"
trap '
  if [[ "$BASH_COMMAND" == '\''mv -T -- /opt/devstack "$prior_dir"'\'' ]]; then
    if response="$(timeout 5 /usr/bin/python3 -I -S /opt/devstack/daemon/project_executor_sessions.py \
      start --disposable "$proof_project" "$proof_generation" fixture-agent 2>&1)"; then
      exit 1
    fi
    [[ "$response" == *"start refused during a DevStack update"* ]] || exit 1
    echo "PASS: competing start refused immediately before swap"
  fi
' DEBUG
source "$applier" --rollback-baseline "$backup"
'''
    rolled_back = run('sudo', 'bash', '-c', race, 'devstack-rollback-probe', ROLLBACK_CLI,
                      baseline_id, project, fresh_generation, check=False, timeout=120)
    assert rolled_back.returncode == 0, (rolled_back.stdout, rolled_back.stderr)
    assert 'PASS: competing start refused immediately before swap' in rolled_back.stdout
    assert not Path(SESSION_CLI).exists()
    run('sudo', 'diff', '-qr', baseline, '/opt/devstack')
    assert not Path('/opt/devstack/core-release.json').exists()
    wait_manager(legacy=True)
    assert evidence() == original
    assert json.loads(http('/isolation-probe'))['uid'] == app_uid
    # The HTTPS probe itself can create a Laravel session in SQLite.
    before_upgrade = evidence()
    populate_legacy_cache()

    upgraded = run('sudo', 'bash', 'scripts/apply-update.sh',
                   cwd=PROJECTS / 'devstack-source', check=False, timeout=120)
    assert upgraded.returncode == 0, (upgraded.stdout, upgraded.stderr)
    wait_manager()
    replay = session_command('start', '--disposable', project, prior_generation, 'fixture-agent', success=False)
    assert replay == previous
    assert evidence() == before_upgrade
    assert json.loads(http('/isolation-probe'))['uid'] == app_uid
    session_cleanup(sid)
    check_clean_installation()
    print('PASS: guarded rollback to exact #57, preserved registry, TLS, SQLite and retired identity, '
          're-upgrade recovered terminal sessions without new allocation', flush=True)


def populate_legacy_cache():
    # Match the two directories and eleven artifacts from the used #57
    # installation with genuine CPython output from its deployed sources.
    assert not Path(SESSION_CLI).exists()
    tree = '/opt/devstack'
    # The hosted runner's shell umask and default ACLs need not match WSL.
    run('sudo', 'install', '-d', '-o', 'root', '-g', 'root', '-m', '0755', *CACHE_DIRS)
    run('sudo', 'bash', '-c', 'umask 022; exec /usr/bin/python3 -I -S -m py_compile "$@"', 'py_compile',
        *(tree + '/' + name for name in LEGACY_CACHE_MODULES))
    cache = run('sudo', 'find', tree, '-name', '*.pyc', '-printf', '%h\n').stdout.splitlines()
    assert cache.count(CACHE_DIRS[0]) == 10, cache
    assert cache.count(CACHE_DIRS[1]) == 1, cache
    verifier = DEV_SOURCE / 'scripts/devstack-baseline.py'
    result = run('sudo', '/usr/bin/python3', '-I', '-S', str(verifier), 'verify-installed', check=False)
    assert result.returncode == 0 and 'recognized legacy Python cache' in result.stdout, (result.stdout, result.stderr)


def check_clean_installation():
    assert Path(SESSION_CLI).is_file()
    result = run('sudo', '/usr/bin/python3', '-I', '-S', '/opt/devstack/scripts/devstack-baseline.py',
                 'check-clean', '/opt/devstack', check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)


def seal_with_empty_caches(session_source):
    assert not Path(SESSION_CLI).exists()
    run('sudo', 'install', '-d', '-o', 'root', '-g', 'root', '-m', '0755', *CACHE_DIRS)
    run('sudo', 'install', '-d', '-o', 'root', '-g', 'root', '-m', '0700', str(BASELINE_BACKUPS))
    backup = Path(run('sudo', 'mktemp', '-d', str(BASELINE_BACKUPS / 'update-XXXXXXXX')).stdout.strip())
    run('sudo', 'cp', '-a', '/opt/devstack', str(backup / 'installed'))
    verifier = str(session_source / 'scripts/devstack-baseline.py')
    run('sudo', '/usr/bin/python3', '-I', '-S', verifier, 'seal', backup.name)
    run('sudo', '/usr/bin/python3', '-I', '-S', verifier, 'verify', backup.name)
    return backup


def start_exact_session_predecessor(baseline_id, session_source):
    # #58's updater preserves files carried forward from its starting tree.
    # Recreate the historical #57 -> #58 transition from a clean sealed tree.
    restored = run('sudo', 'bash', ROLLBACK_CLI, '--rollback-baseline', baseline_id,
                   check=False, timeout=120)
    assert restored.returncode == 0, (restored.stdout, restored.stderr)
    run('sudo', 'diff', '-qr', str(BASELINE_BACKUPS / baseline_id / 'installed'), '/opt/devstack')
    # Use the reviewed #58 updater with its exact unit and source at the
    # canonical path. Restore the current checkout even if the CI setup fails.
    with TemporaryDirectory(prefix='.devstack-current-', dir=PROJECTS) as temporary:
        saved = Path(temporary) / DEV_SOURCE.name
        DEV_SOURCE.rename(saved)
        try:
            session_source.rename(DEV_SOURCE)
            try:
                run('sudo', 'install', '-m', '0644', '-o', 'root', '-g', 'root',
                    str(DEV_SOURCE / 'scripts/devstackd.service'), HELPER_UNIT)
                result = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=DEV_SOURCE, check=False, timeout=120)
                assert result.returncode == 0, (result.stdout, result.stderr)
            finally:
                DEV_SOURCE.rename(session_source)
        finally:
            saved.rename(DEV_SOURCE)
    wait_manager(legacy=True)
    run('sudo', 'cmp', HELPER_UNIT, str(session_source / 'scripts/devstackd.service'))
    run('sudo', 'cmp', SESSION_CLI, str(session_source / 'daemon/project_executor_sessions.py'))


def seed_session_predecessor_cache(old_services):
    run('sudo', 'install', '-d', '-o', 'root', '-g', 'root', '-m', '0755', *CACHE_DIRS)
    # The historic service registry still produces valid metadata, but its
    # rows lack autostart fields. The cache uses the real interpreter format.
    program = '''
from importlib.util import cache_from_source
import os, py_compile, sys
os.umask(0o022)
installed = '/opt/devstack/daemon/managed_services.py'
cache = cache_from_source(installed)
py_compile.compile(sys.argv[1], cfile=cache, dfile=installed, doraise=True,
                   invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
os.chmod(cache, 0o644)
for path in ('/opt/devstack/framework-installers/common.py',
             '/opt/devstack/daemon/project_executor_sessions.py'):
    py_compile.compile(path, doraise=True)
print(cache)
'''
    return run('sudo', '/usr/bin/python3', '-I', '-S', '-c', program, str(old_services)).stdout.strip()


def check_cached_session_predecessor(baseline_id, session_source, old_services, earlier_seal, project):
    start_exact_session_predecessor(baseline_id, session_source)
    terminal, accounts = {}, []
    for _ in range(3):
        generation = secrets.token_hex(16)
        marker = PROJECTS / FIXTURE_B / ('devstack-executor-proof-' + generation)
        marker.mkdir(mode=0o700)
        proof = marker / 'source.txt'
        try:
            proof.write_text(f'DevStack executor proof {generation}\n', encoding='ascii')
            proof.chmod(0o600)
            receipt = session_command('start', '--disposable', project, generation, 'fixture-agent')
            sid = receipt['session_id']
            try:
                until(lambda: session_running(sid))
                identity = SESSION_ROOT / ('session-' + sid) / 'identity-s.json'
                accounts.append(json.loads(run('sudo', 'cat', str(identity)).stdout)['account'])
            finally:
                terminal[sid] = session_command('stop', sid)
                session_cleanup(sid)
        finally:
            proof.unlink(missing_ok=True)
            marker.rmdir()
    assert len(set(accounts)) == 3 and all(record['state'] == 'finished' for record in terminal.values())

    seal = earlier_seal / 'baseline-42d4817.sha256'
    old_seal_hash = run('sudo', 'sha256sum', str(seal)).stdout
    paths = (REGISTRY, str(SESSION_ROOT / 'journal.json'), f'/etc/devstack/certs/{SLUG}.pem',
             str(PROJECT / 'database/database.sqlite'))

    def evidence():
        return (run('sudo', 'sha256sum', *paths).stdout,
                run('getent', 'passwd', *accounts).stdout,
                run('getent', 'group', *accounts).stdout)

    installed = Path('/opt/devstack').stat().st_ino
    previous_pid = run('systemctl', 'show', '-p', 'MainPID', '--value', 'devstackd').stdout.strip()
    prior = evidence()
    stale = seed_session_predecessor_cache(old_services)
    cached_bytes = run('sudo', 'sha256sum', stale).stdout
    # Change only a recognized cache timestamp after the actual stop. The
    # pre-swap snapshot check must refuse, preserving the original tree.
    race = r'''
set -T
cache="$1"
shift
trap '
  if [[ ${helper_stopped:-0} == 1 && "$BASH_COMMAND" == '\''flock -x "$project_lock_fd"'\'' ]]; then
    if systemctl is-active --quiet devstackd; then exit 1; fi
    touch -m -d "2000-01-01 UTC" -- "$cache"
    echo "Observed stopped helper and touched the legacy cache"
  fi
' DEBUG
source scripts/apply-update.sh
'''
    failed = run('sudo', 'bash', '-c', race, 'devstack-pre-swap-probe', stale,
                 cwd=DEV_SOURCE, check=False, timeout=120)
    assert failed.returncode and 'Observed stopped helper' in failed.stdout, (failed.stdout, failed.stderr)
    assert 'Verified #58 source and recognized legacy Python cache' in failed.stdout, failed.stdout
    assert 'Installed Python cache changed after the protected backup' in failed.stderr, failed.stderr
    assert 'Restored the verified previous helper unit after a pre-swap abort.' in failed.stderr, failed.stderr
    assert 'restoring previous installed application' not in failed.stderr
    assert Path('/opt/devstack').stat().st_ino == installed
    assert run('sudo', 'sha256sum', stale).stdout == cached_bytes
    wait_manager(legacy=True)
    run('systemctl', 'is-active', '--quiet', 'devstackd')
    assert run('systemctl', 'show', '-p', 'WatchdogUSec', '--value', 'devstackd').stdout.strip() == '0'
    pid = run('systemctl', 'show', '-p', 'MainPID', '--value', 'devstackd').stdout.strip()
    assert pid not in ('0', previous_pid)
    argv = run('sudo', 'cat', f'/proc/{pid}/cmdline').stdout.split('\0')
    assert argv == ['/usr/bin/python3', '-B', '-X', 'pycache_prefix=/dev/null',
                    '/opt/devstack/daemon/devstackd.py', ''], argv
    rows = rpc('status')['managed_services']
    assert rows and all('autostart' in row and 'autostart_editable' in row for row in rows), rows
    assert evidence() == prior
    print('PASS: cached #58 pre-swap abort restarted the old helper from source, '
          'with healthy HTTPS, the same tree and unchanged terminal sessions', flush=True)

    result = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=DEV_SOURCE, check=False, timeout=120)
    assert result.returncode == 0 and 'Verified #58 source and recognized legacy Python cache' in result.stdout, (
        result.stdout, result.stderr)
    wait_manager()
    check_clean_installation()
    assert evidence() == prior
    for sid, receipt in terminal.items():
        assert session_command('status', sid) == receipt
    verifier = '/opt/devstack/scripts/devstack-baseline.py'
    run('sudo', '/usr/bin/python3', '-I', '-S', verifier, 'verify', earlier_seal.name)
    assert run('sudo', 'sha256sum', str(seal)).stdout == old_seal_hash
    empty_dirs = [str(earlier_seal / 'installed' / Path(path).relative_to('/opt/devstack')) for path in CACHE_DIRS]
    assert set(run('sudo', 'find', *empty_dirs, '-maxdepth', '1', '-type', 'd', '-empty').stdout.splitlines()) == set(empty_dirs)
    print('PASS: exact cached #58 upgraded with terminal journal and UID/GID intact, '
          'clean installed code and the original #57 seal including empty cache directories', flush=True)


def update_and_rollback(*, legacy=False):
    source = PROJECTS / 'devstack-source'
    wait_manager(legacy=legacy)
    worker = source / 'scripts/notifications-worker.php'
    original = worker.read_bytes()
    # The first rollback restores the exact #57 source installed by
    # project-activation-ci.sh. Its worker predates GitHub notifications.
    installed = '/opt/devstack/scripts/notifications-worker.php'
    previous = (run('git', 'show', '42d48173b4e4e89359b05f18a587e7d115c087b8:scripts/notifications-worker.php',
                    cwd=source).stdout.encode() if legacy else original)
    assert run('sudo', 'cat', installed).stdout.encode() == previous
    if legacy:
        populate_legacy_cache()
    try:
        # Build valid, modified source so it reaches the real post-swap health check.
        worker.write_text('<?php exit(23);\n')
        run('npm', 'run', 'build', cwd=source / 'frontend')
        failure = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=source, check=False, timeout=120)
        assert failure.returncode != 0 and 'restoring previous' in failure.stderr, failure
        if legacy:
            baseline_id = re.search(r'Supported #57 rollback backup: (update-[A-Za-z0-9]{8})',
                                    failure.stdout)
            assert baseline_id, (failure.stdout, failure.stderr)
            run('sudo', 'diff', '-qr', str(BASELINE_BACKUPS / baseline_id[1] / 'installed'), '/opt/devstack')
            assert not Path(SESSION_CLI).exists()
            assert not run('sudo', 'find', '/opt/devstack', '-name', '__pycache__').stdout.strip()
    finally:
        worker.write_bytes(original)
        run('npm', 'run', 'build', cwd=source / 'frontend')
    wait_manager(legacy=legacy)
    assert json.loads(http('/isolation-probe'))['uid'] != os.getuid()
    assert run('sudo', 'cat', installed).stdout.encode() == previous
    result = run('sudo', 'bash', 'scripts/apply-update.sh', cwd=source, check=False, timeout=120)
    assert result.returncode == 0, (result.stdout, result.stderr)
    wait_manager()
    assert run('sudo', 'cat', installed).stdout.encode() == original
    assert json.loads(http('/isolation-probe'))['uid'] != os.getuid()
    run('systemctl', 'is-active', '--quiet', 'devstack-notifications.timer')
    if legacy:
        check_clean_installation()
        verifier = '/opt/devstack/scripts/devstack-baseline.py'
        run('sudo', '/usr/bin/python3', '-I', '-S', verifier, 'verify', baseline_id[1])
        print('PASS: failed first upgrade from cached #57 restored verified source and healthy TLS, '
              'retry and seal verification passed', flush=True)
        return baseline_id[1]


def main(session_source, old_services):
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.getuid() != 0
    for port in (80, 443, 3306, 6379, 8025, 1025):
        with socket.create_connection(('127.0.0.1', port), timeout=3):
            pass
    create(SIBLING)
    sibling = PROJECTS / SIBLING
    (sibling / 'public/index.php').write_text(SIBLING_PHP)
    for path in ('storage/app/public', 'database', 'bootstrap/cache'):
        (sibling / path).mkdir(parents=True)
    assert json.loads(wait_http(slug=SIBLING)) == {'uid': os.getuid(), 'smtp': True}

    print('Installing the official Livewire starter through the DevStack daemon', flush=True)
    accepted = create(SLUG, laravel=True)
    key = wait_installer(SLUG, expected_job_id=accepted['job_id'])
    original = registry()[SLUG]
    assert original['project_id'] == key and original['engine_status'] == 'ready'
    legacy_pool = Path(f'/etc/php/8.5/fpm/pool.d/devstack-{SLUG}.conf')
    legacy_socket = Path(f'/run/php/devstack-{SLUG}.sock')
    available = Path(f'/etc/nginx/sites-available/devstack-{SLUG}.conf')
    protected_vhost = f'/var/lib/devstack/isolated-{key}.conf'
    run_dirs = [Path(f'/run/devstack-pilot-{key}-{kind}') for kind in ('php', 'http')]
    certificate = f'/etc/devstack/certs/{SLUG}.pem'
    cert = run('sudo', 'sha256sum', certificate).stdout
    env = (PROJECT / '.env').read_bytes()
    assert all(value in env for value in (b'MAIL_MAILER=smtp', b'MAIL_HOST=127.0.0.1', b'MAIL_PORT=1025'))
    install_routes()
    run('php', 'artisan', 'migrate:status', '--no-interaction', cwd=PROJECT)
    run('composer', 'check-platform-reqs', cwd=PROJECT)
    acl_paths = [str(PROJECT / name) for name in ('', 'public', 'storage', 'database')]
    acl = run('getfacl', '-p', *acl_paths).stdout

    assert 'isolation_id' not in original and legacy_pool.exists()
    assert pilot('status')['status'] == 'not-enrolled'
    assert json.loads(wait_http('/isolation-probe'))['uid'] == os.getuid()
    ordinary_config = run('sudo', 'cat', str(available)).stdout
    rpc('update_config', slug=SLUG, rules='client_max_body_size 32m;')
    assert 'HTTPS/public' in pilot('activate', success=False)
    rpc('update_full_config', slug=SLUG, full_config=ordinary_config)
    # Real failure during systemd PHP preparation. The legacy route and pool
    # remain operational because the isolated cutover has not begun.
    required_cache = PROJECT / 'bootstrap/cache'
    displaced = required_cache.with_name('cache-displaced')
    required_cache.rename(displaced)
    try:
        pilot('activate', success=False)
    finally:
        displaced.rename(required_cache)
    assert registry()[SLUG] == original
    assert legacy_pool.exists() and not available.is_symlink()
    assert all(not path.exists() for path in run_dirs)
    assert json.loads(http('/isolation-probe'))['uid'] == os.getuid()

    print('Activating the registered project and retiring its legacy FPM pool', flush=True)
    assert pilot('activate')['isolated_https']
    assert pilot('activate')['project_id'] == key
    assert pilot('start')['status'] == 'running'
    assert not legacy_pool.exists() and not legacy_socket.exists()
    assert available.readlink() == Path(protected_vhost)
    text = run('sudo', 'cat', protected_vhost).stdout
    assert f'proxy_pass http://unix:{run_dirs[1]}/sockets/http.sock;' in text
    assert 'fastcgi_pass' not in text and 'root ' not in text
    redirect = run('curl', '-sSI', '--noproxy', '*', f'http://{SLUG}.test/isolation-probe?x=1').stdout
    assert f'Location: {BASE}/isolation-probe?x=1' in redirect
    framework_redirect = run('curl', '-sSI', '--noproxy', '*', '--cacert', CA,
                             BASE + '/isolation-redirect').stdout
    assert f'location: {BASE}' in framework_redirect.lower(), framework_redirect
    probe = json.loads(http('/isolation-probe?value=a%2Fb', headers=('X-Forwarded-For: 198.51.100.99',
                      'X-Forwarded-Proto: http', 'X-Forwarded-Host: forged.test')))
    assert probe['uid'] != os.getuid()
    assert probe['request_uri'] == '/isolation-probe?value=a%2Fb'
    assert (probe['scheme'], probe['host'], probe['forwarded']) == ('https', SLUG + '.test', '127.0.0.1')
    assert not any(probe['reachable'].values()), probe
    assert not any(probe[name] for name in ('sibling', 'control', 'writable_source')), probe
    assert json.loads(http('/isolation-probe?accel=1'))['uid'] == probe['uid']
    assert 'izolowanego HTTPS' in rpc('update_config', success=False, slug=SLUG, rules='')
    assert 'izolowanego HTTPS' in rpc('update_full_config', success=False, slug=SLUG, full_config=ordinary_config)

    earlier_seal = seal_with_empty_caches(session_source)
    baseline_id = update_and_rollback(legacy=True)
    check_new_project_isolation()
    generation = secrets.token_hex(16)
    marker = PROJECT / ('devstack-executor-proof-' + generation)
    marker.mkdir(mode=0o700)
    (marker / 'source.txt').write_text(f'DevStack executor proof {generation}\n', encoding='ascii')
    try:
        registered_executor('--ci', key, generation)
    finally:
        (marker / 'source.txt').unlink()
        marker.rmdir()
    assert json.loads(http('/isolation-probe'))['uid'] == probe['uid']
    assert json.loads(http(slug=SIBLING)) == {'uid': os.getuid(), 'smtp': True}

    browser_error = None
    try:
        browser_acceptance()
    except Exception as exc:
        # SMTP and service recovery are independent of the browser fixture.
        # Keep their results and still fail the workflow for a browser error.
        browser_error = exc
        traceback.print_exc()
    else:
        print('PASS: Laravel, Livewire, Flux/Vite, session, upload and SQLite', flush=True)
    assert (PROJECT / '.env').read_bytes() == env
    assert run('getfacl', '-p', *acl_paths).stdout == acl
    assert run('sudo', 'sha256sum', certificate).stdout == cert
    print('PASS: HTTPS, isolated routing, unchanged ACL, TLS and environment, and restricted host access', flush=True)

    assert until(lambda: http('/isolation-smtp-state') == 'ready')
    try:
        assert json.loads(http('/isolation-mail?subject=' + quote(SUBJECT)))['sendmail']
        delivered = until(lambda: (messages if len(messages := test_messages()) == 2 else None))
        assert all(item['From']['Address'] == 'hello@isolation-livewire.test' for item in delivered)
        assert len({item['ID'] for item in delivered}) == 2
    finally:
        ids = [item['ID'] for item in test_messages()]
        if ids:
            mailpit(ids=ids)
            until(lambda: not test_messages())
    host_smtp = run('sudo', 'ss', '-Hlnpt', 'sport', '=', ':1025').stdout
    assert len(host_smtp.splitlines()) == 1 and '127.0.0.1:1025' in host_smtp and 'mailpit' in host_smtp
    run('sudo', 'systemctl', 'stop', 'devstack-mailpit.service')
    try:
        for _ in range(3):
            assert pilot('restart')['status'] == 'running'
            assert http('/isolation-smtp-state') == 'unavailable'
            assert run('systemctl', 'is-active', 'devstack-mailpit', check=False).stdout.strip() == 'inactive'
            assert pilot('stop')['status'] == 'stopped'
            required_cache.rename(displaced)
            try:
                error = pilot('start', success=False)
                assert 'Start failed at php; stopped both components' in error, error
                assert pilot('status')['status'] == 'stopped'
                assert all(not path.exists() for path in run_dirs)
            finally:
                displaced.rename(required_cache)
            assert pilot('start')['status'] == 'running'
            assert json.loads(http('/isolation-probe'))['uid'] == probe['uid']
        print('PASS: three installed restart, failed-start rollback and fresh-start cycles', flush=True)
    finally:
        run('sudo', 'systemctl', 'start', 'devstack-mailpit.service')
    until(lambda: http('/isolation-smtp-state') == 'ready')
    assert 'messages' in mailpit()
    print('PASS: Laravel SMTP and PHP mail use the shared Mailpit; stopped service stays stopped', flush=True)

    # Failure of the actual FPM unit leaves the isolated vhost in place.
    run('sudo', 'systemctl', 'stop', run_dirs[0].name + '.service')
    assert read_status('/isolation-probe')[0] in (502, 503, 504)
    assert not legacy_socket.exists()
    assert json.loads(http(slug=SIBLING))['uid'] == os.getuid()
    pilot('stop')
    assert all(not path.exists() for path in run_dirs)
    identity_path = f'/var/lib/devstack/pilot-{key}/identity-p.json'
    identity = run('sudo', 'cat', identity_path).stdout
    changed = json.loads(identity)
    changed['uid'] += 1
    try:
        run('sudo', 'tee', identity_path, input=json.dumps(changed))
        pilot('start', success=False)
        assert read_status('/isolation-probe')[0] in (502, 503, 504)
    finally:
        run('sudo', 'tee', identity_path, input=identity)

    # Files in /run and the transient units are gone, as after WSL exits.
    # Also reproduce a known interrupted transaction on disk.
    run('sudo', 'rm', str(available))
    run('sudo', 'tee', str(available), input=ordinary_config)
    assert pilot('activate', success=False)
    run('sudo', 'systemctl', 'restart', 'devstackd')
    wait_manager()
    assert available.is_symlink()
    assert json.loads(http('/isolation-probe'))['uid'] == probe['uid']
    assert all(str(path) + '/' not in Path('/proc/self/mountinfo').read_text() for path in run_dirs)
    check_executor_sessions(baseline_id, session_source, old_services, earlier_seal)
    retired = check_registered_checkouts()
    session_journal = str(SESSION_ROOT / 'journal.json')
    before_update = run('sudo', 'sha256sum', session_journal).stdout
    update_and_rollback()
    run('sudo', 'bash', ROLLBACK_CLI, '--rollback-baseline', baseline_id, timeout=120)
    assert not Path(SESSION_CLI).exists()
    wait_manager(legacy=True)
    run('sudo', 'bash', 'scripts/apply-update.sh', cwd=DEV_SOURCE, timeout=120)
    wait_manager()
    assert run('sudo', 'sha256sum', session_journal).stdout == before_update
    assert session_command('status', retired['session_id'])['reason'] == 'revoked'
    refused = session_command('start', '--agent', *(retired[k] for k in
                              ('profile', 'project_id', 'generation', 'agent_id', 'session_id')), success=False)
    assert 'no longer available' in refused
    print('PASS: archived agent grant remained revoked across sealed baseline rollback and re-upgrade', flush=True)
    project = next(project for project in rpc('status')['projects'] if project['slug'] == SLUG)
    assert project['detected_framework']['name'] == 'Laravel'
    check_clean_installation()
    print('PASS: installed code stayed cache-free across the official installer, metadata, runtime, '
          'helper restarts and executor sessions', flush=True)

    # A project with no local-mail opt-in has neither an SMTP listener nor
    # access to another registration's transport.
    assert pilot('activate', SIBLING)['isolated_https']
    assert json.loads(http(slug=SIBLING))['smtp'] is False
    sibling_key = registry()[SIBLING]['project_id']
    assert not Path(f'/run/devstack-pilot-{sibling_key}-php/smtp').exists()
    assert pilot('deactivate', SIBLING)['status'] == 'ordinary'
    wait_http(slug=SIBLING)

    # Explicit return to ordinary, then a fresh activation and managed delete.
    assert pilot('deactivate')['status'] == 'ordinary'
    assert 'isolation_id' not in registry()[SLUG]
    assert not available.is_symlink() and legacy_pool.exists()
    assert json.loads(wait_http('/isolation-probe'))['uid'] == os.getuid()
    assert pilot('activate')['isolated_https']
    delete(SLUG)
    assert SLUG not in registry() and not available.exists() and not legacy_pool.exists()
    assert all(not path.exists() for path in run_dirs)
    assert (PROJECT / '.env').read_bytes() == env
    assert (PROJECT / 'database/database.sqlite').is_file()
    create(SLUG)
    assert registry()[SLUG]['project_id'] != key and 'isolation_id' not in registry()[SLUG]
    registered_executor('--ci-missing', key, generation)
    assert json.loads(wait_http('/isolation-probe'))['uid'] == os.getuid()
    print('PASS: fail-closed failure, identity/drift recovery, real update/rollback, deactivation and delete/recreate',
          flush=True)
    if browser_error is not None:
        raise browser_error


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
