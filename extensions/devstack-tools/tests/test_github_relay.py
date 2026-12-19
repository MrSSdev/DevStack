"""Use real HTTP parsing, in-memory streams and a synthetic installation."""
import asyncio
import base64
from contextlib import contextmanager
import http.client
import io
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
import github_relay as relay


GIT = 'github.com'
API = 'api.github.com'
UPLOAD = 'uploads.github.com'
ISSUES = '/repos/team/site/issues'
PUSH = '/team/site.git/git-receive-pack'
LOGS = '/repos/team/site/actions/jobs/42/logs'
LOG_HOST = 'pipelines.actions.githubusercontent.com'
SIGNED = 'https://' + LOG_HOST + '/logs/42?sig=private-url'
TOKEN = 'synthetic-installation-ticket'
BASIC = base64.b64encode(('x-access-token:' + TOKEN).encode())


class Writer(io.BytesIO):
    async def drain(self):
        pass


def reply(body=b'{}', status=200, headers='', method='GET'):
    raw = f'HTTP/1.1 {status} Status\r\n{headers}\r\n'.encode() + body
    response = http.client.HTTPResponse(Mock(makefile=lambda *_: io.BytesIO(raw)), method=method)
    response.begin()
    return response


class Relay(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.worker = []
        self.minted = []
        self.retired = []
        self.session = Mock(repositories={'team/site': 101, 'team/docs': 202})
        self.session.authorize.return_value = True
        self.session.installation.token = self.token
        self.connection = self.enterContext(patch.object(relay.http.client, 'HTTPSConnection'))
        self.client = self.connection.return_value
        self.client.getresponse.return_value = reply()

    @contextmanager
    def token(self, repo_id, *, write):
        self.worker.append(threading.get_ident())
        self.minted.append((repo_id, write))
        try:
            yield TOKEN
        finally:
            self.retired.append(repo_id)

    async def request(self, method='GET', target=ISSUES, *, host=API, headers='', body=b'', pre_read=False):
        reader, writer = asyncio.StreamReader(), Writer()
        header = f'{method} {target} HTTP/1.1\r\nHost: {host}\r\n{headers}\r\n'.encode()
        reader.feed_data((b'' if pre_read else header) + body)
        reader.feed_eof()
        await relay.forward(reader, writer, host, self.session, header=header if pre_read else None)
        result = writer.getvalue()
        for item in (TOKEN.encode(), BASIC, b'client-only', b'private-url', b'Location:', b'Set-Cookie:'):
            self.assertNotIn(item, result)
        return result

    async def test_authenticated_rest_uses_only_trusted_headers(self):
        self.client.getresponse.return_value = reply(b'{"number":7}', 201,
            'Set-Cookie: client-only\r\nLocation: https://untrusted.example\r\n')
        body = b'{"title":"Test"}'
        result = await self.request('POST', ISSUES, pre_read=True, body=body,
            headers=f'Content-Length: {len(body)}\r\nAuthorization: Bearer client-only\r\n'
                    'Cookie: client-only\r\nX-HTTP-Method-Override: DELETE\r\nUser-Agent: client-only\r\n')
        self.assertTrue(result.startswith(b'HTTP/1.1 201 '))
        self.assertTrue(result.endswith(b'{"number":7}'))
        self.assertEqual(self.minted, [(101, True)])
        self.assertEqual(self.retired, [101])
        self.assertNotEqual(self.worker, [threading.get_ident()])
        self.connection.assert_called_once_with(API, timeout=30)
        self.client.close.assert_called_once()
        call = self.client.request.call_args
        self.assertEqual((call.args, call.kwargs['body']), (('POST', ISSUES), body))
        headers = call.kwargs['headers']
        self.assertNotIn('client-only', repr(headers))
        self.assertNotIn('X-HTTP-Method-Override', headers)
        self.assertNotIn('Host', headers)
        self.assertEqual(headers['Authorization'], 'Bearer ' + TOKEN)
        self.assertEqual(headers['Content-Type'], 'application/json')

    async def test_gh_input_chunked_without_client_headers(self):
        headers = 'Transfer-Encoding: chunked\r\n'
        result = await self.request('POST', ISSUES, headers=headers, body=b'2\r\n{}\r\n0\r\n\r\n')
        self.assertIn(b'200 OK', result)
        self.assertEqual(self.client.request.call_args.kwargs['body'], b'{}')
        self.assertEqual(self.client.request.call_args.kwargs['headers']['Content-Type'], 'application/json')
        result = await self.request('POST', ISSUES, headers=headers, body=b'100001\r\n')
        self.assertIn(b'403 Forbidden', result)
        self.assertEqual(self.minted, [(101, True)])

    async def test_git_discovery_and_chunked_push(self):
        refs = await self.request('GET', '/team/site.git/info/refs?service=git-upload-pack',
                                  host=GIT, headers='Git-Protocol: version=2\r\n')
        self.assertIn(b'application/x-git-upload-pack-advertisement', refs)
        self.assertEqual(self.client.request.call_args.kwargs['headers']['Git-Protocol'], 'version=2')
        self.client.getresponse.return_value = reply(b'4\r\n0000\r\n0\r\n\r\n', headers='Transfer-Encoding: chunked\r\n')
        result = await self.request('POST', PUSH, host=GIT, body=b'3\r\nabc\r\n2\r\n\xff\0\r\n0\r\n\r\n',
                                    headers='Transfer-Encoding: chunked\r\nExpect: 100-continue\r\n')
        self.assertTrue(result.startswith(b'HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 '))
        self.assertTrue(result.endswith(b'\r\n\r\n0000'))
        self.assertIn(b'application/x-git-receive-pack-result', result)
        self.assertEqual(self.minted, [(101, False), (101, True)])
        self.assertEqual(self.retired, [101, 101])
        sent = self.client.request.call_args.kwargs
        self.assertEqual(sent['body'], b'abc\xff\0')
        self.assertNotIn('Transfer-Encoding', sent['headers'])
        self.assertEqual(sent['headers']['Authorization'], 'Basic ' + BASIC.decode())

    async def test_opaque_release_assets(self):
        result = await self.request('POST', '/repos/team/docs/releases/2/assets?name=asset.zip',
                                    host=UPLOAD, body=b'\0\xff', headers='Content-Length: 2\r\n')
        self.assertTrue(result.startswith(b'HTTP/1.1 200 '))
        self.assertEqual(self.minted, [(202, True)])
        self.assertEqual(self.client.request.call_args.kwargs['headers']['Content-Type'], 'application/octet-stream')

    async def test_reject_ambiguous_or_unapproved_before_minting(self):
        chunked = 'Transfer-Encoding: chunked\r\n'
        for host, path, headers, body in (
                (API, '/graphql', '', b''), (API, '/repos/team/other/issues', '', b''),
                (API, ISSUES, 'Host: github.com\r\n', b''), (API, ISSUES, ' Host: other\r\n', b''),
                (API, ISSUES, 'X-Field: abc\nHost: other\r\n', b''),
                (API, ISSUES, 'Content-Length: 2\r\ncontent-length: 2\r\n', b'{}'),
                (API, ISSUES, 'Content-Length: 2\r\n', b'{'), (API, ISSUES, 'Upgrade: websocket\r\n', b''),
                (API, ISSUES, 'Content-Encoding: gzip\r\n', b''), (API, ISSUES, chunked, b'0\r\n\r\n'),
                (GIT, PUSH, chunked + 'Content-Length: 0\r\n', b'0\r\n\r\n'),
                (GIT, PUSH, 'Transfer-Encoding: gzip, chunked\r\n', b'0\r\n\r\n'),
                (GIT, PUSH, 'Content-Length: 99999999\r\n', b''),
                (GIT, PUSH, chunked, b'0\r\nExtra: header\r\n\r\n'),
                (GIT, PUSH, chunked, b'0;extension\r\n\r\n'), (GIT, PUSH, chunked, b'1\r\na\n0\r\n\r\n'),
                (GIT, PUSH, chunked, b'ffffffff\r\n'), (GIT, PUSH, chunked, b'1\r\na\r\n1\r\n')):
            with self.subTest(path=path, header=headers, body=body):
                result = await self.request('POST', path, host=host, headers=headers, body=body)
                self.assertTrue(result.startswith(b'HTTP/1.1 403 '))
        self.assertFalse(self.minted)
        self.connection.assert_not_called()

    async def test_pending_decision_and_denial(self):
        self.session.authorize.side_effect = [PermissionError('DEVSTACK AWAITING APPROVAL'), False, 'allow']
        pending = await self.request('POST')
        self.assertIn(b'403 Forbidden', pending)
        self.assertIn(b'DEVSTACK AWAITING APPROVAL', pending)
        self.assertIn(b'DevStack Tools', pending)
        self.assertIn(b'tego projektu i repozytorium', pending)
        self.assertNotIn(b'git push', pending)
        for _ in range(2):
            rejected = await self.request('POST')
            self.assertIn(b'403 Forbidden', rejected)
            self.assertNotIn(b'AWAITING', rejected)
        self.assertFalse(self.minted)
        self.connection.assert_not_called()

    async def test_git_pending_guidance_is_limited_to_the_project_and_repository(self):
        self.session.authorize.side_effect = [PermissionError('DEVSTACK AWAITING APPROVAL'), PermissionError()]
        discovery = '/team/site.git/info/refs?service=git-receive-pack'
        pending = await self.request('GET', discovery, host=GIT)
        self.assertIn(b'403 Forbidden', pending)
        self.assertIn(b'Content-Type: text/plain', pending)
        self.assertIn(b'DEVSTACK AWAITING APPROVAL', pending)
        self.assertIn(b'tego projektu i repozytorium', pending)
        self.assertIn(b'git push --dry-run', pending)
        denied = await self.request('GET', discovery, host=GIT)
        self.assertNotIn(b'AWAITING', denied)
        self.assertNotIn(b'--dry-run', denied)
        self.assertFalse(self.minted)
        self.connection.assert_not_called()

    async def test_revocation_or_reassignment_during_setup(self):
        self.session.authorize.side_effect = [True, False]
        result = await self.request('POST')
        self.assertIn(b'403 Forbidden', result)
        self.session.authorize.side_effect = None
        self.client.connect.side_effect = lambda: self.session.repositories.update({'team/site': 303})
        self.assertIn(b'403 Forbidden', await self.request('POST'))
        self.assertEqual(self.retired, [101, 101])
        self.client.request.assert_not_called()

    async def test_write_after_dispatch_is_not_reported_as_pending_or_retried(self):
        self.session.authorize.side_effect = [True, True, PermissionError('DEVSTACK AWAITING APPROVAL')]
        result = await self.request('POST')
        self.assertIn(b'502 Bad Gateway', result)
        self.assertNotIn(b'AWAITING', result)
        self.client.request.assert_called_once()
        self.assertEqual(self.retired, [101])

    async def test_cumulative_chunk_and_response_limit(self):
        with patch.object(relay, '_MAX_DATA', 4):
            oversized = await self.request('POST', PUSH, host=GIT, headers='Transfer-Encoding: chunked\r\n',
                                           body=b'3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n')
            self.assertIn(b'403 Forbidden', oversized)
            self.assertFalse(self.minted)
            self.client.getresponse.return_value = reply(b'abcde')
            self.assertIn(b'502 Bad Gateway', await self.request())

    async def test_only_approved_logs_can_use_a_second_anonymous_get(self):
        self.client.getresponse.side_effect = [
            reply(b'', 302, f'Location: {SIGNED}\r\n'), reply(b'log text')]
        result = await self.request('GET', LOGS)
        self.assertTrue(result.endswith(b'log text'))
        self.assertEqual([call.args for call in self.connection.call_args_list], [(API,), (LOG_HOST,)])
        first, second = self.client.request.call_args_list
        self.assertIn('Authorization', first.kwargs['headers'])
        self.assertNotIn('Authorization', second.kwargs['headers'])
        self.assertEqual(second.args, ('GET', '/logs/42?sig=private-url'))
        self.assertEqual(self.retired, [101])

    async def test_actions_blob_log_only_accepts_a_read_only_https_download(self):
        blob = 'productionresultssa18.blob.core.windows.net'
        signed = f'https://{blob}/logs/42?sig=private-url&se=expiry&spr=https&sr=b&sp=r'
        for invalid in (signed.replace(blob, 'unrelated.blob.core.windows.net'),
                        signed.replace('sp=r', 'sp=rw'), signed.replace('spr=https', 'spr=http'),
                        signed + '&sig=duplicate'):
            self.client.getresponse.return_value = reply(b'', 302, f'Location: {invalid}\r\n')
            self.assertIn(b'502 Bad Gateway', await self.request('GET', LOGS))
        self.client.getresponse.side_effect = [
            reply(b'', 302, f'Location: {signed}\r\n'), reply(b'log text')]
        self.assertTrue((await self.request('GET', LOGS)).endswith(b'log text'))
        self.assertEqual(self.connection.call_args.args, (blob,))
        self.assertNotIn('Authorization', self.client.request.call_args.kwargs['headers'])

    async def test_forbidden_redirects_and_revoked_log_access(self):
        for path, target in ((ISSUES, SIGNED), (LOGS, SIGNED.replace('https:', 'http:')),
                             (LOGS, SIGNED.replace(LOG_HOST, LOG_HOST + '.example')),
                             (LOGS, SIGNED.replace(LOG_HOST, 'user@' + LOG_HOST)),
                             (LOGS, SIGNED + '#' + LOG_HOST), (LOGS, SIGNED + '\r\nLocation: ' + SIGNED)):
            self.client.getresponse.return_value = reply(b'', 302, f'Location: {target}\r\n')
            self.assertIn(b'502 Bad Gateway', await self.request('GET', path))
        self.assertTrue(all(call.args == (API,) for call in self.connection.call_args_list))
        self.client.getresponse.side_effect = [reply(b'', 302, f'Location: {SIGNED}\r\n') for _ in range(3)]
        self.assertIn(b'502 Bad Gateway', await self.request('GET', LOGS))
        self.session.authorize.side_effect = [True, True, False]
        self.client.request.reset_mock()
        self.assertIn(b'403 Forbidden', await self.request('GET', LOGS))
        self.client.request.assert_called_once()

    async def test_incomplete_oversized_and_sensitive_responses(self):
        for bad in (reply(TOKEN.encode()), reply(BASIC), reply(b'{}', headers='Content-Length: 99\r\n'),
                    reply(b'', headers='Content-Length: 99999999\r\n'),
                    reply(b'{}', headers='Content-Encoding: gzip\r\n'),
                    reply(b'{}', headers='Content-Length: 2\r\nContent-Length: 2\r\n')):
            self.client.getresponse.return_value = bad
            self.assertIn(b'502 Bad Gateway', await self.request())
        self.client.getresponse.return_value = reply(TOKEN.encode(), 422)
        self.assertIn(b'HTTP/1.1 422 ', await self.request())
        self.client.getresponse.side_effect = TimeoutError(TOKEN)
        self.assertIn(b'502 Bad Gateway', await self.request())
        self.assertEqual(len(self.minted), len(self.retired))

    async def test_cancellation_during_tls_setup_retires_token_and_prevents_late_write(self):
        ready = asyncio.Event()
        loop = asyncio.get_running_loop()
        release = threading.Event()

        def wait_for_cancel():
            loop.call_soon_threadsafe(ready.set)
            release.wait(5)

        self.client.connect.side_effect = wait_for_cancel
        task = asyncio.create_task(self.request('POST'))
        try:
            await asyncio.wait_for(ready.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.client.request.assert_not_called()
        self.assertEqual(self.retired, [101])
