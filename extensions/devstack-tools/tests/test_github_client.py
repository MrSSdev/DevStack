"""Real git and gh using an offline Unix relay and a disposable bare repository."""
import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import socketserver
import subprocess as sp
import sys
import tempfile
import threading
import unittest

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME / 'github'))
import client
import github_relay
import github_transport


AUTH = {'project': 'b' * 32, 'secret': 'c' * 64}
REPO = '/example-team/source'
REMOTE = 'https://github.com' + REPO + '.git'


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        asyncio.run(self.answer())

    async def answer(self):
        reader, writer = await asyncio.open_unix_connection(sock=self.request.dup())
        try:
            grant = json.loads(await reader.readline())
            header = await reader.readuntil(b'\r\n\r\n')
            method, path, headers, body = await github_relay._request(reader, writer, grant['host'], header)
            self.server.calls.append((grant, header.lower(), headers, body))
            try:
                github_transport.classify(grant['host'], method, path, body, {'example-team/source': 11})
                code, media, reply = self.response(grant, method, path, body)
            except ValueError:
                code, media, reply = 403, 'application/json', b'{"message":"project denied"}'
            writer.write((f'HTTP/1.1 {code} Result\r\nContent-Type: {media}\r\n'
                          f'Content-Length: {len(reply)}\r\nConnection: close\r\n\r\n').encode() + reply)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    def response(self, grant, method, path, body):
        if grant['host'] in ('api.github.com', 'uploads.github.com'):
            return 200, 'application/json', json.dumps({'name': 'source', 'method': method}).encode()
        else:
            assert path.startswith(REPO + '.git/')
            service = 'receive-pack' if 'git-receive-pack' in path else 'upload-pack'
            args = ['/usr/bin/git', service, '--stateless-rpc']
            if method == 'GET':
                message = f'# service=git-{service}\n'.encode()
                reply = f'{len(message)+4:04x}'.encode() + message + b'0000'
                args.append('--advertise-refs')
                content = f'application/x-git-{service}-advertisement'
            else:
                reply = b''
                content = f'application/x-git-{service}-result'
            reply += sp.check_output([*args, str(self.server.repository)], input=body,
                                     env=self.server.env, stderr=sp.PIPE, timeout=5)
        return 200, content, reply


class ClientTest(unittest.TestCase):
    def test_scoped_connect(self):
        def connect(host='github.com', password='once', extra=''):
            token = base64.b64encode(('local:' + password).encode()).decode()
            return (f'CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\nProxy-Authorization: Basic '
                    f'{token}\r\n{extra}\r\n').encode()
        self.assertEqual(client.destination(connect(), 'once'), 'github.com')
        for raw in (connect('other.test'), connect('github.com.invalid'), connect(password='x'),
                    connect(extra='Host: github.com:443\r\n'), connect(extra='Content-Length: 1\r\n')):
            with self.assertRaises(ValueError):
                client.destination(raw, 'once')

    def test_cli_rejects_unsafe_inputs(self):
        for args in (['api', '--hostname', 'other.test', '/repos/a/b'], ['api', '--input', 'file', 'repos/a/b'],
                     ['api', '--paginate', '/repos/a/b/issues'],
                     ['api', 'repos/a/b', '-F', 'text=@file'], ['api', 'https://example.test/repos/a/b']):
            with self.assertRaises(ValueError):
                client.check_gh(args)
        for args in (['-c', 'credential.helper=bad', 'clone', REMOTE], ['clone', '--config', 'foo', REMOTE],
                     ['clone', 'git@github.com:x/y'], ['fetch', 'ext::bad'], ['push', '--exec', '/bin/false'],
                     ['clone', '-u', 'bad', REMOTE]):
            with self.assertRaises(ValueError):
                client.check_git(args, client.ENV)

    def test_scoped_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'project.json'
            file.write_text(json.dumps(AUTH))
            file.chmod(0o644)
            with self.assertRaises(ValueError):
                client.credential(file)
            file.chmod(0o440)
            with self.assertRaises(ValueError):
                client.credential(file)
            file.chmod(0o400)
            self.assertEqual(client.credential(file), AUTH)
            link = Path(tmp) / 'alias'
            link.symlink_to(file)
            with self.assertRaises(OSError):
                client.credential(link)
            link.unlink()
            os.link(file, link)
            with self.assertRaises(ValueError):
                client.credential(file)


class OfflineCliTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.auth = self.home / 'cap.json'
        self.auth.write_text(json.dumps(AUTH))
        self.auth.chmod(0o600)
        sock = str(self.home / 'relay.sock')
        self.server = socketserver.ThreadingUnixStreamServer(sock, Handler)
        self.server.calls = []
        self.server.repository = self.home / 'upstream.git'
        self.server.env = dict(client.ENV, HOME=str(self.home), GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.cli = ['/usr/bin/python3', '-ISB', str(HOME / 'github/client.py'),
                    '--credential', str(self.auth), '--socket', sock, '--']

    def command(self, *args, cwd=None, status=0, payload=b''):
        env = dict(self.server.env, GH_TOKEN='private-operator', HTTPS_PROXY='http://invalid.local:1',
                   NO_PROXY='github.com', GIT_TRACE='1', GIT_CONFIG_COUNT='1',
                   GIT_CONFIG_KEY_0='credential.helper', GIT_CONFIG_VALUE_0='!exit 1', TMPDIR=str(self.home))
        result = sp.run([*self.cli, *args], env=env, cwd=cwd or self.home, capture_output=True, input=payload, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(AUTH['secret'].encode(), result.stdout + result.stderr)
        self.assertNotIn(b'private-operator', result.stdout + result.stderr)
        self.assertEqual(list(self.home.glob('dsg-*')), [])
        for grant, raw, headers, _ in self.server.calls:
            self.assertEqual(grant, dict(AUTH, host=grant['host']))
            self.assertIn(b'host: ' + grant['host'].encode(), raw)
            self.assertNotIn(b'private-operator', raw)
            self.assertNotIn(b'proxy-authorization', raw)
            self.assertNotIn(AUTH['secret'].encode(), raw)
            self.assertNotIn('Authorization', headers)
        return result.stdout

    @unittest.skipUnless(shutil.which('gh'), 'gh not installed on this runner')
    def test_gh(self):
        payload = b'{"title":"test"}'
        out = self.command('gh', 'api', 'repos' + REPO + '/issues', '--input', '-', '--jq', '.method', payload=payload)
        self.assertEqual(out.strip(), b'POST')
        self.assertEqual(self.server.calls[-1][-1], payload)
        self.command('gh', 'api', '-X', 'PATCH', '/repos' + REPO + '/issues/1', '-f', 'state=closed')
        self.assertEqual(json.loads(self.server.calls[-1][-1]), {'state': 'closed'})
        self.command('gh', 'api', '/repos/other-team/denied', status=1)
        self.assertEqual(len(self.server.calls), 3)

    @unittest.skipUnless(shutil.which('gh'), 'gh not installed on this runner')
    def test_release_asset(self):
        data = b'\x00\xffasset'
        endpoint = 'https://uploads.github.com/repos' + REPO + '/releases/123/assets?name=example.bin'
        self.command('gh', 'api', endpoint, '--input', '-', payload=data)
        grant, _, headers, payload = self.server.calls[-1]
        self.assertEqual(grant['host'], 'uploads.github.com')
        self.assertEqual(headers['Content-Type'], 'application/octet-stream')
        self.assertEqual(payload, data)

    def git(self, cwd, *args):
        return sp.check_output(['/usr/bin/git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.test', *args],
                               env=self.server.env, cwd=cwd, stderr=sp.PIPE, timeout=10).strip()

    def test_git(self):
        src, dst = self.home / 'author', self.home / 'reader'
        self.git(self.home, 'init', '--bare', '-b', 'main', self.server.repository)
        self.git(self.home, 'init', '-b', 'main', src)
        self.git(src, 'commit', '--allow-empty', '-m', 'first')
        self.git(src, 'push', self.server.repository, 'main')
        self.command('git', 'clone', REMOTE, dst.name)
        self.assertEqual(self.git(dst, 'remote', 'get-url', 'origin'), REMOTE.encode())
        self.assertEqual(self.git(dst, 'rev-parse', 'HEAD'), self.git(src, 'rev-parse', 'HEAD'))
        self.git(src, 'commit', '--allow-empty', '-m', 'next')
        self.git(src, 'push', self.server.repository, 'main')
        self.command('git', 'fetch', 'origin', cwd=dst)
        self.command('git', 'pull', '--ff-only', 'origin', 'main', cwd=dst)
        self.assertEqual(self.git(dst, 'rev-parse', 'HEAD'), self.git(src, 'rev-parse', 'HEAD'))
        linked = self.home / 'linked'
        self.git(dst, 'worktree', 'add', '-b', 'review', linked)
        self.git(linked, 'commit', '--allow-empty', '-m', 'review')
        self.git(linked, 'tag', 'test-tag')
        self.command('git', 'push', 'origin', 'HEAD:refs/heads/review', 'refs/tags/test-tag', cwd=linked)
        for ref in ('review', 'test-tag'):
            self.assertEqual(self.git(self.server.repository, 'rev-parse', ref), self.git(linked, 'rev-parse', 'HEAD'))
        self.assertTrue(all(call[0]['host'] == 'github.com' for call in self.server.calls))
        self.assertNotIn(b'local:', (dst / '.git' / 'config').read_bytes())
        count = len(self.server.calls)
        self.git(dst, 'config', 'remote.origin.proxy', '')
        self.command('git', 'fetch', 'origin', cwd=dst, status=2)
        self.assertEqual(len(self.server.calls), count)
