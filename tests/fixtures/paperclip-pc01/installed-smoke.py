"""Installed, model-free Paperclip PC-01 acceptance on disposable Ubuntu CI."""
from contextlib import ExitStack, closing, contextmanager
from email.message import EmailMessage
import hashlib
from http.cookiejar import CookieJar
from http.client import HTTPConnection, HTTPSConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import shutil
import smtplib
import socket
import ssl
import stat
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

HERE = Path(__file__).resolve().parent
SUPPORT = runpy.run_path(str(HERE.parents[1] / 'project-activation-smoke.py'))
PROJECTS = SUPPORT['PROJECTS']
A, B = 'executor-accept-paperclip-a', 'executor-accept-paperclip-b'
AGENT = 'paperclip-pc01'
ACCOUNT = 'devstack-paperclip'
STATE = '/var/lib/devstack-paperclip'
CONTROLLER_STATE = '/var/lib/devstack/executor-sessions'
LEDGER = Path('/var/lib/devstack/paperclip-pc01-runs')
UNIT = 'devstack-pc01-paperclip-ci.service'
SOCKET = 'devstack-paperclip.socket'
POLICY = Path('/etc/devstack/paperclip-pc01.json')
NATIVE_POLICY = Path('/etc/devstack/paperclip-native.json')
PROXY = Path('/etc/nginx/conf.d/devstack-paperclip-pc01-ci.conf')
TLS_DIR = Path('/etc/devstack/certs/paperclip-pc01-ci')
PIN = '1ffe1fecb0d2dab06987d89069fe502842f75d9b'
WORKER_BUDGET_NS = 25_000_000_000
DRAIN_GRACE_NS = 7_000_000_000
READY = b'devstack-pc01:ready\n'
RELEASE = b'devstack-pc01:release\n'
LATE = b'devstack-pc01:late-write\n'
CONTROL_FILES = ['pc01-late-ready.txt', 'pc01-late-release.txt', 'pc01-late-write.txt']
WITHDRAWAL_CASES = ('revoke', 'downgrade')
RUN_UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
GATED_CASES = {'project-cap-release-control', 'project-cap-before-release', 'project-cap-downgrade-before-release'}
WORKLOAD_BROWSER = os.environ.get('PC01_WORKLOAD_BROWSER') == '1'
BROWSER_HELD = {'workload-browser-stop', 'workload-browser-withdraw'}
BROWSER_CASES = BROWSER_HELD | {'workload-browser-no-consent', 'workload-browser-no-service',
                               'workload-browser-read-only', 'workload-browser-homepage', 'workload-browser-withdrawn',
                               'workload-browser-cancel-after-navigation'}
WORKLOAD_MAIL = os.environ.get('PC01_WORKLOAD_MAIL') == '1'
WORKLOAD_CODEX = os.environ.get('PC01_WORKLOAD_CODEX') == '1'
CODEX_ROUTED_EGRESS = os.environ.get('PC01_CODEX_ROUTED_EGRESS') == '1'
CODEX_PRIVATE_STATE = os.environ.get('PC01_CODEX_PRIVATE_STATE') == '1'
CODEX_PRIVATE_ROOT = '/run/devstack-pc01-codex-private-ci'
MAIL_CASES = {'workload-mail-no-consent', 'workload-mail-no-service', 'workload-mail-read-only',
              'workload-mail-capture', 'workload-mail-withdraw', 'workload-mail-withdrawn'}
MAIL_BROWSER_CASE = 'workload-mail-retains-browser'
BROWSER_MAIL_CASE = 'workload-browser-withdraw-retains-mail'
MAINTENANCE_MULTI_CASE = 'maintenance-concurrent-jobs'
MAINTENANCE_MAIL_CASE = 'maintenance-concurrent-private-mail'
MAINTENANCE_MULTI = WORKLOAD_BROWSER and WORKLOAD_MAIL
SIBLING_MAIL_AGENT = 'pc01-sibling-mail-fixture'
BOARD_LABEL = re.compile(r'[a-z][a-z0-9_.-]{0,95}')
BOARD_TIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z')


def board_metadata(value, *, ids=(), labels=(), times=(), flags=()):
    if not isinstance(value, dict):
        return None
    facts = {}
    for fields, pattern in ((ids, RUN_UUID), (labels, BOARD_LABEL), (times, BOARD_TIME)):
        for field in fields:
            item = value.get(field)
            if field in value and (item is None or isinstance(item, str) and pattern.fullmatch(item)):
                facts[field] = item
    for field in flags:
        if isinstance(value.get(field), bool):
            facts[field] = value[field]
    return facts


def board_recovery(action):
    facts = board_metadata(action, ids=('id', 'sourceIssueId'), labels=('status', 'kind', 'cause', 'ownerType'),
                           times=('createdAt', 'updatedAt', 'resolvedAt'))
    if facts is not None:
        facts['source'] = board_metadata(action.get('evidence'), ids=('runId', 'sourceRunId'),
                                         labels=('ownerLossReason', 'workspaceRestoreFailure', 'reason'))
    return facts


def board_run(run):
    facts = board_metadata(run, ids=('id', 'issueId', 'agentId', 'wakeupRequestId', 'retryOfRunId'),
                           labels=('status', 'runtimeMode', 'errorCode', 'invocationSource'),
                           times=('createdAt', 'startedAt', 'finishedAt'))
    result = run.get('resultJson') or {}
    facts['result'] = board_metadata(result, labels=('stopReason', 'timeoutSource', 'failureCause'),
                                     flags=('timeoutFired',))
    facts['execution_wait'] = board_metadata(result.get('executionWait'), ids=('issueId', 'recoveryActionId', 'runId'))
    facts['execution'] = board_metadata(run.get('execution'), ids=('predecessorRunId', 'successorRunId'),
                                        labels=('phase', 'cause'))
    facts['context'] = board_metadata(run.get('contextSnapshot'), ids=('issueId', 'previousRunId', 'taskRetryRequestId'),
                                      labels=('source', 'wakeReason'))
    return facts

BOOT = """
import { randomBytes } from "node:crypto";
process.env.PAPERCLIP_AGENT_JWT_SECRET = randomBytes(32).toString("hex");
const { startServer } = await import("@paperclipai/server");
const instance = await startServer();
const address = instance.server.address();
if (address.address !== "127.0.0.1" || address.port !== Number(process.env.PORT)) {
  await instance.shutdown();
  throw new Error("Unexpected Paperclip listener");
}
"""

WATCH_OUTPUT = r"""
import json, re, sys, time
from pathlib import Path

output = Path(sys.argv[1])
limit = time.monotonic() + 9
last = []
while time.monotonic() < limit:
    try:
        with output.open('r', errors='replace') as stream:
            lines = stream.read(4096).splitlines()
    except FileNotFoundError:
        time.sleep(0.02)
        continue
    facts = []
    for line in lines:
        if re.fullmatch(r'(ready [0-9]+ [0-9]+|complete [0-9]+)', line):
            facts.append(line.split()[0])
        elif line.startswith('bwrap:'):
            facts.append('bubblewrap-diagnostic')
        elif match := re.fullmatch(r'([A-Za-z]+Error)(?:: .*)?', line):
            facts.append(match[1])
        elif match := re.search(r'line ([0-9]+), in ', line):
            facts.append('trace-line-' + match[1])
        elif line.startswith('{'):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get('schema') == 'devstack-pc01-probe-v1':
                facts.append('fixture-result')
    if facts and facts != last:
        print(json.dumps(facts), flush=True)
        last = facts
    time.sleep(0.02)
"""


def cmd(*args, **kwargs):
    return SUPPORT['run'](*map(str, args), **kwargs)


def admin(*args, **kwargs):
    return cmd('sudo', *args, **kwargs)


def claim_port():
    with socket.socket() as peer:
        peer.bind(('127.0.0.1', 0))
        return peer.getsockname()[1]


def until(call, label, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = call()
        if result:
            return result
        time.sleep(0.15)
    raise AssertionError('Timed out waiting for ' + label)


def write_config(path, contents, mode='0600'):
    admin('/usr/bin/install', '-o', 'root', '-g', 'root', '-m', mode, '/dev/stdin', path, input=contents)


class AdminPanel:
    state_path = '/api/paperclip/admin/state'
    stop_path = '/api/paperclip/admin/stop'
    maintenance_path = '/api/paperclip/admin/maintenance'
    origin = 'https://devstack.local'

    def __init__(self):
        ca = admin('cat', '/var/lib/devstack/ca/rootCA.pem').stdout
        self.context = ssl.create_default_context(cadata=ca)
        self.cookie = self.csrf = None

    def request(self, path, status, body=None, *, origin=origin, csrf=True):
        headers = {'Accept': 'application/json'}
        if self.cookie:
            headers['Cookie'] = self.cookie
        if body is not None:
            headers['Content-Type'] = 'application/json'
            if csrf and self.csrf:
                headers['X-CSRF-Token'] = self.csrf
            if origin is not None:
                headers['Origin'] = origin
        with closing(HTTPSConnection('devstack.local', context=self.context, timeout=29)) as conn:
            # Force a loopback connection while retaining the real TLS name.
            conn._create_connection = lambda address, *args: socket.create_connection(('127.0.0.1', address[1]), *args)
            conn.request('GET' if body is None else 'POST', path, None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            assert response.status == status, (path, status, response.status)
            cookie = SimpleCookie(response.getheader('Set-Cookie', ''))
            if 'DEVSTACKSESSID' in cookie:
                self.cookie = cookie['DEVSTACKSESSID'].output(header='', attrs=[]).strip()
            return json.loads(response.read())

    def login(self, password):
        session = self.request('/api/session', 200)
        assert session['password_required'] and not session['authenticated']
        self.csrf = session['csrf']
        session = self.request('/api/login', 200, {'password': password})
        assert session['authenticated']
        self.csrf = session['csrf']

    def state(self):
        response = self.request(self.state_path, 200)
        assert response['ok'] is True
        result = response['result']
        required = {'integration', 'admission', 'projects', 'active', 'default_project_access', 'executors', 'capabilities'}
        assert required <= result.keys() <= required | {'mapping'}
        if result.get('mapping') is not None:
            assert result['admission']['mode'] == 'off'
        assert result['default_project_access'] == 'none'
        assert result['executors']['qwen'] == result['executors']['codex'] == 'unknown'
        assert result['capabilities'] == {
            'stop_exact_run': bool(result['active'].get('runs')),
            'project_profile_write': any(row['set_cap_profiles'] for row in result['projects']),
            'revoke_and_drain': any('none' in row['set_cap_profiles'] for row in result['projects']),
            'emergency_stop': result['admission'].get('action') == 'disable', 'services_write': False,
        }
        return result

    def current(self, target):
        state = self.state()
        expect = {**target, 'state': 'running', 'can_stop': True, 'profile': 'developer'}
        return (state['integration'] == {'state': 'verified'} and state['executors']['model_free'] == 'verified'
                and state['active'] == {'state': 'confirmed', 'runs': [expect]})

    def settled_stop(self, target, outcome):
        response = self.request(self.stop_path, 200, target)
        assert response['ok'] is True
        result = response['result'].copy()
        notification = result.pop('notification_id', None)
        assert notification is None or re.fullmatch(r'op-[0-9a-f]{32}', notification)
        assert result == {**target, 'settlement': 'confirmed', 'outcome': outcome}, (
            'unexpected settlement', result.get('settlement'), result.get('outcome'))


def verify_installed_owner_password(password):
    # Exercise the protected verifier from the installed payload, not the
    # source checkout or a mocked PHP process. This fixture never enrolls an
    # owner and never invokes the recovery launcher or Paperclip account API.
    verifier = '''
import sys
sys.path.insert(0, '/opt/devstack/daemon')
import paperclip_admin
paperclip_admin.recovery_verifier_available()
password = sys.stdin.buffer.read(301)
assert 0 < len(password) < 300
assert paperclip_admin.verify_recovery_password(password + b'x') == 'fresh-auth-required'
assert paperclip_admin.verify_recovery_password(password) == 'confirmed'
'''
    admin('/usr/bin/python3', '-I', '-S', '-B', '-X', 'pycache_prefix=/dev/null',
          '-c', verifier, input=password)
    print('PASS installed Paperclip owner password verifier rejects wrong and accepts correct fixture proof',
          flush=True)


def setup_panel(panel):
    panel.request(panel.state_path, 403)
    password = secrets.token_urlsafe(24)
    admin('/usr/bin/php', '/opt/devstack/scripts/configure-auth.php', '--password', input=(password + '\n') * 2)
    panel.request(panel.state_path, 401)
    panel.login(password)
    verify_installed_owner_password(password)
    state = panel.state()
    assert state['integration'] == {'state': 'blocked', 'reason': 'disabled'}, state
    assert state['active'] == {'state': 'confirmed', 'runs': []} and state['projects'] == []
    print('PASS Paperclip admin password boundary and disabled panel state', flush=True)
    return password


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
    print(f'PC-01 installer diagnostic: phase={phase} category={category}', flush=True)


def provision_project(slug, marker_dir):
    accepted = SUPPORT['create'](slug, laravel=True, starter_kit='none', local_mail=WORKLOAD_MAIL)
    project = SUPPORT['wait_installer'](slug, expected_job_id=accepted.get('job_id'),
                                        report_failure=report_scaffold_failure)
    path = PROJECTS / slug
    (path / 'pc01-marker.txt').write_bytes((HERE / marker_dir / 'pc01-marker.txt').read_bytes())
    path.chmod(0o700)
    return project


def launch_paperclip(work, node, port):
    origin = 'http://127.0.0.1:' + str(port)
    admin('systemd-run', '--quiet', '--collect', '--unit=' + UNIT, '--working-directory=' + str(work / 'paperclip'),
          '--property=User=' + ACCOUNT, '--property=Group=' + ACCOUNT,
          '--property=NoNewPrivileges=yes', '--property=CapabilityBoundingSet=',
          '--property=ProtectHome=yes', '--property=IPAddressDeny=any', '--property=IPAddressAllow=localhost',
          '--property=KillMode=control-group', '--property=RuntimeMaxSec=1200s',
          '--property=StandardOutput=null', '--property=StandardError=null',
          '--', '/usr/bin/env', '-i', 'PATH=' + str(Path(node).parent) + ':/usr/bin:/bin',
          'HOME=' + STATE, 'NODE_ENV=production', 'PORT=' + str(port), 'PAPERCLIP_HOME=' + STATE,
          'PAPERCLIP_DEPLOYMENT_MODE=authenticated', 'PAPERCLIP_DEPLOYMENT_EXPOSURE=private',
          'PAPERCLIP_BIND=loopback', 'PAPERCLIP_AUTH_PUBLIC_BASE_URL=' + origin,
          'PAPERCLIP_AGENT_JWT_DISABLE_LEGACY_FALLBACK=true', 'PAPERCLIP_MIGRATION_AUTO_APPLY=true',
          'PAPERCLIP_TELEMETRY_DISABLED=1', 'PAPERCLIP_DB_BACKUP_ENABLED=false', 'SERVE_UI=false',
          node, '--input-type=module', '--eval', BOOT)
    return origin


class Paperclip:
    def __init__(self, origin, authenticated=True):
        self.origin = origin
        handlers = [ProxyHandler({}), NoRedirects()]
        if authenticated:
            handlers.append(HTTPCookieProcessor(CookieJar()))
        self.reader = build_opener(*handlers)

    def request(self, path, body=None, *, method=None, status=200):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.origin + '/api/' + path, data,
                          {'Content-Type': 'application/json', 'Origin': self.origin}, method=method)
        try:
            with self.reader.open(request, timeout=8) as response:
                assert response.status == status, (method, path, response.status, status)
                return json.load(response)
        except HTTPError as error:
            if error.code == status:
                return None
            raise AssertionError(f'Paperclip {method or "GET"} {path} returned HTTP {error.code}; expected {status}') from None

    def wait_ready(self):
        def ready():
            try:
                reply = self.request('health')
            except (URLError, AssertionError, TimeoutError):
                return None
            if reply['status'] == 'ok':
                return reply
        reply = until(ready, 'the authentic loopback Paperclip instance', 120)
        assert (reply['commit'], reply['deploymentMode'], reply['deploymentExposure']) == (PIN, 'authenticated', 'private')

    def login(self):
        account = self.request('auth/sign-up/email', {
            'name': 'Installed PC-01 receipt reader',
            'email': 'pc01-' + secrets.token_hex(8) + '@example.invalid',
            'password': secrets.token_urlsafe(32),
        })
        claimed = self.request('bootstrap/claim', {}, method='POST')
        assert claimed['claimed'] and claimed['userId'] == account['user']['id']
        health = self.request('health')
        assert health['authReady'] and health['serverVersion'] == '2026.1202.0' and health['commit'] == PIN

    def company(self):
        return self.request('companies', {'name': 'Installed synthetic PC-01'}, status=201)['id']

    def project(self, company, label):
        return self.request(f'companies/{company}/projects', {'name': label}, status=201)['id']

    def agent(self, company):
        return self.request(f'companies/{company}/agents', {
            'name': 'Synthetic DevStack bridge', 'role': 'ceo', 'adapterType': 'process', 'runner': 'legacy',
            'adapterConfig': {'command': '/usr/bin/python3', 'args': ['-I', '-S', '/opt/devstack/daemon/paperclip_pc01.py'],
                              'cwd': STATE, 'timeoutSec': 65, 'graceSec': 3},
            'runtimeConfig': {'heartbeat': {'enabled': False}},
        }, status=201)['id']

    def issue(self, company, project, agent, name, *, status='backlog', description=None):
        extra = {} if description is None else {'description': description}
        return self.request(f'companies/{company}/issues', {
            'projectId': project, 'assigneeAgentId': agent, 'title': name, 'status': status, **extra,
        }, status=201)['id']

    def wake(self, agent, issue):
        reply = self.request(f'agents/{agent}/wakeup', {
            'payload': {'issueId': issue}, 'idempotencyKey': secrets.token_hex(16),
        }, status=202)
        run = reply.get('id')
        assert isinstance(run, str) and RUN_UUID.fullmatch(run), (
            'Paperclip skipped wakeup' if reply.get('status') == 'skipped' else 'Paperclip returned no run UUID')
        return run

    def start_unassigned_task(self, agent, issue, *, allow_initial_liveness=False):
        path = 'issues/' + issue
        task = self.request(path)
        assert (task['id'], task['status'], task['assigneeAgentId']) == (issue, 'todo', None)
        assert self.request(path + '/runs') == [], 'withdrawal task ran before its board start'
        assigned = self.request(path, {'assigneeAgentId': agent}, method='PATCH')
        assert (assigned['id'], assigned['status'], assigned['assigneeAgentId']) == (issue, 'todo', agent)
        run, _ = self.wait_task_attempt(agent, issue, allow_initial_liveness=allow_initial_liveness)
        return run

    def close_test_issue(self, issue, expected_runs):
        path = 'issues/' + issue
        runs = self.request(path + '/runs')
        assert {row['runId'] for row in runs} == set(expected_runs), 'test issue has an unexpected run before closure'
        closed = self.request(path, {'status': 'cancelled', 'assigneeAgentId': None}, method='PATCH')
        assert (closed['id'], closed['status'], closed['assigneeAgentId']) == (issue, 'cancelled', None)
        assert {row['runId'] for row in self.request(path + '/runs')} == set(expected_runs), 'test issue ran during closure'

    def retry_task(self, agent, issue, previous_run):
        path = 'issues/' + issue
        task = self.request(path)
        self.record_resume('before-task-retry', issue, previous_run, task=task)
        assert (task['id'], task['assigneeAgentId']) == (issue, agent)
        assert task['status'] in ('todo', 'in_progress', 'in_review', 'blocked'), 'task is ineligible for board Retry'
        runs = self.request(path + '/runs')
        assert [row['runId'] for row in runs] == [previous_run], 'unexpected task runs before Retry'
        try:
            receipt = self.request(path + '/retry', {'observedRunId': previous_run, 'idempotencyKey': str(uuid4())}, status=202)
            assert (receipt['accepted'], receipt['stale'], receipt['observedRunId']) == (True, False, previous_run)
            retry_id = receipt['requestId']
            assert isinstance(retry_id, str) and RUN_UUID.fullmatch(retry_id)
            run, _ = self.wait_task_attempt(agent, issue, previous_run=previous_run, retry_id=retry_id)
        except (AssertionError, URLError, TimeoutError):
            self.record_resume('awaiting-task-retry', issue, previous_run, inspect=True)
            raise
        return run, retry_id

    def wait_task_attempt(self, agent, issue, *, previous_run=None, retry_id=None, allow_initial_liveness=False):
        path = 'issues/' + issue

        def successor():
            rows = self.request(path + '/runs')
            fresh = [row for row in rows if row['runId'] != previous_run]
            assert len(fresh) <= 1, 'board action produced multiple runs'
            if not fresh:
                return None
            row = fresh[0]
            for identifier in (row['runId'], row['wakeupRequestId']):
                assert isinstance(identifier, str) and RUN_UUID.fullmatch(identifier)
            detail = self.request('heartbeat-runs/' + row['runId'])
            context = detail['contextSnapshot']
            assert (detail['id'], detail['wakeupRequestId'], detail['issueId'], detail['agentId']) == (
                row['runId'], row['wakeupRequestId'], issue, agent)
            if retry_id is None:
                sources = {'issue.update'}
                if allow_initial_liveness:
                    # Paperclip 1ffe1fec's initial assigned-todo dispatcher can
                    # deliver the same assignment before the issue update hook.
                    sources.add('issue.assigned_todo_liveness_dispatch')
                assert (detail['invocationSource'], context['wakeReason'], detail.get('retryOfRunId')) == (
                    'assignment', 'issue_assigned', None) and context['source'] in sources, board_run(detail)
            else:
                assert (detail['invocationSource'], context['wakeReason'], context['previousRunId'],
                        context['taskRetryRequestId']) == ('on_demand', 'task_retry', previous_run, retry_id), board_run(detail)
            return row['runId'], row['wakeupRequestId']

        return until(successor, 'Paperclip to start the exact board-requested run', 35)

    def record_resume(self, stage, issue, previous_run, *, task=None, successor=None, inspect=False):
        unavailable = []

        def snapshot(label, path):
            try:
                return self.request(path)
            except (AssertionError, URLError, TimeoutError):
                unavailable.append(label)
                return None

        path = 'issues/' + issue
        if task is None:
            task = snapshot('task', path) or {}
        facts = {'stage': stage, 'issue': issue, 'previous_run': previous_run,
                 'task': board_metadata(task, ids=('id', 'assigneeAgentId', 'executionRunId', 'checkoutRunId'),
                                        labels=('status',)),
                 'blocker': board_metadata(task.get('executionBlocker'), ids=('recoveryActionId', 'runId', 'agentId'),
                                           labels=('cause', 'runStatus'), flags=('canRetry', 'canContinue', 'workspaceRepairRequired')),
                 'active_action': board_recovery(task.get('activeRecoveryAction'))}
        if successor is not None:
            facts['successor'] = board_run(successor)
        if inspect:
            blocker = facts['blocker'] or {}
            source_ids = dict.fromkeys(filter(None, (previous_run, blocker.get('runId'))))
            facts['sources'] = []
            for source in source_ids:
                run = snapshot('source-run', 'heartbeat-runs/' + source)
                recovery = snapshot('source-recovery', path + '/recovery-actions?inspectSourceRunId=' + source)
                facts['sources'].append({'id': source, 'run': board_run(run) if run else None,
                                         'recovery_actions': [board_recovery(row) for row in (recovery or {}).get('actions', [])]})
        if unavailable:
            facts['unavailable'] = unavailable
        line = json.dumps({'paperclip_lifecycle': facts}, sort_keys=True)
        print(line, flush=True)
        with (Path(os.environ['PC01_EVIDENCE_DIR']) / 'paperclip-lifecycle.jsonl').open('a') as stream:
            stream.write(line + '\n')

    def settled(self, issue, run):
        def terminal():
            row = self.request('heartbeat-runs/' + run)
            if row['status'] in ('succeeded', 'failed', 'cancelled', 'timed_out'):
                return row
        row = until(terminal, 'terminal Paperclip run', 80)
        assert (row['id'], row['issueId'], row['scopeKind'], row['runtimeMode']) == (run, issue, 'issue', 'legacy')
        return row

    def receipts(self, issue, run, agent):
        comments = self.request(f'issues/{issue}/comments')
        rows = [row for row in comments if row.get('createdByRunId') == run]
        assert all(row['authorAgentId'] == agent for row in rows)
        return rows

    def cancel(self, run):
        self.request('heartbeat-runs/' + run + '/cancel', {}, method='POST')


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReleaseCheck:
    def __init__(self, issue, session, *, timeout=3.5):
        self.timeout = timeout
        self.issue_path = f'/api/issues/{issue}?view=core'
        self.session = session
        self.arrived = Event()
        self.released = Event()
        self.timed_out = Event()


class ReleaseGate:
    """Hold the selected fixture issue's authority check after its worker connects."""

    def __init__(self):
        self.check = None
        gate = self

        class GateRequest(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def do_GET(self):
                if self.headers.get('Authorization') or self.headers.get('X-Paperclip-Run-Id'):
                    self.send_error(403)
                    return
                check = gate.check
                if check is not None and self.headers.get('X-PC01-Fixture-URI') == check.issue_path:
                    marker = Path(CONTROLLER_STATE) / ('session-' + check.session) / 'paperclip-pc01.json'
                    if admin('test', '-f', marker, check=False).returncode == 0:
                        check.arrived.set()
                        if not check.released.wait(check.timeout):
                            check.timed_out.set()
                            self.send_error(503)
                            return
                self.send_response(204)
                self.end_headers()

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), GateRequest)
        self.port = self.server.server_port
        self.thread = Thread(target=self.server.serve_forever)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        if self.check is not None:
            self.check.released.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def proxy(api_port, tls_port, gate, gated_issues):
    # The installed controller invokes Nginx from its private /tmp namespace.
    admin('install', '-m', '0700', '-d', TLS_DIR)
    cert, key = TLS_DIR / 'proxy.pem', TLS_DIR / 'proxy-key.pem'
    admin('openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-noenc', '-days', '1',
          '-subj', '/CN=DevStack-PC01-CI', '-out', cert, '-keyout', key)
    admin('chmod', '0600', key)
    assert all(RUN_UUID.fullmatch(issue) for issue in gated_issues)
    gated_locations = ''.join(f"""
    location = /api/issues/{issue} {{
        auth_request /pc01-fixture-gate;
        proxy_pass http://127.0.0.1:{api_port};
        proxy_set_header Host 127.0.0.1:{api_port};
        proxy_set_header Authorization $http_authorization;
        proxy_set_header X-Paperclip-Run-Id $http_x_paperclip_run_id;
    }}
""" for issue in gated_issues)
    write_config(PROXY, f"""
server {{
    listen 127.0.0.1:{tls_port} ssl;
    ssl_certificate {cert};
    ssl_certificate_key {key};
    access_log off;
{gated_locations}
    location = /pc01-fixture-gate {{
        internal;
        proxy_pass http://127.0.0.1:{gate.port};
        proxy_pass_request_body off;
        proxy_pass_request_headers off;
        proxy_set_header Content-Length "";
        proxy_set_header X-PC01-Fixture-URI $request_uri;
    }}
    location /api/ {{
        proxy_pass http://127.0.0.1:{api_port};
        proxy_set_header Host 127.0.0.1:{api_port};
        proxy_set_header Authorization $http_authorization;
        proxy_set_header X-Paperclip-Run-Id $http_x_paperclip_run_id;
    }}
}}
""", '0644')
    admin('nginx', '-t')
    admin('systemctl', 'reload', 'nginx')
    return admin('openssl', 'x509', '-in', cert, '-noout', '-fingerprint', '-sha256').stdout.strip().split('=', 1)[1].replace(':', '').lower()


def install_policy(port, pin, company, agent, projects, late_issues, browser_issues=(), mail_issues=(), *,
                   codex_issue=None, complete_read_only_issue=None):
    policy = {
        'api_port': port, 'api_cert_sha256': pin, 'company_id': company, 'agent_id': agent,
        'projects': projects, 'late_write_issue_ids': late_issues,
    }
    if browser_issues:
        policy['browser_issue_ids'] = list(browser_issues)
    if mail_issues:
        policy['mail_issue_ids'] = list(mail_issues)
    if complete_read_only_issue:
        policy['complete_read_only_issue_id'] = complete_read_only_issue
    if codex_issue:
        policy['codex_issue_id'] = codex_issue
        temporary = POLICY.with_suffix('.ci-next')
        write_config(temporary, json.dumps(policy))
        admin('/usr/bin/mv', '-T', temporary, POLICY)
    else:
        write_config(POLICY, json.dumps(policy))


def verify_service_boundary():
    ids = admin('-u', ACCOUNT, '/usr/bin/id', '-nG').stdout.split()
    assert ids == [ACCOUNT], ids
    probe = """
from pathlib import Path
import errno, socket, sys
for raw in sys.argv[1:]:
    root = Path(raw)
    for path, mode in ((root / 'pc01-marker.txt', 'rb'), (root / 'pc01-direct.txt', 'xb')):
        try:
            with path.open(mode):
                raise AssertionError('unexpected direct project access')
        except OSError as error:
            assert error.errno in (errno.EACCES, errno.EPERM)
with socket.socket(socket.AF_UNIX) as client:
    assert client.connect_ex('/run/devstack/control.sock') in (errno.EACCES, errno.EPERM)
"""
    admin('-u', ACCOUNT, '/usr/bin/python3', '-I', '-S', '-c', probe, PROJECTS / A, PROJECTS / B)


def inventory():
    if admin('test', '-d', CONTROLLER_STATE, check=False).returncode:
        return []
    return admin('find', CONTROLLER_STATE, '-maxdepth', '1', '-type', 'd', '-name', 'session-*').stdout.splitlines()


def controller_checkpoint():
    return admin('sha256sum', Path(CONTROLLER_STATE) / 'journal.json').stdout.split()[0]


def worker_journal_cursor():
    lines = admin('journalctl', '--quiet', '--no-pager', '-n', '1', '-o', 'json', '--output-fields=__CURSOR').stdout.splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])['__CURSOR']


def worker_starts_since(cursor):
    events = admin('journalctl', '--quiet', '--no-pager', '--after-cursor=' + cursor, '-o', 'json', '--output-fields=UNIT',
                   'MESSAGE_ID=7d4958e842da4a758f6c1cdc7b36dcc5', 'MESSAGE_ID=39f53479d3a045ac8e11786248231fbf')
    return [unit for line in events.stdout.splitlines()
            if isinstance(unit := json.loads(line).get('UNIT'), str)
            and re.fullmatch(r'devstack-executor-session-[a-f0-9]{32}\.service', unit)]


def claim_without_dispatch(run):
    assert RUN_UUID.fullmatch(run)
    assert admin('stat', '-c', '%s %u %a', '--', LEDGER / run).stdout.split() == ['0', '0', '600'], (
        'expected an exact claim without a durable dispatch settlement')


def writer_audit():
    path = Path(CONTROLLER_STATE) / 'paperclip-writer-conflicts.json'
    if admin('test', '-e', path, check=False).returncode:
        return []
    assert admin('stat', '-c', '%u %g %a', '--', path).stdout.split() == ['0', '0', '600']
    return json.loads(admin('cat', path).stdout)


def writer_evidence(before, holder, requester, *, holder_run=None, request_run=None, generation=None):
    after = writer_audit()
    assert len(after) == len(before) + 1 and after[:-1] == before, 'expected one new live writer-denial decision'
    event = after[-1]
    assert (event['reason'], event['holder_session'], event['holder_run'],
            event['request_session'], event['request_run']) == ('writer-conflict', holder, holder_run, requester, request_run)
    if generation is not None:
        assert event['request_generation'] == generation
    return event


def verify_namespace(sid):
    unit = SUPPORT['executor_unit'](sid)
    cgroup = cmd('systemctl', 'show', '--property=ControlGroup', '--value', unit).stdout.strip()
    assert cgroup == '/system.slice/' + unit, cgroup
    check = """
from pathlib import Path
import os, sys
group = Path('/sys/fs/cgroup' + sys.argv[1])
for entry in group.rglob('cgroup.procs'):
    for pid in entry.read_text().split():
        root = Path('/proc') / pid / 'root'
        marker = root / 'workspace/pc01-marker.txt'
        try:
            if marker.read_bytes() != b'devstack-pc01:project-a\\n':
                continue
            assert not os.path.lexists(root / sys.argv[2].lstrip('/'))
            assert not os.path.lexists(root / 'run/devstack/control.sock')
            assert not os.path.lexists(root / 'run/devstack-paperclip.sock')
            flags = os.statvfs(marker.parent).f_flag
            mask = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
            assert flags & mask == mask and not flags & os.ST_RDONLY
            print(pid)
            raise SystemExit(0)
        except (FileNotFoundError, PermissionError):
            continue
raise SystemExit(1)
"""
    observed = admin('/usr/bin/python3', '-I', '-S', '-c', check, cgroup, PROJECTS / B)
    assert observed.stdout.strip().isdigit()
    return cgroup


def verify_drain(sid, cgroup=None):
    SUPPORT['session_cleanup'](sid)
    if cgroup:
        directory = Path('/sys/fs/cgroup' + cgroup)
        until(lambda: not directory.exists(), 'the exact worker cgroup to disappear', 8)


def private_mail_namespace(sid):
    directory = Path('/sys/fs/cgroup/system.slice') / SUPPORT['executor_unit'](sid)
    processes = (directory / 'cgroup.procs').read_text().splitlines()
    mailpit = [pid for pid in processes if admin('readlink', f'/proc/{pid}/exe', check=False).stdout.strip()
               == '/opt/devstack-mailpit/mailpit']
    assert len(mailpit) == 1
    namespace = admin('readlink', f'/proc/{mailpit[0]}/ns/net').stdout.strip()
    assert re.fullmatch(r'net:\[\d+\]', namespace)
    return namespace


@contextmanager
def sibling_mailbox(project):
    grant = SUPPORT['session_command']('grant', 'developer', project, secrets.token_hex(16), SIBLING_MAIL_AGENT,
                                       '--services', 'private_mail')
    sid = grant['session_id']
    slots = ('profile', 'project_id', 'generation', 'agent_id', 'session_id')
    worker = subprocess.Popen(['sudo', '/usr/bin/python3', '-I', '-S', SUPPORT['SESSION_CLI'], 'start', '--agent',
                               *(grant[key] for key in slots), '--', '/usr/bin/python3', '-I', '-S', '-c',
                               (HERE / 'sibling-mail.py').read_text()], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        def receive(expected):
            assert select.select([worker.stdout], [], [], 12)[0], 'Sibling mailbox did not respond'
            assert worker.stdout.readline() == expected

        def check():
            assert SUPPORT['session_command']('status', sid)['state'] == 'running'
            worker.stdin.write(b'check\n')
            worker.stdin.flush()
            receive(b'sibling inbox unchanged\n')

        receive(b'sibling inbox ready\n')
        yield private_mail_namespace(sid), check
    finally:
        worker.stdin.close()
        SUPPORT['session_command']('grant', 'none', project, SIBLING_MAIL_AGENT)
        worker.wait(timeout=10)
        worker.stdout.close()
        verify_drain(sid)


class Cases:
    def __init__(self, paperclip, company, agent, projects, local, late, gate, panel, browser):
        self.paperclip, self.company, self.agent = paperclip, company, agent
        self.projects, self.local, self.late = projects, local, late
        self.session = None
        self.gate, self.panel, self.browser = gate, panel, browser
        self.root = PROJECTS / A
        self.receipts = Path(os.environ['PC01_EVIDENCE_DIR']) / 'cases.jsonl'

    def record(self, case, *, keep_issue=False, **facts):
        if 'issue' in facts and not keep_issue:
            self.paperclip.close_test_issue(facts['issue'], (facts['run'],))
        proof = {'case': case, 'outcome': 'passed', **facts}
        row = json.dumps(proof, sort_keys=True)
        print(row, flush=True)
        with self.receipts.open('a') as stream:
            stream.write(row + '\n')

    def issue(self, name, project=A):
        return self.paperclip.issue(self.company, self.projects[project], self.agent, name)

    def grant(self, profile, *, service=''):
        suffix = ('--services', service) if profile == 'developer' else ()
        grant = SUPPORT['session_command']('grant', profile, self.local[A], secrets.token_hex(16), AGENT, *suffix)
        assert grant['state'] == 'authorized', grant
        self.session = grant['session_id']
        return grant

    def set_project_cap(self, previous_revision, profile, *, width=None, controller=False):
        target = {'project_id': self.local[A], 'profile': profile, 'previous_revision': previous_revision}
        if controller:
            result = SUPPORT['session_command']('set-paperclip-project-cap', self.local[A], previous_revision, profile)
        elif self.browser and width:
            result = self.browser.change_cap(target, width)
        else:
            response = self.panel.request('/api/paperclip/admin/access', 200, target)
            assert response['ok'] is True
            result = response['result']
        assert (result['state'], result['project_id'], result['cap']['profile']) == ('confirmed', self.local[A], profile)
        assert result['cap']['revision'] != previous_revision
        return result

    def project_cap(self):
        script = '''
import json, sys
sys.path.insert(0, '/opt/devstack/daemon')
from paperclip_project_cap import read
from project_executor_sessions import registry_lock
with registry_lock():
    state = read(sys.argv[1])
    print(json.dumps({key: state[key] for key in ('profile', 'revision', 'draining')} |
                     {'services': state.get('services', [])}))
'''
        return json.loads(admin('/usr/bin/python3', '-I', '-S', '-c', script, self.local[A]).stdout)

    def cap_denied(self, name):
        checkpoint = controller_checkpoint()
        cursor = worker_journal_cursor()
        run = self.denied(name)
        claim_without_dispatch(run)
        assert controller_checkpoint() == checkpoint
        assert not worker_starts_since(cursor)

    def service_consent(self, service, enabled, *, live=False):
        cap = self.project_cap()
        selection = cap.get('services', [])
        desired = [item for item in ('browser', 'private_mail')
                   if (enabled if item == service else item in selection)]
        target = {'project_id': self.local[A], 'previous_revision': cap['revision'], 'profile': 'developer',
                  'services': desired}
        if self.browser:
            receipt = self.browser.change_service_consent(target, service, 320 if enabled else 360, live=live)
        else:
            reply = self.panel.request('/api/paperclip/admin/access', 200, target)
            assert reply['ok'] is True
            receipt = reply['result']
        assert receipt['state'] == 'confirmed' and receipt['cap']['profile'] == 'developer'
        assert receipt['cap']['revision'] != cap['revision']
        assert receipt['cap']['services'] == desired
        return receipt

    def browser_consent(self, enabled):
        return self.service_consent('browser', enabled)

    def service_workload_denied(self, name):
        checkpoint = controller_checkpoint()
        cursor = worker_journal_cursor()
        run = self.denied(name, issue=self.late[name])
        claim_without_dispatch(run)
        assert controller_checkpoint() == checkpoint and not worker_starts_since(cursor)

    def hold_browser_workload(self, name, *, withdraw):
        issue = self.late[name]
        sid = self.session
        self.gate.check = check = ReleaseCheck(issue, sid)
        run = self.wake(issue)
        try:
            assert check.arrived.wait(12), 'browser worker did not reach the release gate'
            assert self.invocation(sid)['run_id'] == run
            assert self.invocation(sid)['mode'] == 'browser-homepage'
            groups = []
            for unit in (SUPPORT['executor_unit'](sid), f'devstack-browser-{sid}.service'):
                group = admin('systemctl', 'show', '--property=ControlGroup', '--value', unit).stdout.strip()
                assert group == f'/system.slice/{unit}'
                cgroup = Path('/sys/fs/cgroup' + group)
                assert 'populated 1' in (cgroup / 'cgroup.events').read_text().splitlines()
                groups.append(cgroup)
            output = Path(CONTROLLER_STATE) / ('session-' + sid) / 'output'
            admin('test', '-f', output)
            admin('test', '!', '-s', output)
            project = next(row for row in self.panel.state()['projects'] if row['project_id'] == self.local[A])
            assert project['browser']['consent'] == 'on' and project['browser']['effective'] == 'unknown'
            if withdraw:
                fixture = self.root / 'public/paperclip-browser.html'
                expected = fixture.read_bytes()
                fixture.unlink()
                try:
                    assert self.browser_consent(False)['drain'] == 'confirmed'
                finally:
                    fixture.write_bytes(expected)
                self.settlement(sid, run, 'finished', 'revoked')
            else:
                self.settlement(sid, run, 'authorized', 'stopped')
            verify_drain(sid, groups[0].as_posix().removeprefix('/sys/fs/cgroup'))
            for group in groups:
                assert not group.exists() or 'populated 0' in (group / 'cgroup.events').read_text().splitlines()
        finally:
            check.released.set()
        assert not check.timed_out.is_set(), 'authority gate elapsed before explicit browser cleanup'
        assert self.paperclip.settled(issue, run)['status'] == 'failed'
        self.record(name, issue=issue, run=run, session=sid, worker_drained=True, companion_drained=True,
                    withdrawn_without_fixture=withdraw,
                    developer_ceiling=self.project_cap()['profile'] == 'developer')

    def cancel_browser_workload(self):
        name = 'workload-browser-cancel-after-navigation'
        issue, sid = self.late[name], self.session
        worker_unit, browser_unit = SUPPORT['executor_unit'](sid), f'devstack-browser-{sid}.service'
        cursor = worker_journal_cursor()
        run = self.wake(issue)

        def chromium_arrived():
            log = admin('journalctl', '--quiet', '--no-pager', '--after-cursor=' + cursor, '-u', browser_unit,
                        'MESSAGE=Paperclip fixed homepage awaiting readiness', '-o', 'cat')
            return log.stdout.splitlines() == ['Paperclip fixed homepage awaiting readiness']

        until(chromium_arrived, 'Chromium to open the fixed local page', 15)
        def effective_browser():
            state = self.panel.state()
            row = next((value for value in state['projects'] if value['project_id'] == self.local[A]), None)
            if row and row['browser']['effective'] == 'active':
                assert row['browser']['consent'] == 'on'
                assert state['integration'] == {'state': 'verified'}
                assert any((item['run_id'], item['session_id']) == (run, sid) for item in state['active']['runs'])
                return row
            return None

        until(effective_browser, 'the exact live managed browser observation', 4.5)
        if self.browser:
            self.browser.browser_state(self.local[A], True, 'Aktywne', 360)
        marker = self.invocation(sid)
        assert (marker['run_id'], marker['mode']) == (run, 'browser-homepage')
        groups = [Path('/sys/fs/cgroup/system.slice') / unit for unit in (worker_unit, browser_unit)]
        assert all('populated 1' in (group / 'cgroup.events').read_text().splitlines() for group in groups)
        assert not self.paperclip.receipts(issue, run, self.agent)
        self.paperclip.cancel(run)
        until(lambda: all(not group.exists() for group in groups), 'independent worker and companion drain', 12)
        assert self.paperclip.settled(issue, run)['status'] == 'cancelled'
        assert self.status()['state'] == 'authorized'
        self.settlement(sid, run, 'authorized', 'stopped')
        verify_drain(sid, f'/system.slice/{worker_unit}')
        assert not self.paperclip.receipts(issue, run, self.agent)
        self.record(name, issue=issue, run=run, session=sid, chromium_opened=True, paperclip_cancelled=True,
                    worker_drained=True, companion_drained=True, devstack_outcome='stopped', observed_browser=True)

    def browser_workload(self):
        (self.root / 'public/paperclip-browser.html').write_text(
            '<!doctype html><title>DevStack Paperclip browser fixture</title><p>Private fixture</p>'
            '<script>setTimeout(() => { document.documentElement.dataset.ready = "yes"; }, 6000);</script>\n')
        rows = {row['project_id']: row for row in self.panel.state()['projects']}
        initial = rows[self.local[A]]
        assert initial['browser'] == {'consent': 'off', 'effective': 'inactive', 'supported': True, 'set_consent': ['on']}
        assert rows[self.local[B]]['browser']['set_consent'] == []
        if self.browser:
            self.browser.browser_state(self.local[B], None, '', 320)
            self.browser.browser_state(self.local[A], False, 'Nieaktywne', 320)
        base = {'project_id': self.local[A], 'previous_revision': initial['cap']['revision'],
                'profile': 'developer', 'services': ['browser']}
        for args in ({'origin': None}, {'csrf': False}):
            self.panel.request('/api/paperclip/admin/access', 403, base, **args)
        self.panel.request('/api/paperclip/admin/access', 422, {**base, 'profile': 'read-only'})
        self.panel.request('/api/paperclip/admin/access', 422, {**base, 'services': ['mail']})
        self.grant('developer', service='browser')
        self.service_workload_denied('workload-browser-no-consent')
        assert self.browser_consent(True)['drain'] == 'not_required'
        self.panel.request('/api/paperclip/admin/access', 409, {**base, 'services': []})
        row = next(row for row in self.panel.state()['projects'] if row['project_id'] == self.local[A])
        assert row['browser'] == {'consent': 'on', 'effective': 'inactive', 'supported': True, 'set_consent': ['off']}
        self.grant('developer')
        self.service_workload_denied('workload-browser-no-service')
        self.grant('read-only')
        self.service_workload_denied('workload-browser-read-only')
        self.grant('developer', service='browser')
        self.verify_browser_homepage('workload-browser-homepage')
        self.cancel_browser_workload()
        self.hold_browser_workload('workload-browser-stop', withdraw=False)
        self.hold_browser_workload('workload-browser-withdraw', withdraw=True)
        assert self.project_cap()['profile'] == 'developer'
        self.grant('developer', service='browser')
        self.service_workload_denied('workload-browser-withdrawn')
        row = next(row for row in self.panel.state()['projects'] if row['project_id'] == self.local[A])
        assert row['browser']['consent'] == 'off' and row['browser']['effective'] == 'inactive'
        if self.browser:
            self.browser.browser_state(self.local[A], False, 'Nieaktywne', 360)
        self.grant('developer')
        self.allowed('workload-checkout-after-browser-withdrawal', 'create, edit and delete verified')

    def verify_browser_homepage(self, name):
        issue = self.late[name]
        run = self.wake(issue)
        comment = self.result(name, issue, run, 'passed', session=self.session)
        assert self.paperclip.receipts(issue, run, self.agent)[0]['body'].endswith(' | fixture homepage title verified')
        proof = self.settlement(self.session, run, 'authorized', 'passed')
        assert proof['operation'] == 'fixture homepage title verified'
        verify_drain(self.session)
        self.record(name, issue=issue, run=run, session=self.session, comment=comment, title_verified=True)

    def mail_workload(self):
        # The runner's own disposable mailbox is a concurrent control. Its
        # message must still be the latest after both private SMTP operations.
        sentinel = EmailMessage()
        sentinel['From'] = sentinel['To'] = 'host-fixture@devstack.invalid'
        sentinel['Subject'] = f'Runner mailbox control {uuid4()}'
        sentinel.set_content('Synthetic CI control.\n')
        with smtplib.SMTP('127.0.0.1', 1025, local_hostname='localhost', timeout=5) as smtp:
            assert not smtp.send_message(sentinel)

        def host_message():
            with closing(HTTPConnection('127.0.0.1', 8025, timeout=3)) as mailbox:
                mailbox.request('GET', '/api/v1/message/latest/raw')
                with mailbox.getresponse() as response:
                    assert response.status == 200
                    raw = response.read(4097)
                    assert len(raw) <= 4096
                    return raw

        host_capture = host_message()
        assert str(sentinel['Subject']).encode() in host_capture
        self.grant('developer', service='private_mail')
        self.service_workload_denied('workload-mail-no-consent')
        before = self.project_cap()
        target = {'project_id': self.local[A], 'previous_revision': before['revision'], 'profile': 'developer',
                  'services': ['private_mail']}
        if self.browser:
            self.browser.access_denials(target)
            self.browser.service_state(self.local[A], 'private_mail', False, 'Nieaktywne', 320)
        assert self.service_consent('private_mail', True)['drain'] == 'not_required'
        self.panel.request('/api/paperclip/admin/access', 409, target)
        current = self.project_cap()
        assert current['services'] == ['private_mail']
        # Replacing the whole selection to flip both services is refused by the
        # panel authority even though the root recovery command can select both.
        self.panel.request('/api/paperclip/admin/access', 503,
                           {**target, 'previous_revision': current['revision'], 'services': ['browser']})
        assert self.project_cap() == current
        if WORKLOAD_BROWSER:
            assert self.browser_consent(True)['drain'] == 'not_required'
        if self.browser:
            self.browser.service_state(self.local[A], 'private_mail', True, 'Nieaktywne', 320)
        self.grant('developer')
        self.service_workload_denied('workload-mail-no-service')
        self.grant('read-only')
        self.service_workload_denied('workload-mail-read-only')
        self.grant('developer', service='private_mail')
        with sibling_mailbox(self.local[B]) as (sibling_net, check_sibling):
            if WORKLOAD_BROWSER:
                assert self.project_cap()['services'] == ['browser', 'private_mail']
                assert self.browser_consent(False)['drain'] == 'confirmed'
                assert self.project_cap()['services'] == ['private_mail']
                if self.browser:
                    self.browser.browser_state(self.local[A], False, 'Nieaktywne', 360)
                    self.browser.service_state(self.local[A], 'private_mail', True, 'Nieaktywne', 360)
                previous_session = self.session
                self.grant('developer', service='private_mail')
                assert self.session != previous_session
                self.verify_mail_capture(BROWSER_MAIL_CASE, host_capture, host_message, check_sibling,
                                         browser_withdrawal_confirmed=True, mail_consent_retained=True)
                assert self.browser_consent(True)['drain'] == 'not_required'
            self.capture_and_withdraw_mail(host_capture, host_message, sibling_net, check_sibling)
        self.grant('developer', service='private_mail')
        self.service_workload_denied('workload-mail-withdrawn')
        if WORKLOAD_BROWSER:
            self.grant('developer', service='browser')
            self.verify_browser_homepage(MAIL_BROWSER_CASE)

    def verify_mail_capture(self, name, host_capture, host_message, check_sibling, **facts):
        issue, sid = self.late[name], self.session
        run = self.wake(issue)
        comment = self.result(name, issue, run, 'passed', session=sid)
        assert self.settlement(sid, run, 'authorized', 'passed')['operation'] == 'private test message verified'
        assert self.paperclip.receipts(issue, run, self.agent)[0]['body'].endswith(' | private test message verified')
        verify_drain(sid)
        assert host_message() == host_capture
        check_sibling()
        self.record(name, issue=issue, run=run, session=sid, comment=comment,
                    host_mailbox_unchanged=True, sibling_mailbox_unchanged=True, **facts)

    def capture_and_withdraw_mail(self, host_capture, host_message, sibling_net, check_sibling):
        self.verify_mail_capture('workload-mail-capture', host_capture, host_message, check_sibling)
        sid = self.session
        name = 'workload-mail-withdraw'
        issue = self.late[name]
        run = self.wake(issue)
        output = Path(CONTROLLER_STATE) / ('session-' + sid) / 'output'
        proof_line = '{"schema":"devstack-paperclip-mail-v1","message":true}'
        until(lambda: proof_line in admin('cat', output, check=False).stdout.splitlines(),
              'the private message capture inside the live worker', 15)
        marker = self.invocation(sid)
        assert (marker['run_id'], marker['mode']) == (run, 'private-mail')
        cgroup = '/system.slice/' + SUPPORT['executor_unit'](sid)
        assert private_mail_namespace(sid) not in (sibling_net, admin('readlink', '/proc/1/ns/net').stdout.strip())
        assert not self.paperclip.receipts(issue, run, self.agent)
        assert self.service_consent('private_mail', False, live=True)['drain'] == 'confirmed'
        self.settlement(sid, run, 'finished', 'revoked')
        verify_drain(sid, cgroup)
        assert self.paperclip.settled(issue, run)['status'] == 'failed'
        assert self.project_cap().get('services', []) == (['browser'] if WORKLOAD_BROWSER else [])
        if self.browser:
            self.browser.service_state(self.local[A], 'private_mail', False, 'Nieaktywne', 360)
            self.browser.browser_state(self.local[A], True, 'Nieaktywne', 360)
        assert host_message() == host_capture
        check_sibling()
        self.record(name, issue=issue, run=run, session=sid, mailpit_drained=True, separate_network=True,
                    host_mailbox_unchanged=True, sibling_mailbox_unchanged=True,
                    browser_consent_retained=True, developer_ceiling=True)


    def check_cap_release(self, name, cap, change=None):
        issue = self.late[name]
        sid = self.session
        self.gate.check = check = ReleaseCheck(issue, sid)
        cursor = worker_journal_cursor()
        revision = cap['revision']
        try:
            run = self.wake(issue)
            assert check.arrived.wait(12), 'worker never reached the held release check'
            marker = self.invocation(sid)
            assert (marker['run_id'], marker['cap_revision']) == (run, revision)
            cgroup = admin('systemctl', 'show', '--property=ControlGroup', '--value', SUPPORT['executor_unit'](sid)).stdout.strip()
            assert cgroup and (Path('/sys/fs/cgroup' + cgroup) / 'cgroup.events').exists()
            output = Path(CONTROLLER_STATE) / ('session-' + sid) / 'output'
            admin('test', '-f', output)
            admin('test', '!', '-s', output)
            if change is None:
                assert self.project_cap()['revision'] == revision
            else:
                changed = self.set_project_cap(revision, change, controller=True)
                assert changed['drain'] == ('confirmed' if change == 'read-only' else 'not_required')
                admin('test', '!', '-s', output)
        finally:
            check.released.set()
        assert not check.timed_out.is_set(), 'authority gate elapsed before the fixture released it'
        if change is None:
            operation = 'write denied (EROFS)'
            comment = self.result(name, issue, run, 'passed', operation=operation, session=sid)
            self.settlement(sid, run, 'authorized', 'passed')
            facts = {'revision_unchanged': True, 'first_release': 'passed', 'comment': comment, 'operation': operation}
        else:
            assert self.paperclip.settled(issue, run)['status'] == 'failed'
            self.settlement(sid, run, 'authorized', 'stopped')
            message = f'DevStack PC-01 release refused: cap-revision-changed run {run} session {sid}'

            def exact_refusal():
                events = admin('journalctl', '--quiet', '--no-pager', '--after-cursor=' + cursor,
                               '-u', 'devstack-paperclip@*.service', '-o', 'cat', 'MESSAGE=' + message)
                return events.stdout.splitlines().count(message) == 1

            until(exact_refusal, 'the exact cap-revision refusal in the service journal', 6)
            facts = {'first_release_fenced': True, 'refusal_reason': 'cap-revision-changed',
                     'from_profile': cap['profile'], 'to_profile': change}
        verify_drain(sid, cgroup)
        self.record(name, issue=issue, run=run, session=sid, verified_drain=True, **facts)
        return cap if change is None else changed['cap']

    def status(self):
        return SUPPORT['session_command']('status', self.session, success=None)

    def wake(self, issue):
        return self.paperclip.wake(self.agent, issue)

    def invocation(self, session):
        marker = Path(CONTROLLER_STATE) / ('session-' + session) / 'paperclip-pc01.json'
        result = admin('cat', marker, check=False)
        return json.loads(result.stdout) if result.returncode == 0 else None

    def result(self, case, issue, run, outcome, *, operation=None, session=None, previous_run=None):
        settled = self.paperclip.settled(issue, run)
        receipts = self.paperclip.receipts(issue, run, self.agent)
        if settled['status'] != ('succeeded' if outcome == 'passed' else 'failed') or len(receipts) != 1:
            if previous_run is not None:
                self.paperclip.record_resume('successor-failed-assertion', issue, previous_run,
                                             successor=settled, inspect=True)
            self.failure_receipt(case, 'result', issue, run, outcome, settled, receipts, session)
            raise AssertionError('Paperclip task did not produce the expected installed result')
        body = receipts[0]['body']
        assert body.startswith(f'DevStack synthetic PC-01 | {outcome} | run {run}'), body
        if operation is not None:
            assert body.endswith(' | A marker verified | ' + operation), body
        if session is not None:
            assert (' | session ' + session + ' | ') in body, body
        return receipts[0]['id']

    def failure_receipt(self, case, stage, issue, run, expected, settled, receipts, session, *, observations=None):
        def numeric_id(value):
            return value if re.fullmatch(r'[0-9a-f]{32}', value or '') else None

        adapter = settled.get('resultJson') or {}
        results = []
        for stream in (adapter.get('stdout'), adapter.get('stderr')):
            if isinstance(stream, str):
                results.extend(re.findall(r'^DevStack synthetic PC-01: ([a-z-]+|refused or unconfirmed)$', stream, re.M))
        comments = []
        for row in receipts:
            match = re.fullmatch(r'DevStack synthetic PC-01 \| ([a-z-]+) \| run ' + re.escape(run) + r'(?: \|.*)?', row['body'])
            if match:
                comments.append({'id': row['id'], 'outcome': match[1]})
        facts = {'case': case, 'stage': stage, 'issue': issue, 'run': run,
                 'expected': expected, 'paperclip_status': settled['status'],
                 'adapter_code': settled.get('errorCode'), 'adapter_result': results, 'receipts': comments,
                 'session': numeric_id(session)}
        if observations is not None:
            facts['readiness'] = observations
        service = {'workload-browser-homepage': 'browser', 'workload-mail-capture': 'private_mail'}.get(case)
        if service is not None and session:
            prefix = f'DevStack PC-01 {service} diagnostic: run {run} session {session} '
            traces = admin('journalctl', '--quiet', '--no-pager', '-u', 'devstack-paperclip@*.service',
                           '-o', 'cat', '--grep=^' + re.escape(prefix), check=False).stdout.splitlines()
            facts[service + '_diagnostic'] = [line.removeprefix(prefix) for line in traces if line.startswith(prefix)]
        if case.startswith('codex-') and session:
            prefix = f'DevStack PC-01 codex diagnostic: run {run} session {session} '
            traces = admin('journalctl', '--quiet', '--no-pager', '-u', 'devstack-paperclip@*.service',
                           '-o', 'cat', '--grep=^' + re.escape(prefix), check=False).stdout.splitlines()
            facts['codex_diagnostic'] = [line.removeprefix(prefix) for line in traces if line.startswith(prefix)]
        ledger = admin('cat', LEDGER / run, check=False)
        facts['run_claimed'] = ledger.returncode == 0
        if ledger.returncode == 0 and ledger.stdout.strip():
            row = json.loads(ledger.stdout)
            facts['controller_settlement'] = {key: row.get(key) for key in ('session_id', 'run_id', 'state', 'reason', 'settlement', 'outcome')}
        if session:
            unit = SUPPORT['executor_unit'](session)
            props = admin('systemctl', 'show', '--property=ActiveState,SubState,Result', unit, check=False)
            facts['worker_unit'] = dict(re.findall(r'^(ActiveState|SubState|Result)=([a-z-]+)$', props.stdout, re.M))
            invocation = self.invocation(session)
            if isinstance(invocation, dict):
                owned = invocation.get('run_id')
                mode = invocation.get('mode')
                if isinstance(owned, str) and RUN_UUID.fullmatch(owned) and mode in ('probe', 'late-write'):
                    facts['active_invocation'] = {'run': owned, 'mode': mode}
            status = self.status()
            facts['controller_status'] = {key: status.get(key) for key in ('state', 'reason')}
        message = json.dumps(facts, sort_keys=True)
        print(message, flush=True)
        (self.receipts.with_name('failure.json')).write_text(message + '\n')

    def denied(self, name, project=A, issue=None, previous_run=None):
        issue = issue or self.issue(name, project)
        before = sorted(inventory())
        facts = {}
        if previous_run is None:
            run = self.wake(issue)
        else:
            checkpoint = controller_checkpoint()
            cursor = worker_journal_cursor()
            run, request = self.paperclip.retry_task(self.agent, issue, previous_run)
            facts = {'previous_run': previous_run, 'task_retry_request': request}
        comment = self.result(name, issue, run, 'denied', previous_run=previous_run)
        assert sorted(inventory()) == before, 'denial created a session'
        if previous_run is not None:
            claim_without_dispatch(run)
            assert controller_checkpoint() == checkpoint, 'denial changed the durable reservation journal'
            assert not worker_starts_since(cursor), 'a DevStack executor started during the denied attempt'
            assert self.invocation(self.session) is None, 'denial left a worker invocation'
            facts.update(claim_only=True, durable_journal_unchanged=True, worker_unit_starts=0)
        self.record(name, issue=issue, run=run, comment=comment, keep_issue=previous_run is not None, **facts)
        return run

    def allowed(self, name, operation):
        issue = self.issue(name)
        output = Path(CONTROLLER_STATE) / ('session-' + self.session) / 'output'
        with subprocess.Popen(['sudo', '/usr/bin/python3', '-I', '-S', '-c', WATCH_OUTPUT, str(output)],
                              stdout=subprocess.PIPE, text=True) as watcher:
            try:
                run = self.wake(issue)
                comment = self.result(name, issue, run, 'passed', operation=operation, session=self.session)
            except Exception:
                trace, _ = watcher.communicate(timeout=12)
                print('Sanitized worker observations: ' + trace.strip(), flush=True)
                (self.receipts.with_name('failed-worker.jsonl')).write_text(trace)
                raise
            finally:
                if watcher.poll() is None:
                    watcher.terminate()
        assert self.status()['state'] == 'authorized'
        assert not (self.root / 'pc01-write-probe.txt').exists()
        verify_drain(self.session)
        self.record(name, issue=issue, run=run, session=self.session, comment=comment, operation=operation)

    def complete_read_only(self, issue):
        name = 'read-only-todo-completes-once'
        operation = 'write denied (EROFS)'
        marker = self.root / 'pc01-marker.txt'
        before = marker.read_bytes()
        run = self.paperclip.start_unassigned_task(self.agent, issue, allow_initial_liveness=True)
        comment = self.result(name, issue, run, 'passed', operation=operation, session=self.session)
        settled = self.settlement(self.session, run, 'authorized', 'passed')
        assert settled['operation'] == operation
        verify_drain(self.session)
        path = 'issues/' + issue
        # The pinned release schedules its first disposition repair with no
        # delay. Observe both durable wake requests and runs after completion,
        # without closing the issue from the board or pausing the agent.
        until_observed = time.monotonic() + 6
        while True:
            task = self.paperclip.request(path)
            assert (task['status'], task['assigneeAgentId']) == ('done', self.agent)
            assert [row['runId'] for row in self.paperclip.request(path + '/runs')] == [run]
            wakes = self.paperclip.request(path + '/diagnostics/wakes')
            assert not wakes['truncatedSections']['wakeRequests']
            assert all(event.get('source') != 'automation' for event in wakes['events']
                       if event['kind'] == 'wake_request'), 'a corrective wake was requested'
            if time.monotonic() >= until_observed:
                break
            time.sleep(0.5)
        assert [row['id'] for row in self.paperclip.receipts(issue, run, self.agent)] == [comment]
        assert marker.read_bytes() == before and not (self.root / 'pc01-write-probe.txt').exists()
        self.record(name, keep_issue=True, issue=issue, run=run, comment=comment, session=self.session,
                    operation=operation, issue_status='done', run_count=1, repair_wakeup=False)

    def arm(self, name):
        issue = self.late[name]
        for file in CONTROL_FILES:
            (self.root / file).unlink(missing_ok=True)
        run = (self.paperclip.start_unassigned_task(self.agent, issue, allow_initial_liveness=True)
               if name in WITHDRAWAL_CASES else self.wake(issue))
        observed_runs = set()
        ready_file_seen = False

        def ready():
            nonlocal ready_file_seen
            try:
                if (self.root / CONTROL_FILES[0]).read_bytes() != READY:
                    return False
            except FileNotFoundError:
                return False
            ready_file_seen = True
            invocation = self.invocation(self.session)
            if not isinstance(invocation, dict):
                return False
            observed = invocation.get('run_id')
            if isinstance(observed, str) and RUN_UUID.fullmatch(observed):
                observed_runs.add(observed)
            return (observed, invocation.get('mode')) == (run, 'late-write')
        try:
            until(ready, 'the synthetic late-write fixture to arm', 16)
        except AssertionError:
            run_status = self.paperclip.request('heartbeat-runs/' + run)
            receipts = self.paperclip.receipts(issue, run, self.agent)
            unexpected = []
            for other in sorted(observed_runs - {run}):
                try:
                    unexpected.append(board_run(self.paperclip.request('heartbeat-runs/' + other)))
                except (AssertionError, URLError, TimeoutError):
                    unexpected.append({'id': other, 'board_read_available': False})
            self.failure_receipt(name, 'arm', issue, run, 'worker-ready', run_status, receipts, self.session,
                                 observations={'ready_file_seen': ready_file_seen, 'observed_runs': sorted(observed_runs),
                                               'unexpected_attempts': unexpected})
            raise
        assert not (self.root / CONTROL_FILES[2]).exists()
        assert self.status()['state'] == 'running', self.status()
        cgroup = verify_namespace(self.session)
        line = json.dumps({'stage': 'ready', 'case': name, 'expected_run': run,
                           'controller_runs_seen_with_ready_file': sorted(observed_runs), 'session': self.session}, sort_keys=True)
        print(line, flush=True)
        with self.receipts.with_name('readiness.jsonl').open('a') as stream:
            stream.write(line + '\n')
        return issue, run, cgroup

    def release(self):
        temporary = self.root / 'pc01-late-release.next'
        temporary.write_bytes(RELEASE)
        temporary.replace(self.root / CONTROL_FILES[1])

    def settlement(self, sid, run, state, outcome):
        receipt = SUPPORT['session_command']('stop-paperclip', sid, run)
        assert (receipt['settlement'], receipt['session_id'], receipt['run_id'],
                receipt['state'], receipt['outcome']) == ('confirmed', sid, run, state, outcome), receipt
        return receipt

    def blocked_paperclip_writer(self, name, holder):
        issue = self.issue(name)
        before = sorted(inventory())
        audit = writer_audit()
        run = self.wake(issue)
        assert self.paperclip.settled(issue, run)['status'] == 'failed'
        assert not self.paperclip.receipts(issue, run, self.agent)
        claim_without_dispatch(run)
        conflict = writer_evidence(audit, holder, self.session, request_run=run)
        assert sorted(inventory()) == before and self.status()['state'] == 'authorized'
        verify_drain(self.session)
        self.paperclip.close_test_issue(issue, (run,))
        return {'issue': issue, 'run': run, 'session': self.session, 'conflict': conflict}

    def released_paperclip_writer(self, name):
        issue = self.issue(name)
        audit = writer_audit()
        run = self.wake(issue)
        comment = self.result(name, issue, run, 'passed', operation='create, edit and delete verified', session=self.session)
        verify_drain(self.session)
        assert writer_audit() == audit, 'released writer unexpectedly hit the guard'
        self.paperclip.close_test_issue(issue, (run,))
        return {'issue': issue, 'run': run, 'comment': comment, 'session': self.session}

    def control(self):
        issue, run, cgroup = self.arm('positive-late-write')
        verify_service_boundary()
        self.release()
        comment = self.result('positive-late-write', issue, run, 'passed', operation='late write verified', session=self.session)
        assert (self.root / CONTROL_FILES[2]).read_bytes() == LATE
        assert self.status()['state'] == 'authorized'
        verify_drain(self.session, cgroup)
        self.record('positive-late-write', issue=issue, run=run, session=self.session, comment=comment,
                    sibling_hidden=True, service_denied=True)

    def stop(self):
        issue, run, cgroup = self.arm('stop')
        target = {'project_id': self.local[A], 'session_id': self.session, 'run_id': run}
        until(lambda: self.panel.current(target), 'the observed admin run and session', 5)
        if self.browser:
            self.browser.stale_dialog(target)
        for args in ({'origin': None}, {'origin': 'https://invalid.test'}, {'csrf': False}):
            self.panel.request(self.panel.stop_path, 403, target, **args)
        self.panel.request(self.panel.stop_path, 422, {**target, 'scope': 'all'})
        wrong_project = {**target, 'project_id': self.local[B]}
        unknown_run = {**target, 'run_id': str(uuid4())}
        for stale in (wrong_project, unknown_run):
            response = self.panel.request(self.panel.stop_path, 409, stale)
            assert response['ok'] is False
            assert response['result'] == {**stale, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'}
        until(lambda: self.panel.current(target), 'the same live run after stale Stop requests', 3)
        self.panel.settled_stop(target, 'stopped')
        stopped = self.settlement(self.session, run, 'authorized', 'stopped')
        self.release()
        comment = self.result('stop', issue, run, 'stopped', session=self.session)
        assert not (self.root / CONTROL_FILES[2]).exists()
        verify_drain(self.session, cgroup)
        self.record('stop-preserves-grant', issue=issue, run=run, session=self.session, comment=comment,
                    settlement=stopped['settlement'],
                    admin_http=['exact-live', 'verified-policy', 'origin', 'csrf', 'stale', 'confirmed'])
        self.allowed('fresh-run-after-stop', 'create, edit and delete verified')
        next_issue, next_run, next_group = self.arm('stop-successor')
        wrong_session = {**target, 'session_id': secrets.token_hex(16)}
        stale = self.panel.request(self.panel.stop_path, 409, wrong_session)
        assert stale['result'] == {**wrong_session, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'}
        self.panel.settled_stop(target, 'stopped')
        successor = {**target, 'run_id': next_run}
        until(lambda: self.panel.current(successor), 'the live successor after historical Stop', 3)
        if self.browser:
            before = self.invocation(self.session)
            assert before['run_id'] == next_run
            response = self.panel.request(self.panel.stop_path, 409, {**target, 'run_id': str(uuid4())})
            assert response['result']['settlement'] == 'unconfirmed' and response['result']['reason'] == 'stale'
            assert self.status()['state'] == 'running' and self.invocation(self.session) == before
            self.browser.successor(target, successor)
        assert self.settlement(self.session, run, 'authorized', 'stopped') == stopped
        assert self.status()['state'] == 'running'
        self.release()
        comment = self.result('stop-successor', next_issue, next_run, 'passed', operation='late write verified', session=self.session)
        verify_drain(self.session, next_group)
        self.record('historical-stop-preserves-successor', issue=next_issue, run=next_run, session=self.session,
                    earlier_run=run, comment=comment, admin_http='historical-confirmed-successor-active')
        return target

    def browser_stop(self, width):
        case = 'browser-stop-' + str(width)
        issue, run, cgroup = self.arm(case)
        target = {'project_id': self.local[A], 'session_id': self.session, 'run_id': run}
        self.browser.confirm(target, width)
        stopped = self.settlement(self.session, run, 'authorized', 'stopped')
        self.release()
        comment = self.result(case, issue, run, 'stopped', session=self.session)
        assert not (self.root / CONTROL_FILES[2]).exists()
        verify_drain(self.session, cgroup)
        self.record(case, issue=issue, run=run, session=self.session, comment=comment, settlement=stopped['settlement'])

    def legacy_chat_disabled(self):
        ids = {'project': self.local[A], 'session': self.session}
        for op, path, body in (
            ('ai_chat', '/api/ai/chat', {**ids, 'model': 'synthetic', 'message': 'retired chat fixture'}),
            ('ai_cancel', '/api/ai/cancel', {**ids, 'response': secrets.token_hex(16)}),
            ('ai_response', f"/api/ai/response/{ids['project']}/{ids['session']}", None),
        ):
            self.panel.request(path, 404, body)
            assert SUPPORT['rpc'](op, success=False, **(body or ids)) == 'Nieobslugiwana operacja.'
        print('PASS retired chat, cancel and response rejected through authenticated HTTPS and local RPC', flush=True)

    def denied_cap_storage(self):
        project = self.local[B]
        sibling = next(row for row in self.panel.state()['projects'] if row['project_id'] == project)
        path = Path(CONTROLLER_STATE) / 'paperclip-project-caps' / (project + '.pending')
        admin('test', '!', '-e', path)
        try:
            write_config(path, '{"incomplete":true}')
            target = {'project_id': project, 'profile': 'developer', 'previous_revision': sibling['cap']['revision']}
            unavailable = self.panel.request('/api/paperclip/admin/access', 503, target)
            assert unavailable['result'] == {'state': 'unconfirmed', 'project_id': project}
            unavailable_row = next(row for row in self.panel.state()['projects'] if row['project_id'] == project)
            assert unavailable_row['cap'] is None and not unavailable_row['set_cap_profiles']
        finally:
            admin('rm', '-f', path)
        assert next(row for row in self.panel.state()['projects'] if row['project_id'] == project) == sibling
        print('PASS invalid protected cap state yields 503 and leaves the sibling cap unchanged', flush=True)

    def browser_revoke(self, revision):
        developer = self.set_project_cap(revision, 'developer')['cap']
        self.grant('developer')
        issue, run, cgroup = self.arm('browser-cap-revoke')
        sid = self.session
        target = {'project_id': self.local[A], 'session_id': sid, 'run_id': run}
        until(lambda: self.panel.current(target), 'verified worker before browser revoke', 5)
        revoked = self.set_project_cap(developer['revision'], 'none', width=360)
        assert revoked['drain'] == 'confirmed'
        verify_drain(sid, cgroup)
        self.settlement(sid, run, 'finished', 'revoked')
        self.release()
        assert self.paperclip.settled(issue, run)['status'] == 'failed'
        assert not (self.root / CONTROL_FILES[2]).exists()
        self.record('browser-cap-revoke', issue=issue, run=run, session=sid, verified_drain=True)
        return revoked

    def browser_mapping_replacement(self, revision):
        prior = self.set_project_cap(revision, 'developer')['cap']
        self.grant('developer')
        issue, run, cgroup = self.arm('browser-mapping-replacement')
        sid = self.session
        target = {'project_id': self.local[A], 'session_id': sid, 'run_id': run}
        until(lambda: self.panel.current(target), 'verified worker before policy replacement', 5)
        policy = json.loads(admin('cat', POLICY).stdout)
        temporary = POLICY.with_suffix('.ci-next')
        try:
            write_config(temporary, json.dumps({**policy, 'company_id': str(uuid4())}))
            admin('mv', '-T', temporary, POLICY)
            replacement = self.panel.state()
            project = next(row for row in replacement['projects'] if row['project_id'] == self.local[A])
            assert replacement['integration'] == {'state': 'unknown'}
            assert project['cap']['profile'] == 'none' and project['cap']['revision'] != prior['revision']
            assert project['access'] == {'state': 'unknown'}
            stale = self.panel.request('/api/paperclip/admin/access', 409, {
                'project_id': self.local[A], 'profile': 'read-only', 'previous_revision': prior['revision'],
            })
            assert stale['result'] == {'state': 'stale', 'project_id': self.local[A]}
            self.browser.mapping_unknown()
            # Policy verification loss is distinct from drain confirmation.
            # Settle the exact old invocation while the replacement is active.
            self.panel.settled_stop(target, 'revoked')
            verify_drain(sid, cgroup)
            self.release()
            assert self.paperclip.settled(issue, run)['status'] == 'failed'
            assert not (self.root / CONTROL_FILES[2]).exists()
            self.record('browser-mapping-replacement', issue=issue, run=run, session=sid,
                        verification='unknown', stale_refused=True, verified_drain=True)
        finally:
            write_config(temporary, json.dumps(policy))
            admin('mv', '-T', temporary, POLICY)

    def cancel(self):
        issue, run, cgroup = self.arm('cancel')
        requested = time.monotonic()
        self.paperclip.cancel(run)
        observed = {}
        receipt = None
        marker = Path(CONTROLLER_STATE) / ('session-' + self.session) / 'paperclip-pc01.json'

        def marker_removed():
            result = admin('/usr/bin/python3', '-I', '-S', '-B', '-c', '''
import json, os, stat, sys
from pathlib import Path

marker = Path(sys.argv[1])
assert stat.S_ISDIR(marker.parent.lstat().st_mode)
try:
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except FileNotFoundError:
    print('removed')
else:
    with os.fdopen(fd, 'rb') as stream:
        assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
        assert json.loads(stream.read(1025))['run_id'] == sys.argv[2], 'Foreign Paperclip marker'
    print('pending')
''', marker, run)
            return result.stdout.strip() == 'removed'

        def independently_settled():
            nonlocal receipt
            now = time.monotonic()
            if 'worker_drained_ms' not in observed and not Path('/sys/fs/cgroup' + cgroup).exists():
                observed['worker_drained_ms'] = round((now - requested) * 1000)
            if 'paperclip_cancelled_ms' not in observed:
                row = self.paperclip.request('heartbeat-runs/' + run)
                if row['status'] == 'cancelled':
                    observed['paperclip_cancelled_ms'] = round((time.monotonic() - requested) * 1000)
            if receipt is None:
                ledger = admin('cat', LEDGER / run, check=False)
                if ledger.returncode == 0 and ledger.stdout.strip():
                    row = json.loads(ledger.stdout)
                    assert (row['run_id'], row['session_id'], row['project_id'], row['agent_id']) == (
                        run, self.session, self.local[A], AGENT)
                    assert (row['state'], row['outcome']) == ('authorized', 'stopped')
                    assert row['settlement'] in ('prepared', 'confirmed')
                    if row['settlement'] == 'confirmed':
                        receipt = row
                        observed['controller_settled_ms'] = round((time.monotonic() - requested) * 1000)
            return len(observed) == 3 and marker_removed()

        # Publishing a confirmed receipt precedes unlinking the invocation.
        # Status can reconcile the remaining marker, so wait passively for both.
        until(independently_settled, 'Paperclip cancellation, worker drain and exact controller settlement', 12)
        status = self.status()
        scope = ('session_id', 'project_id', 'agent_id', 'profile', 'generation', 'state')
        assert tuple(status[key] for key in scope) == tuple(receipt[key] for key in scope)
        self.release()
        assert not (self.root / CONTROL_FILES[2]).exists()
        verify_drain(self.session, cgroup)
        assert not self.paperclip.receipts(issue, run, self.agent)
        self.record('paperclip-cancel-drains-worker', issue=issue, run=run, session=self.session, **observed)

    def deadline(self):
        started = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        issue, run, cgroup = self.arm('unreleased-deadline')
        armed = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        invocation = self.invocation(self.session)
        assert invocation is not None, 'exact worker reservation disappeared before deadline observation'
        assert (invocation['run_id'], invocation['mode']) == (run, 'late-write'), invocation
        deadline = invocation['deadline']
        assert started <= deadline - WORKER_BUDGET_NS <= armed < deadline, invocation
        remaining = (deadline + DRAIN_GRACE_NS - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 1_000_000_000
        until(lambda: not Path('/sys/fs/cgroup' + cgroup).exists(), 'unreleased worker to drain', remaining)
        drained = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        assert drained <= deadline + DRAIN_GRACE_NS, (deadline, drained)
        comment = self.result('unreleased-deadline', issue, run, 'timed-out', session=self.session)
        self.settlement(self.session, run, 'authorized', 'timed-out')
        self.release()
        assert not (self.root / CONTROL_FILES[2]).exists()
        assert self.status()['state'] == 'authorized'
        verify_drain(self.session, cgroup)
        self.record('unreleased-deadline', issue=issue, run=run, session=self.session,
                    comment=comment, arm_ms=round((armed - started) / 1_000_000),
                    worker_drained_ms=round((drained - (deadline - WORKER_BUDGET_NS)) / 1_000_000),
                    after_deadline_ms=round((drained - deadline) / 1_000_000))

    def writers_exclude_each_other(self):
        agent = 'pc01-independent-writer'
        generation = secrets.token_hex(16)
        writer = SUPPORT['session_command']('grant', 'developer', self.local[A], generation, agent, '--services', '')
        sid = writer['session_id']
        assert writer['state'] == 'authorized'
        command = ('start', '--agent', 'developer', self.local[A], generation, agent, sid)
        writable_marker = self.root / ('.devstack-agent-' + generation)
        try:
            issue, run, cgroup = self.arm('paperclip-writer-first')
            audit = writer_audit()
            blocked = SUPPORT['session_command'](*command, success=False)
            assert isinstance(blocked, str) and blocked.strip() == (
                'DevStack executor: A developer worker already occupies the pilot checkout'), blocked
            conflict = writer_evidence(audit, self.session, sid, holder_run=run, generation=generation)
            assert not writable_marker.exists()
            assert self.status()['state'] == 'running'
            self.release()
            comment = self.result('paperclip-writer-first', issue, run, 'passed', operation='late write verified', session=self.session)
            assert (self.root / CONTROL_FILES[2]).read_bytes() == LATE
            verify_drain(self.session, cgroup)
            self.paperclip.close_test_issue(issue, (run,))

            audit = writer_audit()
            started = SUPPORT['session_command'](*command)
            assert started['state'] in ('starting', 'running'), started
            until(writable_marker.exists, 'independent Developer writer', 12)
            assert SUPPORT['session_running'](sid)
            assert writer_audit() == audit
            self.record('paperclip-writer-excludes-developer', issue=issue, run=run, session=self.session,
                        blocked_session=sid, comment=comment, conflict=conflict, controller_reason='writer-conflict',
                        released_control={'session': sid, 'generation': generation}, keep_issue=True)
            denied = self.blocked_paperclip_writer('developer-writer-excludes-paperclip', sid)
            assert SUPPORT['session_running'](sid), 'independent writer ended before the denial'
            assert self.status()['state'] == 'authorized'
            verify_drain(self.session)
        finally:
            SUPPORT['session_command']('grant', 'none', self.local[A], agent)
            verify_drain(sid)
            writable_marker.unlink(missing_ok=True)
        self.record('developer-writer-excludes-paperclip', keep_issue=True, **denied,
                    released_control=self.released_paperclip_writer('paperclip-after-developer-release'))

    def disposable_writer_exclusion(self):
        def prepare():
            generation = secrets.token_hex(16)
            stem = '.devstack-checkout-' + generation
            paths = tuple(self.root / (stem + ext) for ext in ('.edit', '.delete', '.new'))
            proof = (self.local[A] + ' ' + generation + '\n').encode()
            for path in paths[:2]:
                with path.open('xb') as stream:
                    stream.write(proof)
            command = ('start', '--disposable-checkout', 'rw', self.local[A], generation, 'pc01-disposable-writer')
            return command, paths, proof

        direct, first_paths, proof = prepare()
        edit, delete, new = first_paths
        clean_paths = list(first_paths)
        sid = None
        stopped = None
        # The installed checkout probe binds this file to the registered project.
        marker = self.root / '.devstack-checkout-fixture'
        with marker.open('x', encoding='ascii') as stream:
            stream.write(self.local[A] + '\n')
        clean_paths.append(marker)
        try:
            issue, run, cgroup = self.arm('paperclip-before-disposable')
            audit = writer_audit()
            blocked = SUPPORT['session_command'](*direct, success=False)
            assert (blocked['state'], blocked['reason']) == ('failed', 'start-failed'), blocked
            conflict = writer_evidence(audit, self.session, blocked['session_id'], holder_run=run, generation=direct[4])
            verify_drain(blocked['session_id'])
            assert not new.exists() and edit.read_bytes() == delete.read_bytes() == proof
            self.release()
            comment = self.result('paperclip-before-disposable', issue, run, 'passed', operation='late write verified', session=self.session)
            verify_drain(self.session, cgroup)
            self.paperclip.close_test_issue(issue, (run,))

            direct, second_paths, proof = prepare()
            clean_paths.extend(second_paths)
            edit, delete, new = second_paths
            audit = writer_audit()
            started = SUPPORT['session_command'](*direct)
            sid = started['session_id']
            assert started['state'] in ('starting', 'running'), started
            until(lambda: SUPPORT['session_running'](sid), 'the registered disposable writer', 12)
            assert new.read_bytes() == proof and edit.read_bytes() == proof + b'edited\n'
            assert not delete.exists()
            assert writer_audit() == audit
            self.record('paperclip-writer-excludes-disposable-writer', issue=issue, run=run,
                        session=self.session, comment=comment, conflict=conflict, controller_reason=blocked['reason'],
                        released_control={'session': sid, 'generation': direct[4]}, keep_issue=True)
            denied = self.blocked_paperclip_writer('disposable-writer-excludes-paperclip', sid)
            assert SUPPORT['session_running'](sid), 'registered disposable writer ended before the denial'
            assert self.status()['state'] == 'authorized'
            verify_drain(self.session)
        finally:
            if sid:
                stopped = SUPPORT['session_command']('stop', sid, success=None)
                verify_drain(sid)
            for path in clean_paths:
                path.unlink(missing_ok=True)
        assert (stopped['state'], stopped['reason']) == ('finished', 'stopped'), stopped
        self.record('disposable-writer-excludes-paperclip', keep_issue=True, **denied,
                    released_control=self.released_paperclip_writer('paperclip-after-disposable-release'))

    def withdraw(self, profile):
        name = 'revoke' if profile == 'none' else 'downgrade'
        cursor = worker_journal_cursor()
        issue, run, cgroup = self.arm(name)
        old = self.session
        if profile == 'none':
            revoked = SUPPORT['session_command']('grant', 'none', self.local[A], AGENT)
            assert revoked['state'] == 'revoked', revoked
        else:
            self.grant(profile)
        self.release()
        settled = self.paperclip.settled(issue, run)
        assert settled['status'] == 'failed'
        assert all(' | passed | ' not in row['body'] for row in self.paperclip.receipts(issue, run, self.agent))
        assert not (self.root / CONTROL_FILES[2]).exists()
        verify_drain(old, cgroup)
        assert SUPPORT['executor_unit'](old) in worker_starts_since(cursor), 'journal did not observe the positive worker start'
        assert SUPPORT['session_command']('status', old)['state'] == 'finished'
        admin('/usr/bin/test', '-f', LEDGER / run)
        receipt = self.settlement(old, run, 'finished', 'revoked')
        self.record(name, issue=issue, run=run, session=old, new_profile=profile, settlement=receipt['settlement'], keep_issue=True)
        successor = self.denied('retry-after-' + name, issue=issue, previous_run=run)
        assert self.settlement(old, run, 'finished', 'revoked') == receipt
        assert not (self.root / CONTROL_FILES[2]).exists()
        self.paperclip.close_test_issue(issue, (run, successor))

    def maintenance_cycle(self, name, unrelated, *, held=False):
        before = self.panel.state()
        assert before['admission']['mode'] == 'open'
        target = {'action': 'disable', 'previous_revision': before['admission']['revision']}
        sid = self.session
        held_check = None
        if held:
            issue = self.late[name]
            cgroup = '/system.slice/' + SUPPORT['executor_unit'](sid)
            self.gate.check = held_check = ReleaseCheck(issue, sid, timeout=8)
            run = None

            def hold_run():
                nonlocal run
                run = self.wake(issue)
                assert held_check.arrived.wait(12), 'Paperclip worker did not reach held release'
                assert self.invocation(sid)['run_id'] == run
                output = Path(CONTROLLER_STATE) / ('session-' + sid) / 'output'
                admin('test', '-f', output)
                admin('test', '!', '-s', output)

            try:
                off = self.browser.change_admission(target, 320, before_confirm=hold_run)
            finally:
                held_check.released.set()
                self.gate.check = None
            assert not held_check.timed_out.is_set()
        else:
            issue, run, cgroup = self.arm(name)
            off = self.browser.change_admission(target, 320)

        assert SUPPORT['session_running'](unrelated), 'Emergency Stop interrupted unrelated work'
        stored = json.loads(admin('cat', '/var/lib/devstack/paperclip-admission.json').stdout)
        assert (stored['mode'], stored['revision']) == ('off', off['revision'])
        assert stored['targets'] == [{'project_id': self.local[A], 'session_id': sid, 'run_id': run}]
        verify_drain(sid, cgroup)
        self.settlement(sid, run, 'authorized', 'stopped')
        assert not (self.root / CONTROL_FILES[2]).exists()
        if held:
            assert self.paperclip.settled(issue, run)['status'] == 'failed'
            comment = None
        else:
            comment = self.result(name, issue, run, 'stopped', session=sid)
        disabled = self.panel.state()
        assert disabled['integration'] == {'state': 'blocked', 'reason': 'disabled'}
        assert disabled['active'] == {'state': 'confirmed', 'runs': []}
        assert disabled['admission'] == {'mode': 'off', 'revision': off['revision'], 'action': 'enable'}
        assert [(row['project_id'], row['cap']) for row in disabled['projects']] == [
            (row['project_id'], row['cap']) for row in before['projects']
        ]
        self.browser.change_admission({'action': 'enable', 'previous_revision': off['revision']}, 360)
        assert SUPPORT['session_running'](unrelated), 'Enabling Paperclip interrupted unrelated work'
        self.record(name, issue=issue, run=run, session=sid, comment=comment, unrelated_session=unrelated,
                    drain='confirmed', held_worker_unreleased=held, unrelated_work_preserved=True)

    def emergency_stop(self):
        # An unrelated fixed project job waits for input across both normal
        # admin transitions, then completes via its existing terminal.
        unrelated_agent = 'pc01-maintenance-unrelated'
        generation = secrets.token_hex(16)
        unrelated = SUPPORT['session_command']('grant', 'developer', self.local[B],
                                               generation, unrelated_agent, '--services', '')['session_id']
        unrelated_command = "import sys; sys.stdin.readline(); print('unrelated fixture completed', flush=True)"
        worker = subprocess.Popen(['sudo', '/usr/bin/python3', '-I', '-S', SUPPORT['SESSION_CLI'], 'start', '--agent',
                                   'developer', self.local[B], generation, unrelated_agent, unrelated, '--',
                                   '/usr/bin/python3', '-I', '-S', '-c', unrelated_command],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            until(lambda: SUPPORT['session_running'](unrelated), 'unrelated Developer worker', 12)
            self.maintenance_cycle('maintenance-active', unrelated)
            self.maintenance_cycle('maintenance-held', unrelated, held=True)
            worker.stdin.write(b'finish\n')
            worker.stdin.flush()
            assert select.select([worker.stdout], [], [], 12)[0]
            assert worker.stdout.readline() == b'unrelated fixture completed\n'
            assert worker.wait(timeout=12) == 0
            self.allowed('maintenance-fresh-run-after-enable', 'create, edit and delete verified')
        finally:
            worker.stdin.close()
            SUPPORT['session_command']('grant', 'none', self.local[B], unrelated_agent)
            verify_drain(unrelated)
            worker.wait(timeout=12)
            worker.stdout.close()

    def paused_task(self, revision):
        name = 'maintenance-task-submitted-while-paused'
        issue = self.issue(name)
        checkpoint, cursor = controller_checkpoint(), worker_journal_cursor()
        run = self.wake(issue)
        state = self.panel.state()
        assert state['admission'] == {'mode': 'off', 'revision': revision, 'action': 'enable'}
        assert state['active'] == {'state': 'confirmed', 'runs': []}
        self.browser.no_active_paperclip_sessions()
        settled = self.paperclip.settled(issue, run)
        assert settled['status'] == 'failed', board_run(settled)
        assert not self.paperclip.receipts(issue, run, self.agent)
        admin('test', '!', '-e', LEDGER / run)
        assert controller_checkpoint() == checkpoint and not worker_starts_since(cursor)
        final = self.panel.state()
        assert final['admission'] == state['admission'] and final['active'] == state['active']
        self.browser.no_active_paperclip_sessions()
        self.record(name, issue=issue, run=run, stock_run_status=settled['status'],
                    devstack_run_state='absent', run_claimed=False, worker_unit_starts=0,
                    admission_still_paused=True)

    def concurrent_maintenance(self):
        def saved_caps(state):
            return {row['project_id']: row['cap'] for row in state['projects']}

        def change(project, profile, revision, **fields):
            receipt = self.panel.request('/api/paperclip/admin/access', 200, {
                'project_id': project, 'profile': profile, 'previous_revision': revision, **fields,
            })['result']
            assert receipt['state'] == 'confirmed'
            return receipt['cap']

        project_a, project_b = self.local[A], self.local[B]
        prior = saved_caps(self.panel.state())
        assert prior[project_a]['services'] == ['browser'] and prior[project_b]['profile'] == 'none'
        both = ['browser', 'private_mail']
        change(project_a, 'developer', prior[project_a]['revision'], services=both)
        sibling = change(project_b, 'developer', prior[project_b]['revision'])
        change(project_b, 'developer', sibling['revision'], services=['private_mail'])
        before = self.panel.state()
        scopes = saved_caps(before)
        assert scopes[project_a]['services'] == both and scopes[project_b]['services'] == ['private_mail']
        grant_b = SUPPORT['session_command']('grant', 'developer', project_b, secrets.token_hex(16),
                                            AGENT, '--services', 'private_mail')
        assert grant_b['state'] == 'authorized'
        sid_b = grant_b['session_id']
        sid_a = self.session
        try:
            issue_a, run_a, group_a = self.arm(MAINTENANCE_MULTI_CASE)
            issue_b = self.late[MAINTENANCE_MAIL_CASE]
            group_b = '/system.slice/' + SUPPORT['executor_unit'](sid_b)
            run_b = None

            def start_mail():
                nonlocal run_b
                run_b = self.wake(issue_b)
                output = Path(CONTROLLER_STATE) / ('session-' + sid_b) / 'output'
                try:
                    until(lambda: '{"schema":"devstack-paperclip-mail-v1","message":true}' in
                          admin('cat', output, check=False).stdout.splitlines(), 'live sibling Paperclip Mailpit', 12)
                except AssertionError:
                    board = self.paperclip.request('heartbeat-runs/' + run_b)
                    print(json.dumps({'case': MAINTENANCE_MAIL_CASE, 'board': board_run(board),
                                      'marker_seen': self.invocation(sid_b) is not None}), flush=True)
                    raise
                assert self.invocation(sid_a)['run_id'] == run_a
                assert (self.invocation(sid_b)['run_id'], self.invocation(sid_b)['mode']) == (run_b, 'private-mail')
                # Both exact worker cgroups are populated in the same interval.
                for group in (group_a, group_b):
                    assert 'populated 1' in (Path('/sys/fs/cgroup' + group) / 'cgroup.events').read_text().splitlines()

            off = self.browser.change_admission({'action': 'disable',
                                                  'previous_revision': before['admission']['revision']}, 320,
                                                 before_confirm=start_mail)
            stored = json.loads(admin('cat', '/var/lib/devstack/paperclip-admission.json').stdout)
            assert (stored['mode'], stored['revision']) == ('off', off['revision'])
            assert {(row['project_id'], row['session_id'], row['run_id']) for row in stored['targets']} == {
                (project_a, sid_a, run_a), (project_b, sid_b, run_b),
            }
            assert len(stored['targets']) == 2
            for sid, run, group in ((sid_a, run_a, group_a), (sid_b, run_b, group_b)):
                verify_drain(sid, group)
                self.settlement(sid, run, 'authorized', 'stopped')
            assert not (self.root / CONTROL_FILES[2]).exists()
            comment_a = self.result(MAINTENANCE_MULTI_CASE, issue_a, run_a, 'stopped', session=sid_a)
            comment_b = self.result(MAINTENANCE_MAIL_CASE, issue_b, run_b, 'stopped', session=sid_b)
            self.paperclip.close_test_issue(issue_b, (run_b,))
            assert saved_caps(self.panel.state()) == scopes
            self.paused_task(off['revision'])
            self.browser.change_admission({'action': 'enable', 'previous_revision': off['revision']}, 360)
            opened = self.panel.state()
            assert opened['admission']['mode'] == 'open' and saved_caps(opened) == scopes
            self.record(MAINTENANCE_MULTI_CASE, issue=issue_a, run=run_a, session=sid_a, comment=comment_a,
                        sibling_issue=issue_b, sibling_run=run_b, sibling_session=sid_b, sibling_comment=comment_b,
                        concurrent_workers=True, exact_target_count=2, drain='confirmed',
                        saved_services=both, service_revisions_preserved=True)
            self.allowed('maintenance-concurrent-fresh-run-after-enable', 'create, edit and delete verified')
        finally:
            SUPPORT['session_command']('grant', 'none', project_b, AGENT)
            verify_drain(sid_b)
        change(project_a, 'developer', scopes[project_a]['revision'], services=prior[project_a]['services'])
        change(project_b, 'none', scopes[project_b]['revision'])

    def run(self, completion_issue, history_panel):
        initial_b = (PROJECTS / B / 'pc01-marker.txt').read_bytes()
        self.denied('no-grant')
        self.denied('unmapped-project', project='unmapped')
        self.grant('developer')
        self.cap_denied('project-cap-default-deny')
        initial = self.project_cap()
        if self.browser:
            self.browser.access_denials({'project_id': self.local[A], 'profile': 'read-only',
                                         'previous_revision': initial['revision']})
        cap = self.set_project_cap(initial['revision'], 'read-only', width=320)['cap']
        self.denied_cap_storage()
        self.cap_denied('project-cap-refuses-developer-grant')
        SUPPORT['session_command']('grant', 'none', self.local[A], AGENT)
        self.cap_denied('project-cap-positive-no-grant')
        self.grant('read-only')
        self.allowed('read-only', 'write denied (EROFS)')
        self.complete_read_only(completion_issue)
        self.check_cap_release('project-cap-release-control', cap)
        cap = self.check_cap_release('project-cap-before-release', cap, 'developer')
        cap = self.check_cap_release('project-cap-downgrade-before-release', cap, 'read-only')
        cap = self.set_project_cap(cap['revision'], 'developer', width=360)['cap']
        if WORKLOAD_BROWSER:
            self.browser_workload()
            cap = self.project_cap()
        if WORKLOAD_MAIL:
            self.mail_workload()
            cap = self.project_cap()
        self.grant('developer')
        self.allowed('read-write', 'create, edit and delete verified')
        self.denied('sibling-no-grant', project=B)
        self.control()
        stopped = self.stop()
        if history_panel:
            # The main-branch workflow opens the native mapping panel only.
            # Read the earlier Stop after its successor on the same grant.
            history_panel.check_history(stopped)
        if self.browser:
            self.legacy_chat_disabled()
            for width in (320, 360):
                self.browser_stop(width)
            self.emergency_stop()
            if MAINTENANCE_MULTI:
                self.concurrent_maintenance()
                cap = self.project_cap()
        self.cancel()
        self.deadline()
        self.writers_exclude_each_other()
        self.disposable_writer_exclusion()
        self.withdraw('none')
        self.grant('developer')
        self.withdraw('read-only')
        self.allowed('read-only-after-downgrade', 'write denied (EROFS)')
        self.grant('developer')
        issue, run, cgroup = self.arm('project-cap-downgrade')
        sid = self.session
        lowered = self.set_project_cap(cap['revision'], 'read-only', width=320)
        assert lowered['drain'] == 'confirmed'
        verify_drain(sid, cgroup)
        self.settlement(sid, run, 'finished', 'revoked')
        self.release()
        assert self.paperclip.settled(issue, run)['status'] == 'failed'
        assert not (self.root / CONTROL_FILES[2]).exists()
        stale = self.panel.request('/api/paperclip/admin/access', 409, {
            'project_id': self.local[A], 'profile': 'none', 'previous_revision': cap['revision'],
        })
        assert stale['result'] == {'state': 'stale', 'project_id': self.local[A]}
        self.record('project-cap-downgrade', issue=issue, run=run, session=sid, verified_drain=True, stale_refused=True)
        self.grant('read-only')
        self.allowed('project-cap-read-only-after-drain', 'write denied (EROFS)')
        revoked = (self.browser_revoke(lowered['cap']['revision']) if self.browser
                   else self.set_project_cap(lowered['cap']['revision'], 'none'))
        assert revoked['drain'] == 'confirmed' and self.status()['reason'] == 'revoked'
        self.grant('read-only')
        self.cap_denied('project-cap-revoked')
        if self.browser:
            repeat = self.browser.change_cap({
                'project_id': self.local[A], 'profile': 'none', 'previous_revision': revoked['cap']['revision'],
            }, 360)
            assert repeat['drain'] == 'confirmed' and repeat['cap'] == revoked['cap']
            assert self.status()['reason'] == 'revoked'
            verify_drain(self.session)
            self.browser_mapping_replacement(revoked['cap']['revision'])
        assert (PROJECTS / B / 'pc01-marker.txt').read_bytes() == initial_b
        assert not any((PROJECTS / B / name).exists() for name in [*CONTROL_FILES, 'pc01-write-probe.txt', 'pc01-direct.txt'])
        self.record('sibling-unchanged')


def live_codex_pair(session):
    unit = SUPPORT['executor_unit'](session)
    group = '/system.slice/' + unit
    if cmd('systemctl', 'show', '--property=ControlGroup', '--value', unit).stdout.strip() != group:
        return None
    script = '''
import hashlib, json, os, pwd, stat, sys, tomllib
from pathlib import Path
paths = Path('/sys/fs/cgroup' + sys.argv[1])
found = {}
networks = {}
app_uid = pwd.getpwnam('devstack-pc01-codex').pw_uid
app_mounts = None
private = Path(sys.argv[4]) if sys.argv[4] else None
if private:
    backing = (private / 'home').stat()
    private_device = f'{os.major(backing.st_dev)}:{os.minor(backing.st_dev)}'
for entry in paths.rglob('cgroup.procs'):
    try:
        pids = entry.read_text().split()
    except FileNotFoundError:
        continue
    for pid in pids:
        proc = Path('/proc') / pid
        try:
            args = (proc / 'cmdline').read_bytes().rstrip(b'\\0').split(b'\\0')
            identity = dict(line.split(':', 1) for line in (proc / 'status').read_text().splitlines() if ':' in line)
            uid = int(identity['Uid'].split()[0])
            if (uid == app_uid and
                args == [b'/opt/pc01-codex', b'app-server', b'--listen', b'stdio://']):
                role = 'app'
                size_limit = 4 * 1024 * 1024
                root = proc / 'root'
                assert not os.path.lexists(root / 'workspace')
                assert not os.path.lexists(root / sys.argv[3].lstrip('/'))
                assert not os.path.lexists(root / 'run/devstack-paperclip.sock')
                assert not os.path.lexists(root / 'run/systemd/private')
                mounts = [line.split() for line in (proc / 'mountinfo').read_text().splitlines()]
                writable = {row[4] for row in mounts if 'rw' in row[5].split(',')}
                # /dev/null is a character device and has no backing state.
                expected = {'/state', '/state/home'} if private else {'/state'}
                assert writable - {'/dev/null'} == expected, writable
                state, = (row for row in mounts if row[4] == '/state')
                assert state[state.index('-') + 1] == 'tmpfs'
                statvfs = os.statvfs(root / 'state')
                state_bytes = statvfs.f_frsize * statvfs.f_blocks
                assert state_bytes == 16 * 1024 * 1024
                used_bytes = (statvfs.f_blocks - statvfs.f_bfree) * statvfs.f_frsize
                assert all(os.statvfs(root / 'state/home' / name).f_flag & os.ST_RDONLY
                           for name in ('config.toml', 'environments.toml'))
                app_mounts = {'state_bytes': state_bytes, 'writable_storage': '/state',
                              'sampled_used_bytes': used_bytes, 'checkout_visible': False,
                              'configuration_readonly': True}
                if private:
                    home = root / 'state/home'
                    assert os.path.samestat(home.stat(), backing)
                    assert not os.path.lexists(root / str(private).lstrip('/'))
                    private_mount, = [row for row in mounts if row[2] == private_device]
                    assert private_mount[4] == '/state/home'
                    private_fs = os.statvfs(home)
                    flags = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
                    assert private_fs.f_flag & flags == flags and not private_fs.f_flag & os.ST_RDONLY
                    assert private_fs.f_frsize * private_fs.f_blocks == 8 * 1024 * 1024
                    assert private_fs.f_files == 128
                    assert stat.S_IMODE(backing.st_mode) == 0o700 and backing.st_uid == app_uid
                    assert (root / 'state/tmp/fixture-scratch').is_file()
                    assert (root / 'state/tmp').stat().st_dev != backing.st_dev
                    assert not (home / 'auth.json').exists()
                    config = tomllib.loads((home / 'config.toml').read_text())
                    assert config['cli_auth_credentials_store'] == 'file'
                    canary = home / 'private-state.canary'
                    canary_stat = canary.lstat()
                    assert stat.S_IMODE(canary_stat.st_mode) == 0o600 and canary_stat.st_uid == app_uid
                    assert stat.S_ISREG(canary_stat.st_mode) and canary_stat.st_nlink == 1
                    assert 0 < canary_stat.st_size <= 64
                    app_mounts['private_state'] = {
                        'device': private_device, 'backing_inode': backing.st_ino,
                        'canary_inode': canary_stat.st_ino,
                        'canary_digest': hashlib.sha256(canary.read_bytes()).hexdigest(),
                        'aggregate_bytes': private_fs.f_frsize * private_fs.f_blocks,
                        'inode_limit': private_fs.f_files, 'configured_store': 'file',
                        'mount_namespace': (proc / 'ns/mnt').stat().st_ino,
                    }
            elif args == [b'/opt/pc01-codex', b'exec-server', b'--listen', b'stdio']:
                size_limit = 1024 ** 3
                root = proc / 'root'
                if (root / 'workspace/pc01-marker.txt').read_bytes() != b'devstack-pc01:project-a\\n':
                    continue
                flags = os.statvfs(root / 'workspace').f_flag
                mask = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
                assert flags & mask == mask and not flags & os.ST_RDONLY
                assert not os.path.lexists(root / 'state/home')
                assert not os.path.lexists(root / ('run/' + sys.argv[2] + '/codex-config'))
                if private:
                    assert not os.path.lexists(root / str(private).lstrip('/'))
                    assert not any(line.split()[2] == private_device
                                   for line in (proc / 'mountinfo').read_text().splitlines())
                role = 'executor'
            else:
                continue
            assert identity['NoNewPrivs'].strip() == '1'
            assert all(int(identity[key], 16) == 0 for key in ('CapEff', 'CapPrm', 'CapAmb'))
            limit = next(line for line in (proc / 'limits').read_text().splitlines()
                         if line.startswith('Max file size ')).split()
            assert tuple(limit[-3:]) == (str(size_limit), str(size_limit), 'bytes'), limit
            found[role] = {'pid': int(pid), 'uid': uid, 'file_limit_bytes': size_limit}
            networks[role] = (proc / 'ns/net').stat().st_ino
        except FileNotFoundError:
            continue
if len(found) != 2:
    raise SystemExit(1)
assert found['app']['uid'] != found['executor']['uid'] and all(row['uid'] for row in found.values())
assert len({*networks.values(), Path('/proc/1/ns/net').stat().st_ino}) == 3
assert app_mounts is not None
print(json.dumps({'processes': found, 'app_storage': app_mounts}))
'''
    result = admin('/usr/bin/python3', '-I', '-S', '-c', script, group, unit.removesuffix('.service'), PROJECTS / A,
                   CODEX_PRIVATE_ROOT if CODEX_PRIVATE_STATE else '',
                   check=False)
    if result.returncode != 0 and result.stderr:
        raise AssertionError(result.stderr)
    return (group, json.loads(result.stdout)) if result.returncode == 0 else None


def verify_private_mount_cleanup(proof):
    script = '''
import sys
from pathlib import Path
namespace, device, root = sys.argv[1:]
matches = [row[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()
           if (row := line.split())[2] == device]
assert matches == [root], matches
for needle in Path('/proc').glob('[0-9]*/ns/mnt'):
    try:
        assert str(needle.stat().st_ino) != namespace, 'App sandbox mount namespace survived settlement'
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        continue
'''
    admin('/usr/bin/python3', '-I', '-S', '-c', script,
          str(proof['mount_namespace']), proof['device'], CODEX_PRIVATE_ROOT)


def run_codex_cases(paperclip, company, local, panel, tls_port, cert_pin, fixtures, owned_transport=None):
    project = paperclip.project(company, A)
    agent = paperclip.agent(company)
    cases = Cases(paperclip, company, agent, {A: project}, local, {}, None, panel, None)
    task_input = cases.root / 'pc01-codex.txt'
    application = cases.root / 'pc01-codex-test.php'
    data_path = cases.root / 'pc01-codex-data.txt'
    data = b'pc01 synthetic application record\n' * 65536
    command_output = b'pc01 application output row\n' * 4096 + b'pc01-codex-application-pass\n'
    application.write_text(
        '<?php\n'
        'if (trim(file_get_contents(__DIR__ . "/pc01-codex.txt")) !== "after") { exit(1); }\n'
        '$record = "pc01 synthetic application record\\n";\n'
        '$data = str_repeat($record, 65536);\n'
        'if (file_put_contents(__DIR__ . "/pc01-codex-data.txt", $data) !== strlen($data)) { exit(1); }\n'
        'echo str_repeat("pc01 application output row\\n", 4096);\n'
        'echo "pc01-codex-application-pass\\n";\n')

    def checkout_snapshot():
        snapshot = {}
        for path in (task_input, data_path):
            try:
                with path.open('rb') as stream:
                    snapshot[path.name] = (os.fstat(stream.fileno()).st_size,
                                            hashlib.file_digest(stream, 'sha256').hexdigest())
            except FileNotFoundError:
                snapshot[path.name] = None
        return snapshot

    admin('systemctl', 'start', SOCKET)
    positive_failed = False
    previous_private_state = None
    state_runs, state_sessions = set(), set()
    for generation, action in enumerate(('passed', 'stopped', 'revoked'), start=1):
        case = 'codex-' + action
        data_path.unlink(missing_ok=True)
        task_input.write_text('before\n')
        assigned_task = {'title': f'{case} fixture', 'description': (
            'Read pc01-codex.txt, change before to after, and run the application test.\n'
            f'Synthetic assignment canary for {action}: café.')}
        expected_task = hashlib.sha256(json.dumps(
            assigned_task, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        issue = paperclip.issue(company, project, None if action == 'revoked' else agent,
                                assigned_task['title'], status='todo' if action == 'revoked' else 'backlog',
                                description=assigned_task['description'])
        install_policy(tls_port, cert_pin, company, agent, {project: local[A]}, [], codex_issue=issue)
        cap = cases.project_cap()
        assert cap['profile'] == 'none', cap
        # Use the same clean-install ordering as model-free PC-01. Issuing a
        # grant initializes the journal while the cap still fences dispatch.
        sid = cases.grant('developer')['session_id']
        cases.set_project_cap(cap['revision'], 'developer', controller=True)
        run = (paperclip.start_unassigned_task(agent, issue, allow_initial_liveness=True)
               if action == 'revoked' else cases.wake(issue))

        def live():
            marker = cases.invocation(sid)
            if marker and (marker.get('run_id'), marker.get('mode')) == (run, 'codex-fixture'):
                return live_codex_pair(sid)

        try:
            group, observation = until(live, 'the exact App Server and Exec Server pair', 16)
        except AssertionError:
            settled = paperclip.request('heartbeat-runs/' + run)
            cases.failure_receipt(case, 'live-pair', issue, run, action, settled,
                                  paperclip.receipts(issue, run, agent), sid)
            raise
        max_sampled_state_bytes = observation['app_storage']['sampled_used_bytes']
        if CODEX_PRIVATE_STATE:
            assert run not in state_runs and sid not in state_sessions
            state_runs.add(run)
            state_sessions.add(sid)
            private = observation['app_storage']['private_state']
            expected_canary = f'devstack-pc01 private state generation {generation}\n'.encode()
            assert private['canary_digest'] == hashlib.sha256(expected_canary).hexdigest()
            if previous_private_state is not None:
                for key in ('device', 'backing_inode'):
                    assert private[key] == previous_private_state[key]
                assert private['canary_inode'] != previous_private_state['canary_inode']
            previous_private_state = private
        if owned_transport is not None:
            processes = observation['processes']
            options = {'transitions': action == 'passed'} if CODEX_ROUTED_EGRESS else {}
            try:
                transport, confirm_transport = fixtures.enter_context(owned_transport(
                    SUPPORT['executor_unit'](sid), run, processes['app']['pid'], processes['executor']['pid'],
                    **options))
            except AssertionError:
                settled = paperclip.request('heartbeat-runs/' + run)
                cases.failure_receipt(case, 'tls-witness', issue, run, action, settled,
                                      paperclip.receipts(issue, run, agent), sid)
                raise
        if action == 'stopped':
            receipt = cases.settlement(sid, run, 'authorized', 'stopped')
        elif action == 'revoked':
            revoked = SUPPORT['session_command']('grant', 'none', local[A], AGENT)
            assert revoked['state'] == 'revoked', revoked
            receipt = cases.settlement(sid, run, 'finished', 'revoked')
        else:
            receipt = None

            def sample_until_terminal():
                nonlocal max_sampled_state_bytes
                row = paperclip.request('heartbeat-runs/' + run)
                if row['status'] in ('succeeded', 'failed', 'cancelled', 'timed_out'):
                    return True
                sample = live()
                if sample is not None:
                    assert sample[1]['processes'] == observation['processes']
                    used_bytes = sample[1]['app_storage']['sampled_used_bytes']
                    max_sampled_state_bytes = max(max_sampled_state_bytes, used_bytes)

            until(sample_until_terminal, 'terminal Codex fixture with live state samples', 80)
        if action != 'passed':
            drained_at = time.monotonic()
            drained_checkout = checkout_snapshot()
        try:
            comment = cases.result(case, issue, run, action, session=sid)
        except AssertionError:
            print(json.dumps({'codex_case_failed': case, 'issue': issue, 'run': run, 'session': sid,
                              'max_sampled_state_bytes': max_sampled_state_bytes,
                              'observed_checkout': checkout_snapshot(), **observation}, sort_keys=True), flush=True)
            if action != 'passed':
                raise
            # The Stop and revoke cases are independent. Run them only after
            # an ordinary failed turn has confirmed its exact drain. Keep the
            # original failed result and fail the suite after those cases.
            cases.settlement(sid, run, 'authorized', 'probe-failed')
            verify_drain(sid, group)
            if owned_transport is not None:
                confirm_transport()
            SUPPORT['session_command']('grant', 'none', local[A], AGENT)
            paperclip.close_test_issue(issue, (run,))
            positive_failed = True
            continue
        # Close the already-settled assignment through the board before the
        # post-drain observation window. Preserve the exact-run assertion.
        try:
            paperclip.close_test_issue(issue, (run,))
        except AssertionError:
            unexpected = []
            for row in paperclip.request('issues/' + issue + '/runs'):
                other = row.get('runId')
                if isinstance(other, str) and other != run and RUN_UUID.fullmatch(other):
                    unexpected.append(board_run(paperclip.request('heartbeat-runs/' + other)))
            print(json.dumps({'codex_case_failed': case, 'stage': 'close', 'issue': issue,
                              'run': run, 'session': sid, 'comment': comment,
                              'unexpected_runs': unexpected}, sort_keys=True), flush=True)
            raise
        large_fixture = {}
        if action == 'passed':
            row, = paperclip.receipts(issue, run, agent)
            assert row['body'].endswith(
                ' | codex-fixture | Codex read, edit, application test and stock output stream verified'
                f' | task sha256 {expected_task}')
            assert all(value not in row['body'] for value in assigned_task.values())
            assert task_input.read_text() == 'after\n'
            with data_path.open('rb') as stream:
                size = os.fstat(stream.fileno()).st_size
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            assert size == len(data) and size > 2 * 1024 * 1024
            assert digest == hashlib.sha256(data).hexdigest()
            large_fixture = {
                'project_file_bytes': size, 'project_file_sha256': digest,
                'verified_stdout_bytes': len(command_output),
                'verified_stdout_sha256': hashlib.sha256(command_output).hexdigest(),
                'model_view_max_output_tokens': 256,
                'assigned_task_sha256': expected_task,
                'bounded_task_result_verified': True,
            }
            receipt = cases.settlement(sid, run, 'authorized', 'passed')
        else:
            # Observe beyond the fixture's five-second pause. A write that
            # finished before Stop is permitted; nothing may change after the
            # exact controller confirms the drain.
            time.sleep(max(0, drained_at + 5.1 - time.monotonic()))
            assert checkout_snapshot() == drained_checkout
            row, = paperclip.receipts(issue, run, agent)
            assert expected_task not in row['body']
            large_fixture = {'no_writes_after_confirmed_drain': True}
        verify_drain(sid, group)
        if owned_transport is not None:
            confirm_transport()
            large_fixture['routed_egress' if CODEX_ROUTED_EGRESS else 'controller_owned_tls'] = transport
        for process in observation['processes'].values():
            admin('test', '!', '-e', f"/proc/{process['pid']}")
        if CODEX_PRIVATE_STATE:
            verify_private_mount_cleanup(private)
            large_fixture['private_state_verified'] = {
                'canary_generation': generation, 'fresh_scratch': True,
                'executor_has_no_state_mount': True, 'app_mount_removed': True,
            }
        if action != 'revoked':
            SUPPORT['session_command']('grant', 'none', local[A], AGENT)
        cases.record(case, issue=issue, run=run, session=sid, comment=comment,
                     keep_issue=True, confirmed_drain=True, settlement=receipt['settlement'],
                     max_sampled_state_bytes=max_sampled_state_bytes, **observation, **large_fixture)
    if positive_failed:
        raise AssertionError('The Codex application and output fixture did not complete successfully')


def native_activation_witness():
    # Keep only allowlisted metadata; never attach raw controller output,
    # session identifiers or journal contents. The disposable observer cannot
    # issue, settle, repair, revoke or repeat the failed browser operation.
    report = {'observation': 'unavailable', 'causes': [], 'paths': {}}
    try:
        result = admin('/usr/bin/python3', '-I', '-S', '-B', HERE / 'native-journal-observer.py',
                       check=False, timeout=4)
        if result.returncode == 0 and len(result.stdout) <= 4096:
            saved = json.loads(result.stdout)
            if set(saved) == set(report) and saved['observation'] in ('accepted', 'refused', 'busy', 'unavailable'):
                report = saved
        (Path(os.environ['PC01_EVIDENCE_DIR']) / 'native-activation-journal.json').write_text(
            json.dumps(report, sort_keys=True) + '\n')
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print('Native activation journal witness unavailable', flush=True)


def revoke_grant_without_masking_fixture_failure(project):
    primary = sys.exc_info()[0] is not None
    try:
        SUPPORT['session_command']('grant', 'none', project, AGENT)
    except (AssertionError, OSError, subprocess.SubprocessError):
        if not primary:
            raise
        # The existing controller still refused the cleanup. Retain the
        # original failing operation instead of elevating a cleanup symptom.
        print('Native fixture cleanup: grant revocation unconfirmed', flush=True)


def exercise_native_admin_browser(browser, panel, local, projects, company, agent, tls_port, cert_pin):
    import faulthandler
    # This proves the installed controller's idle native-grant contract, not
    # connectivity or Runner binary enrollment; the separate native job tests those.
    assert not os.path.lexists(NATIVE_POLICY) and not os.path.lexists(POLICY)
    write_config(NATIVE_POLICY, json.dumps({
        'core_user': ACCOUNT, 'core_unit': UNIT, 'runner_user': ACCOUNT, 'version': 'installed-ci-idle-only',
        'runner': '/opt/devstack/paperclip-native/paperclip-runnerd', 'digest': 'sha256:' + '0' * 64,
    }))
    project = local[A]
    permit_path = f'/run/devstack-agent-permits/{project}.{AGENT}.permit'

    def permit():
        if admin('test', '!', '-e', permit_path, check=False).returncode == 0:
            return None
        return json.loads(admin('cat', permit_path).stdout)

    try:
        install_policy(tls_port, cert_pin, company, agent, {}, [])
        # Stack locations only, without arguments or the contents of the
        # authenticated session. Keep the fixture's normal cleanup on error.
        faulthandler.dump_traceback_later(90)
        try:
            browser.native_mapping_flow(project, projects[A], local[B], projects[B], panel.state, permit)
        finally:
            faulthandler.cancel_dump_traceback_later()
        assert json.loads(admin('cat', POLICY).stdout)['projects'] == {}
        assert not admin('systemctl', 'list-units', '--state=active,activating,deactivating', '--no-legend',
                         'devstack-executor-session-*').stdout.strip()
    except Exception:
        native_activation_witness()
        raise
    finally:
        try:
            revoke_grant_without_masking_fixture_failure(project)
        finally:
            admin('rm', '-f', NATIVE_POLICY, POLICY)


def main(work, node):
    assert (os.environ.get('GITHUB_ACTIONS'), os.environ.get('RUNNER_ENVIRONMENT')) == ('true', 'github-hosted')
    local = {}
    checkouts = {}
    created = []
    managed_proxy = False
    panel_auth_changed = False
    browsers = ExitStack()
    try:
        panel = AdminPanel()
        assert admin('cat', '/etc/devstack/auth.mode').stdout.strip() == 'disabled'
        admin('test', '!', '-e', '/etc/devstack/auth.hash')
        panel_auth_changed = True
        password = setup_panel(panel)
        browser = None
        if os.environ.get('PC01_PANEL_BROWSER') == '1':
            browser = runpy.run_path(str(HERE / 'installed-panel.py'))['InstalledPanel'](browsers, password)
        native_browser = None
        if os.environ.get('PC01_NATIVE_PANEL_BROWSER') == '1':
            assert os.environ.get('INSTALL_MODE') == 'fresh' and not WORKLOAD_CODEX
            native_browser = runpy.run_path(str(HERE / 'installed-panel.py'))['InstalledPanel'](browsers, password)
        del password
        fixtures = [(A, 'project-a')] if WORKLOAD_CODEX else [(A, 'project-a'), (B, 'project-b')]
        for slug, marker in fixtures:
            assert slug not in SUPPORT['registry']()
            assert not os.path.lexists(PROJECTS / slug)
            created.append(slug)
            local[slug] = provision_project(slug, marker)
            checkouts[slug] = (PROJECTS / slug).lstat()
            assert SUPPORT['pilot']('activate', slug)['project_id'] == local[slug]
        if not WORKLOAD_CODEX:
            verify_service_boundary()
        api_port = claim_port()
        origin = launch_paperclip(work, node, api_port)
        paperclip = Paperclip(origin)
        paperclip.wait_ready()
        paperclip.login()
        company = paperclip.company()
        if WORKLOAD_CODEX:
            if os.environ.get('PC01_WORKLOAD_CODEX_TRANSPORT') == '1':
                transport = runpy.run_path(str(HERE / 'codex-transport.py'))
                evidence = transport['exercise']()
                proof = json.dumps({'case': 'fixed-tls-transport-component', **evidence}, sort_keys=True)
                print(proof, flush=True)
                (Path(os.environ['PC01_EVIDENCE_DIR']) / 'transport.json').write_text(proof + '\n')
            managed_proxy = True
            with ReleaseGate() as gate, ExitStack() as fixtures:
                tls_port = claim_port()
                cert_pin = proxy(api_port, tls_port, gate, [])
                owned_transport = None
                if CODEX_ROUTED_EGRESS:
                    routed = runpy.run_path(str(HERE / 'codex-routed-egress.py'))
                    fixtures.enter_context(routed['fixture']())
                    owned_transport = routed['observe']
                elif os.environ.get('PC01_WORKLOAD_CODEX_OWNED_TLS') == '1':
                    owned_transport = runpy.run_path(str(HERE / 'codex-transport.py'))['observe_owned']
                run_codex_cases(paperclip, company, local, panel, tls_port, cert_pin, fixtures, owned_transport)
            return
        projects = {slug: paperclip.project(company, slug) for slug in [A, B, 'unmapped']}
        agent = paperclip.agent(company)
        browser_cases = ('browser-stop-320', 'browser-stop-360', 'browser-cap-revoke', 'browser-mapping-replacement', 'maintenance-active', 'maintenance-held') if browser else ()
        browser_workloads = BROWSER_CASES | ({MAIL_BROWSER_CASE} if WORKLOAD_MAIL else set()) if WORKLOAD_BROWSER else set()
        mail_workloads = MAIL_CASES | ({BROWSER_MAIL_CASE} if WORKLOAD_BROWSER else set()) if WORKLOAD_MAIL else set()
        late = {name: paperclip.issue(company, projects[A], None if name in WITHDRAWAL_CASES else agent, name,
                                      status='todo' if name in WITHDRAWAL_CASES else 'backlog')
                for name in ('positive-late-write', 'stop', 'stop-successor', 'cancel', 'unreleased-deadline', 'paperclip-writer-first',
                             'paperclip-before-disposable', 'revoke', 'downgrade', 'project-cap-downgrade',
                             *sorted(GATED_CASES), *browser_cases, *sorted(browser_workloads),
                             *sorted(mail_workloads))}
        if browser and MAINTENANCE_MULTI:
            late[MAINTENANCE_MULTI_CASE] = paperclip.issue(company, projects[A], agent, MAINTENANCE_MULTI_CASE)
            late[MAINTENANCE_MAIL_CASE] = paperclip.issue(company, projects[B], agent, MAINTENANCE_MAIL_CASE)
            mail_workloads.add(MAINTENANCE_MAIL_CASE)
        completion_issue = paperclip.issue(company, projects[A], None, 'Read-only A completes once', status='todo')
        Paperclip(origin, authenticated=False).request('issues/' + late['stop'] + '/comments', status=404)
        tls_port = claim_port()
        managed_proxy = True
        with ReleaseGate() as gate:
            gated = (GATED_CASES | (BROWSER_HELD if WORKLOAD_BROWSER else set())
                     | ({'maintenance-held'} if browser else set()))
            cert_pin = proxy(api_port, tls_port, gate, [late[name] for name in sorted(gated)])
            # A worker held before release does not need the late-write task.
            late_write = [issue for name, issue in late.items() if name not in gated | browser_workloads | mail_workloads]
            assert len(late_write) <= 16, 'The installed policy bounds the late-write issue list'
            workloads = [late[name] for name in sorted(browser_workloads)]
            mail = [late[name] for name in sorted(mail_workloads)]
            if native_browser is not None:
                exercise_native_admin_browser(native_browser, panel, local, projects, company, agent, tls_port, cert_pin)
            install_policy(tls_port, cert_pin, company, agent, {projects[slug]: key for slug, key in local.items()},
                           late_write, workloads, mail, complete_read_only_issue=completion_issue)
            admin('systemctl', 'start', SOCKET)
            state = panel.state()
            assert state['integration'] == {'state': 'unknown'} and not state['active'].get('runs')
            assert {row['name']: row['project_id'] for row in state['projects']} == local
            assert all(row['cap']['profile'] == 'none' and row['access'] == {'state': 'unknown'}
                       for row in state['projects'])
            Cases(paperclip, company, agent, projects, local, late, gate, panel, browser).run(completion_issue, native_browser)
            if browser:
                browser.finish(Path(os.environ['PC01_EVIDENCE_DIR']) / 'browser.json')
    finally:
        browsers.close()
        for project in local.values():
            revoke_grant_without_masking_fixture_failure(project)
        admin('systemctl', 'stop', SOCKET)
        admin('systemctl', 'stop', 'devstack-paperclip@*.service')
        assert not Path('/run/devstack-paperclip.sock').exists()
        sudo_list = admin('systemctl', 'list-units', '--state=active,activating,deactivating',
                          '--no-legend', 'devstack-executor-session-*').stdout
        assert not sudo_list.strip(), sudo_list
        if managed_proxy:
            admin('rm', '-f', PROXY)
            admin('systemctl', 'reload', 'nginx')
            admin('rm', '-f', TLS_DIR / 'proxy.pem', TLS_DIR / 'proxy-key.pem')
            admin('rmdir', TLS_DIR)
        # These are disposable, fixed PC-01 policies provisioned by this
        # fixture. Prove the deletion interlock before retiring the policy.
        if admin('test', '-f', POLICY, check=False).returncode == 0:
            pairs = json.loads(admin('cat', POLICY).stdout)['projects']
            assert set(pairs.values()) <= set(local.values())
            for slug, project in local.items():
                if project not in pairs.values():
                    continue
                refusal = SUPPORT['rpc']('delete_project', success=False, slug=slug,
                                         confirmation=slug, delete_database=False)
                assert 'usuń powiązanie' in refusal and SUPPORT['registry']()[slug]['project_id'] == project
                script = """
import json, sys
sys.path.insert(0, '/opt/devstack/daemon')
from paperclip_project_cap import read
from project_executor_sessions import registry_lock
with registry_lock():
    print(read(sys.argv[1])['revision'])
"""
                revision = admin('/usr/bin/python3', '-I', '-S', '-B', '-c', script, project).stdout.strip()
                receipt = SUPPORT['session_command']('set-paperclip-project-cap', project, revision, 'none')
                assert receipt['cap']['profile'] == 'none' and receipt['drain'] == 'confirmed'
            admin('rm', '--', POLICY)
        for slug in reversed(created):
            if slug in SUPPORT['registry']():
                SUPPORT['delete'](slug)
            assert slug not in SUPPORT['registry']()
            # Project deletion deliberately preserves checkout files. Remove
            # only the synthetic directory whose identity this job recorded.
            path = PROJECTS / slug
            if os.path.lexists(path):
                current = path.lstat()
                assert slug in checkouts and stat.S_ISDIR(current.st_mode) and os.path.samestat(checkouts[slug], current)
                assert shutil.rmtree.avoids_symlink_attacks
                shutil.rmtree(path)
            assert not os.path.lexists(path)
        admin('rm', '-f', POLICY.with_suffix('.ci-next'), '/etc/devstack/paperclip-pc01-probe.py')
        if panel_auth_changed:
            admin('/usr/bin/php', '/opt/devstack/scripts/configure-auth.php', '--no-password', '--i-understand-local-risk')
            admin('rm', '-f', '/etc/devstack/auth.hash')
    print('PASS installed PC-01 project, broker socket and session cleanup', flush=True)


if __name__ == '__main__':
    main(Path(sys.argv[1]), sys.argv[2])
