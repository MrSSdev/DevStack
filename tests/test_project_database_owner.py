"""Panel access uses the CLI controller, with no live database or registry."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import devstackd as core
import project_isolation_preflight as preflight
import project_pilot as pilot


class ProjectDatabaseOwnerTests(unittest.TestCase):
    def setUp(self):
        project_id = 'a' * 32
        reservation = 'b' * 32
        name, user = core._isolated_db_identifiers('demo')
        self.project = dict(project_id=project_id, isolation_id=project_id, database=True,
                            path=self.enterContext(tempfile.TemporaryDirectory()), engine='laravel',
                            https=True, engine_status='ready', webroot='public', db_name=name,
                            db_user=user, isolated_database_owner=reservation)
        self.credentials = dict(project_id=project_id, reservation_id=reservation,
                                name=name, user=user, password='a' * 48)
        self.form = dict(slug='demo', revision=core.removal.revision(self.project), action='enable')
        self.lock = self.enterContext(patch.object(pilot, 'registry_lock', return_value=nullcontext()))
        self.pending = self.enterContext(patch.object(core.managed_services, 'action_pending', return_value=False))
        self.enterContext(patch.object(preflight, 'read_control_json', side_effect=self.read))
        self.pin = self.enterContext(patch.object(core, '_isolated_mariadb_pin',
                                                  return_value=nullcontext((10, []))))
        self.change = self.enterContext(patch.object(core.removal, 'owner_access'))

    def read(self, path, *, confidential=False):
        if path == core.STATE_FILE:
            return {'demo': self.project}
        self.assertEqual(path, core.SECRET_FILE)
        self.assertTrue(confidential)
        return {'demo': self.credentials}

    def send(self, **overrides):
        wire = json.dumps(dict(op='project_database_owner', data=self.form | overrides)).encode()
        return json.loads(core.handle(wire, serialize=True))

    def test_enable_and_rotate_return_only_fresh_password_disable_never_returns_one(self):
        for value in ('x' * 48, 'y' * 48):
            self.change.return_value = ('owndemo', value)
            self.assertEqual(self.send()['result'], dict(state='enabled', user='owndemo', password=value))
            self.change.assert_called_with(core, 10, self.project, 'enable')
        self.change.return_value = None
        self.assertEqual(self.send(action='disable')['result'], {'state': 'disabled'})
        self.change.assert_called_with(core, 10, self.project, 'disable')
        self.assertEqual(self.lock.call_count, 3)
        self.lock.assert_called_with(blocking=False)

    def test_stale_recreated_pending_and_unmanaged_projects_cannot_change_access(self):
        self.assertEqual(self.send(revision='0' * 64)['result'], {'state': 'stale'})
        self.project['project_id'] = 'f' * 32
        self.assertEqual(self.send(action='disable')['result'], {'state': 'stale'})
        self.project['deletion'] = {'revision': self.form['revision']}
        self.assertEqual(self.send()['result'], {'state': 'stale'})
        del self.project['deletion'], self.project['isolated_database_owner']
        self.assertEqual(self.send(revision=core.removal.revision(self.project))['result'], {'state': 'stale'})
        self.pin.assert_not_called()
        self.change.assert_not_called()

    def test_ownership_lock_service_and_input_guards(self):
        for params in ({'action': 'status'}, {'user': 'untrusted'}, {'password': 'untrusted'}):
            self.assertFalse(self.send(**params)['ok'])
        self.pending.return_value = True
        self.assertEqual(self.send()['result'], {'state': 'busy'})
        self.pending.return_value = False
        self.credentials['reservation_id'] = 'c' * 32
        self.assertEqual(self.send()['result'], {'state': 'unconfirmed'})
        self.lock.side_effect = BlockingIOError
        self.assertEqual(self.send()['result'], {'state': 'busy'})
        self.pin.assert_not_called()
        self.change.assert_not_called()

    def test_no_exception_detail_or_automatic_replay_after_failure(self):
        self.change.side_effect = ValueError('sensitive-fixture')
        self.assertEqual(self.send(), {'ok': True, 'result': {'state': 'unconfirmed'}})
        self.change.assert_called_once()

    def test_server_uses_nonqueued_credential_dispatch(self):
        requests = []
        wire = json.dumps(dict(op='project_database_owner', data=self.form)).encode()
        self.assertIsNone(core.handle(wire, serialize=True, database_owner_change=requests.append))
        self.assertEqual(requests, [self.form])
        self.lock.assert_not_called()
        self.change.assert_not_called()


if __name__ == '__main__':
    unittest.main()
