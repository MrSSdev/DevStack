from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_executor_sessions as sessions
import project_registered_executor as registered_executor
import local_ai

PROJECT, SID, GENERATION, NONCE, INVOCATION = (n * 32 for n in '12345')


def reservation(project=PROJECT, session=SID, generation=GENERATION):
    return {'request': {'schema': 1, 'project_id': project, 'session_id': session,
                        'agent_id': 'admin-proof', 'generation': generation,
                        'profile': sessions.PROFILE},
            'nonce': NONCE, 'state': 'reserved', 'binding': None, 'identity': None,
            'invocation': None, 'reason': None}


def starting():
    record = reservation()
    binding = {'request': record['request'], 'path': '/home/developer/projects/executor-accept-a',
               'boot': '12345678-1234-1234-1234-123456789abc', 'source': [[1] * 8 for _ in range(3)],
               'developer': [1000, 1000], 'pilot': [801, 801], 'routing': ['a.test', False],
               'executor': [sessions.account_name('s', SID), 802, 803],
               'invocations': ['a' * 32, 'b' * 32]}
    return {**record, 'state': 'starting', 'binding': binding, 'identity': [802, 803]}


def authorized(sid=SID, project=PROJECT, agent='admin-proof', generation=GENERATION):
    entry = starting()
    entry['state'] = 'authorized'
    entry['request'].update(profile='read-only', session_id=sid, project_id=project,
                            agent_id=agent, generation=generation)
    entry['binding'].update(source=[[1, 2, 3, 4, 5]], controller=INVOCATION,
                            executor=[sessions.account_name('s', sid), *entry['identity']])
    return entry


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'executor-sessions'
        # Exercise real writes and replacement without assigning root ownership
        # on a developer's workstation. Permissions are exercised separately.
        self.enterContext(patch.object(sessions, 'private_directory'))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=lambda path, max_: (
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW))))
        self.enterContext(patch.object(sessions, 'read_control_json',
                                       side_effect=lambda path: json.loads(path.read_text())))
        self.enterContext(patch.object(sessions, 'PERMITS', Path(tmp.name) / 'permits'))
        self.journal = sessions.Journal(self.base)

    def test_reservation_atomically_survives_failed_transition(self):
        self.journal.save(SID, reservation())
        previous = self.journal.path.read_bytes()
        self.assertEqual(self.journal.path.stat().st_mode & 0o777, 0o600)
        with patch.object(sessions.os, 'replace', side_effect=OSError('interrupted before rename')):
            with self.assertRaises(OSError):
                self.journal.save(SID, starting())
        self.assertEqual(self.journal.path.read_bytes(), previous)
        self.assertEqual(sessions.Journal(self.base).records[SID]['state'], 'reserved')
        self.assertEqual(list(self.base.iterdir()), [self.journal.path])

    def test_corrupt_unknown_and_duplicate_journals_are_not_replaced(self):
        self.base.mkdir()
        path = self.journal.path
        for bad in ('{garbled', '{"schema":2,"records":{}}',
                    json.dumps({'schema': 1, 'records': {
                        SID: reservation(), NONCE: reservation(session=NONCE)}})):
            path.write_text(bad)
            with self.assertRaisesRegex(sessions.SessionError, 'administrator recovery'):
                sessions.Journal(self.base)
            self.assertEqual(path.read_text(), bad)
        path.unlink()
        with self.assertRaises(sessions.SessionError):
            sessions.Journal(self.base)

    def test_missing_journal_fences_scoped_then_global_boot_receipts(self):
        original = sessions.Journal
        entries = [authorized(), authorized(NONCE, agent='second'), authorized(PROJECT, project=NONCE)]
        for entry in entries:
            sessions.publish_permit(entry)
        paths = [sessions.permit_path(e['request']['project_id'], e['request']['agent_id']) for e in entries]
        with patch.object(sessions, 'Journal', side_effect=lambda: original(self.base)), \
             patch.object(sessions, 'drain_known') as drain, patch.object(sessions, 'wait_for_cleanup'):
            with self.assertRaisesRegex(sessions.SessionError, 'journal missing'):
                sessions.reconcile(project_id=PROJECT, revoke=True)
            self.assertEqual({c.args[0].session_id for c in drain.call_args_list}, {SID, NONCE})
            self.assertEqual([p.exists() for p in paths], [False, False, True])
            with self.assertRaisesRegex(sessions.SessionError, 'journal missing'):
                sessions.assert_idle()
            with self.assertRaisesRegex(sessions.SessionError, 'journal missing'):
                sessions.reconcile()
            self.assertTrue(all(p.with_suffix('.withdrawn').exists() for p in paths))
            with self.assertRaisesRegex(sessions.SessionError, 'journal missing'):
                sessions.reconcile(restart=True)
        self.assertFalse(self.base.exists())

    def test_stop_by_id_uses_exact_boot_receipt_on_unreadable_journal(self):
        first, other = authorized(), authorized(NONCE, project=NONCE)
        for entry in (first, other):
            sessions.publish_permit(entry)
        unrelated = sessions.permit_path(NONCE, 'admin-proof')
        original = unrelated.read_bytes()
        with patch.object(sessions, 'registry_lock', return_value=nullcontext()), \
             patch.object(sessions, 'Journal', side_effect=PermissionError('unreadable')), \
             patch.object(sessions, 'drain_known') as drain, patch.object(sessions, 'wait_for_cleanup'):
            with self.assertRaises(PermissionError):
                sessions.main(['stop', PROJECT])
            drain.assert_not_called()
            with self.assertRaises(PermissionError):
                sessions.main(['stop', SID])
            self.assertEqual([call.args[0].session_id for call in drain.call_args_list], [SID])
        self.assertEqual(unrelated.read_bytes(), original)
        self.assertFalse(sessions.permit_path(PROJECT, 'admin-proof').exists())

    def test_unrecognized_evidence_survives_recovery_and_drain_survives_fence_error(self):
        entry = authorized()
        sessions.publish_permit(entry)
        unknown = sessions.PERMITS / 'unknown'
        unknown.write_text('ordinary unrelated fixture')
        with patch.object(sessions, 'withdraw', side_effect=OSError('boot store read-only')), \
             patch.object(sessions, 'drain_known') as drain, patch.object(sessions, 'wait_for_cleanup'):
            with self.assertRaisesRegex(sessions.SessionError, 'permission cleanup'):
                sessions.drain_boot_receipts(sid=SID)
        self.assertEqual([call.args[0].session_id for call in drain.call_args_list], [SID])
        self.assertEqual(unknown.read_text(), 'ordinary unrelated fixture')

    def test_withdrawal_preserves_an_occupied_unknown_receipt(self):
        entry = authorized()
        sessions.publish_permit(entry)
        active = sessions.permit_path(PROJECT, 'admin-proof')
        unknown = active.with_suffix('.withdrawn')
        unknown.write_text('unrelated fixture')
        with patch.object(sessions, 'drain_and_confirm') as drain:
            with self.assertRaisesRegex(sessions.SessionError, 'permission cleanup'):
                sessions.drain_boot_receipts(sid=SID)
        self.assertEqual([call.args[0].session_id for call in drain.call_args_list], [SID])
        self.assertFalse(active.exists())
        self.assertEqual(unknown.read_text(), 'unrelated fixture')
        retained, = set(sessions.boot_receipts()) - {unknown}
        self.assertEqual(sessions.read_permit(retained), entry)

    def test_busy_periodic_registry_does_not_revoke_a_healthy_grant(self):
        entry = authorized()
        sessions.publish_permit(entry)
        path = sessions.permit_path(PROJECT, 'admin-proof')
        original = path.read_bytes()
        with patch.object(sessions, 'registry_lock', side_effect=BlockingIOError()), \
             patch.object(sessions, 'drain_known') as drain, self.assertRaises(BlockingIOError):
            with sessions.recovery_registry_lock(blocking=False):
                self.fail('Periodic observer entered a busy registry')
        self.assertEqual(path.read_bytes(), original)
        drain.assert_not_called()

    def test_retry_requires_matching_withdrawn_reader_before_terminal_receipt(self):
        entry = authorized()
        sibling = authorized(NONCE, project=NONCE, generation=NONCE)
        self.journal.save(SID, entry)
        session = sessions.lookup(self.journal, SID)
        session.record.mkdir()
        (session.record / 'identity-s.json').touch()
        sessions.publish_permit(entry)
        sessions.publish_permit(sibling)
        permit = sessions.permit_path(PROJECT, 'admin-proof')
        sibling_path = sessions.permit_path(NONCE, 'admin-proof')
        retained = permit.with_suffix('.withdrawn')
        def stop():
            return sessions.stop(self.journal, sessions.lookup(self.journal, SID))['state']
        with patch.object(sessions, 'drain_known'), patch.object(sessions, 'wait_for_cleanup'), \
             patch.object(sessions, 'current_boot_id', return_value=entry['binding']['boot']), \
             patch.object(sessions.DurableSession, 'identity', return_value=entry['identity']):
            with patch.object(sessions, 'wait_response_reader', side_effect=sessions.SessionError('reader busy')) as wait:
                for _ in range(2):
                    self.assertEqual(stop(), 'recovery_required')
                    self.assertEqual(sessions.read_permit(retained), entry)
                self.assertEqual([call.args[0] for call in wait.call_args_list], [retained, retained])
            original = retained.read_bytes()
            retained.unlink()
            self.assertEqual(stop(), 'recovery_required')
            retained.write_text(json.dumps({**entry, 'nonce': INVOCATION}))
            self.assertEqual(stop(), 'recovery_required')
            self.assertTrue(retained.exists())
            retained.write_bytes(original)
            alternate = retained.with_name(SID + '.fixture.withdrawn')
            alternate.write_bytes(original)
            self.assertEqual(stop(), 'recovery_required')
            retained.unlink()
            self.assertEqual(stop(), 'finished')
            self.assertFalse(alternate.exists())
        self.assertEqual(sessions.read_permit(sibling_path), sibling)

    def test_bound_grant_requires_reader_evidence_from_first_stop_or_periodic_observation(self):
        entry = authorized()
        sibling = authorized(NONCE, project=NONCE, generation=NONCE)
        self.journal.save(NONCE, sibling)
        sessions.publish_permit(sibling)
        sibling_path = sessions.permit_path(NONCE, 'admin-proof')
        sibling_bytes = sibling_path.read_bytes()
        self.journal.save(SID, entry)
        record = sessions.lookup(self.journal, SID).record
        record.mkdir()
        (record / 'identity-s.json').touch()
        with patch.object(sessions, 'drain_known'), patch.object(sessions, 'wait_for_cleanup'), \
             patch.object(sessions.DurableSession, 'identity', return_value=entry['identity']), \
             patch.object(sessions, 'current_boot_id', return_value=entry['binding']['boot']):
            for state in ('authorized', 'starting', 'running', 'stopping', 'recovery_required'):
                with self.subTest(state=state):
                    original = {**entry, 'state': state, 'invocation': INVOCATION if state == 'running' else None,
                                'reason': 'cleanup-unconfirmed' if state == 'recovery_required' else None}
                    self.journal.save(SID, original)
                    outcome = sessions.stop(self.journal, sessions.lookup(self.journal, SID))
                    self.assertEqual((outcome['state'], outcome['reason']), ('recovery_required', 'cleanup-unconfirmed'))
                    self.assertEqual(self.journal.record_for(SID)['binding'], entry['binding'])

            self.journal.save(SID, entry)
            with patch.object(sessions, 'Journal', return_value=self.journal), \
                 self.assertRaisesRegex(sessions.SessionError, 'administrator recovery: ' + SID):
                sessions.reconcile(project_id=PROJECT)
            self.assertEqual(self.journal.record_for(SID), {**entry, 'state': 'recovery_required',
                                                          'reason': 'cleanup-unconfirmed'})
            self.assertEqual(self.journal.record_for(NONCE), sibling)
            self.assertEqual(sibling_path.read_bytes(), sibling_bytes)

            reserved_id = 'a' * 32
            unbound = reservation(session=reserved_id, generation=reserved_id)
            unbound['request']['profile'] = 'read-only'
            self.journal.save(reserved_id, unbound)
            with patch.object(sessions, 'exists', return_value=False):
                reserved = sessions.lookup(self.journal, reserved_id)
                self.assertEqual(sessions.stop(self.journal, reserved)['state'], 'finished')

    def test_missing_reader_after_boot_change_requires_proven_absence(self):
        entry = authorized()
        self.journal.save(SID, {**entry, 'state': 'recovery_required', 'reason': 'cleanup-unconfirmed'})
        session = sessions.lookup(self.journal, SID)
        session.record.mkdir()
        (session.record / 'identity-s.json').touch()
        boot = self.base.parent / 'boot-id'
        def stop():
            return sessions.stop(self.journal, sessions.lookup(self.journal, SID))['state']
        with patch.object(registered_executor, 'BOOT', boot), patch.object(sessions, 'drain_known'), \
             patch.object(sessions, 'wait_for_cleanup') as cleanup, patch.object(sessions, 'resource_units') as units, \
             patch.object(sessions.DurableSession, 'identity', return_value=entry['identity']):
            for value in (None, '', 'unknown', '00000000-0000-0000-0000-000000000000', entry['binding']['boot']):
                if value is not None:
                    boot.write_text(value)
                self.assertEqual(stop(), 'recovery_required')
            units.assert_not_called()
            boot.write_text('88888888-1111-4111-8111-111111111111')
            cleanup.side_effect = sessions.CleanupPending('credentials-still-in-use')
            self.assertEqual(stop(), 'recovery_required')
            units.assert_not_called()
            cleanup.side_effect = None
            units.side_effect = OSError('inventory unavailable')
            self.assertEqual(stop(), 'recovery_required')
            units.side_effect = None
            for remaining in (session.unit, sessions.BROWSER_PREFIX + SID + '.service'):
                units.return_value = {remaining}
                self.assertEqual(stop(), 'recovery_required')
            units.return_value = {sessions.UNIT_PREFIX + NONCE + '.service'}
            self.assertEqual(stop(), 'finished')
            self.assertEqual(cleanup.call_args.args[1], entry['identity'])

    def test_response_cancel_storage_failure_leaves_grants_and_sibling_intact(self):
        entry = authorized(agent=local_ai.AGENT)
        sibling = authorized(NONCE, project=NONCE, generation=NONCE)
        sibling['identity'] = [804, 805]
        sibling['binding']['executor'] = [sessions.account_name('s', NONCE), *sibling['identity']]
        for record in (entry, sibling):
            self.journal.save(record['request']['session_id'], record)
            sessions.publish_permit(record)
        files = [self.journal.path, *sessions.boot_receipts()]
        before = [path.read_bytes() for path in files]
        adapter = local_ai.LocalAI(dict)
        response = local_ai.Response(Mock(), entry['request'])
        adapter.responses[SID] = response
        data = {'project': PROJECT, 'session': SID, 'response': response.id}
        with patch.object(sessions, 'SESSION_STATE', self.base), \
             patch.object(sessions, 'drain_boot_receipts', side_effect=AssertionError('unexpected withdrawal')), \
             patch.object(sessions, 'registry_lock', side_effect=OSError('registry unavailable')) as lock:
            with self.assertRaises(OSError):
                adapter.cancel(data)
            lock.side_effect = lambda: nullcontext()
            with patch.object(local_ai, 'read_control_json', side_effect=OSError('journal unavailable')), \
                 self.assertRaises(OSError):
                adapter.cancel(data)
            response.call.cancel.assert_not_called()
            self.assertEqual([path.read_bytes() for path in files], before)
            response.finished.set()
            with patch.object(local_ai, 'read_control_json', side_effect=sessions.read_control_json):
                self.assertEqual(adapter.cancel(data)['state'], 'cancelled')
            response.call.cancel.assert_called_once()
            self.assertEqual([path.read_bytes() for path in files], before)

    def test_replay_and_tuple_conflict_preserve_live_successor(self):
        prior = authorized()
        prior.update(state='finished', reason='revoked', binding=None)
        self.journal.save(SID, prior)
        successor = authorized(NONCE, generation=NONCE)
        self.journal.save(NONCE, successor)
        sessions.publish_permit(successor)
        path = sessions.permit_path(PROJECT, 'admin-proof')
        before = (path.read_bytes(), self.journal.path.read_bytes())
        with patch.object(sessions, 'registry_lock', return_value=nullcontext()), \
             patch.object(sessions, 'Journal', return_value=self.journal), \
             patch.object(sessions, 'replacement') as replace, patch.object(sessions, 'update_read_lock') as guard:
            self.assertEqual(sessions.main(['grant', 'read-only', PROJECT, GENERATION, 'admin-proof']),
                             sessions.result(prior))
            with self.assertRaisesRegex(sessions.SessionError, 'another request'):
                sessions.main(['grant', 'developer', PROJECT, GENERATION, 'admin-proof'])
            replace.assert_not_called()
            guard.assert_not_called()
        self.assertEqual((path.read_bytes(), self.journal.path.read_bytes()), before)

    def test_service_policy_replay_cannot_replace_the_live_grant(self):
        entry = authorized()
        entry['request']['profile'] = 'developer'
        entry['binding']['services'] = ['browser']
        self.journal.save(SID, entry)
        sessions.publish_permit(entry)
        path = sessions.permit_path(PROJECT, 'admin-proof')
        before = (path.read_bytes(), self.journal.path.read_bytes())
        with patch.object(sessions, 'verified_binding'):
            self.assertEqual(sessions.start(self.journal, PROJECT, GENERATION, 'admin-proof',
                                            profile='developer', services=['browser']), sessions.result(entry))
            for selection in (None, [], ['dependencies'], ['github_write']):
                with self.assertRaises((sessions.SessionError, ValueError)):
                    sessions.start(self.journal, PROJECT, GENERATION, 'admin-proof',
                                   profile='developer', services=selection)
        self.assertEqual((path.read_bytes(), self.journal.path.read_bytes()), before)

    def test_stale_channel_finalizer_does_not_stop_the_next_run(self):
        entry = authorized()
        entry.update(state='running', invocation=INVOCATION)
        self.journal.save(SID, entry)
        session = sessions.lookup(self.journal, SID)
        session.record.mkdir()
        session.output.touch()
        with session.output.open('rb') as prior:
            session.output.unlink()
            session.output.touch()
            with patch.object(sessions, 'stop') as stop, patch.object(sessions, 'return_to_grant') as restore:
                self.assertEqual(sessions.complete_channel(self.journal, session, prior.fileno(), True),
                                 sessions.result(entry))
                stop.assert_not_called()
                restore.assert_not_called()

    def test_file_size_unit_bounds_keep_outer_cap_and_only_extend_native_developer(self):
        from paperclip_codex_fixture import APP_FILE_BYTES
        from paperclip_native_exec import MODE
        from paperclip_pc01 import AGENT, CODEX_MODE, CODEX_SUBSCRIPTION

        small = str(sessions.EXECUTOR_FILE_BYTES)
        developer = str(sessions.DEVELOPER_FILE_BYTES)
        for mode, profile, terminal, expected in (
                (MODE, 'developer', False, f'{small}:{developer}'),
                (MODE, 'read-only', False, small),
                ('probe', 'developer', False, small),
                ('late-write', 'developer', False, small),
                (CODEX_MODE, 'developer', False, f'{small}:{developer}'),
                (CODEX_SUBSCRIPTION, 'read-only', False, f'{small}:{APP_FILE_BYTES}'),
                (None, 'developer', False, small),
                (None, 'developer', True, developer)):
            with self.subTest(mode=mode, profile=profile, terminal=terminal):
                entry = authorized(agent=AGENT if mode else 'test-developer')
                entry['request']['profile'] = profile
                session = sessions.DurableSession(self.base, SID, entry)
                marker = None if mode is None else {
                    'mode': mode, 'deadline': sessions.time.clock_gettime_ns(sessions.time.CLOCK_BOOTTIME) + 10**9,
                }
                with (patch.object(sessions, 'paperclip_run', return_value=marker),
                      patch.object(sessions.os.path, 'lexists', return_value=terminal),
                      patch.object(sessions, 'run') as invoke):
                    session.enqueue()
                args = invoke.call_args.args[0]
                self.assertEqual([arg for arg in args if arg.startswith('--property=LimitFSIZE=')],
                                 ['--property=LimitFSIZE=' + expected])

    def test_native_programmer_resource_budget_does_not_change_runtime_or_owner(self):
        from paperclip_native_exec import MODE
        from paperclip_pc01 import AGENT

        owner = 'devstack-paperclip-native@fixture.service'
        now = 240_000_000_000
        for profile in ('developer', 'read-only'):
            for deadline, runtime in ((None, 'infinity'), (now + 137_000_000_000, '137000ms')):
                with self.subTest(profile=profile, deadline=deadline):
                    entry = authorized(agent=AGENT)
                    entry['request']['profile'] = profile
                    session = sessions.DurableSession(self.base, SID, entry)
                    marker = {'mode': MODE, 'deadline': deadline, 'native_host_fence': True,
                              'native_owner_unit': owner, 'native_owner_invocation': INVOCATION}
                    with (patch.object(sessions, 'paperclip_run', return_value=marker),
                          patch.object(sessions.time, 'clock_gettime_ns', return_value=now),
                          patch('paperclip_native_lifetime.verify_lifetime_owner') as verify_owner,
                          patch.object(sessions, 'run') as invoke):
                        session.enqueue()
                    verify_owner.assert_called_once_with(owner, INVOCATION)
                    args = invoke.call_args.args[0]
                    self.assertIn('--property=RuntimeMaxSec=' + runtime, args)
                    self.assertIn('--property=BindsTo=' + owner, args)
                    self.assertIn('--property=After=' + owner, args)
                    self.assertIn('--property=KillMode=control-group', args)
                    self.assertNotIn('--property=PrivateNetwork=yes', args)
                    memory, tasks, cpu = ('3G', '512', '200%') if profile == 'developer' else ('256M', '64', '100%')
                    for key, value in (('MemoryMax', memory), ('TasksMax', tasks), ('CPUQuota', cpu)):
                        prefix = '--property=' + key + '='
                        self.assertEqual([arg for arg in args if arg.startswith(prefix)], [prefix + value])

    def test_schema_checks_launch_evidence_and_foreign_ids(self):
        for changes in ({'invocation': INVOCATION}, {'identity': [False, 123]},
                        {'state': 'starting'}, {'state': 'failed', 'reason': 'invented'},
                        {'request': {**reservation()['request'], 'project_id': '../other'}},
                        {'request': {**reservation()['request'], 'session_id': PROJECT}}):
            with self.subTest(changes=changes), self.assertRaises((ValueError, sessions.SessionError)):
                sessions.validate_record(SID, {**reservation(), **changes})
        sessions.validate_record(SID, starting())
        for field, value in (('path', '/home/developer/real-project'), ('source', [[1], [2], [3]]),
                             ('boot', 'other'), ('executor', ['foreign', 802, 803])):
            record = starting()
            record['binding'][field] = value
            with self.subTest(field=field), self.assertRaises(sessions.SessionError):
                sessions.validate_record(SID, record)

    def test_duplicate_generation_returns_same_receipt_without_launch(self):
        record = {**reservation(), 'state': 'finished', 'reason': 'stopped'}
        self.journal.save(SID, record)
        reloaded = sessions.Journal(self.base)
        with patch.object(sessions, 'current_registration') as register:
            self.assertEqual(sessions.start(reloaded, PROJECT, GENERATION, 'admin-proof'),
                             sessions.result(record))
            with self.assertRaisesRegex(sessions.SessionError, 'another request'):
                sessions.start(reloaded, 'a' * 32, GENERATION, 'admin-proof')
            with self.assertRaisesRegex(sessions.SessionError, 'another request'):
                sessions.start(reloaded, PROJECT, GENERATION, 'admin-proof', profile=sessions.CHECKOUT_RW)
            register.assert_not_called()

    def test_new_checkout_profiles_require_their_own_source_evidence(self):
        for profile in sessions.CHECKOUT_PROFILES:
            record = starting()
            record['request']['profile'] = profile
            with self.assertRaises(sessions.SessionError):
                sessions.validate_record(SID, record)
            record['binding']['source'] = [[1, 2, 3, 4, 5]]
            with self.subTest(profile=profile):
                self.journal.save(SID, record)
                self.assertEqual(sessions.Journal(self.base).records[SID], record)
            record['request']['profile'] = sessions.PROFILE
            with self.assertRaises(sessions.SessionError):
                sessions.validate_record(SID, record)


    def test_hot_journal_rotates_at_capacity_and_retains_replay_protection(self):
        with patch.object(sessions, 'confirm_cleanup'), patch.object(sessions, 'exists', return_value=False):
            for n in range(sessions.MAX_RESERVATIONS + 3):
                sid, gen = (format(v, '032x') for v in (n, n + 1000))
                self.journal.make_room()
                self.journal.save(sid, {**reservation(session=sid, generation=gen),
                                        'state': 'finished', 'reason': 'revoked'})
        loaded = sessions.Journal(self.base)
        self.assertEqual(len(loaded.hot), sessions.MAX_RESERVATIONS)
        self.assertEqual(loaded.records, self.journal.records)
        first = loaded.record_for('0' * 32)
        with patch.object(sessions, 'current_registration') as register:
            self.assertEqual(sessions.start(loaded, PROJECT, first['request']['generation'], 'admin-proof'),
                             sessions.result(first))
            register.assert_not_called()
        loaded.index.unlink()
        with self.assertRaisesRegex(sessions.SessionError, 'administrator recovery'):
            sessions.Journal(self.base)

    def test_retirement_skips_a_busy_terminal_session_under_pressure(self):
        with patch.object(sessions, 'MAX_RESERVATIONS', 2):
            for sid in (SID, NONCE):
                self.journal.save(sid, {**reservation(session=sid, generation=sid),
                                        'state': 'finished', 'reason': 'stopped'})
            with patch.object(sessions, 'exists', return_value=False), patch.object(
                    sessions, 'confirm_cleanup', side_effect=[sessions.CleanupPending('runtime-still-present'), None]):
                self.journal.make_room()
            self.assertEqual(list(self.journal.hot), [SID])
            self.assertEqual(sessions.Journal(self.base).record_for(NONCE)['reason'], 'stopped')

    def test_closing_chat_retains_terminal_receipt_outside_the_legacy_hot_journal(self):
        import paperclip_maintenance as maintenance
        import paperclip_pc01
        row = reservation(project=None)
        row['request'].update(profile='read-only', agent_id=paperclip_pc01.AGENT)
        row.update(state='finished', reason='revoked', paperclip_binding='a' * 64)
        self.journal.save(SID, row)
        with patch.object(sessions, 'confirm_cleanup'), patch.object(sessions, 'exists', return_value=False):
            maintenance.close_chat(self.journal, {'mode': 'draining', 'targets': []})
        reloaded = sessions.Journal(self.base)
        self.assertEqual(reloaded.hot, {})
        self.assertEqual(reloaded.record_for(SID), row)
        with self.assertRaises(sessions.SessionError):
            reloaded.save(SID, row)

    def test_interrupted_archive_before_checkpoint_can_be_retried(self):
        entry = self.journal.save(SID, {**reservation(), 'state': 'finished', 'reason': 'stopped'})
        self.journal.ensure_index()
        with patch.object(sessions, 'confirm_cleanup'), patch.object(sessions, 'exists', return_value=False):
            with patch.object(self.journal, 'commit', side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):
                    self.journal.retire(sessions.lookup(self.journal, SID))
            reloaded = sessions.Journal(self.base)
            self.assertEqual(reloaded.hot[SID], entry)
            reloaded.retire(sessions.lookup(reloaded, SID))
            self.assertEqual(sessions.Journal(self.base).record_for(SID), entry)
            with reloaded.database() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM receipts').fetchone(), (1,))

    def test_legacy_linked_history_migrates_and_stale_index_is_refused(self):
        legacy = {**reservation(), 'state': 'finished', 'reason': 'revoked'}
        data = sessions.encoded({'previous': None, 'records': {SID: legacy}})
        anchor = sessions.hashlib.sha256(data).hexdigest()
        self.base.mkdir(mode=0o700)
        (self.base / ('retired-' + anchor + '.json')).write_bytes(data)
        (self.base / ('session-' + SID)).mkdir()
        self.journal.path.write_bytes(sessions.encoded({'schema': 2, 'archive': anchor, 'records': {}}))
        migrated = sessions.Journal(self.base)
        migrated.ensure_index()
        snapshot = migrated.index.read_bytes()
        self.assertEqual(sessions.Journal(self.base).record_for(SID), legacy)
        self.assertTrue((self.base / 'retained' / ('session-' + SID)).is_dir())
        entry = migrated.save(NONCE, {**reservation(session=NONCE, generation=NONCE),
                                      'state': 'finished', 'reason': 'stopped'})
        with patch.object(sessions, 'confirm_cleanup'), patch.object(sessions, 'exists', return_value=False):
            migrated.retire(sessions.DurableSession(self.base, NONCE, entry))
        migrated.index.write_bytes(snapshot)
        with self.assertRaisesRegex(sessions.SessionError, 'administrator recovery'):
            sessions.Journal(self.base)

    def test_interrupted_catalog_publication_recovers_and_refuses_legacy_rewind(self):
        self.journal.save(SID, reservation())
        original = self.journal.path.read_bytes()
        with patch.object(self.journal, 'publish_index', side_effect=OSError('power loss')):
            with self.assertRaises(OSError):
                self.journal.ensure_index()
        self.assertTrue(self.journal.prepared.exists())
        loaded = sessions.Journal(self.base)
        self.assertTrue(loaded.index.exists())
        self.assertFalse(loaded.prepared.exists())
        self.assertEqual(loaded.allocate_number(), sessions.AGENT_FIRST)
        loaded.path.write_bytes(original)
        with self.assertRaisesRegex(sessions.SessionError, 'administrator recovery'):
            sessions.Journal(self.base)

    def test_dedicated_cursor_survives_reopen_and_exhaustion_never_wraps(self):
        self.assertEqual(self.journal.allocate_number(), sessions.AGENT_FIRST)
        reloaded = sessions.Journal(self.base)
        self.assertEqual(reloaded.allocate_number(), sessions.AGENT_FIRST + 1)
        reloaded.next_id = sessions.AGENT_END - 1
        self.assertEqual(reloaded.allocate_number(), sessions.AGENT_END - 1)
        with self.assertRaisesRegex(sessions.SessionError, 'range exhausted'):
            sessions.Journal(self.base).allocate_number()

    def test_authorized_binding_requires_checkout_and_daemon_incarnations(self):
        record = starting()
        record['state'] = 'authorized'
        record['request']['profile'] = 'developer'
        record['binding']['source'] = [[1, 2, 3, 4, 5]]
        with self.assertRaises(sessions.SessionError):
            sessions.validate_record(SID, record)
        record['binding']['controller'] = 'b' * 32
        self.journal.save(SID, record)
        for field, value in [('agent_id', 'other'), ('project_id', NONCE), ('profile', 'read-only'),
                             ('generation', NONCE), ('session_id', NONCE)]:
            request = {**record['request'], field: value}
            args = [request[k] for k in ('session_id', 'project_id', 'generation', 'agent_id', 'profile')]
            with self.subTest(field=field), patch.object(sessions, 'enqueue') as launch:
                with self.assertRaises(sessions.SessionError):
                    sessions.dispatch(self.journal, *args)
                launch.assert_not_called()

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.enterContext(patch.object(sessions, 'PERMITS', self.base / 'permits'))
        self.record = starting()
        self.session = sessions.DurableSession(self.base, SID, self.record)
        self.journal = Mock(base=self.base, records={SID: self.record})
        self.journal.save.side_effect = lambda sid, value: value

    def unit(self, **changes):
        s = self.session
        fields = {
            'Id': s.unit, 'LoadState': 'loaded', 'ActiveState': 'active',
            'Transient': 'yes', 'User': '', 'Description': s.description, 'DropInPaths': '',
            'ExecStart': '{ path=/usr/bin/python3 ; argv[]=' + ' '.join(s.launch_command())
                         + ' ; ignore_errors=no ; start_time=[...] ; stop_time=[n/a] ; pid=100 ; code=(null) ; status=0/0 }',
            'FragmentPath': '/run/systemd/transient/' + s.unit,
            'ControlGroup': s.cgroup, 'InvocationID': INVOCATION, 'RuntimeDirectory': s.runtime_directory,
            'KillMode': 'control-group', 'Restart': 'no', 'NoNewPrivileges': 'yes', 'PrivateMounts': 'yes',
        }
        return SimpleNamespace(returncode=0, stdout='\n'.join(
            key + '=' + value for key, value in {**fields, **changes}.items()))

    def test_ownership_requires_command_namespace_and_invocation(self):
        self.session.entry = {**self.record, 'invocation': INVOCATION}
        with patch.object(sessions, 'run', return_value=self.unit()):
            self.assertEqual(self.session.observe(), ('active', INVOCATION))
        for change in ({'ExecStart': '{ path=/bin/sleep ; argv[]=/bin/sleep 10 }'},
                       {'ControlGroup': '/unrelated'}, {'InvocationID': 'f' * 32},
                       {'DropInPaths': '/unrelated'}, {'RuntimeDirectory': 'other'},
                       {'PrivateMounts': 'no'}, {'KillMode': 'process'}):
            with self.subTest(change=change), patch.object(sessions, 'run',
                                                          return_value=self.unit(**change)):
                with self.assertRaisesRegex(sessions.SessionError, 'Foreign or ambiguous'):
                    self.session.observe()

    def test_acceptance_is_not_ready_until_verified_proof(self):
        self.session.entry = {**self.record, 'invocation': INVOCATION}
        with patch.object(self.session, 'observe', return_value=('active', INVOCATION)), \
             patch.object(sessions, 'verified_binding'), \
             patch.object(self.session, 'proof', side_effect=[None, 'ready']):
            self.assertEqual(sessions.refresh(self.journal, self.session)['state'], 'starting')
            self.journal.save.assert_not_called()
            self.assertEqual(sessions.refresh(self.journal, self.session)['state'], 'running')

    def test_running_receipt_is_revoked_when_readiness_is_lost(self):
        self.session.entry = {**self.record, 'state': 'running', 'invocation': INVOCATION}
        with patch.object(self.session, 'observe', return_value=('active', INVOCATION)), \
             patch.object(sessions, 'verified_binding'), \
             patch.object(self.session, 'proof', return_value=None), \
             patch.object(sessions, 'stop') as stop:
            sessions.refresh(self.journal, self.session)
        stop.assert_called_once_with(self.journal, self.session, 'readiness-lost')

    def test_manager_deactivating_is_observed_without_interrupting_cleanup(self):
        self.session.entry = {**self.record, 'state': 'running', 'invocation': INVOCATION}
        with patch.object(self.session, 'observe', return_value=('deactivating', INVOCATION)), \
             patch.object(sessions, 'stop') as stop:
            receipt = sessions.refresh(self.journal, self.session)
        self.assertEqual(receipt['state'], 'stopping')
        self.journal.save.assert_not_called()
        stop.assert_not_called()

    def test_collected_manager_snapshot_is_rechecked_before_classifying_exit(self):
        self.session.entry = {**self.record, 'invocation': INVOCATION}
        with patch.object(self.session, 'observe', side_effect=[
                sessions.SessionError('Unit collected during query'), ('absent', None)]), \
             patch.object(self.session, 'proof', return_value=None), \
             patch.object(sessions, 'stop') as stop:
            sessions.refresh(self.journal, self.session)
        stop.assert_called_once_with(self.journal, self.session, 'proof-incomplete')

    def test_cleanup_rechecks_passive_resources_without_reissuing_stop(self):
        with patch.object(sessions, 'confirm_cleanup', side_effect=[
                sessions.SessionError('RuntimeDirectory still present'), None, None]) as check, \
             patch.object(sessions, 'credentials_in_use', side_effect=[True, False]), \
             patch.object(sessions.time, 'sleep') as sleep, \
             patch.object(sessions, 'run') as run:
            sessions.wait_for_cleanup(self.session, [802, 803])
        self.assertEqual(check.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        run.assert_not_called()

    def test_unknown_inventory_blocks_replacement_after_targeted_revocation(self):
        self.record['request']['profile'] = 'developer'
        other = reservation(project=NONCE, session=NONCE)
        other['request']['profile'] = 'read-only'
        self.journal.records[NONCE] = other
        with patch.object(sessions, 'require_tracked_resources', side_effect=sessions.SessionError('untracked')), \
             patch.object(sessions, 'stop', return_value={'state': 'finished'}) as stop:
            with self.assertRaisesRegex(sessions.SessionError, 'untracked'):
                sessions.revoke_agent(self.journal, PROJECT, 'admin-proof')
        stop.assert_called_once()
        self.assertEqual(stop.call_args.args[1].session_id, SID)

    def test_failed_stopping_write_still_drains_only_independently_owned_worker(self):
        self.journal.save.side_effect = OSError('read-only storage')
        for observed, calls in ((self.unit(), ['show', 'stop']), (self.unit(ControlGroup='/foreign'), ['show'])):
            with patch.object(sessions, 'run', return_value=observed) as manager, \
                 patch.object(sessions, 'wait_for_cleanup'), self.assertRaises((OSError, sessions.SessionError)):
                sessions.stop(self.journal, self.session, 'revoked')
            self.assertEqual([call.args[0][1] for call in manager.call_args_list], calls)

    def test_foreign_unit_is_never_stopped(self):
        with patch.object(sessions, 'run', return_value=self.unit(ControlGroup='/unrelated')) as run:
            outcome = sessions.stop(self.journal, self.session, 'revoked')
        self.assertEqual(outcome['state'], 'recovery_required')
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1], 'show')

    def test_partial_reservation_and_reset_run_are_cleaned_without_replay(self):
        self.journal.records[SID] = reservation()
        with patch.object(sessions, 'Journal', return_value=self.journal), \
             patch.object(sessions, 'resource_units', return_value=set()), \
             patch.object(sessions.DurableSession, 'observe', return_value=('absent', None)), \
             patch.object(sessions, 'confirm_cleanup'), \
             patch.object(sessions, 'exists', return_value=False), patch.object(sessions, 'run') as run:
            sessions.reconcile(restart=True)
        run.assert_not_called()
        terminal = self.journal.save.call_args.args[1]
        self.assertEqual((terminal['state'], terminal['reason']), ('failed', 'controller-restarted'))

    def test_untracked_executor_artifacts_block_recovery_and_code_swap(self):
        self.journal.records = {}
        with patch.object(sessions, 'Journal', return_value=self.journal), \
             patch.object(sessions, 'resource_units', return_value={self.session.unit}), \
             patch.object(sessions, 'stop') as stop:
            for operation in (sessions.assert_idle, lambda: sessions.reconcile(project_id=PROJECT, revoke=True)):
                with self.assertRaisesRegex(sessions.SessionError, 'Untracked executor resources'):
                    operation()
            stop.assert_not_called()

    def test_allocated_identity_is_retained_after_cleanup(self):
        self.session.record.mkdir()
        identity_file = self.session.record / 'identity-s.json'
        identity_file.touch()
        with patch.object(self.session, 'observe', return_value=('absent', None)), \
             patch.object(self.session, 'identity', return_value=[802, 803]), \
             patch.object(sessions, 'confirm_cleanup'), \
             patch.object(sessions, 'credentials_in_use', return_value=False):
            receipt = sessions.stop(self.journal, self.session)
        self.assertEqual(receipt['state'], 'finished')
        retained = self.journal.save.call_args.args[1]
        self.assertEqual(retained['identity'], [802, 803])
        self.assertIsNone(retained['binding'])
        self.assertTrue(identity_file.exists())

    def test_timeout_and_identity_drift_block_cutover(self):
        self.session.record.mkdir()
        (self.session.record / 'identity-s.json').touch()
        with patch.object(self.session, 'observe', return_value=('active', INVOCATION)), \
             patch.object(sessions, 'run', side_effect=subprocess.TimeoutExpired('systemctl', 8)):
            self.assertEqual(sessions.stop(self.journal, self.session)['state'], 'recovery_required')
        with patch.object(self.session, 'observe', return_value=('absent', None)), \
             patch.object(sessions, 'confirm_cleanup'), \
             patch.object(self.session, 'identity', side_effect=RuntimeError('NSS identity changed')):
            self.assertEqual(sessions.stop(self.journal, self.session)['state'], 'recovery_required')

    def test_update_refuses_live_journal_without_running_systemctl(self):
        with patch.object(sessions, 'Journal', return_value=self.journal), \
             patch.object(sessions, 'run') as run:
            with self.assertRaisesRegex(sessions.SessionError, 'before swapping code'):
                sessions.assert_idle()
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
