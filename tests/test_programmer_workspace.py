import asyncio
import io
import tempfile
from types import SimpleNamespace
from pathlib import Path
import socket
import ssl
import subprocess
import time
import struct
import sys
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_browser
import project_workspace as workspace
from project_executor import sandbox_argv


class PackageRelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = 'api.github.com'
        self.request = b'GET /repos/fixture/project/zipball/main HTTP/1.1\r\nHost: api.github.com\r\n\r\n'
        self.resolve = self.enterContext(patch.object(asyncio.get_running_loop(), 'getaddrinfo', new_callable=AsyncMock))
        self.resolve.return_value = [(None, None, None, None, ('1.1.1.1', 443))]
        self.connect = self.enterContext(patch.object(asyncio, 'open_connection', new_callable=AsyncMock))
        self.upstream = AsyncMock()
        self.remote = MagicMock(drain=AsyncMock())
        self.connect.return_value = self.upstream, self.remote
        self.client = MagicMock(drain=AsyncMock())
        self.trust = object()

    async def fetch(self):
        reader = asyncio.StreamReader()
        reader.feed_data(self.request)
        reader.feed_eof()
        await workspace.fetch_package(reader, self.client, self.host, self.trust)

    def check_error(self, status):
        self.client.write.assert_called_once_with(
            b'HTTP/1.1 ' + status + b'\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')

    async def test_pre_response_errors_have_fixed_status_and_no_exception_text(self):
        for target, failure, status in [
                (self.resolve, socket.gaierror('private'), b'502 DevStack DNS'),
                (self.connect, ConnectionRefusedError('private'), b'502 DevStack connect'),
                (self.connect, ssl.SSLError('private'), b'502 DevStack TLS'),
                (self.connect, TimeoutError('private'), b'504 DevStack connect'),
                (self.remote.drain, BrokenPipeError('private'), b'502 DevStack send'),
                (self.upstream.read, TimeoutError('private'), b'504 DevStack receive'),
                (self.upstream.read, ConnectionResetError('private'), b'502 DevStack receive'),
                (self.upstream.read, [b''], b'502 DevStack empty response')]:
            with self.subTest(status=status):
                self.client.reset_mock()
                self.remote.reset_mock()
                target.side_effect = failure
                await self.fetch()
                target.side_effect = None
                self.check_error(status)
                self.assertEqual(self.remote.close.call_count, int(target is self.remote.drain or target is self.upstream.read))

    async def test_local_refusal_is_not_a_retryable_gateway_error(self):
        self.resolve.return_value = [(None, None, None, None, ('127.0.0.1', 443))]
        await self.fetch()
        self.check_error(b'400 DevStack address rejected')
        self.connect.assert_not_awaited()

    async def test_bad_request_still_returns_forbidden_without_contacting_origin(self):
        self.request = self.request.replace(b'GET ', b'POST ')
        await self.fetch()
        self.check_error(b'403 Forbidden')
        self.resolve.assert_not_awaited()

    async def test_busy_relay_does_not_start_another_fetch(self):
        full, release = asyncio.Event(), asyncio.Event()

        async def hold(*args):
            if fetch.await_count == 128:
                full.set()
            await release.wait()

        async def start(connected, **kwargs):
            async def run():
                async with asyncio.TaskGroup() as group:
                    for _ in range(128):
                        group.create_task(connected(None, MagicMock()))
                    await asyncio.wait_for(full.wait(), 2)
                    try:
                        await asyncio.wait_for(connected(None, self.client), 2)
                        self.check_error(b'503 DevStack busy')
                        self.client.close.assert_called_once()
                        self.assertEqual(fetch.await_count, 128)
                    finally:
                        release.set()
            return SimpleNamespace(serve_forever=run)

        with (patch.object(workspace, 'fetch_package', side_effect=hold) as fetch,
              patch.object(ssl, 'create_default_context'), patch.object(asyncio, 'start_server', new=start)):
            await workspace.serve([(None, self.host, None)], package=True)

    async def test_real_response_is_forwarded_unchanged_including_error_status(self):
        chunks = [b'HTTP/1.1 429 Too Many Requests\r\nContent-Length: 4\r\n\r\n', b'wait']
        self.upstream.read.side_effect = [*chunks, b'']
        await self.fetch()
        self.connect.assert_awaited_once_with('1.1.1.1', 443, ssl=self.trust, server_hostname=self.host)
        self.assertEqual([call.args[0] for call in self.client.write.call_args_list], chunks)
        self.remote.close.assert_called_once()

    async def test_mid_response_timeout_never_appends_an_error_to_the_archive(self):
        prefix = b'HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\npart'
        self.upstream.read.side_effect = [prefix, TimeoutError('private')]
        with self.assertRaises(TimeoutError):
            await self.fetch()
        self.client.write.assert_called_once_with(prefix)
        self.remote.close.assert_called_once()


class WorkspaceTests(unittest.TestCase):
    def test_private_mail_fixture_uses_in_memory_storage_without_changing_ordinary_mail(self):
        with patch('project_workspace.open', mock_open()), patch('project_workspace.subprocess.Popen') as spawn:
            workspace.start_private_mail(in_memory=True)
            self.assertIn(':memory:', spawn.call_args.args[0])
            self.assertEqual(spawn.call_args.kwargs['cwd'], '/tmp')
            workspace.start_private_mail()
            self.assertIn('/tmp/mailpit.db', spawn.call_args.args[0])
            self.assertIsNone(spawn.call_args.kwargs['cwd'])

    def test_native_inbox_requires_both_private_listeners_and_live_mailpit(self):
        with patch.object(workspace, 'start_private_mail') as spawn, patch('socket.create_connection') as connect:
            spawn.return_value.poll.return_value = None
            workspace.start_native_mail()
            spawn.assert_called_once_with(in_memory=True)
            self.assertEqual([c.args[0] for c in connect.call_args_list],
                             [('127.0.0.1', 1025), ('127.0.0.1', 8025)])
            spawn.return_value.poll.side_effect = [None, 1]
            connect.side_effect = [MagicMock(), OSError('mail unavailable')]
            with self.assertRaisesRegex(ValueError, 'Mailpit'):
                workspace.start_native_mail()
        self.assertNotIn('MAIL_', workspace.laravel_router(private_inbox=False))
        self.assertIn('smtp://127.0.0.1:1025', workspace.laravel_router(private_inbox=True))

    def test_private_mail_reads_only_the_message_sent_through_local_capture(self):
        sent = []
        with patch('project_workspace.start_private_mail'), patch('smtplib.SMTP') as smtp, \
                patch('project_workspace.http.client.HTTPConnection') as api:
            transport = smtp.return_value
            transport.send_message.side_effect = lambda message, *_: sent.append(message)
            response = api.return_value.getresponse.return_value = MagicMock()
            response.__enter__.return_value = response
            response.status = 200
            response.read.side_effect = lambda _: sent[-1].as_bytes().replace(b'\n', b'\r\n')
            workspace.start_private_mail.return_value.poll.return_value = None
            workspace.verify_private_test_message()
            workspace.start_private_mail.assert_called_once_with(in_memory=True)
            smtp.assert_called_once_with('127.0.0.1', 1025, local_hostname='localhost', timeout=1)
            transport.send_message.assert_called_once_with(
                sent[0], 'paperclip-fixture@sender.invalid', ['private-inbox@recipient.invalid'])
            api.assert_called_once_with('127.0.0.1', 8025, timeout=2)
            api.return_value.request.assert_called_once_with('GET', '/api/v1/message/latest/raw')
            response.read.side_effect = lambda _: sent[0].as_bytes()
            with self.assertRaisesRegex(ValueError, 'did not match the exact message'):
                workspace.verify_private_test_message()

    def test_developer_argv_refuses_the_host_network(self):
        with patch('project_executor.os.stat'), patch('project_executor.os.path.samestat', return_value=True):
            with self.assertRaisesRegex(ValueError, 'own network namespace'):
                sandbox_argv(3, None, None, None, {'profile': 'developer', 'argv': ['/bin/sh']})

    def test_browser_unit_uses_its_session_identity_and_private_endpoint(self):
        session = SimpleNamespace(session_id='00' * 16, unit='devstack-executor-session-fixture.service')
        with tempfile.TemporaryDirectory() as directory, \
                patch('project_browser.pwd.getpwnam', side_effect=KeyError), \
                patch('project_browser.grp.getgrnam', side_effect=KeyError), \
                patch('project_browser.subprocess.run') as run:
            def publish_socket(*args, **kwargs):
                path = Path(directory, 'browser-channel/endpoint/control.sock')
                with socket.socket(socket.AF_UNIX) as listener:
                    listener.bind(str(path))
                    path.chmod(0o666)
            run.side_effect = publish_socket
            endpoint = project_browser.start_browser(session, Path(directory), 'owned.test', '/tools', 4)
            args = run.call_args.args[0]
            self.assertIn('--property=DynamicUser=yes', args)
            self.assertIn('--property=User=dsb-' + 'a' * 26, args)
            self.assertIn('--property=BindsTo=' + session.unit, args)
            self.assertIn('--property=After=' + session.unit, args)
            self.assertIn('--property=BindPaths=' + str(endpoint) + ':/run/browser', args)
            self.assertEqual(endpoint.parent.stat().st_mode & 0o777, 0o700)
            self.assertIn('--property=RuntimeMaxSec=1800s', args)
            native = Path(directory) / 'native'
            native.mkdir()
            directory = str(native)
            project_browser.start_browser(session, native, 'owned.test', '/tools', 4, native=True)
            args = run.call_args.args[0]
            self.assertIn('--property=RuntimeMaxSec=infinity', args)
            self.assertIn('--property=BindsTo=' + session.unit, args)
            self.assertIn('--property=After=' + session.unit, args)
            self.assertIn('--property=KillMode=control-group', args)

    def test_browser_availability_requires_tools_and_the_supported_protected_chrome_package(self):
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory) / 'tools'
            chrome = Path(directory) / 'chrome/chrome'
            chrome.parent.mkdir()
            chrome.touch()
            metadata = release / 'playwright/node_modules/playwright/package.json'
            metadata.parent.mkdir(parents=True)
            with patch.object(project_browser, 'CHROME', chrome), \
                    patch.object(project_browser, 'protected_parents') as parents, \
                    patch.object(project_browser, 'protected_control') as protection, \
                    patch.object(project_browser.subprocess, 'run') as dpkg:
                self.assertFalse(project_browser.available(None))
                self.assertFalse(project_browser.available(release))
                dpkg.assert_not_called()
                metadata.touch()
                dpkg.return_value.stdout = f'other-chrome: {chrome}'
                self.assertFalse(project_browser.available(release))
                dpkg.return_value.stdout = f'google-chrome-stable: {chrome}'
                self.assertTrue(project_browser.available(release))
                parents.assert_any_call(metadata)
                protection.assert_any_call(metadata, directory=False)
                protection.side_effect = ValueError('Unprotected package')
                self.assertFalse(project_browser.available(release))

    def test_package_destination_requires_only_public_unicast_answers(self):
        # DNS policy only. No network connection is attempted.
        for answers in ([], ['127.0.0.1'], ['1.1.1.1', '10.0.0.1'], ['169.254.1.1'], ['224.0.0.1']):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                workspace.package_address(answers)
        self.assertEqual(workspace.package_address(['1.1.1.1']), '1.1.1.1')

    def test_package_relay_reconstructs_only_the_approved_origin(self):
        name = 'repo.packagist.org'
        request = workspace.package_request(
            b'GET /packages.json HTTP/1.1\r\nHost: repo.packagist.org\r\n'
            b'X-Unused: discard\r\nAccept: application/json\r\n\r\n', name)
        self.assertIn(b'Host: repo.packagist.org\r\n', request)
        self.assertIn(b'Accept: application/json\r\n', request)
        self.assertNotIn(b'X-Unused', request)
        for header in (b'Host: neighbor.test', b'Host: repo.packagist.org\r\nHost: neighbor.test'):
            with self.assertRaises(ValueError):
                workspace.package_request(b'GET / HTTP/1.1\r\n' + header + b'\r\n\r\n', name)

    def test_github_relay_only_admits_anonymous_package_archives(self):
        origins = {'api.github.com': '/repos/fixture/project/zipball/' + 'a' * 40,
                   'codeload.github.com': '/fixture/project/legacy.zip/' + 'a' * 40}
        for host, valid in origins.items():
            def request(path, extra=''):
                return f'GET {path} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n'.encode()
            self.assertIn(valid.encode(), workspace.package_request(request(valid), host))
            for invalid in (request('/repos/fixture/project'), request(valid + '?access_token=fixture'),
                            request(valid, 'Authorization: Bearer fixture\r\n'),
                            request(valid, 'Cookie: fixture=yes\r\n')):
                with self.subTest(host=host, request=invalid), self.assertRaises(ValueError):
                    workspace.package_request(invalid, host)

    def test_session_package_leaf_authenticates_a_private_listener(self):
        name = 'repo.packagist.org'
        with tempfile.TemporaryDirectory() as temp:
            pem, contexts = workspace.package_contexts(Path(temp))
            self.assertFalse(list(Path(temp).iterdir()))
            leaf = Path(temp, 'session.pem')
            leaf.write_text(pem)
            # Verify with a future clock without changing the host or trusting
            # any additional root. Each authorized package origin must work.
            for host in workspace.PACKAGE_HOSTS:
                subprocess.run(['/usr/bin/openssl', 'verify', '-attime', str(int(time.time()) + 26 * 3600),
                                '-trusted', str(leaf), '-purpose', 'sslserver', '-verify_hostname', host,
                                str(leaf)], check=True, capture_output=True)
            self.assertNotIn('PRIVATE KEY', pem)
            self.assertNotEqual(pem, workspace.package_contexts(Path(temp))[0])
        trust = ssl.create_default_context(cadata=pem)
        client, server = socket.socketpair()
        def respond():
            with contexts[name].wrap_socket(server, server_side=True) as peer:
                peer.sendall(b'fixture')
        thread = threading.Thread(target=respond)
        thread.start()
        with trust.wrap_socket(client, server_hostname=name) as peer:
            self.assertEqual(peer.recv(7), b'fixture')
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_command_gets_pipes_and_cannot_write_the_terminal_protocol(self):
        script = ("import os,stat,sys; "
                  "assert all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in range(3)); "
                  "sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(23)")
        client, worker = socket.socketpair()
        with client, worker, client.makefile('rb') as stream:
            client.sendall(b'shell input')
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(workspace.execute(worker, [sys.executable, '-I', '-c', script]), 23)
            length = int.from_bytes(workspace.receive(stream, 4), 'big')
            self.assertEqual(workspace.receive(stream, length), b'shell input')

    def test_stream_relays_binary_output_and_exit_code(self):
        client, worker = socket.socketpair()

        def respond():
            with worker, worker.makefile('rb') as stream:
                length = int.from_bytes(workspace.receive(stream, 4), 'big')
                request = workspace.receive(stream, length)
                worker.sendall(struct.pack('!I', length) + request + struct.pack('!Ii', 0, 17))

        thread = threading.Thread(target=respond)
        thread.start()
        payload = b'with a NUL\0and newline\n'
        with client, patch.object(workspace.os, 'read', return_value=b''), \
                patch.object(workspace.sys, 'stdout') as out:
            out.buffer = io.BytesIO()
            self.assertEqual(workspace.stream_terminal(client, payload), 17)
            self.assertEqual(out.buffer.getvalue(), payload)
        thread.join(1)
        self.assertFalse(thread.is_alive())
