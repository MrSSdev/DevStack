import json
from contextlib import nullcontext
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions


PROJECT, SIBLING, UNKNOWN, SESSION, GENERATION = (char * 32 for char in 'abcde')
REMOTE = '10000000-0000-4000-8000-000000000001'
ISSUE = '10000000-0000-4000-8000-000000000002'
RUN = '10000000-0000-4000-8000-000000000003'
SECOND_AGENT = 'paperclip-other-fixture'
POLICY = {'projects': {REMOTE: PROJECT, 'other-remote': SIBLING}}
REQUEST = {'schema': 1, 'project_id': PROJECT, 'session_id': SESSION,
           'generation': GENERATION, 'agent_id': pilot.AGENT, 'profile': 'developer'}


class ProjectCap(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sessions'
        self.enterContext(patch.object(sessions, 'SESSION_STATE', self.base))
        self.enterContext(patch.object(sessions, 'private_directory', side_effect=Path.lstat))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=self.open_file))
        self.enterContext(patch.object(pilot, 'load_policy', return_value=POLICY))
        self.enterContext(patch.object(caps, 'registered', return_value=(
            {'isolated': True, 'slug': 'executor-accept-paperclip-a'}, PROJECT, None)))

    @staticmethod
    def open_file(path, _maximum):
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)

    def configure(self, profile='developer', project=PROJECT):
        expected = caps.read(project)['revision']
        return caps.set_cap(project, expected, profile)['cap']['revision']

    def test_default_deny_and_unmapped_project(self):
        initial = caps.read(PROJECT)
        self.assertEqual(initial, {'profile': 'none', 'revision': caps.INITIAL_REVISION, 'draining': False})
        self.assertFalse(caps.allows(initial, 'read-only'))
        with self.assertRaisesRegex(ValueError, 'outside the managed'):
            self.configure(project=UNKNOWN)
        self.assertEqual(caps.read(UNKNOWN), initial)

    def test_stale_revision_and_sibling_remain_independent(self):
        first = self.configure()
        sibling = self.configure('read-only', SIBLING)
        with patch.object(caps, 'drain') as drain:
            lowered = self.configure('read-only')
            drain.assert_called_once_with(PROJECT, 'read-only')
        with self.assertRaises(caps.StaleRevision):
            caps.set_cap(PROJECT, first, 'none')
        self.assertFalse(caps.allows(caps.read(PROJECT), 'developer'))
        self.assertTrue(caps.allows(caps.read(PROJECT), 'read-only', revision=lowered))
        self.assertTrue(caps.allows(caps.read(SIBLING), 'read-only', revision=sibling))

    def test_interruption_after_fence_retries_exact_change(self):
        revision = self.configure()

        def interrupted(project, profile):
            self.assertEqual((project, profile), (PROJECT, 'read-only'))
            self.assertFalse(caps.allows(caps.read(project), 'read-only', revision=revision))
            self.assertFalse(caps.allows_running(project, 'developer'))
            raise OSError('artificial interruption before drain')

        with patch.object(caps, 'drain', side_effect=interrupted), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'read-only')
        self.assertTrue(caps.read(PROJECT)['draining'])
        with self.assertRaises(caps.StaleRevision):
            caps.set_cap(PROJECT, revision, 'developer')
        with patch.object(caps, 'drain') as drain:
            receipt = caps.set_cap(PROJECT, revision, 'read-only')
        drain.assert_called_once_with(PROJECT, 'read-only')
        self.assertEqual(receipt['drain'], 'confirmed')
        self.assertFalse(caps.read(PROJECT)['draining'])

    def test_incomplete_intent_stays_fenced_for_manual_recovery(self):
        revision = self.configure()
        with patch.object(sessions, 'encoded', side_effect=OSError), patch.object(caps, 'drain') as drain, \
                self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'none')
        drain.assert_not_called()
        self.assertEqual(caps.state_path(PROJECT, '.pending').read_bytes(), b'')
        with self.assertRaises(json.JSONDecodeError):
            caps.read(PROJECT)
        with self.assertRaises(json.JSONDecodeError):
            caps.set_cap(PROJECT, revision, 'none')

    def test_cap_write_failure_keeps_fence_even_after_drain(self):
        revision = self.configure()
        with patch.object(sessions, 'replace_private', side_effect=OSError), patch.object(caps, 'drain') as drain, \
                self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'none')
        drain.assert_called_once_with(PROJECT, 'none')
        self.assertTrue(caps.read(PROJECT)['draining'])
        self.assertFalse(caps.allows_running(PROJECT, 'developer'))
        with patch.object(caps, 'drain'):
            self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['cap']['profile'], 'none')

    def test_revoke_drains_all_managed_identities_and_no_other_grants(self):
        revision = self.configure()
        permitted = {agent: {'request': {**REQUEST, 'agent_id': agent}}
                     for agent in (pilot.AGENT, SECOND_AGENT)}
        journal = SimpleNamespace(records={
            'primary': {**permitted[pilot.AGENT], 'state': 'running'},
            'secondary': {**permitted[SECOND_AGENT], 'state': 'starting'},
            'ordinary': {'request': {**REQUEST, 'agent_id': 'ordinary'}, 'state': 'running'},
            'sibling': {'request': {**REQUEST, 'project_id': SIBLING}, 'state': 'running'},
        })

        def revoke(_journal, project, agent):
            self.assertEqual(project, PROJECT)
            self.assertTrue(caps.read(project)['draining'])
            del permitted[agent]

        with patch.object(pilot, 'MANAGED_GRANT_AGENTS', {pilot.AGENT, SECOND_AGENT}), \
                patch.object(sessions, 'Journal', return_value=journal), \
                patch.object(sessions, 'permit_lock', side_effect=nullcontext), \
                patch.object(sessions, 'permit_path', side_effect=lambda project, agent: (project, agent)), \
                patch.object(sessions, 'read_permit', side_effect=lambda key: permitted.get(key[1])), \
                patch.object(sessions, 'require_tracked_resources') as tracked, \
                patch.object(sessions, 'revoke_agent', side_effect=revoke) as drain:
            self.assertEqual(caps.set_cap(PROJECT, revision, 'none')['drain'], 'confirmed')
        self.assertEqual(drain.call_args_list, [call(journal, PROJECT, SECOND_AGENT), call(journal, PROJECT, pilot.AGENT)])
        tracked.assert_called_once_with(journal, project_id=PROJECT)

    def test_release_fences_old_revision_even_after_cap_restored(self):
        revision = self.configure()
        with patch.object(caps, 'drain'):
            self.configure('read-only')
        live_revision = self.configure()
        current = SimpleNamespace(request=lambda: REQUEST, entry={'state': 'starting', 'invocation': 'f' * 32})
        marker = {'mode': 'probe', 'run_id': RUN, 'deadline': 1, 'cap_revision': revision}
        api = SimpleNamespace(policy=POLICY)
        broker, worker = socket.socketpair()
        wrapper = Mock()
        with broker, worker, patch.object(pilot, 'admission_locks', side_effect=lambda *_: nullcontext()), \
                patch.object(pilot, 'peer_gone', return_value=False), patch.object(pilot, 'seconds_left', return_value=1), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'lookup', return_value=current), \
                patch.object(sessions, 'paperclip_run', return_value=marker), \
                patch.object(sessions, 'permitted', return_value=True):
            with self.assertRaisesRegex(pilot.Refused, 'cap or mapping changed'):
                pilot.release_probe(wrapper, api, (ISSUE, REMOTE), broker, REQUEST, marker)
            worker.setblocking(False)
            with self.assertRaises(BlockingIOError):
                worker.recv(1)
            marker['cap_revision'] = live_revision
            pilot.release_probe(wrapper, api, (ISSUE, REMOTE), broker, REQUEST, marker)
            self.assertEqual(worker.recv(1), b'+')

    def test_common_dispatch_refuses_a_missing_or_stale_cap_before_unit_lookup(self):
        revision = self.configure()
        current = SimpleNamespace(request=lambda: REQUEST, entry={'state': 'authorized'},
                                  observe=Mock(return_value=('active', 'f' * 32)))
        arguments = (None, SESSION, PROJECT, GENERATION, pilot.AGENT, 'developer')
        with patch.object(sessions, 'lookup', return_value=current), \
                patch.object(sessions, 'permitted', return_value=True), \
                patch.object(sessions, 'paperclip_run', return_value=None):
            with self.assertRaises(ValueError):
                sessions.dispatch(*arguments, paperclip={'cap_revision': None})
            with self.assertRaisesRegex(sessions.SessionError, 'cap does not permit'):
                sessions.dispatch(*arguments, paperclip={'cap_revision': caps.INITIAL_REVISION})
            current.observe.assert_not_called()
            with self.assertRaisesRegex(sessions.SessionError, 'Previous executor unit'):
                sessions.dispatch(*arguments, paperclip={'cap_revision': revision})
            current.observe.assert_called_once()

    def test_periodic_reconciliation_stops_over_cap_marked_worker_after_interruption(self):
        revision = self.configure()
        with patch.object(caps, 'drain', side_effect=OSError), self.assertRaises(OSError):
            caps.set_cap(PROJECT, revision, 'read-only')
        session = SimpleNamespace(request=lambda: REQUEST, entry={'state': 'running'})
        invocation = {'mode': 'probe', 'run_id': RUN, 'deadline': 1, 'cap_revision': revision}
        with patch.object(sessions, 'paperclip_run', return_value=invocation), \
                patch.object(sessions, 'permitted', return_value=True), patch.object(sessions, 'stop') as stop:
            self.assertEqual(sessions.refresh(None, session), stop.return_value)
        stop.assert_called_once_with(None, session, 'revoked')


if __name__ == '__main__':
    unittest.main()
