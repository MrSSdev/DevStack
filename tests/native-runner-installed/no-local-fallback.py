"""Stock App Server regression for loss of one disposable execution stream."""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
from threading import Thread
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'daemon'))
from paperclip_native_exec import app_environment, relay_arguments


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"models":[]}')

    def do_POST(self):
        size = int(self.headers['Content-Length'])
        assert 0 < size < 256000 and self.headers.get('Authorization') is None
        request = json.loads(self.rfile.read(size))
        previous = [entry for entry in request['input'] if entry['type'] == 'function_call_output']
        if self.server.try_operation and not previous:
            item = {'type': 'function_call', 'name': 'exec_command', 'call_id': 'ordinary-write',
                    'arguments': json.dumps({'cmd': 'touch ordinary-marker', 'login': False,
                                             'workdir': str(self.server.workspace)})}
        else:
            if previous:
                self.server.output = str(previous[-1].get('output'))
            item = {'type': 'message', 'id': 'message', 'role': 'assistant',
                    'content': [{'type': 'output_text', 'text': 'Synthetic response'}]}
        response = {'id': 'fixture-response'}
        events = [{'type': 'response.created', 'response': response},
                  {'type': 'response.output_item.done', 'item': item},
                  {'type': 'response.completed', 'response': {**response, 'usage': {
                      'input_tokens': 0, 'input_tokens_details': None, 'output_tokens': 0,
                      'output_tokens_details': None, 'total_tokens': 0}}}]
        data = ''.join(f'data: {json.dumps(event)}\n\n' for event in events).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class App:
    def __init__(self, process):
        self.process = process
        self.reader = selectors.DefaultSelector()
        self.reader.register(process.stdout, selectors.EVENT_READ)
        self.data = bytearray()
        self.calls = 0

    def read(self, deadline):
        while b'\n' not in self.data:
            if not self.reader.select(max(0, deadline - time.monotonic())):
                raise TimeoutError('Stock App Server response timed out')
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                raise EOFError('Stock App Server exited')
            self.data.extend(data)
        line, rest = self.data.split(b'\n', 1)
        self.data = bytearray(rest)
        return json.loads(line)

    def call(self, method, params):
        self.calls += 1
        self.send(method, params, id=self.calls)
        deadline = time.monotonic() + 12
        while (message := self.read(deadline)).get('id') != self.calls:
            pass
        return message

    def send(self, method, params=None, **fields):
        value = {**fields, 'method': method}
        if params is not None:
            value['params'] = params
        self.process.stdin.write(json.dumps(value).encode() + b'\n')
        self.process.stdin.flush()

    def turn(self, thread_id, text):
        response = self.call('turn/start', {'threadId': thread_id, 'input': [{'type': 'text', 'text': text}]})
        if 'error' in response:
            return response
        turn_id = response['result']['turn']['id']
        deadline = time.monotonic() + 12
        while True:
            message = self.read(deadline)
            if message.get('method') == 'turn/completed' and message['params']['turn']['id'] == turn_id:
                return message


def run(codex, *, disconnected):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='native-closed-env-')))
        private = root / 'codex'
        private.mkdir(mode=0o700)
        model = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), Model))
        model.try_operation = not disconnected
        model.output = None
        model.workspace = root
        Thread(target=model.serve_forever, daemon=True).start()
        stack.callback(model.shutdown)
        (private / 'config.toml').write_text(
            'model_provider = "synthetic"\nmodel = "disposable"\nweb_search = "disabled"\n'
            'check_for_update_on_startup = false\nallow_login_shell = false\nproject_doc_max_bytes = 0\n'
            '[model_providers.synthetic]\nname = "Local fixture"\n'
            f'base_url = "http://127.0.0.1:{model.server_port}/v1"\nwire_api = "responses"\n'
            'requires_openai_auth = false\n[analytics]\nenabled = false\n'
            '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n')
        # Test-only relay: allow a real quiet handshake once, then make the
        # stream unavailable permanently. Never run a successful tool here.
        launcher = root / 'once.py'
        launch = root / 'remote-pid'
        launcher.write_text(
            'import os, sys\n'
            "with open(sys.argv[2], 'x') as state:\n"
            '    state.write(str(os.getpid()))\n'
            "os.execv(sys.argv[1], [sys.argv[1], 'exec-server', '--listen', 'stdio'])\n")
        if not disconnected:
            launch.write_text('unavailable')
        endpoint = root / 'native-exec.sock'
        production = app_environment(endpoint)
        (private / 'environments.toml').write_text(production.replace(
            json.dumps(relay_arguments(endpoint)[1:]),
            json.dumps(['-I', '-S', str(launcher), str(codex), str(launch)]), 1))
        with subprocess.Popen([str(codex), 'app-server', '--stdio'], cwd=root,
                              env={'HOME': str(root), 'CODEX_HOME': str(private), 'PATH': '/usr/bin:/bin'},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            app = App(child)
            try:
                assert 'result' in app.call('initialize', {'clientInfo': {'name': 'fixture', 'version': '1'},
                                                          'capabilities': {'experimentalApi': True}})
                app.send('initialized')
                assert app.call('environment/status', {'environmentId': 'local'})['result']['status'] == 'unknown'
                # The capability deliberately allows the harmless operation in
                # this disposable test directory. No real project is mounted.
                opened = app.call('thread/start', {'cwd': str(root), 'model': 'disposable',
                                                    'approvalPolicy': 'never', 'sandbox': 'danger-full-access'})
                if 'error' in opened:
                    assert not disconnected, opened
                    assert not (root / 'ordinary-marker').exists()
                    return
                thread_id = opened['result']['thread']['id']
                if disconnected:
                    quiet = app.turn(thread_id, 'Use no tools. Reply with the synthetic response.')
                    assert quiet['params']['turn']['status'] == 'completed', quiet
                    assert app.call('environment/status', {'environmentId': 'devstack'})['result']['status'] == 'ready'
                    os.kill(int(launch.read_text()), signal.SIGTERM)
                    deadline = time.monotonic() + 4
                    while time.monotonic() < deadline:
                        state = app.call('environment/status', {'environmentId': 'devstack'})['result']['status']
                        if state != 'ready':
                            break
                        time.sleep(.03)
                    assert state != 'ready'
                    model.try_operation = True
                result = app.turn(thread_id, 'Create the disposable ordinary marker.')
                assert not (root / 'ordinary-marker').exists()
                refusal = ('exec-server transport disconnected' if disconnected else
                           'No usable execution environment is available')
                if 'error' not in result:
                    assert (result['params']['turn']['status'] in ('failed', 'interrupted') or
                            model.output and refusal in model.output), (result, model.output)
            finally:
                app.reader.close()
                child.stdin.close()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=3)


if __name__ == '__main__':
    for disconnected in (False, True):
        run(Path(sys.argv[1]).resolve(strict=True), disconnected=disconnected)
        print('PASS no local execution after stream loss' if disconnected else 'PASS no local execution without an initial stream')
