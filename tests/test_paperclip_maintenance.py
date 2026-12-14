from contextlib import nullcontext
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_maintenance as maintenance
import paperclip_pc01 as pilot
import project_executor_sessions as sessions


TARGETS = [
    {'project_id': 'a' * 32, 'session_id': 'c' * 32, 'run_id': '10000000-0000-4000-8000-000000000001'},
    {'project_id': 'b' * 32, 'session_id': 'd' * 32, 'run_id': '10000000-0000-4000-8000-000000000002'},
]


class PaperclipMaintenance(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(maintenance, 'STATE', Path(work) / 'admission.json'))
        self.enterContext(patch.object(maintenance, 'protected_parents'))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)))
        self.enterContext(patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()))
        self.enterContext(patch.object(sessions, 'update_read_lock', side_effect=nullcontext))
        self.verify_installation = Mock()
        self.enterContext(patch.object(pilot, 'load_policy', return_value={}))
        self.enterContext(patch.object(sessions, 'Journal'))

    def test_partial_drain_keeps_the_fence_and_resumes_the_same_targets(self):
        initial = maintenance.require_open()
        remaining = TARGETS.copy()
        interrupted = True

        def settle(target):
            self.assertEqual(maintenance.read()['mode'], 'draining')
            if target == TARGETS[1] and interrupted:
                raise sessions.SessionError('Cleanup is still in progress')
            if target in remaining:
                remaining.remove(target)

        with patch.object(maintenance, 'inventory', side_effect=lambda _: remaining.copy()), \
                patch.object(maintenance, 'settle_target', side_effect=settle) as settle_exact:
            with self.assertRaisesRegex(sessions.SessionError, 'in progress'):
                maintenance.change('disable', initial, verified_installation=self.verify_installation)
            pending = maintenance.read()
            self.assertEqual(pending['targets'], TARGETS)
            with self.assertRaises(pilot.Refused):
                maintenance.require_open()
            interrupted = False
            off = maintenance.change('disable', pending['revision'], verified_installation=self.verify_installation)
            self.assertEqual(off, {'state': 'confirmed', 'mode': 'off', 'revision': pending['revision']})
            self.assertEqual(maintenance.read()['targets'], TARGETS)
            self.assertEqual([call.args[0] for call in settle_exact.call_args_list], TARGETS + TARGETS)
            opened = maintenance.change('enable', off['revision'], verified_installation=self.verify_installation)
            self.assertEqual(maintenance.require_open(), opened['revision'])
            self.assertNotEqual(opened['revision'], initial)

    def test_disable_settles_exact_chat_then_retires_only_its_idle_account(self):
        target = dict(TARGETS[0], project_id=None)
        sid = target['session_id']
        journal = sessions.Journal.return_value
        journal.records = {sid: {'request': {'project_id': None}, 'state': 'authorized'},
                           TARGETS[1]['session_id']: {'request': TARGETS[1], 'state': 'authorized'}}
        with (patch.object(maintenance, 'inventory', side_effect=[[target], []]),
              patch.object(maintenance, 'settle_target') as settle,
              patch.object(sessions, 'lookup') as lookup,
              patch.object(sessions, 'stop', return_value={'state': 'finished'}) as stop):
            off = maintenance.change('disable', maintenance.require_open(), verified_installation=self.verify_installation)
            self.assertEqual(off['mode'], 'off')
            self.assertEqual(maintenance.read()['targets'], [])
            settle.assert_called_once_with(target)
            self.assertEqual(lookup.call_count, 2)
            lookup.assert_called_with(journal, sid)
            journal.retire.assert_called_once_with(lookup.return_value)
            stop.assert_called_once_with(journal, lookup.return_value, 'revoked')

    def test_inventory_uses_exact_paperclip_markers_and_observes_unrelated_work(self):
        paperclip, unrelated = TARGETS
        journal = Mock(records={
            paperclip['session_id']: {'request': {'project_id': paperclip['project_id'], 'agent_id': pilot.AGENT}},
            unrelated['session_id']: {'request': {'project_id': unrelated['project_id'], 'agent_id': 'unrelated-fixture'}},
        })
        with patch.object(sessions, 'require_tracked_resources', return_value=set()), \
                patch.object(sessions, 'paperclip_run', return_value={'run_id': paperclip['run_id']}) as marker:
            self.assertEqual(maintenance.inventory(journal), [paperclip])
            self.assertEqual(marker.call_args.args[0].session_id, paperclip['session_id'])
