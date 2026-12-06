import base64
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from paperclip_codex_fixture import APP_OUTPUT, TASK_PREFIX, AppWire, FixtureOutput, task_payload, task_result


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
