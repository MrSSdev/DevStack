"""Model-free coverage of exact post-drain credential recovery."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_native_postdrain as recovery
import paperclip_native_owner as installed


OWNER = ('devstack-paperclip-native@0-123-456.service', 'a' * 32)
BOOT = '2a111111-1111-4111-8111-111111111111'


class PostDrain(unittest.TestCase):
    def setUp(self):
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task, self.lease = str(uuid4()), str(uuid4())
        self.scope = {key: str(uuid4()) for key in recovery.SCOPE}
        self.root = self.runtime / ('task-' + self.task)
        self.root.mkdir(mode=0o700)
        # Match the protected owner: mkdir obeys the installer's umask 077.
        self.root.chmod(0o711)
        self.account = 'synthetic-connection-account'
        self.settings = {'runner_user': 'fixture-runner', 'runner': '/fixture/runner',
                         'digest': 'sha256:' + 'b' * 64}
        home = self.root / 'private'
        self.host = recovery.RunnerHost(Path(self.settings['runner']), self.settings['digest'],
                                        123, 123, home, home / 'codex', home / 'runner')
        self.host.home.mkdir(mode=0o700)
        self.host.codex_home.mkdir(mode=0o700)
        self.content = json.dumps({'auth_mode': 'chatgpt', 'tokens': {
            'id_token': 'fixture-id', 'access_token': 'fixture-access',
            'refresh_token': 'fixture-refresh', 'account_id': 'fixture-account'}})
        self.snapshot = {'type': 'auth-file', 'provider': 'codex', 'content': self.content}
        self.receipt = dict(session_id='b' * 32, project_id='c' * 32, generation='d' * 32,
                            profile='developer', settlement='confirmed', agent_id=recovery.AGENT,
                            run_id=self.scope['runId'], outcome='stopped')
        self.enterContext(patch.object(recovery, 'protected_parents'))
        self.enterContext(patch.object(recovery, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)))
        measured = Path.lstat

        def root_info(path):
            result = measured(path)
            if path == self.root or path in (self.host.home, self.host.codex_home):
                uid = 0 if path == self.root else 123
                return SimpleNamespace(st_mode=result.st_mode, st_dev=result.st_dev, st_ino=result.st_ino,
                                       st_uid=uid, st_gid=uid)
            return result

        self.enterContext(patch.object(Path, 'lstat', root_info))
        self.verified = self.enterContext(patch.object(recovery, 'verify_lifetime_owner'))
        self.dead = self.enterContext(patch.object(recovery, 'lifetime_owner_stopped', return_value=True))
        self.read = self.enterContext(patch.object(recovery, 'read_settlement', return_value=self.receipt))
        self.boot = self.enterContext(patch.object(recovery, 'current_boot_id', return_value=BOOT))
        self.staged = self.enterContext(patch.object(recovery.ManagedCodexAuth, 'read_staged', return_value=self.content))
        self.enterContext(patch.object(recovery, 'load_policy', return_value={
            'company_id': self.scope['companyId'], 'agent_id': self.scope['agentId']}))
        self.enterContext(patch.object(recovery.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=123, pw_gid=123)))

    def seal(self):
        self.bind_dispatch()
        self.seal_reaped()
        recovery.seal(self.runtime, task_id=self.task, lease_id=self.lease, scope=self.scope,
                      original_owner=OWNER, host=self.host, receipt=self.receipt,
                      account_identity=self.account, snapshot=self.snapshot)

    def dispatch_scope(self):
        return dict(task_id=self.task, lease_id=self.lease, scope=self.scope, original_owner=OWNER,
                    host=self.host, session=self.receipt, account_identity=self.account,
                    subscription='fixture-account')

    def bind_dispatch(self):
        recovery.bind_dispatch(self.runtime, **self.dispatch_scope())

    def seal_reaped(self):
        recovery.seal_reaped(self.runtime, **self.dispatch_scope(), snapshot=self.snapshot)

    def settle(self, op, **changes):
        request = dict(operation=op, taskId=self.task, leaseId=self.lease, scope=self.scope)
        if op == 'credentials':
            request['accountIdentity'] = self.account
        return recovery.restore_termination(self.runtime, {**request, **changes}, self.settings)

    def unlaunched_allocation(self):
        target = object.__new__(installed.Allocation)
        target._lifetime_owner = OWNER
        target.scope, target.id, target.host = self.scope, self.task, self.host
        target.root, target.settings = self.root, self.settings
        target.prepared = (None, {'environmentLeaseId': self.lease}, self.account, None, None, False)
        target.reservation = SimpleNamespace(_runner_launched=False, fence=lambda: None, stop=lambda: self.receipt)
        target.managed = recovery.ManagedCodexAuth(self.host, self.account, 'fixture-revision', self.content)
        target.process = target.worker = target.startup = None
        target.stopped, target.drained = Event(), Event()
        target.completed = target.credential_observed = target._postdrain_retired = False
        target._dispatch_checkpoint_attempted = True
        return target

    def test_exact_live_refusal_before_staging_completes_and_leaves_room_for_new_allocation(self):
        self.bind_dispatch()
        target = self.unlaunched_allocation()

        @contextmanager
        def private_codex(host):
            self.assertEqual(host, self.host)
            fd = os.open(host.codex_home, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                yield fd
            finally:
                os.close(fd)

        with (patch.object(installed, 'RUNTIME', self.runtime),
              patch.object(recovery.ManagedCodexAuth, 'directory', side_effect=private_codex),
              patch.object(installed, 'protected_never_staged', return_value=None)):
            self.read.return_value = None
            with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
                target.complete()
            self.assertFalse(target.completed)
            self.read.return_value = self.receipt
            target.stop()
            self.assertFalse(target.can_retire())
            target.complete()
            self.assertTrue(target.completed)
            self.assertTrue(target.can_retire())
            self.assertFalse(target._postdrain_retired)
            with self.assertRaisesRegex(ValueError, 'scope or owner is unconfirmed'):
                self.settle('complete')  # Replacement has no live no-launch witness.
            self.assertTrue(installed.native_task_resources_present())
            target.cleanup()
            self.assertFalse(installed.native_task_resources_present())
            next_id, next_run = str(uuid4()), str(uuid4())
            with (patch.object(installed, 'require_lifetime_owner', return_value=OWNER),
                  patch.object(installed, 'verify_local_profile'),
                  patch.object(installed, 'protected_parents'), patch.object(installed, 'protected_control'),
                  patch.object(installed, 'load_policy', return_value={
                      'company_id': self.scope['companyId'], 'agent_id': self.scope['agentId']}),
                  patch.object(installed.pwd, 'getpwnam', side_effect=lambda user: SimpleNamespace(
                      pw_uid=123 if user == self.settings['runner_user'] else 124, pw_gid=123)),
                  patch.object(installed, 'owner_start_ticks', return_value=1), patch.object(installed.os, 'chown')):
                successor = installed.Allocation({**self.settings, 'core_user': 'fixture-core'},
                                                 {**self.scope, 'runId': next_run}, next_id, None)
                self.assertEqual(successor.id, next_id)
                self.assertEqual(successor.scope['runId'], next_run)
                self.assertFalse(successor.stopped.is_set())
        self.verified.assert_called_with(*OWNER, pid=os.getpid())
        self.staged.assert_not_called()

    def test_live_launching_witness_without_positive_no_spawn_or_staging_remains_fenced(self):
        self.bind_dispatch()
        with patch.object(installed, 'RUNTIME', self.runtime):
            for ambiguous in ('staging-attempted', 'fork-attempted', 'runner-launched'):
                with self.subTest(ambiguous=ambiguous):
                    target = self.unlaunched_allocation()
                    if ambiguous == 'staging-attempted':
                        with (patch.object(recovery.ManagedCodexAuth, 'directory', side_effect=OSError('fixture staging failure')),
                              self.assertRaises(OSError)):
                            target.managed.stage()
                    elif ambiguous == 'fork-attempted':
                        target.managed._launching = True
                    else:
                        target.reservation._runner_launched = True
                    with self.assertRaisesRegex(ValueError, 'allocation changed|writeback is unconfirmed'):
                        target.complete()
                    self.assertFalse(target.completed)
                    self.assertFalse(target.can_retire())
                    target.cleanup()
                    self.assertTrue(self.root.is_dir())
                    self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'launching')
        self.staged.assert_not_called()

    def test_live_owner_seals_only_after_exact_native_reap_and_existing_stop_receipt(self):
        target = object.__new__(installed.Allocation)
        target._lifetime_owner = OWNER
        target.scope, target.id, target.host = self.scope, self.task, self.host
        target.prepared = (None, {'environmentLeaseId': self.lease}, self.account, None, None, False)
        target.reservation = SimpleNamespace(_native_host_reaped=False, stop=lambda: self.receipt)
        target.managed = SimpleNamespace(_launching=True, snapshot=lambda _: self.snapshot)
        with patch.object(installed, 'RUNTIME', self.runtime):
            target.seal_postdrain()
            self.assertFalse((self.root / recovery.RECORD).exists())
            self.bind_dispatch()
            self.seal_reaped()
            target.reservation._native_host_reaped = True
            target.seal_postdrain()
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'drained')

    def test_replacement_router_does_not_fall_back_if_exact_post_drain_proof_is_invalid(self):
        self.seal()
        request = dict(operation='status', taskId=self.task, leaseId=self.lease, scope=self.scope)
        with (patch.object(installed, 'RUNTIME', self.runtime),
              patch.object(installed, 'assert_qualification_cgroup_idle'),
              patch.object(installed, 'settle_never_staged') as never):
            self.assertEqual(installed.settle_prior_termination(request, self.settings)['proof'], 'post_drain')
            self.read.return_value = None
            with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
                installed.settle_prior_termination(request, self.settings)
            never.assert_not_called()

    def test_owner_lost_after_reap_and_exact_settlement_before_final_seal(self):
        self.bind_dispatch()
        saved = self.root / recovery.RECORD
        self.assertIsNone(recovery.load(saved)['snapshotDigest'])
        self.staged.assert_not_called()
        # A stock atomic refresh can replace the token file during this run.
        # Keep the new bytes for the same selected account, never the older copy.
        self.content = self.content.replace('fixture-refresh', 'fixture-rotated')
        self.snapshot = {**self.snapshot, 'content': self.content}
        self.staged.return_value = self.content
        self.seal_reaped()
        self.assertEqual(recovery.load(saved)['phase'], 'reaped')
        self.assertNotIn('fixture-rotated', saved.read_text())
        self.staged.reset_mock()
        for invalid in (None, {**self.receipt, 'generation': 'e' * 32}, {**self.receipt, 'outcome': 'passed'}):
            with self.subTest(receipt=invalid), patch.object(recovery, 'read_settlement', return_value=invalid):
                with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
                    self.settle('credentials')
        self.staged.assert_not_called()
        self.assertEqual(self.settle('stop')['phase'], 'interrupted')
        self.assertTrue(self.settle('status')['executionStopped'])
        with self.assertRaisesRegex(ValueError, 'copyback is unconfirmed'):
            self.settle('retire')
        self.assertEqual(self.settle('credentials')['credential'], self.snapshot)
        self.assertFalse(self.settle('status')['retired'])
        # Authenticated SDK Complete follows its native CAS. Destroy is then
        # idempotent and can never offer the old copy again.
        self.assertTrue(self.settle('complete')['retired'])
        self.assertTrue(self.settle('retire')['retired'])
        self.assertIsNone(self.settle('credentials')['credential'])

    def test_launching_witness_never_recovers_and_reaped_witness_requires_original_owner_and_boot(self):
        self.bind_dispatch()
        self.read.reset_mock()
        with self.assertRaisesRegex(ValueError, 'scope or owner is unconfirmed'):
            self.settle('credentials')
        self.read.assert_not_called()
        self.staged.assert_not_called()
        self.seal_reaped()
        self.staged.reset_mock()
        for signoff in (patch.object(recovery, 'lifetime_owner_stopped', return_value=False),
                        patch.object(recovery, 'current_boot_id', return_value=str(uuid4()))):
            with signoff, self.assertRaisesRegex(ValueError, 'scope or owner is unconfirmed'):
                self.settle('credentials')
        with self.assertRaisesRegex(ValueError, 'scope or owner is unconfirmed'):
            self.settle('credentials', leaseId=str(uuid4()))
        self.staged.assert_not_called()
        self.assertTrue(self.root.is_dir())

    def test_reap_checkpoint_refuses_another_account_or_replaced_home_without_promotion(self):
        self.bind_dispatch()
        foreign = self.content.replace('fixture-account', 'foreign-account')
        self.staged.return_value = foreign
        with self.assertRaisesRegex(ValueError, 'credential snapshot changed'):
            recovery.seal_reaped(self.runtime, **self.dispatch_scope(), snapshot={**self.snapshot, 'content': foreign})
        self.staged.reset_mock()
        self.host.codex_home.rename(self.root / 'saved-home')
        self.host.codex_home.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, 'dispatch checkpoint changed'):
            self.seal_reaped()
        self.staged.assert_not_called()
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'launching')

    def test_exact_status_snapshot_completion_and_destroy_are_idempotent(self):
        self.seal()
        self.assertEqual(self.verified.call_count, 3)
        self.verified.assert_called_with(*OWNER, pid=os.getpid())
        saved = self.root / recovery.RECORD
        data = saved.read_text()
        self.assertNotIn('fixture-access', data)
        self.assertNotIn('fixture-refresh', data)
        self.assertNotIn(self.account, data)
        self.staged.reset_mock()
        self.assertEqual(self.settle('stop')['phase'], 'interrupted')
        self.assertTrue(self.settle('status')['executionStopped'])
        self.staged.assert_not_called()
        self.assertEqual(self.settle('credentials')['credential'], self.snapshot)
        self.assertEqual(self.settle('credentials')['credential'], self.snapshot)
        self.assertEqual(recovery.load(saved)['phase'], 'offered')
        self.assertTrue(self.settle('complete')['retired'])
        self.assertFalse(self.root.exists())
        self.assertTrue(self.settle('complete')['retired'])
        self.assertTrue(self.settle('retire')['retired'])
        self.assertIsNone(self.settle('credentials')['credential'])
        self.assertNotIn('fixture-refresh', (self.runtime / recovery.RETIRED).read_text())

    def test_positive_drain_is_independent_from_a_dead_owner_and_a_staged_file(self):
        self.read.return_value = None
        with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
            self.seal()
        with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
            self.settle('status')
        self.assertTrue(self.root.exists())
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'reaped')

    def test_wrong_owner_scope_live_owner_or_different_receipt_cannot_read_tokens(self):
        self.seal()
        self.staged.reset_mock()
        for bad in (dict(taskId=str(uuid4())), dict(leaseId=str(uuid4())),
                    dict(scope={**self.scope, 'runId': str(uuid4())}),
                    dict(accountIdentity='wrong-connection')):
            with self.subTest(field=next(iter(bad))), self.assertRaises(ValueError):
                self.settle('credentials', **bad)
        self.dead.return_value = False
        with self.assertRaisesRegex(ValueError, 'scope or owner'):
            self.settle('credentials')
        self.dead.return_value = True
        self.read.return_value = {**self.receipt, 'session_id': 'e' * 32}
        with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
            self.settle('credentials')
        self.staged.assert_not_called()

    def test_changed_private_auth_file_is_not_offered_even_for_same_account(self):
        self.seal()
        self.staged.return_value = self.content.replace('fixture-access', 'different-access')
        with self.assertRaisesRegex(ValueError, 'bytes changed'):
            self.settle('credentials')
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'drained')

    def test_replaced_private_home_is_rejected_before_any_credential_read(self):
        self.seal()
        self.staged.reset_mock()
        self.host.codex_home.rename(self.host.home / 'fixture-old')
        self.host.codex_home.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, 'credential home changed'):
            self.settle('credentials')
        self.staged.assert_not_called()

    def test_only_authenticated_complete_after_offer_can_authorize_deletion(self):
        self.seal()
        for op in ('complete', 'retire'):
            with self.assertRaisesRegex(ValueError, 'copyback is unconfirmed'):
                self.settle(op)
        self.settle('credentials')
        with self.assertRaisesRegex(ValueError, 'copyback is unconfirmed'):
            self.settle('retire')
        self.assertTrue(self.root.exists())

    def test_lost_reply_after_deletion_retries_the_exact_durable_tombstone(self):
        self.seal()
        self.settle('credentials')
        writer = recovery.replace_private
        tombstone = self.runtime / recovery.RETIRED

        def lose_after_removal(path, content):
            if path == tombstone and json.loads(content)['phase'] == 'retired':
                raise OSError('fixture lost final phase write')
            return writer(path, content)

        with patch.object(recovery, 'replace_private', side_effect=lose_after_removal):
            with self.assertRaisesRegex(OSError, 'fixture lost'):
                self.settle('complete')
        self.assertFalse(self.root.exists())
        self.assertEqual(recovery.load(tombstone)['phase'], 'retiring')
        self.assertTrue(self.settle('retire')['retired'])
        self.assertTrue(self.settle('complete')['retired'])

    def test_live_offer_survives_owner_loss_before_core_complete(self):
        self.seal()
        scope = dict(task_id=self.task, lease_id=self.lease, scope=self.scope, owner=OWNER)
        recovery.mark_live_offered(self.runtime, **scope, account_identity=self.account, snapshot=self.snapshot)
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'offered')
        self.assertTrue(self.settle('complete')['retired'])
        self.assertFalse(self.root.exists())

    def test_live_copyback_receipt_survives_crash_between_fence_and_deletion(self):
        self.seal()
        scope = dict(task_id=self.task, lease_id=self.lease, scope=self.scope, owner=OWNER)
        recovery.mark_live_offered(self.runtime, **scope, account_identity=self.account, snapshot=self.snapshot)
        with patch.object(recovery.shutil, 'rmtree', side_effect=OSError('fixture owner stopped')):
            with self.assertRaisesRegex(OSError, 'fixture owner stopped'):
                recovery.complete_live(self.runtime, **scope, settings=self.settings)
        self.assertTrue(self.root.exists())
        self.assertEqual(recovery.load(self.runtime / recovery.RETIRED)['phase'], 'retiring')
        self.assertIsNone(self.settle('credentials')['credential'])
        self.assertTrue(self.settle('retire')['retired'])
        self.assertFalse(self.root.exists())

    def write_then_fail_fsync(self, target_phase):
        writer = recovery.replace_private
        tombstone = self.runtime / recovery.RETIRED

        def replace(path, content):
            if path != tombstone or json.loads(content)['phase'] != target_phase:
                return writer(path, content)

            def fail_after_rename(parent):
                self.assertEqual(parent, self.runtime)
                self.assertEqual(json.loads(tombstone.read_text())['phase'], target_phase)
                raise OSError('fixture parent fsync failed after rename')

            with patch('project_executor_sessions.sync_directory', side_effect=fail_after_rename):
                return writer(path, content)

        return patch.object(recovery, 'replace_private', side_effect=replace)

    def test_visible_retiring_after_failed_parent_fsync_cannot_unlink_on_retry(self):
        self.seal()
        self.settle('credentials')
        with self.write_then_fail_fsync('retiring'), self.assertRaisesRegex(OSError, 'after rename'):
            self.settle('complete')
        self.assertTrue(self.root.exists())
        self.assertEqual(recovery.load(self.runtime / recovery.RETIRED)['phase'], 'retiring')
        with patch.object(recovery, 'sync_directory', side_effect=OSError('fixture storage still unavailable')):
            for operation in ('retire', 'complete', 'status', 'credentials'):
                with self.subTest(operation=operation), self.assertRaisesRegex(OSError, 'still unavailable'):
                    self.settle(operation)
                self.assertTrue(self.root.exists())
        self.assertTrue(self.settle('retire')['retired'])
        self.assertFalse(self.root.exists())

    def test_visible_retired_after_failed_parent_fsync_is_not_acknowledged_on_retry(self):
        self.seal()
        self.settle('credentials')
        with self.write_then_fail_fsync('retired'), self.assertRaisesRegex(OSError, 'after rename'):
            self.settle('complete')
        self.assertFalse(self.root.exists())
        self.assertEqual(recovery.load(self.runtime / recovery.RETIRED)['phase'], 'retired')
        with patch.object(recovery, 'sync_directory', side_effect=OSError('fixture storage still unavailable')):
            for operation in ('retire', 'complete', 'status', 'credentials'):
                with self.subTest(operation=operation), self.assertRaisesRegex(OSError, 'still unavailable'):
                    self.settle(operation)
        self.assertTrue(self.settle('retire')['retired'])
        self.assertTrue(self.settle('status')['retired'])

    def test_failed_writeahead_never_deletes_the_only_private_copy(self):
        self.seal()
        self.settle('credentials')
        with patch.object(recovery, 'replace_private', side_effect=OSError('fixture write failed')):
            with self.assertRaisesRegex(OSError, 'fixture write'):
                self.settle('complete')
        self.assertTrue(self.root.exists())
        self.assertFalse((self.runtime / recovery.RETIRED).exists())
        self.assertEqual(self.settle('credentials')['credential'], self.snapshot)
