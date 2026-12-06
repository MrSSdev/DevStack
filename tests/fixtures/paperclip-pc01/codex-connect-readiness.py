"""Disposable compatibility check for stock App Server through standard Squid."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import select
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

from websockets.sync.server import serve


HOST = 'codex-connect.invalid'
PROXY = ('127.0.0.1', 43148)
HTTPS_PORT, WSS_PORT = 43149, 43150
MARKER = 'Synthetic CONNECT ready.'


def events():
    response = {'id': 'pc01-connect-response'}
    return (
        {'type': 'response.created', 'response': response},
        {'type': 'response.output_item.done', 'item': {'type': 'message', 'role': 'assistant',
         'id': 'fixture-message', 'content': [{'type': 'output_text', 'text': MARKER}]}},
        {'type': 'response.completed', 'response': {**response, 'usage': {
            'input_tokens': 0, 'input_tokens_details': None, 'output_tokens': 0,
            'output_tokens_details': None, 'total_tokens': 0}}},
    )


class HttpsOrigin(BaseHTTPRequestHandler):
    received = threading.Event()

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.split('?', 1)[0] == '/v1/models':
            self.reply(b'{"models":[]}', 'application/json')
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.split('?', 1)[0] != '/v1/responses':
            self.send_error(404)
            return
        size = int(self.headers['Content-Length'])
        assert 0 < size <= 512 * 1024 and json.loads(self.rfile.read(size))['model'] == 'gpt-5.4'
        self.received.set()
        self.reply(''.join(f'data: {json.dumps(event)}\n\n' for event in events()).encode(), 'text/event-stream')

    def reply(self, data, content_type):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Wire:
    def __init__(self, process):
        self.process = process
        self.pending = b''
        self.deadline = time.monotonic() + 32
        self.request_id = 0

    def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b'\n')

    def receive(self):
        while b'\n' not in self.pending:
            ready, _, _ = select.select([self.process.stdout], [], [], max(0, self.deadline - time.monotonic()))
            assert ready, 'Timed out waiting for stock App Server'
            block = os.read(self.process.stdout.fileno(), 65536)
            assert block and len(self.pending) + len(block) <= 1024 * 1024, 'Invalid App Server frame'
            self.pending += block
        line, self.pending = self.pending.split(b'\n', 1)
        return json.loads(line)

    def request(self, method, params):
        self.request_id += 1
        self.send({'id': self.request_id, 'method': method, 'params': params})
        while True:
            message = self.receive()
            if message.get('id') == self.request_id:
                assert 'result' in message, f'Stock App Server rejected {method}'
                return message['result']

    def canary(self, directory):
        self.request('initialize', {'clientInfo': {'name': 'pc01-connect-fixture', 'version': '1'}})
        self.send({'method': 'initialized'})
        thread = self.request('thread/start', {'cwd': str(directory), 'model': 'gpt-5.4',
                              'approvalPolicy': 'never', 'sandbox': 'read-only', 'ephemeral': True})['thread']['id']
        turn = self.request('turn/start', {'threadId': thread, 'input': [
            {'type': 'text', 'text': 'Return the synthetic readiness marker.', 'text_elements': []},
        ]})['turn']['id']
        observed = False
        while True:
            message = self.receive()
            if message.get('method') == 'error':
                params = message.get('params', {})
                info = params.get('error', {}).get('codexErrorInfo')
                error_type = info if isinstance(info, str) and info.isalnum() else 'structured'
                print(f'Synthetic App Server error category={error_type} retry={params.get("willRetry") is True}',
                      flush=True)
            if message.get('method') == 'item/completed':
                params = message['params']
                if params['item']['type'] == 'agentMessage':
                    assert (params['threadId'], params['turnId'], params['item']['text']) == (thread, turn, MARKER)
                    observed = True
            if message.get('method') == 'turn/completed':
                params = message['params']
                assert (params['threadId'], params['turn']['id'], params['turn']['status']) == (thread, turn, 'completed'), (
                    'Synthetic stock turn failed to complete')
                assert observed, 'Stock App Server returned no synthetic marker'
                return


def app(codex, directory, certificate, identity, *, websocket=False):
    port = WSS_PORT if websocket else HTTPS_PORT
    home = directory / ('wss' if websocket else 'https')
    home.mkdir(mode=0o700)
    os.chown(home, *identity)
    (home / 'config.toml').write_text(
        'model_provider = "offline-connect"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n'
        '[model_providers.offline-connect]\nname = "Offline CONNECT"\n'
        f'base_url = "https://{HOST}:{port}/v1"\nwire_api = "responses"\n'
        f'supports_websockets = {json.dumps(websocket)}\nrequires_openai_auth = false\n'
        '[analytics]\nenabled = false\n[history]\npersistence = "none"\n'
        '[features]\nhooks = false\napps = false\nplugins = false\n', encoding='utf-8')
    environment = {'HOME': str(home), 'CODEX_HOME': str(home), 'PATH': '/usr/bin:/bin',
                   'HTTPS_PROXY': f'http://{PROXY[0]}:{PROXY[1]}', 'CODEX_CA_CERTIFICATE': str(certificate)}
    with subprocess.Popen([codex, 'app-server', '--listen', 'stdio://'], cwd=home, env=environment,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          bufsize=0, user=identity[0], group=identity[1], extra_groups=[]) as process:
        try:
            print(f'Start stock App Server fixture for {"WSS" if websocket else "HTTPS"}', flush=True)
            Wire(process).canary(home)
            process.stdin.close()
            assert process.wait(timeout=4) == 0
        finally:
            if process.poll() is None:
                process.kill()


def start_proxy(directory):
    proxy = pwd.getpwnam('proxy')
    state = directory / 'squid'
    state.mkdir(mode=0o700)
    os.chown(state, proxy.pw_uid, proxy.pw_gid)
    hosts = directory / 'hosts'
    hosts.write_text(f'127.0.0.1 {HOST}\n', encoding='ascii')
    config = directory / 'squid.conf'
    config.write_text(
        f'http_port {PROXY[0]}:{PROXY[1]}\nvisible_hostname {HOST}\n'
        f'hosts_file {hosts}\ndns_nameservers 127.0.0.1\n'
        f'pid_filename {state}/squid.pid\ncache_log {state}/cache.log\n'
        f'access_log stdio:{state}/access.log\ncache deny all\nlogfile_rotate 0\nshutdown_lifetime 1 seconds\n'
        f'acl fixture_name dstdomain -n {HOST}\nacl fixture_ports port {HTTPS_PORT} {WSS_PORT}\n'
        'http_access allow CONNECT fixture_name fixture_ports\nhttp_access deny all\n', encoding='ascii')
    return subprocess.Popen(['/usr/sbin/squid', '-N', '-f', config], cwd=state,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={'PATH': '/usr/bin:/bin'}, user=proxy.pw_uid, group=proxy.pw_gid, extra_groups=[])


def control_request(cert):
    control = subprocess.run(['/usr/bin/curl', '-q', '--fail', '--silent', '--show-error', '--max-time', '6',
                              '--proxy', f'http://{PROXY[0]}:{PROXY[1]}', '--noproxy', '', '--cacert', str(cert),
                              f'https://{HOST}:{HTTPS_PORT}/v1/models'], env={'PATH': '/usr/bin:/bin'},
                             capture_output=True, timeout=8)
    print(f'Synthetic HTTPS control status={control.returncode}', flush=True)
    assert control.returncode == 0 and json.loads(control.stdout) == {'models': []}, (
        'Synthetic TLS control through Squid did not reach the origin')


def access_records(directory):
    log = directory / 'squid/access.log'
    if not log.exists():
        return []
    records = []
    for row in log.read_text().splitlines():
        fields = row.split()
        if len(fields) >= 9 and fields[5] == 'CONNECT' and fields[6] in {
                f'{HOST}:{HTTPS_PORT}', f'{HOST}:{WSS_PORT}', f'blocked.invalid:{HTTPS_PORT}'}:
            records.append((fields[3], fields[6]))
    return records


def main(codex, uid, gid):
    assert os.geteuid() == 0 and uid > 0 and gid > 0
    assert not os.path.samestat(os.stat('/proc/self/ns/net'), os.stat('/proc/1/ns/net'))
    subprocess.run(['/usr/sbin/ip', 'link', 'set', 'dev', 'lo', 'up'], check=True, timeout=3)
    assert [name for _, name in socket.if_nameindex()] == ['lo']
    wss_received = threading.Event()

    def wss(peer):
        assert peer.request.path.split('?', 1)[0] == '/v1/responses'
        request = json.loads(peer.recv(timeout=8))
        assert request['type'] == 'response.create' and request['model'] == 'gpt-5.4'
        wss_received.set()
        for event in events():
            peer.send(json.dumps(event))

    with tempfile.TemporaryDirectory(prefix='pc01-connect-') as location:
        directory = Path(location)
        directory.chmod(0o755)
        key, cert = directory / 'key.pem', directory / 'cert.pem'
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'ec', '-noenc', '-days', '1',
                        '-pkeyopt', 'ec_paramgen_curve:P-256', '-subj', f'/CN={HOST}', '-addext',
                        f'subjectAltName=DNS:{HOST}', '-out', cert, '-keyout', key], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        with ThreadingHTTPServer(('127.0.0.1', HTTPS_PORT), HttpsOrigin) as https, \
                serve(wss, '127.0.0.1', WSS_PORT, ssl=tls, open_timeout=4, ping_interval=None) as websocket:
            https.socket = tls.wrap_socket(https.socket, server_side=True)
            threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (https, websocket)]
            for thread in threads:
                thread.start()
            proxy = start_proxy(directory)
            try:
                startup = time.monotonic() + 8
                while True:
                    try:
                        with socket.create_connection(PROXY, timeout=0.25):
                            break
                    except ConnectionRefusedError:
                        assert proxy.poll() is None and time.monotonic() < startup, 'Stock Squid did not start'
                        time.sleep(0.05)
                control_request(cert)
                app(codex, directory, cert, (uid, gid))
                assert HttpsOrigin.received.is_set(), 'No synthetic HTTPS request reached the origin'
                app(codex, directory, cert, (uid, gid), websocket=True)
                assert wss_received.is_set(), 'No synthetic WSS request reached the origin'
                client = http.client.HTTPConnection(*PROXY, timeout=4)
                try:
                    client.request('CONNECT', f'blocked.invalid:{HTTPS_PORT}')
                    assert client.getresponse().status == 403, 'Squid did not deny the unlisted synthetic name'
                finally:
                    client.close()
            finally:
                try:
                    proxy.terminate()
                    try:
                        proxy.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proxy.kill()
                        proxy.wait(timeout=3)
                        raise
                finally:
                    https.shutdown()
                    websocket.shutdown()
                    for thread in threads:
                        thread.join(timeout=3)
                    print(json.dumps({'synthetic_connect_records': access_records(directory),
                                      'stock_https_reached_origin': HttpsOrigin.received.is_set(),
                                      'stock_wss_reached_origin': wss_received.is_set()}), flush=True)
        access = access_records(directory)
        assert access.count(('TCP_TUNNEL/200', f'{HOST}:{HTTPS_PORT}')) >= 2, 'No stock HTTPS tunnel evidence'
        assert ('TCP_TUNNEL/200', f'{HOST}:{WSS_PORT}') in access, 'No stock WSS tunnel evidence'
        print('PASS stock Codex HTTPS and WSS through Squid, with denied unlisted synthetic destination', flush=True)


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
