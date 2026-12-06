#!/usr/bin/env python3
"""One ordinary positive task using an unmodified Codex app-server and exec-server."""
import http.server
import json
import os
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time


codex = Path(sys.argv[1]).resolve(strict=True)
out = Path(sys.argv[2]).resolve()
out.mkdir(parents=True, exist_ok=True)
steps = [
    ('read', 'cat fixture.txt', 'before'),
    ('edit', "printf '%s\\n' after > fixture.txt && cat fixture.txt", 'after'),
    ('test', '/bin/sh smoke.sh', 'stock-stdio-test-ok'),
]


def cmdline(pid):
    try:
        return Path(f'/proc/{pid}/cmdline').read_bytes().rstrip(b'\x00').split(b'\x00')
    except (FileNotFoundError, ProcessLookupError):
        return []


def child_ids(parent):
    children = subprocess.run(['/usr/bin/ps', '--no-headers', '--ppid', str(parent), '-o', 'pid='],
                              capture_output=True, text=True, check=False)
    if children.returncode not in (0, 1):
        raise RuntimeError('Unable to observe the App Server child processes')
    return list(map(int, children.stdout.split()))


def stdio_workers(parent):
    return [pid for pid in child_ids(parent) if cmdline(pid)[1:4] == [b'exec-server', b'--listen', b'stdio']]


def bound_listeners(pid):
    matches = []
    for flag in ('-Hltnp', '-Hlxnp'):
        report = subprocess.run(['/usr/bin/ss', flag], check=True, text=True, capture_output=True).stdout
        matches.extend(line for line in report.splitlines() if f'pid={pid},' in line)
    return matches


class FakeModel(http.server.BaseHTTPRequestHandler):
    def observe_worker(self):
        workers = stdio_workers(self.server.app_pid)
        assert len(workers) == 1, f'Expected one stock stdio child, found {workers}'
        return workers[0]

    def log_message(self, *_args):
        pass

    def reply(self, status, kind, body):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        route = self.path.split('?')[0]
        if route == '/v1/models':
            self.reply(200, 'application/json', b'{"models":[]}')
        else:
            self.reply(404, 'application/json', b'{"error":"unsupported fixture path"}')

    def do_POST(self):
        try:
            assert 'fake_model_error' not in self.server.evidence, 'Earlier fake model assertion failed'
            assert self.path == '/v1/responses', 'Unexpected provider route'
            size = int(self.headers['Content-Length'])
            assert 0 < size < 2_000_000
            request = json.loads(self.rfile.read(size))
            assert not self.headers.get('Authorization'), 'Unexpected provider authorization header'
            worker = self.observe_worker()
            assert self.server.worker in (None, worker), 'Native stdio executor changed during the task'
            self.server.worker = worker
            assert not bound_listeners(worker), 'The stdio executor opened a listen socket'

            step = self.server.requests
            assert step <= len(steps), 'Unexpected extra provider request'
            offered_tools = [tool.get('name') for tool in request['tools']]
            assert 'exec_command' in offered_tools, f'Expected builtin exec_command, advertised {offered_tools}'
            if step:
                previous, _, marker = steps[step - 1]
                result = next((item for item in request['input'] if item.get('type') == 'function_call_output'
                               and item.get('call_id') == f'fixture-{previous}'), None)
                if result is None:
                    ids = [item.get('call_id') for item in request['input'] if item.get('type') == 'function_call_output']
                    raise AssertionError(f'Missing {previous} tool result; output call IDs {ids}')
                self.server.evidence['tool_results'][previous] = result.get('output')
                assert marker in json.dumps(result.get('output')), f'Unexpected {previous} output: {result.get("output")}'
                assert not re.search(r'Process exited with code [1-9][0-9]*', str(result.get('output')))
                self.server.evidence['witnessed_stages'].append(previous)
            if step < len(steps):
                name, command, _ = steps[step]
                item = {'type': 'function_call', 'call_id': f'fixture-{name}', 'name': 'exec_command',
                        'arguments': json.dumps({'cmd': command, 'workdir': str(self.server.project)})}
            else:
                item = {'type': 'message', 'role': 'assistant', 'id': 'fixture-final',
                        'content': [{'type': 'output_text', 'text': 'Synthetic read, edit and test completed.'}]}
            rid = f'fixture-response-{step}'
            events = [
                {'type': 'response.created', 'response': {'id': rid}},
                {'type': 'response.output_item.done', 'item': item},
                {'type': 'response.completed', 'response': {'id': rid, 'usage': {'input_tokens': 0,
                 'input_tokens_details': None, 'output_tokens': 0, 'output_tokens_details': None, 'total_tokens': 0}}},
            ]
            self.server.requests += 1
            self.reply(200, 'text/event-stream', ''.join(f'data: {json.dumps(event)}\n\n' for event in events).encode())
        except Exception as error:
            self.server.evidence.setdefault('fake_model_error', str(error))
            self.reply(422, 'application/json', b'{"error":{"message":"Synthetic model assertion failed"}}')


def read_messages(stream, messages):
    try:
        for raw in stream:
            messages.put(json.loads(raw))
    finally:
        messages.put(None)


def next_message(messages, deadline):
    try:
        message = messages.get(timeout=max(.05, deadline - time.monotonic()))
    except queue.Empty as error:
        raise RuntimeError('Timed out waiting for App Server RPC') from error
    if message is None:
        raise RuntimeError('App Server closed its RPC stream')
    return message


def send(process, message):
    process.stdin.write(json.dumps(message) + '\n')
    process.stdin.flush()


def request(process, messages, rid, method, params, deadline):
    send(process, {'id': rid, 'method': method, 'params': params})
    while True:
        response = next_message(messages, deadline)
        if response.get('id') == rid:
            if 'error' in response:
                raise RuntimeError(f'{method}: {response["error"]}')
            return response['result']
        if 'id' in response and 'method' in response:
            raise RuntimeError(f'Unexpected App Server request: {response["method"]}')


def main():
    evidence = {'tool_results': {}, 'witnessed_stages': [], 'fake_model_requests': 0}
    reserved = Path('/tmp') / f'codex-daemon-{os.geteuid()}'
    if reserved.exists():
        metadata = reserved.lstat()
        evidence['preexisting_daemon_directory'] = {'owner': metadata.st_uid, 'mode': oct(stat.S_IMODE(metadata.st_mode))}
    try:
        with tempfile.TemporaryDirectory(prefix='stock-codex-stdio-', dir=out.parent) as fixture:
            base = Path(fixture)
            home = base / 'client-home'
            project = base / 'project'
            home.mkdir(mode=0o700)
            project.mkdir(mode=0o700)
            child_env = {'HOME': str(home), 'CODEX_HOME': str(home), 'PATH': '/usr/bin:/bin',
                         'LANG': 'C.UTF-8', 'RUST_LOG': 'warn'}
            evidence['version'] = subprocess.check_output([codex, '--version'], cwd=project, env=child_env, text=True).strip()
            assert evidence['version'] == 'codex-cli 0.170.0'
            (project / 'fixture.txt').write_text('before\n')
            (project / 'smoke.sh').write_text('set -eu\ntest "$(cat fixture.txt)" = after\nprintf "stock-stdio-test-ok\\n" > proof.txt\ncat proof.txt\n')
            with http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeModel) as model:
                model.evidence, model.worker, model.project, model.requests = evidence, None, project, 0
                port = model.server_port
                (home / 'environments.toml').write_text(
                    f'default = "fixture"\ninclude_local = false\n[[environments]]\nid = "fixture"\n'
                    f'program = {json.dumps(str(codex))}\nargs = ["exec-server", "--listen", "stdio"]\n'
                    f'cwd = {json.dumps(str(project))}\n')
                (home / 'config.toml').write_text(
                    f'model_provider = "offline-fixture"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n'
                    f'[model_providers.offline-fixture]\nname = "Offline fixture"\n'
                    f'base_url = "http://127.0.0.1:{port}/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n'
                    f'[analytics]\nenabled = false\n'
                    f'[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n'
                    f'[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n')
                listener = threading.Thread(target=model.serve_forever, daemon=True)
                listener.start()
                argv = [str(codex), 'app-server', '--listen', 'stdio://']
                evidence['app_server_command'] = argv
                evidence['exec_server_arguments'] = ['exec-server', '--listen', 'stdio']
                with (out / 'app-server.stderr').open('w') as diagnostic:
                    process = subprocess.Popen(argv, cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=diagnostic, text=True, env=child_env)
                    model.app_pid = process.pid
                    evidence['app_server_pid'] = process.pid
                    messages = queue.Queue()
                    reader = threading.Thread(target=read_messages, args=(process.stdout, messages), daemon=True)
                    reader.start()
                    try:
                        deadline = time.monotonic() + 60
                        request(process, messages, 1, 'initialize', {'clientInfo': {'name': 'stdio-positive-fixture',
                               'version': '1'}, 'capabilities': {'experimentalApi': True}}, deadline)
                        send(process, {'method': 'initialized'})
                        evidence['stdio_child_before_thread'] = stdio_workers(process.pid)
                        assert not evidence['stdio_child_before_thread']
                        info = request(process, messages, 4, 'environment/info', {'environmentId': 'fixture'}, deadline)
                        evidence['environment_info'] = info
                        evidence['direct_child_commands'] = [[os.fsdecode(arg) for arg in cmdline(pid)]
                                                              for pid in child_ids(process.pid)]
                        thread = request(process, messages, 2, 'thread/start', {'cwd': str(project), 'model': 'gpt-5.4',
                                         'approvalPolicy': 'never', 'sandbox': 'workspace-write'}, deadline)['thread']['id']
                        evidence['thread_started'] = True
                        request(process, messages, 3, 'turn/start', {'threadId': thread, 'input': [{'type': 'text',
                                'text': 'Read fixture.txt, replace before with after, and run smoke.sh.',
                                'text_elements': []}]}, deadline)
                        while True:
                            event = next_message(messages, deadline)
                            if 'id' in event and 'method' in event:
                                raise RuntimeError(f'Unexpected App Server request: {event["method"]}')
                            if event.get('method') == 'turn/completed':
                                evidence['turn_status'] = event['params']['turn']['status']
                                evidence['turn_error'] = event['params']['turn'].get('error')
                                break
                        assert evidence['turn_status'] == 'completed', evidence['turn_error']
                        assert evidence['witnessed_stages'] == ['read', 'edit', 'test']
                        assert (project / 'fixture.txt').read_text() == 'after\n'
                        assert (project / 'proof.txt').read_text() == 'stock-stdio-test-ok\n'
                        evidence['checkout_verified'] = True
                    finally:
                        evidence['fake_model_requests'] = model.requests
                        workers = stdio_workers(process.pid)
                        observed = model.worker or (workers[0] if len(workers) == 1 else None)
                        evidence['stdio_child_pid'] = observed
                        evidence['stdio_child_listeners'] = bound_listeners(observed) if observed else None
                        process.stdin.close()
                        try:
                            process.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            evidence['forced_app_server_cleanup'] = True
                            process.terminate()
                            process.wait(timeout=5)
                        evidence['app_server_exit'] = process.returncode
                        if observed:
                            limit = time.monotonic() + 8
                            while time.monotonic() < limit and Path(f'/proc/{observed}').exists():
                                time.sleep(.05)
                            evidence['stdio_child_exited_on_disconnect'] = not Path(f'/proc/{observed}').exists()
                        model.shutdown()
                        listener.join(timeout=3)
    except Exception as error:
        evidence['failure'] = f'{type(error).__name__}: {error}'
    evidence['passed'] = ('failure' not in evidence and evidence.get('checkout_verified') is True
        and evidence.get('stdio_child_exited_on_disconnect') is True and evidence.get('stdio_child_listeners') == []
        and evidence.get('app_server_exit') == 0 and not evidence.get('forced_app_server_cleanup'))
    (out / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence, indent=2))
    return 0 if evidence['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
