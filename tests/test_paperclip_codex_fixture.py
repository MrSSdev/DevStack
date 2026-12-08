import base64
import hashlib
import io
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import select
import shlex
import signal
import stat
import subprocess
import sys
import threading
import tomllib
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from paperclip_codex_fixture import APP_OUTPUT, TASK_PREFIX, AppWire, FixtureOutput, task_payload, task_result
import paperclip_codex_fixture as fixture
import project_executor


class CodexFixtureOutput(unittest.TestCase):
    def setUp(self):
        self.proof, writer = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, self.proof)
        self.addCleanup(os.close, writer)
        self.witness = FixtureOutput(writer)

    def notify(self, method, seq, process='app-test', **fields):
        params = {'processId': process, 'seq': seq, **fields}
        self.witness(json.dumps({'method': 'process/' + method, 'params': params}).encode() + b'\n')

    def stdout(self, seq, chunk):
        self.notify('output', seq, stream='stdout', chunk=base64.b64encode(chunk).decode())

    def assert_no_proof(self):
        with self.assertRaises(BlockingIOError):
            os.read(self.proof, 1)

    def test_matching_prefix_followed_by_stdout_after_exit_fails(self):
        self.stdout(1, APP_OUTPUT)
        self.notify('exited', 2, exitCode=0)
        self.assert_no_proof()
        self.stdout(3, b'unexpected trailing stdout\n')
        self.notify('closed', 4)
        self.assert_no_proof()

    def test_expected_stdout_can_finish_between_exit_and_close(self):
        self.stdout(1, APP_OUTPUT[:-1])
        self.notify('exited', 2, exitCode=0)
        self.stdout(3, APP_OUTPUT[-1:])
        self.assert_no_proof()
        self.notify('closed', 4)
        self.assertEqual(os.read(self.proof, 1), b'+')

    def test_close_waits_for_successful_exit_notification_of_same_process(self):
        self.stdout(1, APP_OUTPUT)
        self.notify('closed', 3)
        self.notify('exited', 2, process='another-process', exitCode=0)
        self.assert_no_proof()
        self.notify('exited', 2, exitCode=0)
        self.assertEqual(os.read(self.proof, 1), b'+')

    def test_close_with_failed_exit_does_not_prove_stdout(self):
        self.stdout(1, APP_OUTPUT)
        self.notify('exited', 2, exitCode=1)
        self.notify('closed', 3)
        self.assert_no_proof()

    def test_close_with_wrong_hash_does_not_prove_stdout(self):
        self.stdout(1, APP_OUTPUT[:-1] + b'!')
        self.notify('exited', 2, exitCode=0)
        self.notify('closed', 3)
        self.assert_no_proof()

    def subscription_start(self, **overrides):
        return {'id': 42, 'method': 'process/start', 'params': {
            'processId': 'app-test', 'argv': fixture.SUBSCRIPTION_ARGV,
            'cwd': 'file:///workspace', 'tty': False, 'pipeStdin': False,
            'metadata': {'threadId': 'thread', 'toolCallId': 'call'}, **overrides,
        }}

    def test_subscription_refuses_wrong_command_cwd_pty_and_duplicate_starts(self):
        with os.fdopen(os.open(os.devnull, os.O_WRONLY), 'wb') as sink:
            witness = fixture.SubscriptionOutput(sink.fileno())
            for overrides in ({'argv': ['/usr/bin/printf', 'before\n']},
                              {'argv': ['/usr/bin/bash', '-lc', fixture.SUBSCRIPTION_COMMAND]},
                              {'cwd': 'file:///'}, {'tty': True}, {'pipeStdin': True}):
                with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, 'Unexpected subscription command'):
                    witness.permit(self.subscription_start(**overrides))
                self.assertIsNone(witness.process)
            witness.permit(self.subscription_start())
            with self.assertRaisesRegex(ValueError, 'Unexpected subscription command'):
                witness.permit(self.subscription_start(processId='another'))

    def test_subscription_process_read_is_bound_to_the_one_approved_process(self):
        witness = fixture.SubscriptionOutput(None)
        read = {'id': 43, 'method': 'process/read', 'params': {'processId': 'app-test', 'afterSeq': 0}}
        with self.assertRaisesRegex(ValueError, 'Unexpected subscription executor request'):
            witness.permit(read)
        witness.permit(self.subscription_start())
        witness.permit(read)
        for request in ({**read, 'params': {'processId': 'other-process'}}, {**read, 'method': 'process/write'}):
            with self.subTest(request=request), self.assertRaisesRegex(ValueError, 'Unexpected subscription executor request'):
                witness.permit(request)

    def test_subscription_checks_for_sigterm_after_waiting_to_forward_a_start(self):
        frame = json.dumps(self.subscription_start()).encode() + b'\n'
        for signals in ([{signal.SIGTERM}], [set(), {signal.SIGTERM}]):
            with self.subTest(check=len(signals)):
                reader, writer = os.pipe()
                clean_eof = threading.Event()
                try:
                    with patch.object(fixture.os, 'fdopen', return_value=io.BytesIO(frame)), \
                            patch.object(fixture.signal, 'sigpending', side_effect=signals), \
                            patch.object(fixture.select, 'select', return_value=([], [writer], [])) as writable:
                        fixture.forward_subscription_requests(writer, fixture.SubscriptionOutput(None), clean_eof)
                    writable.assert_called_once_with([], [writer], [])
                    self.assertFalse(clean_eof.is_set())
                    self.assertEqual(os.read(reader, 4096), b'')
                finally:
                    os.close(reader)

    def test_subscription_relay_receipt_requires_clean_final_status(self):
        def encode(data):
            return json.dumps(data).encode() + b'\n'

        def read_line(stream):
            self.assertTrue(select.select([stream], [], [], 3)[0])
            return stream.readline()

        start = encode(self.subscription_start())
        denied = encode(self.subscription_start(argv=['/usr/bin/printf', 'before\n'], processId='other-process'))
        reply = [encode({'id': 42, 'result': {'processId': 'app-test'}})]
        for seq, method, fields in (
                (1, 'output', {'stream': 'stdout', 'chunk': base64.b64encode(fixture.SUBSCRIPTION_OUTPUT).decode()}),
                (2, 'exited', {'exitCode': 0}), (3, 'closed', {})):
            reply.append(encode({'method': 'process/' + method, 'params': {'processId': 'app-test', 'seq': seq, **fields}}))
        read = encode({'id': 43, 'method': 'process/read', 'params': {'processId': 'app-test', 'afterSeq': 0}})
        read_reply = encode({'id': 43, 'result': {'chunks': [
            {'seq': 1, 'stream': 'stdout', 'chunk': base64.b64encode(fixture.SUBSCRIPTION_OUTPUT).decode()},
        ]}})
        for outcome in ('clean-eof', 'sigterm', 'sigterm-before-start', 'sigterm-before-setup',
                        'before-output', 'after-output', 'missing-close',
                        'request-tail', 'response-tail', 'invalid-response', 'extra-exit'):
            with self.subTest(outcome=outcome), ExitStack() as stack:
                def pipe():
                    reader, writer = os.pipe()
                    return (stack.enter_context(os.fdopen(reader, 'rb', buffering=0)),
                            stack.enter_context(os.fdopen(writer, 'wb', buffering=0)))

                requests, worker_input = pipe()
                worker_output, responses = pipe()
                proof, proof_output = pipe()
                descriptors = (worker_output.fileno(), worker_input.fileno(), proof_output.fileno())
                child = stack.enter_context(subprocess.Popen(
                    [sys.executable, '-I', '-S', '-B', '-c',
                     'import sys; sys.path.insert(0, sys.argv[1]); '
                     'from paperclip_codex_fixture import relay_subscription; '
                     'raise SystemExit(not relay_subscription(*map(int, sys.argv[2:])))',
                     str(Path(fixture.__file__).parent), *map(str, descriptors)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=descriptors, bufsize=0))
                stack.callback(child.kill)
                for descriptor in (worker_output, worker_input, proof_output):
                    descriptor.close()
                if outcome == 'sigterm-before-start':
                    initialize = encode({'id': 1, 'method': 'initialize'})
                    child.stdin.write(initialize)
                    self.assertEqual(read_line(requests), initialize)
                    child.send_signal(signal.SIGTERM)
                    child.stdin.write(start)
                    self.assertEqual(read_line(requests), b'')
                    child.stdin.close()
                    responses.close()
                    self.assertEqual(child.wait(timeout=3), 1)
                    self.assertEqual(proof.read(), b'')
                    continue
                child.stdin.write(start)
                self.assertEqual(read_line(requests), start)
                if outcome == 'before-output':
                    child.stdin.write(denied)
                    self.assertEqual(read_line(requests), b'')
                frames = reply[:-1] if outcome == 'missing-close' else reply
                responses.write(b''.join(frames))
                self.assertEqual([read_line(child.stdout) for _ in frames], frames)
                signal_sent = outcome in ('sigterm', 'sigterm-before-setup')
                if signal_sent:
                    child.send_signal(signal.SIGTERM)
                if outcome != 'before-output':
                    child.stdin.write(read)
                    self.assertEqual(read_line(requests), read)
                    responses.write(read_reply)
                    self.assertEqual(read_line(child.stdout), read_reply)
                self.assertFalse(select.select([proof], [], [], 0)[0])
                if outcome == 'sigterm-before-setup':
                    child.stdin.write(encode({'id': 44, 'method': 'environmentConfig/read'}))
                    self.assertEqual(read_line(requests), b'')
                if outcome == 'after-output':
                    child.stdin.write(denied)
                    self.assertEqual(read_line(requests), b'')
                if outcome == 'request-tail':
                    child.stdin.write(read[:-1])
                if outcome == 'response-tail':
                    responses.write(read_reply[:-1])
                if outcome == 'invalid-response':
                    responses.write(b'{}\n')
                    self.assertEqual(read_line(child.stdout), b'{}\n')
                if outcome == 'extra-exit':
                    responses.write(reply[2])
                    self.assertEqual(read_line(child.stdout), reply[2])
                if outcome != 'clean-eof' and not signal_sent:
                    child.send_signal(signal.SIGTERM)
                    self.assertFalse(select.select([proof], [], [], 0)[0])
                child.stdin.close()
                responses.close()
                success = outcome in ('clean-eof', 'sigterm')
                self.assertEqual(child.wait(timeout=3), int(not success))
                expected = fixture.subscription_receipt('thread', 'call') if success else b''
                self.assertEqual(proof.read(), expected)

    def test_subscription_witness_needs_exact_start_and_ack_even_with_early_events(self):
        reader, writer = os.pipe2(os.O_NONBLOCK)
        try:
            self.witness = fixture.SubscriptionOutput(writer)
            self.stdout(1, fixture.SUBSCRIPTION_OUTPUT)
            self.notify('exited', 2, exitCode=0)
            self.notify('closed', 3)
            with self.assertRaises(BlockingIOError):
                os.read(reader, 1)
            self.assertFalse(self.witness.finish())
            self.witness = fixture.SubscriptionOutput(writer)
            self.witness.permit(self.subscription_start())
            self.stdout(1, fixture.SUBSCRIPTION_OUTPUT)
            self.notify('exited', 2, exitCode=0)
            self.notify('closed', 3)
            with self.assertRaises(BlockingIOError):
                os.read(reader, 1)
            self.witness.record({'id': 42, 'result': {'processId': 'app-test'}})
            with self.assertRaises(BlockingIOError):
                os.read(reader, 1)
            self.assertTrue(self.witness.finish())
            self.assertEqual(os.read(reader, 32), fixture.subscription_receipt('thread', 'call'))
        finally:
            os.close(reader)
            os.close(writer)


class CodexAssignedTask(unittest.TestCase):
    def test_private_canary_uses_atomic_replacement_and_bounded_generations(self):
        with TemporaryDirectory() as work:
            home = Path(work)
            canary = home / fixture.PRIVATE_CANARY
            fixture.advance_private_canary(home)
            with canary.open('rb') as previous:
                fixture.advance_private_canary(home)
                self.assertEqual(previous.read(), fixture.CANARY_PREFIX + b'1\n')
                self.assertEqual(canary.read_bytes(), fixture.CANARY_PREFIX + b'2\n')
                self.assertNotEqual(os.fstat(previous.fileno()).st_ino, canary.stat().st_ino)
                self.assertEqual(canary.stat().st_mode & 0o777, 0o600)
            fixture.advance_private_canary(home)
            with self.assertRaisesRegex(ValueError, 'Unexpected private state generation'):
                fixture.advance_private_canary(home)
            self.assertEqual(canary.read_bytes(), fixture.CANARY_PREFIX + b'3\n')
            self.assertEqual(sorted(home.iterdir()), [canary])

    def test_complete_frame_is_refused_if_lease_expires_during_validation(self):
        payload = task_payload({'title': 'Fixture', 'description': 'Read, edit, and test.'})
        deadline = 1_000_000_000
        with patch.object(fixture.select, 'select', return_value=([0], [], [])), \
                patch.object(fixture.os, 'read', return_value=b'+' + payload + b'\n') as read, \
                patch.object(fixture.time, 'clock_gettime_ns', side_effect=[0, 0, deadline]), \
                self.assertRaisesRegex(ValueError, 'Paperclip release expired'):
            fixture.read_released_task(deadline)
        read.assert_called_once()

    def test_lease_expiry_in_preparation_prevents_synthetic_model_start(self):
        payload = task_payload({'title': 'Fixture', 'description': 'Read, edit, and test.'})
        deadline = 1_000_000_000
        account = SimpleNamespace(pw_uid=123, pw_gid=123)
        namespace_os = Mock(wraps=os)
        namespace_os.stat.return_value = object()
        namespace_os.path.samestat.return_value = False
        with TemporaryDirectory() as work, patch.object(fixture, 'read_released_task', return_value=payload), \
                patch.object(fixture, 'os', namespace_os), \
                patch.object(fixture.time, 'clock_gettime_ns', side_effect=[0, deadline]), \
                patch.object(fixture.subprocess, 'Popen',
                             side_effect=AssertionError('Expired lease started a child')) as start, \
                self.assertRaisesRegex(ValueError, 'Paperclip release expired'):
            fixture.run(Path(work), None, account, [], (), deadline)
        start.assert_not_called()

    def test_expired_lease_never_publishes_the_next_tls_listener(self):
        for phase, unix_bind, unix_listen, tcp_bind in (
                ('unix-prepare', False, False, False),
                ('unix-permissions', True, False, False),
                ('tcp-prepare', True, True, False),
                ('tcp-bind', True, True, True)):
            with self.subTest(phase=phase), TemporaryDirectory() as work:
                deadline = 1_000_000_000
                clock = Mock(return_value=0)
                account = SimpleNamespace(pw_uid=123, pw_gid=123)
                unix = MagicMock()
                tcp = MagicMock()
                namespace_os = Mock(wraps=os)
                namespace_os.stat.return_value = object()
                namespace_os.path.samestat.return_value = False
                namespace_os.path.lexists.side_effect = lambda path: path == fixture.TLS_FIXTURE
                namespace_os.read.return_value = b'ready\n'
                model = Mock()
                model.poll.return_value = 0

                def expire_at(step):
                    if step == phase:
                        clock.return_value = deadline

                def controls(*_):
                    expire_at('unix-prepare')
                    return account

                def change_owner(path, *_):
                    if path.name == 'origin.sock':
                        expire_at('unix-permissions')

                def socket_for_family(family):
                    if family == fixture.socket.AF_UNIX:
                        return unix
                    expire_at('tcp-prepare')
                    return tcp

                namespace_os.chown.side_effect = change_owner
                unix.__enter__.return_value.bind.side_effect = lambda path: Path(path).touch()
                tcp.__enter__.return_value.bind.side_effect = lambda *_: expire_at('tcp-bind')
                with patch.object(fixture, 'read_released_task', return_value=b'task'), \
                        patch.object(fixture, 'os', namespace_os), \
                        patch.object(fixture, 'tls_controls', side_effect=controls), \
                        patch.object(fixture.time, 'clock_gettime_ns', clock), \
                        patch.object(fixture.socket, 'socket', side_effect=socket_for_family), \
                        patch.object(fixture.subprocess, 'Popen', return_value=model) as start, \
                        patch.object(fixture.select, 'select', return_value=([model.stdout], [], [])), \
                        self.assertRaisesRegex(ValueError, 'Paperclip release expired'):
                    fixture.run(Path(work), None, account, [], (), deadline)
                self.assertEqual(unix.__enter__.return_value.bind.called, unix_bind)
                self.assertEqual(unix.__enter__.return_value.listen.called, unix_listen)
                self.assertEqual(tcp.__enter__.return_value.bind.called, tcp_bind)
                tcp.__enter__.return_value.listen.assert_not_called()
                self.assertEqual(start.call_count, int(unix_listen))
                self.assertFalse((Path(work) / 'tls/origin.sock').exists())

    def test_task_only_projects_bounded_utf8_title_and_description(self):
        title = 'é' * 128
        task = {'title': title, 'description': 'Read, edit, and test.\n', 'documents': ['excluded']}
        self.assertEqual(json.loads(task_payload(task)), {'title': title, 'description': task['description']})
        for changed in ({'title': title + 'é'}, {'description': 'x' * 4097}, {'description': ''},
                        {'description': ['unexpected']}):
            with self.subTest(changed=tuple(changed)), self.assertRaises(ValueError):
                task_payload({**task, **changed})

    def test_one_matching_turn_must_complete_with_the_expected_result(self):
        payload = task_payload({'title': 'Fixture', 'description': 'Read, edit, and test.'})
        completed = {'method': 'turn/completed', 'params': {
            'threadId': 'thread', 'turn': {'id': 'turn', 'status': 'completed'}}}
        for observed in (task_result(payload), 'Different task result', None):
            with self.subTest(observed=observed):
                wire = AppWire(None, 0)
                wire.request = Mock(side_effect=[{}, {'thread': {'id': 'thread'}}, {'turn': {'id': 'turn'}}])
                wire.send = Mock()
                messages = [{'method': 'item/completed', 'params': {'threadId': 'thread',
                            'turnId': 'other-turn', 'item': {'type': 'agentMessage', 'text': task_result(payload)}}}]
                if observed is not None:
                    messages.append({'method': 'item/completed', 'params': {'threadId': 'thread',
                                     'turnId': 'turn', 'item': {'type': 'agentMessage', 'text': observed}}})
                wire.receive = Mock(side_effect=[*messages, completed])
                if observed == task_result(payload):
                    wire.task(payload)
                    self.assertEqual(wire.request.call_args_list[1].args[2]['model'], 'gpt-5.4')
                    self.assertEqual(wire.request.call_args.args[2]['input'][0]['text'],
                                     TASK_PREFIX + payload.decode('utf-8'))
                else:
                    with self.assertRaises(ValueError):
                        wire.task(payload)

class SubscriptionAccount(unittest.TestCase):
    def setUp(self):
        self.address = 'pilot@example.test'
        self.user_id = 'user-fixture'
        self.account_id = 'account-fixture'
        self.digest = hashlib.sha256(b'["pilot@example.test","user-fixture","account-fixture"]').hexdigest()
        self.valid = {
            'account': {'type': 'chatgpt', 'planType': 'plus', 'email': self.address, 'workspaceName': 'Personal'},
            'userId': self.user_id,
            'requiresOpenaiAuth': True,
            'workspaceRouting': {'chatgptAccountId': self.account_id, 'backendOrigin': 'https://chatgpt.com',
                                 'accountRoutingOverride': 'NO_CONSTRAINT'},
        }
        limits = {'limitId': 'codex', 'limitName': None, 'normalModelSlug': None, 'primary': None, 'secondary': None,
                  'credits': {'hasCredits': False, 'unlimited': False, 'balance': None}, 'individualLimit': None,
                  'spendControlReached': None, 'planType': 'plus', 'rateLimitReachedType': None}
        self.usage = {'ordinaryUsageAllowed': True, 'accountId': self.account_id, 'rateLimits': limits,
                      'rateLimitsByLimitId': {'codex': limits}, 'rateLimitResetCredits': None, 'rateLimitUpsell': None}

    def wire(self, response, usage=None, *, recheck=None, thread_model='gpt-6.1-terra'):
        wire = AppWire(Mock(), 100)
        wire.request = Mock(side_effect=[{}, response, self.usage if usage is None else usage,
                                         response if recheck is None else recheck,
                                         {'thread': {'id': 'thread'}, 'model': thread_model},
                                         {'turn': {'id': 'turn'}}])
        wire.send = Mock()
        wire.receive = Mock(side_effect=[
            self.command_completed(),
            {'method': 'item/completed', 'params': {'threadId': 'thread', 'turnId': 'turn',
                                                   'item': {'type': 'agentMessage', 'text': 'before'}}},
            {'method': 'turn/completed', 'params': {'threadId': 'thread', 'turn': {'id': 'turn', 'status': 'completed'}}},
        ])
        return wire

    def command_completed(self, *, turn='turn'):
        return {'method': 'item/completed', 'params': {
            'threadId': 'thread', 'turnId': turn, 'item': {
                'type': 'commandExecution', 'id': 'call', 'command': shlex.join(fixture.SUBSCRIPTION_ARGV),
                'cwd': '/workspace', 'status': 'completed', 'exitCode': 0,
            },
        }}

    def test_subscription_preserves_matching_command_completion_before_turn_ack(self):
        wire = self.wire(self.valid)
        requests = wire.request
        real_request = AppWire.request.__get__(wire)
        responses = self.wire(self.valid).receive
        responses()
        def request(number, method, params, **kwargs):
            if method == 'turn/start':
                wire.receive = Mock(side_effect=[self.command_completed(),
                                                  {'id': number, 'result': {'turn': {'id': 'turn'}}},
                                                  responses(), responses()])
                return real_request(number, method, params, **kwargs)
            return requests(number, method, params, **kwargs)
        wire.request = request
        with patch.object(fixture, 'require_live_lease'), patch.object(fixture.select, 'select', return_value=([], [], [])):
            receipt = wire.task(fixture.subscription_task(), subscription_account=self.digest)
        self.assertEqual(wire.turn_start, 'acknowledged')
        self.assertEqual(receipt, fixture.subscription_receipt('thread', 'call'))

    def test_subscription_ignores_command_proof_from_a_different_turn(self):
        wire = self.wire(self.valid)
        wire.receive()
        remaining = wire.receive
        wire.receive = Mock(side_effect=[self.command_completed(turn='other'), remaining(), remaining()])
        with patch.object(fixture, 'require_live_lease'), patch.object(fixture.select, 'select', return_value=([], [], [])):
            with self.assertRaisesRegex(ValueError, 'Exact fixture turn did not complete'):
                wire.task(fixture.subscription_task(), subscription_account=self.digest)

    def test_subscription_refuses_other_tool_activity_before_ack_or_after_matching_command(self):
        complete = self.command_completed()
        start = {'method': 'item/started', 'params': {**complete['params'], 'item': {
            **complete['params']['item'], 'status': 'inProgress', 'exitCode': None,
        }}}
        extra_items = (
            {**start['params']['item'], 'id': 'second-command'},
            {'type': 'functionCallOutput', 'name': 'apply_patch', 'id': 'rejected-patch'},
            {'type': 'fileChange', 'status': 'failed', 'id': 'rejected-change'},
            {'type': 'dynamicToolCall', 'id': 'other-tool'},
        )
        ack = {'id': 3, 'result': {'turn': {'id': 'turn'}}}
        passive = self.wire(self.valid).receive
        passive()
        agent_message, turn_done = passive(), passive()
        for item, position in ((item, order) for item in extra_items for order in ('before-ack', 'after-command', 'buffered-tail')):
            with self.subTest(item=item['type'], position=position):
                wire = self.wire(self.valid)
                wire.request = AppWire.request.__get__(wire)
                message = {'method': 'item/started' if item['type'] == 'commandExecution' else 'item/completed',
                           'params': {'threadId': 'thread', 'turnId': 'turn', 'item': item}}
                replies = [{'id': number, 'result': result} for number, result in (
                    (1, {}), (4, self.valid), (5, self.usage), (6, self.valid),
                    (2, {'thread': {'id': 'thread'}, 'model': 'gpt-6.1-terra'}),
                )]
                events = {
                    'before-ack': [start, message, ack, complete],
                    'after-command': [ack, start, complete, message],
                    'buffered-tail': [start, complete, agent_message, turn_done, message, ack],
                }[position]
                wire.receive = Mock(side_effect=[*replies, *events])
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture.select, 'select', return_value=([], [], [])), \
                        self.assertRaisesRegex(ValueError, 'Unexpected subscription (command|tool)'):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertEqual(wire.turn_start, 'acknowledged')

    def business_responses(self):
        workspace = '123e4567-e89b-42d3-a456-426614174000'
        account = {**self.valid, 'account': {**self.valid['account'], 'planType': 'self_serve_business_prolite',
                                             'workspaceName': 'Example workspace'},
                   'workspaceRouting': {**self.valid['workspaceRouting'], 'chatgptAccountId': workspace}}
        limits = {**self.usage['rateLimits'], 'planType': 'self_serve_business_prolite',
                  'credits': {'hasCredits': False, 'unlimited': False, 'balance': '0.00'}}
        usage = {**self.usage, 'accountId': workspace, 'rateLimits': limits,
                 'rateLimitsByLimitId': {'codex': limits}}
        digest = hashlib.sha256(f'["pilot@example.test","user-fixture","{workspace}"]'.encode()).hexdigest()
        return workspace, digest, account, usage

    def test_subscription_business_pro_lite_pins_stock_workspace_plan_and_config(self):
        workspace, digest, account, usage = self.business_responses()
        wire = self.wire(account, usage)
        with patch.object(fixture, 'require_live_lease'), patch.object(fixture.select, 'select', return_value=([], [], [])):
            wire.task(fixture.subscription_task(), subscription_account=digest, business_workspace=workspace)
        self.assertEqual([call.args[1] for call in wire.request.call_args_list],
                         ['initialize', 'account/read', 'account/rateLimits/read', 'account/read',
                          'thread/start', 'turn/start'])
        self.assertNotIn(workspace, str(wire.request.call_args.args[2]))
        with TemporaryDirectory() as work:
            config = Path(work)
            executor = Mock()
            executor.stdout.fileno.return_value = 10
            executor.stdin.fileno.return_value = 11
            fixture.app_config(config, executor, None, 12, subscription=True, business_workspace=workspace)
            native = tomllib.loads((config / 'config.toml').read_text())
            self.assertEqual(native['forced_login_method'], 'chatgpt')
            self.assertEqual(native['forced_chatgpt_workspace_id'], workspace)
            self.assertEqual(native['web_search'], 'disabled')

    def test_subscription_business_pro_lite_refuses_other_route_or_identity_before_quota(self):
        workspace, digest, account, usage = self.business_responses()
        route = account['workspaceRouting']
        for fields, pin in [
            ({}, None),
            ({'account': {**account['account'], 'planType': 'business'}}, workspace),
            ({'account': {**account['account'], 'planType': 'prolite'}}, workspace),
            ({'userId': 'other-user'}, workspace),
            ({'workspaceRouting': {**route, 'chatgptAccountId': '123e4567-e89b-42d3-a456-426614174001'}}, workspace),
            ({'workspaceRouting': {**route, 'backendOrigin': 'https://other.invalid'}}, workspace),
            ({'workspaceRouting': {**route, 'accountRoutingOverride': 'us'}}, workspace),
        ]:
            with self.subTest(fields=fields, pin=pin):
                wire = self.wire({**account, **fields}, usage)
                with self.assertRaises(ValueError):
                    wire.task(fixture.subscription_task(), subscription_account=digest, business_workspace=pin)
                self.assertEqual([call.args[1] for call in wire.request.call_args_list], ['initialize', 'account/read'])

    def test_subscription_business_pro_lite_refuses_unconfirmed_inclusion_or_credit_state(self):
        workspace, digest, account, usage = self.business_responses()
        limits = usage['rateLimits']
        for fields in [
            {'ordinaryUsageAllowed': None},
            {'accountId': 'other-workspace'},
            {'rateLimits': {**limits, 'credits': None}},
            {'rateLimits': {**limits, 'credits': {**limits['credits'], 'hasCredits': True}}},
            {'rateLimits': {**limits, 'credits': {**limits['credits'], 'balance': '2.00'}}},
            {'rateLimitsByLimitId': {'codex': {**limits, 'planType': 'business'}}},
        ]:
            with self.subTest(fields=fields):
                wire = self.wire(account, {**usage, **fields})
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture.select, 'select', return_value=([], [], [])), self.assertRaises(ValueError):
                    wire.task(fixture.subscription_task(), subscription_account=digest, business_workspace=workspace)
                self.assertEqual([call.args[1] for call in wire.request.call_args_list],
                                 ['initialize', 'account/read', 'account/rateLimits/read'])

    def test_subscription_checks_exact_account_before_one_turn(self):
        wire = self.wire(self.valid)
        with patch.object(fixture, 'require_live_lease'), patch.object(fixture.select, 'select', return_value=([], [], [])):
            wire.task(fixture.subscription_task(), subscription_account=self.digest)
        self.assertEqual([call.args[1] for call in wire.request.call_args_list],
                         ['initialize', 'account/read', 'account/rateLimits/read', 'account/read',
                          'thread/start', 'turn/start'])
        self.assertEqual(wire.request.call_args_list[4].args[2]['model'], 'gpt-6.1-terra')
        for index in (1, 3):
            self.assertEqual(wire.request.call_args_list[index].args[2], {'refreshToken': False})
        self.assertEqual(wire.request.call_args_list[2].args,
                         (5, 'account/rateLimits/read', {'excludeResetCreditDetails': True}))
        self.assertEqual(wire.request.call_args.args[2]['sandboxPolicy'],
                         {'type': 'externalSandbox', 'networkAccess': 'restricted'})

    def test_subscription_stops_before_turn_if_app_server_resolves_another_model(self):
        for model in ('gpt-5.4', 'gpt-6.2-sol'):
            wire = self.wire(self.valid, thread_model=model)
            with self.subTest(model=model), patch.object(fixture, 'require_live_lease'), \
                    patch.object(fixture.select, 'select', return_value=([], [], [])):
                with self.assertRaisesRegex(ValueError, 'did not confirm the requested subscription model'):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
            self.assertEqual(wire.request.call_count, 5)
            self.assertEqual(wire.request.call_args.args[1], 'thread/start')
            self.assertEqual(wire.thread_start, 'model-mismatch')
            self.assertEqual(wire.turn_start, 'not-started')

    def test_subscription_wrong_or_missing_account_refuses_before_thread(self):
        account = self.valid['account']
        route = self.valid['workspaceRouting']
        for fields, message in [
            ({'account': None}, 'enrolled ChatGPT subscription plan'),
            ({'account': {'type': 'apiKey'}}, 'enrolled ChatGPT subscription plan'),
            ({'account': {**account, 'email': 'other@example.test'}}, 'differs from enrollment'),
            ({'account': {**account, 'planType': 'free'}}, 'enrolled ChatGPT subscription plan'),
            ({'account': {**account, 'planType': 'business'}}, 'enrolled ChatGPT subscription plan'),
            ({'userId': 'another-user'}, 'differs from enrollment'),
            ({'userId': None}, 'complete native ChatGPT identity'),
            ({'workspaceRouting': {**route, 'chatgptAccountId': 'another-account'}}, 'differs from enrollment'),
            ({'workspaceRouting': None}, 'approved default ChatGPT route'),
            ({'workspaceRouting': {**route, 'backendOrigin': 'https://other.invalid'}}, 'approved default ChatGPT route'),
            ({'workspaceRouting': {**route, 'accountRoutingOverride': 'us'}}, 'approved default ChatGPT route'),
        ]:
            with self.subTest(fields=fields):
                wire = self.wire({**self.valid, **fields})
                with self.assertRaisesRegex(ValueError, message):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertEqual([call.args[1] for call in wire.request.call_args_list], ['initialize', 'account/read'])

    def test_subscription_rechecks_the_user_after_quota_response(self):
        wire = self.wire(self.valid, recheck={**self.valid, 'userId': 'another-user'})
        with patch.object(fixture, 'require_live_lease'), \
                patch.object(fixture.select, 'select', return_value=([], [], [])), \
                self.assertRaisesRegex(ValueError, 'differs from enrollment'):
            wire.task(fixture.subscription_task(), subscription_account=self.digest)
        self.assertEqual([call.args[1] for call in wire.request.call_args_list],
                         ['initialize', 'account/read', 'account/rateLimits/read', 'account/read'])

    def test_subscription_lease_close_refuses_before_thread(self):
        wire = self.wire(self.valid)
        with patch.object(fixture, 'require_live_lease'), \
                patch.object(fixture.select, 'select', return_value=([0], [], [])), \
                self.assertRaisesRegex(ValueError, 'lease ended before dispatch'):
            wire.task(fixture.subscription_task(), subscription_account=self.digest)
        self.assertEqual([call.args[1] for call in wire.request.call_args_list], ['initialize', 'account/read'])

    def test_subscription_rejects_unconfirmed_allowance_or_available_paid_credits(self):
        invalid_usage = (
            {'ordinaryUsageAllowed': None}, {'ordinaryUsageAllowed': False},
            {'accountId': None}, {'accountId': 'different-account'},
            {'rateLimits': {'credits': None}},
            {'rateLimits': {'credits': {'hasCredits': True, 'unlimited': False}}},
            {'rateLimitsByLimitId': {'codex': {'credits': {'hasCredits': False, 'unlimited': True}}}},
        )
        responses = [{**self.usage, **fields} for fields in invalid_usage]
        responses.append(fixture.AppWireError('rpc-rejected', 'Synthetic usage error'))
        for usage in responses:
            with self.subTest(usage=usage):
                wire = self.wire(self.valid, usage)
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture.select, 'select', return_value=([], [], [])), self.assertRaises(ValueError):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertEqual([call.args[1] for call in wire.request.call_args_list],
                                 ['initialize', 'account/read', 'account/rateLimits/read'])
                self.assertEqual(wire.request.call_args.args,
                                 (5, 'account/rateLimits/read', {'excludeResetCreditDetails': True}))
                self.assertEqual(wire.turn_start, 'not-started')

    def test_subscription_preparation_uses_existing_read_only_stdio_executor(self):
        resources = Mock()
        mapping = SimpleNamespace(runtime_uid=1001, runtime_gid=1001, developer=(1002, 1002))
        account = SimpleNamespace(pw_uid=1003, pw_gid=1003)
        with TemporaryDirectory() as work:
            checkout = Path(work)
            stock = checkout / 'codex'
            stock.write_bytes(b'fake binary for argv test')
            with patch.object(fixture, 'CODEX', stock), \
                    patch.object(fixture, 'CODEX_DIGEST', hashlib.sha256(stock.read_bytes()).hexdigest()), \
                    patch.object(fixture, 'require_live_lease'), patch.object(fixture.pwd, 'getpwnam', return_value=account), \
                    patch('project_isolation_preflight.protected_parents'), patch('project_isolation_preflight.protected_control'), \
                    patch.object(fixture.os, 'dup', return_value=80), patch('project_executor.socket_filter', return_value=81), \
                    patch('project_executor.sandbox_argv', wraps=project_executor.sandbox_argv) as args, \
                    patch.object(fixture, 'run_subscription') as launch:
                start = fixture.prepare(resources, checkout, 5, mapping, 100, subscription_account=self.digest)
                self.assertEqual(args.call_args.args[4], {
                    'profile': 'read', 'argv': ['/usr/bin/env', 'TOKIO_WORKER_THREADS=2',
                                               fixture.EXEC_CODEX, 'exec-server', '--listen', 'stdio']})
                self.assertNotIn(str(fixture.SUBSCRIPTION_HOME), args.call_args.kwargs['extra_mounts'])
                launch.assert_not_called()
                start()
                cmd = launch.call_args.args[3]
                self.assertIn('--unshare-net', cmd)
                self.assertIn('--unshare-pid', cmd)
                self.assertIn('--clearenv', cmd)
                self.assertEqual(cmd[cmd.index('--seccomp') + 1], '81')
                self.assertEqual(cmd[cmd.index('--ro-bind-fd') + 1:cmd.index('--ro-bind-fd') + 3], ['80', '/workspace'])
                self.assertEqual(cmd[-6:], ['/usr/bin/env', 'TOKIO_WORKER_THREADS=2',
                                            fixture.EXEC_CODEX, 'exec-server', '--listen', 'stdio'])
                self.assertNotIn(str(fixture.SUBSCRIPTION_HOME), cmd)
                self.assertNotIn(fixture.APP_HOME, cmd)
                self.assertNotIn(fixture.APP_AUTH, cmd)
                self.assertNotIn('CODEX_HOME', cmd)
                launch.assert_called_once_with(checkout, mapping, account, cmd, (80, 81), 100, self.digest,
                                               business_workspace=None)
                fixture.prepare(resources, checkout, 5, mapping, 100)
                self.assertEqual(args.call_args.args[4], {
                    'profile': 'write-cli', 'argv': [fixture.EXEC_CODEX, 'exec-server', '--listen', 'stdio']})

    def test_subscription_app_uses_normal_network_without_ambient_proxy_or_executor(self):
        with TemporaryDirectory() as work:
            config = Path(work)
            executor = Mock()
            executor.stdout.fileno.return_value = 10
            executor.stdin.fileno.return_value = 11
            fixture.app_config(config, executor, None, 12, subscription=True)
            data = tomllib.loads((config / 'config.toml').read_text())
            self.assertEqual(data['model_provider'], 'openai')
            self.assertEqual(data['forced_login_method'], 'chatgpt')
            self.assertNotIn('openai_base_url', data)
            self.assertEqual(data['mcp_servers'], {})
            self.assertIs(data['features']['hooks'], False)
            self.assertIs(data['agents']['enabled'], False)
            self.assertIs(data['features']['code_mode_host'], False)
            self.assertEqual(data['features']['code_mode'],
                             {'enabled': False, 'direct_only_tool_namespaces': ['functions']})
            self.assertIs(data['features']['unified_exec_tty'], False)
            for name in ('request_permissions_tool', 'exec_permission_approvals', 'view_image', 'goals'):
                self.assertIs(data['features'][name], False)
            self.assertIs(data['allow_login_shell'], False)
            self.assertEqual(data['projects']['/workspace']['trust_level'], 'untrusted')
            self.assertEqual(tomllib.loads((config / 'requirements.toml').read_text()),
                             {'allow_remote_control': False, 'mcp_servers': {}})
            self.assertEqual((config / '.env').read_bytes(), b'')
            stdio = tomllib.loads((config / 'environments.toml').read_text())
            self.assertEqual(stdio, {'default': 'fixture', 'include_local': False, 'environments': [
                {'id': 'fixture', 'program': '/usr/bin/python3',
                 'args': ['-I', '-S', fixture.APP_RELAY, '10', '11', '12', '--subscription']}]})
            with patch.dict(os.environ, {'HTTPS_PROXY': 'http://example.test:3128', 'ALL_PROXY': 'http://example.test:80',
                                         'CODEX_EXEC_SERVER_URL': 'wss://example.test/exec', 'OPENAI_API_KEY': 'fixture',
                                         'TOKIO_WORKER_THREADS': '999'}), \
                    patch('project_isolation_preflight.protected_parents'), patch('project_isolation_preflight.protected_control'):
                cmd = fixture.app_sandbox(config, private_home=fixture.SUBSCRIPTION_HOME, subscription=True,
                                          resolver_mount=('--ro-bind', '/fixture-resolver', '/etc/resolv.conf'))
                fixture_cmd = fixture.app_sandbox(config)
            self.assertNotIn('--unshare-net', cmd)
            self.assertIn('--clearenv', cmd)
            self.assertTrue(all(variable not in cmd for variable in
                                ('OPENAI_API_KEY', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')))
            self.assertFalse(any('example.test' in arg for arg in cmd))
            self.assertEqual(cmd[cmd.index('CODEX_EXEC_SERVER_URL') + 1], 'none')
            env = {cmd[i + 1]: cmd[i + 2] for i, flag in enumerate(cmd) if flag == '--setenv'}
            self.assertEqual(env['TOKIO_WORKER_THREADS'], '2')
            self.assertNotIn('TOKIO_WORKER_THREADS', fixture_cmd)
            self.assertEqual((env['HOME'], env['CODEX_HOME'], env['TMPDIR']),
                             ('/state/tmp', fixture.APP_HOME, '/state'))
            state = cmd.index('/state')
            self.assertEqual(cmd[state - 5:state], ['--perms', '0700', '--size', str(fixture.APP_STATE_BYTES), '--tmpfs'])
            source = cmd.index(str(fixture.SUBSCRIPTION_HOME))
            self.assertEqual(cmd[source - 1:source + 2], ['--bind', str(fixture.SUBSCRIPTION_HOME), '/state/auth'])
            self.assertEqual(cmd.count(str(fixture.SUBSCRIPTION_HOME)), 1)
            for name in ('auth.json', 'auth.lock'):
                target = cmd.index(f'/state/auth/{name}')
                self.assertEqual(cmd[target - 1:target + 2], ['--symlink', f'/state/auth/{name}', f'/state/home/{name}'])
            self.assertNotIn('/state/auth', fixture_cmd)
            for mount in ('/etc/resolv.conf', '/etc/hosts', str(fixture.SYSTEM_CA),
                          '/etc/codex/requirements.toml', fixture.APP_HOME + '/.env'):
                self.assertTrue(any(cmd[i:i+1] == ['--ro-bind'] and cmd[i+2] == mount for i in range(len(cmd) - 2)))
            self.assertEqual(cmd[-4:], [fixture.EXEC_CODEX, 'app-server', '--listen', 'stdio://'])

    def test_subscription_app_requires_a_separate_auth_store(self):
        with self.assertRaisesRegex(ValueError, 'Missing subscription auth storage'):
            fixture.app_sandbox(Path('/unused'), subscription=True)

    def test_subscription_launch_accepts_a_late_thread_ack_and_proves_the_read_over_stdio(self):
        worker, app = Mock(), Mock()
        worker.stdin.fileno.return_value = 81
        worker.stdout.fileno.return_value = 82
        app.stdout.fileno.return_value = 90
        for child in (worker, app):
            child.wait.return_value = child.poll.return_value = 0

        clock = Mock(return_value=1_000_000_000)
        deadline = 121_000_000_000
        replies = iter((
            [{'id': number, 'result': result} for number, result in
             ((1, {}), (4, self.valid), (5, self.usage), (6, self.valid))],
            [{'id': 2, 'result': {'thread': {'id': 'thread'}, 'model': fixture.SUBSCRIPTION_MODEL}}],
            [{'id': 3, 'result': {'turn': {'id': 'turn'}}},
             self.command_completed(),
             {'method': 'item/completed', 'params': {'threadId': 'thread', 'turnId': 'turn',
                                                    'item': {'type': 'agentMessage', 'text': 'before'}}},
             {'method': 'turn/completed', 'params': {'threadId': 'thread',
                                                       'turn': {'id': 'turn', 'status': 'completed'}}}],
        ))
        read_fd = os.read

        def read(fd, count):
            if fd != 90:
                return read_fd(fd, count)
            return b''.join(json.dumps(frame).encode() + b'\n' for frame in next(replies))

        waits = []

        def ready(reads, _writes, _errors, timeout):
            if reads == [0]:
                return [], [], []
            if reads == [0, app.stdout]:
                waits.append(timeout)
                if len(waits) == 2:
                    clock.return_value += 31_000_000_000
                return [app.stdout], [], []
            return [reads[0]], [], []

        def spawn(command, **kwargs):
            if command[-1] == 'isolated-executor':
                self.assertEqual(kwargs['pass_fds'], (91, 92))
                self.assertEqual(kwargs['user'], 1001)
                return worker
            self.assertEqual(command[-4:], [fixture.EXEC_CODEX, 'app-server', '--listen', 'stdio://'])
            self.assertEqual(kwargs['env'], {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            self.assertEqual(kwargs['user'], 1003)
            self.assertEqual(kwargs['umask'], 0o077)
            reader, writer, proof, resolver_fd = kwargs['pass_fds']
            self.assertEqual((reader, writer), (82, 81))
            mount = command.index('--ro-bind-data')
            self.assertEqual(command[mount:mount + 3], ['--ro-bind-data', str(resolver_fd), '/etc/resolv.conf'])
            os.write(proof, fixture.subscription_receipt('thread', 'call'))
            return app

        mapping = SimpleNamespace(runtime_uid=1001, runtime_gid=1001)
        account = SimpleNamespace(pw_uid=1003, pw_gid=1003)
        output = io.StringIO()
        with TemporaryDirectory() as work, patch.object(fixture, 'validate_subscription_home'), \
                patch.object(fixture, 'read_released_task', return_value=fixture.subscription_task()), \
                patch.object(fixture, 'subscription_resolver') as resolver, \
                patch('project_isolation_preflight.protected_parents'), patch('project_isolation_preflight.protected_control'), \
                patch.object(fixture.subprocess, 'Popen', side_effect=spawn) as launch, \
                patch.object(fixture.socket, 'socket') as listener, \
                patch.object(fixture.select, 'select', side_effect=ready), \
                patch.object(fixture.time, 'clock_gettime_ns', clock), patch.object(fixture.os, 'read', side_effect=read), \
                redirect_stdout(output):
            resolver.return_value.__enter__.return_value = (('--ro-bind-data', '83', '/etc/resolv.conf'), (83,))
            fixture.run_subscription(Path(work), mapping, account, ['isolated-executor'], (91, 92), deadline, self.digest)
        self.assertEqual(launch.call_count, 2)
        listener.assert_not_called()
        self.assertEqual(waits, [120.0, 120.0, 89.0])
        self.assertEqual([json.loads(call.args[0])['method'] for call in app.stdin.write.call_args_list],
                         ['initialize', 'initialized', 'account/read', 'account/rateLimits/read', 'account/read',
                          'thread/start', 'turn/start'])
        self.assertIn('ready 1001 1001', output.getvalue())
        self.assertIn('complete 32000000000', output.getvalue())

    def test_subscription_failure_preserves_final_stage_and_turn_state_without_rpc_data(self):
        private = 'Bearer fixture-secret /private/workspace private@example.invalid'
        turn_events = [
            self.command_completed(),
            {'method': 'item/completed', 'params': {'threadId': 'thread', 'turnId': 'turn',
                                                   'item': {'type': 'agentMessage', 'text': private}}},
            {'method': 'turn/completed', 'params': {'threadId': 'thread', 'turn': {'id': 'turn', 'status': 'completed'}}},
        ]
        replies = [{'id': number, 'result': result} for number, result in
                   ((1, {}), (4, self.valid), (5, self.usage), (6, self.valid),
                    (2, {'thread': {'id': 'thread'}, 'model': 'gpt-6.1-terra'}),
                    (3, {'turn': {'id': 'turn'}}))]
        for case, frames, stage, turn, app_exit, thread_status in (
                ('spawn', [], 'app-start', 'not-started', 'not-started', 'not-sent'),
                ('mount', [OSError(private)], 'initialize', 'not-started', '1', 'not-sent'),
                ('thread-rejected', [*replies[:4], {'id': 2, 'error': {'message': private}}],
                 'thread-start', 'not-started', '0', 'rpc-rejected'),
                ('missing-reply', [*replies[:-1], TimeoutError(private)],
                 'turn-start', 'send-started', 'pending', 'acknowledged'),
                ('acknowledged', [*replies, OSError(private)], 'turn-complete', 'acknowledged', '0', 'acknowledged'),
                ('missing-stdout', [*replies, *turn_events], 'stdout-proof', 'acknowledged', '0', 'acknowledged')):
            with self.subTest(case=case), TemporaryDirectory() as work:
                worker, app = Mock(), Mock()
                worker.stdin.fileno.return_value = 81
                worker.stdout.fileno.return_value = 82
                worker.wait.return_value = app.wait.return_value = 0
                worker.poll.return_value = -9
                app.poll.return_value = int(app_exit) if app_exit.isdigit() else None
                children = [worker, OSError(private) if case == 'spawn' else app]
                account = SimpleNamespace(pw_uid=1003, pw_gid=1003)
                mapping = SimpleNamespace(runtime_uid=1001, runtime_gid=1001)
                output = io.StringIO()
                with patch.object(fixture, 'validate_subscription_home'), \
                        patch.object(fixture, 'read_released_task', return_value=fixture.subscription_task()), \
                        patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture, 'remaining', return_value=4.25), \
                        patch.object(fixture, 'subscription_resolver', return_value=nullcontext((('fixture-resolver',), ()))), \
                        patch.object(fixture, 'app_sandbox', return_value=['fixture-app']), \
                        patch.object(fixture.subprocess, 'Popen', side_effect=children) as launch, \
                        patch.object(fixture.AppWire, 'receive', side_effect=frames), \
                        patch.object(fixture.select, 'select', return_value=([], [], [])), \
                        patch.object(fixture, 'stop_children') as cleanup, redirect_stderr(output):
                    with self.assertRaises((OSError, ValueError)):
                        fixture.run_subscription(Path(work), mapping, account, ['fixture-exec'], (), 100, self.digest)
                    cleanup.assert_called_once_with(None if case == 'spawn' else app, worker)
                self.assertEqual(launch.call_count, 2)
                budget = 0 if thread_status == 'not-sent' else 4250
                self.assertEqual(output.getvalue(), f'Paperclip subscription failure: {stage} '
                                 f'turn={turn} app={app_exit} exec=-9 thread_start={thread_status} thread_budget_ms={budget}\n')
                self.assertEqual(sum(b'"turn/start"' in call.args[0] for call in app.stdin.write.call_args_list),
                                 int(turn != 'not-started'))

    def test_subscription_thread_start_classifies_failed_wire_responses_before_any_turn(self):
        prefix = b''.join(json.dumps({'id': number, 'result': result}).encode() + b'\n'
                          for number, result in ((1, {}), (4, self.valid), (5, self.usage), (6, self.valid)))
        for case, frame, expected in (
                ('rejected', {'id': 2, 'error': {'message': 'synthetic rejection'}}, 'rpc-rejected'),
                ('deadline', None, 'lease-expired'),
                ('eof', None, 'transport'),
                ('send-error', None, 'transport'),
                ('callback', {'id': 88, 'method': 'synthetic/callback'}, 'unexpected-callback'),
                ('wrong-reply', {'id': 99, 'result': {}}, 'unexpected-response'),
                ('missing-result', {'id': 2}, 'unexpected-response'),
                ('invalid-json', b'{', 'unexpected-response'),
                ('invalid-thread', {'id': 2, 'result': {'model': fixture.SUBSCRIPTION_MODEL}}, 'unexpected-response'),
                ('wrong-model', {'id': 2, 'result': {'thread': {'id': 'synthetic'}, 'model': 'different'}},
                 'model-mismatch')):
            with self.subTest(case=case):
                wire = AppWire(Mock(), 100)
                wire.buffer = prefix
                if frame is not None:
                    wire.buffer += (frame if isinstance(frame, bytes) else json.dumps(frame).encode()) + b'\n'
                def ready(descriptors, *_):
                    return ([wire.process.stdout] if case == 'eof' and len(descriptors) == 2 else [], [], [])
                if case == 'send-error':
                    def write(raw):
                        if json.loads(raw)['method'] == 'thread/start':
                            raise OSError('synthetic private transport error')
                    wire.process.stdin.write.side_effect = write
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture, 'remaining', return_value=200), \
                        patch.object(fixture.select, 'select', side_effect=ready), \
                        patch.object(fixture.os, 'read', return_value=b''), self.assertRaises(ValueError) as failed:
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertNotIn('synthetic', str(failed.exception))
                self.assertEqual(wire.thread_start, expected)
                self.assertEqual(wire.thread_budget_ms, 120000)
                self.assertEqual(wire.turn_start, 'not-started')
                methods = [json.loads(call.args[0])['method'] for call in wire.process.stdin.write.call_args_list]
                self.assertEqual(methods[-1], 'thread/start')
                self.assertNotIn('turn/start', methods)

    def test_subscription_thread_start_classifies_watchdog_close_at_the_lease_boundary(self):
        prefix = b''.join(json.dumps({'id': number, 'result': result}).encode() + b'\n'
                          for number, result in ((1, {}), (4, self.valid), (5, self.usage), (6, self.valid)))
        deadline = 100_000_000
        for offset, expected in ((-1, 'transport'), (0, 'lease-expired'), (1, 'lease-expired')):
            with self.subTest(offset=offset):
                wire = AppWire(Mock(), deadline)
                wire.buffer = prefix
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture.time, 'clock_gettime_ns', side_effect=(0, 0, deadline + offset)), \
                        patch.object(fixture.select, 'select', side_effect=[([], [], []), ([0], [], [])]), \
                        self.assertRaisesRegex(ValueError, '^Codex fixture lease ended$'):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertEqual(wire.thread_start, expected)
                self.assertEqual(wire.turn_start, 'not-started')
                self.assertNotIn(b'"turn/start"', b''.join(call.args[0] for call in wire.process.stdin.write.call_args_list))

    def test_subscription_thread_start_requires_an_explicit_well_formed_model_name(self):
        for fields, expected in (
                ({}, 'unexpected-response'),
                ({'model': None}, 'unexpected-response'),
                ({'model': 123}, 'unexpected-response'),
                ({'model': ''}, 'unexpected-response'),
                ({'model': '  '}, 'unexpected-response'),
                ({'model': 'invalid model'}, 'unexpected-response'),
                ({'model': 'synthetic-other-model'}, 'model-mismatch')):
            with self.subTest(fields=fields):
                wire = self.wire(self.valid)
                wire.request.side_effect = [{}, self.valid, self.usage, self.valid,
                                            {'thread': {'id': 'synthetic'}, **fields}]
                with patch.object(fixture, 'require_live_lease'), \
                        patch.object(fixture.select, 'select', return_value=([], [], [])), \
                        self.assertRaisesRegex(ValueError,
                                               '^(Invalid App Server model response|'
                                               'App Server did not confirm the requested subscription model)$'):
                    wire.task(fixture.subscription_task(), subscription_account=self.digest)
                self.assertEqual(wire.thread_start, expected)
                self.assertEqual(wire.turn_start, 'not-started')
                methods = [call.args[1] for call in wire.request.call_args_list]
                self.assertEqual(methods[-1], 'thread/start')
                self.assertNotIn('turn/start', methods)

    def test_subscription_resolver_keeps_protected_path_validation_outside_wsl(self):
        with TemporaryDirectory() as work:
            path = Path(work) / 'resolv.conf'
            path.touch()
            with patch.object(fixture, 'SYSTEM_RESOLVER', path), \
                    patch('project_isolation_preflight.protected_parents') as parents, \
                    patch('project_isolation_preflight.protected_control') as control:
                with fixture.subscription_resolver() as (mount, fds):
                    self.assertEqual(mount, ('--ro-bind', str(path), str(path)))
                    self.assertEqual(fds, ())
                parents.assert_called_with(path)
                control.assert_called_once_with(path, directory=False)
            with patch.object(fixture, 'SYSTEM_RESOLVER', path):
                with self.assertRaisesRegex(ValueError, 'not root-protected'), fixture.subscription_resolver():
                    self.fail('Accepted a resolver under a writable parent')

    def test_subscription_wsl_resolver_snapshots_only_the_verified_file(self):
        data = b'nameserver 192.0.2.1\n'
        for kind in ('valid', 'kernel', 'link-owner', 'directory-mode', 'directory-owner', 'mount-type', 'leaf-mount',
                     'file-owner', 'file-group', 'file-mode', 'symlink', 'fifo', 'hardlink', 'empty', 'oversized'):
            with self.subTest(kind=kind), TemporaryDirectory() as work:
                work = Path(work)
                shared = work / 'wsl'
                shared.mkdir()
                shared.chmod(0o777 if kind == 'directory-mode' else 0o1777)
                source = shared / 'resolv.conf'
                resolver = work / 'resolv.conf'
                resolver.symlink_to(source)
                if kind == 'fifo':
                    os.mkfifo(source, 0o644)
                elif kind == 'symlink':
                    source.symlink_to('absent')
                else:
                    contents = {'empty': b'', 'oversized': b'x' * (fixture.RESOLVER_BYTES + 1)}
                    source.write_bytes(contents.get(kind, data))
                    source.chmod(0o666 if kind == 'file-mode' else 0o644)
                    if kind == 'hardlink':
                        os.link(source, shared / 'other')

                def owner(info, uid=0, gid=0):
                    return SimpleNamespace(st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size,
                                           st_uid=uid, st_gid=gid, st_mtime_ns=info.st_mtime_ns,
                                           st_ctime_ns=info.st_ctime_ns)

                real_fstat = os.fstat
                mountinfo = '71 70 0:34 / %s rw - %s none rw\n' % (
                    shared, 'ext4' if kind == 'mount-type' else 'tmpfs')
                release = '6.18-linux' if kind == 'kernel' else '6.18-microsoft-standard-WSL2'
                link = owner(resolver.lstat(), uid=int(kind == 'link-owner'))

                def fstat(fd):
                    info = real_fstat(fd)
                    uid = (kind == 'directory-owner' if stat.S_ISDIR(info.st_mode) else kind == 'file-owner')
                    return owner(info, uid=int(uid), gid=int(kind == 'file-group'))

                def mount_id(fd):
                    return 72 if kind == 'leaf-mount' and not stat.S_ISDIR(real_fstat(fd).st_mode) else 71

                with patch.object(fixture, 'SYSTEM_RESOLVER', resolver), patch.object(fixture, 'WSL_RESOLVER', source), \
                        patch.object(Path, 'lstat', return_value=link), patch.object(Path, 'read_text', return_value=mountinfo), \
                        patch.object(os, 'fstat', side_effect=fstat), patch.object(os, 'uname', return_value=SimpleNamespace(release=release)), \
                        patch('project_isolation_preflight.protected_parents'), \
                        patch('project_isolation_preflight.mount_id', side_effect=mount_id):
                    if kind == 'valid':
                        with fixture.subscription_resolver() as (mount, (fd,)):
                            self.assertEqual(mount, ('--perms', '0644', '--ro-bind-data', str(fd), str(resolver)))
                            source.write_bytes(b'changed after snapshot')
                            self.assertEqual(os.read(fd, fixture.RESOLVER_BYTES), data)
                        with self.assertRaises(OSError):
                            os.fstat(fd)
                    else:
                        with self.assertRaisesRegex(ValueError, 'Unexpected WSL resolver'), fixture.subscription_resolver():
                            self.fail(f'Accepted WSL resolver fixture {kind}')

    def test_subscription_home_refuses_ambient_dotenv_and_alternate_state(self):
        with TemporaryDirectory() as work:
            home = Path(work)
            account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
            with patch.object(fixture, 'SUBSCRIPTION_HOME', home), \
                    patch('project_isolation_preflight.protected_parents'), \
                    patch.object(fixture.os, 'getgrouplist', return_value=[account.pw_gid]):
                fixture.validate_subscription_home(account)
                extra = home / '.env'
                extra.write_text('HTTPS_PROXY=http://example.test:3128')
                with self.assertRaisesRegex(ValueError, 'Unexpected file'):
                    fixture.validate_subscription_home(account)
                extra.unlink()
                (home / 'hooks.json').write_text('{}')
                with self.assertRaisesRegex(ValueError, 'Unexpected file'):
                    fixture.validate_subscription_home(account)

    def test_subscription_home_allows_only_the_exact_stock_commit_lock(self):
        account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        for kind in ('valid', 'directory', 'symlink', 'hardlink', 'owner', 'mode', 'nonempty'):
            with self.subTest(kind=kind), TemporaryDirectory() as work:
                home = Path(work) / 'home'
                home.mkdir(mode=0o700)
                lock = home / 'auth.json.lock'
                if kind == 'directory':
                    lock.mkdir(mode=0o700)
                elif kind == 'symlink':
                    lock.symlink_to('absent')
                else:
                    lock.write_bytes(b'not empty' if kind == 'nonempty' else b'')
                    lock.chmod(0o640 if kind == 'mode' else 0o600)
                    if kind == 'hardlink':
                        os.link(lock, Path(work) / 'other-link')
                real_lstat = Path.lstat

                def lstat(path):
                    info = real_lstat(path)
                    if path == lock and kind == 'owner':
                        fields = list(info)
                        fields[4] = account.pw_uid + 1
                        return os.stat_result(fields)
                    return info

                with patch.object(fixture, 'SUBSCRIPTION_HOME', home), \
                        patch('project_isolation_preflight.protected_parents'), \
                        patch.object(fixture.os, 'getgrouplist', return_value=[account.pw_gid]), \
                        patch.object(Path, 'lstat', lstat):
                    if kind == 'valid':
                        fixture.validate_subscription_home(account)
                    else:
                        with self.assertRaisesRegex(ValueError, 'Unexpected file'):
                            fixture.validate_subscription_home(account)
