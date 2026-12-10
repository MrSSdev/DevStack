from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_paperclip_pc01 import AGENT, COMPANY, ISSUE, LOCAL, OTHER, POLICY, PROJECT, RUN, SID, GENERATION
from test_paperclip_pc01 import authorized, use_disposable_registry
import paperclip_admin as admin
import paperclip_maintenance as maintenance
import paperclip_native_exec as native
import paperclip_native_owner as owner
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions


class PendingNativeStartTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = tmp / 'sessions'
        self.enterContext(patch.object(sessions, 'SESSION_STATE', self.base))
        runtime = tmp / 'runtime'
        runtime.mkdir()
        self.enterContext(patch.object(sessions, 'RUNTIME', runtime))
        self.enterContext(patch.object(sessions, 'PERMITS', tmp / 'permits'))
        self.enterContext(patch.object(sessions, 'update_read_lock', nullcontext))
        self.enterContext(patch.object(sessions, 'private_directory'))
        self.enterContext(patch.object(sessions, 'private_file', self.open_private))
        self.enterContext(patch.object(sessions, 'read_control_json', side_effect=lambda path: json.loads(path.read_text())))
        self.enterContext(patch.object(sessions.DurableSession, 'observe', return_value=('absent', None)))
        self.verify = self.enterContext(patch.object(sessions, 'verified_binding'))
        self.enqueue_impl = sessions.enqueue
        self.enqueue = self.enterContext(patch.object(sessions, 'enqueue'))
        self.drain = self.enterContext(patch.object(sessions, 'drain_known'))
        self.enterContext(patch.object(sessions, 'installed_core', return_value=SimpleNamespace(
            managed_services=SimpleNamespace(action_pending=lambda: False))))
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))
        self.enterContext(patch.object(pilot, 'load_policy', return_value=POLICY))
        self.approval = caps.project_binding(LOCAL, POLICY)
        self.cap = {'profile': 'developer', 'binding': self.approval, 'revision': 'd' * 32, 'draining': False}
        self.enterContext(patch.object(caps, 'read', return_value=self.cap))
        self.enterContext(patch.object(caps, 'records', return_value=(self.cap, None)))
        use_disposable_registry(self, tmp)

        entry = authorized(SID, LOCAL, pilot.AGENT, GENERATION)
        entry['request']['profile'] = 'developer'
        entry['binding']['services'] = []
        self.grant = {**entry, 'paperclip_binding': self.approval}
        sessions.Journal(self.base).save(SID, self.grant)
        sessions.publish_permit(self.grant)
        self.permit = sessions.permit_path(LOCAL, pilot.AGENT)
        self.assignment = pilot.NativeTaskAssignment(COMPANY, str(uuid4()), str(uuid4()),
                                                     'native-task', RUN, ISSUE, AGENT, PROJECT)
        self.generation = str(uuid4())

    @staticmethod
    def open_private(path, maximum):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        if os.fstat(fd).st_size > maximum:
            os.close(fd)
            raise ValueError('Unexpected test file size')
        return fd

    def reserve(self):
        return sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10)

    def approve(self, generation, *, deadline):
        self.assertEqual(generation, self.generation)
        self.assertGreater(deadline, time.monotonic())
        # A separate open and lock on the same real registry must succeed here.
        with sessions.registry_lock(blocking=False):
            return True

    def assert_no_worker(self):
        self.enqueue.assert_not_called()
        self.drain.assert_not_called()
        self.assertFalse((self.base / ('session-' + SID) / 'paperclip-pc01.json').exists())

    def test_one_exact_authorization_holds_registry_until_handoff(self):
        pending = self.reserve()
        with pending.admit(self.approve) as (_, session):
            self.assertEqual(session.request(), self.grant['request'])
            with self.assertRaises(BlockingIOError), sessions.registry_lock(blocking=False):
                self.fail('Another controller could have dispatched this session')
        self.verify.assert_called_once()
        with self.assertRaises(sessions.SessionError), pending.admit(self.approve):
            self.fail('A used approval was reused')
        with patch.object(sessions, 'stop_paperclip_run', return_value='existing-stop') as stop:
            self.assertEqual(pending.stop(), 'existing-stop')
            stop.assert_called_once_with(SID, RUN)

    def test_stop_while_core_reply_is_pending_preserves_grant_and_receipt(self):
        pending = self.reserve()

        def delayed(generation, *, deadline):
            self.approve(generation, deadline=deadline)
            self.assertEqual(pending.stop()['settlement'], 'confirmed')
            return True

        with self.assertRaisesRegex(sessions.SessionError, 'no longer pending'), pending.admit(delayed):
            self.fail('A reply in flight survived Stop')
        self.assertEqual(pending.stop(), pilot.read_settlement(RUN, SID))
        self.assertEqual(pilot.read_settlement(RUN, SID)['outcome'], 'stopped')
        self.assertEqual(sessions.Journal(self.base).record_for(SID), self.grant)
        self.assertEqual(sessions.read_permit(self.permit), self.grant)
        self.assert_no_worker()

    def test_stop_io_failure_retains_fence_after_storage_recovers(self):
        pending = self.reserve()

        def delayed(generation, *, deadline):
            self.approve(generation, deadline=deadline)
            with patch.object(sessions, 'sync_directory', side_effect=OSError('simulated directory sync failure')):
                with self.assertRaises(OSError):
                    pending.stop()
            # The prepare receipt was renamed but cannot confirm Stop.
            self.assertIsNone(pilot.read_settlement(RUN, SID))
            return True

        with self.assertRaisesRegex(sessions.SessionError, 'no longer pending'), pending.admit(delayed):
            self.fail('Storage recovery reactivated a failed Stop')
        self.assertEqual(pending.stop()['settlement'], 'confirmed')
        self.assertEqual(sessions.read_permit(self.permit), self.grant)
        self.assert_no_worker()

    def test_lost_owner_cannot_reconstruct_pending_authority(self):
        pending = self.reserve()
        self.assertEqual(pilot.ledger_path(RUN).read_bytes(), b'')
        with patch.object(sessions.os, 'getpid', return_value=os.getpid() + 1):
            with self.assertRaisesRegex(sessions.SessionError, 'owner changed'), pending.admit(self.approve):
                self.fail('A different process consumed the old owner’s reservation')
        with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
            self.reserve()
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assert_no_worker()

    def test_stop_of_other_pending_run_does_not_stop_current_reservation(self):
        pending = self.reserve()
        previous = self.assignment
        self.assignment = pilot.NativeTaskAssignment(COMPANY, previous.environment_id, str(uuid4()),
                                                     'another-task', OTHER, ISSUE, AGENT, PROJECT)
        other = self.reserve()
        self.assertEqual(other.stop()['run_id'], OTHER)
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        with pending.admit(self.approve) as (_, session):
            self.assertEqual(session.session_id, SID)

    def read_only_grant(self):
        entry = json.loads(json.dumps(self.grant))
        entry['request']['profile'] = 'read-only'
        entry['binding']['request'] = entry['request']
        del entry['binding']['services']
        self.grant = entry
        sessions.Journal(self.base).save(SID, entry)
        self.permit.unlink()
        sessions.publish_permit(entry)

    def test_read_only_requires_an_exact_cap_and_grant_and_no_legacy_mapping(self):
        self.assignment = replace(self.assignment, read_only=True)
        with self.assertRaisesRegex(sessions.SessionError, 'cap does not allow'):
            self.reserve()
        self.cap['profile'] = 'read-only'
        with self.assertRaisesRegex(sessions.SessionError, 'grant is unavailable'):
            self.reserve()
        self.read_only_grant()
        with patch.object(pilot, 'load_policy', return_value={**POLICY, 'codex_subscription': {}}):
            with self.assertRaisesRegex(sessions.SessionError, 'outside the approved mapping'):
                self.reserve()
        pending = self.reserve()
        with pending.admit(self.approve) as (_, session):
            self.assertEqual(session.request()['profile'], 'read-only')
        self.enqueue.assert_not_called()

    def test_read_only_prepared_revision_cannot_be_rebound_before_claim(self):
        self.cap['profile'] = 'read-only'
        self.read_only_grant()
        task, prepared = self.prepare_standard()
        self.cap['revision'] = 'e' * 32
        with self.assertRaisesRegex(sessions.SessionError, 'changed before reservation'):
            sessions.PendingNativeStart(task, self.generation, deadline=time.monotonic() + 10,
                                        prepared_grant=prepared)
        self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    def prepare_standard(self):
        target = object.__new__(owner.Allocation)
        target.stopped, target.reservation, target.prepared = Event(), None, None
        task = self.assignment
        target.scope = dict(companyId=task.company_id, environmentId=task.environment_id,
                            issueId=task.issue_id, agentId=task.agent_id, runId=task.run_id)
        target.id = task.task_id
        target.host = SimpleNamespace(home='/fixture/home', codex_home='/fixture/codex', state='/fixture/state')
        identity = {key: str(uuid4()) for key in owner.IDENTITY}
        identity.update(environmentLeaseId=task.lease_id, runId=task.run_id)
        request = task.project_id, identity, 'fixture-account'
        launch = target.prepare(*request, False)
        effective, _, _, _, grant, requested_ro = target.prepared
        self.assertIs(requested_ro, False)
        expected_profile = self.cap['profile']
        self.assertEqual(effective.profile, expected_profile)
        self.assertEqual(launch['configurationId'],
                         task.task_id + (':protected-read-only' if effective.read_only else ':protected'))
        if effective.read_only:
            with self.assertRaisesRegex(ValueError, 'Protected preparation changed'):
                target.prepare(*request, True)
        return effective, grant

    def test_standard_keeps_developer_only_with_matching_developer_grant(self):
        task, grant = self.prepare_standard()
        self.assertEqual(task.profile, 'developer')
        self.assertEqual(grant[3], self.cap['revision'])
        self.cap['profile'] = 'read-only'
        with self.assertRaisesRegex(sessions.SessionError, 'grant is unavailable'):
            self.prepare_standard()

    def test_rechecks_cap_and_withdrawal_after_core_reply(self):
        self.cap['profile'] = 'read-only'
        self.read_only_grant()
        for cause in ('cap revision', 'withdrawn permit'):
            with self.subTest(cause=cause):
                task = self.assignment
                self.assignment = pilot.NativeTaskAssignment(COMPANY, task.environment_id, str(uuid4()),
                                                             task.task_id, str(uuid4()), ISSUE, AGENT, PROJECT)
                effective, grant = self.prepare_standard()
                pending = sessions.PendingNativeStart(effective, self.generation, deadline=time.monotonic() + 10,
                                                      prepared_grant=grant)

                def delayed(generation, *, deadline):
                    self.approve(generation, deadline=deadline)
                    if cause == 'cap revision':
                        self.cap['revision'] = 'e' * 32
                    else:
                        sessions.withdraw(self.permit, self.grant, revoked=True)
                    return True

                with self.assertRaises(sessions.SessionError), pending.admit(delayed):
                    self.fail('A stale grant was admitted')
        self.assert_no_worker()

    def test_project_generation_replacement_is_refused_after_core_reply(self):
        pending = self.reserve()

        def replace_grant(generation, *, deadline):
            self.approve(generation, deadline=deadline)
            entry = json.loads(json.dumps(self.grant))
            entry['request']['generation'] = 'f' * 32
            entry['binding']['request'] = entry['request']
            sessions.Journal(self.base).save(SID, entry)
            self.permit.unlink()
            sessions.publish_permit(entry)
            return True

        with self.assertRaisesRegex(sessions.SessionError, 'session changed'), pending.admit(replace_grant):
            self.fail('A replacement generation inherited the old approval')
        self.assertEqual(pending.stop()['generation'], GENERATION)
        self.assertEqual(sessions.read_permit(self.permit)['request']['generation'], 'f' * 32)
        self.assert_no_worker()

    def test_expired_core_reply_never_reaches_the_local_handoff(self):
        now = time.monotonic()
        with patch.object(sessions.time, 'monotonic', return_value=now) as clock:
            pending = self.reserve()

            def delayed(generation, *, deadline):
                self.approve(generation, deadline=deadline)
                clock.return_value = deadline
                return True

            with self.assertRaisesRegex(pilot.Refused, 'deadline expired'), pending.admit(delayed):
                self.fail('Expired reply reached local handoff')
        self.assert_no_worker()

    def test_reservation_refuses_untracked_journal_without_recovery(self):
        unknown = self.base / ('session-' + '9' * 32)
        unknown.mkdir()
        before = (self.base / 'journal.json').read_bytes()
        with self.assertRaisesRegex(sessions.SessionError, 'administrator recovery'):
            self.reserve()
        self.assertTrue(unknown.is_dir())
        self.assertEqual((self.base / 'journal.json').read_bytes(), before)
        self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    def test_deadline_is_checked_after_binding_verification(self):
        now = time.monotonic()
        with patch.object(sessions.time, 'monotonic', return_value=now) as clock:
            pending = self.reserve()
            self.verify.side_effect = lambda *_args, **_kw: setattr(clock, 'return_value', now + 11)
            with self.assertRaisesRegex(pilot.Refused, 'deadline expired'), pending.admit(self.approve):
                self.fail('A late approval reached local handoff')
        self.assert_no_worker()

    @contextmanager
    def staged_exec_peer(self, *, valid_cgroup=True, cap_change=False, mock_stop=True):
        """The real local admission and socket gates, with a substitute for systemd."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as checkout:
            checkout.settimeout(2)
            dispatched = []

            def dispatch(journal, sid, project, generation, agent, profile, *, listener, paperclip):
                session = sessions.lookup(journal, sid)
                self.assertEqual(profile, self.assignment.profile)
                entry = session.entry
                session.record.mkdir(exist_ok=True)
                return self.enqueue_impl(journal, session, entry['identity'], entry['binding'],
                                         listener=listener, paperclip=paperclip)

            def start_unit(session):
                paperclip = sessions.paperclip_run(session)
                target = sessions.native_lease_socket(paperclip)
                self.assertIsNotNone(target)
                sessions.Journal(self.base).save(session.session_id, {**session.entry, 'invocation': 'b' * 32})
                checkout.connect(str(target))
                cgroup.return_value = ['0::' + session.cgroup] if valid_cgroup else ['0::/other.service']
                if cap_change:
                    self.cap['revision'] = 'e' * 32
                dispatched.append(paperclip)
                return SimpleNamespace(returncode=0)

            def observe(session):
                invocation = session.entry['invocation']
                return ('active', invocation) if invocation and not self.drain.called else ('absent', None)

            confirmed = {'run_id': RUN, 'settlement': 'confirmed'}
            stop_fixture = patch.object(sessions, 'stop_paperclip_run', return_value=confirmed) if mock_stop else nullcontext()
            with (patch.object(sessions.DurableSession, 'observe', observe),
                  patch.object(sessions.DurableSession, 'enqueue', start_unit),
                  patch.object(native, 'peer_cgroup') as cgroup,
                  patch.object(sessions, 'dispatch', side_effect=dispatch),
                  stop_fixture as drain):
                yield checkout, dispatched, drain

    def test_exact_stop_fences_a_live_exposed_stream_and_targets_only_its_marker(self):
        pending = self.reserve()
        with self.staged_exec_peer() as (checkout, dispatched, drain):
            with pending.exec_server(self.approve) as app:
                app.settimeout(2)
                app.sendall(b'ordinary stdio bytes')
                self.assertEqual(checkout.recv(65536), b'ordinary stdio bytes')
                self.assertEqual(pending.stop()['settlement'], 'confirmed')
                self.assertEqual(checkout.recv(1), b'')
                self.assertEqual(app.fileno(), -1)
            self.assertEqual(len(dispatched), 1)
            for call in drain.call_args_list:
                self.assertEqual(call.args, (SID, RUN))
                self.assertEqual(call.kwargs, {'expected_marker': dispatched[0], 'native_host_reaped': False})

    def test_stop_during_bridge_startup_never_returns_an_app_descriptor(self):
        pending = self.reserve()
        original_pair = socket.socketpair
        created = []

        def allocate(*args, **kwargs):
            self.assertTrue(pending._lock.locked(), 'App descriptor was allocated outside the Stop gate')
            pair = original_pair(*args, **kwargs)
            created.append(pair[0])
            return pair

        @contextmanager
        def stop_before_relay(_worker, _owner):
            self.assertEqual(len(created), 1)
            self.assertFalse(pending._lock.locked(), 'Relay startup held the Stop gate')
            self.assertEqual(pending.stop()['settlement'], 'confirmed')
            self.assertEqual(created[0].fileno(), -1)
            yield

        with self.staged_exec_peer() as (checkout, dispatched, drain):
            with (patch.object(socket, 'socketpair', side_effect=allocate),
                  patch.object(native, 'app_stream', stop_before_relay),
                  self.assertRaisesRegex(sessions.SessionError, 'reservation was stopped')):
                with pending.exec_server(self.approve):
                    self.fail('A stopped reservation returned an App descriptor')
            self.assertEqual(checkout.recv(1), b'')
            for call in drain.call_args_list:
                self.assertEqual(call.kwargs, {'expected_marker': dispatched[0], 'native_host_reaped': False})

    def test_wrong_cgroup_is_never_handed_to_the_app(self):
        pending = self.reserve()
        with self.staged_exec_peer(valid_cgroup=False) as (_, dispatched, drain):
            observed = []

            def observe(phase):
                drain.assert_not_called()
                observed.append(phase)

            with self.assertRaisesRegex(sessions.SessionError, 'Unexpected native Exec Server invocation'):
                with pending.exec_server(self.approve, observe_pre_spawn=observe):
                    self.fail('Unbound worker stream was exposed')
            self.assertEqual(observed, ['exec_peer_cgroup'])
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_accept_timeout_is_observed_before_failed_settlement(self):
        pending = self.reserve()
        observed = []
        with self.staged_exec_peer() as (checkout, dispatched, drain):
            def fail_settlement(*args, **kwargs):
                self.assertEqual(observed, ['exec_accept_timeout'])
                return {'settlement': 'unconfirmed'}

            drain.side_effect = fail_settlement
            with (patch.object(socket.socket, 'accept', side_effect=TimeoutError('private fixture detail')),
                  self.assertRaisesRegex(sessions.SessionError, 'cleanup was not confirmed')):
                with pending.exec_server(self.approve, observe_pre_spawn=observed.append):
                    self.fail('Timed-out accept returned a stream')
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)
            with suppress(ConnectionResetError):
                self.assertEqual(checkout.recv(1), b'')

    def test_accept_connection_error_is_distinct_from_timeout(self):
        pending = self.reserve()
        observed = []
        with self.staged_exec_peer() as (_, dispatched, drain):
            with (patch.object(socket.socket, 'accept', side_effect=ConnectionAbortedError('private fixture detail')),
                  self.assertRaises(ConnectionAbortedError)):
                with pending.exec_server(self.approve, observe_pre_spawn=observed.append):
                    self.fail('Failed accept returned a stream')
            self.assertEqual(observed, ['exec_accept'])
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_exact_read_only_stream_and_stop(self):
        self.cap['profile'] = 'read-only'
        self.read_only_grant()
        task, grant = self.prepare_standard()
        pending = sessions.PendingNativeStart(task, self.generation, deadline=time.monotonic() + 10,
                                              prepared_grant=grant)
        self.assignment = task
        with self.staged_exec_peer() as (checkout, dispatched, drain):
            with pending.exec_server(self.approve) as app:
                app.sendall(b'ordinary read test message')
                self.assertEqual(checkout.recv(65536), b'ordinary read test message')
                self.assertEqual(pending.stop()['settlement'], 'confirmed')
                self.assertEqual(checkout.recv(1), b'')
            self.assertEqual(len(dispatched), 1)
            for call in drain.call_args_list:
                self.assertEqual(call.args, (SID, RUN))
                self.assertEqual(call.kwargs, {'expected_marker': dispatched[0], 'native_host_reaped': False})

    def test_cap_revision_between_dispatch_and_stream_attachment_refuses_release(self):
        pending = self.reserve()
        observed = []
        with self.staged_exec_peer(cap_change=True) as (_, dispatched, drain):
            with self.assertRaisesRegex(sessions.SessionError, 'Unexpected native Exec Server invocation'):
                with pending.exec_server(self.approve, observe_pre_spawn=observed.append):
                    self.fail('A changed cap released the worker stream')
            self.assertEqual(observed, ['exec_validation'])
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_no_stream_after_stop_wins_against_pending_core_reply(self):
        pending = self.reserve()

        def late(generation, *, deadline):
            self.approve(generation, deadline=deadline)
            self.assertEqual(pending.stop()['settlement'], 'confirmed')
            return True

        with self.staged_exec_peer() as (_, dispatched, drain):
            with self.assertRaisesRegex(sessions.SessionError, 'no longer pending'):
                with pending.exec_server(late):
                    self.fail('A late reply exposed worker stdio after Stop')
            self.assertEqual(dispatched, [])
            drain.assert_not_called()
            self.assert_no_worker()

    def test_unconfirmed_cleanup_cannot_return_normally_on_context_exit(self):
        pending = self.reserve()
        observed = []
        with self.staged_exec_peer() as (checkout, dispatched, drain):
            drain.return_value = {'state': 'recovery_required'}
            with self.assertRaisesRegex(sessions.SessionError, 'cleanup was not confirmed'):
                with pending.exec_server(self.approve, observe_pre_spawn=observed.append):
                    pass
            self.assertEqual(observed, [])
            self.assertEqual(checkout.recv(1), b'')
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_host_spawn_holds_registry_and_uses_live_app_endpoint_once(self):
        pending = self.reserve()
        with self.staged_exec_peer():
            with pending.exec_server(self.approve) as app:
                def spawn():
                    with self.assertRaises(BlockingIOError), sessions.registry_lock(blocking=False):
                        self.fail('The launch callback reacquired the registry lock')
                    return 'fresh-runner'

                self.assertEqual(pending.launch_native_runner(app, spawn), 'fresh-runner')
                with sessions.registry_lock(blocking=False):
                    self.assertTrue(app.fileno() >= 0)
                with self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available'):
                    pending.launch_native_runner(app, spawn)

    def test_stop_after_stream_staging_prevents_actual_runner_spawn(self):
        pending = self.reserve()
        observed = []
        with self.staged_exec_peer():
            with pending.exec_server(self.approve) as app:
                self.assertEqual(pending.stop()['settlement'], 'confirmed')
                self.assertEqual(app.fileno(), -1)
                with self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available'):
                    pending.launch_native_runner(app, lambda: self.fail('Spawned a stopped Runner'),
                                                 observe_pre_spawn=observed.append)
        self.assertEqual(observed, ['launch_gate'])

    def test_pre_spawn_gate_failures_have_distinct_observations(self):
        pending = self.reserve()
        observed = []

        def spawn():
            self.fail('A denied launch reached spawn')

        with self.staged_exec_peer() as (_, dispatched, drain):
            with pending.exec_server(self.approve, observe_pre_spawn=observed.append) as app:
                with sessions.registry_lock(blocking=False), self.assertRaises(BlockingIOError):
                    pending.launch_native_runner(app, spawn, observe_pre_spawn=observed.append)
                self.assertEqual(observed, ['launch_registry_busy'])
                with (patch.object(pilot.time, 'monotonic', return_value=pending._deadline + 1),
                      self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
                    pending.launch_native_runner(app, spawn, observe_pre_spawn=observed.append)
                with patch.object(sessions, 'native_lease_socket', return_value=None):
                    with self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available'):
                        pending.launch_native_runner(app, spawn, observe_pre_spawn=observed.append)
                with (patch.object(sessions, 'save_native_host_state', side_effect=OSError('private fixture detail')),
                      self.assertRaises(OSError)):
                    pending.launch_native_runner(app, spawn, observe_pre_spawn=observed.append)
                self.assertEqual(observed, ['launch_registry_busy', 'launch_deadline', 'launch_gate', 'launch_checkpoint'])
                self.assertEqual(pending._native_state(), 'ready')
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_dedicated_relay_can_receive_the_descriptor_only_once(self):
        pending = self.reserve()
        with self.staged_exec_peer() as (checkout, _, _):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'fresh-runner')
                sender, receiver = (self.enterContext(peer) for peer in socket.socketpair())
                pending.send_native_app_descriptor(app, sender)
                with socket.socket(fileno=native.receive_app_descriptor(receiver)) as dedicated:
                    dedicated.sendall(b'exact relay')
                    self.assertEqual(checkout.recv(65536), b'exact relay')
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        pending.send_native_app_descriptor(app, sender)
                    self.assertEqual(pending.stop()['settlement'], 'confirmed')
                    self.assertEqual(checkout.recv(1), b'')
                    self.assertEqual(dedicated.recv(1), b'')

    def test_stop_after_app_spawn_prevents_relay_descriptor_delivery(self):
        pending = self.reserve()
        with self.staged_exec_peer():
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'fresh-runner')
                self.assertEqual(pending.stop()['settlement'], 'confirmed')
                sender, receiver = (self.enterContext(peer) for peer in socket.socketpair())
                with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                    pending.send_native_app_descriptor(app, sender)
                sender.close()
                with self.assertRaisesRegex(ValueError, 'descriptor'):
                    native.receive_app_descriptor(receiver)


    def stop_from_admin(self):
        def controller(argv, *, timeout):
            return sessions.main(argv[4:])

        with (patch.object(admin, 'require_admin_mode'),
              patch.object(pilot, 'protected_bytes', side_effect=lambda path, limit: path.read_bytes()),
              patch.object(sessions, 'run', side_effect=controller)):
            return admin.stop({'project_id': LOCAL, 'session_id': SID, 'run_id': self.assignment.run_id})

    @contextmanager
    def disposable_controller(self):
        original_journal = sessions.Journal.__init__

        def disposable_journal(journal, base=self.base, *, recover=True):
            original_journal(journal, base, recover=recover)

        with (patch.object(sessions.Journal, '__init__', disposable_journal),
              patch.object(sessions, 'wait_for_cleanup'),
              patch.object(sessions.DurableSession, 'identity', return_value=None),
              patch.object(sessions, 'require_tracked_resources')):
            record = self.base / ('session-' + SID)
            record.mkdir(exist_ok=True)
            (record / 'identity-s.json').touch()
            yield

    def test_admin_stop_before_host_claim_fences_delayed_runner(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                self.assertEqual(self.stop_from_admin()['settlement'], 'confirmed')
                with self.assertRaises(sessions.SessionError):
                    pending.launch_native_runner(app, lambda: self.fail('Started after admin Stop'))
        self.assertEqual(sessions.read_permit(self.permit), self.grant)

    def test_launch_wins_panel_stop_order_until_process_created(self):
        pending = self.reserve()
        spawning, stop_blocked = Event(), Event()
        registry_lock = sessions.registry_lock

        @contextmanager
        def observe_lock(*, blocking=True):
            try:
                with registry_lock(blocking=blocking):
                    yield
            except BlockingIOError:
                stop_blocked.set()
                raise

        def press_stop():
            self.assertTrue(spawning.wait(3))
            return self.stop_from_admin()

        def spawn():
            self.assertEqual(pending._native_state(), 'launching')
            spawning.set()
            self.assertTrue(stop_blocked.wait(3), 'panel Stop passed the registry lock before process creation')
            return native.spawn_runner([sys.executable, '-c', 'pass'], self.base, {}, {})

        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                with ThreadPoolExecutor(max_workers=1) as caller, patch.object(sessions, 'registry_lock', observe_lock):
                    reply = caller.submit(press_stop)
                    process = pending.launch_native_runner(app, spawn)
                    self.addCleanup(process.wait, 3)
                    self.assertEqual(reply.result(timeout=3)['settlement'], 'unconfirmed')
                self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                self.assertTrue(pending.native_stop_requested())
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                with sessions.registry_lock(blocking=False):
                    self.assertGreater(process.pid, 1)
                self.assertEqual(process.wait(timeout=3), 0)
                pending.fence()
                pending.native_host_drained()
                self.assertEqual(self.stop_from_admin()['settlement'], 'confirmed')

    def test_spawn_error_unlocks_registry_without_granting_stream_or_claiming_drain(self):
        pending = self.reserve()

        def spawn():
            return native.spawn_runner([str(self.base / 'missing-fixture-executable')], self.base, {}, {})

        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with self.assertRaisesRegex(sessions.SessionError, 'host drain is unconfirmed'):
                with pending.exec_server(self.approve) as app:
                    with self.assertRaises(FileNotFoundError):
                        pending.launch_native_runner(app, spawn)
                    with sessions.registry_lock(blocking=False):
                        self.assertEqual(pending._native_state(), 'launching')
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        pending.send_native_app_descriptor(app, None)
                    self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                    self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertEqual(sessions.read_permit(self.permit), self.grant)

    def test_admin_stop_waits_for_host_drain_and_fences_descriptor(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'synthetic Runner')
                refused = self.stop_from_admin()
                self.assertEqual((refused['settlement'], refused['reason']), ('unconfirmed', 'unavailable'))
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertTrue(pending.native_stop_requested())
                self.drain.assert_not_called()
                with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                    pending.send_native_app_descriptor(app, None)
                pending.fence()
                pending.native_host_drained()
                self.assertEqual(self.stop_from_admin()['settlement'], 'confirmed')
        self.assertEqual(sessions.read_permit(self.permit), self.grant)

    @contextmanager
    def fail_host_state_write(self):
        replace_private = sessions.replace_private

        def fail_before_replace(path, payload, **kwargs):
            if path.name == sessions.NATIVE_HOST_STATE:
                raise OSError('host state write failed before rename')
            return replace_private(path, payload, **kwargs)

        with patch.object(sessions, 'replace_private', side_effect=fail_before_replace):
            yield

    def test_admin_stop_write_failure_fences_pending_host_and_preserves_grant(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                with self.fail_host_state_write():
                    self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                self.assertEqual(pending._native_state(), 'ready')
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertIsNone(sessions.native_lease_socket(pending._native_marker))
                with self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available'):
                    pending.launch_native_runner(app, lambda: self.fail('Stopped run opened a host'))
                self.assertEqual(sessions.read_permit(self.permit), self.grant)
        with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
            self.reserve()
        self.assignment = replace(self.assignment, run_id=OTHER)
        with self.reserve().admit(self.approve) as (_, session):
            self.assertEqual(session.request(), self.grant['request'])

    def test_admin_stop_write_failure_fences_connected_host_stream(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'synthetic Runner')
                with self.fail_host_state_write():
                    self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                self.assertEqual(pending._native_state(), 'launching')
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertTrue(pending.native_stop_requested())
                sender, receiver = (self.enterContext(peer) for peer in socket.socketpair())
                with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                    pending.send_native_app_descriptor(app, sender)
                sender.close()
                with self.assertRaisesRegex(ValueError, 'descriptor'):
                    native.receive_app_descriptor(receiver)
                pending.fence()
                pending.native_host_drained()
        self.assertEqual(sessions.read_permit(self.permit), self.grant)

    def test_live_owner_retries_verified_host_drain_after_storage_recovers(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), patch.object(sessions, 'wait_for_cleanup'):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'synthetic Runner')
                self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                pending.fence()
                with self.fail_host_state_write():
                    with self.assertRaisesRegex(OSError, 'before rename'):
                        pending.native_host_drained()
                    self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertEqual(pending._native_state(), 'stopping')
                self.assertEqual(self.stop_from_admin()['settlement'], 'unconfirmed')
                self.assertEqual(pending.stop()['settlement'], 'confirmed')

    def test_revoke_waits_for_host_drain_with_grant_already_withdrawn(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), self.disposable_controller():
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda: 'synthetic Runner')
                with self.assertRaisesRegex(sessions.SessionError, 'host drain is unconfirmed'):
                    sessions.main(['grant', 'none', LOCAL, pilot.AGENT])
                self.assertIsNone(sessions.read_permit(self.permit))
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertTrue(pending.native_stop_requested())
                with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                    pending.send_native_app_descriptor(app, None)
                pending.fence()
                pending.native_host_drained()
                self.assertEqual(sessions.main(['grant', 'none', LOCAL, pilot.AGENT])['state'], 'revoked')
        self.assertEqual(pilot.read_settlement(RUN, SID)['outcome'], 'revoked')

    def test_grant_withdrawn_while_core_reply_is_pending_refuses_late_start(self):
        pending = self.reserve()

        def delayed(generation, *, deadline):
            self.approve(generation, deadline=deadline)
            self.assertEqual(sessions.main(['grant', 'none', LOCAL, pilot.AGENT])['state'], 'revoked')
            return True

        with self.disposable_controller(), patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaises(sessions.ERRORS), pending.exec_server(delayed):
                self.fail('A reply in flight started after grant withdrawal')
            dispatch.assert_not_called()
        self.assertIsNone(sessions.read_permit(self.permit))

    def test_failed_host_fence_write_leaves_revoked_grant_unusable(self):
        pending = self.reserve()
        with self.staged_exec_peer(mock_stop=False), self.disposable_controller():
            with pending.exec_server(self.approve) as app:
                with patch.object(sessions, 'save_native_host_state', side_effect=OSError('fixture write failed')):
                    with self.assertRaisesRegex(sessions.SessionError, 'host drain is unconfirmed'):
                        sessions.main(['grant', 'none', LOCAL, pilot.AGENT])
                self.assertIsNone(pilot.read_settlement(RUN, SID))
                self.assertIsNone(sessions.read_permit(self.permit))
                with self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available'):
                    pending.launch_native_runner(app, lambda: self.fail('Revoked grant allowed host launch'))
        self.assertEqual(pilot.read_settlement(RUN, SID)['outcome'], 'revoked')
