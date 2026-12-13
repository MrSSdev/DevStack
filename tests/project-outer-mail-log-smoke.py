"""Run as an ordinary user with python3 -IB. All writes stay in disposable namespaces."""
import http.client
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import secrets
import socket
from socketserver import UnixStreamServer
import ssl
import subprocess
import sys
import threading
import time
from unittest.mock import patch


def check(ok, stage):
    if not ok:
        raise RuntimeError(stage)


def wsl_mask(usr):
    # A missing destination cannot be created inside the read-only /usr mount.
    return ['--tmpfs', '/usr/lib/wsl'] if (usr / 'lib/wsl').is_dir() else []


def exercise():
    check(os.getuid() == 61234 and socket.if_nameindex() == [(1, 'lo')], 'namespace')
    # Exercise both layouts on every runner inside the disposable tmpfs.
    sample = Path('/tmp/sample-usr')
    check(wsl_mask(sample) == [], 'plain Ubuntu layout')
    (sample / 'lib/wsl').mkdir(parents=True)
    check(wsl_mask(sample) == ['--tmpfs', '/usr/lib/wsl'], 'WSL layout')
    if Path('/usr/lib/wsl').is_dir():
        check(os.path.ismount('/usr/lib/wsl'), 'WSL mask')
    sys.path.insert(0, '/src/daemon')
    import devstackd as core

    Path('/etc/hosts').write_text('127.0.0.1 localhost visit.test neighbor.test\n')
    Path('/etc/devstack/certs').mkdir(parents=True)
    logs = Path('/var/log/nginx')
    logs.mkdir(parents=True)
    sites = ''
    endpoints = []
    for slug, key, mail in [('visit', 'a' * 32, True), ('neighbor', 'b' * 32, False)]:
        domain = slug + '.test'
        cert = '/etc/devstack/certs/' + slug
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=' + domain, '-addext', 'subjectAltName=DNS:' + domain,
                        '-keyout', cert + '-key.pem', '-out', cert + '.pem'], check=True,
                       capture_output=True, timeout=10)
        project = dict(domain=domain, path='/fixture/' + slug, local_mail=mail)
        with patch.object(core, 'config', return_value={'dev_user': 'fixture'}):
            sites += core.project_host_configs(slug, project, key)[1]
        endpoint = Path(f'/run/devstack-pilot-{key}-http/sockets/http.sock')
        endpoint.parent.mkdir(parents=True)
        endpoints.append(str(endpoint))

    sites = sites.replace('127.0.0.1:80;', '127.0.0.1:18080;').replace('127.0.0.1:443 ssl;', '127.0.0.1:18443 ssl;')
    Path('nginx.conf').write_text('''daemon off;
master_process off;
pid /tmp/nginx.pid;
error_log /var/log/nginx/error.log;
events {}
http {
    access_log /var/log/nginx/access.log combined;
    client_body_temp_path /tmp/body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
''' + sites + '}\n')

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.server.received.append((self.path, self.headers.get('Referer')))
            self.send_response(200)
            self.end_headers()

    def request(slug, path, headers, status):
        context = ssl.create_default_context(cafile=f'/etc/devstack/certs/{slug}.pem')
        client = http.client.HTTPSConnection(slug + '.test', 18443, context=context, timeout=3)
        try:
            client.request('GET', path, headers=headers)
            check(client.getresponse().status == status, 'HTTPS status')
        finally:
            client.close()

    markers = [secrets.token_hex(16) for _ in range(3)]
    path = '/' + markers[0] + '?test=' + markers[1]
    ref = 'https://visit.test/' + markers[2]
    with UnixStreamServer(endpoints[0], Backend) as visit, UnixStreamServer(endpoints[1], Backend) as neighbor:
        for server in (visit, neighbor):
            server.received = []
            threading.Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
        argv = ['nginx', '-p', '/tmp/', '-c', '/tmp/nginx.conf', '-e', '/var/log/nginx/error.log']
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as nginx:
            try:
                for _ in range(150):
                    if Path('nginx.pid').is_file():
                        break
                    time.sleep(.02)
                request('neighbor', '/control', {}, 200)
                redirect = http.client.HTTPConnection('visit.test', 18080, timeout=3)
                try:
                    redirect.request('GET', path, headers={'Referer': ref})
                    response = redirect.getresponse()
                    check(response.status == 308 and response.getheader('Location') == 'https://visit.test' + path,
                          'HTTP redirect')
                finally:
                    redirect.close()
                request('visit', path, {'Referer': ref}, 200)
                visit.shutdown()
                visit.server_close()
                request('visit', path, {'Referer': ref}, 502)
                request('neighbor', '/control', {}, 200)
                neighbor.shutdown()
                neighbor.server_close()
                request('neighbor', '/failure-control', {}, 502)
            finally:
                nginx.terminate()
                stdout, stderr = nginx.communicate(timeout=4)
                neighbor.shutdown()
        check(visit.received == [(path, ref)], 'private request')
        check(neighbor.received == [('/control', None)] * 2, 'neighbor requests')

    access = (logs / 'access.log').read_bytes()
    errors = logs / 'error.log'
    # Existing CI failure diagnostics read the global error file only.
    tail = subprocess.run(['tail', '-80', errors], capture_output=True, check=True, timeout=3)
    records = (logs / ('devstack_mail_' + 'a' * 32 + '.log')).read_bytes()
    captured = access + errors.read_bytes() + tail.stdout + tail.stderr + stdout + stderr + records
    check(not any(item.encode() in captured for item in markers), 'unexpected request data')
    check(b'GET /failure-control ' in tail.stdout, 'CI error log positive control')
    check(len(access.splitlines()) == 3 and access.count(b'GET /control ') == 2, 'shared log control')
    check([(f[1], f[4]) for f in map(bytes.split, records.splitlines())] ==
          [(b'308', b'-'), (b'200', b'200'), (b'502', b'502')], 'project and upstream status')


if __name__ == '__main__':
    if __file__ == '/test.py':
        try:
            exercise()
        except Exception as error:
            sys.exit('Failed: ' + (str(error) if type(error) is RuntimeError else type(error).__name__))
    else:
        check(os.getuid() != 0, 'ordinary user required')
        root = Path(__file__).resolve().parents[1]
        subprocess.run(['bwrap', '--unshare-all', '--uid', '61234', '--gid', '61234', '--cap-drop', 'ALL',
                        '--die-with-parent', '--new-session', '--clearenv', '--setenv', 'PATH', '/usr/sbin:/usr/bin',
                        '--ro-bind', '/usr', '/usr', *wsl_mask(Path('/usr')), '--symlink', 'usr/lib', '/lib',
                        '--symlink', 'usr/lib64', '/lib64', '--symlink', 'usr/bin', '/bin', '--proc', '/proc',
                        '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/run', '--chdir', '/tmp',
                        '--ro-bind', '/etc/ssl/openssl.cnf', '/etc/ssl/openssl.cnf',
                        '--ro-bind', root / 'daemon', '/src/daemon',
                        '--ro-bind', root / 'framework-installers/common.py', '/src/framework-installers/common.py',
                        '--ro-bind', Path(__file__).resolve(), '/test.py', '--', '/usr/bin/python3', '-IB', '/test.py'],
                       env={}, stdin=subprocess.DEVNULL, check=True, timeout=35)
        print('PASS: isolated mail HTTPS 200/502, upstream diagnostics, shared logs, CI tail and neighbor')
