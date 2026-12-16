"""Contract coverage for the staged DevStack browser vhost and PHP front door."""
import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PANEL_TEMPLATE = ROOT / 'scripts/devstack-browser-local-nginx.conf'
PHP = shutil.which('php')


class BrowserVhostTests(unittest.TestCase):
    def test_github_return_goes_directly_to_php_without_query_logging(self):
        template = PANEL_TEMPLATE.read_text(encoding='utf-8')
        callback = template.split('location = /api/github/callback {', 1)[1].split('}', 1)[0]
        for directive in ('access_log off;', 'error_log /dev/null emerg;', 'include fastcgi_params;',
                          'fastcgi_param SCRIPT_FILENAME /opt/devstack/public/index.php;',
                          'fastcgi_pass unix:/run/php/devstack-manager.sock;'):
            self.assertIn(directive, callback)
        self.assertNotIn('try_files', callback)
        self.assertIn('fastcgi_param DEVSTACK_GITHUB_CALLBACK_PRIVATE 1;', template)

    def test_exact_local_server_and_private_protocol_separation(self):
        template = PANEL_TEMPLATE.read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'^\s*listen (.*);$', template, re.M),
                         ['127.0.0.1:80', '127.0.0.1:443 ssl'])
        self.assertEqual(re.findall(r'^\s*server_name (.*);$', template, re.M),
                         ['devstack.local', 'devstack.local'])
        self.assertIn('if ($ssl_server_name != devstack.local) { return 421; }', template)
        self.assertIn('if ($http_host != devstack.local) { return 421; }', template)
        self.assertIn('location ^~ /api/runner/ { return 404; }', template)
        self.assertNotIn('devstack-paperclip-native', template)
        self.assertIn('fastcgi_pass unix:/run/php/devstack-manager.sock;', template)
        self.assertIn('ssl_certificate /etc/devstack/certs/devstack.local.pem;', template)
        self.assertNotIn('panel-local.webmanifest', template)
        manifest = json.loads((ROOT / 'frontend/public/manifest.webmanifest').read_text())
        self.assertEqual(manifest['id'], '/')
        self.assertEqual(manifest['protocol_handlers'],
                         [{'protocol': 'web+devstack', 'url': '/#/protocol?uri=%s'}])

    @unittest.skipUnless(PHP, 'PHP CLI required for the real HTTP entrypoint')
    def test_real_php_entrypoint_accepts_exact_browser_origins_only(self):
        # Supply the server-selected FastCGI facts in an isolated php -S fixture.
        # This tests the real backend entry point; it is not Nginx/TLS acceptance.
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            router = sandbox / 'browser-router.php'
            router.write_text("""<?php
$_SERVER['HTTPS'] = 'on';
$_SERVER['SERVER_NAME'] = $_SERVER['HTTP_X_FIXTURE_VHOST'] ?? 'devstack.local';
require getenv('DEVSTACK_TEST_INDEX');
""", encoding='utf-8')
            with socket.socket() as reserve:
                reserve.bind(('127.0.0.1', 0))
                port = reserve.getsockname()[1]
            env = dict(os.environ, DEVSTACK_TEST_INDEX=str(ROOT / 'backend/public/index.php'))
            with (sandbox / 'php.log').open('wb') as log:
                server = subprocess.Popen(
                    [PHP, '-d', f'session.save_path={sandbox}', '-S', f'127.0.0.1:{port}', str(router)],
                    env=env, stdout=log, stderr=log,
                )
                try:
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            with socket.create_connection(('127.0.0.1', port), timeout=0.1):
                                break
                        except OSError:
                            if server.poll() is not None or time.monotonic() >= deadline:
                                self.fail((sandbox / 'php.log').read_text())
                            time.sleep(0.03)

                    def request(method, path, host, vhost, given=None, csrf=None, cookie=None):
                        headers = {'Host': host, 'X-Fixture-Vhost': vhost}
                        if given is not None:
                            headers['Origin'] = given
                        if csrf is not None:
                            headers['X-CSRF-Token'] = csrf
                        if cookie is not None:
                            headers['Cookie'] = cookie
                        body = None
                        if method == 'POST':
                            headers['Content-Type'] = 'application/json'
                            body = '{}'
                        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                        try:
                            connection.request(method, path, body=body, headers=headers)
                            response = connection.getresponse()
                            return response.status, response.headers, response.read()
                        finally:
                            connection.close()

                    self.assertEqual(request('GET', '/api/session', 'devstack.local', 'devstack.test')[0], 421)
                    self.assertEqual(request('GET', '/api/session', 'paperclip.local', 'devstack.local')[0], 421)
                    self.assertEqual(request('GET', '/', 'devstack.test', 'devstack.test')[0], 421)
                    self.assertEqual(request('GET', '/api/session', 'devstack.test', 'devstack.test')[0], 421)
                    host = 'devstack.local'
                    status, headers, body = request('GET', '/api/session', host, host)
                    self.assertEqual(status, 200, body)
                    self.assertIn(f'frame-src https://{host}/api/mail/message/', headers['Content-Security-Policy'])
                    cookie = SimpleCookie(headers['Set-Cookie'])['DEVSTACKSESSID']
                    self.assertTrue(cookie['secure'])
                    self.assertTrue(cookie['httponly'])
                    self.assertEqual(cookie['domain'], '')
                    self.assertEqual(cookie['samesite'], 'Strict')
                    token = json.loads(body)['csrf']
                    name = f'{cookie.key}={cookie.value}'
                    endpoint = '/api/panel-origin-fixture-unrecognized'
                    self.assertIn(request('POST', endpoint, host, host, f'https://{host}', token, name)[0],
                                  (401, 404))
                    self.assertEqual(request('POST', endpoint, host, host, 'https://devstack.test', token, name)[0], 403)
                    self.assertEqual(request('POST', endpoint, host, host, f'https://{host}', 'wrong', name)[0], 403)
                    second = request('GET', '/api/session', host, host)[2]
                    self.assertNotEqual(json.loads(second)['csrf'], token)
                finally:
                    server.terminate()
                    try:
                        server.wait(3)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(3)


if __name__ == '__main__':
    unittest.main()
