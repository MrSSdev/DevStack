"""Restart evidence for a previously idle native Paperclip project."""

from contextlib import nullcontext
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_admin as admin
import paperclip_projects as flow
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions
import project_registered_executor as executor
import project_isolation_preflight as preflight
from project_access import fingerprint


PROJECT, SID, GENERATION, REVISION = (char * 32 for char in '1234')
REMOTE = '10000000-0000-4000-8000-000000000001'
BOOT = '10000000-0000-4000-8000-000000000002'
NEXT_BOOT = '10000000-0000-4000-8000-000000000003'


class RestartEvidence(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = work / 'sessions'
        self.policy = {'projects': {REMOTE: PROJECT}, 'project_revisions': {REMOTE: REVISION},
                       'company_id': REMOTE, 'native_environment_id': NEXT_BOOT,
                       'late_write_issue_ids': [], 'api_cert_sha256': 'd' * 64, 'api_port': 3443}
        self.enterContext(patch.object(pilot, 'load_policy', return_value=self.policy))
        self.enterContext(patch.object(sessions, 'SESSION_STATE', self.base))
        self.enterContext(patch.object(sessions, 'PERMITS', work / 'permits'))
        self.enterContext(patch.object(sessions, 'RUNTIME', work))
        # Exercise the actual journal, cap files, reader locks and renames as an ordinary user.
        self.enterContext(patch.object(sessions, 'private_directory', side_effect=lambda path: path.lstat()))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=lambda path, limit:
                                       os.open(path, os.O_RDONLY | os.O_NOFOLLOW)))
        self.enterContext(patch.object(sessions, 'read_control_json', side_effect=lambda path:
                                       json.loads(path.read_bytes())))
        self.enterContext(patch.object(sessions, 'resource_units', return_value=set()))
        self.enterContext(patch.object(sessions.DurableSession, 'observe', return_value=('absent', None)))
        self.enterContext(patch.object(sessions.DurableSession, 'identity', return_value=[802, 803]))
        self.enterContext(patch.object(sessions, 'wait_for_cleanup'))
        self.owner = self.enterContext(patch.object(admin, 'owner_settled', return_value=True))
        self.boot = self.enterContext(patch.object(sessions, 'current_boot_id', return_value=BOOT))

        request = {'schema': 1, 'project_id': PROJECT, 'session_id': SID, 'generation': GENERATION,
                   'agent_id': pilot.AGENT, 'profile': 'developer'}
        binding = {'request': request, 'boot': BOOT, 'path': '/home/developer/projects/demo',
                   'developer': [1000, 1000], 'pilot': [800, 801], 'routing': ['demo.test', False],
                   'invocations': ['a' * 32, 'b' * 32], 'controller': 'c' * 32, 'database_owner': PROJECT,
                   'source': [[1, 2, 3, 4, 5]], 'executor': [sessions.account_name('s', SID), 802, 803],
                   'services': list(caps.NATIVE_ORDER)}
        mapping = caps.project_binding(PROJECT, self.policy)
        journal = sessions.Journal(self.base)
        self.entry = journal.save(SID, {'request': request, 'nonce': '5' * 32, 'state': 'authorized',
                                        'binding': binding, 'paperclip_binding': mapping, 'identity': [802, 803],
                                        'invocation': None, 'reason': None})
        record = sessions.lookup(journal, SID).record
        record.mkdir(mode=0o700)
        (record / 'identity-s.json').touch()
        caps.state_directory().mkdir(mode=0o700)
        self.saved = {'profile': 'developer', 'revision': REVISION, 'binding': mapping,
                      'services': list(caps.NATIVE_ORDER)}
        sessions.replace_private(caps.state_path(PROJECT, '.json'), sessions.encoded(self.saved))
        self.cap = caps.read(PROJECT)
        self.active = caps.activation_receipt('active', self.entry, self.cap, 'f' * 64)
        caps.save_activation(PROJECT, self.active)
        sessions.publish_permit(self.entry)
        self.permit = sessions.permit_path(PROJECT, pilot.AGENT)
        self.journal = sessions.Journal(self.base)
        self.session = sessions.lookup(self.journal, SID)

    def checkpoint(self):
        ended = sessions.checkpoint_restart(self.journal, self.session)
        self.assertEqual((ended['state'], ended['reason']), ('failed', 'controller-restarted'))
        self.assertEqual(sessions.boot_receipts(), [])
        self.journal = sessions.Journal(self.base)
        self.assertIsNone(self.journal.record_for(SID)['binding'])
        return caps.restart_record(PROJECT)

    def test_warm_restart_withdraws_permit_before_publishing_settled_evidence(self):
        self.assertEqual(sessions.restart_candidate(self.session), (self.cap, self.active))
        receipt = self.checkpoint()
        self.assertEqual(receipt['phase'], 'settled')
        self.assertEqual(receipt['checkout'], self.active['checkout'])
        caps.verify_restart(PROJECT, receipt, caps.read(PROJECT), self.journal)
        with self.assertRaises(caps.StaleRevision):
            caps.verify_restart(PROJECT, self.active, self.cap, self.journal)
        self.assertEqual(sessions.boot_receipts(), [])

    def test_cold_restart_requires_absence_of_old_permit(self):
        self.boot.return_value = NEXT_BOOT
        self.assertIsNone(sessions.restart_candidate(self.session))
        self.permit.unlink()
        self.assertEqual(sessions.restart_candidate(self.session), (self.cap, self.active))
        caps.verify_restart(PROJECT, self.checkpoint(), self.cap, self.journal)

    def test_return_to_idle_after_work_keeps_restart_eligibility(self):
        started = {**self.entry, 'state': 'starting'}
        sessions.replace_private(self.permit, sessions.encoded(started))
        self.session.entry = self.journal.save(SID, {**started, 'state': 'running', 'invocation': 'a' * 32})
        self.assertIsNone(sessions.restart_candidate(self.session))
        self.session.output.touch()
        with patch.object(sessions, 'verified_binding'), patch.object(sessions, 'remove_channel'):
            self.assertEqual(sessions.return_to_grant(self.journal, self.session)['state'], 'authorized')
        self.assertEqual(self.checkpoint()['phase'], 'settled')

    def test_optional_policy_error_does_not_interrupt_site_recovery(self):
        with patch.object(admin, 'pilot_policy', side_effect=ValueError):
            self.assertEqual(flow.restart_targets(), {})

    def test_failed_emergency_receipt_removal_still_fences_and_can_be_retried(self):
        with patch.object(caps, 'forget_activation', side_effect=OSError), self.assertRaises(sessions.SessionError):
            sessions.drain_boot_receipts(project=PROJECT)
        self.assertFalse(self.permit.exists())
        self.assertEqual(caps.restart_record(PROJECT), self.active)
        sessions.drain_boot_receipts(project=PROJECT)
        self.assertIsNone(caps.restart_record(PROJECT))

    def test_lost_permit_on_same_boot_keeps_recovery_required(self):
        self.permit.unlink()
        self.assertIsNone(sessions.restart_candidate(self.session))
        ended = sessions.checkpoint_restart(self.journal, self.session)
        self.assertEqual(ended['state'], 'recovery_required')
        self.assertEqual(caps.restart_record(PROJECT), self.active)

    def test_revoke_before_journal_checkpoint_wins_over_restart(self):
        sessions.withdraw(self.permit, self.entry, revoked=True)
        ended = sessions.checkpoint_restart(self.journal, self.session)
        self.assertEqual((ended['state'], ended['reason']), ('finished', 'revoked'))
        self.assertIsNone(caps.restart_record(PROJECT))

    def test_emergency_drain_without_journal_survives_loss_of_boot_receipts(self):
        offline = self.journal.path.rename(self.base.parent / 'offline.json')
        sessions.drain_boot_receipts(project=PROJECT)
        self.assertFalse(self.permit.exists())
        withdrawn, = sessions.boot_receipts()
        self.assertEqual(sessions.read_permit(withdrawn), self.entry)
        withdrawn.unlink()
        self.boot.return_value = NEXT_BOOT
        offline.rename(self.journal.path)
        self.journal = sessions.Journal(self.base)
        self.session = sessions.lookup(self.journal, SID)
        self.assertEqual(self.session.entry['state'], 'authorized')
        self.assertIsNone(sessions.restart_candidate(self.session))
        self.assertIsNone(self.checkpoint())

    def test_revoke_during_hosting_recovery_cancels_settled_decision(self):
        receipt = self.checkpoint()
        sessions.revoke_agent(self.journal, PROJECT, pilot.AGENT)
        self.assertIsNone(caps.restart_record(PROJECT))
        self.assertEqual(caps.read(PROJECT), self.cap)
        with self.assertRaises(caps.StaleRevision):
            caps.verify_restart(PROJECT, receipt, self.cap, self.journal)

    def controller(self):
        def fake(module, name, **kwargs):
            return self.enterContext(patch.object(module, name, **kwargs))

        self.fence = {'revision': '7' * 32, 'mode': 'open'}
        fake(flow.admission, 'read', return_value=self.fence)
        fake(flow.admission, 'OWNER_RECOVERY_WITNESS', new=self.base / 'offline')
        fake(admin, 'require_admin_mode')
        fake(admin, 'mapping_revision', return_value='8' * 64)
        self.board = fake(flow, 'Board').return_value
        self.board.companies.return_value = {REMOTE: {}}
        self.board.projects.return_value = {REMOTE: {}}
        fake(sessions, 'protected_parents')
        fake(preflight, 'protected_control')
        fake(sessions, 'native_registry_lock', return_value=nullcontext())
        fake(sessions, 'update_read_lock', new=nullcontext)
        fake(sessions, 'Journal', return_value=self.journal)
        fake(sessions, 'require_backend')
        fake(sessions, 'audit_reservations')
        fake(sessions, 'credentials_in_use', return_value=False)
        fake(sessions, 'installed_core').return_value.managed_services.action_pending.return_value = False
        fake(sessions, 'current_registration').return_value.database_owner = PROJECT
        fake(caps, 'require_project')
        self.database = fake(caps, 'require_database')
        fake(caps, 'require_dependencies', return_value=nullcontext())
        self.stamp = fake(caps, 'checkout_stamp', return_value=self.active['checkout'])

        def enroll(worker, **kwargs):
            binding = dict(self.entry['binding'], request=worker.request(), boot=self.boot(),
                           executor=[sessions.account_name('s', worker.session_id), 806, 807])
            binding.pop('services')
            return binding, None, None

        def identity(record, sid, number):
            (record / 'identity-s.json').touch()
            return {'uid': 806, 'gid': 807}

        fake(sessions, 'verified_binding', side_effect=enroll)
        fake(sessions, 'provision_registered_session', side_effect=identity)

    def test_controller_rechecks_then_issues_one_idle_generation_without_replay(self):
        receipt = self.checkpoint()
        self.controller()
        command = ['restore-paperclip-project-grant', PROJECT, receipt['digest']]
        self.assertEqual(flow.restart_targets(), {PROJECT: (receipt['digest'], 0)})
        self.fence['mode'] = 'off'
        with self.assertRaises(sessions.SessionError):
            sessions.main(command)
        self.board.authorize.assert_not_called()
        self.fence['mode'] = 'open'
        self.database.side_effect = ValueError('not ready')
        with self.assertRaises(sessions.SessionError):
            sessions.main(command)
        self.assertEqual(caps.restart_record(PROJECT), receipt)
        self.assertFalse(sessions.boot_receipts())
        self.database.side_effect = None
        self.assertEqual(sessions.main(command)['grant'], 'authorized')
        self.board.projects.assert_called_with(REMOTE)
        self.board.create.assert_not_called()
        new = sessions.read_permit(self.permit)
        self.assertEqual(new['state'], 'authorized')
        self.assertIsNone(new['invocation'])
        self.assertNotEqual(new['request']['generation'], GENERATION)
        self.assertNotEqual(new['request']['session_id'], SID)
        self.assertEqual(new['request']['profile'], self.cap['profile'])
        self.assertEqual(new['binding']['services'], self.cap['services'])
        self.assertEqual(caps.read(PROJECT), self.cap)
        self.assertEqual(caps.restart_record(PROJECT), caps.activation_receipt(
            'active', new, self.cap, receipt['checkout']))
        with self.assertRaises(SystemExit) as stale:
            sessions.main(command)
        self.assertEqual(stale.exception.code, sessions.PAPERCLIP_CAP_STALE_EXIT)
        self.assertEqual(sessions.read_permit(self.permit), new)
        self.assertEqual(len(self.journal.records), 2)

    def test_explicit_read_only_then_restart_never_inherits_developer_services(self):
        self.checkpoint()
        sessions.revoke_agent(self.journal, PROJECT, pilot.AGENT)
        self.controller()
        saved = dict(self.saved, profile='read-only', services=[], revision='e' * 32)
        sessions.replace_private(caps.state_path(PROJECT, '.json'), sessions.encoded(saved))
        sessions.activate_paperclip_grant(PROJECT, saved['revision'], self.fence['revision'], 'read-only')
        initial = sessions.read_permit(self.permit)
        self.session = sessions.lookup(self.journal, initial['request']['session_id'])
        sessions.checkpoint_restart(self.journal, self.session)
        receipt = caps.restart_record(PROJECT)
        sessions.main(['restore-paperclip-project-grant', PROJECT, receipt['digest']])
        permit = sessions.read_permit(self.permit)
        self.assertEqual(permit['request']['profile'], 'read-only')
        self.assertNotIn('services', permit['binding'])
        self.assertNotEqual(initial['request']['generation'], permit['request']['generation'])
        self.database.assert_not_called()

    def test_remote_disappearance_and_changed_checkout_do_not_issue(self):
        receipt = self.checkpoint()
        self.controller()
        command = ['restore-paperclip-project-grant', PROJECT, receipt['digest']]
        self.board.projects.return_value = {}
        with self.assertRaises(SystemExit) as stale:
            sessions.main(command)
        self.assertEqual(stale.exception.code, sessions.PAPERCLIP_CAP_STALE_EXIT)
        self.board.projects.return_value = {REMOTE: {}}
        self.stamp.return_value = '0' * 64
        with self.assertRaises(sessions.SessionError):
            sessions.main(command)
        self.assertIsNone(caps.restart_record(PROJECT))
        self.assertFalse(sessions.boot_receipts())

    def test_startup_rotation_and_revocation_while_gate_closed(self):
        other = '9' * 32
        receipt = self.checkpoint()
        self.policy['projects'][BOOT] = other
        self.assertEqual(set(flow.restart_targets()), {PROJECT})
        caps.save_activation(other, dict(receipt, digest='1' * 64))
        pending = flow.restart_targets()
        with (patch.object(flow.admission, 'require_open') as gate,
              patch.object(sessions, 'run') as invoke):
            gate.side_effect = ValueError('blocked')
            flow.restore_one(pending)
            invoke.assert_not_called()
            gate.side_effect = None
            invoke.return_value.returncode = 1
            flow.restore_one(pending)
            self.assertEqual(invoke.call_args.args[0][-2], PROJECT)
            caps.forget_activation(other)
            flow.restore_one(pending)
            invoke.assert_called_once()
            self.assertEqual(list(pending), [PROJECT])

    def test_missing_or_unreadable_receipt_cannot_prevent_mandatory_stop(self):
        caps.forget_activation(PROJECT)
        self.assertIsNone(sessions.restart_candidate(self.session))
        path = caps.state_path(PROJECT, '.restart')
        path.write_bytes(b'{')
        ended = sessions.checkpoint_restart(self.journal, self.session)
        self.assertEqual(ended['reason'], 'controller-restarted')
        self.assertFalse(self.permit.exists())
        self.assertEqual(path.read_bytes(), b'{')

    def test_interrupted_or_unconfirmed_work_is_not_idle(self):
        marker = self.session.record / 'paperclip-pc01.json'
        marker.write_bytes(sessions.encoded({'run_id': REMOTE, 'mode': 'probe', 'deadline': 1}))
        self.assertIsNone(sessions.restart_candidate(self.session))
        marker.unlink()
        self.session.output.touch()
        self.assertIsNone(sessions.restart_candidate(self.session))
        self.session.output.unlink()
        (sessions.RUNTIME / self.session.runtime_directory).mkdir()
        self.assertIsNone(sessions.restart_candidate(self.session))

    def test_changed_mapping_before_stop_cannot_settle_the_old_decision(self):
        self.policy['project_revisions'][REMOTE] = '6' * 32
        self.assertIsNone(sessions.restart_candidate(self.session))
        self.assertEqual(self.checkpoint(), self.active)

    def test_settled_evidence_cannot_authorize_new_scope_or_unconfirmed_cleanup(self):
        receipt = self.checkpoint()
        for change in ({'revision': '6' * 32}, {'services': []}, {'draining': True}, {'binding': '7' * 64}):
            with self.subTest(change=change), self.assertRaises(caps.StaleRevision):
                caps.verify_restart(PROJECT, receipt, {**self.cap, **change}, self.journal)
        self.owner.return_value = False
        with self.assertRaisesRegex(ValueError, 'confirmed session cleanup'):
            caps.verify_restart(PROJECT, receipt, self.cap, self.journal)
        self.owner.return_value = True
        old = self.journal.record_for(SID)
        self.journal.save(SID, {**old, 'identity': [804, 805]})
        with self.assertRaises(caps.StaleRevision):
            caps.verify_restart(PROJECT, receipt, self.cap, sessions.Journal(self.base))


class CheckoutStamp(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(executor, 'SOURCE_HOME', home))
        self.root = home / 'developer/projects/demo'
        self.root.mkdir(mode=0o700, parents=True)
        self.registration = executor.Registration(self.root, (os.getuid(), os.getgid()), (800, 801),
                                                  ('demo.test', False), ('a' * 32, 'b' * 32), PROJECT)
        self.binding = {'path': str(self.root), 'source': [list(fingerprint(self.root.stat())[:5])],
                        'developer': list(self.registration.developer), 'pilot': [800, 801],
                        'routing': ['demo.test', False], 'database_owner': PROJECT}

    def test_edits_and_restarted_hosting_keep_stamp_but_replaced_checkout_does_not(self):
        stamp = caps.checkout_stamp(self.registration, self.binding)
        (self.root / 'src').mkdir()
        (self.root / 'src/test.php').write_text('<?php')
        restarted = replace(self.registration, invocations=('c' * 32, 'd' * 32))
        self.assertEqual(caps.checkout_stamp(restarted), stamp)
        self.root.rename(self.root.with_suffix('.previous'))
        self.root.mkdir(mode=0o700)
        self.assertNotEqual(caps.checkout_stamp(restarted), stamp)
        with self.assertRaisesRegex(ValueError, 'checkout changed'):
            caps.checkout_stamp(restarted, self.binding)

    def test_identity_change_and_missing_birth_time(self):
        stamp = caps.checkout_stamp(self.registration)
        for change in ({'pilot': (802, 803)}, {'routing': ('other.test', False)}, {'database_owner': None}):
            changed = replace(self.registration, **change)
            with self.subTest(change=change):
                self.assertNotEqual(caps.checkout_stamp(changed), stamp)
                with self.assertRaisesRegex(ValueError, 'checkout changed'):
                    caps.checkout_stamp(changed, self.binding)
        with patch.object(caps.subprocess, 'run') as stat:
            stat.return_value.stdout = '-\n'
            with self.assertRaisesRegex(ValueError, 'identity unavailable'):
                caps.checkout_stamp(self.registration)


if __name__ == '__main__':
    unittest.main()
