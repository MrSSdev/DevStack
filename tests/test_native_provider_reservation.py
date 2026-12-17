from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import replace
import errno
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from test_paperclip_pc01 import AGENT, COMPANY, ISSUE, LOCAL, OTHER, POLICY, PROJECT, RUN, SID, GENERATION
from test_paperclip_pc01 import authorized, use_disposable_registry
from test_paperclip_native_owner import synthetic_auth
import paperclip_admin as admin
import paperclip_maintenance as maintenance
import paperclip_native_exec as native
import paperclip_native_owner as owner
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions


def fixture_lease_deadline(seconds=120):
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME) + seconds * 10**9


read_cap = caps.read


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
        self.dispatch_impl = sessions.dispatch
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
                                                     str(uuid4()), RUN, ISSUE, AGENT, PROJECT)
        self.generation = str(uuid4())

    @staticmethod
    def open_private(path, maximum):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        if os.fstat(fd).st_size > maximum:
            os.close(fd)
            raise ValueError('Unexpected test file size')
        return fd

    def reserve(self, *, lease_deadline_ns=None, runtime_limit_ms=None):
        return sessions.PendingNativeStart(
            self.assignment, self.generation, deadline=time.monotonic() + 10,
            lease_deadline_ns=fixture_lease_deadline() if lease_deadline_ns is None else lease_deadline_ns,
            runtime_limit_ms=runtime_limit_ms)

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

    def enroll_environment(self):
        policy = dict(POLICY, native_environment_id=self.assignment.environment_id)
        del policy['agent_id']
        self.enterContext(patch.object(pilot, 'load_policy', return_value=policy))
        # Switching principal never transfers an existing pilot grant.
        with self.assertRaisesRegex(sessions.SessionError, 'cap does not allow'):
            self.reserve()
        self.approval = caps.project_binding(LOCAL, policy)
        self.cap['binding'] = self.grant['paperclip_binding'] = self.approval
        sessions.Journal(self.base).save(SID, self.grant)
        sessions.publish_permit(self.grant)
        return policy

    def test_org_grant_binds_environment_and_project_not_agents_or_planning_mode(self):
        self.enroll_environment()
        before = self.permit.read_bytes()
        for planning in (False, True, False, True):
            self.assignment = replace(self.assignment, agent_id=str(uuid4()), task_id=str(uuid4()),
                                      lease_id=str(uuid4()), run_id=str(uuid4()), issue_id=str(uuid4()))
            target, request = self.standard_allocation()
            target.prepare(*request, planning)
            self.assertEqual(target.prepared[0].profile, 'developer')
            self.assertIs(target.prepared[-1], planning)
            guard = ('devstack-paperclip-native@fixture.service', uuid4().hex)
            self.drain.reset_mock()
            self.generation = str(uuid4())
            with patch('paperclip_native_lifetime.verify_lifetime_owner'):
                pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                                      lease_deadline_ns=None, lifetime_owner=guard)
            with (self.staged_exec_peer(mock_stop=False) as (_, dispatched, _),
                  patch.object(sessions, 'wait_for_cleanup'),
                  pending.exec_server(self.approve, checkpoint_dispatch=Mock())):
                marker, = dispatched
                self.assertEqual((marker['native_agent_id'], marker['native_lease_id'], marker['run_id']),
                                 (self.assignment.agent_id, self.assignment.lease_id, self.assignment.run_id))
                self.assertNotIn('native_chat', marker)
            self.assertEqual(pilot.read_settlement(self.assignment.run_id, SID)['settlement'], 'confirmed')
            self.assertEqual(self.permit.read_bytes(), before)
        for key in ('company_id', 'environment_id', 'project_id'):
            with self.subTest(key=key), self.assertRaisesRegex(sessions.SessionError, 'outside'):
                sessions.PendingNativeStart.project_grant(replace(self.assignment, **{key: str(uuid4())}))
        self.assertFalse((self.base / ('session-' + SID) / 'paperclip-pc01.json').exists())

    def test_fresh_attempt_authenticates_the_lease_and_settles_without_consuming_the_project_grant(self):
        self.enroll_environment()
        before = self.permit.read_bytes()
        target, args = self.standard_allocation()
        fresh = dict(attemptId=str(uuid4()), sourceRunId=str(uuid4()), previousWorkspaceId=str(uuid4()),
                     recoverySnapshots=[])
        with self.assertRaises(ValueError):
            target.prepare(*args, False, fresh=dict(fresh, recoverySnapshots=[{}]))
        paths = target.prepare(*args, False, fresh=fresh)
        self.assertIn(hashlib.sha256(paths['workspaceKey'].encode()).hexdigest(), paths['configurationId'])
        self.assertEqual(json.loads(paths['workspaceKey']),
                         [fresh[k] for k in ('attemptId', 'sourceRunId', 'previousWorkspaceId')])
        self.assignment = target.prepared[0]
        with self.assertRaises(ValueError):
            target.prepare(*args, False, fresh=dict(fresh, attemptId=str(uuid4())))
        with patch('paperclip_native_lifetime.verify_lifetime_owner'):
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                lease_deadline_ns=None, lifetime_owner=('devstack-paperclip-native@fixture.service', uuid4().hex))
        with (self.staged_exec_peer(mock_stop=False) as (_, dispatched, _),
              patch.object(sessions, 'wait_for_cleanup'),
              pending.exec_server(self.approve, checkpoint_dispatch=Mock())):
            marker, = dispatched
            self.assertEqual(marker['native_fresh'], self.assignment.fresh_scope())
            self.assertEqual(marker['native_agent_id'], self.assignment.agent_id)
            self.assertLess(len(sessions.encoded(marker)), 1024)
        self.assertEqual(pilot.read_settlement(self.assignment.run_id, SID)['settlement'], 'confirmed')
        self.assertEqual(self.permit.read_bytes(), before)

    def test_other_enrolled_company_cannot_claim_a_sibling_or_reuse_a_grant(self):
        policy = self.enroll_environment()
        second = str(uuid4())
        policy['projects'] = {PROJECT: LOCAL, OTHER: 'e' * 32}
        policy['project_companies'] = {PROJECT: COMPANY, OTHER: second}
        policy['project_revisions'] = dict.fromkeys(policy['projects'], list(policy['config_stamp']))
        grant = sessions.PendingNativeStart.project_grant
        grant(self.assignment, preparing=True)
        other = replace(self.assignment, company_id=second, agent_id=str(uuid4()))
        for task in (other, replace(self.assignment, project_id=OTHER)):
            for preparing in (True, False):
                with self.assertRaisesRegex(sessions.SessionError, 'outside'):
                    grant(task, preparing=preparing)
        policy['project_companies'][PROJECT] = second
        with self.assertRaisesRegex(sessions.SessionError, 'outside'):
            grant(self.assignment)
        with self.assertRaisesRegex(sessions.SessionError, 'cap does not allow'):
            grant(other, preparing=True)
        self.assert_no_worker()

    def test_secondary_organization_is_rechecked_after_waiting_for_mapping_change(self):
        policy = self.enroll_environment()
        second = str(uuid4())
        scope = dict(companyId=second, environmentId=self.assignment.environment_id, agentId=AGENT)
        mixed = dict(policy, project_companies={PROJECT: second})
        with (patch.object(owner, 'load_policy', side_effect=[mixed, policy]),
              self.assertRaisesRegex(ValueError, 'organization changed'), owner.enrollment_lock(scope, {})):
            self.fail('Removed organization admitted')

    def test_secondary_organization_requires_a_readable_current_mapping(self):
        policy = self.enroll_environment()
        second = str(uuid4())
        scope = dict(companyId=second, environmentId=self.assignment.environment_id, agentId=AGENT)
        mixed = dict(policy, project_companies={PROJECT: second})
        before = self.permit.read_bytes()
        with (patch.object(owner, 'load_policy', side_effect=[mixed, OSError(errno.EIO, 'fixture')]),
              self.assertRaises(OSError) as failure, owner.enrollment_lock(scope, {})):
            self.fail('Unreadable organization mapping admitted')
        self.assertEqual(failure.exception.errno, errno.EIO)
        self.assertEqual(self.permit.read_bytes(), before)
        self.assert_no_worker()

    def test_secondary_organization_exact_grant_and_stop(self):
        policy = self.enroll_environment()
        second = str(uuid4())
        policy['projects'] = {PROJECT: LOCAL, OTHER: 'e' * 32}
        policy['project_companies'] = {PROJECT: second, OTHER: COMPANY}
        policy['project_revisions'] = dict.fromkeys(policy['projects'], list(policy['config_stamp']))
        self.assignment = replace(self.assignment, company_id=second, agent_id=str(uuid4()))
        self.approval = caps.project_binding(LOCAL, policy)
        self.cap['binding'] = self.grant['paperclip_binding'] = self.approval
        sessions.Journal(self.base).save(SID, self.grant)
        sessions.publish_permit(self.grant)
        task, prepared = self.prepare_standard()
        pending = sessions.PendingNativeStart(task, self.generation, deadline=time.monotonic() + 10,
                                              prepared_grant=prepared, lease_deadline_ns=fixture_lease_deadline(),
                                              lifetime_owner=('devstack-paperclip-native@fixture.service', uuid4().hex))
        with (self.staged_exec_peer(mock_stop=False) as (_, dispatched, _),
              patch.object(sessions, 'wait_for_cleanup'),
              pending.exec_server(self.approve, checkpoint_dispatch=Mock())):
            marker, = dispatched
            self.assertEqual(marker['native_agent_id'], task.agent_id)
        receipt = pilot.read_settlement(task.run_id, SID)
        self.assertEqual((receipt['settlement'], receipt['project_id']), ('confirmed', LOCAL))
        with self.assertRaisesRegex(sessions.SessionError, 'outside'):
            sessions.PendingNativeStart.project_grant(replace(task, company_id=COMPANY))

    def test_chat_uses_empty_workspace_without_project_tools_or_services(self):
        import project_registered_executor as executor
        self.assignment = replace(self.assignment, project_id=None)
        with self.assertRaisesRegex(sessions.SessionError, 'outside'):
            self.reserve()
        policy = self.enroll_environment()
        before = self.permit.read_bytes()
        policy['projects'] = {}
        # Use the real empty-workspace binding, journal, permit and socket.
        # Only the OS identity and service manager are synthetic.
        self.enterContext(patch.object(caps, 'read', side_effect=read_cap))
        self.enterContext(patch.object(sessions, 'require_backend'))
        self.enterContext(patch.object(sessions, 'audit_reservations'))
        self.enterContext(patch.object(sessions, 'credentials_in_use', return_value=False))
        self.enterContext(patch.object(executor, 'runtime_invocation', return_value='1' * 32))
        self.enterContext(patch.object(sessions, 'verified_binding', side_effect=executor.verified_binding))
        def provision(path, sid, *, number):
            return dict(uid=number, gid=number, account=sessions.account_name('s', sid))
        allocate = self.enterContext(patch.object(sessions, 'provision_registered_session', side_effect=provision))
        self.enterContext(patch.object(executor, 'verify_binding', side_effect=lambda path, slot:
                                      provision(path, path.name[8:], number=sessions.AGENT_FIRST)))
        self.enterContext(patch.object(sessions, 'current_registration', side_effect=AssertionError('project lookup')))
        self.enterContext(patch.object(executor, 'checkout_binding', side_effect=AssertionError('project access')))
        self.enterContext(patch.object(caps, 'native_tool_skills', side_effect=AssertionError('project tools')))
        target, request = self.standard_allocation()
        with patch.object(maintenance, 'read', return_value=dict(maintenance.INITIAL, mode='off')):
            with self.assertRaises(pilot.Refused):
                target.prepare(*request, False)
        allocate.assert_not_called()
        for mappings in ({}, {PROJECT: LOCAL}, {PROJECT: LOCAL, OTHER: 'e' * 32}):
            policy['projects'] = mappings
            if OTHER in mappings:
                policy['project_companies'] = {PROJECT: COMPANY, OTHER: str(uuid4())}
                policy['project_revisions'] = dict.fromkeys(mappings, list(policy['config_stamp']))
                self.assignment = replace(self.assignment, company_id=policy['project_companies'][OTHER])
            self.assignment = replace(self.assignment, agent_id=str(uuid4()), run_id=str(uuid4()),
                                      lease_id=str(uuid4()), task_id=str(uuid4()))
            target, request = self.standard_allocation()
            launch = target.prepare(*request, False)
            self.assertEqual(launch['toolSkills'], [])
            self.assertTrue(launch['configurationId'].endswith(':protected-read-only'))
            self.assignment = target.prepared[0]
            self.assertTrue(self.assignment.read_only)
            self.drain.reset_mock()
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                                  prepared_grant=target.prepared[4], lease_deadline_ns=None,
                                                  lifetime_owner=target._lifetime_owner)
            sid = target.prepared[4][0]
            self.assertNotEqual(sid, SID)
            with (self.staged_exec_peer(mock_stop=False) as (_, dispatched, _),
                  patch.object(sessions, 'wait_for_cleanup'),
                  pending.exec_server(self.approve, checkpoint_dispatch=Mock())):
                marker, = dispatched
                self.assertIs(marker['native_chat'], True)
                self.assertEqual(marker['native_agent_id'], self.assignment.agent_id)
                session = sessions.lookup(sessions.Journal(self.base), sid)
                binding = session.entry['binding']
                self.assertEqual(set(binding), {'request', 'executor', 'controller', 'boot'})
                self.assertIsNone(session.request()['project_id'])
                def prepare(resources, fd, mapping, invocation, **options):
                    self.assertEqual(os.listdir(fd), [])
                    self.assertEqual(options, {'readonly': True})
                    self.assertEqual(invocation, marker)
                    self.assertEqual(mapping.runtime_uid, sessions.AGENT_FIRST)
                with (patch.object(native, 'prepare_checkout', side_effect=prepare) as prepared,
                      tempfile.TemporaryDirectory() as work):
                    executor.launch_checkout(session, Path(work), binding, 0, paperclip=marker, resources=object())
                    prepared.assert_called_once()
                    with self.assertRaises(ValueError):
                        executor.launch_checkout(session, Path(work), binding, 0, paperclip=None, resources=object())
                for key in ('services', 'path', 'database_owner'):
                    with self.assertRaises(sessions.SessionError):
                        sessions.validate_record(sid, dict(session.entry, binding={**binding, key: []}))
            receipt = pilot.read_settlement(self.assignment.run_id, sid)
            self.assertIsNone(receipt['project_id'])
            self.assertEqual(receipt['settlement'], 'confirmed')
            self.assertEqual(self.permit.read_bytes(), before)
            with self.assertRaises(pilot.Refused):
                self.reserve()
        allocate.assert_called_once()
        for key in ('company_id', 'environment_id'):
            with self.assertRaisesRegex(sessions.SessionError, 'outside'):
                sessions.PendingNativeStart.project_grant(replace(self.assignment, **{key: str(uuid4())}))
        policy['config_stamp'] = (1, 2, 3, 5, 6)
        with self.assertRaises(sessions.SessionError):
            sessions.PendingNativeStart.project_grant(self.assignment)

    def test_native_task_refuses_without_current_exact_project_scope(self):
        for task in (replace(self.assignment, project_id=OTHER),
                     replace(self.assignment, company_id=OTHER),
                     replace(self.assignment, agent_id=OTHER)):
            with self.subTest(task=task), self.assertRaisesRegex(sessions.SessionError, 'outside the approved mapping'):
                sessions.PendingNativeStart.project_grant(task)
        # Remapping the same local checkout does not transfer an existing cap
        # or permit to the newly mapped Paperclip project.
        moved = {**POLICY, 'projects': {OTHER: LOCAL}}
        with patch.object(pilot, 'load_policy', return_value=moved):
            with self.assertRaisesRegex(sessions.SessionError, 'outside the approved mapping'):
                self.reserve()
            with self.assertRaisesRegex(sessions.SessionError, 'cap does not allow'):
                sessions.PendingNativeStart.project_grant(replace(self.assignment, project_id=OTHER))
        self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    def test_admission_after_1025_settlements_preserves_pending_and_historical_claims(self):
        ending = sessions.result(self.grant)
        history = [str(uuid4()) for _ in range(1025)]
        with sessions.registry_lock():
            pilot.claim_run(OTHER)
            pilot.prepare_settlement(OTHER, ending, 'stopped')
            pilot.claim_run(ISSUE, subscription=True)
            for run in history:
                pilot.claim_run(run)
                pilot.prepare_settlement(run, ending, 'stopped')
                self.assertEqual(pilot.record_settlement(run, ending)['settlement'], 'confirmed')
        list_directory = Path.iterdir

        def no_history_scan(directory):
            self.assertNotEqual(directory, pilot.ledger_path(RUN).parent)
            return list_directory(directory)

        with patch.object(Path, 'iterdir', no_history_scan):
            with self.reserve().admit(self.approve) as (_, session):
                self.assertEqual(session.session_id, SID)
        self.assertEqual(sessions.Journal(self.base).record_for(SID), self.grant)
        for run in (history[0], history[-1]):
            self.assertEqual(pilot.read_settlement(run, SID)['run_id'], run)
        self.assertEqual(pilot.settlement_entry(OTHER, SID)['settlement'], 'prepared')
        for run in (OTHER, RUN, history[0], history[-1]):
            with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                pilot.claim_run(run)
        with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
            pilot.claim_run(ISSUE, subscription=True)

    def test_unavailable_claim_storage_refuses_before_launch(self):
        with patch.object(sessions, 'private_directory', side_effect=ValueError('private')):
            with self.assertRaises(pilot.LedgerUnavailable):
                pilot.claim_run(RUN)
        self.assertFalse(pilot.ledger_path(RUN).exists())
        for code, error in ((errno.EDQUOT, pilot.LedgerFull), (errno.EIO, pilot.LedgerUnavailable)):
            with self.subTest(code=code), patch.object(os, 'statvfs', side_effect=OSError(code, 'private')):
                with self.assertRaises(error) as denied:
                    self.reserve()
                self.assertIs(type(denied.exception), error)
                self.assertNotIn('private', str(denied.exception))
                self.assertFalse(pilot.ledger_path(RUN).exists())
                self.assert_no_worker()

    def test_storage_exhaustion_after_claim_prevents_launch_and_preserves_fence(self):
        with patch.object(sessions, 'sync_directory', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaisesRegex(pilot.LedgerFull, 'ledger capacity'):
                self.reserve()
        with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
            self.reserve()
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assert_no_worker()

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
                                        lease_deadline_ns=fixture_lease_deadline(), prepared_grant=prepared)
        self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    def standard_allocation(self):
        target = object.__new__(owner.Allocation)
        target.stopped, target.reservation, target.prepared = Event(), None, None
        target.expiry = int(time.time() * 1000) + 10_000
        target.lease_deadline_ns = fixture_lease_deadline(10)
        target._lifetime_owner = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        self.enterContext(patch('paperclip_native_lifetime.verify_lifetime_owner'))
        task = self.assignment
        target.scope = dict(companyId=task.company_id, environmentId=task.environment_id,
                            issueId=task.issue_id, agentId=task.agent_id, runId=task.run_id)
        target.id = task.task_id
        target.host = SimpleNamespace(home='/fixture/home', codex_home='/fixture/codex', state='/fixture/state')
        identity = {key: str(uuid4()) for key in owner.IDENTITY}
        identity.update(environmentLeaseId=task.lease_id, runId=task.run_id)
        target.settings = {'version': 'fixture-runner', 'digest': 'fixture-digest'}
        return target, (task.project_id, identity, 'fixture-account')

    def prepare_standard(self):
        target, request = self.standard_allocation()
        launch = target.prepare(*request, False)
        task = self.assignment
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

    def test_native_mariadb_requires_fresh_matching_permit_and_same_consent_until_dispatch(self):
        self.cap['services'] = ['mariadb']
        with self.assertRaisesRegex(sessions.SessionError, 'grant is unavailable'):
            self.prepare_standard()
        entry = json.loads(json.dumps(self.grant))
        entry['binding']['services'] = ['mariadb']
        with self.assertRaises(sessions.SessionError):
            sessions.validate_record(SID, entry)
        entry['binding']['database_owner'] = '8' * 32
        sessions.Journal(self.base).save(SID, entry)
        self.permit.unlink()
        sessions.publish_permit(entry)
        self.assertEqual(self.prepare_standard()[0].profile, 'developer')
        self.assertEqual(sessions.worker_service(entry, 'native-exec'), 'mariadb')
        self.cap['services'] = []
        with self.assertRaisesRegex(sessions.SessionError, 'grant is unavailable'):
            self.prepare_standard()
        self.enqueue.assert_not_called()

    def test_prepare_selects_only_managed_tools_for_the_current_grant(self):
        manifest = Path(__file__).resolve().parents[1] / 'extensions/devstack-tools/manifest.json'
        info = json.loads(manifest.read_text())
        info['build'] = 'a' * 64
        for item in info['instructions']:
            item['text'] = (manifest.parent / 'skills' / item['id'] / 'SKILL.md').read_text()
        for tool in info['tools']:
            tool['installed'] = True

        def prepare():
            target, args = self.standard_allocation()
            return target.prepare(*args, False)['toolSkills']

        with (patch.object(caps, '_tool_publication', side_effect=lambda: nullcontext(('release', 9, info))) as load,
              patch.object(caps, 'require_companions') as companions):
            self.assertEqual(prepare(), [])
            load.assert_not_called()
            for services, expected in ((['browser'], ['devstack-playwright']),
                                       (['private_mail'], ['devstack-mail']),
                                       (['browser', 'private_mail'], ['devstack-playwright', 'devstack-mail'])):
                self.grant['binding']['services'] = self.cap['services'] = services
                sessions.Journal(self.base).save(SID, self.grant)
                self.permit.unlink()
                sessions.publish_permit(self.grant)
                self.assertEqual(prepare(), expected)
                companions.assert_called_with('release', services)
            target, args = self.standard_allocation()
            target.prepare(*args, False)
            publication = target._instruction_release
            with caps.prepared_tools(publication):
                self.assertIsNotNone(publication)
            for record, key in ((info, 'version'), (info, 'build'), (info['instructions'][0], 'text')):
                before = record[key]
                record[key] += 'changed'
                with self.assertRaisesRegex(ValueError, 'preparation changed'):
                    target.prepare(*args, False)
                with self.assertRaisesRegex(ValueError, 'publication changed'), caps.prepared_tools(publication):
                    self.fail('Changed publication reached launch')
                record[key] = before
            # The next preparation selects against the current publication.
            info['instructions'] = [item for item in info['instructions'] if item['id'] == 'devstack-mail']
            self.assertEqual(prepare(), ['devstack-mail'])
            companions.side_effect = ValueError('unavailable')
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                prepare()
            self.cap.update(profile='read-only', services=[])
            self.read_only_grant()
            self.assertEqual(prepare(), [])
        self.assert_no_worker()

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
                                                      lease_deadline_ns=fixture_lease_deadline(), prepared_grant=grant)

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

            def dispatch(journal, sid, project, generation, agent, profile, **options):
                session = sessions.lookup(journal, sid)
                self.assertEqual(profile, self.assignment.profile)
                session.record.mkdir(exist_ok=True)
                return self.dispatch_impl(journal, sid, project, generation, agent, profile, **options)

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

            def observe(session, *, timeout=5):
                invocation = session.entry['invocation']
                return ('active', invocation) if invocation and not self.drain.called else ('absent', None)

            confirmed = {'run_id': RUN, 'settlement': 'confirmed'}
            stop_fixture = patch.object(sessions, 'stop_paperclip_run', return_value=confirmed) if mock_stop else nullcontext()
            with (patch.object(sessions.DurableSession, 'observe', observe),
                  patch.object(sessions.DurableSession, 'enqueue', start_unit),
                  patch.object(native, 'peer_cgroup') as cgroup,
                  patch.object(sessions, 'dispatch', side_effect=dispatch),
                  patch.object(sessions, 'enqueue', side_effect=self.enqueue_impl),
                  stop_fixture as drain):
                yield checkout, dispatched, drain

    def test_managed_dispatch_binds_task_and_lease_before_executor_start(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        with patch('paperclip_native_lifetime.verify_lifetime_owner'):
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                                  lease_deadline_ns=None, lifetime_owner=guard)
        checkpoint = Mock()
        with (self.staged_exec_peer(mock_stop=False) as (_, dispatched, _),
              patch.object(sessions, 'wait_for_cleanup'),
              pending.exec_server(self.approve, checkpoint_dispatch=checkpoint)):
            checkpoint.assert_called_once_with(dict(session_id=SID, project_id=LOCAL, generation=GENERATION,
                                                    profile='developer'))
            # staged_exec_peer reads the published marker when enqueue starts.
            marker, = dispatched
            self.assertEqual((marker['native_task_id'], marker['native_lease_id'], marker['run_id'],
                              marker['native_owner_unit'], marker['native_owner_invocation']),
                             (self.assignment.task_id, self.assignment.lease_id, RUN, *guard))

    def test_only_guarded_uncapped_marker_can_pass_weeks_without_a_job_deadline(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        with (patch('paperclip_native_lifetime.verify_lifetime_owner') as verify,
              patch.object(sessions.socket, 'socket') as listener,
              patch.object(sessions.time, 'clock_gettime_ns', return_value=2_000_000_000) as clock,
              patch.object(sessions, 'dispatch', return_value={'state': 'failed'}) as dispatch):
            pending = sessions.PendingNativeStart(
                self.assignment, self.generation, deadline=time.monotonic() + 10,
                lease_deadline_ns=None, lifetime_owner=guard)
            with self.assertRaisesRegex(sessions.SessionError, 'launch was not confirmed'):
                with pending.exec_server(self.approve):
                    self.fail('Unconfirmed dispatch returned a stream')
            verify.assert_called_once_with(*guard)
            dispatch.assert_called_once()
            marker = dispatch.call_args.kwargs['paperclip']
            self.assertIsNone(marker['deadline'])
            self.assertEqual((marker['native_owner_unit'], marker['native_owner_invocation']), guard)
            clock.return_value += 21 * 86400 * 10**9
            self.assertFalse(pilot.worker_expired(marker))
            self.assertEqual(pilot.worker_runtime_ms(marker), 0)
            for incorrect in ({**marker, 'native_owner_unit': None}, {**marker, 'mode': 'probe'}):
                with self.assertRaisesRegex(pilot.Refused, 'deadline missing'):
                    pilot.worker_runtime_ms(incorrect)
            listener.return_value.__enter__.return_value.accept.assert_not_called()

    def test_uncapped_reservation_stays_bound_to_start_deadline(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        with self.assertRaisesRegex(sessions.SessionError, 'Invalid native Runner reservation'):
            sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                        lease_deadline_ns=None)
        with (patch('paperclip_native_lifetime.verify_lifetime_owner'),
              patch.object(sessions.time, 'monotonic', return_value=500) as clock):
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=510,
                                                  lease_deadline_ns=None, lifetime_owner=guard)

            def late(_generation, *, deadline):
                clock.return_value = deadline
                return True

            with self.assertRaisesRegex(pilot.Refused, 'deadline expired'), pending.admit(late):
                self.fail('Expired initial authorization was reused')
        self.assert_no_worker()

    def test_lost_owner_is_a_durable_recovery_fence_not_a_success_receipt(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        marker = {'mode': native.MODE, 'run_id': RUN, 'deadline': None, 'native_host_fence': True,
                  'native_owner_unit': guard[0], 'native_owner_invocation': guard[1],
                  'paperclip_binding': self.approval, 'cap_revision': self.cap['revision']}
        journal = sessions.Journal(self.base)
        session = sessions.lookup(journal, SID)
        session.record.mkdir(exist_ok=True)
        sessions.replace_private(session.record / 'paperclip-pc01.json', sessions.encoded(marker))
        sessions.save_native_host_state(session.record, marker, 'launching')
        with patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=False):
            self.assertIsNone(sessions.reconcile_lost_native_owner(journal, session, marker))
        self.assertEqual(sessions.native_host_state(session.record, marker), 'launching')
        with patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True) as verify:
            result = sessions.reconcile_lost_native_owner(journal, session, marker)
            verify.assert_called_once_with(*guard)
        self.assertEqual(result['state'], 'recovery_required')
        self.assertEqual(sessions.native_host_state(session.record, marker), 'owner-lost')
        self.assertFalse(self.permit.exists())
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertEqual(sessions.paperclip_run(session), marker)

    def test_refresh_reconciles_exact_owner_loss_after_a_concurrent_revoke(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        marker = {'mode': native.MODE, 'run_id': RUN, 'deadline': None, 'native_host_fence': True,
                  'native_owner_unit': guard[0], 'native_owner_invocation': guard[1],
                  'paperclip_binding': self.approval, 'cap_revision': self.cap['revision']}
        journal = sessions.Journal(self.base)
        session = sessions.lookup(journal, SID)
        session.record.mkdir(exist_ok=True)
        pilot.claim_run(RUN)
        sessions.replace_private(session.record / 'paperclip-pc01.json', sessions.encoded(marker))
        sessions.save_native_host_state(session.record, marker, 'launching')
        # Real refresh takes its ordinary revoke path and cannot receive the
        # native drain callback while the exact owner is no longer available.
        self.cap['profile'] = 'none'
        with patch.object(sessions, 'permitted', return_value=False):
            with self.assertRaisesRegex(sessions.SessionError, 'host drain is unconfirmed'):
                sessions.refresh(journal, session)
        self.assertEqual(session.entry['state'], 'stopping')
        self.assertEqual(session.entry['stop_reason'], 'revoked')
        self.assertEqual(sessions.native_host_state(session.record, marker), 'stopping')

        with patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True) as verify:
            with patch.object(sessions.DurableSession, 'observe', return_value=('active', 'a' * 32)):
                with self.assertRaisesRegex(sessions.SessionError, 'host drain is unconfirmed'):
                    sessions.refresh(journal, session)
            verify.assert_not_called()
            recovered = sessions.refresh(journal, session)  # exact executor now absent
            verify.assert_called_once_with(*guard)
        self.assertEqual(recovered['state'], 'recovery_required')
        self.assertEqual(session.entry['stop_reason'], 'revoked')
        self.assertEqual(sessions.native_host_state(session.record, marker), 'owner-lost')
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertFalse(self.permit.exists())

    def test_expired_finite_native_run_reconciles_exact_owner_loss_before_settlement(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        marker = {'mode': native.MODE, 'run_id': RUN, 'deadline': fixture_lease_deadline(-1),
                  'native_host_fence': True, 'native_owner_unit': guard[0], 'native_owner_invocation': guard[1],
                  'paperclip_binding': self.approval, 'cap_revision': self.cap['revision']}
        journal = sessions.Journal(self.base)
        journal.save(SID, {**self.grant, 'state': 'running', 'invocation': 'e' * 32})
        session = sessions.lookup(journal, SID)
        session.record.mkdir(exist_ok=True)
        pilot.claim_run(RUN)
        sessions.replace_private(session.record / 'paperclip-pc01.json', sessions.encoded(marker))
        sessions.save_native_host_state(session.record, marker, 'launching')
        self.assertTrue(pilot.worker_expired(marker))

        with (patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True) as owner_dead,
              patch.object(sessions, 'permitted', return_value=True),
              patch.object(sessions, 'settle_paperclip') as settle):
            for ambiguous in (('active', 'e' * 32), sessions.SessionError('Foreign or ambiguous executor unit')):
                with self.subTest(executor=ambiguous), patch.object(sessions.DurableSession, 'observe') as observe:
                    if isinstance(ambiguous, Exception):
                        observe.side_effect = ambiguous
                    else:
                        observe.return_value = ambiguous
                    sessions.refresh(journal, session)
                    owner_dead.assert_not_called()
                    self.assertEqual(settle.call_args.kwargs['outcome'], 'timed-out')
                    self.assertEqual(sessions.native_host_state(session.record, marker), 'launching')
                    settle.reset_mock()
            owner_dead.return_value = False
            sessions.refresh(journal, session)
            owner_dead.assert_called_once_with(*guard)
            self.assertEqual(settle.call_args.kwargs['outcome'], 'timed-out')
            self.assertEqual(sessions.native_host_state(session.record, marker), 'launching')
            owner_dead.reset_mock()
            owner_dead.return_value = True
            settle.reset_mock()
            # The disposable observer now reports the exact executor absent.
            result = sessions.refresh(journal, session)
            owner_dead.assert_called_once_with(*guard)
            settle.assert_not_called()
        self.assertEqual(result['state'], 'recovery_required')
        self.assertEqual(sessions.native_host_state(session.record, marker), 'owner-lost')
        self.assertEqual(sessions.paperclip_run(session), marker)
        self.assertFalse(self.permit.exists())
        self.assertIsNone(pilot.read_settlement(RUN, SID))

    def test_expired_native_marker_written_by_enqueue_while_grant_is_still_authorized(self):
        class OwnerLost(BaseException):
            pass

        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        deadline = fixture_lease_deadline()
        replace_private = sessions.replace_private
        record = self.base / ('session-' + SID)
        record.mkdir(exist_ok=True)
        lost = False
        checkpoints = []

        def capture_dispatch(binding):
            self.assertFalse((record / 'paperclip-pc01.json').exists())
            checkpoints.append(binding)

        def lose_after_marker(path, *args, **kwargs):
            nonlocal lost
            replace_private(path, *args, **kwargs)
            if path.name == 'paperclip-pc01.json':
                # The actual enqueue path writes this marker before it binds
                # its socket or moves the grant to starting. Lose the owner
                # here, including its finally block, without starting a unit.
                lost = True
                raise OwnerLost

        with patch('paperclip_native_lifetime.verify_lifetime_owner'):
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                                  lease_deadline_ns=deadline, lifetime_owner=guard)
        with (patch.object(sessions, 'enqueue', side_effect=self.enqueue_impl),
              patch.object(sessions, 'replace_private', side_effect=lose_after_marker),
              patch.object(pending, 'stop', side_effect=OwnerLost),
              patch.object(sessions.DurableSession, 'enqueue') as worker):
            with self.assertRaises(OwnerLost), pending.exec_server(self.approve, checkpoint_dispatch=capture_dispatch):
                self.fail('Exec Server was contacted during pre-enqueue owner loss')
            worker.assert_not_called()
        self.assertTrue(lost)

        journal = sessions.Journal(self.base)
        session = sessions.lookup(journal, SID)
        marker = sessions.paperclip_run(session)
        self.assertEqual(session.entry['state'], 'authorized')
        self.assertEqual(session.request(), self.grant['request'])
        self.assertEqual(checkpoints, [{key: session.request()[key] for key in (
            'session_id', 'project_id', 'generation', 'profile')}])
        self.assertEqual((marker['run_id'], marker['deadline'], marker['native_owner_unit'],
                          marker['native_owner_invocation']), (RUN, deadline, *guard))
        self.assertFalse(sessions.native_lease_path(marker).exists())
        self.assertTrue(self.permit.exists())
        with (patch.object(sessions.time, 'clock_gettime_ns', return_value=deadline),
              patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True) as owner_dead,
              patch.object(sessions, 'settle_paperclip') as terminal):
            # The exact executor is absent. Reconcile the loss without
            # inventing a native reap or settlement receipt.
            ended = sessions.refresh(journal, session)
            owner_dead.assert_called_once_with(*guard)
            terminal.assert_not_called()
        self.assertEqual(ended['state'], 'recovery_required')
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertFalse(self.permit.exists())

    def test_preexisting_exact_host_drain_can_settle_after_owner_loss_without_replay(self):
        guard = ('devstack-paperclip-native@fixture.service', 'a' * 32)
        marker = {'mode': native.MODE, 'run_id': RUN, 'deadline': None, 'native_host_fence': True,
                  'native_owner_unit': guard[0], 'native_owner_invocation': guard[1],
                  'paperclip_binding': self.approval, 'cap_revision': self.cap['revision']}
        journal = sessions.Journal(self.base)
        session = sessions.lookup(journal, SID)
        session.record.mkdir(exist_ok=True)
        pilot.claim_run(RUN)
        sessions.replace_private(session.record / 'paperclip-pc01.json', sessions.encoded(marker))
        sessions.save_native_host_state(session.record, marker, 'launching')
        # This is the exact witness previously published by the healthy owner,
        # not data invented by the restarted one based on zero processes.
        sessions.record_native_host_drain(session.record, marker)
        with (patch('paperclip_native_lifetime.lifetime_owner_stopped', return_value=True),
              self.disposable_controller(), patch.object(sessions, 'wait_response_reader')):
            ended = sessions.reconcile_lost_native_owner(journal, session, marker)
        self.assertIn(ended['state'], sessions.TERMINAL, ended)
        receipt = pilot.read_settlement(RUN, SID)
        self.assertEqual((receipt['run_id'], receipt['session_id'], receipt['outcome']), (RUN, SID, 'stopped'))
        self.assertIsNone(sessions.paperclip_run(session))
        with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
            pilot.claim_run(RUN)
        self.assertFalse(self.permit.exists())

    def test_native_panel_uses_exact_welcome_and_never_promotes_a_stopped_run(self):
        guard = ('devstack-paperclip-native@fixture.service', uuid4().hex)
        with patch('paperclip_native_lifetime.verify_lifetime_owner'):
            pending = sessions.PendingNativeStart(self.assignment, self.generation, deadline=time.monotonic() + 10,
                                                  lease_deadline_ns=None, lifetime_owner=guard)
        with (self.staged_exec_peer() as (_, dispatched, _),
              pending.exec_server(self.approve, checkpoint_dispatch=Mock()) as app,
              patch.object(sessions, 'CGROUP', self.base / 'cgroup'),
              patch.object(sessions.DurableSession, 'identity'),
              patch.object(sessions.DurableSession, 'proof', side_effect=AssertionError('pilot text')),
              patch('paperclip_native_lifetime.verify_lifetime_owner') as verify):
            worker = pending._native_session
            marker, = dispatched
            group = sessions.CGROUP / worker.cgroup.lstrip('/')
            group.mkdir(parents=True)
            (group / 'cgroup.events').write_text('populated 1\n')
            pending.launch_native_runner(app, lambda runtime: object())
            self.assertFalse(admin.live_worker(worker, marker))
            with sessions.registry_lock():
                self.assertFalse(pending.confirm_native_welcome())
            self.assertTrue(pending.confirm_native_welcome())
            self.assertTrue(admin.live_worker(worker, marker))
            verify.assert_called_once_with(*guard)
            self.assertFalse(pending.native_stop_requested())
            self.assertFalse(sessions.fence_native_host(worker, marker))
            self.assertTrue(pending.native_stop_requested())
            self.assertFalse(pending.confirm_native_welcome())
            self.assertFalse(admin.live_worker(worker, marker))
            pending.native_host_drained()
            self.assertEqual(sessions.native_host_state(worker.record, marker), 'drained')

    def test_native_dispatch_does_not_restart_a_partly_elapsed_lease(self):
        lease_deadline = 247_000_000_000
        with (patch.object(sessions.socket, 'socket') as listener,
              patch.object(sessions.time, 'clock_gettime_ns', return_value=2_000_000_000) as clock,
              patch.object(sessions, 'dispatch', return_value={'state': 'failed'}) as dispatch):
            pending = self.reserve(lease_deadline_ns=lease_deadline)
            clock.return_value = 16_000_000_000
            with self.assertRaisesRegex(sessions.SessionError, 'launch was not confirmed'):
                with pending.exec_server(self.approve):
                    self.fail('Unconfirmed dispatch returned a stream')
            dispatch.assert_called_once()
            marker = dispatch.call_args.kwargs['paperclip']
            self.assertEqual((marker['mode'], marker['deadline']), (native.MODE, lease_deadline))
            listener.return_value.__enter__.return_value.accept.assert_not_called()

            # An otherwise live owner follows the same exact dispatch marker.
            pending._native_marker = marker
            with (patch.object(pending, '_native_state', return_value='launching'),
                  patch.object(sessions, 'native_lease_socket', return_value=Path('/fixture')),
                  patch.object(sessions, 'permitted', return_value=True)):
                self.assertEqual(pilot.worker_runtime_ms(marker), 231_000)
                self.assertFalse(pending.native_stop_requested())
                clock.return_value = lease_deadline
                self.assertTrue(pending.native_stop_requested())

    def test_long_lease_and_sdk_runtime_cap_are_shared_without_reset(self):
        boot_ns = 2_000_000_000
        sdk_runtime_ms = 240_000
        expires = boot_ns + sdk_runtime_ms * 1_000_000
        with (patch.object(sessions.socket, 'socket') as listener,
              patch.object(sessions.time, 'clock_gettime_ns', return_value=boot_ns) as boot,
              patch.object(sessions, 'dispatch', return_value={'state': 'failed'}) as dispatch):
            pending = self.reserve(lease_deadline_ns=boot_ns + 1_800_000_000_000,
                                   runtime_limit_ms=sdk_runtime_ms)
            with self.assertRaisesRegex(sessions.SessionError, 'launch was not confirmed'):
                with pending.exec_server(self.approve):
                    self.fail('Unconfirmed dispatch returned a stream')
            dispatch.assert_called_once()
            marker = dispatch.call_args.kwargs['paperclip']
            self.assertEqual(marker['deadline'], expires)
            listener.return_value.__enter__.return_value.accept.assert_not_called()

            pending._native_marker = marker
            with (patch.object(pending, '_native_state', return_value='launching'),
                  patch.object(sessions, 'native_lease_socket', return_value=Path('/fixture')),
                  patch.object(sessions, 'permitted', return_value=True)):
                boot.return_value += 121_000_000_000  # past the old pilot cap
                self.assertEqual(pilot.worker_runtime_ms(marker), 119_000)
                self.assertFalse(pending.native_stop_requested())
                boot.return_value = expires
                self.assertTrue(pending.native_stop_requested())
                self.assertEqual(marker['deadline'], expires)

    def test_expired_lease_is_refused_before_claim_or_late_dispatch(self):
        lease_deadline = 47_000_000_000
        with (patch.object(sessions.socket, 'socket'),
              patch.object(sessions.time, 'clock_gettime_ns', return_value=lease_deadline) as clock,
              patch.object(sessions, 'dispatch') as dispatch):
            with self.assertRaisesRegex(sessions.SessionError, 'execution lease expired'):
                self.reserve(lease_deadline_ns=lease_deadline)
            self.assertFalse(pilot.ledger_path(RUN).exists())
            clock.return_value -= 5_000_000_000
            pending = self.reserve(lease_deadline_ns=lease_deadline)

            def late_reply(generation, *, deadline):
                self.approve(generation, deadline=deadline)
                clock.return_value = lease_deadline
                return True

            with self.assertRaisesRegex(sessions.SessionError, 'execution lease expired'):
                with pending.exec_server(late_reply):
                    self.fail('Expired authorization exposed worker stdio')
            dispatch.assert_not_called()
            self.assert_no_worker()

    def test_lease_spent_in_spawn_checkpoint_does_not_claim_ambiguous_host_state(self):
        lease_deadline = 47_000_000_000
        with patch.object(sessions.time, 'clock_gettime_ns', return_value=2_000_000_000) as clock:
            pending = self.reserve(lease_deadline_ns=lease_deadline)
            app = pending._native_app = SimpleNamespace(fileno=lambda: 7)
            pending._native_marker = {'mode': native.MODE, 'deadline': lease_deadline}
            spawn = Mock()

            def save_without_enough_time(*_):
                clock.return_value = lease_deadline - 1

            with (patch.object(pending, '_require_native_channel'),
                  patch.object(sessions, 'save_native_host_state', side_effect=save_without_enough_time),
                  self.assertRaisesRegex(pilot.Refused, 'worker deadline elapsed')):
                pending.launch_native_runner(app, spawn)
            spawn.assert_not_called()
            self.assertTrue(pending._native_host_reaped)
            self.assertFalse(pending._runner_launched)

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
                                              lease_deadline_ns=fixture_lease_deadline(), prepared_grant=grant)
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

    @contextmanager
    def contend_registry(self, controller, *, duration=0):
        held, collided = Event(), Event()
        registry = sessions.registry_lock

        def hold():
            held.set()
            self.assertTrue(collided.wait(2), 'startup did not try the held registry')
            if duration:
                time.sleep(duration)

        @contextmanager
        def observed_registry(*, blocking=True):
            with ExitStack() as stack:
                try:
                    stack.enter_context(registry(blocking=blocking))
                except BlockingIOError:
                    collided.set()
                    raise
                yield

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(sessions, 'registry_lock', observed_registry):
            future = pool.submit(controller, hold)
            try:
                self.assertTrue(held.wait(2), 'controller did not reach the registry')
                yield
            finally:
                future.result(timeout=3)
                self.assertTrue(collided.is_set())

    def contend_reconcile(self, hold):
        refresh = sessions.refresh

        def refresh_during_start(journal, session):
            hold()
            return refresh(journal, session)

        with (self.disposable_controller(), sessions.recovery_registry_lock(blocking=False),
              patch.object(sessions, 'refresh', side_effect=refresh_during_start)):
            sessions.reconcile()

    def contend_panel_snapshot(self, hold):
        def read_records():
            hold()
            return {}, {}

        with (patch.object(admin, 'require_admin_mode'), patch.object(admin, 'cap_controller', return_value=None),
              patch.object(admin, 'pilot_policy', return_value=POLICY),
              patch.object(admin, 'owner_recovery_available', return_value=False),
              patch.object(admin, 'pilot_records', side_effect=read_records),
              patch.object(admin, 'observe_projects'), patch.object(sessions, 'resource_units', return_value=set())):
            admin.snapshot({})

    def native_start_request(self, target, project, identity, account, paths):
        proof = hashlib.sha256(json.dumps({'configurationId': paths['configurationId'],
                                           'projectIds': [project], 'provider': 'openai'},
                                          sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return {'identity': identity, 'readOnly': False, 'ticket': 'synthetic-ticket',
                   'gate': {'leaseId': identity['environmentLeaseId'], 'projectId': project,
                            'projectAuthDigest': proof, 'generation': self.generation, 'deadlineAtMs': target.expiry},
                   'launch': {'runnerVersion': target.settings['version'], 'runnerDigest': target.settings['digest'],
                              'lifecyclePolicy': {'mode': 'per_turn', 'idleTimeoutMs': None},
                              'maxOutboxBytes': 2, 'p0ReserveBytes': 1},
                   'managed': {'accountIdentity': account, 'credentialIdentity': 'fixture-revision',
                               'credential': {'type': 'auth-file', 'provider': 'codex', 'content': synthetic_auth()}}}

    def test_single_standard_ro_start_and_one_relay_with_reconcile_and_panel_contention(self):
        self.cap['profile'] = 'read-only'
        self.read_only_grant()
        target, (project, identity, account) = self.standard_allocation()
        # Installed periodic reconciliation held the registry for 427–458 ms.
        with self.contend_registry(self.contend_reconcile, duration=0.46):
            paths = target.prepare(project, identity, account, False)
        request = self.native_start_request(target, project, identity, account, paths)
        with self.contend_registry(self.contend_panel_snapshot, duration=0.46):
            self.assertEqual(target.request_start(request), {'generation': self.generation})
        pending = target.reservation
        self.assertTrue(pilot.ledger_path(RUN).exists())
        self.assertEqual(pending._assignment.profile, 'read-only')
        self.assignment = pending._assignment
        registry_wait = sessions.native_registry_lock
        waits = []

        @contextmanager
        def wait_during_panel_read(deadline, **options):
            waits.append(options.get('update', False))
            with self.contend_registry(self.contend_panel_snapshot), registry_wait(deadline, **options):
                yield

        endpoint = self.base.parent / native.RELAY_SOCKET
        with (self.staged_exec_peer() as (checkout, dispatched, drain),
              patch.object(sessions, 'native_registry_lock', wait_during_panel_read),
              socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener,
              socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer):
            listener.bind(str(endpoint))
            listener.listen(1)
            peer.settimeout(3)
            with pending.exec_server(self.approve) as app:
                runner = object()
                self.assertIs(pending.launch_native_runner(app, lambda _runtime: runner), runner)
                self.assertTrue(pending.confirm_native_welcome())
                # The tool starts lazily after admission, while the worker is live.
                pending._deadline = time.monotonic() - 1
                pilot.require_worker_window(dispatched[0])
                handed_off = Event()
                with (patch.object(native, 'verify_relay_peer') as verify,
                      native.serve_relay(listener, endpoint, None, runner, pending, app, handed_off.set)):
                    peer.connect(str(endpoint))
                    with socket.socket(fileno=native.receive_app_descriptor(peer)) as relay:
                        self.assertTrue(handed_off.wait(2))
                        relay.sendall(b'fixture')
                        self.assertEqual(checkout.recv(7), b'fixture')
                    self.assertFalse(endpoint.exists())
                    self.assertEqual(verify.call_count, 2)
                    self.assertIs(verify.call_args_list[0].args[0], verify.call_args_list[1].args[0])
            self.assertEqual(len(dispatched), 1)
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)
        self.assertEqual(waits, [True, False, False, False])  # dispatch, accept, Popen, FD

    def delay_peer_validation(self, pending, holder):
        registry_wait = sessions.native_registry_lock

        @contextmanager
        def delayed_validation(deadline, **options):
            # The worker connected while another project still held the registry.
            if options.get('update'):
                with registry_wait(deadline, **options):
                    yield
            else:
                self.assertEqual(deadline, pending._deadline)
                with self.contend_registry(holder, duration=2.2), registry_wait(deadline, **options):
                    yield

        return patch.object(sessions, 'native_registry_lock', delayed_validation)

    def test_peer_validation_waits_for_sibling_launch_inside_original_admission(self):
        pending = self.reserve()

        def launching(hold):
            with sessions.registry_lock():
                hold()

        with (self.staged_exec_peer() as (checkout, dispatched, drain),
              self.delay_peer_validation(pending, launching)):
            with pending.exec_server(self.approve) as app:
                app.sendall(b'once')
                self.assertEqual(checkout.recv(4), b'once')
            self.assertEqual(len(dispatched), 1)
            drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_revoke_during_peer_registry_wait_prevents_stream_release(self):
        pending = self.reserve()

        def revoke(hold):
            with sessions.registry_lock():
                hold()
                self.cap.update(profile='none', revision='e' * 32)

        with (self.staged_exec_peer() as (_, dispatched, drain),
              self.delay_peer_validation(pending, revoke),
              self.assertRaisesRegex(sessions.SessionError, 'Unexpected native Exec Server invocation')):
            with pending.exec_server(self.approve):
                self.fail('Revoked checkout released a stream')
        self.assertEqual(len(dispatched), 1)
        drain.assert_called_once_with(SID, RUN, expected_marker=dispatched[0], native_host_reaped=False)

    def test_pending_owner_stop_input_prevents_reservation_after_registry_wait(self):
        target, args = self.standard_allocation()
        target.prepare(*args, False)
        task, _, _, _, grant, _ = target.prepared
        server, peer = socket.socketpair()
        with server, peer:
            def queued_input_during_contention(hold):
                with sessions.registry_lock():
                    hold()
                    peer.sendall(b'stop frame')

            def check_channel():
                if pilot.peer_gone(server):
                    raise ValueError('pending owner input')

            with (self.contend_registry(queued_input_during_contention),
                  self.assertRaisesRegex(ValueError, 'pending owner input')):
                sessions.PendingNativeStart(task, self.generation, deadline=time.monotonic() + 5,
                                            lease_deadline_ns=fixture_lease_deadline(), prepared_grant=grant, check_wait=check_channel)
            self.assertEqual(server.recv(16), b'stop frame')
            self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    @contextmanager
    def owner_channel(self, target, *, owner_lost=False):
        if not owner_lost:
            target.root = self.base.parent / 'allocation'
            target.root.mkdir()
        target.drained, target.completed = Event(), False
        target.worker = target.startup = target.managed = None

        def frame(number, operation, parameters):
            return json.dumps({'id': number, 'op': operation, 'params': parameters}).encode() + b'\n'

        server, client = socket.socketpair()
        client.settimeout(3)
        with (server, client, client.makefile('rb') as replies, ThreadPoolExecutor(max_workers=1) as pool,
              patch.object(owner, 'expected_core'), patch.object(owner, 'Allocation', return_value=target),
              (patch.object(target, 'cleanup') if owner_lost else patch.object(target, 'record_prelaunch')),
              (nullcontext() if owner_lost else patch.object(owner, 'protected_never_staged', return_value=None)),
              patch.object(owner, 'journal_event'), patch.object(native, 'launch_runner') as launch):
            worker = pool.submit(owner.serve, server, target.settings)

            def receive(number):
                reply = json.loads(replies.readline())
                self.assertEqual(reply['id'], number)
                return reply

            try:
                client.sendall(frame(1, 'acquire', {'creationId': target.id, 'scope': target.scope, 'expiresAt': target.expiry}))
                self.assertEqual(receive(1)['result']['taskId'], target.id)
                yield client, frame, receive
            finally:
                client.shutdown(socket.SHUT_WR)
                worker.result(timeout=3)
            launch.assert_not_called()
        self.assert_no_worker()
        self.assertEqual(target.root.exists(), owner_lost)

    def test_owner_loss_after_accepted_request_keeps_exact_prelaunch_evidence(self):
        template, (project, identity, account) = self.standard_allocation()
        runtime = self.base.parent / 'owner'
        runtime.mkdir()
        settings = dict(template.settings, runner='/fixture/runner', runner_user='runner', core_user='core')
        users = {'runner': SimpleNamespace(pw_uid=1200, pw_gid=1200), 'core': SimpleNamespace(pw_uid=1201)}
        with (patch.object(owner, 'RUNTIME', runtime), patch.object(owner, 'protected_parents'),
              patch.object(owner, 'protected_control'), patch.object(owner.postdrain, 'protected_parents'),
              patch.object(owner, 'private_file', self.open_private), patch.object(owner, 'verify_local_profile'),
              patch.object(owner, 'load_policy', return_value=POLICY), patch.object(owner.os, 'chown'),
              patch.object(owner.pwd, 'getpwnam', side_effect=users.__getitem__),
              patch.object(owner, 'require_lifetime_owner', return_value=template._lifetime_owner) as current,
              patch.object(owner, 'current_boot_id', return_value=str(uuid4())),
              patch.object(owner, 'owner_start_ticks', return_value=1000) as ticks,
              patch.object(native.ManagedCodexAuth, 'stage') as stage,
              patch.object(native.ManagedCodexAuth, 'read_staged') as read,
              patch.object(sessions, 'publish_permit') as publish):
            target = owner.Allocation(settings, template.scope, template.id, template.expiry)
            original_stat = Path.lstat

            def protected_stat(path):
                info = original_stat(path)
                if path == target.root:
                    return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                           st_uid=0, st_gid=0)
                return info

            self.enterContext(patch.object(Path, 'lstat', protected_stat))
            path = target.root / owner.NEVER_STAGED_RECORD
            with self.owner_channel(target, owner_lost=True) as (client, frame, receive):
                client.sendall(frame(2, 'prepare', dict(taskId=target.id, projectId=project, identity=identity,
                                                       accountIdentity=account, readOnly=False)))
                start = self.native_start_request(target, project, identity, account, receive(2)['result'])
                proof = owner.protected_never_staged(path)
                self.assertEqual(proof['prepared']['leaseId'], identity['environmentLeaseId'])
                client.sendall(frame(3, 'request_start', dict(start, taskId=target.id)))
                self.assertEqual(receive(3)['result'], {'generation': self.generation})
                # Lose the owner before any decide_start. No live Stop or normal cleanup.
            self.assertEqual(pilot.ledger_path(RUN).read_bytes(), b'')
            self.assertEqual(owner.protected_never_staged(path), {**proof, 'acceptedGeneration': self.generation})
            self.assertEqual(proof['owner'], list(template._lifetime_owner))
            ticks.return_value = None
            current.return_value = ('devstack-paperclip-native@replacement.service', 'b' * 32)
            request = dict(taskId=target.id, scope=target.scope, leaseId=identity['environmentLeaseId'])
            with (patch.object(owner, 'lifetime_owner_stopped', return_value=True) as stopped,
                  patch.object(owner, 'assert_qualification_cgroup_idle') as idle):
                with self.assertRaisesRegex(ValueError, 'reconciliation'):
                    owner.Allocation(settings, template.scope, str(uuid4()), template.expiry)
                for operation in ('status', 'stop', 'credentials', 'complete', 'retire'):
                    params = dict(request, operation=operation)
                    if operation == 'credentials':
                        params['accountIdentity'] = account
                    reply = owner.settle_prior_termination(params, settings)
                    self.assertEqual(reply, dict(taskId=target.id, runId=RUN, phase='interrupted',
                        executionStopped=True, preparationStopped=True, proof='never_staged',
                        retired=operation in ('complete', 'retire')))
                stopped.assert_called_with(*template._lifetime_owner)
                idle.assert_called()
            self.assertFalse(target.root.exists())
            with self.assertRaisesRegex(ValueError, 'already retired'):
                owner.Allocation(settings, template.scope, target.id, template.expiry)
            with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                self.reserve()
            self.assertIsNone(pilot.read_settlement(RUN, SID))
            fresh = owner.Allocation(settings, dict(template.scope, runId=str(uuid4())), str(uuid4()), template.expiry)
            self.assertIsNone(fresh.reservation)
            stage.assert_not_called()
            read.assert_not_called()
            publish.assert_not_called()
            self.assert_no_worker()

    def test_stop_interrupts_extended_registry_wait_before_release(self):
        target, args = self.standard_allocation()
        start = self.native_start_request(target, *args, target.prepare(*args, False))
        task = {'taskId': target.id}
        waiting, release = Event(), Event()

        def held_registry(hold):
            with sessions.registry_lock():
                hold()
                waiting.set()
                self.assertTrue(release.wait(2))

        with self.owner_channel(target) as (client, frame, receive):
            with self.contend_registry(held_registry):
                try:
                    client.sendall(frame(2, 'request_start', {**task, **start}))
                    self.assertTrue(waiting.wait(1))
                    self.assertFalse(select.select([client], [], [], 0.35)[0], 'admission failed before Stop')
                    client.sendall(frame(3, 'stop', task))
                    self.assertIn('error', receive(2))
                    self.assertEqual(receive(3), {'id': 3, 'result': None})
                    self.assertTrue(target.stopped.is_set() and target.drained.is_set())
                finally:
                    release.set()
        self.assertFalse(pilot.ledger_path(RUN).exists())
        self.assert_no_worker()

    def test_buffered_owner_stop_refuses_start_before_claim_without_losing_stop(self):
        target, args = self.standard_allocation()
        paths = target.prepare(*args, False)
        start = self.native_start_request(target, *args, paths)
        task = {'taskId': target.id}
        with self.owner_channel(target) as (client, frame, receive):
            with self.contend_registry(self.contend_panel_snapshot):
                client.sendall(frame(2, 'request_start', {**task, **start}) + frame(3, 'stop', task))
                start_reply, stop_reply = receive(2), receive(3)
            self.assertFalse(pilot.ledger_path(RUN).exists(), 'queued Stop allowed a durable claim')
            self.assertIn('error', start_reply)
            self.assertEqual(stop_reply, {'id': 3, 'result': None})
            self.assertTrue(target.stopped.is_set() and target.drained.is_set())
            client.sendall(frame(4, 'request_start', {**task, **start})
                           + frame(5, 'decide_start', {**task, 'generation': self.generation, 'allowed': True}))
            self.assertIn('error', receive(4))
            self.assertIn('error', receive(5))

    def test_large_owner_start_does_not_wait_for_more_input_or_duplicate_claim(self):
        target, args = self.standard_allocation()
        paths = target.prepare(*args, False)
        start = self.native_start_request(target, *args, paths)
        parameters = {**start, 'taskId': target.id, 'ticket': 'x' * 65536}
        with self.owner_channel(target) as (client, frame, receive):
            with self.contend_registry(self.contend_panel_snapshot):
                client.sendall(frame(2, 'request_start', parameters))
                self.assertEqual(receive(2)['result'], {'generation': self.generation})
            claim = pilot.ledger_path(RUN)
            inode = claim.stat().st_ino
            client.sendall(frame(3, 'request_start', parameters))
            self.assertIn('error', receive(3))
            self.assertEqual(claim.stat().st_ino, inode)
            client.sendall(frame(4, 'stop', {'taskId': target.id}))
            self.assertIsNone(receive(4)['result'])
            self.assertEqual(pilot.read_settlement(RUN, SID)['settlement'], 'confirmed')
            self.assertEqual(sessions.read_permit(self.permit), self.grant)

    def test_stop_while_spawn_waits_fences_before_registry_is_released(self):
        pending = self.reserve()

        def stop_during_contention(hold):
            with sessions.registry_lock():
                hold()
                pending.fence()  # A waiter must not hold its owner lock across the sleep.

        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                with (self.contend_registry(stop_during_contention),
                      self.assertRaisesRegex(sessions.SessionError, 'launch is no longer available')):
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Stopped reservation spawned a Runner'))
                self.assertFalse(pending._runner_launched)
            drain.assert_called_once()

    def test_revoked_grant_while_relay_waits_never_releases_descriptor(self):
        pending = self.reserve()

        def revoke_during_contention(hold):
            with sessions.registry_lock():
                hold()
                sessions.withdraw(self.permit, self.grant, revoked=True)

        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                with (socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer, patch.object(socket, 'send_fds') as send,
                      self.contend_registry(revoke_during_contention),
                      self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable')):
                    pending.send_native_app_descriptor(app, peer)
                send.assert_not_called()
                self.assertFalse(pending._native_app_sent)
            drain.assert_called_once()

    def test_start_deadline_expiring_during_contention_never_spawns(self):
        pending = self.reserve()
        clock = [time.monotonic()]
        pending._deadline = clock[0] + 5

        def expire_during_contention(hold):
            with sessions.registry_lock():
                hold()
                clock[0] = pending._deadline

        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                observed = []
                with (patch.object(sessions.time, 'monotonic', side_effect=lambda: clock[0]),
                      self.contend_registry(expire_during_contention),
                      self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Expired reservation spawned a Runner'),
                                                 observe_pre_spawn=observed.append)
                self.assertEqual(observed, ['launch_deadline'])
                self.assertEqual(pending._native_state(), 'ready')
            drain.assert_called_once()

    def test_deadline_rechecked_after_dispatch_validation_before_permit_or_enqueue(self):
        pending = self.reserve()
        clock = [time.monotonic()]
        pending._deadline = clock[0] + 5

        def validate_binding(*_args, **_kwargs):
            if self.verify.call_count == 2:
                clock[0] = pending._deadline

        self.verify.side_effect = validate_binding
        with (self.staged_exec_peer() as (_, dispatched, drain),
              patch.object(sessions.time, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(sessions, 'publish_permit', wraps=sessions.publish_permit) as publish,
              self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
            with pending.exec_server(self.approve):
                self.fail('Late checkout validation led to enqueue')
        self.assertEqual(dispatched, [])
        self.assertFalse(pending._handed_off)
        publish.assert_not_called()
        drain.assert_not_called()
        self.assertEqual(pending.stop()['settlement'], 'confirmed')
        self.assert_no_worker()

    def test_relay_close_interrupts_wait_before_the_registry_is_released(self):
        pending = self.reserve()
        endpoint = self.base.parent / native.RELAY_SOCKET
        held, collided, release = Event(), Event(), Event()
        registry = sessions.registry_lock

        def hold_registry():
            with registry():
                held.set()
                return release.wait(3)

        @contextmanager
        def observed_registry(*, blocking=True):
            with ExitStack() as stack:
                try:
                    stack.enter_context(registry(blocking=blocking))
                except BlockingIOError:
                    collided.set()
                    raise
                yield

        with (self.staged_exec_peer(), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener,
              socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer):
            listener.bind(str(endpoint))
            listener.listen(1)
            peer.settimeout(3)
            with pending.exec_server(self.approve) as app:
                runner = object()
                pending.launch_native_runner(app, lambda _runtime: runner)
                with (ThreadPoolExecutor(max_workers=1) as pool, patch.object(native, 'verify_relay_peer'),
                      patch.object(socket, 'send_fds') as send,
                      patch.object(pilot, 'REGISTRY_WAIT_SECONDS', 5),
                      patch.object(sessions, 'registry_lock', observed_registry)):
                    holder = pool.submit(hold_registry)
                    try:
                        self.assertTrue(held.wait(2))
                        with native.serve_relay(listener, endpoint, None, runner, pending, app):
                            peer.connect(str(endpoint))
                            self.assertTrue(collided.wait(2))
                        self.assertFalse(holder.done(), 'joining the relay waited for the registry holder')
                        self.assertEqual(peer.recv(1), b'')
                        send.assert_not_called()
                    finally:
                        release.set()
                    self.assertTrue(holder.result(timeout=2))

    def test_relay_losing_pinned_identity_during_contention_stays_one_shot(self):
        pending = self.reserve()
        endpoint = self.base.parent / native.RELAY_SOCKET
        with (self.staged_exec_peer(), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener,
              socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer):
            listener.bind(str(endpoint))
            listener.listen(1)
            peer.settimeout(3)
            with pending.exec_server(self.approve) as app:
                runner = object()
                pending.launch_native_runner(app, lambda _runtime: runner)
                with (patch.object(native, 'verify_relay_peer', side_effect=[None, ValueError('peer exited')]) as verify,
                      patch.object(socket, 'send_fds') as send,
                      self.contend_registry(self.contend_panel_snapshot),
                      native.serve_relay(listener, endpoint, None, runner, pending, app)):
                    peer.connect(str(endpoint))
                    self.assertEqual(peer.recv(1), b'')
                    self.assertFalse(endpoint.exists())
                    self.assertEqual(verify.call_count, 2)
                    send.assert_not_called()

    def test_relay_deadline_expiring_at_peer_recheck_never_sends(self):
        pending = self.reserve()
        with self.staged_exec_peer():
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                clock = [time.monotonic()]
                relay_deadline = clock[0] + native.RELAY_RECEIVE_SECONDS

                def recheck_after_deadline():
                    clock[0] = relay_deadline

                with (socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer,
                      patch.object(sessions.time, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(socket, 'send_fds') as send,
                      self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
                    pending.send_native_app_descriptor(app, peer, verify_peer=recheck_after_deadline,
                                                       relay_deadline=relay_deadline)
                send.assert_not_called()

    def saturated_relay(self):
        sender, receiver = (self.enterContext(peer) for peer in socket.socketpair())
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        sender.setblocking(False)
        receiver.settimeout(3)
        queued = 0
        while True:
            try:
                queued += sender.send(b'.' * 512)
            except BlockingIOError as error:
                self.assertIn(error.errno, (errno.EAGAIN, errno.EWOULDBLOCK))
                self.assertGreater(queued, 0)
                return sender, receiver, queued

    def drain_fixture_bytes(self, receiver, queued):
        while queued:
            chunk = receiver.recv(min(queued, 4096))
            self.assertTrue(chunk)
            self.assertEqual(chunk, b'.' * len(chunk))
            queued -= len(chunk)

    def assert_relay_queue_empty(self, receiver):
        receiver.setblocking(False)
        with self.assertRaises(BlockingIOError):
            receiver.recvmsg(1, socket.CMSG_SPACE(8))

    @contextmanager
    def track_blocked_descriptor(self):
        blocked = Event()
        real_send = socket.send_fds

        def send_fds(*args):
            try:
                return real_send(*args)
            except BlockingIOError as error:
                self.assertIn(error.errno, (errno.EAGAIN, errno.EWOULDBLOCK))
                blocked.set()
                raise

        with patch.object(socket, 'send_fds', side_effect=send_fds) as send:
            yield blocked, send

    def test_real_eagain_delivers_one_descriptor_to_the_same_peer(self):
        pending = self.reserve()
        sender, receiver, queued = self.saturated_relay()
        with self.staged_exec_peer() as (checkout, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                verify = Mock()
                with ThreadPoolExecutor(max_workers=1) as pool, self.track_blocked_descriptor() as (blocked, send):
                    future = pool.submit(pending.send_native_app_descriptor, app, sender, verify_peer=verify)
                    self.assertTrue(blocked.wait(2))
                    # Taking both locks proves the backpressure wait releases
                    # the existing Stop and registry locks.
                    self.assertTrue(pending._lock.acquire(timeout=1))
                    try:
                        with sessions.registry_lock(blocking=False):
                            self.assertFalse(pending._native_app_sent)
                    finally:
                        pending._lock.release()
                    other, stranger = socket.socketpair()
                    with other, stranger, self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        pending.send_native_app_descriptor(app, other)
                    self.drain_fixture_bytes(receiver, queued)
                    future.result(timeout=3)
                self.assertEqual(send.call_count, 2)
                self.assertEqual(verify.call_count, 2)
                self.assertTrue(all(call.args[0] is sender for call in send.call_args_list))
                with socket.socket(fileno=native.receive_app_descriptor(receiver)) as relay:
                    relay.sendall(b'fixture')
                    self.assertEqual(checkout.recv(7), b'fixture')
                self.assert_relay_queue_empty(receiver)
            drain.assert_called_once()

    def test_persistent_real_eagain_expires_without_a_descriptor(self):
        pending = self.reserve()
        sender, receiver, queued = self.saturated_relay()
        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                clock = [time.monotonic()]
                relay_deadline = clock[0] + native.RELAY_RECEIVE_SECONDS
                real_poll = select.poll()

                def wait_without_writability(timeout):
                    self.assertGreater(timeout, 0)
                    self.assertEqual(real_poll.poll(0), [])
                    clock[0] = relay_deadline
                    return []

                poller = SimpleNamespace(register=real_poll.register, poll=wait_without_writability)
                with (patch.object(socket, 'send_fds', wraps=socket.send_fds) as send,
                      patch.object(select, 'poll', return_value=poller),
                      patch.object(sessions.time, 'monotonic', side_effect=lambda: clock[0]),
                      self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
                    pending.send_native_app_descriptor(app, sender, relay_deadline=relay_deadline)
                send.assert_called_once()
                self.assertFalse(pending._native_app_sent)
                self.drain_fixture_bytes(receiver, queued)
                self.assert_relay_queue_empty(receiver)
            drain.assert_called_once()

    def test_descriptor_backpressure_observes_revoke_before_retry(self):
        pending = self.reserve()
        sender, receiver, queued = self.saturated_relay()
        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                with ThreadPoolExecutor(max_workers=1) as pool, self.track_blocked_descriptor() as (blocked, send):
                    future = pool.submit(pending.send_native_app_descriptor, app, sender)
                    self.assertTrue(blocked.wait(2))
                    with sessions.registry_lock():
                        sessions.withdraw(self.permit, self.grant, revoked=True)
                    self.drain_fixture_bytes(receiver, queued)
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        future.result(timeout=3)
                send.assert_called_once()
                self.assert_relay_queue_empty(receiver)
            drain.assert_called_once()

    def test_descriptor_backpressure_observes_peer_disconnect_before_retry(self):
        pending = self.reserve()
        sender, receiver, _ = self.saturated_relay()
        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                with ThreadPoolExecutor(max_workers=1) as pool, self.track_blocked_descriptor() as (blocked, send):
                    future = pool.submit(pending.send_native_app_descriptor, app, sender)
                    self.assertTrue(blocked.wait(2))
                    receiver.close()
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        future.result(timeout=3)
                send.assert_called_once()
            drain.assert_called_once()

    def test_ambiguous_descriptor_send_is_never_retried(self):
        pending = self.reserve()
        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                with (socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer,
                      patch.object(socket, 'send_fds', side_effect=BlockingIOError) as send):
                    with self.assertRaises(BlockingIOError):
                        pending.send_native_app_descriptor(app, peer)
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        pending.send_native_app_descriptor(app, peer)
                send.assert_called_once()
            drain.assert_called_once()

    def test_unconfirmed_descriptor_byte_count_is_never_retried(self):
        pending = self.reserve()
        sender, receiver = (self.enterContext(peer) for peer in socket.socketpair())
        with self.staged_exec_peer() as (_, _, drain):
            with pending.exec_server(self.approve) as app:
                pending.launch_native_runner(app, lambda _runtime: 'fixture-runner')
                with patch.object(socket, 'send_fds', return_value=0) as send:
                    with self.assertRaisesRegex(sessions.SessionError, 'handoff was not confirmed'):
                        pending.send_native_app_descriptor(app, sender)
                    with self.assertRaisesRegex(sessions.SessionError, 'stream is unavailable'):
                        pending.send_native_app_descriptor(app, sender)
                send.assert_called_once()
                self.assert_relay_queue_empty(receiver)
            drain.assert_called_once()

    def test_checkpoint_spending_last_start_budget_settles_without_spawning(self):
        pending = self.reserve()
        save = sessions.save_native_host_state
        clock = [time.monotonic()]
        pending._deadline = clock[0] + 5
        observed = []

        def save_with_delay(record, marker, state):
            save(record, marker, state)
            if state == 'launching':
                clock[0] = pending._deadline

        with (self.staged_exec_peer(mock_stop=False) as (checkout, markers, _),
              patch.object(sessions, 'wait_for_cleanup')):
            with pending.exec_server(self.approve) as app:
                with (patch.object(sessions.time, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(sessions, 'save_native_host_state', side_effect=save_with_delay),
                      self.assertRaisesRegex(pilot.Refused, 'deadline expired')):
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Spawned after the durable write ran out of time'),
                                                 observe_pre_spawn=observed.append)
                self.assertEqual(pending._native_state(), 'launching')
                self.assertTrue(pending._native_host_reaped)
                self.assertFalse(pending._runner_launched)
            self.assertEqual(observed, ['launch_deadline'])
            self.assertEqual(checkout.recv(1), b'')
            self.assertIsNone(sessions.native_lease_socket(markers[0]))
            self.assertEqual(pilot.read_settlement(RUN, SID)['settlement'], 'confirmed')
            self.assertIsNone(sessions.read_paperclip_marker(pending._native_record()))

    def test_host_spawn_holds_registry_and_uses_live_app_endpoint_once(self):
        pending = self.reserve()
        with self.staged_exec_peer():
            with pending.exec_server(self.approve) as app:
                def spawn(_runtime_ms):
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
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Spawned a stopped Runner'),
                                                 observe_pre_spawn=observed.append)
        self.assertEqual(observed, ['launch_gate'])

    def test_pre_spawn_gate_failures_have_distinct_observations(self):
        pending = self.reserve()
        observed = []

        def spawn(_runtime_ms):
            self.fail('A denied launch reached spawn')

        with self.staged_exec_peer() as (_, dispatched, drain):
            with pending.exec_server(self.approve, observe_pre_spawn=observed.append) as app:
                with (patch.object(pilot, 'REGISTRY_WAIT_SECONDS', 0), sessions.registry_lock(blocking=False),
                      self.assertRaises(BlockingIOError)):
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
                pending.launch_native_runner(app, lambda _runtime: 'fresh-runner')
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
                pending.launch_native_runner(app, lambda _runtime: 'fresh-runner')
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
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Started after admin Stop'))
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

        def spawn(_runtime_ms):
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

        def spawn(_runtime_ms):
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
                pending.launch_native_runner(app, lambda _runtime: 'synthetic Runner')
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
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Stopped run opened a host'))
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
                pending.launch_native_runner(app, lambda _runtime: 'synthetic Runner')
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
                pending.launch_native_runner(app, lambda _runtime: 'synthetic Runner')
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
                pending.launch_native_runner(app, lambda _runtime: 'synthetic Runner')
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
                    pending.launch_native_runner(app, lambda _runtime: self.fail('Revoked grant allowed host launch'))
        self.assertEqual(pilot.read_settlement(RUN, SID)['outcome'], 'revoked')
