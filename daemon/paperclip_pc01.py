#!/usr/bin/env python3
"""Local, model-free Paperclip Process integration for the disposable PC-01 pilot."""
import base64
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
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
QWEN_AGENT = 'paperclip-qwen-pilot'
GRANT_AGENTS = {AGENT, QWEN_AGENT}
SOCKET = '/run/devstack-paperclip.sock'
CONFIG = Path('/etc/devstack/paperclip-pc01.json')
QWEN_CONFIG = CONFIG.with_name('paperclip-qwen-pilot.json')
PROBE = CONFIG.with_name('paperclip-pc01-probe.py')
PROBE_SHA256 = 'd0ca1438abcaa1249ce5d94ce05a83d82b6e603510737e84b00a10753315ee97'
PAPERCLIP_SHA = '1ffe1fecb0d2dab06987d89069fe502842f75d9b'
COMMAND = '/usr/bin/python3'
ARGS = ['-I', '-S', '/opt/devstack/daemon/paperclip_pc01.py']
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
TOKEN = re.compile(r'([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]{43}')
CHECKOUTS = {'executor-accept-paperclip-a', 'executor-accept-paperclip-b'}
WORKER_SECONDS = 25
REGISTRY_WAIT_SECONDS = 2
MAX_REQUEST = 8192
MAX_API_BODY = 512 * 1024
MAX_RUNS = 1024
LEDGER_SCRATCH = '.settlement.tmp'
OUTCOMES = {'passed', 'denied', 'stopped', 'revoked', 'timed-out', 'probe-failed'}
OPERATIONS = {'late write verified', 'write denied (EROFS)', 'create, edit and delete verified'}
QWEN_PATH = 'qwen-fixture-note.txt'
QWEN_EDIT = 'The synthetic Qwen edit was applied.\n'
QWEN_CREATE_PATH = 'qwen-fixture-output.txt'
QWEN_CREATE = 'The synthetic Qwen output was created.\n'
QWEN_TOOLS = {'project_read', 'project_write'}
QWEN_OPERATIONS = QWEN_TOOLS | {'project_create'}
MODE_AGENTS = {'probe': AGENT, 'late-write': AGENT, 'qwen': QWEN_AGENT}


class Refused(ValueError):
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


def load_policy(path=None, *, qwen=False):
    policy = json_object(protected_bytes(path if path is not None else CONFIG, 4096))
    fields = {'api_port', 'api_cert_sha256', 'company_id', 'agent_id', 'projects'}
    fields.add('fixture_port' if qwen else 'late_write_issue_ids')
    late = policy.get('late_write_issue_ids', [])
    if (set(policy) != fields
            or type(policy['api_port']) is not int or not 1024 <= policy['api_port'] <= 65535
            or not isinstance(policy['api_cert_sha256'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', policy['api_cert_sha256'])
            or not isinstance(policy['projects'], dict) or not 1 <= len(policy['projects']) <= 2
            or not isinstance(late, list) or len(late) > 16
            or qwen and (type(policy['fixture_port']) is not int or not 1024 <= policy['fixture_port'] <= 65535
                         or policy['fixture_port'] == policy['api_port'])):
        raise Refused('Invalid Paperclip pilot configuration')
    from project_executor import identifier

    for remote, local in policy['projects'].items():
        uuid(remote)
        identifier(local)
    if len(set(policy['projects'].values())) != len(policy['projects']):
        raise Refused('Ambiguous mapped checkout')
    for value in [policy['company_id'], policy['agent_id'], *late]:
        uuid(value)
    return policy


def request_policy(request):
    identity = (request.get('company_id'), request.get('agent_id'))
    try:
        process = load_policy()
        if identity == (process['company_id'], process['agent_id']):
            return process
    except FileNotFoundError:
        pass
    qwen = load_policy(QWEN_CONFIG, qwen=True)
    if identity == (qwen['company_id'], qwen['agent_id']):
        return qwen
    raise Refused('No registered Paperclip workload')


def token_shape(request, policy):
    if set(request) != {'company_id', 'agent_id', 'run_id', 'token'}:
        raise Refused('Invalid Paperclip request')
    company, agent, run = (uuid(request[key]) for key in ('company_id', 'agent_id', 'run_id'))
    token = request['token']
    match = TOKEN.fullmatch(token) if isinstance(token, str) and len(token) <= 4096 else None
    if not match or (company, agent) != (policy['company_id'], policy['agent_id']):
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
    def __init__(self, policy, request):
        self.policy = policy
        self.company, self.agent, self.run = token_shape(request, policy)
        self.headers = {'Authorization': 'Bearer ' + request['token'], 'X-Paperclip-Run-Id': self.run,
                        'Accept': 'application/json'}

    def call(self, path, payload=None, *, deadline=None):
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
            conn.request('GET' if body is None else 'POST', '/api/' + path, body, headers)
            with conn.getresponse() as response:
                if (response.status != (200 if payload is None else 201)
                        or response.headers.get_content_type() != 'application/json'):
                    raise Refused('Paperclip API refused the request')
                data = response.read(MAX_API_BODY + 1)
                if len(data) > MAX_API_BODY:
                    raise Refused('Oversized Paperclip API response')
                if deadline is not None:
                    admission_time_left(deadline)
                return json_object(data)

    def active_context(self, *, deadline=None):
        health = self.call('health', deadline=deadline)
        if tuple(health.get(k) for k in ('status', 'commit', 'deploymentMode', 'deploymentExposure')) != (
                'ok', PAPERCLIP_SHA, 'authenticated', 'private'):
            raise Refused('Expected the pinned private Paperclip instance')
        agent = self.call('agents/me', deadline=deadline)
        command = agent.get('adapterConfig')
        args = [*ARGS, 'qwen'] if 'fixture_port' in self.policy else ARGS
        if ((agent.get('id'), agent.get('companyId'), agent.get('adapterType')) != (self.agent, self.company, 'process')
                or not isinstance(command, dict) or command.get('command') != COMMAND or command.get('args') != args):
            raise Refused('Unexpected Process configuration')
        run = self.call('heartbeat-runs/' + self.run, deadline=deadline)
        if (tuple(run.get(k) for k in ('id', 'agentId', 'companyId', 'status', 'scopeKind', 'runtimeMode'))
                != (self.run, self.agent, self.company, 'running', 'issue', 'legacy')):
            raise Refused('No active task-bound Process run')
        started = datetime.fromisoformat(run['startedAt'])
        if started.tzinfo is None or not -2 <= time.time() - started.timestamp() <= 120:
            raise Refused('Paperclip run is too old')
        issue_id = uuid(run.get('issueId'))
        snapshot = run.get('contextSnapshot')
        if (not isinstance(snapshot, dict) or snapshot.get('issueId') != issue_id
                or snapshot.get('taskId', issue_id) != issue_id):
            raise Refused('Inconsistent Paperclip run task')
        project_id = uuid(snapshot.get('projectId'))
        issue = self.call('issues/' + issue_id + '?view=core', deadline=deadline)
        if ((issue.get('id'), issue.get('companyId'), issue.get('projectId'),
             issue.get('assigneeAgentId'), issue.get('executionRunId'))
                != (issue_id, self.company, project_id, self.agent, self.run)
                or issue.get('checkoutRunId') not in (None, self.run)
                or issue.get('conversationAgentId') is not None):
            raise Refused('Paperclip issue no longer belongs to the active run')
        return issue_id, project_id

    def report(self, binding, receipt, disconnected):
        if self.active_context() != binding:
            raise Refused('Paperclip task changed before reporting')
        issue_id, _ = binding
        qwen = 'fixture_port' in self.policy
        label = 'Qwen' if qwen else 'PC-01'
        text = f"DevStack synthetic {label} | {receipt['outcome']} | run {self.run}"
        if 'session_id' in receipt:
            text += (f" | session {receipt['session_id']} | generation {receipt['generation']}"
                     f" | {receipt['profile']} | {receipt['mode']}")
        if receipt['outcome'] == 'passed':
            text += (' | ' if qwen else ' | A marker verified | ') + receipt['operation']
        if disconnected():
            raise Refused('Paperclip wrapper disconnected')
        # Paperclip only honors clientRequestId for board-authored comments.
        # The protected claim therefore gates a single POST, with no retry.
        saved = self.call('issues/' + issue_id + '/comments', {'body': text})
        if (saved.get('issueId'), saved.get('authorAgentId'), saved.get('createdByRunId'), saved.get('body')) != (
                issue_id, self.agent, self.run, text):
            raise Refused('Paperclip result delivery is unconfirmed')
        return uuid(saved.get('id'))


WORKER = r"""
import os, runpy, signal, sys, threading, time
from pathlib import Path

mode, access, projects, deadline, *fixture = sys.argv[1:]
deadline = int(deadline)
left = deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
if left <= 0:
    sys.exit(124)
signal.signal(signal.SIGALRM, signal.SIG_DFL)
signal.setitimer(signal.ITIMER_REAL, left / 1_000_000_000)
command = os.read(0, 1)
if command not in ((b'R', b'W', b'C') if mode == 'qwen' else (b'+',)):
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
if mode == 'qwen':
    import json
    path, content, create_path, create_content = fixture
    tool = 'project_read' if command == b'R' else 'project_write'
    args = {'path': path} if command == b'R' else {'path': path, 'content': content}
    tools = runpy.run_path('/run/devstack-proof.py')
    try:
        if command == b'C':
            if access != 'rw':
                sys.exit(125)
            from contextlib import ExitStack
            tool = 'project_create'
            data = create_content.encode()
            require_window = tools['require_file_window']
            with ExitStack() as handles:
                parent = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                handles.callback(os.close, parent)
                require_window(deadline)
                try:
                    fd = os.open('.', os.O_WRONLY | os.O_TMPFILE, 0o600, dir_fd=parent)
                    handles.callback(os.close, fd)
                    require_window(deadline)
                    if os.write(fd, data) != len(data):
                        sys.exit(125)
                    os.fchmod(fd, 0o600)
                    owner = os.fstat(fd)
                    if (owner.st_uid, owner.st_gid) != (os.getuid(), os.getgid()):
                        sys.exit(125)
                    require_window(deadline)
                    os.link(f'/proc/self/fd/{fd}', create_path, dst_dir_fd=parent, follow_symlinks=True)
                except TimeoutError:
                    raise
                except OSError:
                    # EEXIST, unsupported filesystems, and all other link failures
                    # leave the checkout alone. Closing the unnamed inode drops it.
                    sys.exit(125)
        else:
            tools['validate'](tool, args, 'read-only' if access == 'ro' else 'developer')
            tools['file_action'](tool, args, deadline=deadline)
    except TimeoutError:
        sys.exit(124)
    print(json.dumps({'operation': tool}), flush=True)
else:
    sys.argv = ['/run/devstack-proof.py'] + (['late-write'] if mode == 'late-write' else [])
    runpy.run_path(sys.argv[0], run_name='__main__')
completed = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
if completed >= deadline:
    sys.exit(124)
print('complete', completed, flush=True)
"""


def require_worker_window(invocation):
    if time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= invocation['deadline']:
        raise Refused('Paperclip worker deadline elapsed')


def connect_worker_lease(record, *, watch_exit=False):
    # The session record is root-private. Hand the sandbox only the read
    # side of an exact launch lease as stdin, with no token or control API.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.connect(str(record / 'paperclip-lease.sock'))
        if peer_uid(peer) != 0:
            raise Refused('Unexpected Paperclip lease owner')
        if not watch_exit:
            peer.shutdown(socket.SHUT_WR)
        os.dup2(peer.fileno(), 0)


def worker_argv(pinned, binding, readonly, invocation):
    from project_executor import sandbox_argv, socket_filter
    from project_workspace import file_data

    require_worker_window(invocation)
    path = Path(binding['path'])
    mode = invocation['mode']
    if (path.name not in CHECKOUTS or mode == 'late-write' and readonly
            or binding.get('services', []) != [] or binding['request']['agent_id'] != MODE_AGENTS[mode]):
        raise Refused('Invalid synthetic checkout or service selection')
    fixture = []
    if mode == 'qwen':
        from project_isolation_preflight import protected_control, protected_parents

        tools = Path(__file__).with_name('ai_project_tools.py')
        protected_parents(tools)
        protected_control(tools, directory=False)
        source = file_data(tools.read_text(), pinned)
        fixture = [QWEN_PATH, QWEN_EDIT, QWEN_CREATE_PATH, QWEN_CREATE]
    else:
        probe = protected_bytes(PROBE, 16384)
        if hashlib.sha256(probe).hexdigest() != PROBE_SHA256:
            raise Refused('Unexpected synthetic probe bytes')
        source = file_data(probe.decode('ascii'), pinned)
    pinned.fds.append(socket_filter())
    return sandbox_argv(pinned.fds[0], None, source, pinned.fds[-1], {
        'profile': 'read' if readonly else 'write-cli',
        'argv': [COMMAND, '-I', '-S', '-c', WORKER, mode,
                 'ro' if readonly else 'rw', str(path.parent), str(invocation['deadline']), *fixture],
    })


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
    if mode == 'qwen':
        if result == {'operation': 'project_read'}:
            return 'project_read'
        if profile == 'developer' and result in ({'operation': 'project_write'}, {'operation': 'project_create'}):
            return result['operation']
        return None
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


def claim_run(run_id, *, deadline=None, denied=False):
    from project_executor_sessions import private_directory, sync_directory

    path = ledger_path(run_id)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    private_directory(path.parent)
    if sum(1 for entry in path.parent.iterdir() if entry.name != LEDGER_SCRATCH) >= MAX_RUNS:
        raise Refused('Paperclip pilot replay ledger is full')
    if deadline is not None:
        admission_time_left(deadline)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise Refused('Paperclip run was already claimed') from None
    if denied:
        # The exclusive entry fences all future deliveries even if writing
        # the decision fails. A denial is reportable only after the syncs.
        with os.fdopen(fd, 'wb') as saved:
            saved.write(json.dumps({'schema': 1, 'run_id': run_id, 'outcome': 'denied'}).encode('ascii'))
            saved.flush()
            os.fsync(saved.fileno())
    else:
        os.close(fd)
    sync_directory(path.parent)
    sync_directory(path.parent.parent)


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
    qwen = receipt.get('agent_id') == QWEN_AGENT
    fields = {'schema', 'session_id', 'project_id', 'agent_id', 'profile', 'generation', 'state', 'reason',
              'run_id', 'settlement', 'outcome'}
    if outcome == 'passed':
        fields.add('operation')
    if (receipt.get('session_id') != sid or receipt.get('run_id') != run_id
            or set(receipt) != fields or type(receipt['schema']) is not int or receipt['schema'] != 1
            or not isinstance(receipt['agent_id'], str) or receipt['agent_id'] not in GRANT_AGENTS
            or receipt['profile'] not in ('read-only', 'developer')
            or receipt['settlement'] not in ('prepared', 'confirmed')
            or not isinstance(outcome, str) or outcome not in OUTCOMES or outcome == 'denied' and not qwen
            or state not in ('authorized', 'finished', 'failed')
            or (reason is not None if state == 'authorized' else not isinstance(reason, str) or reason not in REASONS)
            or outcome == 'passed' and (not isinstance(receipt['operation'], str)
                                       or receipt['operation'] not in (QWEN_OPERATIONS if qwen else OPERATIONS)
                                       or receipt['operation'] == 'project_write' and receipt['profile'] != 'developer')):
        raise Refused('Unexpected Paperclip settlement evidence')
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
        allowed = QWEN_OPERATIONS if ending['agent_id'] == QWEN_AGENT else OPERATIONS
        if proof not in allowed or proof == 'project_write' and ending['profile'] != 'developer':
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
def admission_locks(conn, api, binding):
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
                yield deadline
                return
        # Reconciliation may briefly hold the registry lock. Drop the
        # maintenance lock while waiting and refresh authority outside both.
        if peer_gone(conn, min(admission_time_left(deadline), 0.25)):
            raise Refused('Paperclip wrapper disconnected')
        admission_time_left(deadline)
        if api.active_context(deadline=deadline) != binding:
            raise Refused('Paperclip task changed while waiting for admission')


def reserve_probe(conn, api, binding, listener):
    import project_executor_sessions as sessions

    issue_id, paperclip_project = binding
    project = api.policy['projects'].get(paperclip_project)
    qwen = 'fixture_port' in api.policy
    agent = QWEN_AGENT if qwen else AGENT
    mode = 'qwen' if qwen else 'late-write' if issue_id in api.policy['late_write_issue_ids'] else 'probe'
    with admission_locks(conn, api, binding) as deadline:
        if not qwen:
            claim_run(api.run, deadline=deadline)
        session = None
        if project is not None:
            journal = sessions.Journal()
            session = sessions.authorized_agent_session(journal, project_id=project, agent_id=agent)
        if session is not None:
            grant = session.request()
            checkout = session.entry['binding']
            if (Path(checkout['path']).name not in CHECKOUTS
                    or grant['profile'] == 'developer' and checkout.get('services') != []
                    or mode == 'late-write' and grant['profile'] != 'developer'):
                session = None
        if qwen:
            if session is not None and sessions.paperclip_run(session) is not None:
                raise Refused('Paperclip grant still has an active invocation')
            claim_run(api.run, deadline=deadline, denied=session is None)
        if session is None:
            return {'outcome': 'denied'}, None
        marker = {'run_id': api.run, 'mode': mode,
                  'deadline': time.clock_gettime_ns(time.CLOCK_BOOTTIME) + WORKER_SECONDS * 1_000_000_000}
        sid, profile = grant['session_id'], grant['profile']
        started = sessions.dispatch(journal, sid, project, grant['generation'], agent, profile,
                                    listener=listener, paperclip=marker)
        if started['state'] != 'starting':
            if started['state'] not in sessions.TERMINAL:
                raise Refused('Paperclip worker cleanup is unconfirmed')
            return {'outcome': 'probe-failed'}, None
        try:
            output_fd = sessions.private_file(session.output, 65536)
        except sessions.ERRORS:
            sessions.settle_paperclip(journal, sessions.lookup(journal, sid), api.run, outcome='probe-failed')
            raise
    return ({'outcome': 'stopped', 'session_id': sid, 'generation': grant['generation'],
             'profile': profile, 'mode': mode}, (marker, output_fd))


def release_qwen(conn, api, binding, lease, result, marker):
    """Release a fixed fixture opcode only for the exact current grant."""
    from llama_cpp_transport import LocalTransport, TransportError
    from paperclip_qwen import QwenBinding, propose
    import project_executor_sessions as sessions

    project = api.policy['projects'][binding[1]]
    expected = QwenBinding(api.run, project, QWEN_AGENT, result['session_id'],
                           result['generation'], result['profile'], ())
    permit_path = sessions.permit_path(project, QWEN_AGENT)
    expected_request = {'schema': 1, 'session_id': expected.session_id, 'project_id': project,
                        'generation': expected.generation, 'agent_id': QWEN_AGENT, 'profile': expected.profile}

    def live(candidate):
        if (candidate != expected or lease.reason is not None or seconds_left(marker['deadline']) == 0
                or peer_gone(lease.worker) or peer_gone(conn)):
            return False
        try:
            permit = sessions.read_permit(permit_path)
        except sessions.ERRORS:
            return False
        return permit is not None and permit['request'] == expected_request

    if not live(expected):
        return False
    remaining = seconds_left(marker['deadline'])
    if remaining == 0:
        result['outcome'] = 'timed-out'
        return False
    transport = LocalTransport('127.0.0.1', api.policy['fixture_port'], deadline=remaining)
    try:
        batch = propose(transport, binding=expected, model='fixture-text-model',
                        prompt='Use a single tool on the disposable Qwen marker.', is_current=live,
                        allowed_tools=QWEN_TOOLS)
    except TransportError:
        result['outcome'] = lease.reason or ('timed-out' if seconds_left(marker['deadline']) == 0 else 'probe-failed')
        return False
    except ValueError:
        result['outcome'] = 'denied'
        return False
    if batch == [('project_read', {'path': QWEN_PATH})]:
        opcode = b'R'
    elif expected.profile == 'developer' and batch == [('project_write', {'path': QWEN_PATH, 'content': QWEN_EDIT})]:
        opcode = b'W'
    elif expected.profile == 'developer' and batch == [
            ('project_write', {'path': QWEN_CREATE_PATH, 'content': QWEN_CREATE})]:
        opcode = b'C'
    else:
        result['outcome'] = 'denied'
        return False

    with admission_locks(conn, api, binding) as deadline:
        current = sessions.lookup(sessions.Journal(), expected.session_id)
        if (current.entry['state'] not in {'starting', 'running'} or current.request() != expected_request
                or sessions.paperclip_run(current) != marker or not sessions.permitted(current) or not live(expected)):
            return False
        if api.active_context(deadline=min(deadline, time.monotonic() + seconds_left(marker['deadline']))) != binding:
            raise Refused('Paperclip task changed before Qwen operation')
        current_permit = live(expected)
        if seconds_left(marker['deadline']) == 0:
            result['outcome'] = 'timed-out'
            return False
        if not current_permit:
            return False
        admission_time_left(deadline)
        lease.worker.sendall(opcode)
    return True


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


def run_probe(conn, api, binding):
    import project_executor_sessions as sessions

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        result, reserved = reserve_probe(conn, api, binding, listener)
        if reserved is None:
            return result
        marker, output_fd = reserved
        sid = result['session_id']
        try:
            ready, _, _ = select.select([conn, listener], [], [], seconds_left(marker['deadline']))
            if not ready:
                result['outcome'] = 'timed-out'
            elif conn not in ready:
                worker, _ = listener.accept()
                with worker, WorkerLease(conn, worker, marker['deadline']) as lease:
                    if peer_uid(worker) != 0:
                        raise Refused('Unexpected local Paperclip worker')
                    # The sandbox cannot touch project data until this second
                    # proof of current issue ownership, after actual launch.
                    if api.active_context() != binding:
                        raise Refused('Paperclip task changed before worker release')
                    if marker['mode'] == 'qwen':
                        if release_qwen(conn, api, binding, lease, result, marker):
                            watch_worker(lease, result, marker, output_fd)
                    elif lease.reason is None and not peer_gone(conn) and seconds_left(marker['deadline']) > 0:
                        worker.sendall(b'+')
                        watch_worker(lease, result, marker, output_fd)
                    elif seconds_left(marker['deadline']) == 0:
                        result['outcome'] = 'timed-out'
        finally:
            # Closing the listener also fences a launch still queued to
            # connect. The connected lease is closed before taking the lock.
            listener.close()
            try:
                ended = sessions.stop_paperclip_run(sid, api.run, output_fd, expected_marker=marker,
                                                    outcome=result['outcome'], proof=result.get('operation'))
                if ended.get('settlement') != 'confirmed':
                    raise Refused('Paperclip worker cleanup is unconfirmed')
                if ended['outcome'] == 'passed':
                    result['operation'] = ended['operation']
                else:
                    result.pop('operation', None)
                result['outcome'] = ended['outcome']
            finally:
                os.close(output_fd)
    return result


def serve(conn, expected_uid):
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
    request = json_object(line)
    api = PaperclipAPI(request_policy(request), request)
    binding = api.active_context()
    receipt = run_probe(conn, api, binding)
    if not peer_gone(conn):
        receipt['comment_id'] = api.report(binding, receipt, lambda: peer_gone(conn))
        conn.sendall(json.dumps(receipt, ensure_ascii=True).encode('ascii') + b'\n')


def wrapper(environ):
    request = {field: environ.get(variable) for field, variable in (
        ('company_id', 'PAPERCLIP_COMPANY_ID'), ('agent_id', 'PAPERCLIP_AGENT_ID'),
        ('run_id', 'PAPERCLIP_RUN_ID'), ('token', 'PAPERCLIP_API_KEY'))}
    if not all(isinstance(value, str) and 0 < len(value) <= 4096 for value in request.values()):
        raise Refused('Missing Paperclip Process environment')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(65)
        conn.connect(SOCKET)
        if peer_uid(conn) != 0:
            raise Refused('Unexpected DevStack socket owner')
        conn.sendall(json.dumps(request).encode('ascii') + b'\n')
        with conn.makefile('rb') as stream:
            result = json_object(stream.readline(1024))
    outcome = result.get('outcome')
    if outcome not in OUTCOMES:
        raise Refused('No confirmed synthetic receipt')
    uuid(result.get('comment_id'))
    print('DevStack synthetic PC-01:', outcome, flush=True)
    return 0 if outcome == 'passed' else 1


def main():
    try:
        if sys.argv[1:] == ['serve'] and os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site:
            import pwd

            sys.path.append(str(Path(__file__).absolute().parent))
            sys.dont_write_bytecode = True
            sys.pycache_prefix = '/dev/null'
            import project_executor_sessions as sessions

            sessions.check_installation()
            with socket.socket(fileno=os.dup(0)) as conn:
                serve(conn, pwd.getpwnam(ACCOUNT).pw_uid)
            return 0
        if sys.argv[1:] in ([], ['qwen']) and os.geteuid() != 0:
            return wrapper(os.environ)
    except Exception:
        pass
    # Neither Paperclip nor the service journal should receive endpoint
    # details, tokens, project file contents, or response/exception bodies.
    print('DevStack synthetic PC-01: refused or unconfirmed', file=sys.stderr, flush=True)
    return 1


if __name__ == '__main__':
    sys.exit(main())
