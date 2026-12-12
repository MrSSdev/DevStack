"""Model-free scope/receipt checks for the protected no-stage recovery."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import paperclip_native_owner as owner


class NativeNeverStagedTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.runtime = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(owner, 'RUNTIME', self.runtime))
        stack.enter_context(patch.object(owner, 'protected_parents'))
        stack.enter_context(patch.object(owner.postdrain, 'protected_parents'))
        # Model protected ownership under both installer and developer tests;
        # atomic writes, files, modes, inodes and deletion are real.
        stack.enter_context(patch.object(owner, 'private_file',
            side_effect=lambda path, _: os.open(path, os.O_RDONLY | os.O_NOFOLLOW)))
        original_stat = Path.lstat
        task = self.task = str(uuid4())
        self.root = self.runtime / ('task-' + task)
        self.root.mkdir(mode=0o700)
        # Match the protected owner: mkdir obeys the installer's umask 077.
        self.root.chmod(0o711)
        real_stat = self.root.lstat()
        def fixture_stat(path):
            result = original_stat(path)
            if path == self.root:
                return SimpleNamespace(st_mode=result.st_mode, st_dev=result.st_dev,
                                       st_ino=result.st_ino, st_uid=0, st_gid=0)
            return result
        stack.enter_context(patch.object(Path, 'lstat', fixture_stat))
        self.boot = str(uuid4())
        self.ticks = stack.enter_context(patch.object(owner, 'owner_start_ticks', return_value=None))
        stack.enter_context(patch.object(owner, 'current_boot_id', return_value=self.boot))
        self.scope = {key: str(uuid4()) for key in owner.SCOPE}
        self.lease = str(uuid4())
        self.proof = {'schema': 1, 'taskId': task, 'scope': self.scope, 'boot': self.boot,
                      'pid': 100, 'start': 1000, 'rootIdentity': [real_stat.st_dev, real_stat.st_ino],
                      'prepared': {'leaseId': self.lease,
                                   'accountDigest': hashlib.sha256(b'synthetic-account').hexdigest()},
                      'phase': 'never-staged'}
        self.checkpoint = self.root / owner.NEVER_STAGED_RECORD
        owner.replace_private(self.checkpoint, owner.encoded(self.proof))

    def call(self, operation, **fields):
        return owner.settle_never_staged({'operation': operation, 'taskId': self.task, 'scope': self.scope,
                                          'leaseId': self.lease, **fields})

    def test_exact_disconnected_no_stage_scope_can_finish_and_retry(self):
        self.assertTrue(owner.native_resources_present())
        self.assertFalse(self.call('status')['retired'])
        self.assertTrue(self.call('stop')['executionStopped'])
        self.assertTrue(self.call('credentials', accountIdentity='synthetic-account')['preparationStopped'])
        self.assertTrue(self.root.is_dir())
        self.assertTrue(self.call('complete')['retired'])
        self.assertFalse(self.root.exists())
        self.assertFalse(owner.native_resources_present())
        self.assertTrue(self.call('retire')['retired'])
        self.assertTrue(self.call('complete')['retired'])
        self.assertEqual(self.call('status')['runId'], self.scope['runId'])

    def test_live_wrong_owner_wrong_scope_and_lost_stage_proof_refuse(self):
        self.ticks.return_value = self.proof['start']
        with self.assertRaisesRegex(ValueError, 'prior owner'):
            self.call('stop')
        self.ticks.return_value = self.proof['start'] + 10  # PID reuse, not old process.
        for change in ({'scope': {**self.scope, 'issueId': str(uuid4())}}, {'leaseId': str(uuid4())}):
            with self.assertRaises(ValueError):
                self.call('retire', **change)
        with self.assertRaisesRegex(ValueError, 'managed account'):
            self.call('credentials', accountIdentity='wrong')
        self.checkpoint.unlink()  # The real request_start consumes the authority first.
        for operation in ('status', 'stop', 'complete', 'retire'):
            with self.assertRaisesRegex(ValueError, 'evidence'):
                self.call(operation)
        with self.assertRaises(ValueError):
            self.call('prepare')
        self.assertTrue(self.root.is_dir())
        self.assertTrue(owner.native_resources_present())

    def test_possible_credential_residue_is_never_read_or_removed(self):
        credential = self.root / 'private/codex/auth.json'
        credential.parent.mkdir(parents=True)
        credential.write_text('synthetic residue, not a credential')
        with self.assertRaisesRegex(ValueError, 'runtime residue'):
            self.call('complete')
        self.assertTrue(credential.exists())
        self.assertTrue(owner.native_resources_present())

    def test_exact_provider_scope_can_retire_before_core_writes_a_dispatch_lease(self):
        # Core has acquired and prepared the lease, but fresh pre-dispatch
        # cleanup does not include runnerTaskIdentity/leaseId. The original
        # provider lease + exact authenticated scope identifies it. A credential
        # request still requires the prepared Core lease, even for no stage.
        with self.assertRaisesRegex(ValueError, 'managed account'):
            self.call('credentials', leaseId=None, accountIdentity='synthetic-account')
        self.assertTrue(self.call('retire', leaseId=None)['retired'])
        self.assertFalse(owner.native_resources_present())

    def test_exact_retiring_witness_recovers_lost_delete_reply(self):
        tombstone = self.runtime / owner.NEVER_STAGED_RETIRED
        owner.replace_private(tombstone, owner.encoded({**self.proof, 'phase': 'retiring'}))
        owner.shutil.rmtree(self.root)
        self.assertTrue(owner.native_resources_present())
        self.assertTrue(self.call('retire')['retired'])
        self.assertFalse(owner.native_resources_present())


if __name__ == '__main__':
    unittest.main()
