import base64
import json
import os
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from paperclip_codex_fixture import APP_OUTPUT, FixtureOutput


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
