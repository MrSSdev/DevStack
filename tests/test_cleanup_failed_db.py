"""Reconcile an unregistered scaffold in a temporary private registry, without SQL or privileges."""
from contextlib import ExitStack, nullcontext
import importlib.util
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
import project_isolation_preflight as control


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = load('cleanup_core', 'daemon/devstackd.py')
cleanup = load('cleanup', 'scripts/cleanup-failed-db.py')


class FailedDatabaseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for field in ('STATE_FILE', 'SECRET_FILE', 'ENGINE_JOB_FILE', 'CERT_DIR'):
            stack.enter_context(patch.object(core, field, tmp / field))
        # Use the normal reservation basename so sibling claims remain visible.
        stack.enter_context(patch.object(core, 'ENGINE_DB_FILE', tmp / 'engine-db-reservation.json'))
        for attr in ('site_path', 'site_link_path', 'pool_path', 'legacy_fpm_socket', 'isolated_site_path'):
            stack.enter_context(patch.object(core, attr, return_value=tmp / attr))
        self.slug, self.key, self.job = 'orphan', 'c' * 32, 'f' * 32
        self.cfg = dict(dev_user='developer', projects_dir=str(tmp))
        stack.enter_context(patch.object(core, 'config', return_value=self.cfg))
        stack.enter_context(patch.object(core.pwd, 'getpwnam')).return_value.pw_uid = 1001
        self.held = core._held_database_path(self.slug)
        self.root = tmp / self.slug
        self.pin = ['a1b23456-aaaa-bbbb-cccc-a123456789ab', 'b'*32, 436, 21, 7342]
        self.name, self.user = core._isolated_db_identifiers(self.slug)
        self.claim = dict(id=self.job, slug=self.slug, project_id=self.key, phase='ready', name=self.name,
                          user=self.user, transport='isolated-unix', socket_witness=self.pin,
                          installer_uid=1001, password='c' * 48)
        core.write_json_atomic(self.held, self.claim)
        core.write_json_atomic(core.ENGINE_JOB_FILE, dict(state='succeeded', id='d' * 32))
        core.write_json_atomic(core.STATE_FILE, {'neighbor': {'project_id': 'a' * 32}})
        self.read = lambda path, **kwargs: core.read_json(path)
        stack.enter_context(patch.object(control, 'read_control_json', self.read))
        stack.enter_context(patch.object(core.managed_services, 'action_pending', return_value=False))
        self.stopped = stack.enter_context(patch.object(cleanup, 'stopped', return_value=True))
        self.connection = stack.enter_context(patch.object(core, '_isolated_mariadb_pin',
                                                            return_value=nullcontext((17, self.pin))))
        self.datadir = stack.enter_context(patch.object(core.removal, 'sql', return_value=str(tmp)))

        def proof(fd, parent, project, secret):
            return dict(schema=[1, 2, 3, 'created'], accounts=[[self.user, 'localhost', 'c' * 64]],
                        phase='lock', credential=core.removal.digest(secret))

        def erase(fd, name, evidence, checkpoint):
            self.assertEqual((fd, name), (17, self.name))
            self.assertTrue(core.read_json(self.held)['cleanup']['sql']['phase'] in ('lock', 'removed'))
            evidence['phase'] = 'removed'
            checkpoint()

        stack.enter_context(patch.object(core.removal, 'database_proof', side_effect=proof))
        self.erase = stack.enter_context(patch.object(core.removal, 'erase_sql', side_effect=erase))
        self.files = stack.enter_context(patch.object(core.removal, 'files'))

    def run_cleanup(self, **args):
        return cleanup.reconcile(core, self.read, self.cfg, self.slug, **args)

    def test_preview_stale_confirmation_and_cleanup_of_exact_staged_entry(self):
        secret = dict(name=self.name, user=self.user, password=self.claim['password'],
                      reservation_id=self.job, project_id=self.key)
        neighbor = {'password': 'retained'}
        core.write_json_atomic(core.SECRET_FILE, {self.slug: secret, 'neighbor': neighbor})
        original = self.held.read_bytes()
        revision = self.run_cleanup()
        self.assertRegex(revision, '^[a-f0-9]{64}$')
        with self.assertRaises(ValueError):
            self.run_cleanup(confirm='wrong')
        self.erase.assert_not_called()
        self.assertEqual(self.held.read_bytes(), original)
        self.run_cleanup(confirm=revision)
        self.connection.assert_called_with(expected=self.pin)
        self.assertFalse(self.held.exists())
        self.files.assert_not_called()
        self.assertEqual(core.read_json(core.SECRET_FILE), {'neighbor': neighbor})
        self.assertEqual(self.erase.call_count, 1)

    def test_reject_registration_uncertain_worker_changed_owner_and_conflict(self):
        for path, replacement in (
                (core.STATE_FILE, {self.slug: {}}),
                (core.STATE_FILE, {'other': {'db_name': self.name}}),
                (core.SECRET_FILE, {self.slug: {'password': 'other'}}),
                (core.ENGINE_DB_FILE, self.claim),
                (core._held_database_path('neighbor'), self.claim),
                (core.ENGINE_JOB_FILE, dict(state='scaffolding')),
                (self.held, dict(self.claim, phase='preparing')),
                (self.held, dict(self.claim, installer_uid=1002))):
            original = core.read_json(path) if path.exists() else None
            core.write_json_atomic(path, replacement)
            with self.subTest(path=path), self.assertRaises((ValueError, RuntimeError)):
                self.run_cleanup()
            if original is None:
                path.unlink()
            else:
                core.write_json_atomic(path, original)
        self.stopped.return_value = False
        with self.assertRaises(ValueError):
            self.run_cleanup()
        self.erase.assert_not_called()
        self.files.assert_not_called()

    def test_file_retry_preserves_original_scope_and_sql_phase(self):
        core.write_json_atomic(core.ENGINE_DB_FILE, self.claim)
        time.sleep(0.02)
        self.root.mkdir()
        time.sleep(0.02)
        core.ENGINE_DB_FILE.replace(self.held)
        revision = self.run_cleanup(delete_files=self.slug)
        self.files.side_effect = [None, ValueError('files busy')]
        with self.assertRaisesRegex(ValueError, 'files busy'):
            self.run_cleanup(delete_files=self.slug, confirm=revision)
        self.assertEqual(core.read_json(self.held)['cleanup']['sql']['phase'], 'removed')
        # A normal restart replaces the service and socket. It must not
        # authorize a different server data directory or a scope change.
        self.connection.return_value = nullcontext((17, [*self.pin[:-1], 8119]))
        original_dir = self.datadir.return_value
        self.datadir.return_value = str(self.root)
        with self.assertRaises(ValueError):
            self.run_cleanup(delete_files=self.slug, confirm=revision)
        self.datadir.return_value = original_dir
        with self.assertRaises(ValueError):
            self.run_cleanup(confirm=revision)
        self.files.side_effect = None
        self.assertEqual(self.run_cleanup(delete_files=self.slug), revision)
        self.run_cleanup(delete_files=self.slug, confirm=revision)
        self.connection.assert_called_with(expected=None)
        self.assertIs(self.files.call_args.kwargs['remove'], True)
        self.assertFalse(self.held.exists())

    def test_existing_or_late_directory_must_not_be_adopted(self):
        time.sleep(0.02)
        self.root.mkdir()
        with self.assertRaises(ValueError):
            self.run_cleanup(delete_files=self.slug)
        time.sleep(0.02)
        core.write_json_atomic(self.held, self.claim)
        with self.assertRaises(ValueError):
            self.run_cleanup(delete_files=self.slug)
        self.erase.assert_not_called()
        self.files.assert_not_called()
