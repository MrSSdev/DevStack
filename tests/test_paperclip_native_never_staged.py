"""Model-free scope/receipt checks for the protected no-stage recovery."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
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
        (self.root / 'private/codex').mkdir(parents=True)
        (self.root / 'private/runner').mkdir()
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
        self.original = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        self.current = stack.enter_context(patch.object(owner, 'require_lifetime_owner',
            return_value=('devstack-paperclip-native@replacement.service', 'b' * 32)))
        self.stopped = stack.enter_context(patch.object(owner, 'lifetime_owner_stopped', return_value=True))
        self.idle = stack.enter_context(patch.object(owner, 'assert_qualification_cgroup_idle'))
        self.policy = stack.enter_context(patch.object(owner, 'load_policy', return_value={
            'company_id': self.scope['companyId'], 'agent_id': self.scope['agentId']}))
        self.proof = {'schema': 2, 'taskId': task, 'scope': self.scope, 'boot': self.boot,
                      'owner': list(self.original), 'acceptedGeneration': None,
                      'pid': 100, 'start': 1000, 'rootIdentity': [real_stat.st_dev, real_stat.st_ino],
                      'prepared': {'leaseId': self.lease,
                                   'accountDigest': hashlib.sha256(b'synthetic-account').hexdigest()},
                      'phase': 'never-staged'}
        self.checkpoint = self.root / owner.NEVER_STAGED_RECORD
        owner.replace_private(self.checkpoint, owner.encoded(self.proof))

    def call(self, operation, **fields):
        return owner.settle_never_staged({'operation': operation, 'taskId': self.task, 'scope': self.scope,
                                          'leaseId': self.lease, **fields})

    def test_same_owner_late_empty_snapshot_requires_exact_retirement(self):
        params = dict(taskId=self.task, leaseId=self.lease, accountIdentity='synthetic-account')
        run = self.scope['runId']
        self.current.return_value = self.original
        self.ticks.return_value = self.proof['start']
        with self.assertRaises(ValueError):
            owner.confirm_empty_retired_snapshot(params, run)
        saved = dict(self.proof, pid=os.getpid(), acceptedGeneration=str(uuid4()))
        owner.replace_private(self.checkpoint, owner.encoded(saved))
        owner.retire_never_staged(saved)
        self.assertIsNone(owner.confirm_empty_retired_snapshot(params, run))
        for change in (dict(taskId=str(uuid4())), dict(leaseId=str(uuid4())), dict(accountIdentity='other')):
            with self.assertRaises(ValueError):
                owner.confirm_empty_retired_snapshot({**params, **change}, run)
        with self.assertRaises(ValueError):
            owner.confirm_empty_retired_snapshot(params, str(uuid4()))
        with patch.object(owner.postdrain, 'witness_exists', return_value=True), self.assertRaises(ValueError):
            owner.confirm_empty_retired_snapshot(params, run)
        self.ticks.return_value += 1
        with self.assertRaises(ValueError):
            owner.confirm_empty_retired_snapshot(params, run)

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
        self.checkpoint.unlink()  # Withdrawal before launch is irreversible.
        for operation in ('status', 'stop', 'complete', 'retire'):
            with self.assertRaisesRegex(ValueError, 'evidence'):
                self.call(operation)
        with self.assertRaises(ValueError):
            self.call('prepare')
        self.assertTrue(self.root.is_dir())
        self.assertTrue(owner.native_resources_present())

    def test_possible_credential_residue_is_never_read_or_removed(self):
        credential = self.root / 'private/codex/auth.json'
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

    def test_legacy_record_only_blocks_replay_and_never_authorizes_cleanup(self):
        old = {k: v for k, v in self.proof.items() if k not in ('owner', 'acceptedGeneration')}
        old['schema'] = 1
        owner.replace_private(self.checkpoint, owner.encoded(old))
        with self.assertRaises(ValueError):
            self.call('complete')
        tomb = self.runtime / owner.NEVER_STAGED_RETIRED
        owner.replace_private(tomb, owner.encoded({**old, 'phase': 'retired'}))
        self.assertEqual(owner.protected_never_staged(tomb)['taskId'], self.task)
        with self.assertRaisesRegex(ValueError, 'Legacy'):
            self.call('retire')
        self.assertTrue(self.checkpoint.exists())

    def test_accepted_requires_exact_lease_enrollment_and_both_owner_checks(self):
        proof = {**self.proof, 'acceptedGeneration': str(uuid4())}
        owner.replace_private(self.checkpoint, owner.encoded(proof))
        for change in (dict(leaseId=None), dict(leaseId=str(uuid4())), dict(scope={**self.scope, 'runId': str(uuid4())})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.call('complete', **change)
        with patch.dict(self.policy.return_value, agent_id=str(uuid4())), self.assertRaises(ValueError):
            self.call('complete')
        self.stopped.return_value = False
        with self.assertRaisesRegex(ValueError, 'cgroup'):
            self.call('complete')
        self.stopped.assert_called_with(*self.original)
        self.stopped.return_value = True
        self.idle.side_effect = ValueError('busy')
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.call('complete')
        self.current.return_value = self.original
        with self.assertRaisesRegex(ValueError, 'cgroup'):
            self.call('complete')
        self.assertEqual(owner.protected_never_staged(self.checkpoint), proof)

    def test_conflicting_launch_and_unknown_residue_never_authorize_cleanup(self):
        path = self.root / owner.postdrain.RECORD
        path.write_bytes(b'corrupt')
        params = dict(operation='complete', taskId=self.task, scope=self.scope, leaseId=self.lease)
        with (patch.object(owner.postdrain, 'load_policy', self.policy),
              patch.object(owner.postdrain, 'private_file', owner.private_file),
              patch.object(owner, 'settle_never_staged') as fallback, self.assertRaises(ValueError)):
            owner.settle_prior_termination(params, {})
        fallback.assert_not_called()
        path.rename(self.root / 'private/runner/foreign')
        with self.assertRaisesRegex(ValueError, 'runtime residue'):
            self.call('complete')
        self.assertTrue(self.checkpoint.exists())

    def accepted(self):
        target = object.__new__(owner.Allocation)
        target.id, target.scope, target.root = self.task, self.scope, self.root
        target.stopped, target.reservation, target.worker = threading.Event(), object(), None
        target.prepared = (None, {'environmentLeaseId': self.lease}, 'synthetic-account')
        target.managed = SimpleNamespace(_account='synthetic')
        target.host, target.launch_spec = object(), ('synthetic', {})
        target.deadline, target.generation = time.monotonic() + 10, str(uuid4())
        target.lease_deadline_ns = None
        target._lifetime_owner = self.current.return_value = self.original
        self.ticks.return_value = self.proof['start']
        target._prelaunch = {**self.proof, 'pid': os.getpid(), 'acceptedGeneration': target.generation}
        owner.replace_private(self.checkpoint, owner.encoded(target._prelaunch))
        return target

    def test_launch_thread_only_after_durable_withdrawal(self):
        target = self.accepted()
        order = []
        sync = owner.sync_directory

        def observe(directory):
            self.assertFalse(self.checkpoint.exists())
            sync(directory)
            thread.assert_not_called()
            order.append('sync')

        with patch.object(owner, 'sync_directory', observe), patch.object(owner.threading, 'Thread') as thread:
            thread.return_value.start.side_effect = lambda: order.append('thread')
            target.decide_start(target.generation, True)
        self.assertEqual(order, ['sync', 'thread'])
        self.assertFalse(self.checkpoint.exists())
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.call('complete')

    def test_wrong_launch_owner_or_expired_lease_keeps_the_witness(self):
        with patch.object(owner.threading, 'Thread') as thread:
            target = self.accepted()
            self.current.return_value = (self.original[0], 'c' * 32)
            with self.assertRaisesRegex(ValueError, 'accepted start'):
                target.decide_start(target.generation, True)
            self.assertTrue(self.checkpoint.exists())
            target = self.accepted()
            target.lease_deadline_ns = 1
            with self.assertRaisesRegex(ValueError, 'lease expired'):
                target.decide_start(target.generation, True)
            self.assertTrue(self.checkpoint.exists())
            thread.assert_not_called()

    def test_sync_failure_and_changed_binding_never_start_a_thread(self):
        target = self.accepted()
        with patch.object(owner.threading, 'Thread') as thread:
            with self.assertRaises(ValueError):
                target.decide_start(str(uuid4()), True)
            owner.replace_private(self.checkpoint, owner.encoded({**target._prelaunch, 'acceptedGeneration': str(uuid4())}))
            with self.assertRaisesRegex(ValueError, 'witness'):
                target.decide_start(target.generation, True)
            self.assertTrue(self.checkpoint.exists())
            target = self.accepted()
            with patch.object(owner, 'sync_directory', side_effect=OSError('sync')), self.assertRaises(OSError):
                target.decide_start(target.generation, True)
            with self.assertRaisesRegex(ValueError, 'No matching'):
                target.decide_start(target.generation, True)
            thread.assert_not_called()
        self.assertFalse(self.checkpoint.exists())
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.call('complete')

    def test_retiring_record_cannot_remove_a_different_owner_witness(self):
        tombstone = self.runtime / owner.NEVER_STAGED_RETIRED
        owner.replace_private(tombstone, owner.encoded({**self.proof, 'phase': 'retiring'}))
        other = {**self.proof, 'owner': [self.original[0], 'c' * 32]}
        owner.replace_private(self.checkpoint, owner.encoded(other))
        with self.assertRaisesRegex(ValueError, 'witness changed'):
            self.call('retire')
        self.assertEqual(owner.protected_never_staged(self.checkpoint), other)

    def test_exact_retiring_witness_recovers_lost_delete_reply(self):
        tombstone = self.runtime / owner.NEVER_STAGED_RETIRED
        owner.replace_private(tombstone, owner.encoded({**self.proof, 'phase': 'retiring'}))
        owner.shutil.rmtree(self.root)
        self.assertTrue(owner.native_resources_present())
        self.assertTrue(self.call('retire')['retired'])
        self.assertFalse(owner.native_resources_present())


if __name__ == '__main__':
    unittest.main()
