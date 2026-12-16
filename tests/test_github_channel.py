"""Local fixtures only. No project, systemd unit or GitHub account is used."""
import asyncio
from contextlib import contextmanager, ExitStack, nullcontext
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import github_channel as channel
import paperclip_native_exec as native
import project_registered_executor as registered
import project_workspace as workspace


SCOPE = {'session_id': 'a' * 32, 'slug': 'demo', 'revision': 'b' * 32,
         'run_id': 'a68c3201-64e0-4bdb-b6fe-dba55784017d',
         'repositories': {'team/site': 101, 'team/docs': 202}}


class PrivatePair(unittest.TestCase):
    def setUp(self):
        self.active = []
        self.closed = []
        self.app = SimpleNamespace(token=self.token)
        self.authorize = Mock(return_value=self.app)

    @contextmanager
    def token(self, repo, *, write):
        self.active.append((repo, write))
        try:
            yield 'fixture'
        finally:
            self.closed.append(self.active.pop())

    @contextmanager
    def pair(self):
        helper, trusted = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        server = threading.Thread(target=channel._serve, args=(trusted, SCOPE, self.authorize), daemon=True)
        server.start()
        try:
            yield channel._Session(helper, SCOPE['repositories'])
        finally:
            helper.close()
            server.join(2)
            self.assertFalse(server.is_alive())
            self.assertFalse(self.active)

    def test_check_open_recheck_close_and_early_failure(self):
        with self.pair() as session:
            self.assertTrue(session.authorize(101, True))
            with self.assertRaises(RuntimeError), session.installation.token(101, write=True) as ticket:
                self.assertEqual(ticket, 'fixture')
                self.assertTrue(session.authorize(101, True))
                raise RuntimeError('client closed')
            self.assertEqual([call.args for call in self.authorize.call_args_list], [(SCOPE, 101, True)] * 3)
            with session.installation.token(202, write=False):
                self.assertEqual(self.active, [(202, False)])
        self.assertEqual(self.closed, [(101, True), (202, False)])

    def test_denial_at_open_and_stale_permissions(self):
        self.authorize.side_effect = [PermissionError('DEVSTACK AWAITING APPROVAL'), self.app,
                                      PermissionError(), self.app, PermissionError()]
        with self.pair() as session:
            with self.assertRaisesRegex(PermissionError, 'DEVSTACK AWAITING APPROVAL'):
                session.authorize(101, True)
            self.assertTrue(session.authorize(101, True))
            with self.assertRaises(PermissionError), session.installation.token(101, write=True):
                self.fail('unexpected credential')
            self.assertFalse(self.active)
            with self.assertRaises(PermissionError), session.installation.token(202, write=False):
                session.authorize(202, False)
        self.assertEqual(self.closed, [(202, False)])

    def test_invalid_operation_unknown_id_and_mixed_scope_end_the_channel(self):
        for invalid in (b'bad', channel._REQUEST.pack(b'O', 1, 101) + b'x',
                        channel._REQUEST.pack(b'C', 2, 101), channel._REQUEST.pack(b'Z', 0, 101),
                        channel._REQUEST.pack(b'X', 0, 101), channel._REQUEST.pack(b'O', 1, 303)):
            with self.pair() as session:
                session._sock.settimeout(1)
                session._sock.send(invalid)
                self.assertEqual(session._sock.recv(32), b'')
        self.authorize.assert_not_called()
        for operation, repo, write in ((b'O', 101, True), (b'X', 202, True), (b'C', 101, False)):
            with self.pair() as session:
                session._call(b'O', 101, True)
                with self.assertRaises(OSError):
                    session._call(operation, repo, write)
        self.assertEqual(self.closed, [(101, True)] * 3)

    def test_real_private_fork_has_no_inherited_descriptors_and_retires_on_eof(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryFile() as unneeded:
            audit = Path(temp, 'retired')
            inherited = os.fstat(unneeded.fileno())
            processes = []

            def fork():
                pid = os.fork()
                processes.append(pid)
                return pid

            @contextmanager
            def token(repo, *, write):
                try:
                    yield 'fixture'
                finally:
                    audit.write_text(f'{repo} {write}')

            def approve(scope, repo, write):
                try:
                    current = os.fstat(unneeded.fileno())
                except OSError:
                    pass
                else:
                    if os.path.samestat(current, inherited):
                        raise PermissionError
                return SimpleNamespace(token=token)

            # Only the test's UID check is simulated. Both processes keep
            # their actual identity, and only the synthetic app is imported.
            limited = SimpleNamespace(geteuid=lambda: 0, fork=fork, _exit=os._exit)
            with (patch.object(channel, 'os', limited),
                  patch.dict(sys.modules, {'github_projects': SimpleNamespace(authorize=approve)})):
                session = channel.start(SCOPE)
            try:
                self.assertFalse(session._sock.get_inheritable())
                self.assertFalse(session._sock.getsockname())
                self.assertEqual(session._call(b'O', 101, False), 'fixture')
            finally:
                session._sock.close()
                self.assertEqual(os.waitpid(processes[0], 0)[1], 0)
            self.assertEqual(audit.read_text(), '101 False')


class NativeWorkspace(unittest.TestCase):
    def test_only_exact_native_writable_session_can_receive_scope(self):
        marker = {'mode': native.MODE, 'paperclip_binding': 'c' * 64, 'run_id': SCOPE['run_id']}
        request = dict(profile='developer', project_id='d' * 32, session_id=SCOPE['session_id'])
        session = SimpleNamespace(session_id=SCOPE['session_id'], request=lambda: request)
        binding = dict(services=[], routing=('demo.test', False), path='/projects/demo', request=request.copy())
        private = (session, Path('/fixture'), binding, 'tools', 7)
        with ExitStack() as stack:
            fd = stack.enter_context(open(os.devnull, 'rb')).fileno()
            network = stack.enter_context(patch.object(workspace, 'prepare_network', return_value=(None, 'leaf')))
            build = stack.enter_context(patch.object(workspace, 'workspace_args', return_value=[]))
            stack.enter_context(patch.object(native, 'checkout_mounts', return_value=[]))
            options = dict(readonly=False, marker=marker, workspace=private, github=SCOPE)
            for change in (dict(readonly=True), dict(workspace=None), dict(tool_endpoint='/fixture'), dict(mariadb_fd=3),
                           dict(marker=dict(marker, native_chat=True)), dict(marker={'mode': native.MODE}),
                           dict(github=dict(SCOPE, session_id='f' * 32)), dict(github=dict(SCOPE, slug='other')),
                           dict(github=dict(SCOPE, repositories={})), dict(github=dict(SCOPE, revision='bad')),
                           dict(github=dict(SCOPE, extra='unknown')), dict(github=dict(SCOPE, repositories={'a/b': True}))):
                with self.assertRaises(ValueError):
                    native.prepare_checkout(stack, fd, 'identity', **(options | change))
            network.assert_not_called()
            request['profile'] = 'read-only'
            with self.assertRaises(ValueError):
                native.prepare_checkout(stack, fd, 'identity', **options)
            request['profile'] = 'developer'
            launch = native.prepare_checkout(stack, fd, 'identity', **options)
            self.assertTrue(callable(launch))
            self.assertIs(network.call_args.kwargs['github'], SCOPE)
            self.assertFalse(network.call_args.kwargs['dependencies'])
            self.assertIs(build.call_args.kwargs['github'], True)
            self.assertNotIn(SCOPE['revision'], repr(build.call_args))

    def test_registered_checkout_github_alone_or_with_only_mariadb(self):
        project = 'd' * 32
        request = dict(profile='developer', project_id=project, session_id=SCOPE['session_id'])
        marker = dict(mode=native.MODE, paperclip_binding='c' * 64, cap_revision='e' * 32, run_id=SCOPE['run_id'])
        work = Path('/fixture')
        session = SimpleNamespace(session_id=SCOPE['session_id'], request=lambda: request, record=work)
        for services in ([], ['mariadb']):
            with self.subTest(services=services), ExitStack() as stack:
                root = stack.enter_context(open(os.devnull, 'rb')).fileno()
                database = stack.enter_context(socket.socket(socket.AF_UNIX))
                binding = dict(path='/projects/demo', services=services, routing=('demo.test', False), request=request)
                if services:
                    binding['database_owner'] = 'reserved'
                cap = dict(profile='developer', binding=marker['paperclip_binding'], revision=marker['cap_revision'],
                           services=services, draining=False)
                core = Mock()
                core._paperclip_isolated_database_selection.return_value = {'reservation_id': 'reserved'}
                core._isolated_mariadb_pin.return_value = nullcontext((database.fileno(), 'fixture'))
                stack.enter_context(patch.object(registered, 'installed_core', return_value=core))
                stack.enter_context(patch.object(registered, 'checkout_binding',
                    side_effect=lambda *_: nullcontext((root, binding, 'identity'))))
                stack.enter_context(patch.object(registered, 'PinnedProject', return_value=nullcontext(SimpleNamespace(fds=[]))))
                stack.enter_context(patch.object(registered, 'validate_shared_tree'))
                stack.enter_context(patch.object(registered, 'mapped_view', return_value=root))
                stack.enter_context(patch('paperclip_pc01.require_worker_window'))
                stack.enter_context(patch('github_projects.scope_for', return_value=SCOPE))
                stack.enter_context(patch('paperclip_project_cap.read', return_value=cap))
                stack.enter_context(patch('paperclip_project_cap.require_dependencies',
                                          return_value=nullcontext(('tools', 7))))
                stack.enter_context(patch.object(native, 'checkout_mounts',
                    side_effect=lambda _, fd: native.mariadb_mounts(fd) if fd is not None else ()))
                network = stack.enter_context(patch.object(workspace, 'prepare_network', return_value=(None, 'leaf')))
                build = stack.enter_context(patch.object(workspace, 'workspace_args', return_value=[]))
                launch = registered.launch_checkout(session, work, binding, 6, paperclip=marker, resources=stack)
                self.assertTrue(callable(launch))
                network.assert_called_once_with('identity', 'demo', 'demo.test', 7, work, browser=False,
                                                dependencies=False, github=SCOPE)
                self.assertIs(build.call_args.kwargs['github'], True)
                self.assertFalse(build.call_args.kwargs['private_mail'])
                self.assertEqual('/run/mysqld/mysqld.sock' in build.call_args.kwargs['native_mounts'], bool(services))

    def test_exact_tls_origins_and_environment(self):
        self.assertEqual(workspace.service_hosts(False, False), {})
        self.assertEqual(workspace.service_hosts(True, False), workspace.PACKAGE_HOSTS)
        github = workspace.service_hosts(False, True)
        self.assertEqual(set(github), {'github.com', 'api.github.com', 'uploads.github.com'})
        combined = workspace.service_hosts(True, True)
        self.assertEqual(combined, workspace.PACKAGE_HOSTS | github)
        self.assertEqual(len(combined), len(set(combined.values())))
        with tempfile.TemporaryDirectory() as temp:
            cert, contexts = workspace.package_contexts(Path(temp), github)
            self.assertEqual(set(contexts), set(github))
            self.assertNotIn('PRIVATE KEY', cert)
            self.assertFalse(list(Path(temp).iterdir()))
        for services in ([], ['dependencies']):
            binding = dict(services=services, routing=('demo.test', False))
            with (patch('project_isolation_preflight.protected_parents'),
                  patch('project_isolation_preflight.protected_control'),
                  patch('project_executor.sandbox_argv') as build, patch('project_executor.socket_filter', return_value=8),
                  patch.object(workspace, 'file_data', return_value='7') as files,
                  patch.object(workspace.os, 'open', return_value=9)):
                workspace.workspace_args(SimpleNamespace(fds=[]), 1, SimpleNamespace(runtime=(100, 100)),
                    binding, Path('/fixture/releases/release-12345678'), cert, native_mounts=[],
                    private_mail=False, github=True)
            extra = build.call_args.kwargs['extra_mounts']
            self.assertNotIn('GH_TOKEN', extra)
            for name, contents in workspace.GH_CONFIG.items():
                self.assertEqual(extra[extra.index('/tmp/home/.config/gh/' + name) - 2], '--ro-bind-data')
                self.assertIn(contents, [call.args[0] for call in files.call_args_list])
            hosts = next(call.args[0] for call in files.call_args_list if 'localhost' in call.args[0])
            self.assertIn(' github.com\n', hosts)
            self.assertEqual(' repo.packagist.org\n' in hosts, bool(services))
            self.assertEqual(hosts.count(' api.github.com\n'), 1)


class SharedListener(unittest.IsolatedAsyncioTestCase):
    async def serve(self, data, *, dependencies, action):
        async def start(connected, **_):
            async def run():
                async def client(header):
                    reader = asyncio.StreamReader()
                    reader.feed_data(header)
                    reader.feed_eof()
                    writer = MagicMock()
                    await connected(reader, writer)
                    writer.close.assert_called_once()
                await asyncio.gather(*(client(header) for header in data))
            return SimpleNamespace(serve_forever=run)

        with (patch('github_relay.forward', side_effect=action),
              patch.object(workspace, 'fetch_package', new_callable=AsyncMock) as fetch,
              patch.object(workspace.ssl, 'create_default_context'), patch.object(asyncio, 'start_server', new=start)):
            await workspace.serve([(None, 'api.github.com', None)], package=True, github=object(),
                                  dependencies=dependencies)
        return fetch

    async def test_only_anonymous_archives_use_existing_dependency_service(self):
        archive = b'GET /repos/team/site/zipball/main HTTP/1.1\r\nHost: api.github.com\r\n\r\n'
        guarded = archive[:-2] + b'Authorization: Bearer fixture\r\n\r\n'
        api = archive.replace(b'zipball/main', b'issues')
        for enabled in (False, True):
            action = AsyncMock()
            fetch = await self.serve([archive, guarded, api], dependencies=enabled, action=action)
            self.assertEqual(fetch.await_count, int(enabled))
            self.assertCountEqual([c.kwargs['header'] for c in action.await_args_list],
                                  [guarded, api] if enabled else [archive, guarded, api])

    async def test_buffered_requests_are_limited_separately(self):
        active = high = 0

        async def hold(*_, **kwargs):
            nonlocal active, high
            active += 1
            high = max(active, high)
            await asyncio.sleep(.01)
            active -= 1

        header = b'GET /repos/team/site HTTP/1.1\r\nHost: api.github.com\r\n\r\n'
        await self.serve([header] * 6, dependencies=False, action=hold)
        self.assertEqual(high, 2)
