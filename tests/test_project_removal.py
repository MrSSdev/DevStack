"""Resumable deletion, binding and path boundaries. No installed services required."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

spec = importlib.util.spec_from_file_location('devstackd', Path(__file__).resolve().parents[1] / 'daemon/devstackd.py')
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
api = core.removal


class RemovalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'projects/demo'
        self.folder.mkdir(parents=True)
        self.site = self.root / 'site'
        self.pool = self.root / 'pool'
        self.enabled = self.root / 'enabled'
        self.site.write_text('nginx')
        self.enabled.symlink_to(self.site)
        self.pool.write_text('php')
        self.state = self.root / 'projects.json'
        self.project = dict(path=str(self.folder), name='Demo', project_id='a' * 32,
                            domain='demo.test', webroot='public', database=False, https=False)
        core.write_json_atomic(self.state, dict(demo=self.project))
        self.launcher = api.files
        self.files = Mock()
        self.calls = Mock()
        self.form = dict(slug='demo', confirmation='demo', delete_database=False, delete_files=True,
                         confirm_files='demo', deletion_revision=api.revision(self.project))
        for context in (
            patch.multiple(core, STATE_FILE=self.state, run=self.calls, config=lambda: dict(projects_dir=str(self.folder.parent)),
                           site_path=lambda slug: self.site, site_link_path=lambda slug: self.enabled,
                           pool_path=lambda slug: self.pool, drain_ordinary_project=Mock(), ensure_engine_idle=Mock(),
                           project_frameworks=lambda slugs: {}, request_windows_hosts_sync=lambda: '',
                           revoke_executor_sessions=Mock()),
            patch.multiple(api, files=self.files, check_detached=Mock()),
            patch.dict('sys.modules', paperclip_admin=Mock())
        ):
            context.start()
            self.addCleanup(context.stop)

    def test_requires_matching_identity_and_separate_confirmation(self):
        for body in (dict(self.form, confirm_files='other'), dict(self.form, deletion_revision='1' * 64)):
            with self.assertRaises(core.InputError):
                core.delete_project(body)
        self.folder.rename(self.folder.with_name('before'))
        self.folder.mkdir()
        with self.assertRaises(core.InputError):
            core.delete_project(self.form)
        self.assertTrue(self.enabled.exists())
        self.files.assert_not_called()

    def test_failed_purge_retries_same_scope_without_replaying_hosting(self):
        self.files.side_effect = [None, ValueError('Interrupted'), None]
        with self.assertRaisesRegex(core.InputError, 'Interrupted'):
            core.delete_project(self.form)
        saved = core.read_json(self.state)['demo']['deletion']
        self.assertEqual(saved['phase'], 'files')
        self.assertFalse(self.site.exists())
        view, = core.public_projects()
        self.assertTrue(view['deletion_pending'] and view['deletion_files'])
        self.assertNotIn('deletion', view)
        self.assertNotIn('folder', view)
        body = {k: v for k, v in self.form.items() if k not in ('delete_files', 'confirm_files')}
        with self.assertRaises(ValueError):
            core.delete_project(body)
        self.calls.reset_mock()
        core.delete_project(self.form)
        self.assertEqual(core.read_json(self.state), {})
        self.assertEqual(self.files.call_count, 3)
        self.assertEqual(self.files.call_args_list[-1], self.files.call_args_list[-2])
        self.assertFalse(any('nginx' in call.args[0] for call in self.calls.call_args_list))

    def test_changed_hosting_resource_retained(self):
        state = core.read_json(self.state)
        core.begin_removal(state, 'demo', {}, self.form['deletion_revision'], True)
        self.pool.write_text('replacement')
        with self.assertRaises(core.InputError):
            core.delete_project(self.form)
        self.assertEqual(self.pool.read_text(), 'replacement')
        self.files.assert_called_once()

    def test_file_worker_does_not_follow_links_or_cross_mounts(self):
        other = self.root / 'outside'
        other.mkdir()
        (other / 'keep').write_text('not a project file')
        (self.folder / 'link').symlink_to(other)
        (self.folder / 'dir').mkdir()
        (self.folder / 'dir/data').write_text('local')
        fd = os.open(self.folder, api.DIR)
        try:
            with patch.object(api, 'mount_id', side_effect=[1, 2]), self.assertRaises(ValueError):
                api.walk(fd, 1, remove=False)
            api.walk(fd, api.mount_id(fd), remove=True)
        finally:
            os.close(fd)
        self.assertFalse(list(self.folder.iterdir()))
        self.assertTrue((other / 'keep').exists())

    def test_hardened_daemon_asks_pid_one_to_switch_identity_before_exec(self):
        user = Mock(pw_name='dev', pw_dir='/home/dev', pw_uid=1001, pw_gid=1002)
        cfg = {'dev_user': 'dev', 'projects_dir': '/home/dev/projects'}
        # setUp replaces the launcher to test the rest of the transaction.
        original = self.launcher
        with patch.object(api.pwd, 'getpwnam', return_value=user), \
                patch.object(api.subprocess, 'run', return_value=Mock(returncode=0, stdout='complete\n')) as run:
            for remove in (False, True):
                original(cfg, 'demo', 'a' * 32, [8, 1, 1001, 'birth'], remove=remove)
                argv, = run.call_args.args
                self.assertEqual(argv[0], '/usr/bin/systemd-run')
                self.assertIn('--uid=1001', argv)
                self.assertIn('--gid=1002', argv)
                self.assertIn('--property=NoNewPrivileges=yes', argv)
                self.assertIn('--property=ProtectSystem=strict', argv)
                self.assertEqual('--property=ReadWritePaths=/home/dev/projects' in argv, remove)
                self.assertEqual(argv[-3:], ['remove' if remove else 'check', 'demo', 'a' * 32])
                self.assertFalse({'user', 'group', 'extra_groups'} & run.call_args.kwargs.keys())
                run.return_value.stdout = ''
                with self.assertRaisesRegex(ValueError, 'Nie potwierdzono katalogu'):
                    original(cfg, 'demo', 'a' * 32, [8, 1, 1001, 'birth'], remove=remove)
                run.return_value.stdout = 'complete\n'

    @patch.object(api, 'datadir_identity', return_value=[8, 9])
    def test_uncertain_sql_identity_stops_before_drop(self, _datadir):
        proof = dict(datadir=[8, 9], schema=[1, 2], accounts=[['demo', 'localhost', 'expected']], phase='database')
        with patch.object(api, 'schema_stamp', return_value=proof['schema']), \
             patch.object(api, 'account_stamp', return_value='replacement'), patch.object(api, 'sql') as sql:
            with self.assertRaises(ValueError):
                api.erase_sql(1, 'dbdemo', proof, Mock())
            sql.assert_not_called()
        with patch.object(api, 'schema_stamp', return_value=[2, 1]), \
             patch.object(api, 'lock_account'), patch.object(api, 'sql') as sql:
            with self.assertRaises(ValueError):
                api.erase_sql(1, 'dbdemo', proof, Mock())
            sql.assert_not_called()

    def test_missing_schema_on_replacement_server_cannot_finalize_deletion(self):
        for phase in ('accounts', 'removed'):
            proof = dict(datadir=[8, 9], accounts=[], phase=phase)
            checkpoint = Mock()
            with patch.object(api, 'datadir_identity', return_value=[8, 10]), \
                 patch.object(api, 'schema_stamp', return_value=None):
                with self.assertRaisesRegex(ValueError, 'Katalog danych MariaDB'):
                    api.erase_sql(1, 'dbdemo', proof, checkpoint)
            checkpoint.assert_not_called()
            self.assertEqual(proof['phase'], phase)
