import base64
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from paperclip_codex_fixture import APP_OUTPUT, TASK_PREFIX, AppWire, FixtureOutput, task_payload, task_result
import paperclip_codex_fixture as fixture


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
                    self.assertEqual(wire.request.call_args.args[2]['input'][0]['text'],
                                     TASK_PREFIX + payload.decode('utf-8'))
                else:
                    with self.assertRaises(ValueError):
                        wire.task(payload)
