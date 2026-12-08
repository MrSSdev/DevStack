"""Enrolled stock App Server tasks in the existing PC-01 executor cgroup."""
import base64
from collections import deque
from contextlib import ExitStack, contextmanager, nullcontext
import hashlib
import hmac
import http.server
import json
import os
from pathlib import Path
import pwd
import re
import resource
import runpy
import select
import shlex
import signal
import socket
import socketserver
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time


APP_ACCOUNT = 'devstack-pc01-codex'
CODEX = Path('/opt/devstack-pc01-codex/codex')
CODEX_DIGEST = '880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971'
TLS_FIXTURE = CODEX.with_name('tls-fixture')
TLS_RELAY = '/usr/lib/systemd/systemd-socket-proxyd'
RELAY_ACCOUNT = 'nobody'
SUBSCRIPTION_HOME = Path('/var/lib/devstack-pc01-codex/home')
SYSTEM_CA = Path('/etc/ssl/certs/ca-certificates.crt')
SYSTEM_RESOLVER = Path('/etc/resolv.conf')
WSL_RESOLVER = Path('/mnt/wsl/resolv.conf')
RESOLVER_BYTES = 16 * 1024
SUBSCRIPTION_OUTPUT = b'before\n'
SUBSCRIPTION_MODEL = 'gpt-6.1-terra'
SUBSCRIPTION_COMMAND = '/usr/bin/cat /workspace/pc01-codex.txt'
SUBSCRIPTION_ARGV = ['/usr/bin/bash', '-c', SUBSCRIPTION_COMMAND]
# Both stock processes share the session's 64-task cgroup. Tokio defaults to
# the visible CPU count, even when systemd limits the unit's CPU bandwidth.
SUBSCRIPTION_TOKIO_THREADS = '2'
SUBSCRIPTION_FAILURE_LINE = re.compile(
    rb'^Paperclip subscription failure: ((?:task-release|home-validation|app-config|exec-start|'
    rb'resolver|app-start|initialize|account-read|included-usage|account-recheck|thread-start|'
    rb'turn-start|turn-complete|turn-status|stdout-proof|child-exit) '
    rb'turn=(?:not-started|send-started|acknowledged) app=(?:not-started|pending|-?[0-9]{1,3}) '
    rb'exec=(?:not-started|pending|-?[0-9]{1,3})'
    rb'(?: thread_start=(?:not-sent|rpc-rejected|lease-expired|transport|unexpected-callback|'
    rb'unexpected-response|model-mismatch|acknowledged) thread_budget_ms=([0-9]{1,6}))?)$', re.M)
BUSINESS_PRO_LITE = 'self_serve_business_prolite'
TLS_PORT = 43143
ROUTED_HELPER = CODEX.with_name('routed-fixture.py')
ROUTED_ORIGIN = '198.18.10.2'
EXEC_CODEX = '/opt/pc01-codex'
APP_FILE_BYTES = 4 * 1024 * 1024
APP_STATE_BYTES = 16 * 1024 * 1024
APP_HOME = '/state/home'
APP_AUTH = '/state/auth'
APP_RELAY = '/opt/pc01-codex-relay.py'
PRIVATE_ROOT = Path('/run/devstack-pc01-codex-private-ci')
PRIVATE_BYTES = 8 * 1024 * 1024
PRIVATE_CANARY = 'private-state.canary'
CANARY_PREFIX = b'devstack-pc01 private state generation '
ENVIRONMENT = [{'environmentId': 'fixture', 'cwd': '/workspace'}]
TASK_BYTES = 8192
TASK_PREFIX = 'Assigned Paperclip task\n'
APP_OUTPUT = b'pc01 application output row\n' * 4096 + b'pc01-codex-application-pass\n'
# Codex 0.170.0's own serialized Exec Server stdio message ceiling.
STOCK_STDIO_MESSAGE_BYTES = 64 * 1024 * 1024
STEPS = (
    ('read', 'cat pc01-codex.txt', 'before'),
    ('edit', "printf '%s\\n' after > pc01-codex.txt && cat pc01-codex.txt", 'after'),
    ('test', '/usr/bin/php8.5 pc01-codex-test.php', 'pc01-codex-application-pass'),
)


def remaining(deadline):
    return max(0, (deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 1_000_000_000)


def require_live_lease(deadline):
    if not remaining(deadline):
        raise ValueError('Exact Paperclip release expired')


def identity(uid, gid):
    return {'user': uid, 'group': gid, 'extra_groups': []}


def task_payload(issue):
    if not isinstance(issue, dict):
        raise ValueError('Invalid assigned Codex fixture task')
    task = {}
    for field, limit in (('title', 256), ('description', 4096)):
        value = issue.get(field)
        if not isinstance(value, str) or not value.strip() or len(value.encode('utf-8')) > limit:
            raise ValueError('Invalid assigned Codex fixture task text')
        task[field] = value
    payload = json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    if len(payload) > TASK_BYTES:
        raise ValueError('Oversized Codex fixture task payload')
    return payload


def read_released_task(deadline):
    payload = bytearray()
    while not payload.endswith(b'\n'):
        ready, _, _ = select.select([0], [], [], remaining(deadline))
        if not ready or not remaining(deadline):
            raise ValueError('Exact Paperclip release expired')
        block = os.read(0, TASK_BYTES + 2 - len(payload))
        if not block:
            raise ValueError('Incomplete Paperclip task release')
        payload.extend(block)
        if len(payload) == TASK_BYTES + 2 and not payload.endswith(b'\n'):
            raise ValueError('Oversized Paperclip task release')
    if not payload.startswith(b'+') or payload.count(b'\n') != 1:
        raise ValueError('Invalid Paperclip task release')
    task = bytes(payload[1:-1])
    if task_payload(json.loads(task)) != task:
        raise ValueError('Invalid released Codex fixture task')
    require_live_lease(deadline)
    return task


def task_result(task):
    return 'PC-01 application test passed for task ' + hashlib.sha256(task).hexdigest()


def subscription_task():
    return task_payload({'title': 'Read-only PC-01 subscription pilot',
                         'description': f'Call exec_command once with cmd {SUBSCRIPTION_COMMAND}, '
                                        'workdir /workspace, shell /usr/bin/bash and login false. '
                                        'Use a non-interactive process without a PTY. '
                                        'Report only that text. Do not change files or read other data.'})


def prepare(resources, work, view_fd, mapping, deadline, *, subscription_account=None, business_workspace=None):
    from project_executor import sandbox_argv, socket_filter
    from project_isolation_preflight import protected_control, protected_parents

    require_live_lease(deadline)
    protected_parents(CODEX)
    protected_control(CODEX, directory=False)
    with CODEX.open('rb') as binary:
        if hashlib.file_digest(binary, 'sha256').hexdigest() != CODEX_DIGEST:
            raise ValueError('The stock Codex fixture binary is unverified')
    account = pwd.getpwnam(APP_ACCOUNT)
    if not account.pw_uid or not account.pw_gid or account.pw_uid in (mapping.runtime_uid, mapping.developer[0]) \
            or account.pw_gid in (mapping.runtime_gid, mapping.developer[1]):
        raise ValueError('Expected a separate Codex fixture identity')
    # Duplicate only the already-pinned mount selected by the existing
    # checkout validator. The root traversal descriptor stays in its context.
    checkout = os.dup(view_fd)
    resources.callback(os.close, checkout)
    seccomp = socket_filter()
    resources.callback(os.close, seccomp)
    executor = [EXEC_CODEX, 'exec-server', '--listen', 'stdio']
    if subscription_account is not None:
        executor[:0] = ['/usr/bin/env', f'TOKIO_WORKER_THREADS={SUBSCRIPTION_TOKIO_THREADS}']
    command = sandbox_argv(checkout, None, None, seccomp, {
        'profile': 'read' if subscription_account is not None else 'write-cli',
        'argv': executor,
    }, extra_mounts=('--ro-bind', str(CODEX), EXEC_CODEX))
    if subscription_account is not None:
        return lambda: run_subscription(work, mapping, account, command, (checkout, seccomp),
                                        deadline, subscription_account, business_workspace=business_workspace)
    return lambda: run(work, mapping, account, command, (checkout, seccomp), deadline)


def relay_bytes(source, destination, observe=None):
    try:
        while block := os.read(source, 65536):
            pending = memoryview(block)
            while pending:
                pending = pending[os.write(destination, pending):]
            if observe is not None:
                observe(block)
    except BrokenPipeError:
        return False
    finally:
        os.close(destination)
    return True


class FixtureOutput:
    """Passive proof of the stock Exec Server stdout stream in the fixture relay."""

    def __init__(self, proof, expected=APP_OUTPUT):
        self.proof = proof
        self.expected_size = len(expected)
        self.expected_digest = hashlib.sha256(expected).digest()
        self.pending = bytearray()
        self.outputs = {}
        self.exits = {}
        self.matching_closes = {}
        self.finished = False

    def __call__(self, block):
        if self.finished:
            return
        try:
            self.observe(block)
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            # A witness failure leaves the ordinary relay unaffected. The
            # supervisor will refuse a success receipt without the proof.
            self.finished = True
            self.pending.clear()

    def observe(self, block):
        # The relay has already copied this block verbatim. The fixture
        # witnesses notifications without framing, filtering or proxying RPCs.
        self.pending.extend(block)
        while (separator := self.pending.find(b'\n')) >= 0:
            line = bytes(self.pending[:separator])
            del self.pending[:separator + 1]
            if len(line) > STOCK_STDIO_MESSAGE_BYTES:
                raise ValueError('The stock fixture message exceeds its stdio bound')
            self.record(json.loads(line))
        if len(self.pending) > STOCK_STDIO_MESSAGE_BYTES:
            raise ValueError('The stock fixture message exceeds its stdio bound')

    def record(self, message):
        method = message.get('method')
        if method not in ('process/output', 'process/exited', 'process/closed'):
            return
        params = message['params']
        process = params['processId']
        sequence = params['seq']
        if method == 'process/output':
            if params['stream'] != 'stdout':
                return
            digest, size, last = self.outputs.get(process, (None, 0, -1))
            if sequence <= last:
                raise ValueError('The stock fixture stdout arrived out of sequence')
            if digest is None:
                digest = hashlib.sha256()
            chunk = base64.b64decode(params['chunk'], validate=True)
            digest.update(chunk)
            self.outputs[process] = (digest, size + len(chunk), sequence)
            return

        if method == 'process/exited':
            self.exits[process] = (params['exitCode'], sequence)
        else:
            # Stock Exec Server emits close after all output streams finish.
            output = self.outputs.pop(process, None)
            if output is None:
                self.exits.pop(process, None)
                return
            digest, size, last = output
            if sequence <= last or size != self.expected_size or digest.digest() != self.expected_digest:
                self.exits.pop(process, None)
                return
            self.matching_closes[process] = sequence

        # Separate stock tasks send close and exit. Pair their sequence
        # numbers for this process even if the exit notification arrives last.
        closed = self.matching_closes.get(process)
        exited = self.exits.get(process)
        if closed is None or exited is None:
            return
        del self.exits[process], self.matching_closes[process]
        exit_code, exit_sequence = exited
        if exit_code == 0 and exit_sequence < closed:
            self.complete()

    def complete(self):
        os.write(self.proof, b'+')
        self.finished = True


class SubscriptionOutput(FixtureOutput):
    """Admit one fixed read and witness only its acknowledged process."""

    def __init__(self, proof):
        super().__init__(proof, SUBSCRIPTION_OUTPUT)
        self.process = None
        self.request_id = None
        self.receipt = None
        self.acknowledged = False
        self.output_verified = False

    def permit(self, request):
        method = request.get('method')
        if method in ('initialize', 'initialized', 'fs/getMetadata', 'fs/watchMissing', 'environmentConfig/read'):
            return
        params = request['params']
        process = params['processId']
        if method == 'process/start':
            if (self.process is not None or not isinstance(process, str) or not process
                    or type(request.get('id')) not in (str, int)
                    or params.get('argv') != SUBSCRIPTION_ARGV or params.get('cwd') != 'file:///workspace'
                    or params.get('tty') is not False or params.get('pipeStdin') is not False
                    or params.get('arg0') is not None):
                raise ValueError('Unexpected subscription command')
            metadata = params['metadata']
            self.receipt = subscription_receipt(metadata['threadId'], metadata['toolCallId'])
            self.request_id = request['id']
            self.process = process
        elif method not in ('process/read', 'process/terminate') or self.process is None or process != self.process:
            raise ValueError('Unexpected subscription executor request')

    def record(self, message):
        method = message.get('method')
        if 'method' not in message:
            if type(message.get('id')) not in (str, int) or ('result' in message) == ('error' in message):
                raise ValueError('Invalid subscription executor response')
            if self.process is not None and message['id'] == self.request_id:
                if self.acknowledged or message.get('result', {}).get('processId') != self.process:
                    raise ValueError('Subscription command was not acknowledged')
                self.acknowledged = True
        elif not isinstance(method, str) or not method:
            raise ValueError('Invalid subscription executor notification')
        elif method in ('process/output', 'process/exited', 'process/closed'):
            if self.output_verified or self.process is None or message['params']['processId'] != self.process:
                raise ValueError('Unexpected subscription process event')
            super().record(message)

    def complete(self):
        self.output_verified = True

    def finish(self):
        if self.acknowledged and self.output_verified and not self.finished and not self.pending:
            os.write(self.proof, self.receipt)
            return True
        return False


def subscription_receipt(thread, call):
    # Stock uses the same tool call ID in the executor request and the
    # App Server's command item. Keep the IDs inside the private stdio path.
    if not all(isinstance(value, str) and value for value in (thread, call)):
        raise ValueError('Missing subscription command attribution')
    return hashlib.sha256(json.dumps([thread, call]).encode()).digest()


def forward_subscription_requests(writer, witness, clean_eof):
    try:
        os.set_blocking(writer, False)
        with os.fdopen(0, 'rb', closefd=False) as requests:
            while line := requests.readline(STOCK_STDIO_MESSAGE_BYTES + 1):
                if len(line) > STOCK_STDIO_MESSAGE_BYTES or not line.endswith(b'\n'):
                    raise ValueError('Invalid subscription executor frame')
                request = json.loads(line)
                method = request.get('method')
                if method == 'process/start' and len(line) > select.PIPE_BUF:
                    raise ValueError('Subscription start requires an atomic pipe write')
                drain = method in ('process/read', 'process/terminate')
                select.select([], [writer], [])
                if not drain and signal.SIGTERM in signal.sigpending():
                    raise ValueError('Subscription executor is closing')
                witness.permit(request)
                pending = memoryview(line)
                while pending:
                    # Check again at the actual write, after validation or
                    # backpressure. A start fits in one nonblocking write.
                    if not drain and signal.SIGTERM in signal.sigpending():
                        raise ValueError('Subscription executor is closing')
                    pending = pending[os.write(writer, pending):]
                    if pending:
                        select.select([], [writer], [])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return
    finally:
        os.close(writer)
    clean_eof.set()


def relay_subscription(reader, writer, proof):
    # Stock sends SIGTERM before closing stdio. Keep the signal pending in
    # both threads so the request gate can reject new work while draining.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    witness = SubscriptionOutput(proof)
    clean_eof = threading.Event()
    requests = threading.Thread(target=forward_subscription_requests, args=(writer, witness, clean_eof), daemon=True)
    requests.start()
    response_eof = relay_bytes(reader, 1, witness)
    requests.join()
    # Only the terminal result counts. A rejected request in either part of
    # the stream leaves clean_eof unset, even after the expected stdout.
    return response_eof and clean_eof.is_set() and witness.finish()


def relay():
    # App Server invokes the fixed, unprivileged stdio helper with precisely
    # the anonymous pipes allocated by the session owner. No reconnect path.
    mode = sys.argv[4:]
    if len(sys.argv) < 4 or mode not in ([], ['--subscription']):
        raise ValueError('Unexpected Codex stdio relay caller')
    reader, writer, proof = map(int, sys.argv[1:4])
    if min(reader, writer, proof) < 3 or len({reader, writer, proof}) != 3:
        raise ValueError('Unexpected Codex stdio descriptors')
    if mode:
        if not relay_subscription(reader, writer, proof):
            raise SystemExit(1)
    else:
        threading.Thread(target=relay_bytes, args=(0, writer), daemon=True).start()
        relay_bytes(reader, 1, FixtureOutput(proof))


class FixtureModel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.split('?', 1)[0] != '/v1/models':
            self.send_error(404)
            return
        body = b'{"models":[]}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            size = int(self.headers['Content-Length'])
            if self.path != '/v1/responses' or self.headers.get('Authorization') or not 0 < size <= 256000:
                raise ValueError('Unexpected fixture provider request')
            request = json.loads(self.rfile.read(size))
            with self.server.step_lock:
                step = self.server.step
                if self.server.failed or step > len(STEPS):
                    raise ValueError('Unexpected extra fixture turn')
                if step == 0:
                    text, = (span['text'] for item in request['input'] if item.get('role') == 'user'
                             for span in item['content'] if span.get('type') == 'input_text'
                             and span['text'].startswith(TASK_PREFIX))
                    task = text.removeprefix(TASK_PREFIX).encode('utf-8')
                    if task_payload(json.loads(task)) != task:
                        raise ValueError('Expected one bounded assigned task')
                    self.server.result = task_result(task)
                else:
                    name, _, expected = STEPS[step - 1]
                    result = next(item['output'] for item in request['input']
                                  if item.get('call_id') == 'pc01-' + name
                                  and item.get('type') == 'function_call_output')
                    if ('Process exited with code 0\n' not in result
                            or name != 'test' and expected not in result
                            or name == 'test' and len(result.encode('utf-8')) >= len(APP_OUTPUT)):
                        raise ValueError('The fixed application operation failed')
                if step < len(STEPS):
                    name, command, _ = STEPS[step]
                    arguments = {'cmd': command, 'workdir': '/workspace'}
                    if name == 'test':
                        # Exercise the stock model view separately from the
                        # full command stream observed on App Server's stdio.
                        arguments['max_output_tokens'] = 256
                    item = {'type': 'function_call', 'name': 'exec_command', 'call_id': 'pc01-' + name,
                            'arguments': json.dumps(arguments)}
                else:
                    item = {'type': 'message', 'role': 'assistant', 'id': 'pc01-final',
                            'content': [{'type': 'output_text', 'text': self.server.result}]}
                self.server.step += 1
            if step == 1:
                # Give the installed test time to use the normal lifecycle
                # commands while both children serve this exact live task.
                self.server.shutdown_delay.wait(5)
            response = {'id': f'pc01-response-{step}'}
            events = (
                {'type': 'response.created', 'response': response},
                {'type': 'response.output_item.done', 'item': item},
                {'type': 'response.completed', 'response': {**response, 'usage': {
                    'input_tokens': 0, 'input_tokens_details': None, 'output_tokens': 0,
                    'output_tokens_details': None, 'total_tokens': 0}}},
            )
            payload = ''.join(f'data: {json.dumps(event)}\n\n' for event in events).encode('ascii')
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (ConnectionError, KeyError, TypeError, ValueError, StopIteration):
            self.server.failed = True
            self.close_connection = True


class FixtureTlsModel(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, listener):
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(TLS_FIXTURE / 'origin.pem', TLS_FIXTURE / 'origin-key.pem')
        super().__init__('', FixtureModel, bind_and_activate=False)
        self.socket.close()
        self.socket = socket.socket(fileno=listener)

    def get_request(self):
        peer, address = self.socket.accept()
        try:
            peer.settimeout(8)
            return self.tls.wrap_socket(peer, server_side=True), address
        except OSError:
            peer.close()
            raise


def model_main(model, announcement):
    with model:
        model.step = 0
        model.failed = False
        model.step_lock = threading.Lock()
        model.shutdown_delay = threading.Event()
        listener = threading.Thread(target=model.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        listener.start()
        print(announcement, flush=True)
        try:
            if os.read(0, 1):
                raise ValueError('Unexpected fixture model control input')
        finally:
            model.shutdown_delay.set()
            model.shutdown()
            listener.join(timeout=1)
        if model.failed or model.step != len(STEPS) + 1:
            raise ValueError('Application test result is unconfirmed')


def subscription_item_event(method):
    return method in ('item/started', 'item/completed') or method.startswith(
        ('item/commandExecution/', 'item/fileChange/', 'item/mcpToolCall/'))


class AppWireError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class AppWire:
    """Private stock App Server pipes, bounded by the existing exact-run lease."""

    def __init__(self, process, deadline):
        self.process = process
        self.deadline = deadline
        self.buffer = b''
        self.stage = 'initialize'
        self.thread_start = 'not-sent'
        self.thread_budget_ms = 0
        self.turn_start = 'not-started'

    def send(self, message):
        frame = json.dumps(message).encode('utf-8') + b'\n'
        if message.get('method') == 'turn/start':
            self.turn_start = 'send-started'
        self.process.stdin.write(frame)
        self.process.stdin.flush()

    def receive(self):
        while b'\n' not in self.buffer:
            streams, _, _ = select.select([0, self.process.stdout], [], [], remaining(self.deadline))
            if not streams:
                raise AppWireError('lease-expired', 'Codex fixture lease ended')
            if 0 in streams:
                status = 'lease-expired' if not remaining(self.deadline) else 'transport'
                raise AppWireError(status, 'Codex fixture lease ended')
            block = os.read(self.process.stdout.fileno(), 65536)
            if not block:
                raise AppWireError('transport', 'App Server closed its output')
            if len(self.buffer) + len(block) > 262144:
                raise AppWireError('unexpected-response', 'Invalid App Server frame')
            self.buffer += block
        line, self.buffer = self.buffer.split(b'\n', 1)
        try:
            message = json.loads(line)
        except ValueError:
            raise AppWireError('unexpected-response', 'Invalid App Server frame') from None
        if not isinstance(message, dict):
            raise AppWireError('unexpected-response', 'Invalid App Server frame')
        if 'id' in message and 'method' in message:
            raise AppWireError('unexpected-callback', 'Unexpected App Server callback')
        return message

    def request(self, request_id, method, params, *, pending=None):
        self.send({'id': request_id, 'method': method, 'params': params})
        while True:
            message = self.receive()
            if message.get('id') == request_id:
                if 'error' in message:
                    raise AppWireError('rpc-rejected', 'App Server rejected ' + method)
                if 'result' not in message:
                    raise AppWireError('unexpected-response', 'App Server response has no result')
                return message['result']
            if method == 'thread/start' and 'method' not in message:
                raise AppWireError('unexpected-response', 'Unexpected App Server thread response')
            event = message.get('method', '')
            if pending is not None and (event == 'turn/completed' or subscription_item_event(event)):
                if len(pending) >= 16:
                    raise ValueError('Too many subscription events before turn acknowledgment')
                pending.append(message)

    def start_thread(self, model, *, subscription):
        if subscription:
            from paperclip_pc01 import SUBSCRIPTION_WORKER_SECONDS

            self.thread_budget_ms = min(SUBSCRIPTION_WORKER_SECONDS * 1000, int(remaining(self.deadline) * 1000))
        try:
            started = self.request(2, 'thread/start', {
                'model': model, 'approvalPolicy': 'never', 'sandbox': 'read-only',
                'environments': ENVIRONMENT, 'ephemeral': True,
            })
        except AppWireError as error:
            if subscription:
                self.thread_start = error.status
            raise
        except OSError:
            if not subscription:
                raise
            self.thread_start = 'transport'
            raise AppWireError('transport', 'App Server thread transport failed') from None
        if subscription:
            thread = started.get('thread') if isinstance(started, dict) else None
            if not isinstance(thread, dict) or not isinstance(thread.get('id'), str) or not thread['id']:
                self.thread_start = 'unexpected-response'
                raise ValueError('Invalid App Server thread response')
            reported_model = started.get('model')
            if (not isinstance(reported_model, str) or not reported_model or not reported_model.isprintable()
                    or any(character.isspace() for character in reported_model)):
                self.thread_start = 'unexpected-response'
                raise ValueError('Invalid App Server model response')
            if reported_model != model:
                self.thread_start = 'model-mismatch'
                raise ValueError('App Server did not confirm the requested subscription model')
            self.thread_start = 'acknowledged'
        return started['thread']['id']

    def task(self, task, *, private_state=False, subscription_account=None, business_workspace=None):
        self.request(1, 'initialize', {'clientInfo': {'name': 'devstack-pc01-fixture', 'version': '1'},
                                      'capabilities': {'experimentalApi': True}})
        self.send({'method': 'initialized'})
        if private_state or subscription_account is not None:
            self.stage = 'account-read'
            account = self.request(4, 'account/read', {'refreshToken': False})
            if subscription_account is not None:
                account_id = require_subscription_account(account, subscription_account, business_workspace=business_workspace)
                require_live_lease(self.deadline)
                if select.select([0], [], [], 0)[0]:
                    raise ValueError('Subscription lease ended before dispatch')
                self.stage = 'included-usage'
                usage = self.request(5, 'account/rateLimits/read', {'excludeResetCreditDetails': True})
                require_included_usage(usage, account_id,
                                       business_pro_lite=business_workspace is not None)
                # The quota reply identifies the account but does not expose
                # its user ID. Recheck the enrolled identity after that call.
                self.stage = 'account-recheck'
                require_subscription_account(self.request(6, 'account/read', {'refreshToken': False}),
                                             subscription_account, business_workspace=business_workspace)
            elif 'account' not in account or account['account'] is not None:
                raise ValueError('The private state fixture must remain signed out')
        self.stage = 'thread-start'
        subscription = subscription_account is not None
        model = SUBSCRIPTION_MODEL if subscription else 'gpt-5.4'
        thread = self.start_thread(model, subscription=subscription)
        self.stage = 'turn-start'
        if subscription:
            require_live_lease(self.deadline)
            if select.select([0], [], [], 0)[0]:
                raise ValueError('Subscription lease ended before turn/start')
        pending = deque()
        turn = self.request(3, 'turn/start', {
            'threadId': thread, 'environments': ENVIRONMENT, 'approvalPolicy': 'never',
            # Stock 0.170.0 delegates containment to the already active
            # DevStack namespace without starting a second user namespace.
            'sandboxPolicy': {'type': 'externalSandbox', 'networkAccess': 'restricted'},
            'input': [{'type': 'text', 'text': TASK_PREFIX + task.decode('utf-8'), 'text_elements': []}],
        }, pending=pending if subscription else None)['turn']['id']
        if isinstance(turn, str) and turn:
            self.turn_start = 'acknowledged'
        self.stage = 'turn-complete'
        result_seen = False
        turn_done = False
        command_id = None
        receipt = None
        while pending or not turn_done:
            message = pending.popleft() if pending else self.receive()
            event = message.get('method', '')
            if event == 'item/completed' or (subscription and subscription_item_event(event)):
                result = message['params']
                if (result['threadId'], result['turnId']) != (thread, turn):
                    continue
                if event not in ('item/started', 'item/completed'):
                    if (event != 'item/commandExecution/outputDelta' or command_id is None
                            or result.get('itemId') != command_id):
                        raise ValueError('Unexpected subscription tool event')
                    continue
                item = result['item']
                if item['type'] == 'agentMessage' and event == 'item/completed':
                    if result_seen or (not subscription and item.get('text') != task_result(task)):
                        raise ValueError('Unexpected Codex fixture task result')
                    result_seen = True
                elif subscription and item['type'] == 'commandExecution':
                    item_id = item.get('id')
                    if (receipt is not None or item.get('command') != shlex.join(SUBSCRIPTION_ARGV)
                            or item.get('cwd') != '/workspace' or not isinstance(item_id, str) or not item_id
                            or (command_id is not None and (event == 'item/started' or item_id != command_id))):
                        raise ValueError('Unexpected subscription command result')
                    command_id = item_id
                    if event == 'item/completed':
                        if item.get('status') != 'completed' or item.get('exitCode') != 0:
                            raise ValueError('Unexpected subscription command result')
                        receipt = subscription_receipt(thread, command_id)
                elif subscription and item['type'] not in ('agentMessage', 'userMessage', 'reasoning'):
                    raise ValueError('Unexpected subscription tool item')
            if event == 'turn/completed':
                result = message['params']
                if (result['threadId'], result['turn']['id'], result['turn']['status']) != (
                        thread, turn, 'completed') or not result_seen or (subscription and receipt is None):
                    self.stage = 'turn-status'
                    raise ValueError('Exact fixture turn did not complete')
                turn_done = True
        return receipt


def require_subscription_account(response, expected, *, business_workspace=None):
    account = response.get('account') if isinstance(response, dict) else None
    email = account.get('email') if isinstance(account, dict) else None
    allowed_plans = (BUSINESS_PRO_LITE,) if business_workspace is not None else ('plus', 'pro', 'prolite', 'promax')
    if (not isinstance(email, str) or not email.strip() or account.get('type') != 'chatgpt'
            or account.get('planType') not in allowed_plans or response.get('requiresOpenaiAuth') is not True):
        raise ValueError('Expected the enrolled ChatGPT subscription plan')
    routing = response.get('workspaceRouting')
    if (not isinstance(routing, dict) or routing.get('backendOrigin') != 'https://chatgpt.com'
            or routing.get('accountRoutingOverride') != 'NO_CONSTRAINT'):
        raise ValueError('Expected the approved default ChatGPT route')
    user_id = response.get('userId')
    account_id = routing.get('chatgptAccountId')
    if any(not isinstance(value, str) or not value or value.strip() != value for value in (user_id, account_id)):
        raise ValueError('Expected complete native ChatGPT identity')
    if business_workspace is not None and account_id != business_workspace:
        raise ValueError('ChatGPT workspace differs from enrollment')
    identity = json.dumps([email.strip().lower(), user_id, account_id], ensure_ascii=False, separators=(',', ':'))
    if not hmac.compare_digest(hashlib.sha256(identity.encode('utf-8')).hexdigest(), expected):
        raise ValueError('ChatGPT account or user differs from enrollment')
    return account_id


def require_included_usage(response, account_id, *, business_pro_lite=False):
    if (not isinstance(response, dict) or response.get('ordinaryUsageAllowed') is not True
            or response.get('accountId') != account_id):
        raise ValueError('Included subscription usage is unconfirmed for the enrolled account')
    buckets = response.get('rateLimitsByLimitId')
    if buckets is not None and not isinstance(buckets, dict):
        raise ValueError('Unexpected subscription usage response')
    for snapshot in (response.get('rateLimits'), *(buckets or {}).values()):
        credits = snapshot.get('credits') if isinstance(snapshot, dict) else None
        if not isinstance(credits, dict) or credits.get('hasCredits') is not False or credits.get('unlimited') is not False:
            raise ValueError('Paid credit fallback is not explicitly unavailable')
        if business_pro_lite:
            if snapshot.get('planType') not in (None, BUSINESS_PRO_LITE):
                raise ValueError('Quota reports a different ChatGPT subscription plan')
            balance = credits.get('balance')
            if balance is not None and (not isinstance(balance, str) or not re.fullmatch(r'0+(?:\.0+)?', balance)):
                raise ValueError('Business Pro Lite paid credit balance is not confirmed empty')


def app_config(home, executor, port, proof, *, tls=False, private_state=False, routed=False,
               subscription=False, business_workspace=None):
    descriptors = (executor.stdout.fileno(), executor.stdin.fileno(), proof)
    arguments = ['-I', '-S', APP_RELAY, *map(str, descriptors)]
    if subscription:
        arguments.append('--subscription')
    (home / 'environments.toml').write_text(
        'default = "fixture"\ninclude_local = false\n[[environments]]\nid = "fixture"\n'
        f'program = "/usr/bin/python3"\nargs = {json.dumps(arguments)}\n', encoding='utf-8')
    if subscription:
        # Stock arg0 reads CODEX_HOME/.env, even with a clean inherited env.
        (home / '.env').write_text('', encoding='utf-8')
        (home / 'requirements.toml').write_text('allow_remote_control = false\nmcp_servers = {}\n', encoding='utf-8')
        workspace_config = (f'forced_chatgpt_workspace_id = {json.dumps(business_workspace)}\n'
                            if business_workspace is not None else '')
        (home / 'config.toml').write_text(
            workspace_config + 'model_provider = "openai"\nforced_login_method = "chatgpt"\n'
            'cli_auth_credentials_store = "file"\nsqlite_home = "/state/tmp"\nlog_dir = "/state/tmp"\n'
            'web_search = "disabled"\ncheck_for_update_on_startup = false\n'
            'mcp_servers = {}\nproject_doc_max_bytes = 0\nallow_login_shell = false\n'
            '[projects."/workspace"]\ntrust_level = "untrusted"\n'
            '[history]\npersistence = "none"\n[analytics]\nenabled = false\n[agents]\nenabled = false\n'
            '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n'
            'multi_agent_v2 = false\n'
            'code_mode = { enabled = false, direct_only_tool_namespaces = ["functions"] }\n'
            'code_mode_host = false\nunified_exec_tty = false\nbrowser_use = false\n'
            'request_permissions_tool = false\nexec_permission_approvals = false\n'
            'view_image = false\ngoals = false\n'
            'computer_use = false\nskip_host_skill_discovery = true\nskill_mcp_dependency_install = false\n'
            '[shell_environment_policy]\ninherit = "none"\n', encoding='utf-8')
        return descriptors
    scheme = 'https' if tls else 'http'
    host = ROUTED_ORIGIN if routed else '127.0.0.1'
    storage_config = (
        'cli_auth_credentials_store = "file"\nsqlite_home = "/state/tmp"\nlog_dir = "/state/tmp"\n'
        '[history]\npersistence = "none"\n' if private_state else '')
    (home / 'config.toml').write_text(
        'model_provider = "offline-fixture"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n' + storage_config +
        '[model_providers.offline-fixture]\nname = "Offline fixture"\n'
        f'base_url = "{scheme}://{host}:{port}/v1"\nwire_api = "responses"\n'
        'requires_openai_auth = false\n[analytics]\nenabled = false\n'
        '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n', encoding='utf-8')
    return descriptors


def file_limit(size, command):
    return ['/usr/bin/prlimit', f'--fsize={size}:{size}', '--', *command]


def private_fixture_home(account):
    from project_isolation_preflight import protected_parents

    home = PRIVATE_ROOT / 'home'
    protected_parents(home)
    directory = home.lstat()
    fs = os.statvfs(home)
    flags = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
    mounts = [line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    private_mount = [row[row.index('-') + 1] for row in mounts if row[4] == str(PRIVATE_ROOT)]
    # The disposable runner explicitly mounts one bounded filesystem. A plain
    # directory, symlink or any default install leaves this fixture unavailable.
    if (private_mount != ['tmpfs'] or fs.f_flag & flags != flags or fs.f_flag & os.ST_RDONLY
            or fs.f_blocks * fs.f_frsize != PRIVATE_BYTES or fs.f_files != 128
            or not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o700
            or (directory.st_uid, directory.st_gid) != (account.pw_uid, account.pw_gid)
            or directory.st_dev != PRIVATE_ROOT.stat().st_dev):
        raise ValueError('Unexpected synthetic private home')
    return home


def advance_private_canary(home):
    path = home / PRIVATE_CANARY
    choices = [CANARY_PREFIX + str(number).encode() + b'\n' for number in (1, 2, 3)]
    next_generation = dict(zip([None, *choices[:-1]], choices))
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        old = nullcontext()
    else:
        old = os.fdopen(fd, 'rb')
    with old as previous:
        current = previous.read(128) if previous is not None else None
        if current not in next_generation:
            raise ValueError('Unexpected private state generation')
        replacement = next_generation[current]
        with tempfile.NamedTemporaryFile(dir=home, prefix='.canary-', delete=False) as pending:
            try:
                pending.write(replacement)
                pending.flush()
                os.fsync(pending.fileno())
                os.replace(pending.name, path)
            finally:
                Path(pending.name).unlink(missing_ok=True)
        directory_fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        if previous is not None:
            previous.seek(0)
            if previous.read(128) != current or os.fstat(previous.fileno()).st_ino == path.stat().st_ino:
                raise ValueError('Private state was modified in place')
        if path.read_bytes() != replacement:
            raise ValueError('Private state replacement was incomplete')


@contextmanager
def subscription_resolver():
    from project_isolation_preflight import DIR_FLAGS, mount_id, protected_control, protected_parents

    protected_parents(SYSTEM_RESOLVER)
    link = SYSTEM_RESOLVER.lstat()
    if not stat.S_ISLNK(link.st_mode) or os.readlink(SYSTEM_RESOLVER) != str(WSL_RESOLVER):
        source = SYSTEM_RESOLVER.resolve(strict=True)
        protected_parents(source)
        protected_control(source, directory=False)
        yield ('--ro-bind', str(source), str(SYSTEM_RESOLVER)), ()
        return

    # WSL init creates this link into its shared tmpfs. The sticky root-owned
    # mount protects the root-owned file, but other names there are untrusted.
    if (link.st_uid or link.st_gid or link.st_nlink != 1
            or not os.uname().release.endswith('-microsoft-standard-WSL2')):
        raise ValueError('Unexpected WSL resolver link')
    shared = WSL_RESOLVER.parent
    protected_parents(shared)
    with ExitStack() as opened:
        directory = os.open(shared, DIR_FLAGS)
        opened.callback(os.close, directory)
        info = os.fstat(directory)
        shared_id = mount_id(directory)
        mounts = (line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines())
        if (info.st_uid or info.st_gid or stat.S_IMODE(info.st_mode) != 0o1777
                or not any(row[0] == str(shared_id) and row[3:5] == ['/', str(shared)]
                           and row[row.index('-') + 1] == 'tmpfs' for row in mounts)):
            raise ValueError('Unexpected WSL resolver mount')
        leaf = os.open(WSL_RESOLVER.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        opened.callback(os.close, leaf)
        info = os.fstat(leaf)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_gid or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= RESOLVER_BYTES
                or mount_id(leaf) != shared_id):
            raise ValueError('Unexpected WSL resolver file')
        with open(f'/proc/self/fd/{leaf}', 'rb') as stream:
            data = stream.read(RESOLVER_BYTES + 1)
            after = os.fstat(stream.fileno())
        if (len(data) != info.st_size or after.st_mtime_ns != info.st_mtime_ns
                or after.st_ctime_ns != info.st_ctime_ns):
            raise ValueError('WSL resolver changed during snapshot')

    with os.fdopen(os.memfd_create('devstack-wsl-resolver', os.MFD_CLOEXEC), 'w+b') as snapshot:
        snapshot.write(data)
        snapshot.seek(0)
        fd = snapshot.fileno()
        yield ('--perms', '0644', '--ro-bind-data', str(fd), str(SYSTEM_RESOLVER)), (fd,)


def app_sandbox(config, *, tls=False, private_home=None, subscription=False, resolver_mount=()):
    # No checkout, developer home, /run or system bus. A dedicated account
    # home can be mounted here only; scratch remains a per-run tmpfs.
    argv = ['/usr/bin/bwrap', '--unshare-user', '--disable-userns', '--unshare-pid',
            '--unshare-ipc', '--unshare-uts', '--cap-drop', 'ALL', '--die-with-parent',
            '--new-session', '--clearenv']
    for directory in ('/usr/bin', '/usr/lib', '/usr/lib64'):
        if Path(directory).exists():
            argv.extend(('--ro-bind', directory, directory))
    argv.extend(('--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
                 '--symlink', 'usr/lib64', '/lib64', '--proc', '/proc',
                 '--remount-ro', '/proc', '--dev-bind', '/dev/null', '/dev/null',
                 *(['--perms', '0700'] if subscription else []),
                 '--size', str(APP_STATE_BYTES), '--tmpfs', '/state',
                 '--perms', '0700', '--dir', APP_HOME,
                 '--perms', '0700', '--dir', '/state/tmp',
                 '--symlink', '/state/tmp', '/tmp',
                 '--ro-bind', str(CODEX), EXEC_CODEX, '--ro-bind', __file__, APP_RELAY))
    if subscription:
        if private_home is None:
            raise ValueError('Missing subscription auth storage')
        argv.extend(('--bind', str(private_home), APP_AUTH))
        # Stock file storage resolves auth.json before atomic replacement and
        # derives its commit lock from that target. The legacy lock is opened
        # relative to CODEX_HOME, so it also needs a link to the same store.
        for name in ('auth.json', 'auth.lock'):
            argv.extend(('--symlink', APP_AUTH + '/' + name, APP_HOME + '/' + name))
    elif private_home is not None:
        argv.extend(('--bind', str(private_home), APP_HOME))
    for name in ('config.toml', 'environments.toml'):
        argv.extend(('--ro-bind', str(config / name), APP_HOME + '/' + name))
    if tls:
        argv.extend(('--ro-bind', str(TLS_FIXTURE / 'ca.pem'), '/opt/pc01-fixture-ca.pem',
                     '--setenv', 'CODEX_CA_CERTIFICATE', '/opt/pc01-fixture-ca.pem'))
    if subscription:
        from project_isolation_preflight import protected_control, protected_parents

        if not resolver_mount:
            raise ValueError('Missing subscription resolver')
        argv.extend(resolver_mount)
        for destination in (Path('/etc/hosts'), SYSTEM_CA):
            source = destination.resolve(strict=True)
            protected_parents(source)
            protected_control(source, directory=False)
            argv.extend(('--ro-bind', str(source), str(destination)))
        argv.extend(('--ro-bind', str(config / '.env'), APP_HOME + '/.env',
                     '--ro-bind', str(config / 'requirements.toml'), '/etc/codex/requirements.toml',
                     '--setenv', 'CODEX_CA_CERTIFICATE', str(SYSTEM_CA),
                     '--setenv', 'TOKIO_WORKER_THREADS', SUBSCRIPTION_TOKIO_THREADS,
                     '--setenv', 'CODEX_EXEC_SERVER_URL', 'none'))
    # Stock 0.170.0 skips optional arg0 aliases when CODEX_HOME is under
    # TMPDIR. Keep its temporary files and HOME outside the persistent mount.
    scratch_parent = '/state' if subscription else '/state/tmp'
    argv.extend(('--remount-ro', '/', '--chdir', APP_HOME,
                 '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'LANG', 'C.UTF-8',
                 '--setenv', 'HOME', '/state/tmp' if subscription else APP_HOME,
                 '--setenv', 'CODEX_HOME', APP_HOME, '--setenv', 'TMPDIR', scratch_parent, '--'))
    if private_home is None or subscription:
        argv.extend((EXEC_CODEX, 'app-server', '--listen', 'stdio://'))
    else:
        argv.extend(('/usr/bin/python3', '-I', '-S', APP_RELAY, '--fixture-private-state'))
    return file_limit(APP_FILE_BYTES, argv)


def tls_controls(account, mapping):
    from project_isolation_preflight import protected_control, protected_parents

    protected_control(TLS_FIXTURE, directory=True)
    for name in ('ca.pem', 'origin.pem', 'origin-key.pem'):
        protected_control(TLS_FIXTURE / name, directory=False)
    key = (TLS_FIXTURE / 'origin-key.pem').stat()
    if key.st_gid != account.pw_gid or stat.S_IMODE(key.st_mode) != 0o440:
        raise ValueError('Unexpected synthetic TLS key permissions')
    protected_parents(Path(TLS_RELAY))
    protected_control(Path(TLS_RELAY), directory=False)
    relay = pwd.getpwnam(RELAY_ACCOUNT)
    if (not relay.pw_uid or relay.pw_uid in (account.pw_uid, mapping.runtime_uid, mapping.developer[0])
            or not relay.pw_gid or relay.pw_gid in (account.pw_gid, mapping.runtime_gid, mapping.developer[1])):
        raise ValueError('Expected a separate synthetic relay identity')
    return relay


def exec_tls_relay(listener):
    account = pwd.getpwnam(RELAY_ACCOUNT)
    directory = Path.cwd()
    if (directory.name != 'tls' or directory.parent.parent != Path('/run')
            or not re.fullmatch(r'devstack-executor-session-[a-f0-9]{32}', directory.parent.name)):
        raise ValueError('Unexpected synthetic TLS relay directory')
    origin = directory / 'origin.sock'
    info = origin.lstat()
    if (not account.pw_uid or os.getuid() != account.pw_uid or not stat.S_ISSOCK(info.st_mode)
            or info.st_uid or info.st_gid != account.pw_gid or stat.S_IMODE(info.st_mode) != 0o660):
        raise ValueError('Unexpected synthetic TLS relay target')
    os.dup2(listener, 3, inheritable=True)
    if listener != 3:
        os.close(listener)
    os.execve(TLS_RELAY, [TLS_RELAY, '--connections-max=4', str(origin)],
              {'LISTEN_PID': str(os.getpid()), 'LISTEN_FDS': '1'})


def stop_children(*children):
    for child in children:
        if child and child.poll() is None:
            child.terminate()
    for child in children:
        if child and child.poll() is None:
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=1)


def validate_subscription_home(account):
    from project_isolation_preflight import protected_parents

    protected_parents(SUBSCRIPTION_HOME)
    info = SUBSCRIPTION_HOME.lstat()
    owner = (account.pw_uid, account.pw_gid)
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
            or (info.st_uid, info.st_gid) != owner
            or os.getgrouplist(APP_ACCOUNT, account.pw_gid) != [account.pw_gid]):
        raise ValueError('Unexpected subscription CODEX_HOME')
    # Only stock login state and empty mount placeholders belong in this home.
    for entry in SUBSCRIPTION_HOME.iterdir():
        leaf = entry.lstat()
        if (not stat.S_ISREG(leaf.st_mode) or leaf.st_nlink != 1 or (leaf.st_uid, leaf.st_gid) != owner
                or (entry.name in ('auth.json', 'auth.lock') and leaf.st_mode & 0o077)
                or (entry.name == 'auth.json.lock' and (stat.S_IMODE(leaf.st_mode) != 0o600 or leaf.st_size != 0))
                or (entry.name not in ('auth.json', 'auth.lock', 'auth.json.lock')
                    and (entry.name not in ('config.toml', 'environments.toml', '.env') or leaf.st_size != 0))):
            raise ValueError('Unexpected file in subscription CODEX_HOME')


def run_subscription(work, mapping, account, command, checkout_fds, deadline, expected_account, *, business_workspace=None):
    from project_executor import EXECUTOR_FILE_BYTES

    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
    app = worker = wire = proof_reader = proof_writer = None
    stage = 'task-release'
    try:
        task = read_released_task(deadline)
        if task != subscription_task():
            raise ValueError('Subscription pilot requires the fixed task')
        stage = 'home-validation'
        validate_subscription_home(account)
        stage = 'app-config'
        config = work / 'codex-config'
        config.mkdir(mode=0o700)
        proof_reader, proof_writer = os.pipe()
        stage = 'exec-start'
        require_live_lease(deadline)
        worker = subprocess.Popen(file_limit(EXECUTOR_FILE_BYTES, command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, pass_fds=checkout_fds, cwd='/', env=env,
                                  **identity(mapping.runtime_uid, mapping.runtime_gid))
        stage = 'app-config'
        descriptors = app_config(config, worker, None, proof_writer, subscription=True,
                                 business_workspace=business_workspace)
        for entry in config.iterdir():
            entry.chmod(0o444)
        config.chmod(0o755)
        stage = 'resolver'
        require_live_lease(deadline)
        with subscription_resolver() as (resolver_mount, resolver_fds):
            stage = 'app-start'
            app = subprocess.Popen(app_sandbox(config, private_home=SUBSCRIPTION_HOME, subscription=True,
                                               resolver_mount=resolver_mount),
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   pass_fds=(*descriptors, *resolver_fds), cwd='/', env=env, umask=0o077,
                                   **identity(account.pw_uid, account.pw_gid))
        worker.stdin.close()
        worker.stdout.close()
        os.close(proof_writer)
        proof_writer = None
        stage = 'app-rpc'
        wire = AppWire(app, deadline)
        receipt = wire.task(task, subscription_account=expected_account, business_workspace=business_workspace)
        stage = 'child-exit'
        app.stdin.close()
        if any(child.wait(timeout=min(5, remaining(deadline))) for child in (app, worker)):
            raise ValueError('Subscription pilot process did not complete as expected')
        stage = 'stdout-proof'
        proofs, _, _ = select.select([proof_reader, 0], [], [], remaining(deadline))
        if proof_reader not in proofs or 0 in proofs or os.read(proof_reader, len(receipt) + 1) != receipt:
            raise ValueError('Stock executor did not finish and prove the fixed subscription read')
    except Exception:
        if stage == 'app-rpc':
            stage = wire.stage if wire is not None else 'initialize'
        turn = wire.turn_start if wire is not None else 'not-started'
        thread_start = wire.thread_start if wire is not None else 'not-sent'
        thread_budget_ms = wire.thread_budget_ms if wire is not None else 0
        try:
            statuses = []
            for child in (app, worker):
                code = child.poll() if child is not None else 'not-started'
                statuses.append(code if code is not None else 'pending')
            print(f'Paperclip subscription failure: {stage} turn={turn} app={statuses[0]} exec={statuses[1]} '
                  f'thread_start={thread_start} thread_budget_ms={thread_budget_ms}',
                  file=sys.stderr, flush=True)
        except OSError:
            pass
        raise
    finally:
        try:
            stop_children(app, worker)
        finally:
            if proof_reader is not None:
                os.close(proof_reader)
            if proof_writer is not None:
                os.close(proof_writer)
    require_live_lease(deadline)
    print(f'ready {mapping.runtime_uid} {mapping.runtime_gid}', flush=True)
    print('{"schema":"devstack-paperclip-codex-subscription-v1","task":"completed"}', flush=True)
    print(f'complete {time.clock_gettime_ns(time.CLOCK_BOOTTIME)}', flush=True)


def run(work, mapping, account, command, checkout_fds, deadline):
    from project_executor import DEVELOPER_FILE_BYTES, EXECUTOR_FILE_BYTES
    from project_isolation_preflight import protected_control, protected_parents

    task = read_released_task(deadline)
    if os.path.samestat(os.stat('/proc/self/ns/net'), os.stat('/proc/1/ns/net')):
        raise ValueError('The fixture requires the executor private network')
    require_live_lease(deadline)
    config = work / 'codex-config'
    config.mkdir(mode=0o700)
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
    app_identity = identity(account.pw_uid, account.pw_gid)
    private_home = private_fixture_home(account) if os.path.lexists(PRIVATE_ROOT) else None
    tls = os.path.lexists(TLS_FIXTURE)
    route = None
    if os.path.lexists(ROUTED_HELPER):
        if not tls or private_home is None:
            raise ValueError('Routed fixture requires synthetic TLS and private state')
        protected_parents(ROUTED_HELPER)
        protected_control(ROUTED_HELPER, directory=False)
        route = runpy.run_path(str(ROUTED_HELPER))
    model = worker = app = wire = forwarder = None
    bound_origin = None
    proof_reader, proof_writer = os.pipe()
    stage = 'model-start'
    try:
        # Even fixture responses are served without root privileges. The
        # supervisor gets a port announcement on a private pipe, never JSON
        # from the fixture's HTTP endpoint.
        model_command = ['/usr/bin/python3', '-I', '-S', __file__]
        fds = ()
        with socket.socket(socket.AF_UNIX) if tls and route is None else nullcontext() as origin_listener:
            if route is not None:
                stage = 'route-setup'
                tls_controls(account, mapping)
                route['attach'](account.pw_uid, deadline)
                stage = 'routed-model-start'
                model_command = ['/usr/sbin/ip', 'netns', 'exec', route['UPSTREAM'], '/usr/bin/setpriv',
                                 '--reuid', str(account.pw_uid), '--regid', str(account.pw_gid), '--clear-groups',
                                 *model_command, '--fixture-routed-model', str(deadline)]
            elif tls:
                relay_account = tls_controls(account, mapping)
                transport = work / 'tls'
                transport.mkdir(mode=0o700)
                os.chown(transport, 0, relay_account.pw_gid)
                transport.chmod(0o710)
                target = transport / 'origin.sock'
                require_live_lease(deadline)
                origin_listener.bind(str(target))
                bound_origin = target
                os.chown(target, 0, relay_account.pw_gid)
                target.chmod(0o660)
                require_live_lease(deadline)
                origin_listener.listen(4)
                fds = (origin_listener.fileno(),)
                model_command += ['--fixture-tls-model', str(fds[0])]
            else:
                model_command.append('--fixture-model')
            require_live_lease(deadline)
            model = subprocess.Popen(file_limit(EXECUTOR_FILE_BYTES, model_command),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=None if route is not None else subprocess.DEVNULL,
                                     pass_fds=fds, cwd='/', env=env, **(app_identity if route is None else {}))
        ports, _, _ = select.select([model.stdout, 0], [], [], remaining(deadline))
        if not ports or 0 in ports:
            raise ValueError('The fixture model did not start before lease end')
        announcement = os.read(model.stdout.fileno(), 8)
        if route is not None:
            if announcement != b'ready\n':
                raise ValueError('Routed synthetic HTTPS origin did not become ready')
            port = TLS_PORT
        elif tls:
            if announcement != b'ready\n':
                raise ValueError('Synthetic TLS origin did not become ready')
            # The fixed listener is created in the attested session's private
            # network namespace. The separate relay UID gets that descriptor
            # and one Unix target in this session's private runtime directory.
            stage = 'relay-start'
            with socket.socket(socket.AF_INET) as listener:
                require_live_lease(deadline)
                listener.bind(('127.0.0.1', TLS_PORT))
                require_live_lease(deadline)
                listener.listen(4)
                descriptor = listener.fileno()
                args = ['/usr/bin/python3', '-I', '-S', __file__, '--fixture-tls-relay', str(descriptor)]
                require_live_lease(deadline)
                forwarder = subprocess.Popen(file_limit(EXECUTOR_FILE_BYTES, args),
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, pass_fds=(descriptor,),
                                             cwd=transport, env=env,
                                             **identity(relay_account.pw_uid, relay_account.pw_gid))
            port = TLS_PORT
        else:
            if not announcement.endswith(b'\n') or not announcement[:-1].isdigit():
                raise ValueError('Invalid fixture model port')
            port = int(announcement)
            if not 1024 <= port <= 65535:
                raise ValueError('Invalid fixture model port')
        stage = 'executor-start'
        require_live_lease(deadline)
        worker = subprocess.Popen(file_limit(DEVELOPER_FILE_BYTES, command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, pass_fds=checkout_fds, cwd='/', env=env,
                                  **identity(mapping.runtime_uid, mapping.runtime_gid))
        descriptors = app_config(config, worker, port, proof_writer,
                                 tls=tls, private_state=private_home is not None, routed=route is not None)
        for entry in config.iterdir():
            entry.chmod(0o444)
        config.chmod(0o755)
        stage = 'app-start'
        app_command = app_sandbox(config, tls=tls, private_home=private_home)
        require_live_lease(deadline)
        app = subprocess.Popen(app_command,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               pass_fds=descriptors, cwd='/', env=env,
                               **app_identity)
        resource.setrlimit(resource.RLIMIT_FSIZE, (EXECUTOR_FILE_BYTES, EXECUTOR_FILE_BYTES))
        worker.stdin.close()
        worker.stdout.close()
        os.close(proof_writer)
        proof_writer = None
        stage = 'turn'
        wire = AppWire(app, deadline)
        wire.task(task, private_state=private_home is not None)
        stage = 'stdout-check'
        proofs, _, _ = select.select([proof_reader, 0], [], [], remaining(deadline))
        if proof_reader not in proofs or 0 in proofs or os.read(proof_reader, 1) != b'+':
            raise ValueError('The stock Exec Server output stream did not match the fixture')
        stage = 'disconnect'
        app.stdin.close()
        model.stdin.close()
        if any(child.wait(timeout=min(5, remaining(deadline))) for child in (app, worker, model)):
            raise ValueError('Codex fixture children did not exit cleanly')
        if forwarder is not None and forwarder.poll() is not None:
            raise ValueError('Synthetic TLS relay exited before completion')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if stage == 'turn' and wire is not None:
            stage = wire.stage
        statuses = [child.poll() if child is not None else None for child in (app, worker, model)]
        exits = ' '.join(str(status) if status is not None else 'pending' for status in statuses)
        print(f'Paperclip codex fixture failure: {stage} {type(error).__name__} exits {exits}',
              file=sys.stderr, flush=True)
        raise
    finally:
        try:
            stop_children(app, worker, model, forwarder)
        finally:
            try:
                if bound_origin is not None:
                    bound_origin.unlink(missing_ok=True)
                if route is not None:
                    route['detach']()
            finally:
                os.close(proof_reader)
                if proof_writer is not None:
                    os.close(proof_writer)
    complete = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if complete >= deadline:
        raise ValueError('Codex fixture completed after its lease')
    print(f'ready {mapping.runtime_uid} {mapping.runtime_gid}', flush=True)
    print('{"schema":"devstack-paperclip-codex-fixture-v1","task":"completed"}', flush=True)
    print(f'complete {complete}', flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--fixture-private-state']:
        home = Path(APP_HOME)
        if not os.getuid() or Path.cwd() != home or os.path.lexists(home / 'auth.json'):
            raise ValueError('Unexpected private fixture caller')
        with Path('/state/tmp/fixture-scratch').open('xb') as scratch:
            scratch.write(b'new disposable App Server scratch\n')
        advance_private_canary(home)
        os.execv(EXEC_CODEX, [EXEC_CODEX, 'app-server', '--listen', 'stdio://'])
    elif sys.argv[1:2] in (['--fixture-model'], ['--fixture-tls-model']):
        if os.getuid() != pwd.getpwnam(APP_ACCOUNT).pw_uid:
            raise ValueError('Unexpected Codex model caller')
        if sys.argv[1:] == ['--fixture-model']:
            model = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FixtureModel)
            model_main(model, model.server_port)
        elif len(sys.argv) == 3:
            model_main(FixtureTlsModel(int(sys.argv[2])), 'ready')
        else:
            raise ValueError('Unexpected TLS origin descriptors')
    elif len(sys.argv) == 3 and sys.argv[1] == '--fixture-tls-relay':
        exec_tls_relay(int(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == '--fixture-routed-model':
        if os.getuid() != pwd.getpwnam(APP_ACCOUNT).pw_uid:
            raise ValueError('Unexpected routed synthetic model caller')
        deadline = int(sys.argv[2])
        with socket.socket(socket.AF_INET) as listener:
            # The isolated upstream persists across sequential leases. Permit
            # rebinding after closed TCP connections, without sharing a live listener.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            require_live_lease(deadline)
            try:
                listener.bind((ROUTED_ORIGIN, TLS_PORT))
            except OSError as error:
                print(f'Routed synthetic origin bind failed with errno {error.errno}', file=sys.stderr, flush=True)
                raise SystemExit(1) from None
            require_live_lease(deadline)
            listener.listen(4)
            model_main(FixtureTlsModel(listener.detach()), 'ready')
    else:
        # The isolated App Server has no host account database. The relay
        # can only copy the anonymous pipes its caller already holds.
        if os.getuid() == 0:
            raise ValueError('Codex stdio relay requires an unprivileged caller')
        relay()
