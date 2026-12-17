#!/usr/bin/env python3
"""Local Paperclip Process integration for the disposable PC-01 pilot."""
import base64
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import errno
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import select
import socket
import ssl
import struct
import sys
import threading
import time

ACCOUNT = 'devstack-paperclip'
AGENT = 'paperclip-pc01'
MANAGED_GRANT_AGENTS = frozenset({AGENT})
SOCKET = '/run/devstack-paperclip.sock'
CONFIG = Path('/etc/devstack/paperclip-pc01.json')
PROBE = CONFIG.with_name('paperclip-pc01-probe.py')
PROBE_SHA256 = 'd0ca1438abcaa1249ce5d94ce05a83d82b6e603510737e84b00a10753315ee97'
PAPERCLIP_SHA = '1ffe1fecb0d2dab06987d89069fe502842f75d9b'
COMMAND = '/usr/bin/python3'
ARGS = ['-I', '-S', '/opt/devstack/daemon/paperclip_pc01.py']
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
SCOPE = re.compile(r'[0-9a-f]{64}')
TOKEN = re.compile(r'([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]{43}')
CHECKOUTS = {'executor-accept-paperclip-a', 'executor-accept-paperclip-b'}
WORKER_SECONDS = 25
SUBSCRIPTION_WORKER_SECONDS = 120
RUN_ADMISSION_SECONDS = 120
WRAPPER_SECONDS = 160
REGISTRY_WAIT_SECONDS = 2
MAX_REQUEST = 8192
MAX_API_BODY = 512 * 1024
LEDGER_SCRATCH = '.settlement.tmp'
OUTCOMES = {'passed', 'denied', 'stopped', 'revoked', 'timed-out', 'probe-failed'}
BROWSER_MODE = 'browser-homepage'
BROWSER_PROOF = 'fixture homepage title verified'
MAIL_MODE = 'private-mail'
MAIL_PROOF = 'private test message verified'
SERVICE_WORKLOADS = {BROWSER_MODE: 'browser', MAIL_MODE: 'private_mail'}
QWEN_MODE = 'qwen-process'
QWEN_PROOF = 'Local model response and worker settlement'
CODEX_MODE = 'codex-fixture'
CODEX_SUBSCRIPTION = 'codex-subscription'
CODEX_MODES = {CODEX_MODE, CODEX_SUBSCRIPTION}
SUBSCRIPTION_PROOF = 'Stock ChatGPT subscription turn and executor stdout verified'
CODEX_PROOF = 'Codex read, edit, application test and stock output stream verified'
OPERATIONS = {'late write verified', 'write denied (EROFS)', 'create, edit and delete verified',
              BROWSER_PROOF, MAIL_PROOF, CODEX_PROOF, SUBSCRIPTION_PROOF, QWEN_PROOF}


def worker_seconds(mode):
    return SUBSCRIPTION_WORKER_SECONDS if mode == CODEX_SUBSCRIPTION else WORKER_SECONDS


class Refused(ValueError):
    pass


class LedgerUnavailable(Refused):
    pass


class LedgerFull(LedgerUnavailable):
    pass


def admission_time_left(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Refused('Project registry admission deadline expired')
    return remaining


class AdmissionSocket(ssl.SSLSocket):
    def recv_into(self, buffer, nbytes=None, flags=0):
        # http.client reads through a buffered socket file. Recalculate on
        # every underlying read so partial headers or bodies cannot reset the budget.
        self.settimeout(admission_time_left(self.deadline))
        return super().recv_into(buffer, nbytes, flags)


def uuid(value):
    if not isinstance(value, str) or not UUID.fullmatch(value) or value == '00000000-0000-0000-0000-000000000000':
        raise Refused('Invalid Paperclip ID')
    return value


def json_object(data):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise Refused('Duplicate JSON field')
        return obj

    obj = json.loads(data, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise Refused('Expected a JSON object')
    return obj


def protected_bytes(path, maximum):
    from project_executor_sessions import private_file
    from project_isolation_preflight import protected_parents

    protected_parents(path)
    with os.fdopen(private_file(path, maximum), 'rb') as stream:
        return stream.read(maximum + 1)


def load_policy():
    from project_executor_sessions import private_file
    from project_isolation_preflight import protected_parents

    def stamp(info):
        return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)

    protected_parents(CONFIG)
    with os.fdopen(private_file(CONFIG, 4096), 'rb') as stream:
        source = stamp(os.fstat(stream.fileno()))
        policy = json_object(stream.read(4097))
        if source != stamp(os.fstat(stream.fileno())):
            raise Refused('Paperclip policy changed while being read')
    principal = 'native_environment_id' if 'native_environment_id' in policy else 'agent_id'
    if (set(policy) - {'browser_issue_ids', 'mail_issue_ids', 'codex_issue_id', 'native_companies',
                       'complete_read_only_issue_id', 'codex_subscription', 'project_revisions', 'project_companies'} != {
            'api_port', 'api_cert_sha256', 'company_id', principal, 'projects', 'late_write_issue_ids'}
            or type(policy['api_port']) is not int or not 1024 <= policy['api_port'] <= 65535
            or not isinstance(policy['api_cert_sha256'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', policy['api_cert_sha256'])
            or not isinstance(policy['projects'], dict)
            or any(not isinstance(issues, list) or len(issues) > 16 for issues in (
                policy['late_write_issue_ids'], policy.get('browser_issue_ids', []), policy.get('mail_issue_ids', [])))):
        raise Refused('Invalid Paperclip pilot configuration')
    from project_executor import identifier

    # The protected config's existing size limit bounds the mapping. Native
    # tasks are scoped by each exact UUID pair, not by the PC-01 fixture count.
    for remote, local in policy['projects'].items():
        uuid(remote)
        identifier(local)
    if len(set(policy['projects'].values())) != len(policy['projects']):
        raise Refused('Ambiguous mapped checkout')
    late, browser, mail = (policy.get(field, []) for field in ('late_write_issue_ids', 'browser_issue_ids', 'mail_issue_ids'))
    if principal == 'native_environment_id':
        from paperclip_project_cap import native_workspace_policy
        if not native_workspace_policy(policy):
            raise Refused('A native environment cannot authorize pilot workloads')
    # A fresh Native instance can have no organizations. Even the empty
    # explicit map is validated together with its project revisions below.
    if policy['company_id'] is None:
        if principal != 'native_environment_id' or 'project_companies' not in policy:
            raise Refused('A default-free Native policy requires explicit organizations')
    else:
        uuid(policy['company_id'])
    if 'native_companies' in policy:
        enrolled = policy['native_companies']
        if (principal != 'native_environment_id' or not isinstance(enrolled, list)
                or not 1 <= len(enrolled) <= 1000 or policy['company_id'] in enrolled
                or enrolled != sorted({uuid(company) for company in enrolled})):
            raise Refused('Invalid Native organization enrollment')
    for value in [policy[principal], *late, *browser, *mail]:
        uuid(value)
    if not set(late).isdisjoint(browser) or not set(mail).isdisjoint([*late, *browser]):
        raise Refused('Ambiguous Paperclip fixture workload')
    if 'codex_issue_id' in policy and uuid(policy['codex_issue_id']) in [*late, *browser, *mail]:
        raise Refused('Ambiguous Codex fixture assignment')
    if 'complete_read_only_issue_id' in policy:
        completion = uuid(policy['complete_read_only_issue_id'])
        if completion in [*late, *browser, *mail, policy.get('codex_issue_id')]:
            raise Refused('Ambiguous read-only completion assignment')
    if 'codex_subscription' in policy:
        subscription = policy['codex_subscription']
        if (not isinstance(subscription, dict)
                or set(subscription) - {'business_prolite_workspace_id'} != {'issue_id', 'account_sha256'}
                or uuid(subscription['issue_id']) in [*late, *browser, *mail, policy.get('codex_issue_id'),
                                                        policy.get('complete_read_only_issue_id')]
                or not isinstance(subscription['account_sha256'], str)
                or not SCOPE.fullmatch(subscription['account_sha256'])
                or len(policy['projects']) != 1):
            raise Refused('Invalid subscription pilot enrollment')
        if 'business_prolite_workspace_id' in subscription:
            uuid(subscription['business_prolite_workspace_id'])
    if 'project_revisions' in policy:
        from paperclip_project_cap import native_workspace_policy

        revisions = policy['project_revisions']
        if (not native_workspace_policy(policy) or not isinstance(revisions, dict)
                or revisions.keys() != policy['projects'].keys()
                or any(not isinstance(row, list) or len(row) != 5
                       or any(type(value) is not int or value < 0 for value in row)
                       or not all(row[1:]) for row in revisions.values())):
            raise Refused('Invalid native Paperclip mapping revisions')
    if 'project_companies' in policy:
        companies = policy['project_companies']
        if (principal != 'native_environment_id' or not isinstance(companies, dict)
                or companies.keys() != policy['projects'].keys() or 'project_revisions' not in policy):
            raise Refused('Incomplete Paperclip organization mapping')
        for company in companies.values():
            uuid(company)
    policy['config_stamp'] = source
    return policy


def token_shape(request, policy, *, team=False):
    if set(request) != {'company_id', 'agent_id', 'run_id', 'token'}:
        raise Refused('Invalid Paperclip request')
    company, agent, run = (uuid(request[key]) for key in ('company_id', 'agent_id', 'run_id'))
    token = request['token']
    match = TOKEN.fullmatch(token) if isinstance(token, str) and len(token) <= 4096 else None
    enrolled = ('native_environment_id' in policy and company_enrolled(policy, company) if team else
                (company, agent) == (policy['company_id'], policy.get('agent_id')))
    if not match or not enrolled:
        raise Refused('Expected the configured Process identity')
    header, claims = (json_object(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
                      for part in match.groups())
    # This is a format/tuple filter. Paperclip verifies the signature and
    # requires its signed run_id to match our X-Paperclip-Run-Id header.
    if (header != {'alg': 'HS256', 'typ': 'JWT'} or claims.get('adapter_type') != 'process'
            or (claims.get('company_id'), claims.get('sub'), claims.get('run_id')) != (company, agent, run)
            or claims.get('key_scope') is not None or claims.get('authorizing_user_id') is not None
            or not isinstance(claims.get('instance_id'), str) or not claims['instance_id']
            or not all(type(claims.get(k)) is int for k in ('iat', 'exp'))
            or not 0 <= int(time.time()) - claims['iat'] <= 120 or claims['exp'] <= int(time.time())):
        raise Refused('Invalid or stale Process token')
    return company, agent, run


class PaperclipAPI:
    commit = PAPERCLIP_SHA
    arguments = ARGS

    def __init__(self, policy, request):
        self.policy = policy
        self.company, self.agent, self.run = token_shape(request, policy)
        self.headers = {'Authorization': 'Bearer ' + request['token'], 'X-Paperclip-Run-Id': self.run,
                        'Accept': 'application/json'}

    def call(self, path, payload=None, *, deadline=None, method=None):
        method = method or ('GET' if payload is None else 'POST')
        # A dedicated local HTTPS listener uses a root-configured leaf pin.
        # Check it before sending any credential. No proxy env or redirects.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        address = ('127.0.0.1', self.policy['api_port'])
        with closing(http.client.HTTPSConnection(*address, timeout=4, context=context)) as conn:
            if deadline is None:
                conn.connect()
            else:
                context.sslsocket_class = AdmissionSocket
                with socket.create_connection(address, timeout=admission_time_left(deadline)) as tcp:
                    tcp.settimeout(admission_time_left(deadline))
                    conn.sock = context.wrap_socket(tcp, server_hostname=address[0])
                conn.sock.deadline = deadline
            digest = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(digest, self.policy['api_cert_sha256']):
                raise Refused('Unexpected Paperclip API certificate')
            headers = {'Accept': 'application/json'} if path == 'health' else self.headers.copy()
            body = None
            if payload is not None:
                body = json.dumps(payload).encode('ascii')
                headers['Content-Type'] = 'application/json'
            if deadline is not None:
                conn.sock.settimeout(admission_time_left(deadline))
            conn.request(method, '/api/' + path, body, headers)
            with conn.getresponse() as response:
                if (response.status != (201 if method == 'POST' else 200)
                        or response.headers.get_content_type() != 'application/json'):
                    raise Refused('Paperclip API refused the request')
                data = response.read(MAX_API_BODY + 1)
                if len(data) > MAX_API_BODY:
                    raise Refused('Oversized Paperclip API response')
                if deadline is not None:
                    admission_time_left(deadline)
                return json_object(data)

    def active_context(self, *, deadline=None):
        issue = self.active_issue(deadline=deadline)
        return issue['id'], issue['projectId']

    def active_issue(self, *, deadline=None, max_age=RUN_ADMISSION_SECONDS):
        health = self.call('health', deadline=deadline)
        if tuple(health.get(k) for k in ('status', 'commit', 'deploymentMode', 'deploymentExposure')) != (
                'ok', self.commit, 'authenticated', 'private'):
            raise Refused('Expected the pinned private Paperclip instance')
        agent = self.call('agents/me', deadline=deadline)
        command = agent.get('adapterConfig')
        if ((agent.get('id'), agent.get('companyId'), agent.get('adapterType')) != (self.agent, self.company, 'process')
                or not isinstance(command, dict) or command.get('command') != COMMAND or command.get('args') != self.arguments):
            raise Refused('Unexpected Process configuration')
        run = self.call('heartbeat-runs/' + self.run, deadline=deadline)
        if (tuple(run.get(k) for k in ('id', 'agentId', 'companyId', 'status', 'scopeKind', 'runtimeMode'))
                != (self.run, self.agent, self.company, 'running', 'issue', 'legacy')):
            raise Refused('No active task-bound Process run')
        started = datetime.fromisoformat(run['startedAt'])
        if started.tzinfo is None or not -2 <= time.time() - started.timestamp() <= max_age:
            raise Refused('Paperclip run is too old')
        issue_id = uuid(run.get('issueId'))
        snapshot = run.get('contextSnapshot')
        if (not isinstance(snapshot, dict) or snapshot.get('issueId') != issue_id
                or snapshot.get('taskId', issue_id) != issue_id):
            raise Refused('Inconsistent Paperclip run task')
        issue = self.call('issues/' + issue_id + '?view=core', deadline=deadline)
        if ((issue.get('id'), issue.get('companyId'), issue.get('assigneeAgentId'), issue.get('executionRunId'))
                != (issue_id, self.company, self.agent, self.run)
                or issue.get('checkoutRunId') not in (None, self.run)
                or 'projectId' not in issue or issue['projectId'] != snapshot.get('projectId')):
            raise Refused('Paperclip issue no longer belongs to the active run')
        self.validate_scope(snapshot, issue)
        return issue

    def validate_scope(self, snapshot, issue):
        uuid(snapshot.get('projectId'))
        if issue.get('conversationAgentId') is not None or snapshot.get('conversationMode'):
            raise Refused('Expected a project task')

    def report(self, binding, receipt, disconnected):
        # A subscription-mode receipt is returned by run_probe only after exact
        # settlement. Allow that same run to report after the admission window.
        max_age = RUN_ADMISSION_SECONDS
        if receipt.get('mode') == CODEX_SUBSCRIPTION:
            max_age += WRAPPER_SECONDS
        issue = self.active_issue(max_age=max_age)
        if (issue['id'], issue['projectId']) != binding:
            raise Refused('Paperclip task changed before reporting')
        issue_id, project_id = binding
        kind = 'DevStack PC-01 subscription' if receipt.get('mode') == CODEX_SUBSCRIPTION else 'DevStack synthetic PC-01'
        text = f"{kind} | {receipt['outcome']} | run {self.run}"
        if 'session_id' in receipt:
            text += (f" | session {receipt['session_id']} | generation {receipt['generation']}"
                     f" | {receipt['profile']} | {receipt['mode']}")
        if receipt['outcome'] == 'passed':
            if receipt['mode'] not in (*SERVICE_WORKLOADS, *CODEX_MODES):
                text += ' | A marker verified'
            text += ' | ' + receipt['operation']
            if receipt['mode'] in CODEX_MODES:
                task_sha256 = receipt.get('task_sha256')
                if not isinstance(task_sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', task_sha256):
                    raise Refused('Assigned Codex task result is unconfirmed')
                text += ' | task sha256 ' + task_sha256
        complete = receipt.pop('_complete_read_only', False) and receipt['outcome'] == 'passed'
        subscription = receipt.get('mode') == CODEX_SUBSCRIPTION and receipt['outcome'] == 'passed'
        if complete or subscription:
            expected = (('read-only', CODEX_SUBSCRIPTION, SUBSCRIPTION_PROOF) if subscription
                        else ('read-only', 'probe', 'write denied (EROFS)'))
            enrolled_issue = (self.policy.get('codex_subscription', {}).get('issue_id') if subscription
                              else self.policy.get('complete_read_only_issue_id'))
            if (issue_id != enrolled_issue or issue.get('status') not in ('todo', 'in_progress')
                    or issue.get('assigneeUserId') is not None or load_policy() != self.policy
                    or (receipt['profile'], receipt['mode'], receipt['operation']) != expected):
                raise Refused('Paperclip read-only completion is no longer authorized')
        if disconnected():
            raise Refused('Paperclip wrapper disconnected')
        # The protected claim gates a single write. Never retry or fall back
        # to a comment after an ambiguous response.
        if complete or subscription:
            updated = self.call('issues/' + issue_id, {'status': 'done', 'comment': text}, method='PATCH')
            if ((updated.get('id'), updated.get('companyId'), updated.get('projectId'),
                 updated.get('assigneeAgentId'), updated.get('status'))
                    != (issue_id, self.company, project_id, self.agent, 'done')):
                raise Refused('Paperclip issue completion is unconfirmed')
            saved = updated.get('comment')
            if not isinstance(saved, dict):
                raise Refused('Paperclip completion receipt is unconfirmed')
        else:
            saved = self.call('issues/' + issue_id + '/comments', {'body': text})
        if (saved.get('issueId'), saved.get('authorAgentId'), saved.get('createdByRunId'), saved.get('body')) != (
                issue_id, self.agent, self.run, text):
            raise Refused('Paperclip result delivery is unconfirmed')
        return uuid(saved.get('id'))


def project_company(policy, remote):
    # Old policies have exactly one enrolled organization. A mixed map must
    # name every organization explicitly, never infer one for a missing pair.
    return policy['project_companies'][remote] if 'project_companies' in policy else policy['company_id']


def company_enrolled(policy, company):
    # Project access still requires the exact project_company and project grant.
    if company is None:
        return False
    if company == policy['company_id']:
        return True
    return 'native_environment_id' in policy and (
        company in policy.get('native_companies', ()) or company in policy.get('project_companies', {}).values())


def native_enrolled(policy, scope):
    # The protected enrollment chooses the organization and Environment Driver.
    # Paperclip alone selects the agent, still bound to the exact run and lease.
    agent = uuid(scope['agentId'])
    if not company_enrolled(policy, scope['companyId']):
        return False
    if 'native_environment_id' in policy:
        return ('agent_id' not in policy and uuid(scope['environmentId']) == policy['native_environment_id'])
    return agent == policy['agent_id']


@dataclass(frozen=True)
class NativeTaskAssignment:
    company_id: str
    environment_id: str
    lease_id: str
    task_id: str
    run_id: str
    issue_id: str
    agent_id: str
    project_id: str | None
    read_only: bool = False
    fresh: tuple[str, str, str | None] | None = None

    def __post_init__(self):
        for value in (self.company_id, self.environment_id, self.lease_id, self.run_id,
                      self.issue_id, self.agent_id):
            uuid(value)
        if self.project_id is not None:
            uuid(self.project_id)
        if not isinstance(self.task_id, str) or not self.task_id:
            raise Refused('Missing native Runner task identity')
        if type(self.read_only) is not bool:
            raise Refused('Invalid native Runner checkout mode')
        if self.fresh is not None:
            attempt, source, previous = self.fresh
            if previous is not None:
                uuid(previous)
            if self.project_id is None or uuid(source) == self.run_id or uuid(attempt) in (source, previous):
                raise Refused('Invalid native Retry scope')

    def fresh_scope(self):
        if self.fresh is None:
            return None
        # The protected marker carries no path or provider-controlled text.
        binding = [self.company_id, self.environment_id, self.project_id, self.issue_id, self.agent_id, *self.fresh]
        return [self.fresh[0], hashlib.sha256(json.dumps(binding).encode()).hexdigest()]

    @property
    def profile(self):
        return 'read-only' if self.read_only else 'developer'


WORKER = r"""
import os, runpy, signal, sys, threading, time
from pathlib import Path

mode, access, projects, deadline = sys.argv[1:]
deadline = int(deadline)
left = deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
if left <= 0:
    sys.exit(124)
signal.signal(signal.SIGALRM, signal.SIG_DFL)
signal.setitimer(signal.ITIMER_REAL, left / 1_000_000_000)
if os.read(0, 1) != b'+':
    sys.exit(125)
if time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= deadline:
    sys.exit(124)

def watch_lease():
    try:
        os.read(0, 1)
    finally:
        os._exit(125)

threading.Thread(target=watch_lease, daemon=True).start()
assert len(os.environ.keys() & {'PAPERCLIP_API_KEY', 'PAPERCLIP_API_URL', 'PAPERCLIP_RUN_ID'}) == 0
assert Path.cwd() == Path('/workspace')
assert (os.stat('.').st_uid, os.stat('.').st_gid) == (os.getuid(), os.getgid())
flags = os.statvfs('.').f_flag
required = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
assert flags & required == required and bool(flags & os.ST_RDONLY) == (access == 'ro')
for outside in (projects, '/var/lib/devstack', '/opt/devstack', '/run/devstack-paperclip.sock'):
    assert not os.path.lexists(outside)
print('ready', os.getuid(), os.getgid(), flush=True)
if mode == 'browser-homepage':
    tools = runpy.run_path('/run/programmer/homepage.py')
    if tools['open_project'](fixture_homepage=True) != 'opened':
        sys.exit(1)
    print('{"schema":"devstack-paperclip-browser-v1","homepage":true}', flush=True)
elif mode == 'private-mail':
    try:
        tools = runpy.run_path('/run/devstack-proof.py')
        tools['verify_private_test_message']()
    except Exception as error:
        from traceback import extract_tb

        frame = extract_tb(error.__traceback__)[-1]
        errno = getattr(error, 'errno', None)
        detail = f' errno={errno}' if isinstance(errno, int) else ''
        try:
            with open('/tmp/devstack-mailpit.log', 'rb') as log:
                startup = log.read(4096).lower()
            for phrase, code in ((b'permission denied', 'permission-denied'),
                                 (b'operation not permitted', 'operation-not-permitted'),
                                 (b'address already in use', 'address-in-use'),
                                 (b'cannot assign requested address', 'address-unavailable'),
                                 (b'disk i/o error', 'disk-io'),
                                 (b'no such file or directory', 'missing-file')):
                if phrase in startup:
                    detail += f' mailpit={code}'
                    break
        except OSError:
            pass
        print(f'Paperclip private_mail worker failed: {type(error).__name__} '
              f'{Path(frame.filename).name}:{frame.lineno}{detail}', file=sys.stderr, flush=True)
        sys.exit(1)
    print('{"schema":"devstack-paperclip-mail-v1","message":true}', flush=True)
    # Give the installed gate a bounded window to withdraw the exact lease
    # after capture while the private daemon is still in this cgroup.
    time.sleep(6)
else:
    sys.argv = ['/run/devstack-proof.py'] + (['late-write'] if mode == 'late-write' else [])
    runpy.run_path(sys.argv[0], run_name='__main__')
completed = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
if completed >= deadline:
    sys.exit(124)
print('complete', completed, flush=True)
"""


def worker_expired(invocation):
    deadline = invocation['deadline']
    return deadline is not None and time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= deadline


def require_worker_window(invocation):
    deadline = invocation['deadline']
    if deadline is None:
        if (invocation['mode'] != 'native-exec' or invocation.get('native_host_fence') is not True
                or not invocation.get('native_owner_unit') or not invocation.get('native_owner_invocation')):
            raise Refused('Paperclip worker deadline missing')
        return None
    remaining_ns = deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if remaining_ns <= 0:
        raise Refused('Paperclip worker deadline elapsed')
    return remaining_ns


def worker_runtime_ms(invocation):
    remaining_ns = require_worker_window(invocation)
    if remaining_ns is None:
        return 0  # Pinned Runner capability: no whole-task lifetime.
    remaining_ms = remaining_ns // 1_000_000
    if not remaining_ms:
        raise Refused('Paperclip worker deadline elapsed')
    return remaining_ms


def connect_worker_lease(record):
    # The session record is root-private. Hand the sandbox only the read
    # side of an exact launch lease as stdin, with no token or control API.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.connect(str(record / 'paperclip-lease.sock'))
        if peer_uid(peer) != 0:
            raise Refused('Unexpected Paperclip lease owner')
        peer.shutdown(socket.SHUT_WR)
        os.dup2(peer.fileno(), 0)


def worker_argv(pinned, binding, readonly, invocation):
    from project_executor import sandbox_argv, socket_filter
    from project_workspace import file_data

    require_worker_window(invocation)
    path = Path(binding['path'])
    if (path.name not in CHECKOUTS or invocation['mode'] == 'late-write' and readonly
            or binding.get('services', []) != [] or binding['request']['agent_id'] != AGENT):
        raise Refused('Invalid synthetic checkout or service selection')
    probe = protected_bytes(PROBE, 16384)
    if hashlib.sha256(probe).hexdigest() != PROBE_SHA256:
        raise Refused('Unexpected synthetic probe bytes')
    source = file_data(probe.decode('ascii'), pinned)
    pinned.fds.append(socket_filter())
    return sandbox_argv(pinned.fds[0], None, source, pinned.fds[-1], {
        'profile': 'read' if readonly else 'write-cli',
        'argv': [COMMAND, '-I', '-S', '-c', WORKER, invocation['mode'],
                 'ro' if readonly else 'rw', str(path.parent), str(invocation['deadline'])],
    })


def browser_argv(pinned, binding, mapping, session, invocation):
    from project_browser import available, start_browser
    from project_workspace import prepare_network, tools_release, workspace_args

    require_worker_window(invocation)
    account = binding['request']
    slug = Path(binding['path']).name
    if (slug not in CHECKOUTS or account['agent_id'] != AGENT or account['profile'] != 'developer'
            or binding.get('services') != ['browser']):
        raise Refused('Browser workload requires an isolated fixture and browser-only Developer grant')
    domain = binding['routing'][0]
    with tools_release() as (release, lock):
        if not available(release):
            raise Refused('Managed Chromium is unavailable')
        net, package_cert = prepare_network(mapping, slug, domain, lock, pinned.path,
                                            browser=True, dependencies=False)
        try:
            browser_dir = start_browser(session, pinned.path, domain, release, net, fixture_only=True)
        finally:
            os.close(net)
    if browser_dir is None or package_cert is not None:
        raise Refused('Browser-only workspace is unavailable')
    return workspace_args(pinned, pinned.fds[0], mapping, binding, None, None, browser_dir,
                          private_mail=False, paperclip_deadline=invocation['deadline'])


def mail_argv(pinned, binding, invocation):
    from project_executor import sandbox_argv, socket_filter
    from project_isolation_preflight import protected_control, protected_parents
    from project_workspace import private_mail_files

    require_worker_window(invocation)
    account = binding['request']
    if (Path(binding['path']).name not in CHECKOUTS or account['agent_id'] != AGENT
            or account['profile'] != 'developer' or binding.get('services') != ['private_mail']
            or binding['routing'][1] is not True):
        raise Refused('Private test mail requires an isolated fixture and a mail-only Developer grant')
    software = private_mail_files()
    if not software:
        raise Refused('Private Mailpit is unavailable')
    source = Path(__file__).with_name('project_workspace.py')
    protected_parents(source)
    protected_control(source, directory=False)
    worker = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    pinned.fds.append(worker)
    pinned.fds.append(socket_filter(developer=True))
    mounts = [option for path in software for option in ('--ro-bind', str(path), str(path))]
    # The read-only sandbox provides a fresh loopback namespace and tmpfs.
    # Only its socket filter is widened to use the in-session TCP listeners.
    return sandbox_argv(pinned.fds[0], None, worker, pinned.fds[-1], {
        'profile': 'read', 'argv': [COMMAND, '-I', '-S', '-c', WORKER, MAIL_MODE, 'ro',
                                   str(Path(binding['path']).parent), str(invocation['deadline'])],
    }, extra_mounts=mounts)


def operation(output_fd, identity, profile, mode, deadline):
    try:
        data = os.pread(output_fd, 1025, 0)
        if len(data) > 1024 or not data.endswith(b'\n'):
            return None
        lines = data.splitlines()
        if len(lines) != 3 or lines[0] != f'ready {identity[0]} {identity[1]}'.encode('ascii'):
            return None
        completion = re.fullmatch(rb'complete ([1-9][0-9]{0,19})', lines[2])
        if completion is None or int(completion[1]) >= deadline:
            return None
        result = json_object(lines[1])
    except (OSError, ValueError, RecursionError):
        return None
    if mode == BROWSER_MODE:
        return BROWSER_PROOF if profile == 'developer' and result.get('homepage') is True and result == {
            'schema': 'devstack-paperclip-browser-v1', 'homepage': True} else None
    if mode == MAIL_MODE:
        return MAIL_PROOF if profile == 'developer' and result.get('message') is True and result == {
            'schema': 'devstack-paperclip-mail-v1', 'message': True} else None
    if mode == CODEX_SUBSCRIPTION:
        return SUBSCRIPTION_PROOF if profile == 'read-only' and result == {
            'schema': 'devstack-paperclip-codex-subscription-v1', 'task': 'completed'} else None
    if mode == CODEX_MODE:
        return CODEX_PROOF if profile == 'developer' and result == {
            'schema': 'devstack-paperclip-codex-fixture-v1', 'task': 'completed'} else None
    base = {'schema': 'devstack-pc01-probe-v1', 'marker': 'devstack-pc01:project-a'}
    if mode == 'late-write':
        return 'late write verified' if result == {**base, 'late_write': 'completed'} else None
    if profile == 'read-only':
        return 'write denied (EROFS)' if result == {**base, 'write': {'create': 'denied', 'errno': 'EROFS'}} else None
    return ('create, edit and delete verified' if result == {
        **base, 'write': {'create': 'verified', 'edit': 'verified', 'delete': 'verified'}} else None)


def read_operation(session, invocation):
    from project_executor_sessions import private_file

    if session.entry['invocation'] is None:
        return None
    with os.fdopen(private_file(session.output, 65536), 'rb') as output:
        return operation(output.fileno(), session.entry['identity'], session.request()['profile'],
                         invocation['mode'], invocation['deadline'])


def peer_uid(conn):
    return struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def peer_gone(conn, seconds=0):
    # There is exactly one input line. EOF or extra input ends this invocation.
    return bool(select.select([conn], [], [], seconds)[0])


def ledger_path(run_id):
    from project_executor_sessions import SESSION_STATE

    return SESSION_STATE.with_name('paperclip-pc01-runs') / uuid(run_id)


def claim_run(run_id, *, deadline=None, subscription=False):
    from project_executor_sessions import MAX_LIVE, SessionError, private_directory, sync_directory

    path = ledger_path(run_id)
    if subscription:
        path = path.with_name('subscription-' + path.name)
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        private_directory(path.parent)
        # Admission is indexed by the exact UUID, independent of history.
        # Leave space for live settlements, the next claim and atomic replace.
        space = os.statvfs(path.parent)
        if (space.f_favail < 2 or
                space.f_bavail * space.f_frsize < (MAX_LIVE + 2) * max(4096, space.f_frsize)):
            raise LedgerFull('Insufficient Paperclip replay ledger capacity')
        if deadline is not None:
            admission_time_left(deadline)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            raise Refused('Paperclip assignment was already claimed' if subscription
                          else 'Paperclip run was already claimed') from None
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        sync_directory(path.parent)
        sync_directory(path.parent.parent)
    except Refused:
        raise
    except (OSError, SessionError, ValueError) as exc:
        # Never roll back an ambiguous claim. Recovery must see the same fence.
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise LedgerFull('Insufficient Paperclip replay ledger capacity') from None
        raise LedgerUnavailable('Cannot persist Paperclip replay claim') from None


def settlement_entry(run_id, sid):
    from project_executor_sessions import REASONS, identifier, private_directory, private_file

    path = ledger_path(run_id)
    try:
        private_directory(path.parent)
        fd = private_file(path, 4096)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        data = stream.read()
    if not data:
        return None
    receipt = json_object(data)
    outcome = receipt.get('outcome')
    state = receipt.get('state')
    reason = receipt.get('reason')
    fields = {'schema', 'session_id', 'project_id', 'agent_id', 'profile', 'generation', 'state', 'reason',
              'run_id', 'settlement', 'outcome'}
    if outcome == 'passed':
        fields.add('operation')
    if (receipt.get('session_id') != sid or receipt.get('run_id') != run_id
            or set(receipt) != fields or type(receipt['schema']) is not int or receipt['schema'] != 1
            or receipt['agent_id'] != AGENT or receipt['profile'] not in ('read-only', 'developer')
            or receipt['settlement'] not in ('prepared', 'confirmed')
            or not isinstance(outcome, str) or outcome not in OUTCOMES or outcome == 'denied'
            or state not in ('authorized', 'finished', 'failed')
            or (reason is not None if state == 'authorized' else not isinstance(reason, str) or reason not in REASONS)
            or outcome == 'passed' and (not isinstance(receipt['operation'], str) or receipt['operation'] not in OPERATIONS)):
        raise Refused('Unexpected Paperclip settlement evidence')
    if receipt['project_id'] is not None or receipt['profile'] != 'read-only':
        identifier(receipt['project_id'])
    identifier(receipt['generation'])
    return receipt


def read_settlement(run_id, sid):
    from project_executor_sessions import sync_directory

    receipt = settlement_entry(run_id, sid)
    if receipt is None or receipt['settlement'] != 'confirmed':
        return None
    # A failed publisher may have renamed the receipt before syncing the
    # directory. Make the historical receipt durable before returning it.
    sync_directory(ledger_path(run_id).parent)
    return receipt


def check_settlement_request(receipt, session):
    for key in ('session_id', 'project_id', 'generation', 'agent_id', 'profile'):
        if receipt[key] != session[key]:
            raise Refused('Paperclip settlement differs from its original grant')


def prepare_settlement(run_id, ending, outcome, *, proof=None):
    from project_executor_sessions import encoded, private_file, replace_private, sync_directory

    path = ledger_path(run_id)
    existing = settlement_entry(run_id, ending['session_id'])
    os.close(private_file(path, 4096))
    if existing is not None:
        check_settlement_request(existing, ending)
        # The last writer may have renamed successfully and failed to sync.
        sync_directory(path.parent)
        return
    receipt = {**ending, 'run_id': run_id, 'settlement': 'prepared', 'outcome': outcome}
    if outcome == 'passed':
        if proof not in OPERATIONS:
            raise Refused('Paperclip proof is unconfirmed')
        receipt['operation'] = proof
    replace_private(path, encoded(receipt), scratch=LEDGER_SCRATCH)


def record_settlement(run_id, ended):
    from project_executor_sessions import encoded, replace_private, sync_directory

    path = ledger_path(run_id)
    prepared = settlement_entry(run_id, ended['session_id'])
    if prepared is None or ended['state'] not in ('authorized', 'finished', 'failed'):
        raise Refused('Missing Paperclip settlement intent')
    check_settlement_request(prepared, ended)
    if prepared['settlement'] == 'confirmed':
        sync_directory(path.parent)
        return prepared
    receipt = {**prepared, **ended, 'settlement': 'confirmed'}
    if ended['reason'] == 'revoked' or prepared['state'] == 'authorized' and ended['state'] != 'authorized':
        receipt['outcome'] = 'revoked' if ended['reason'] == 'revoked' else 'stopped'
        receipt.pop('operation', None)
    replace_private(path, encoded(receipt), scratch=LEDGER_SCRATCH)
    return receipt


def seconds_left(deadline):
    return max(0, (deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 1_000_000_000)


class WorkerLease:
    """Fence the exact sandbox upon wrapper loss independently of registry progress."""

    def __init__(self, wrapper, worker, deadline):
        self.wrapper = wrapper
        self.worker = worker
        self.deadline = deadline
        self.finished = threading.Event()
        self.reason = None
        self.watcher = threading.Thread(target=self.watch)

    def watch(self):
        while not self.finished.is_set():
            remaining = seconds_left(self.deadline)
            if remaining == 0:
                self.reason = 'timed-out'
                break
            if peer_gone(self.wrapper, min(remaining, 0.10)):
                self.reason = 'stopped'
                break
        if self.reason is not None:
            self.fence()

    def fence(self):
        try:
            self.worker.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def __enter__(self):
        self.watcher.start()
        return self

    def __exit__(self, *_exc):
        self.fence()
        self.finished.set()
        self.watcher.join()


@contextmanager
def admission_locks(conn, api, binding, admission_revision):
    from paperclip_maintenance import require_open
    import project_executor_sessions as sessions

    deadline = time.monotonic() + REGISTRY_WAIT_SECONDS
    while True:
        admission_time_left(deadline)
        with ExitStack() as locks:
            locks.enter_context(sessions.update_read_lock())
            admission_time_left(deadline)
            try:
                locks.enter_context(sessions.registry_lock(blocking=False))
            except BlockingIOError:
                pass
            else:
                if peer_gone(conn):
                    raise Refused('Paperclip wrapper disconnected')
                admission_time_left(deadline)
                require_open(admission_revision)
                yield deadline
                return
        # Reconciliation may briefly hold the registry lock. Drop the
        # maintenance lock while waiting and refresh authority outside both.
        if peer_gone(conn, min(admission_time_left(deadline), 0.25)):
            raise Refused('Paperclip wrapper disconnected')
        admission_time_left(deadline)
        if api.active_context(deadline=deadline) != binding:
            raise Refused('Paperclip task changed while waiting for admission')


def reserve_probe(conn, api, binding, listener, admission_revision):
    import paperclip_project_cap as caps
    import project_executor_sessions as sessions

    issue_id, paperclip_project = binding
    project = api.policy['projects'].get(paperclip_project)
    with admission_locks(conn, api, binding, admission_revision) as deadline:
        if api.policy != load_policy():
            raise Refused('Paperclip mapping changed while waiting for admission')
        subscription = api.policy.get('codex_subscription')
        if subscription is not None and issue_id != subscription['issue_id']:
            raise Refused('Paperclip issue is outside the subscription pilot')
        claim_run(api.run, deadline=deadline)
        if project is None:
            return {'outcome': 'denied'}, None
        approval = caps.project_binding(project, api.policy)
        cap = caps.read(project)
        if not caps.allows(cap, 'read-only', binding=approval):
            return {'outcome': 'denied'}, None
        journal = sessions.Journal()
        permit = sessions.read_permit(sessions.permit_path(project, AGENT))
        if permit is None:
            return {'outcome': 'denied'}, None
        grant = permit['request']
        session = sessions.lookup(journal, grant['session_id'])
        if subscription is not None:
            mode = CODEX_SUBSCRIPTION
        elif issue_id == api.policy.get('codex_issue_id'):
            mode = CODEX_MODE
        elif issue_id in api.policy.get('mail_issue_ids', []):
            mode = MAIL_MODE
        elif issue_id in api.policy.get('browser_issue_ids', []):
            mode = BROWSER_MODE
        else:
            mode = 'late-write' if issue_id in api.policy['late_write_issue_ids'] else 'probe'
        service = SERVICE_WORKLOADS.get(mode)
        if (session.request() != grant or session.entry['state'] != 'authorized'
                or permit.get('paperclip_binding') != approval or session.entry.get('paperclip_binding') != approval
                or not caps.allows(cap, grant['profile'], binding=approval, service=service)
                or Path(permit['binding']['path']).name not in CHECKOUTS
                or grant['profile'] == 'developer'
                and permit['binding'].get('services') != ([service] if service is not None else [])
                or mode == CODEX_MODE and (grant['profile'] != 'developer'
                                           or Path(permit['binding']['path']).name != 'executor-accept-paperclip-a')
                or mode == CODEX_SUBSCRIPTION and (grant['profile'] != 'read-only' or cap['profile'] != 'read-only'
                                                   or Path(permit['binding']['path']).name != 'executor-accept-paperclip-a')
                or service == 'private_mail' and permit['binding']['routing'][1] is not True
                or mode == 'late-write' and grant['profile'] != 'developer'):
            return {'outcome': 'denied'}, None
        marker = {'run_id': api.run, 'mode': mode, 'cap_revision': cap['revision'], 'paperclip_binding': approval,
                  'deadline': time.clock_gettime_ns(time.CLOCK_BOOTTIME) + worker_seconds(mode) * 1_000_000_000}
        if mode == CODEX_SUBSCRIPTION:
            claim_run(issue_id, deadline=deadline, subscription=True)
            marker['account_sha256'] = subscription['account_sha256']
            if 'business_prolite_workspace_id' in subscription:
                marker['business_prolite_workspace_id'] = subscription['business_prolite_workspace_id']
        sid, profile = grant['session_id'], grant['profile']
        started = sessions.dispatch(journal, sid, project, grant['generation'], AGENT, profile,
                                    listener=listener, paperclip=marker)
        if started['state'] != 'starting':
            if started['state'] not in sessions.TERMINAL:
                raise Refused('Paperclip worker cleanup is unconfirmed')
            if mode == CODEX_SUBSCRIPTION:
                # The subscription task has not been released to a worker.
                log_subscription_diagnostic('unit-start-refused turn=not-started app=not-started exec=not-started')
            return {'outcome': 'probe-failed'}, None
        try:
            output_fd = sessions.private_file(session.output, 65536)
        except sessions.ERRORS:
            sessions.settle_paperclip(journal, sessions.lookup(journal, sid), api.run, outcome='probe-failed')
            raise
    result = {'outcome': 'stopped', 'session_id': sid, 'generation': grant['generation'],
              'profile': profile, 'mode': mode}
    if (issue_id == api.policy.get('complete_read_only_issue_id') and profile == 'read-only' and mode == 'probe'
            and Path(permit['binding']['path']).name == 'executor-accept-paperclip-a'):
        result['_complete_read_only'] = True
    return result, (marker, output_fd)


def release_probe(conn, api, binding, worker, result, marker, admission_revision, *, task=None):
    import paperclip_project_cap as caps
    import project_executor_sessions as sessions

    project = api.policy['projects'][binding[1]]
    with admission_locks(conn, api, binding, admission_revision):
        approval = caps.project_binding(project, api.policy)
        cap = caps.read(project)
        service = SERVICE_WORKLOADS.get(marker['mode'])
        if (api.policy != load_policy() or marker.get('paperclip_binding') != approval
                or not caps.allows(cap, result['profile'], binding=approval, service=service)):
            raise Refused('Paperclip project cap or mapping changed before release')
        current = sessions.lookup(sessions.Journal(), result['session_id'])
        expected = {'schema': 1, 'session_id': result['session_id'], 'project_id': project, 'agent_id': AGENT,
                    'generation': result['generation'], 'profile': result['profile']}
        if (current.request() != expected or current.entry['state'] not in {'starting', 'running'}
                or sessions.paperclip_run(current) != marker or not sessions.permitted(current)
                or current.entry.get('paperclip_binding') != approval or current.entry['invocation'] is None):
            raise Refused('Paperclip grant or invocation changed before release')
        if service is not None and current.entry['binding'].get('services') != [service]:
            raise Refused('Paperclip service grant changed before release')
        if service == 'private_mail' and current.entry['binding']['routing'][1] is not True:
            raise Refused('Paperclip private mailbox is unavailable')
        if service == 'browser':
            from project_browser import companion_ready

            if not companion_ready(current):
                raise Refused('Exact Paperclip browser companion is unavailable')
        if peer_gone(conn):
            raise Refused('Paperclip wrapper disconnected before release')
        remaining = seconds_left(marker['deadline'])
        if remaining == 0:
            raise Refused('Paperclip worker deadline elapsed')
        if cap['revision'] != marker['cap_revision']:
            sid = sessions.identifier(result['session_id'])
            print(f'DevStack PC-01 release refused: cap-revision-changed run {uuid(api.run)} session {sid}',
                  file=sys.stderr, flush=True)
            raise Refused('Paperclip project cap revision changed before release')
        if (marker['mode'] in CODEX_MODES) != (task is not None):
            raise Refused('Missing or unexpected assigned Codex task')
        worker.settimeout(min(remaining, 1))
        worker.sendall(b'+' if task is None else b'+' + task + b'\n')


def watch_worker(lease, result, marker, output_fd):
    import project_executor_sessions as sessions

    while True:
        with sessions.registry_lock():
            current = sessions.lookup(sessions.Journal(), result['session_id'])
            if sessions.paperclip_run(current) != marker:
                return
            if current.observe()[0] in sessions.STOPPED:
                proof = None
                if current.entry['invocation'] is not None:
                    proof = operation(output_fd, current.entry['identity'], result['profile'],
                                      result['mode'], marker['deadline'])
                if proof is not None:
                    result.update(outcome='passed', operation=proof)
                else:
                    expired = 'timed-out' if seconds_left(marker['deadline']) == 0 else 'probe-failed'
                    result['outcome'] = lease.reason or expired
                return
        if lease.reason is not None:
            result['outcome'] = lease.reason
            return
        time.sleep(0.15)


def log_subscription_diagnostic(detail):
    try:
        print(f'DevStack PC-01 subscription diagnostic: {detail}', file=sys.stderr, flush=True)
    except OSError:
        pass


def report_subscription_failure(output_fd):
    from paperclip_codex_fixture import SUBSCRIPTION_FAILURE_LINE

    match = None
    try:
        match = SUBSCRIPTION_FAILURE_LINE.search(os.pread(output_fd, 4096, 0))
    except OSError:
        pass
    detail = 'unavailable turn=unknown app=unknown exec=unknown'
    if match and (match[2] is None or int(match[2]) <= SUBSCRIPTION_WORKER_SECONDS * 1000):
        detail = match[1].decode('ascii')
    log_subscription_diagnostic(detail)


def run_probe(conn, api, binding, admission_revision=None):
    from paperclip_maintenance import require_open
    import project_executor_sessions as sessions

    admission_revision = require_open(admission_revision)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        result, reserved = reserve_probe(conn, api, binding, listener, admission_revision)
        if reserved is None:
            return result
        marker, output_fd = reserved
        sid = result['session_id']
        codex = marker.get('mode') in CODEX_MODES
        attached = False
        task = None
        try:
            ready, _, _ = select.select([conn, listener], [], [], seconds_left(marker['deadline']))
            if not ready:
                result['outcome'] = 'timed-out'
            elif conn not in ready:
                worker, _ = listener.accept()
                attached = True
                with worker, WorkerLease(conn, worker, marker['deadline']) as lease:
                    if peer_uid(worker) != 0:
                        raise Refused('Unexpected local Paperclip worker')
                    # The sandbox cannot touch project data until this second
                    # proof of current issue ownership, after actual launch.
                    if codex:
                        assigned = api.active_issue()
                        current = assigned['id'], assigned['projectId']
                    else:
                        current = api.active_context()
                    if current != binding:
                        raise Refused('Paperclip task changed before worker release')
                    if codex:
                        from paperclip_codex_fixture import subscription_task, task_payload

                        if marker['mode'] == CODEX_SUBSCRIPTION:
                            if assigned.get('status') not in ('todo', 'in_progress') or assigned.get('assigneeUserId') is not None:
                                raise Refused('Subscription pilot requires an agent-only active assignment')
                            task = subscription_task()
                        else:
                            task = task_payload(assigned)
                    if lease.reason is None and not peer_gone(conn) and seconds_left(marker['deadline']) > 0:
                        release_probe(conn, api, binding, worker, result, marker, admission_revision, task=task)
                        watch_worker(lease, result, marker, output_fd)
                    elif seconds_left(marker['deadline']) == 0:
                        result['outcome'] = 'timed-out'
        finally:
            # Closing the listener also fences a launch still queued to
            # connect. The connected lease is closed before taking the lock.
            listener.close()
            service = SERVICE_WORKLOADS.get(marker.get('mode'))
            if marker.get('mode') == CODEX_MODE and result['outcome'] in {'timed-out', 'probe-failed'}:
                try:
                    raw = os.pread(output_fd, 4096, 0)
                    detail = re.search(
                        rb'^Paperclip codex fixture failure: ([a-z-]+ [A-Za-z_]+ exits'
                        rb'(?: (?:-?[0-9]+|pending)){3})$',
                        raw, re.M)
                    if detail:
                        print(f'DevStack PC-01 codex diagnostic: run {uuid(api.run)} session {sid} '
                              + detail[1].decode('ascii'), file=sys.stderr, flush=True)
                except OSError:
                    pass
            if service is not None and result['outcome'] in {'timed-out', 'probe-failed'}:
                try:
                    # Inspect only the fixed launcher diagnostic. Diagnostic
                    # I/O must never prevent exact settlement below.
                    raw = os.pread(output_fd, 4096, 0)
                    prefix = f'Paperclip {service} launch failed: '.encode('ascii')
                    detail = re.search(rb'^' + prefix + rb'([A-Za-z0-9_]+ [A-Za-z0-9_.-]+:[0-9]+)$', raw, re.M)
                    phase = 'after-attach' if attached else 'before-attach'
                    reason = detail[1].decode('ascii') if detail else 'no-launch-diagnostic'
                    if service == 'private_mail' and detail is None:
                        failure = re.search(rb'^Paperclip private_mail worker failed: '
                                            rb'([A-Za-z0-9_]+ [A-Za-z0-9_.-]+:[0-9]+'
                                            rb'(?: errno=[0-9-]+)?(?: mailpit=[a-z-]+)?)$', raw, re.M)
                        if failure is not None:
                            reason = failure[1].decode('ascii')
                        elif raw.startswith(b'bwrap:'):
                            reason = 'bubblewrap-rejected'
                        elif raw.startswith(b'Traceback '):
                            reason = 'before-ready-traceback'
                    print(f'DevStack PC-01 {service} diagnostic: run {api.run} session {sid} {phase} {reason}',
                          file=sys.stderr, flush=True)
                except OSError:
                    pass
            try:
                ended = sessions.stop_paperclip_run(sid, api.run, output_fd, expected_marker=marker,
                                                    outcome=result['outcome'], proof=result.get('operation'))
                if ended.get('settlement') != 'confirmed':
                    raise Refused('Paperclip worker cleanup is unconfirmed')
                if ended['outcome'] == 'passed':
                    result['operation'] = ended['operation']
                    if task is not None:
                        result['task_sha256'] = hashlib.sha256(task).hexdigest()
                else:
                    result.pop('operation', None)
                result['outcome'] = ended['outcome']
            finally:
                try:
                    # The worker may finish its diagnostic during the drain.
                    # Read the pinned file even if settlement unlinked it.
                    if marker.get('mode') == CODEX_SUBSCRIPTION and result['outcome'] != 'passed':
                        report_subscription_failure(output_fd)
                finally:
                    os.close(output_fd)
    return result


def serve(conn, expected_uid, *, qwen=False):
    if expected_uid == 0 or peer_uid(conn) != expected_uid:
        raise Refused('Unexpected local Paperclip peer')
    conn.settimeout(5)
    limit = time.monotonic() + 5
    line = bytearray()
    while b'\n' not in line and len(line) <= MAX_REQUEST:
        remaining = limit - time.monotonic()
        if remaining <= 0:
            raise Refused('Local request expired')
        conn.settimeout(remaining)
        data = conn.recv(4096)
        if not data:
            raise Refused('Incomplete local request')
        line.extend(data)
    if not line.endswith(b'\n') or line.count(b'\n') != 1 or len(line) > MAX_REQUEST:
        raise Refused('Invalid local request')
    from paperclip_maintenance import require_open

    request = json_object(line)
    admission_revision = require_open()
    if qwen:
        from paperclip_qwen import serve_run
        return serve_run(conn, request, admission_revision)
    api = PaperclipAPI(load_policy(), request)
    binding = api.active_context()
    receipt = run_probe(conn, api, binding, admission_revision)
    if not peer_gone(conn):
        receipt['comment_id'] = api.report(binding, receipt, lambda: peer_gone(conn))
        conn.sendall(json.dumps(receipt, ensure_ascii=True).encode('ascii') + b'\n')


def wrapper(environ, *, qwen=False, model_key=None):
    request = {field: environ.get(variable) for field, variable in (
        ('company_id', 'PAPERCLIP_COMPANY_ID'), ('agent_id', 'PAPERCLIP_AGENT_ID'),
        ('run_id', 'PAPERCLIP_RUN_ID'), ('token', 'PAPERCLIP_API_KEY'))}
    if not all(isinstance(value, str) and 0 < len(value) <= 4096 for value in request.values()):
        raise Refused('Missing Paperclip Process environment')
    if model_key is not None:
        request['model_key'] = model_key
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(930 if qwen else WRAPPER_SECONDS)
        conn.connect(SOCKET)
        if peer_uid(conn) != 0:
            raise Refused('Unexpected DevStack socket owner')
        conn.sendall(json.dumps(request).encode('ascii') + b'\n')
        with conn.makefile('rb') as stream:
            result = json_object(stream.readline(1024))
    outcome = result.get('outcome')
    if qwen:
        if outcome == 'passed':
            uuid(result.get('comment_id'))
            print('DevStack llama.cpp · wynik przekazano do zadania', flush=True)
            return 0
        print('DevStack llama.cpp · ' + ('model niedostępny lub zajęty' if outcome == 'unavailable'
                                  else 'wykonanie przerwane lub niepotwierdzone'), file=sys.stderr, flush=True)
        return 1
    if outcome not in OUTCOMES:
        raise Refused('No confirmed synthetic receipt')
    uuid(result.get('comment_id'))
    print('DevStack synthetic PC-01:', outcome, flush=True)
    return 0 if outcome == 'passed' else 1


def main():
    try:
        if sys.argv[1:] in (['serve'], ['serve-qwen']) and os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site:
            import pwd

            sys.path.append(str(Path(__file__).absolute().parent))
            sys.dont_write_bytecode = True
            sys.pycache_prefix = '/dev/null'
            import project_executor_sessions as sessions

            sessions.check_installation()
            with socket.socket(fileno=os.dup(0)) as conn:
                if sys.argv[1:] == ['serve-qwen']:
                    serve(conn, pwd.getpwnam('paperclip-sdk-check').pw_uid, qwen=True)
                else:
                    serve(conn, pwd.getpwnam(ACCOUNT).pw_uid)
            return 0
        if len(sys.argv) == 3 and sys.argv[1] == 'qwen' and SCOPE.fullmatch(sys.argv[2]) and os.geteuid() != 0:
            return wrapper(os.environ, qwen=True, model_key=sys.argv[2])
        if sys.argv[1:] == ['qwen'] and os.geteuid() != 0:
            return wrapper(os.environ, qwen=True)
        if not sys.argv[1:] and os.geteuid() != 0:
            return wrapper(os.environ)
    except Exception:
        pass
    if sys.argv[1:2] in (['qwen'], ['serve-qwen']):
        print('DevStack llama.cpp · nie potwierdzono sesji lub dostępu do modelu', file=sys.stderr, flush=True)
        return 1
    # Neither Paperclip nor the service journal should receive endpoint
    # details, tokens, project file contents, or response/exception bodies.
    print('DevStack synthetic PC-01: refused or unconfirmed', file=sys.stderr, flush=True)
    return 1


if __name__ == '__main__':
    sys.exit(main())
