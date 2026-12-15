import fcntl
import json
import os
import resource
import socket
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import ExitStack, closing, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import paperclip_native_exec as native


class NativeExecTransportTests(unittest.TestCase):
    def pair(self):
        worker, checkout = (self.enterContext(peer) for peer in socket.socketpair())
        for peer in (worker, checkout):
            peer.settimeout(2)
        return worker, checkout

    def test_only_the_fixed_environment_is_configured(self):
        path = Path('/run/native-runner/native-exec.sock')
        config = tomllib.loads(native.app_environment(path))
        self.assertEqual(config, {'default': 'devstack', 'include_local': False, 'environments': [{
            'id': 'devstack', 'program': '/usr/bin/python3',
            'args': ['-I', '-S', '/opt/devstack/daemon/paperclip_native_exec.py', '--receive', str(path)],
        }]})
        for endpoint in (None, 9, Path('native-exec.sock'), Path('/run/other.sock')):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                native.app_environment(endpoint)

    def test_ordinary_child_has_no_descriptor_and_dedicated_relay_gets_cloexec(self):
        app, worker = self.pair()
        sender, receiver = self.pair()
        expected = os.readlink(f'/proc/self/fd/{app.fileno()}')
        # Deliberately make the harmless source endpoint inheritable to
        # prove spawn closes even an inadvertently open caller descriptor.
        os.set_inheritable(app.fileno(), True)
        code = """
import os, subprocess, sys
def absent(fd, expected):
    try:
        return os.readlink('/proc/self/fd/' + fd) != expected
    except FileNotFoundError:
        return True
assert absent(*sys.argv[1:])
probe = "import os, sys; assert not os.path.exists('/proc/self/fd/' + sys.argv[1])"
subprocess.run([sys.executable, '-c', probe, sys.argv[1]], check=True)
"""
        child = native.spawn_runner([sys.executable, '-c', code, str(app.fileno()), expected],
                                    Path.cwd(), {'PATH': '/usr/bin:/bin'}, {})
        self.assertEqual(child.wait(timeout=3), 0)
        self.assertEqual(socket.send_fds(sender, [b'S'], [app.fileno()]), 1)
        with socket.socket(fileno=native.receive_app_descriptor(receiver)) as relay:
            self.assertFalse(os.get_inheritable(relay.fileno()))
            relay.sendall(b'harmless')
            self.assertEqual(worker.recv(8), b'harmless')

    def test_only_a_dedicated_child_of_the_expected_app_is_admitted(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        endpoint = root / native.RELAY_SOCKET
        script = root / 'relay.py'
        script.write_text("""
import socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
    peer.connect(sys.argv[2])
    assert peer.recv(1) == b'x'
""")
        runner = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
        host = SimpleNamespace(uid=os.getuid(), gid=os.getgid())
        fake_app = "import subprocess, sys; subprocess.run(sys.argv[2:], check=True)"
        with (patch.object(native, 'PYTHON', sys.executable), patch.object(native, 'CODEX', Path(sys.executable)),
              patch.object(native, 'INSTALLED_RELAY', str(script)), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server):
            server.bind(str(endpoint))
            server.listen()
            server.settimeout(3)
            argv = native.relay_arguments(endpoint)
            ordinary = subprocess.Popen(argv)
            peer, _ = server.accept()
            with peer:
                with self.assertRaisesRegex(ValueError, 'not the pinned App Server child'):
                    native.verify_relay_peer(peer, endpoint, host, runner)
                peer.sendall(b'x')
            self.assertEqual(ordinary.wait(timeout=3), 0)
            app = subprocess.Popen([sys.executable, '-c', fake_app, 'app-server', *argv])
            peer, _ = server.accept()
            with peer:
                native.verify_relay_peer(peer, endpoint, host, runner)
                peer.sendall(b'x')
            self.assertEqual(app.wait(timeout=3), 0)

    def test_bridge_passes_std_io_and_fences_an_app_copy_on_exit(self):
        worker, checkout = self.pair()
        app, owner = self.pair()
        with native.app_stream(worker, owner):
            survivor = self.enterContext(closing(app.dup()))
            app.settimeout(2)
            app.sendall(b'{"method":"test"}\n')
            app.shutdown(socket.SHUT_WR)
            self.assertEqual(checkout.recv(65536), b'{"method":"test"}\n')
            self.assertEqual(checkout.recv(1), b'')
            checkout.sendall(b'{"result":{}}\n')
            self.assertEqual(app.recv(65536), b'{"result":{}}\n')
        self.assertEqual(survivor.recv(1), b'')
        self.assertEqual(checkout.recv(1), b'')

    def test_runner_cannot_start_without_the_private_environment_file(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = '00000000-0000-4000-8000-000000000001'
        identity = dict.fromkeys(('runnerInstanceId', 'environmentLeaseId', 'runId',
                                  'normalizedSessionId', 'turnId', 'itemId'), 'fixture')
        identity['runId'] = run
        host = SimpleNamespace(verify=lambda: None, binary=home / 'runner', digest='fixture',
                               home=home, codex_home=home, state=home, uid=1206, gid=1207)
        task = SimpleNamespace(run_id=run, lease_id='fixture', read_only=True, project_id='fixture')
        binding = {'developer': [1200, 1201], 'pilot': [1202, 1203], 'executor': [None, 1204, 1205]}
        reservation = SimpleNamespace(_assignment=task, _grant_binding=(None, binding))
        relay = nullcontext((None, home / native.RELAY_SOCKET))
        with (patch.object(native, 'relay_listener', return_value=relay),
              patch.object(native.os, 'open', side_effect=PermissionError('fixture file denied')) as open_file,
              patch.object(native, 'spawn_runner') as spawn,
              self.assertRaises(PermissionError)):
            with native.launch_runner(reservation, None, host, ticket='fixture', identity=identity, version='fixture',
                                      connect_url='ws://127.0.0.1:1/durableRecovery/connect'):
                self.fail('unexpected Runner launch')
        self.assertEqual(open_file.call_args.args[0], home / 'environments.toml')
        self.assertFalse((home / 'environments.toml').exists())
        spawn.assert_not_called()

    def test_managed_launch_stages_one_complete_config_after_executor_verification(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = '00000000-0000-4000-8000-000000000001'
        identity = dict.fromkeys(('runnerInstanceId', 'environmentLeaseId', 'runId',
                                  'normalizedSessionId', 'turnId', 'itemId'), 'fixture')
        identity['runId'] = run
        binding = {'developer': [1200, 1201], 'pilot': [1202, 1203], 'executor': [None, 1204, 1205]}
        content = json.dumps({'auth_mode': 'chatgpt', 'tokens': {
            'id_token': 'fixture', 'access_token': 'fixture', 'refresh_token': 'fixture', 'account_id': 'fixture',
        }})
        for case, read_only, limits, lease_ms, runtime_ms in (
            ('ro', True, {}, 120_000, '120000'),
            ('rw', False, {'maxRuntimeMs': 180_000, 'maxLifetimeMs': 0}, 240_000, '180000'),
            ('browser', False, {}, 120_000, '120000'),
            ('chat', False, {}, 120_000, '120000'),
            ('rw_lease', False, {}, 240_000, '240000'),
            ('short_runtime', False, {'maxRuntimeMs': 45_000, 'maxLifetimeMs': 90_000}, 120_000, '45000'),
            ('short_lifetime', False, {'maxRuntimeMs': 90_000, 'maxLifetimeMs': 45_000}, 120_000, '45000'),
            ('short_lease', False, {'maxRuntimeMs': 90_000, 'maxLifetimeMs': 45_000}, 30_999, '30999'),
            ('existing_config', True, {}, 120_000, '120000'),
        ):
            with self.subTest(case=case):
                binding['services'] = ['browser'] if case in ('browser', 'ro', 'chat') else []
                home = root / case
                home.mkdir(mode=0o700)
                host = SimpleNamespace(verify=lambda: None, binary=home / 'runner', digest='fixture',
                                       home=home, codex_home=home, state=home, uid=os.getuid(), gid=os.getgid(),
                                       secondary=case == 'ro')
                auth = native.ManagedCodexAuth(host, 'fixture-account', 'fixture-version', content)
                config = home / 'config.toml'
                if case == 'existing_config':
                    config.write_text('# fixture conflict\n')
                task = SimpleNamespace(run_id=run, lease_id='fixture', read_only=read_only,
                                       project_id=None if case == 'chat' else 'fixture')
                phases = []

                @contextmanager
                def exec_server(_authorize, *, observe_pre_spawn):
                    self.assertFalse((home / 'auth.json').exists())
                    self.assertEqual(config.exists(), case == 'existing_config')
                    self.assertFalse(tomllib.loads((home / 'environments.toml').read_text())['include_local'])
                    yield object()

                def launch_native_runner(_app, spawn, **_):
                    self.assertTrue((home / 'auth.json').is_file(), 'runtime computed before credential staging')
                    return spawn(lease_ms)

                reservation = SimpleNamespace(_assignment=task, _grant_binding=(None, binding), exec_server=exec_server,
                                              launch_native_runner=launch_native_runner,
                                              fence=lambda: None, native_host_drained=lambda: None)
                relay = nullcontext((None, home / native.RELAY_SOCKET))
                with (patch.object(native, 'relay_listener', return_value=relay),
                      patch.object(native, 'serve_relay', return_value=nullcontext()),
                      patch.object(native, 'spawn_runner') as spawn,
                      patch.object(native, 'drain_native_runner') as drain):
                    launch = native.launch_runner(reservation, None, host, ticket='fixture', identity=identity,
                                                  version='fixture', managed_auth=auth, launch_limits=limits,
                                                  observe_pre_spawn=phases.append)
                    if case == 'existing_config':
                        with self.assertRaises(FileExistsError), launch:
                            self.fail('unexpected Runner launch')
                        spawn.assert_not_called()
                        drain.assert_not_called()
                        self.assertEqual(phases, ['credential_stage'])
                        self.assertEqual(config.read_text(), '# fixture conflict\n')
                    else:
                        with launch:
                            spawn.assert_called_once()
                            argv = spawn.call_args.args[0]
                            self.assertEqual(argv[argv.index('--listen-port') + 1], '43128' if case == 'ro' else '43127')
                            self.assertEqual(argv[argv.index('--max-runtime-ms') + 1], runtime_ms)
                            self.assertEqual(spawn.call_args.args[2].get('PAPERCLIP_RUNNER_DEVSTACK_RO_EXECUTOR'),
                                             '1' if read_only or case == 'chat' else None)
                            self.assertEqual(set(p.name for p in home.iterdir()),
                                             {'environments.toml', 'config.toml', 'auth.json'})
                            info = config.stat()
                            self.assertEqual((info.st_uid, info.st_gid), (host.uid, host.gid))
                            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
                            settings = tomllib.loads(config.read_text())
                            self.assertIs(settings['features']['view_image'], case == 'browser')
                            self.assertFalse(settings['features']['browser_use'])
                            self.assertFalse(settings['features']['image_generation'])
                            self.assertEqual({key: value for key, value in settings.items() if key != 'features'}, {
                                'cli_auth_credentials_store': 'file', 'forced_login_method': 'chatgpt',
                                'model_provider': 'openai', 'web_search': 'disabled',
                                'check_for_update_on_startup': False, 'mcp_servers': {},
                                'analytics': {'enabled': False}, 'agents': {'enabled': False},
                            })
                            self.assertEqual(settings['features']['code_mode'], {
                                'enabled': False, 'direct_only_tool_namespaces': ['functions'],
                            })
                            self.assertEqual(settings['features']['code_mode_host'], {
                                'enabled': False, 'disable_in_process_fallback': True,
                            })
                        drain.assert_called_once()
                        self.assertEqual(phases, ['spawn_entered'])
                        auth.forget(writeback_complete=True)
                    self.assertIsNone(auth._input)
                    self.assertFalse((home / 'auth.json').exists())

    def test_mixed_runner_refuses_before_staging(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        host = native.RunnerHost(Path('/fixture/runner'), 'fixture', 123, 123, home, home / 'codex', home / 'runner')
        host.state.mkdir()
        with (patch.object(native.RunnerHost, 'verify_installation'), patch.object(native.subprocess, 'run') as check):
            for code, output in [(1, b''), (0, b'unsupported')]:
                check.return_value = SimpleNamespace(returncode=code, stdout=output)
                with self.assertRaisesRegex(ValueError, 'retained lineage'):
                    host.verify()
            check.return_value = SimpleNamespace(returncode=0, stdout=b'retained-writer-v1\n')
            host.verify()
            self.assertEqual(check.call_args.kwargs['user'], host.uid)
            self.assertEqual(check.call_args.kwargs['extra_groups'], ())
            self.assertFalse(host.codex_home.exists())

    def test_launch_records_host_drain_before_executor_settlement_only_after_reap(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        identity = dict.fromkeys(('runnerInstanceId', 'environmentLeaseId', 'runId',
                                  'normalizedSessionId', 'turnId', 'itemId'), 'fixture')
        task = SimpleNamespace(run_id='00000000-0000-4000-8000-000000000001', lease_id='fixture', read_only=True, project_id='fixture')
        identity['runId'] = task.run_id
        binding = {'developer': [1200, 1201], 'pilot': [1202, 1203], 'executor': [None, 1204, 1205]}
        for outcome in ('success', 'reap_failed', 'writer_failed', 'checkpoint_failed', 'spawn_failed', 'credential_stage_failed'):
            with self.subTest(outcome=outcome):
                home = root / outcome
                home.mkdir()
                host = SimpleNamespace(binary=home / 'runner', digest='fixture', home=home, codex_home=home,
                                       state=home, uid=os.getuid(), gid=os.getgid(), verify=lambda: None, secondary=False)
                events = []
                pre_spawn = []

                @contextmanager
                def exec_server(_authorize, *, observe_pre_spawn):
                    try:
                        yield object()
                    finally:
                        self.assertEqual(pre_spawn, ['credential_stage' if auth is not None else 'spawn_entered'])
                        events.append('executor settlement')

                def reap(argv, **kwargs):
                    writer = '234:500' if outcome in ('writer_failed', 'checkpoint_failed') else '234'
                    self.assertEqual(argv[1:], ['reap-lineage', '--state-dir', str(home), '--runner-pid', writer])
                    self.assertTrue(kwargs['check'])
                    events.append('lineage reap')
                    if outcome == 'reap_failed':
                        raise subprocess.CalledProcessError(1, 'fixture-reap')

                def checkpoint_runner(pid, started):
                    self.assertEqual((pid, started), (234, 500))
                    if outcome == 'writer_failed':
                        raise OSError('fixture runner directory sync failure')

                def checkpoint_reap():
                    events.append('lineage checkpoint')
                    if outcome == 'checkpoint_failed':
                        raise OSError('synthetic checkpoint failure')

                reservation = SimpleNamespace(_assignment=task, _grant_binding=(None, binding), exec_server=exec_server,
                                              launch_native_runner=lambda _app, spawn, **_: spawn(120_000),
                                              fence=lambda: events.append('fence'),
                                              native_host_drained=lambda: events.append('host proof'))
                runner = SimpleNamespace(pid=234, wait=lambda **_: events.append('runner wait'))
                spawn_error = FileNotFoundError('private fixture path') if outcome == 'spawn_failed' else None
                auth = None
                if outcome == 'credential_stage_failed':
                    auth = object.__new__(native.ManagedCodexAuth)
                    auth.host, auth._launching = host, False
                    auth._input, auth._staged = 'private fixture value', False

                    def refused(*, native_executor, browser):
                        self.assertFalse(browser)
                        self.assertTrue(native_executor)
                        raise PermissionError('private fixture path')

                    auth.stage = refused
                error = {'writer_failed': OSError, 'reap_failed': subprocess.CalledProcessError, 'checkpoint_failed': OSError, 'spawn_failed': FileNotFoundError,
                         'credential_stage_failed': PermissionError}.get(outcome)
                failure = self.assertRaises(error) if error else nullcontext()
                spawn_observations = []
                relay = nullcontext((None, Path('/run/fixture') / native.RELAY_SOCKET))
                with (patch.object(native, 'relay_listener', return_value=relay),
                      patch.object(native, 'serve_relay', return_value=nullcontext()),
                      patch.object(native, 'spawn_runner', return_value=runner, side_effect=spawn_error),
                      patch.object(native, 'process_start_ticks', return_value=500),
                      patch.object(native.subprocess, 'run', side_effect=reap), failure):
                    with native.launch_runner(reservation, None, host, ticket='fixture', identity=identity,
                                              version='fixture', managed_auth=auth,
                                              connect_url=None if auth else 'ws://127.0.0.1:1/durableRecovery/connect',
                                              observe_spawn=spawn_observations.append, observe_pre_spawn=pre_spawn.append,
                                              checkpoint_runner=checkpoint_runner if outcome in ('writer_failed', 'checkpoint_failed') else None,
                                              checkpoint_reap=checkpoint_reap):
                        self.assertEqual(events, [])
                self.assertEqual(spawn_observations, [] if auth else [None if spawn_error else runner])
                expected = [] if spawn_error or auth else ['fence', 'runner wait', 'lineage reap']
                if auth:
                    self.assertIsNone(auth._input)
                if outcome in ('success', 'writer_failed', 'checkpoint_failed'):
                    expected.extend(('lineage checkpoint', 'host proof'))
                self.assertEqual(events, [*expected, 'executor settlement'])

    @unittest.skipIf(os.geteuid() == 0, 'requires an unprivileged test peer')
    def test_unprivileged_peer_is_refused(self):
        worker, _ = self.pair()
        with self.assertRaisesRegex(ValueError, 'Unverified native Exec Server peer'):
            native.root_peer(worker)

    def test_packages_use_existing_workspace_and_cleanup_borrowed_descriptors(self):
        binding = {'path': '/projects/demo', 'routing': ('demo.test', False), 'services': ['dependencies']}
        work = Path('/unused')
        mapping = object()
        mounts = ('--ro-bind', 'codex', native.EXEC_CODEX)
        with open(os.devnull, 'rb') as view, ExitStack() as stack:
            descriptors = []

            def build(pinned, view_fd, actual, bound, tools, cert, *, browser_dir, private_mail, native_mounts):
                self.assertIsNone(browser_dir)
                self.assertEqual((view_fd, actual, bound, tools, cert),
                                 (pinned.fds[0], mapping, binding, 'tools', 'leaf'))
                self.assertFalse(private_mail)
                self.assertEqual(native_mounts, mounts)
                pinned.fds.append(os.dup(view_fd))
                descriptors.extend(pinned.fds)
                raise ValueError('workspace failure')

            network = stack.enter_context(patch('project_workspace.prepare_network', return_value=(None, 'leaf')))
            stack.enter_context(patch.object(native, 'checkout_mounts', return_value=mounts))
            stack.enter_context(patch('project_workspace.workspace_args', side_effect=build))
            for readonly, release in ((True, 'tools'), (False, None)):
                with self.assertRaisesRegex(ValueError, 'Tools'):
                    native.prepare_checkout(stack, view.fileno(), mapping, {}, readonly=readonly,
                                            workspace=('session', work, binding, release, 12))
            network.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'workspace failure'):
                native.prepare_checkout(stack, view.fileno(), mapping, {}, readonly=False,
                                        workspace=('session', work, binding, 'tools', 12))
            network.assert_called_once_with(mapping, 'demo', 'demo.test', 12, work, browser=False, dependencies=True)
        for fd in descriptors:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_companions_are_scoped_to_native_workspace_and_close_network_fd(self):
        for browser, mail in ((True, False), (False, True), (True, True)):
            services = (['browser'] if browser else []) + (['private_mail'] if mail else [])
            binding = {'path': '/projects/demo', 'routing': ('demo.test', False), 'services': services}
            work = Path('/unused')
            with open(os.devnull, 'rb') as view, ExitStack() as stack:
                net = os.dup(view.fileno()) if browser else None
                network = stack.enter_context(patch('project_workspace.prepare_network', return_value=(net, None)))
                stack.enter_context(patch.object(native, 'checkout_mounts', return_value=[]))
                start = stack.enter_context(patch('project_browser.start_browser', return_value='endpoint'))
                build = stack.enter_context(patch('project_workspace.workspace_args', side_effect=ValueError('done')))
                with self.assertRaisesRegex(ValueError, 'done'):
                    native.prepare_checkout(stack, view.fileno(), 'mapping', {}, readonly=False,
                                            workspace=('session', work, binding, 'tools', 12))
                network.assert_called_once_with('mapping', 'demo', 'demo.test', 12, work,
                                                browser=browser, dependencies=False)
                self.assertEqual(build.call_args.kwargs['private_mail'], mail)
                self.assertEqual(build.call_args.kwargs['browser_dir'], 'endpoint' if browser else None)
                if browser:
                    start.assert_called_once_with('session', work, 'demo.test', 'tools', net, native=True)
                    with self.assertRaises(OSError):
                        os.fstat(net)
                else:
                    start.assert_not_called()

    def test_unavailable_browser_prevents_launch_without_fallback(self):
        binding = {'path': '/projects/demo', 'routing': ('demo.test', False), 'services': ['browser']}
        with open(os.devnull, 'rb') as view, ExitStack() as stack:
            net = os.dup(view.fileno())
            stack.enter_context(patch('project_workspace.prepare_network', return_value=(net, None)))
            stack.enter_context(patch.object(native, 'checkout_mounts', return_value=[]))
            stack.enter_context(patch('project_browser.start_browser', return_value=None))
            build = stack.enter_context(patch('project_workspace.workspace_args'))
            with self.assertRaisesRegex(ValueError, 'project browser'):
                native.prepare_checkout(stack, view.fileno(), 'mapping', {}, readonly=False,
                                        workspace=('session', Path('/unused'), binding, 'tools', 12))
            build.assert_not_called()
            with self.assertRaises(OSError):
                os.fstat(net)

    def test_only_writable_checkout_adopts_developer_limit_without_inherited_log(self):
        from project_executor import DEVELOPER_FILE_BYTES as developer, EXECUTOR_FILE_BYTES as small

        for readonly, limits, allowed in (
                (True, (small, small), True),
                (False, (small, developer), True),
                (True, (small, developer), False),
                (False, (small, small), False),
                (False, (developer, developer), False)):
            with self.subTest(readonly=readonly, limits=limits), ExitStack() as stack:
                events = []
                descriptor = stack.enter_context(open(os.devnull, 'rb')).fileno()
                expected_exec = ['/usr/bin/bwrap']
                endpoint = Path('/run/test-native-socket')
                mapping, marker = object(), {'run_id': 'fixture'}
                endpoint_seen = stack.enter_context(patch.object(
                    native, 'attach_checkout_stdio', side_effect=lambda _: events.append('attach')))
                drop = stack.enter_context(patch(
                    'project_executor.drop_credentials', side_effect=lambda _: events.append('drop')))
                stack.enter_context(patch(
                    'project_executor.socket_filter', return_value=os.dup(descriptor)))
                stack.enter_context(patch('paperclip_pc01.require_worker_window'))
                stack.enter_context(patch('project_executor_sessions.native_lease_socket', return_value=endpoint))
                stack.enter_context(patch.object(native, 'checkout_command', return_value=expected_exec))
                inherited = stack.enter_context(
                    patch.object(resource, 'getrlimit', return_value=limits, side_effect=lambda _: (
                        events.append('bounds') or limits)))

                def detach(fd, target):
                    self.assertEqual(target, 2)
                    self.assertTrue(os.path.samestat(os.fstat(fd), os.stat(os.devnull)))
                    self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_WRONLY)
                    events.append('detach')

                redirect = stack.enter_context(patch.object(native.os, 'dup2', side_effect=detach))
                promote = stack.enter_context(patch.object(
                    resource, 'setrlimit', side_effect=lambda *_: events.append('promote')))
                stack.enter_context(patch.object(native.os, 'chdir'))
                execute = stack.enter_context(patch(
                    'project_mounts.exec_pinned', side_effect=lambda *_: events.append('exec')))
                launch = native.prepare_checkout(stack, descriptor, mapping, marker, readonly=readonly)
                self.assertEqual(events, [])
                if not allowed:
                    with self.assertRaisesRegex(ValueError, 'unexpected file bounds'):
                        launch()
                    execute.assert_not_called()
                else:
                    launch()
                    self.assertEqual(execute.call_args.args[0], expected_exec)
                inherited.assert_called_once_with(resource.RLIMIT_FSIZE)
                endpoint_seen.assert_called_once_with(endpoint)
                drop.assert_called_once_with(mapping)
                expected = ['attach', 'drop', 'bounds']
                if allowed and not readonly:
                    redirect.assert_called_once()
                    promote.assert_called_once_with(resource.RLIMIT_FSIZE, (developer, developer))
                    expected += ['detach', 'promote']
                else:
                    redirect.assert_not_called()
                    promote.assert_not_called()
                self.assertEqual(events, expected + (['exec'] if allowed else []))

    def test_stock_exec_argv_uses_the_required_checkout_mount(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        exe = root / 'codex'
        exe.write_bytes(b'abc')
        digest = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
        with (patch.object(native, 'CODEX', exe), patch.object(native, 'CODEX_DIGEST', digest),
              patch('project_isolation_preflight.protected_control'),
              patch('project_isolation_preflight.protected_parents')):
            command = native.checkout_command(12, 13, readonly=False)
            readonly = native.checkout_command(12, 13, readonly=True)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(root / 'db.sock'))
                fd = os.open(root / 'db.sock', os.O_PATH | os.O_NOFOLLOW)
                self.addCleanup(os.close, fd)
                enabled = native.checkout_command(12, 13, readonly=False, mariadb_fd=fd)
                with self.assertRaisesRegex(ValueError, 'Read-only'):
                    native.checkout_command(12, 13, readonly=True, mariadb_fd=fd)
                with exe.open('rb') as regular, self.assertRaisesRegex(ValueError, 'pinned MariaDB'):
                    native.checkout_command(12, 13, readonly=False, mariadb_fd=regular.fileno())
            i = enabled.index('/run/mysqld/mysqld.sock') - 2
            self.assertEqual(enabled[i:i + 3], ['--ro-bind-fd', str(fd), '/run/mysqld/mysqld.sock'])
            self.assertEqual(enabled[i + 5], '/etc/php/devstack-cli/90-mysqlnd.ini')
            self.assertEqual(enabled[i + 8], '/etc/php/devstack-cli/91-pdo_mysql.ini')
            self.assertEqual(enabled[:i] + enabled[i + 9:], command)
            exe.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'Unverified stock Codex executable'):
                native.checkout_command(12, 13, readonly=False)
        self.assertEqual(command[0], '/usr/bin/bwrap')
        for flag in ('--unshare-net', '--unshare-pid', '--disable-userns', '--clearenv'):
            self.assertIn(flag, command)
        bind = command.index('--bind-fd')
        self.assertEqual(command[bind:bind + 3], ['--bind-fd', '12', '/workspace'])
        self.assertNotIn('--bind-fd', readonly)
        self.assertEqual(readonly[bind:bind + 3], ['--ro-bind-fd', '12', '/workspace'])
        # The offline profiles differ only in bound checkout access and the
        # bounded scratch allowance. Network flags, tools and environment match.
        writable = readonly.copy()
        tmp = writable.index('/tmp')
        self.assertEqual(writable[tmp - 3:tmp + 1], ['--size', str(64 * 1024 ** 2), '--tmpfs', '/tmp'])
        writable[tmp - 2] = str(1024 ** 3)
        writable[bind] = '--bind-fd'
        self.assertEqual(command, writable)
        for key, value in (('COMPOSER_DISABLE_NETWORK', '1'), ('npm_config_offline', 'true')):
            i = command.index(key)
            self.assertEqual(command[i - 1:i + 2], ['--setenv', key, value])
        seccomp = command.index('--seccomp')
        self.assertEqual(command[seccomp + 1], '13')
        self.assertEqual(command[-4:], ['/opt/pc01-codex', 'exec-server', '--listen', 'stdio'])
