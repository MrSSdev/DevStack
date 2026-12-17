import errno
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import paperclip_native_exec as native
import paperclip_native_owner as installed


def synthetic_auth(account='fixture-seat', segment='fixture-original'):
    return json.dumps({'auth_mode': 'chatgpt', 'OPENAI_API_KEY': None,
                       'tokens': {'id_token': 'fixture-id', 'access_token': segment,
                                  'refresh_token': 'fixture-refresh', 'account_id': account},
                       'last_refresh': '2026-12-09T00:00:00Z'})


class NativeOwnerTests(unittest.TestCase):
    def test_last_directory_can_disappear_while_retirement_is_still_pending(self):
        for kind in ('task', 'never_staged', 'qualification'):
            state = {}
            def scan(_):
                # The owner published a retirement record and removed its
                # directory between the two observations, then stopped.
                state[kind] = 'retiring'
                return iter(())
            with (self.subTest(kind=kind), patch.object(Path, 'iterdir', scan),
                  patch.object(installed, 'protected_never_staged',
                               side_effect=lambda _: {'phase': state.get('never_staged', 'retired')}),
                  patch.object(installed.postdrain, 'load',
                               side_effect=lambda _: {'phase': state.get('task', 'retired')}),
                  patch.object(installed, 'load_qualification_record',
                               side_effect=lambda: {'state': state.get('qualification', 'settled')})):
                self.assertTrue(installed.native_resources_present())

    def test_binding_preserves_next_frame_and_rejects_an_unknown_slot(self):
        def frames(name):
            bind = json.dumps(dict(id=0, op='bind', params={'slot': name})).encode()
            return installed.OwnerFrames(BytesIO(bind + b'\n{"id":1,"op":"status","params":{}}\n'))

        settings = {'second_runner_user': 'runner2', 'runner_user': 'runner'}
        for name, directory in [('primary', installed.PRIMARY), ('secondary', installed.SECONDARY)]:
            channel = frames(name)
            self.assertEqual(installed.select_runtime(settings, channel), directory)
            self.assertEqual(channel.read()['op'], 'status')
        with self.assertRaises(ValueError):
            installed.select_runtime(settings, frames('third'))
        channel = frames('secondary')
        self.assertEqual(installed.select_runtime({}, channel), installed.PRIMARY)
        self.assertEqual(channel.read()['op'], 'bind')

    def test_reap_selects_exact_task_and_rejects_duplicate_directory(self):
        with tempfile.TemporaryDirectory() as work:
            primary, secondary = Path(work) / 'one', Path(work) / 'two'
            primary.mkdir()
            secondary.mkdir()
            settings = {'second_runner_user': 'runner2', 'runner_user': 'runner'}
            task = str(uuid4())
            with (patch.object(installed, 'PRIMARY', primary), patch.object(installed, 'SECONDARY', secondary),
                  patch.object(installed, 'protected_control')):
                with self.assertRaises(ValueError):
                    installed.controller_runtime(settings, task)
                (secondary / ('task-' + task)).mkdir()
                root, selected = installed.controller_runtime(settings, task)
                self.assertEqual((root, selected['runner_user']), (secondary, 'runner2'))
                self.assertEqual(settings['runner_user'], 'runner')
                (primary / ('task-' + task)).mkdir()
                with self.assertRaises(ValueError):
                    installed.controller_runtime(settings, task)

    def test_owner_framing_keeps_partial_pending_input_and_reports_truncated_eof(self):
        first = b'{"id":1,"op":"status","params":{}}\n'
        trailing = b'{"id":2,"op":"stop"'
        frames = installed.OwnerFrames(BytesIO(first + trailing))
        self.assertEqual(frames.read(), {'id': 1, 'op': 'status', 'params': {}})
        self.assertTrue(frames.has_buffered_input())
        self.assertTrue(frames.has_buffered_input())
        with self.assertRaisesRegex(ValueError, 'Invalid private SDK frame'):
            frames.read()

    def test_owner_framing_counts_newline_at_exact_limit(self):
        prefix = b'{"id":1,"op":"status","params":{"padding":"'
        suffix = b'"}}\n'
        size = installed.FRAME_BYTES - len(prefix) - len(suffix)
        frames = installed.OwnerFrames(BytesIO(prefix + b'x' * size + suffix))
        self.assertEqual(len(frames.read()['params']['padding']), size)
        self.assertFalse(frames.has_buffered_input())
        self.assertIsNone(frames.read())
        frames = installed.OwnerFrames(BytesIO(prefix + b'x' * (size + 1) + suffix))
        with self.assertRaisesRegex(ValueError, 'Invalid private SDK frame'):
            frames.read()

    def journal_receiver(self, path):
        receiver = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK))
        receiver.bind(str(path))
        self.enterContext(patch.object(installed, 'JOURNAL_SOCKET', str(path)))
        return receiver

    def journal_message(self, receiver):
        packet = receiver.recv(2048)
        self.assertTrue(packet.startswith(b'PRIORITY=6\nMESSAGE='))
        return packet.removeprefix(b'PRIORITY=6\nMESSAGE=')

    def test_startup_journal_records_an_early_exit_without_child_output(self):
        private_value = 'private-fixture-value'
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receiver = self.journal_receiver(root / 'journal.sock')
        for scenario, child_code, expected_exit in (
                ('exit', 'raise SystemExit(23)', {'outcome': 'exit', 'code': 23}),
                ('signal', 'os.kill(os.getpid(), 15)', {'outcome': 'signal', 'number': 15}),
                ('spawn_failed', None, {'outcome': 'unknown'}),
                ('peer_refused', None, {'outcome': 'unknown'}),
                ('cleanup_unknown', None, {'outcome': 'unknown'})):
            with self.subTest(scenario=scenario):
                target = object.__new__(installed.Allocation)
                target.root = root / scenario
                target.root.mkdir()
                (target.root / 'private-input').write_text(private_value)
                target.stopped, target.drained = threading.Event(), threading.Event()
                target.process = target.worker = target.startup = target.managed = target.exit_code = None
                target.completed = False
                target.host, target.settings = object(), {'version': 'fixture'}
                target.generation, target.prepared = 'fixture', (None, {}, private_value)
                target.scope = {'runId': str(uuid4())}
                target.launch_spec = private_value, {}
                target.deadline = time.monotonic() + 10
                cleaned = scenario != 'cleanup_unknown'
                target.reservation = SimpleNamespace(
                    native_stop_requested=lambda: False, fence=lambda: None,
                    stop=lambda: {'settlement': 'confirmed' if cleaned else 'prepared', 'run_id': target.scope['runId']})

                @contextmanager
                def launch(*args, observe_spawn, observe_pre_spawn, **kwargs):
                    if scenario == 'peer_refused':
                        observe_pre_spawn('exec_peer_cgroup')
                        observe_pre_spawn('credential_stage')
                        raise ValueError(private_value)
                    observe_pre_spawn('spawn_entered')
                    if child_code is None:
                        observe_spawn(None)
                        raise OSError(errno.ENOENT, private_value)
                    script = 'import os, sys; print(sys.argv[1], file=sys.stderr, flush=True); ' + child_code
                    with native.spawn_runner([sys.executable, '-I', '-S', '-B', '-c', script, private_value],
                                             root, {'PATH': '/usr/bin:/bin'}, {}) as child:
                        observe_spawn(child)
                        child.wait(timeout=3)
                        yield child

                with (patch.object(native, 'launch_runner', launch), patch.object(target, 'withdraw_prelaunch'),
                      patch.object(installed, 'protected_never_staged', return_value=None)):
                    target.decide_start(target.generation, True)
                    target.worker.join(4)
                    self.assertFalse(target.worker.is_alive())
                    self.assertEqual(target.drained.is_set(), cleaned)
                    with self.assertRaises(BlockingIOError):
                        receiver.recv(2048)
                    cleanup = nullcontext() if cleaned else self.assertRaisesRegex(ValueError, 'stop is unconfirmed')
                    with cleanup:
                        target.cleanup()
                self.assertEqual(target.root.exists(), not cleaned)
                message = self.journal_message(receiver)
                self.assertNotIn(private_value.encode(), message)
                self.assertNotIn(target.scope['runId'].encode(), message)
                event = json.loads(message)
                self.assertEqual(set(event), {'event', 'elapsedMs', 'processDrain', 'runnerExit',
                                              'preSpawn', 'spawn', 'prpEndpoint', 'execHandoff', 'firstStop'})
                self.assertEqual(event['event'], 'devstack.native-runner-startup')
                self.assertEqual(event['processDrain'], 'confirmed' if cleaned else 'unknown')
                self.assertEqual(event['runnerExit'], expected_exit)
                self.assertEqual(event['preSpawn']['outcome'],
                                 'exec_peer_cgroup' if scenario == 'peer_refused' else 'spawn_entered')
                self.assertEqual(event['spawn']['outcome'], 'unknown' if scenario == 'peer_refused'
                                 else 'failed' if child_code is None else 'started')
                self.assertEqual(event['firstStop']['outcome'], 'owner_failure' if child_code is None else 'runner_exit')
                self.assertEqual(event['prpEndpoint'], {'outcome': 'unknown'})
                self.assertEqual(event['execHandoff'], {'outcome': 'unknown'})
                self.assertLessEqual(event['preSpawn']['elapsedMs'], event['firstStop']['elapsedMs'])
                self.assertLessEqual(event['firstStop']['elapsedMs'], event['elapsedMs'])
                self.assertLessEqual(event['elapsedMs'], 180_000)

    def test_qualification_outcome_accepts_only_bound_receipt_or_fixed_status(self):
        admission = {'lifecycleOperationId': str(uuid4()), 'model': 'fixture-model'}
        deadline = time.monotonic() + 10
        receipt = {'protocol': installed.QUALIFICATION, 'lifecycleOperationId': admission['lifecycleOperationId'],
                   'observedModel': admission['model'], 'appServerStopped': True}
        output = json.dumps(receipt).encode()

        def outcome(status, data):
            return installed.qualification_outcome(admission, status, data, deadline)

        self.assertEqual(outcome(0, output), (receipt, None))
        for status, phase, shutdown in (
                (20, 'start', 'unknown'), (21, 'initialize', 'confirmed'),
                (22, 'initialize', 'unconfirmed'), (23, 'thread_start', 'confirmed'),
                (24, 'thread_start', 'unconfirmed'), (25, 'shutdown', 'unconfirmed'),
                (26, 'receipt', 'confirmed')):
            with self.subTest(status=status):
                self.assertEqual(outcome(status, b''), (None, {'phase': phase, 'appServerShutdown': shutdown}))
        details = ('stdout_read_or_drain', 'malformed_frame', 'unexpected_request',
                   'unexpected_notification', 'unexpected_response', 'process_wait', 'process_exit',
                   'deadline', 'process_reap', 'request_auth_refresh', 'notification_app_list',
                   'notification_mcp_startup', 'notification_skills_changed', 'notification_remote_control',
                   'notification_warning', 'process_signal')
        for status, detail in enumerate(details, 27):
            with self.subTest(status=status):
                self.assertEqual(outcome(status, b''), (None, {'phase': 'shutdown',
                                                             'appServerShutdown': 'unconfirmed', 'detail': detail}))
        unknown = (None, {'phase': 'receipt', 'appServerShutdown': 'unknown'})
        for status, data, detail in ((-9, b'', 'runner_signal'), (34, None, 'runner_output_deadline')):
            with self.subTest(status=status):
                self.assertEqual(outcome(status, data), (None, unknown[1] | {'detail': detail}))
        foreign = json.dumps(receipt | {'lifecycleOperationId': str(uuid4())}).encode()
        for status, data in ((99, b''), (43, b''), (37, output), (23, output), (0, foreign),
                             (0, b'{"phase":"thread_start","appServerShutdown":"confirmed"}')):
            with self.subTest(status=status):
                self.assertEqual(outcome(status, data), unknown)
        self.assertEqual(installed.qualification_outcome(admission, 0, output, time.monotonic()), unknown)

    def test_qualification_preserves_launch_fence_without_conclusive_refusal_and_drain(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        binary = root / 'fixture-codex'
        binary.write_bytes(b'fixture executable')
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        for error, drain in ((OSError(errno.EIO, 'ambiguous'), None),
                             (PermissionError(errno.EPERM, 'setup denied'), ValueError('cgroup still populated'))):
            target = object.__new__(installed.Qualification)
            target.admission, target.root, target.cwd = {}, root, root
            target.host = SimpleNamespace(binary=binary, state=root, home=root, codex_home=root)
            target.account = {}
            target.deadline = time.monotonic() + 10
            target.auth = installed.native.ManagedCodexAuth.__new__(installed.native.ManagedCodexAuth)
            target.auth._input, target.auth._staged, target.auth._launching = None, True, False
            with (patch.object(native, 'CODEX', binary), patch.object(native, 'CODEX_DIGEST', digest),
                  patch.object(installed, 'protected_parents'), patch.object(installed, 'protected_control'),
                  patch.object(installed, 'assert_no_qualification_mounts'),
                  patch.object(installed, 'qualification_deadline'),
                  patch.object(installed, 'assert_qualification_cgroup_idle', side_effect=[None, drain]),
                  patch.object(installed.subprocess, 'Popen', side_effect=error)):
                with self.assertRaises((OSError, ValueError)):
                    target.start(lambda: None)
            self.assertTrue(target.auth._launching)
            target.close_unstarted()
            self.assertTrue(binary.exists())

    def test_qualification_requires_empty_descendant_cgroups(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        top = root / 'cgroup.procs'
        top.write_text('100\n')
        nested = root / 'child'
        nested.mkdir()
        child = nested / 'cgroup.procs'
        child.write_text('')
        installed.assert_cgroup_members(root, '100')
        child.write_text('101\n')
        with self.assertRaisesRegex(ValueError, 'descendant cgroup'):
            installed.assert_cgroup_members(root, '100')
        top.write_text('100\n102\n')
        with self.assertRaisesRegex(ValueError, 'has running processes'):
            installed.assert_cgroup_members(root, '100')

    def test_qualification_fails_closed_on_unreadable_or_missing_cgroup(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'cgroup.procs').write_text('100\n')
        nested = root / 'child'
        nested.mkdir()
        with self.assertRaises(FileNotFoundError):
            installed.assert_cgroup_members(root, '100')
        (nested / 'cgroup.procs').write_text('')
        scandir = os.scandir

        def denied(path):
            if path == nested:
                raise PermissionError(errno.EACCES, 'fixture cgroup traversal denied')
            return scandir(path)

        with patch.object(installed.os, 'scandir', side_effect=denied):
            with self.assertRaises(PermissionError):
                installed.assert_cgroup_members(root, '100')

    def test_private_prp_launch_has_no_credential_free_path(self):
        with self.assertRaisesRegex(ValueError, 'requires a managed Codex subscription'):
            with native.launch_runner(None, None, SimpleNamespace(verify=lambda: None),
                                      ticket='fixture-ticket', identity={}, version='fixture'):
                self.fail('Credential-free private PRP launch unexpectedly started')

    def test_acquire_captures_the_exact_short_lease_once_in_boottime(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scope = {key: str(uuid4()) for key in installed.SCOPE}
        settings = {'version': 'fixture', 'digest': 'fixture', 'runner': '/fixture/runner',
                    'runner_user': 'fixture-agent', 'core_user': 'fixture-core'}
        accounts = {'fixture-agent': SimpleNamespace(pw_uid=1200, pw_gid=1200),
                    'fixture-core': SimpleNamespace(pw_uid=1201, pw_gid=1201)}
        expiry = 1_045_000
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        with (patch.object(installed, 'require_lifetime_owner', return_value=guard) as safe_owner,
              patch.object(installed, 'RUNTIME', root),
              patch.object(installed, 'load_policy', return_value={
                  'company_id': scope['companyId'], 'agent_id': scope['agentId']}),
              patch.object(installed, 'verify_local_profile'), patch.object(installed, 'protected_parents'),
              patch.object(installed, 'protected_control'), patch.object(installed, 'native_resources_present', return_value=False),
              patch.object(installed.postdrain, 'protected_parents'),
              patch.object(installed.pwd, 'getpwnam', side_effect=accounts.__getitem__),
              patch.object(installed.os, 'chown'),
              patch.object(installed.time, 'time_ns', return_value=1_000_000_500_000) as wall,
              patch.object(installed.time, 'clock_gettime_ns', return_value=500_000_000_000) as boot):
            allocation = installed.Allocation(settings, scope, str(uuid4()), expiry)
            self.assertEqual(allocation.expiry, expiry)
            self.assertEqual(allocation.lease_deadline_ns, 544_999_500_000)
            # Later wall time can move backward while the remaining lease shrinks.
            wall.return_value -= 30_000_000_000
            boot.return_value += 14_000_000_000
            self.assertEqual(allocation.lease_deadline_ns - boot.return_value, 30_999_500_000)
            boot.assert_called_once_with(time.CLOCK_BOOTTIME)
            wall.return_value, boot.return_value = 1_000_000_500_000, 500_000_000_000
            # Honor explicit finite values above and below the former host cap.
            for requested in (1_300_000, 3_000_000):
                with self.subTest(requested=requested):
                    bounded = installed.Allocation(settings, scope, str(uuid4()), requested)
                    self.assertEqual(bounded.expiry, requested)
                    self.assertEqual(bounded.lease_deadline_ns,
                                     boot.return_value + requested * 1_000_000 - wall.return_value)
                    self.assertEqual(bounded._lifetime_owner, guard)
            uncapped = installed.Allocation(settings, scope, str(uuid4()), None)
            self.assertIsNone(uncapped.expiry)
            self.assertIsNone(uncapped.lease_deadline_ns)
            self.assertEqual(uncapped._lifetime_owner, guard)
            self.assertEqual(safe_owner.call_count, 4)
            safe_owner.side_effect = ValueError('bad owner')
            before = set(root.iterdir())
            for requested in (None, 1_045_000, 91_000_000):
                with self.subTest(unprotected=requested), self.assertRaisesRegex(ValueError, 'bad owner'):
                    installed.Allocation(settings, scope, str(uuid4()), requested)
                self.assertEqual(set(root.iterdir()), before)
            self.assertEqual(safe_owner.call_count, 7)

    def test_private_owner_refuses_missing_and_incomplete_subscription_before_reservation(self):
        import hashlib

        target = object.__new__(installed.Allocation)
        task = SimpleNamespace(lease_id=str(uuid4()), project_id=str(uuid4()), read_only=True)
        account = 'fixture-selection'
        config = 'fixture-protected'
        proof = hashlib.sha256(json.dumps({'configurationId': config, 'projectIds': [task.project_id],
                                           'provider': 'openai'}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        target.stopped = threading.Event()
        target.reservation = None
        target.host = None
        target.prepared = task, {'runId': str(uuid4())}, account, config, object(), False
        target.expiry = int(time.time() * 1000) + 10_000
        target._lifetime_owner = None
        target.lease_deadline_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 10**10
        target.settings = {'version': 'fixture-runner', 'digest': 'fixture-digest'}
        request = {'identity': target.prepared[1], 'ticket': 'fixture-ticket', 'readOnly': True,
                   'gate': {'leaseId': task.lease_id, 'projectId': task.project_id, 'projectAuthDigest': proof,
                            'generation': str(uuid4()), 'deadlineAtMs': target.expiry},
                   'launch': {'runnerVersion': 'fixture-runner', 'runnerDigest': 'fixture-digest',
                              'lifecyclePolicy': {'mode': 'per_turn', 'idleTimeoutMs': None},
                              'maxOutboxBytes': 2, 'p0ReserveBytes': 1}}
        with patch.object(installed, 'PendingNativeStart') as reserve:
            with self.assertRaisesRegex(ValueError, 'Native launch scope changed'):
                target.request_start(request)
            request['readOnly'] = False
            with self.assertRaisesRegex(ValueError, 'Native launch scope changed'):
                target.request_start({**request, 'identity': {'runId': str(uuid4())}})
            with self.assertRaisesRegex(ValueError, 'Missing selected'):
                target.request_start(request)
            request['managed'] = {'accountIdentity': account, 'credentialIdentity': 'fixture-revision',
                                  'credential': {'type': 'auth-file', 'provider': 'codex',
                                                 'content': '{"auth_mode":"chatgpt","tokens":{"id_token":"fixture"}}'}}
            with self.assertRaisesRegex(ValueError, 'Invalid managed Codex subscription tokens'):
                target.request_start(request)
            reserve.assert_not_called()
            request['managed']['credential']['content'] = synthetic_auth()
            request['launch'].update(maxRuntimeMs=240_000, maxLifetimeMs=2**53)
            with self.assertRaisesRegex(ValueError, 'Invalid native launch limit'):
                target.request_start(request)
            reserve.assert_not_called()
            request['launch']['maxLifetimeMs'] = 300_000
            self.assertEqual(target.request_start(request), {'generation': request['gate']['generation']})
            self.assertIs(reserve.call_args.args[0], task)
            self.assertTrue(reserve.call_args.args[0].read_only)
            self.assertIs(reserve.call_args.kwargs['prepared_grant'], target.prepared[4])
            self.assertEqual(reserve.call_args.kwargs['lease_deadline_ns'], target.lease_deadline_ns)
            self.assertEqual(reserve.call_args.kwargs['runtime_limit_ms'], 240_000)

    def native_welcome_fixture(self):
        target = object.__new__(installed.Allocation)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target.host = SimpleNamespace(state=directory, uid=os.geteuid(), gid=os.getegid())
        identity = {field: str(uuid4()) for field in installed.IDENTITY}
        target.prepared = (None, identity)
        state = {'schema': 'paperclip.runner.durable.state.v1', 'lifecycle': 'ready', **identity}
        path = directory / 'runner-state.json'
        path.touch(mode=0o600)
        return target, state, path

    def test_only_secure_native_welcome_counts_as_authenticated(self):
        target, state, path = self.native_welcome_fixture()
        for version, accepted in ((True, False), ('3', False), (0, False), (None, False),
                                  (4, False), (1, True), (2, True), (3, True)):
            with self.subTest(version=version):
                path.write_text(json.dumps({**state, 'lastConnectionProtocolVersion': version}), encoding='utf-8')
                self.assertEqual(target.prp_authenticated(), accepted)
        path.write_text(json.dumps({**state, 'runId': str(uuid4()), 'lastConnectionProtocolVersion': 3}),
                        encoding='utf-8')
        self.assertFalse(target.prp_authenticated())
        path.write_text(json.dumps({**state, 'lastConnectionProtocolVersion': 3}), encoding='utf-8')
        path.chmod(0o644)
        self.assertFalse(target.prp_authenticated())

    def test_changed_tools_between_prepare_and_dispatch_settles_without_runner(self):
        target, _, _ = self.native_welcome_fixture()
        target.stopped, target.drained = threading.Event(), threading.Event()
        target.worker = target.startup = target.managed = target.exit_code = None
        target.settings = {'version': 'fixture'}
        target.scope = {'runId': str(uuid4())}
        target.generation, target.launch_spec = 'fixture', ('fixture-ticket', {})
        target.deadline = time.monotonic() + 10
        target._instruction_release = ('old', '1', 'a' * 64, ())
        target.reservation = SimpleNamespace(
            stop=lambda: {'settlement': 'confirmed', 'run_id': target.scope['runId']})
        info = {'version': '1', 'build': 'a' * 64, 'instructions': []}
        with (patch('paperclip_project_cap._tool_publication', return_value=nullcontext(('other', 9, info))),
              patch.object(native, 'launch_runner') as launch, patch.object(target, 'withdraw_prelaunch')):
            target.decide_start(target.generation, True)
            target.worker.join(2)
            launch.assert_not_called()
        self.assertFalse(target.worker.is_alive())
        self.assertTrue(target.stopped.is_set() and target.drained.is_set())

    def test_secure_v3_outlives_startup_deadline_but_missing_welcome_still_times_out(self):
        for welcomed in (False, True):
            with self.subTest(welcomed=welcomed):
                target, state, path = self.native_welcome_fixture()
                if welcomed:
                    state['lastConnectionProtocolVersion'] = 3
                path.write_text(json.dumps(state), encoding='utf-8')
                target.stopped, target.drained = threading.Event(), threading.Event()
                target._lifetime_owner = ('fixture.service', 'fixture-invocation')
                target.worker = target.startup = target.managed = target.exit_code = None
                target.settings = {'version': 'fixture'}
                target.generation, target.launch_spec, target.deadline = 'fixture', ('fixture-ticket', {}), 10
                clock, running_ticks = [0], []
                runner = SimpleNamespace(returncode=None)
                runner.poll = lambda: runner.returncode

                def tick(_timeout):
                    clock[0] += 20
                    return target.stopped.is_set()

                def executor_stopped():
                    running_ticks.append(clock[0])
                    if clock[0] == 40:
                        runner.returncode = 0  # Finish normally after the startup deadline.
                    return False

                @contextmanager
                def launch(*args, observe_spawn, **kwargs):
                    observe_spawn(runner)
                    try:
                        yield runner
                    finally:
                        if target.stopped.is_set():
                            runner.returncode = -15  # Simulate the unchanged drain path.

                welcome = Mock(return_value=True)
                target.reservation = SimpleNamespace(native_stop_requested=executor_stopped,
                                                     confirm_native_welcome=welcome)
                fake_time = SimpleNamespace(monotonic=lambda: clock[0], monotonic_ns=lambda: clock[0] * 10**9)
                with (patch.object(installed, 'time', fake_time),
                      patch.object(native, 'launch_runner', launch),
                      patch.object(target, 'withdraw_prelaunch'),
                      patch.object(target, 'postdrain_scope', return_value=None),
                      patch.object(target.stopped, 'wait', side_effect=tick)):
                    target.decide_start(target.generation, True)
                    target.worker.join(2)
                self.assertFalse(target.worker.is_alive())
                self.assertTrue(target.drained.is_set())
                self.assertEqual(target.stopped.is_set(), not welcomed)
                self.assertEqual(running_ticks, [20, 40] if welcomed else [20])
                self.assertEqual(welcome.call_count, int(welcomed))
                self.assertEqual(target.startup.phases['firstStop']['outcome'],
                                 'runner_exit' if welcomed else 'prp_authentication_timeout')

    def test_confirmed_stop_avails_exact_snapshot_but_retirement_waits_for_complete(self):
        target = object.__new__(installed.Allocation)
        target.stopped, target.drained = threading.Event(), threading.Event()
        target.completed = target.credential_observed = False
        target.worker = None
        target.startup = None
        target.scope = {'runId': str(uuid4())}
        target.prepared = None, None, 'selected-account', None, None, False
        target.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        private = target.root / 'codex'
        private.mkdir(mode=0o700)
        target.managed = native.ManagedCodexAuth(SimpleNamespace(codex_home=private, uid=os.getuid(), gid=os.getgid()),
                                                'selected-account', 'fixture-revision', synthetic_auth())
        target.managed.stage()
        target.managed.launching()
        target.reservation = SimpleNamespace(fence=lambda: None,
                                             stop=lambda: {'settlement': 'confirmed', 'run_id': target.scope['runId']})
        auth_file = private / 'auth.json'
        rotated = synthetic_auth(segment='fixture-rotated')
        auth_file.write_text(rotated)
        with self.assertRaisesRegex(ValueError, 'requires an exact drained task'):
            target.credentials('selected-account')
        target.stop()
        with self.assertRaisesRegex(ValueError, 'writeback is unconfirmed'):
            target.retire()
        with self.assertRaisesRegex(ValueError, 'writeback is unconfirmed'):
            target.complete()
        with self.assertRaisesRegex(ValueError, 'requires an exact drained task'):
            target.credentials('different-selection')
        self.assertTrue(auth_file.exists())
        self.assertEqual(target.credentials('selected-account')['content'], rotated)
        target.complete()
        target.retire()
        self.assertIsNone(target.credentials('selected-account'))
        self.assertFalse(auth_file.exists())

    def test_new_owner_cannot_allocate_or_read_after_unreconciled_channel_loss(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        abandoned = root / 'task-disconnected'
        abandoned.mkdir(mode=0o700)
        saved = abandoned / 'auth.json'
        saved.write_text(synthetic_auth())
        scope = {key: str(uuid4()) for key in installed.SCOPE}
        policy = {'company_id': scope['companyId'], 'agent_id': scope['agentId']}
        settings = {'runner_user': 'fixture-runner', 'core_user': 'fixture-core'}
        accounts = {'fixture-runner': SimpleNamespace(pw_uid=1200), 'fixture-core': SimpleNamespace(pw_uid=1201)}
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        with (patch.object(installed, 'require_lifetime_owner', return_value=guard),
              patch.object(installed, 'RUNTIME', root), patch.object(installed, 'load_policy', return_value=policy),
              patch.object(installed.postdrain, 'load', return_value=None) as retired,
              patch.object(installed, 'verify_local_profile'), patch.object(installed, 'protected_parents'),
              patch.object(installed, 'protected_control'), patch.object(installed.pwd, 'getpwnam', side_effect=accounts.get)):
            with self.assertRaisesRegex(ValueError, 'requires reconciliation'):
                installed.Allocation(settings, scope, str(uuid4()), None)
        retired.assert_called_once_with(root / installed.postdrain.RETIRED)
        self.assertEqual(list(root.iterdir()), [abandoned])
        self.assertEqual(saved.read_text(), synthetic_auth())

    def test_isolated_service_entrypoint_refuses_a_source_checkout(self):
        result = subprocess.run([sys.executable, '-I', '-S', installed.__file__],
                                capture_output=True, text=True, timeout=2)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, 'Protected native owner unavailable\n')

    def test_subscription_is_staged_in_private_home_and_core_can_read_rotation(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = directory / 'codex'
        home.mkdir(mode=0o700)
        host = SimpleNamespace(codex_home=home, uid=os.getuid(), gid=os.getgid())
        auth = native.ManagedCodexAuth(host, 'managed-account', 'version-one', synthetic_auth())
        self.assertFalse((home / 'auth.json').exists())
        with self.assertRaisesRegex(ValueError, 'does not match'):
            auth.snapshot('managed-account')
        auth.stage()
        source = home / 'auth.json'
        self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o600)
        self.assertEqual(source.read_text(), synthetic_auth())
        self.assertEqual(tomllib.loads((home / 'config.toml').read_text()), {
            'cli_auth_credentials_store': 'file', 'forced_login_method': 'chatgpt',
            'model_provider': 'openai', 'web_search': 'disabled',
            'check_for_update_on_startup': False, 'analytics': {'enabled': False},
        })
        with self.assertRaisesRegex(ValueError, 'already consumed'):
            auth.stage()
        auth.launching()
        with self.assertRaisesRegex(ValueError, 'writeback is unconfirmed'):
            auth.forget()
        self.assertTrue(source.exists())
        with self.assertRaisesRegex(ValueError, 'does not match'):
            auth.snapshot('other-account')
        rotated = synthetic_auth(segment='fixture-rotated')
        source.write_text(rotated)
        snapshot = auth.snapshot('managed-account')
        self.assertEqual(snapshot, {'type': 'auth-file', 'provider': 'codex', 'content': rotated})
        source.write_text(synthetic_auth(account='other-seat'))
        with self.assertRaisesRegex(ValueError, 'changed accounts'):
            auth.snapshot('managed-account')
        auth.forget(writeback_complete=True)
        self.assertFalse(source.exists())

    def test_api_key_and_mixed_auth_are_refused_by_privileged_owner(self):
        for content in ('{"OPENAI_API_KEY":"synthetic-key"}',
                        synthetic_auth().replace('null', '"synthetic-key"'),
                        synthetic_auth().replace('"chatgpt"', '"apikey"'),
                        '{"tokens":{},"tokens":{}}'):
            with self.subTest(case=len(content)), self.assertRaises(ValueError):
                native.ManagedCodexAuth(None, 'managed', 'revision', content)

    def test_snapshot_refuses_symlink_and_aborted_launch_unlinks_only_its_file(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = directory / 'codex'
        home.mkdir(mode=0o700)
        auth = native.ManagedCodexAuth(SimpleNamespace(codex_home=home, uid=os.getuid(), gid=os.getgid()),
                                       'managed', 'revision', synthetic_auth())
        auth.stage()
        unrelated = directory / 'other.json'
        unrelated.write_text('disposable')
        (home / 'auth.json').unlink()
        (home / 'auth.json').symlink_to(unrelated)
        auth.launching()
        with self.assertRaises(OSError):
            auth.snapshot('managed')
        auth.forget(writeback_complete=True)
        self.assertEqual(unrelated.read_text(), 'disposable')

    def test_private_routes_remain_bound_to_their_own_process(self):
        code = """import socket, sys
with socket.socket() as listener:
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    sys.stdin.readline()
"""
        def start():
            return subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True)
        with start() as first, start() as second:
            try:
                with (patch.object(native, 'PRIVATE_PRP_PORT', int(first.stdout.readline())),
                      patch.object(native, 'SECOND_PRP_PORT', int(second.stdout.readline())),
                      patch.object(native, 'require_local_prp_name')):
                    run, generation = str(uuid4()), str(uuid4())
                    self.assertTrue(native.owns_prp_listener(first))
                    for process, secondary in ((first, True), (second, False)):
                        with self.assertRaisesRegex(ValueError, 'listener is unavailable'):
                            native.private_prp_endpoint(process, run, generation, secondary=secondary)
                    endpoint = native.private_prp_endpoint(second, run, generation, secondary=True)
                    self.assertEqual(endpoint['secretHeaders'], [{'name': 'X-DevStack-Runner', 'value': '2'}])
                    first.stdin.close()
                    self.assertEqual(first.wait(timeout=3), 0)
                    self.assertFalse(native.owns_prp_listener(first))
                    self.assertEqual(native.private_prp_endpoint(second, run, generation, secondary=True), endpoint)
            finally:
                first.stdin.close()
                second.stdin.close()

    def test_exact_runner_pid_owns_the_private_loopback_listener(self):
        parent = socket.socket()
        with parent:
            parent.bind(('127.0.0.1', 0))
            port = parent.getsockname()[1]
        code = """import socket, sys
with socket.socket() as listener:
    listener.bind(('127.0.0.1', int(sys.argv[1])))
    listener.listen()
    print('ready', flush=True)
    sys.stdin.readline()
"""
        with subprocess.Popen([sys.executable, '-c', code, str(port)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as runner:
            try:
                self.assertEqual(runner.stdout.readline(), 'ready\n')
                with (patch.object(native, 'PRIVATE_PRP_PORT', port),
                      patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, 1, 6, '', ('127.0.0.1', 443))])):
                    run, generation = str(uuid4()), str(uuid4())
                    endpoint = native.private_prp_endpoint(runner, run, generation)
                    self.assertEqual(endpoint, {'kind': 'authenticated_websocket',
                                     'websocketUrl': f'wss://devstack.test/api/runner/v1/connect/{run}',
                                     'generation': generation, 'secretHeaders': []})
                    with self.assertRaisesRegex(ValueError, 'listener is unavailable'):
                        native.private_prp_endpoint(SimpleNamespace(pid=os.getpid(), poll=lambda: None), run, generation)
            finally:
                runner.stdin.close()
                runner.wait(timeout=3)

    @unittest.skipIf(os.getuid() == 0, 'requires an unprivileged synthetic Core peer')
    def test_socket_peer_must_be_the_exact_enrolled_core_pid(self):
        sock, peer = socket.socketpair()
        settings = {'core_user': __import__('pwd').getpwuid(os.getuid()).pw_name, 'core_unit': 'fixture.service'}
        with sock, peer:
            with patch.object(installed.subprocess, 'check_output', return_value=b'1\n'):
                with self.assertRaisesRegex(ValueError, 'not the enrolled Core'):
                    installed.expected_core(sock, settings)
            with patch.object(installed.subprocess, 'check_output', return_value=str(os.getpid()).encode()):
                self.assertEqual(installed.expected_core(sock, settings), os.getpid())

    def test_verified_idle_channel_is_cleared_on_eof(self):
        server, client = socket.socketpair()
        tick = threading.Event()
        watchdog = Mock(poll_seconds=1)
        watchdog.heartbeat.side_effect = lambda **kwargs: tick.set()
        with server, client, patch.object(installed, 'expected_core', return_value=567):
            thread = threading.Thread(target=installed.serve, args=(server, {}), kwargs={'watchdog': watchdog})
            thread.start()
            try:
                self.assertTrue(tick.wait(2))
                watchdog.heartbeat.assert_any_call(can_kick=True, peer_pid=567)
            finally:
                client.shutdown(socket.SHUT_WR)
                thread.join(2)
            self.assertFalse(thread.is_alive())
            watchdog.clear_channel.assert_called_once_with()

    def test_private_channel_has_no_shell_or_unknown_task_operation(self):
        server, client = socket.socketpair()
        with server, client, patch.object(installed, 'expected_core'):
            def run():
                installed.serve(server, {})
            thread = threading.Thread(target=run)
            thread.start()
            try:
                with client.makefile('rb') as replies:
                    for method in ('exec', 'credentials', 'connection'):
                        client.sendall(json.dumps({'id': 1, 'op': method, 'params': {'taskId': str(uuid4())}}).encode() + b'\n')
                        self.assertIn('error', json.loads(replies.readline()))
            finally:
                client.shutdown(socket.SHUT_WR)
                thread.join(2)
            self.assertFalse(thread.is_alive())

    def test_owner_admission_journal_distinguishes_refusals_and_preserves_reservation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receiver = self.journal_receiver(root / 'journal.sock')
        receiver.settimeout(2)
        target = object.__new__(installed.Allocation)
        target.root = root / 'allocation'
        target.root.mkdir()
        target.host = SimpleNamespace(home=target.root, codex_home=target.root, state=target.root)
        target.id = str(uuid4())
        target.scope = {key: str(uuid4()) for key in installed.SCOPE}
        target.expiry = int(time.time() * 1000) + 10_000
        target._lifetime_owner = None
        target.lease_deadline_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 10**10
        target.settings = {'version': 'fixture-runner', 'digest': 'fixture-digest'}
        target.stopped, target.drained = threading.Event(), threading.Event()
        target.completed = False
        target.prepared = target.reservation = target.managed = target.worker = target.startup = None
        identity = {key: str(uuid4()) for key in installed.IDENTITY}
        identity['runId'] = target.scope['runId']
        project, account = str(uuid4()), 'synthetic-private-account'
        config = target.id + ':protected-read-only'
        proof = hashlib.sha256(json.dumps({'configurationId': config, 'projectIds': [project], 'provider': 'openai'},
                                           sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        prepare = {'taskId': target.id, 'projectId': project, 'identity': identity, 'accountIdentity': account,
                   'readOnly': False}
        start = {'taskId': target.id, 'identity': identity, 'ticket': 'synthetic-private-ticket', 'readOnly': False,
                 'gate': {'leaseId': identity['environmentLeaseId'], 'projectId': project,
                          'projectAuthDigest': proof, 'generation': str(uuid4()), 'deadlineAtMs': target.expiry},
                 'launch': {'runnerVersion': 'fixture-runner', 'runnerDigest': 'fixture-digest',
                            'lifecyclePolicy': {'mode': 'per_turn', 'idleTimeoutMs': None},
                            'maxOutboxBytes': 2, 'p0ReserveBytes': 1},
                 'managed': {'accountIdentity': account, 'credentialIdentity': 'fixture-revision',
                             'credential': {'type': 'auth-file', 'provider': 'codex',
                                            'content': '{"tokens":{"id_token":"synthetic-private-malformed"}}'}}}
        session = SimpleNamespace(request=lambda: {'profile': 'read-only'})
        grant = object()
        error = {'id': 1, 'error': 'DevStack native owner could not confirm the requested operation'}
        server, client = socket.socketpair()
        client.settimeout(2)
        with (server, client, patch.object(installed, 'expected_core') as expected_core,
              patch.object(target, 'record_prelaunch'),
              patch.object(installed, 'protected_never_staged', return_value=None),
              patch.object(installed, 'Allocation', return_value=target),
              patch.object(installed, 'PendingNativeStart') as reserve,
              patch.object(installed, 'native_registry_lock', side_effect=[BlockingIOError('synthetic-private-lock'),
                                                                  nullcontext()])):
            reserve.project_grant.return_value = None, session, 'fixture-cap'
            reserve.grant_identity.return_value = grant
            reserve.return_value.stop.return_value = {'settlement': 'confirmed', 'run_id': identity['runId']}
            thread = threading.Thread(target=installed.serve, args=(server, target.settings))
            thread.start()
            try:
                with client.makefile('rb') as replies:
                    def call(op, params):
                        client.sendall(json.dumps({'id': 1, 'op': op, 'params': params}).encode() + b'\n')
                        return json.loads(replies.readline())

                    def event(op, phase, outcome):
                        data = json.loads(self.journal_message(receiver))
                        self.assertIs(type(data['elapsedMs']), int)
                        self.assertLessEqual(data['elapsedMs'], 180_000)
                        self.assertLessEqual(0, data.pop('elapsedMs'))
                        self.assertEqual(data, {'event': 'devstack.native-runner-admission', 'operation': op,
                                                'entered': True, 'phase': phase, 'outcome': outcome})

                    acquired = call('acquire', {'creationId': target.id, 'scope': target.scope,
                                                'expiresAt': target.expiry})
                    self.assertEqual(acquired['result']['taskId'], target.id)
                    self.assertEqual(call('prepare', prepare), error)
                    event('prepare', 'prepare_registry', 'busy')
                    self.assertEqual(call('prepare', prepare)['result']['configurationId'], config)
                    event('prepare', 'prepare_checkpoint', 'accepted')
                    self.assertEqual(call('request_start', start), error)
                    event('request_start', 'start_managed_shape', 'refused')
                    reserve.assert_not_called()
                    start['managed']['credential']['content'] = synthetic_auth()
                    reserve.side_effect = BlockingIOError('synthetic-private-reservation-lock')
                    self.assertEqual(call('request_start', start), error)
                    event('request_start', 'start_reservation', 'busy')
                    self.assertIsNone(target.reservation)
                    for error_type, phase in ((installed.LedgerFull, 'start_ledger_capacity'),
                                              (installed.LedgerUnavailable, 'start_ledger_storage')):
                        reserve.side_effect = error_type('synthetic-private-ledger-details')
                        self.assertEqual(call('request_start', start), error)
                        event('request_start', phase, 'refused')
                        self.assertIsNone(target.reservation)
                    reserve.reset_mock(side_effect=True)
                    self.assertEqual(call('request_start', start), {'id': 1, 'result': {
                        'generation': start['gate']['generation'],
                    }})
                    event('request_start', 'start_reservation', 'accepted')
                    reserve.assert_called_once()
                    self.assertIs(reserve.call_args.kwargs['prepared_grant'], grant)
                    self.assertTrue(reserve.call_args.args[0].read_only)
                    self.assertIsNone(call('stop', {'taskId': target.id})['result'])
            finally:
                client.shutdown(socket.SHUT_WR)
                thread.join(2)
            self.assertFalse(thread.is_alive())
            expected_core.assert_called_once_with(server, target.settings)
        self.assertFalse(target.root.exists())

    def test_stopped_prelaunch_allocation_retires_without_reopening(self):
        self.check_retire_with_journal()

    def test_saturated_journal_does_not_block_the_next_rpc_or_cleanup(self):
        self.check_retire_with_journal(saturated=True)

    def check_retire_with_journal(self, *, saturated=False):
        run = str(uuid4())
        first_id, next_id = str(uuid4()), str(uuid4())
        scope = {'runId': run}
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal_path = root / 'journal.sock'
        receiver = self.journal_receiver(journal_path)
        fillers = 0
        if saturated:
            # Use fresh senders so their send buffers cannot be the bottleneck.
            for fillers in range(4096):
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as sender:
                    try:
                        sender.sendto(b'fixture-fill', str(journal_path))
                    except BlockingIOError:
                        break
            else:
                self.fail('fixture journal queue did not become full')
            self.assertGreater(fillers, 0)
        server, client = socket.socketpair()
        client.settimeout(2)
        allocation_type = installed.Allocation

        def fresh(settings, scope, creation, expiry):
            allocation = object.__new__(allocation_type)
            allocation.id, allocation.scope, allocation.expiry = creation, scope, expiry
            allocation.root = root / creation
            allocation.root.mkdir()
            allocation.stopped = threading.Event()
            allocation.drained = threading.Event()
            allocation.prepared = allocation.managed = allocation.reservation = allocation.process = None
            allocation.exit_code = None
            allocation.completed = False
            allocation.startup = None
            if creation == next_id:
                allocation.startup = installed.RunnerStartupObservation()
                allocation.startup.spawned(SimpleNamespace(returncode=23))
                self.addCleanup(lambda: self.assertTrue(allocation.startup.reported))
            return allocation

        settings = {'digest': 'fixture-artifact', 'version': 'fixture-version'}
        with (server, client, patch.object(installed, 'expected_core'),
              patch.object(installed, 'protected_never_staged', return_value=None),
              patch.object(installed, 'Allocation', fresh)):
            thread = threading.Thread(target=installed.serve, args=(server, settings))
            thread.start()
            try:
                with client.makefile('rb') as replies:
                    def call(operation, parameters):
                        client.sendall(json.dumps({'id': 1, 'op': operation, 'params': parameters}).encode() + b'\n')
                        return json.loads(replies.readline())

                    acquired = {'creationId': first_id, 'scope': scope, 'expiresAt': 123}
                    self.assertEqual(call('acquire', acquired)['result']['taskId'], first_id)
                    if saturated:
                        self.assertIn('error', call('request_start', {'taskId': next_id}))
                    self.assertIsNone(call('stop', {'taskId': first_id})['result'])
                    self.assertIn('error', call('acquire', acquired))
                    self.assertIn('error', call('decide_start', {'taskId': first_id,
                                                               'generation': str(uuid4()), 'allowed': True}))
                    self.assertEqual(call('acquire', {**acquired, 'creationId': next_id})['result']['taskId'], next_id)
                    self.assertFalse((root / first_id).exists())
                    self.assertEqual(call('status', {'taskId': first_id})['result']['phase'], 'cancelled')
                    late = dict(taskId=first_id, leaseId=str(uuid4()), accountIdentity='fixture-selection')
                    self.assertIn('error', call('credentials', late))
                    with patch.object(installed, 'confirm_empty_retired_snapshot', return_value=None) as confirm:
                        self.assertIsNone(call('credentials', late)['result'])
                        confirm.assert_called_once_with(late, run)
                    self.assertEqual(call('status', {'taskId': next_id})['result']['phase'], 'preparing')
                    self.assertIsNone(call('retire', {'taskId': next_id})['result'])
                    self.assertEqual(call('status', {'taskId': next_id})['result']['phase'], 'cancelled')
                    self.assertTrue((root / next_id).is_dir())
                    if not saturated:
                        event = json.loads(self.journal_message(receiver))
                        self.assertEqual(event['firstStop']['outcome'], 'core_request')
                        self.assertEqual(event['runnerExit'], {'outcome': 'exit', 'code': 23})
                        self.assertEqual(event['processDrain'], 'confirmed')
            finally:
                client.shutdown(socket.SHUT_WR)
                thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertFalse((root / next_id).exists())
        for _ in range(fillers):
            self.assertEqual(receiver.recv(2048), b'fixture-fill')
        with self.assertRaises(BlockingIOError):
            receiver.recv(2048)
