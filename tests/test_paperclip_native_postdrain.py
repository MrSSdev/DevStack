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
        self.host.state.mkdir(mode=0o700)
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

    def test_reaped_before_controller_drain_preserves_claim_and_blocks_replacement(self):
        import paperclip_pc01 as pilot
        import project_executor_sessions as sessions

        # Use the actual empty run claim, never a prepared or confirmed receipt.
        ledger = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = self.scope['runId']
        with (patch.object(sessions, 'SESSION_STATE', ledger / 'sessions'),
              patch.object(sessions, 'private_directory'),
              patch.object(sessions, 'private_file', recovery.private_file),
              patch.object(recovery, 'read_settlement', wraps=pilot.read_settlement) as read,
              patch.object(installed, 'RUNTIME', self.runtime),
              patch.object(installed, 'assert_qualification_cgroup_idle'),
              patch.object(installed, 'protected_never_staged', return_value=None),
              patch.object(installed, 'settle_never_staged') as fallback):
            pilot.claim_run(run)
            self.bind_dispatch()
            self.seal_reaped()
            saved = self.root / recovery.RECORD
            before = recovery.load(saved)
            self.assertEqual(before['phase'], 'reaped')
            self.staged.reset_mock()
            for op in ('status', 'stop', 'credentials', 'complete', 'retire'):
                request = dict(operation=op, taskId=self.task, leaseId=self.lease, scope=self.scope)
                if op == 'credentials':
                    request['accountIdentity'] = self.account
                with self.subTest(operation=op):
                    read.reset_mock()
                    with self.assertRaisesRegex(ValueError, 'exact drain receipt'):
                        installed.settle_prior_termination(request, self.settings)
                    read.assert_called_once_with(run, before['session']['session_id'])
            fallback.assert_not_called()
            self.staged.assert_not_called()
            self.dead.assert_called_with(*OWNER)
            self.assertEqual(recovery.load(saved), before)
            self.assertFalse((self.runtime / recovery.RETIRED).exists())
            self.assertTrue(installed.native_task_resources_present())
            self.assertIsNone(pilot.settlement_entry(run, before['session']['session_id']))
            with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                pilot.claim_run(run)

    def test_team_reap_still_requires_the_dispatched_agent_and_environment(self):
        marker = dict(native_task_id=self.task, native_lease_id=self.lease, run_id=self.scope['runId'],
                      native_owner_unit=OWNER[0], native_owner_invocation=OWNER[1])
        request = {key: self.receipt[key] for key in recovery.SESSION}
        policy = dict(company_id=self.scope['companyId'], native_environment_id=self.scope['environmentId'])
        self.bind_dispatch()
        self.seal_reaped()
        for agent in (None, str(uuid4()), self.scope['agentId']):
            if agent:
                marker['native_agent_id'] = agent
            if agent == self.scope['agentId']:
                recovery.verify_controller_reap(self.runtime, self.settings, marker, request, policy)
                policy['native_environment_id'] = str(uuid4())
            with self.assertRaisesRegex(ValueError, 'exact reap'):
                recovery.verify_controller_reap(self.runtime, self.settings, marker, request, policy)

    def test_retained_writer_requires_same_owner_state_and_positive_reap(self):
        import subprocess
        marker = dict(native_task_id=self.task, native_lease_id=self.lease, run_id=self.scope['runId'],
                      native_owner_unit=OWNER[0], native_owner_invocation=OWNER[1])
        request = {key: self.receipt[key] for key in recovery.SESSION}
        def verify():
            recovery.verify_controller_reap(self.runtime, self.settings, marker, request, recovery.load_policy())

        self.bind_dispatch()
        saved = self.root / recovery.RECORD
        for pid, started in ((1, 200), (234, None), (234, False), (234, 0)):
            with self.assertRaises(ValueError):
                recovery.bind_runner(self.runtime, pid, started, **self.dispatch_scope())
        recovery.bind_runner(self.runtime, 234, 500, **self.dispatch_scope())
        original = saved.read_bytes()
        with (patch.object(recovery.RunnerHost, 'verify_installation') as installation,
              patch.object(recovery, 'reap_lineage') as reap):
            self.dead.return_value = False
            with self.assertRaisesRegex(ValueError, 'exact reap'):
                verify()
            installation.assert_not_called()
            self.dead.return_value = True
            old = self.host.home / 'before'
            self.host.state.rename(old)
            self.host.state.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, 'state directory'):
                verify()
            self.host.state.rmdir()
            old.rename(self.host.state)
            reap.assert_not_called()
            reap.side_effect = subprocess.CalledProcessError(1, 'fixture')
            with self.assertRaises(subprocess.CalledProcessError):
                verify()
            self.assertEqual(saved.read_bytes(), original)
            reap.side_effect = None
            with patch.object(recovery, 'replace_private', side_effect=OSError('lost checkpoint')), self.assertRaises(OSError):
                verify()
            self.assertEqual(saved.read_bytes(), original)
            verify()
            verify()
            self.assertEqual(reap.call_count, 3)
            reap.assert_called_with(self.host, 234, 500, {'user': 123, 'group': 123, 'extra_groups': ()})
            self.assertEqual(recovery.load(saved)['phase'], 'lineage')
        self.staged.assert_not_called()

    def test_visible_runner_rename_and_retryable_reap_sync(self):
        self.bind_dispatch()
        write = recovery.replace_private
        def interrupted(path, content):
            write(path, content)
            raise OSError('directory sync')
        with (patch.object(recovery, 'replace_private', side_effect=interrupted),
              patch.object(recovery, 'sync_directory') as sync):
            writer = recovery.bind_runner(self.runtime, 234, 500, **self.dispatch_scope())
            sync.assert_called_once_with(self.root)
        def retry(path, content):
            if not attempts:
                attempts.append(True)
                raise OSError('fixture interrupted before rename')
            write(path, content)
        attempts = []
        with patch.object(recovery, 'replace_private', side_effect=retry) as persist:
            recovery.seal_reaped(self.runtime, **self.dispatch_scope(), writer=writer, snapshot=self.snapshot)
            self.assertEqual(persist.call_count, 2)
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'reaped')

    def test_live_runner_checkpoint_binds_exact_writer(self):
        self.bind_dispatch()
        writer = recovery.bind_runner(self.runtime, 234, 500, **self.dispatch_scope())
        with self.assertRaises(ValueError):
            self.seal_reaped()
        with self.assertRaises(ValueError):
            recovery.seal_reaped(self.runtime, **self.dispatch_scope(), writer=[235, *writer[1:]], snapshot=self.snapshot)
        self.staged.assert_not_called()
        recovery.seal_reaped(self.runtime, **self.dispatch_scope(), writer=writer, snapshot=self.snapshot)
        self.assertEqual(recovery.load(self.root / recovery.RECORD)['phase'], 'reaped')

    def test_controller_reap_requires_exact_dispatch_metadata(self):
        marker = dict(native_task_id=self.task, native_lease_id=self.lease, run_id=self.scope['runId'],
                      native_owner_unit=OWNER[0], native_owner_invocation=OWNER[1])
        request = {key: self.receipt[key] for key in recovery.SESSION}
        policy = recovery.load_policy()
        self.bind_dispatch()
        with self.assertRaisesRegex(ValueError, 'exact reap'):
            recovery.verify_controller_reap(self.runtime, self.settings, marker, request, policy)
        self.seal_reaped()
        self.staged.reset_mock()
        for key, value in (('native_task_id', str(uuid4())), ('native_lease_id', str(uuid4())),
                           ('run_id', str(uuid4())), ('native_owner_invocation', 'f' * 32),
                           ('native_owner_unit', 'devstack-paperclip-native@fixture.service'),
                           ('session_id', '1' * 32), ('project_id', '2' * 32), ('generation', '3' * 32),
                           ('profile', 'read-only'), ('company_id', str(uuid4())), ('agent_id', str(uuid4()))):
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, 'exact reap'):
                inputs = [{**part, key: value} if key in part else part for part in (marker, request, policy)]
                recovery.verify_controller_reap(self.runtime, self.settings, *inputs)
        self.dead.assert_not_called()
        self.staged.assert_not_called()

    def test_owner_loss_after_host_drain_uses_controller_receipt_for_same_task(self):
        self.settle_after_owner_loss(host_drained=True)

    def test_reaped_owner_loss_settles_only_through_exact_controller_stop(self):
        self.settle_after_owner_loss(host_drained=False)

    def test_confirmed_stop_finishes_marker_cleanup_after_offer(self):
        self.settle_after_owner_loss(host_drained=False, delayed_cleanup='offered')

    def test_confirmed_stop_finishes_marker_cleanup_after_retirement(self):
        self.settle_after_owner_loss(host_drained=False, delayed_cleanup='retired')

    def test_maintenance_finishes_confirmed_marker_cleanup_after_retirement(self):
        self.settle_after_owner_loss(host_drained=False, delayed_cleanup='retired', maintenance=True)

    def test_refresh_finishes_confirmed_marker_cleanup_after_retirement(self):
        self.settle_after_owner_loss(host_drained=False, delayed_cleanup='retired', refresh=True)

    def test_stop_receipt_survives_lost_reap_checkpoint(self):
        with (patch.object(recovery.RunnerHost, 'verify_installation'),
              patch.object(recovery, 'reap_lineage') as reap):
            self.settle_after_owner_loss(host_drained=True, running=True)
            reap.assert_called_once_with(self.host, 234, 500, {'user': 123, 'group': 123, 'extra_groups': ()})

    def test_stop_after_runner_start_before_durable_reap(self):
        with (patch.object(recovery.RunnerHost, 'verify_installation'),
              patch.object(recovery, 'reap_lineage') as reap):
            self.settle_after_owner_loss(host_drained=False, running=True)
            reap.assert_called_once_with(self.host, 234, 500, {'user': 123, 'group': 123, 'extra_groups': ()})

    def settle_after_owner_loss(self, *, host_drained, delayed_cleanup=None, refresh=False, running=False, maintenance=False):
        import paperclip_native_exec as native
        import paperclip_pc01 as pilot
        import paperclip_project_cap as caps
        import project_executor_sessions as sessions
        from test_paperclip_pc01 import GENERATION, LOCAL, POLICY, SID, authorized, use_disposable_registry

        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        run = self.scope['runId']
        policy = {**POLICY, 'company_id': self.scope['companyId'], 'agent_id': self.scope['agentId']}
        binding = caps.project_binding(LOCAL, policy)
        grant = authorized(SID, LOCAL, pilot.AGENT, GENERATION)
        grant['request']['profile'] = 'developer'
        grant['binding'].update(boot=BOOT, services=[])
        grant['paperclip_binding'] = binding
        marker = dict(mode=native.MODE, run_id=run, deadline=None, native_host_fence=True,
                      native_owner_unit=OWNER[0], native_owner_invocation=OWNER[1],
                      paperclip_binding=binding, cap_revision='e' * 32)
        if not host_drained:
            marker.update(native_task_id=self.task, native_lease_id=self.lease)
        checkpoint = {**self.dispatch_scope(), 'session': grant['request']}
        self.enterContext(patch.object(sessions, 'SESSION_STATE', work / 'sessions'))
        self.enterContext(patch.object(sessions, 'PERMITS', work / 'permits'))
        self.enterContext(patch.object(sessions, 'RUNTIME', work / 'run'))
        self.enterContext(patch.object(sessions, 'private_directory'))
        self.enterContext(patch.object(sessions, 'private_file', recovery.private_file))
        self.enterContext(patch.object(sessions, 'read_control_json', lambda path: json.loads(path.read_text())))
        self.enterContext(patch.object(pilot, 'load_policy', return_value=policy))
        self.enterContext(patch.object(caps, 'records', return_value=({'binding': binding, 'profile': 'developer'}, None)))
        self.enterContext(patch.object(recovery, 'read_settlement', pilot.read_settlement))
        self.enterContext(patch.object(installed, 'RUNTIME', self.runtime))
        self.enterContext(patch.object(installed, 'load_settings', return_value=self.settings))
        self.enterContext(patch.object(sessions, 'current_boot_id', return_value=BOOT))
        self.enterContext(patch.object(installed, 'assert_qualification_cgroup_idle'))
        self.enterContext(patch.object(installed, 'protected_never_staged', return_value=None))

        # Both checkpoints belong to the original owner. No settlement yet.
        with sessions.registry_lock():
            journal = sessions.Journal(sessions.SESSION_STATE)
            journal.save(SID, {**grant, 'state': 'running', 'invocation': 'f' * 32})
            sessions.publish_permit(grant)
            record = sessions.lookup(journal, SID).record
            record.mkdir(exist_ok=True)
            (record / 'identity-s.json').touch()
            pilot.claim_run(run)
            recovery.bind_dispatch(self.runtime, **checkpoint)
            sessions.replace_private(record / 'paperclip-pc01.json', sessions.encoded(marker))
            sessions.save_native_host_state(record, marker, 'launching')
            if running:
                recovery.bind_runner(self.runtime, 234, 500, **checkpoint)
            else:
                recovery.seal_reaped(self.runtime, **checkpoint, snapshot=self.snapshot)
            if host_drained:
                sessions.record_native_host_drain(record, marker)
            self.staged.reset_mock()
            original = recovery.load(self.root / recovery.RECORD)
            self.assertEqual(original['phase'], 'running' if running else 'reaped')
            self.assertIsNone(pilot.settlement_entry(run, SID))

        # Reload the durable journal, with no live allocation or process.
        with (patch.object(sessions.DurableSession, 'observe', return_value=('absent', None)),
              patch.object(sessions.DurableSession, 'identity', return_value=grant['identity']),
              patch.object(sessions, 'confirm_cleanup') as cleanup,
              patch.object(sessions, 'credentials_in_use', return_value=False) as in_use,
              patch.object(sessions, 'enqueue') as enqueue,
              patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True) as stopped):
            with sessions.registry_lock():
                journal = sessions.Journal(sessions.SESSION_STATE)
                session = sessions.lookup(journal, SID)
                ended = sessions.refresh(journal, session)
            stopped.assert_called_once_with(*OWNER)
            if not host_drained:
                self.assertEqual(ended['state'], 'recovery_required')
                self.assertEqual(sessions.native_host_state(record, marker), 'owner-lost')
                self.assertIsNone(pilot.settlement_entry(run, SID))
                self.assertIsNone(sessions.read_permit(sessions.permit_path(LOCAL, pilot.AGENT)))
                ordinary_settle = sessions.settle_paperclip

                def checked_settle(journal, session, run_id, *args, **kwargs):
                    cleanup.assert_called_once_with(session)
                    in_use.assert_called_once_with(*grant['identity'])
                    self.assertEqual(sessions.native_host_state(record, marker), 'owner-lost')
                    return ordinary_settle(journal, session, run_id, *args, **kwargs)

                with (patch.object(sessions, 'save_native_host_state', wraps=sessions.save_native_host_state) as save_host,
                      patch.object(sessions, 'settle_paperclip', side_effect=checked_settle) as settle_once,
                      patch.object(sessions, 'publish_permit', wraps=sessions.publish_permit) as publish):
                    if delayed_cleanup:
                        # Pause at either unlink, only after the real receipt is durable.
                        pending = record / (sessions.NATIVE_HOST_STATE if delayed_cleanup == 'offered' or refresh
                                            else 'paperclip-pc01.json')
                        unlink = Path.unlink

                        def defer(path, *args, **kwargs):
                            if path == pending:
                                self.assertIsNotNone(pilot.read_settlement(run, SID))
                                raise OSError('deferred fixture cleanup')
                            return unlink(path, *args, **kwargs)

                        with patch.object(Path, 'unlink', defer), self.assertRaisesRegex(OSError, 'deferred fixture'):
                            sessions.main(['stop-paperclip', SID, run])
                        confirmed = pilot.read_settlement(run, SID)
                    else:
                        confirmed = sessions.main(['stop-paperclip', SID, run])
                    settle_once.assert_called_once()
                    save_host.assert_not_called()
                    publish.assert_not_called()
                self.dead.assert_called_once_with(*OWNER)
                if running:
                    original.pop('writer')
                    original['phase'] = 'lineage'
                self.assertEqual(recovery.load(self.root / recovery.RECORD), original)
                self.assertEqual(confirmed, pilot.read_settlement(run, SID))
                session = sessions.lookup(sessions.Journal(sessions.SESSION_STATE), SID)
                ended = sessions.result(session.entry)
            self.staged.assert_not_called()
            if host_drained:
                cleanup.assert_called_once_with(session)
                in_use.assert_called_once_with(*grant['identity'])
            else:
                self.assertEqual([c.args[0].session_id for c in cleanup.call_args_list], [SID, SID])
                self.assertEqual([c.args for c in in_use.call_args_list], [tuple(grant['identity'])] * 2)
            enqueue.assert_not_called()
            self.assertEqual((ended['state'], ended['reason']), ('failed', 'proof-incomplete'))
            self.assertEqual(sessions.paperclip_run(session), marker if delayed_cleanup else None)
            self.assertEqual((record / sessions.NATIVE_HOST_STATE).exists(), delayed_cleanup == 'offered' or refresh)
            self.assertEqual(sessions.boot_receipts(), [])
            receipt = pilot.read_settlement(run, SID)
            self.assertEqual(receipt, {**ended, 'run_id': run, 'settlement': 'confirmed', 'outcome': 'stopped'})

        def settle(operation, **extra):
            request = dict(taskId=self.task, leaseId=self.lease, scope=self.scope, operation=operation, **extra)
            reply = installed.settle_prior_termination(request, self.settings)
            self.assertEqual((reply['taskId'], reply['runId'], reply['phase'], reply['proof']),
                             (self.task, run, 'interrupted', 'post_drain'))
            self.assertTrue(reply['executionStopped'] and reply['preparationStopped'])
            return reply

        def finish_cleanup():
            witness = self.root / recovery.RECORD if delayed_cleanup == 'offered' else self.runtime / recovery.RETIRED
            self.assertEqual(recovery.load(witness), {**original, 'phase': delayed_cleanup})
            ledger = pilot.ledger_path(run)
            before = ledger.stat().st_ino, ledger.read_bytes()
            self.staged.reset_mock()
            with (patch.object(sessions, 'enqueue') as enqueue, patch.object(sessions, 'publish_permit') as publish,
                  patch.object(sessions, 'verify_reaped_stop') as verify,
                  patch.object(sessions, 'settle_paperclip') as settle_again):
                if maintenance:
                    import paperclip_maintenance
                    with sessions.registry_lock():
                        journal = sessions.Journal(sessions.SESSION_STATE)
                        with patch.object(sessions, 'Journal', return_value=journal):
                            paperclip_maintenance.settle_target(dict(project_id=LOCAL, session_id=SID, run_id=run))
                elif refresh:
                    with sessions.registry_lock():
                        journal = sessions.Journal(sessions.SESSION_STATE)
                        self.assertEqual(sessions.refresh(journal, sessions.lookup(journal, SID)), ended)
                else:
                    self.assertEqual(sessions.main(['stop-paperclip', SID, run]), receipt)
                verify.assert_not_called()
                settle_again.assert_not_called()
                enqueue.assert_not_called()
                publish.assert_not_called()
            self.staged.assert_not_called()
            self.assertEqual((ledger.stat().st_ino, ledger.read_bytes()), before)
            self.assertEqual(recovery.load(witness), {**original, 'phase': delayed_cleanup})
            self.assertIsNone(sessions.paperclip_run(session))
            self.assertFalse((record / sessions.NATIVE_HOST_STATE).exists())
            self.assertEqual(sessions.boot_receipts(), [])

        self.assertFalse(settle('stop')['retired'])
        if running:
            if host_drained:
                original.pop('writer')
                original['phase'] = 'lineage'
            self.staged.assert_not_called()
            self.staged.return_value = self.content.replace('fixture-account', 'other')
            with self.assertRaisesRegex(ValueError, 'snapshot changed'):
                settle('credentials', accountIdentity=self.account)
            self.assertEqual(recovery.load(self.root / recovery.RECORD), original)
            self.staged.return_value = self.content
            original['snapshotDigest'] = recovery.digest(self.content)
        self.assertEqual(settle('credentials', accountIdentity=self.account)['credential'], self.snapshot)
        if delayed_cleanup == 'offered':
            finish_cleanup()
        # Model only the authenticated Complete callback after synthetic copyback.
        self.assertTrue(settle('complete')['retired'])
        self.assertTrue(settle('retire')['retired'])
        if delayed_cleanup == 'retired':
            finish_cleanup()
        self.assertEqual(recovery.load(self.runtime / recovery.RETIRED), {**original, 'phase': 'retired'})
        self.assertFalse(installed.native_task_resources_present())
        self.assertEqual(pilot.read_settlement(run, SID), receipt)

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
