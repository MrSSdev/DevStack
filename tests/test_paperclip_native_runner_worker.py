import os
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
import runpy
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions


worker = runpy.run_path(str(ROOT / 'tests/fixtures/paperclip-pc01/native-runner-worker.py'))
prepare_grant = worker['prepare_grant']


class NativeRunnerAuthorityReply(unittest.TestCase):
    def test_only_explicit_current_core_reply_is_a_lease_denial(self):
        replies = Queue()
        replies.put({'authority': None})
        with self.assertRaises(worker['CoreLeaseDenied']):
            worker['read_authority_reply'](pilot, replies, time.monotonic() + 1)

        for reply, remaining in ((None, 1), ({'authority': None}, 0)):
            with self.subTest(reply=reply, remaining=remaining):
                replies.put(reply)
                with self.assertRaises(pilot.Refused):
                    worker['read_authority_reply'](pilot, replies, time.monotonic() + remaining)

    def test_core_authority_timeout_is_not_a_lease_denial(self):
        with self.assertRaisesRegex(pilot.Refused, 'authority deadline elapsed'):
            worker['read_authority_reply'](pilot, Queue(), time.monotonic())


class NativeRunnerGrantSetup(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pilot = SimpleNamespace(CONFIG=scratch / 'policy.json', AGENT='paperclip-pc01')
        self.task = SimpleNamespace(company_id='company', agent_id='agent', project_id='fixture', issue_id='issue')
        self.controller = Mock()
        self.registry_held = False
        self.enterContext(patch.object(sessions, 'registry_lock', self.registry_lock))
        self.enterContext(patch.dict(os.environ, {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, clear=True))

    @contextmanager
    def registry_lock(self):
        self.registry_held = True
        try:
            yield
        finally:
            self.registry_held = False

    def test_reads_cap_without_reporter_environment(self):
        def read_cap(project):
            self.assertTrue(self.registry_held)
            self.assertEqual(project, 'local')
            self.assertNotIn('PC01_EVIDENCE_DIR', os.environ)
            return {'revision': 'a' * 32}

        with patch.object(caps, 'read', side_effect=read_cap) as read:
            prepare_grant(self.pilot, sessions, self.controller, self.task, 'local')
        read.assert_called_once_with('local')
        self.assertTrue(self.pilot.CONFIG.is_file())
        self.assertEqual(self.controller.call_args_list, [
            call('grant', 'developer', 'local', ANY, self.pilot.AGENT, '--services', ''),
            call('set-paperclip-project-cap', 'local', 'a' * 32, 'developer'),
        ])

    def test_read_failure_revokes_grant_and_removes_policy_before_dispatch(self):
        with patch.object(caps, 'read', side_effect=OSError('synthetic cap read failure')):
            with self.assertRaisesRegex(OSError, 'synthetic cap read failure'):
                prepare_grant(self.pilot, sessions, self.controller, self.task, 'local')
        self.assertEqual(self.controller.call_args_list, [
            call('grant', 'developer', 'local', ANY, self.pilot.AGENT, '--services', ''),
            call('grant', 'none', 'local', self.pilot.AGENT),
        ])
        self.assertFalse(self.pilot.CONFIG.exists())
