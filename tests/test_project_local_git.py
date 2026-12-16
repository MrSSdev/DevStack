"""Local Git uses disposable directories. No user checkout, transport or systemd action."""
from contextlib import chdir
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import devstackd as core
import project_executor_sessions as sessions
import project_isolation_preflight as preflight
import project_local_git as git


PROJECT = 'a' * 32


@unittest.skipIf(os.geteuid() == 0 or os.getegid() == 0, 'Git initialization requires an ordinary user')
class LocalGitWorker(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(root))
        self.path = Path('projects/demo')
        self.path.mkdir(parents=True)

    def test_explicit_init_preserves_files_without_commit_config_or_hooks(self):
        data = {'.env': 'synthetic', 'README.md': 'retained', '.github/workflows/tests.yml': 'retained'}
        for name, value in data.items():
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        view = git.work(self.path, PROJECT, False, None)
        self.assertEqual(view['state'], 'absent')
        target = self.path / '.git'
        self.assertFalse(target.exists())
        with patch.dict(os.environ, {'GIT_DIR': 'invalid', 'GIT_TEMPLATE_DIR': str(self.path.resolve())}):
            self.assertEqual(git.work(self.path, PROJECT, True, view['revision'])['state'], 'created')
        self.assertEqual((target / 'HEAD').read_text(), 'ref: refs/heads/main\n')
        self.assertFalse((target / 'index').exists())
        self.assertFalse((target / 'hooks').exists())
        self.assertFalse(list((target / 'refs/heads').iterdir()))
        for name, value in data.items():
            self.assertEqual((self.path / name).read_text(), value)
        (target / 'config').write_text('[remote "origin"]\n\turl = untouched\n')
        before = {p: p.read_bytes() for p in target.rglob('*') if p.is_file()}
        self.assertEqual(git.work(self.path, PROJECT, True, None)['state'], 'existing')
        self.assertEqual({p: p.read_bytes() for p in target.rglob('*') if p.is_file()}, before)

    def test_blocks_parent_external_gitdir_symlink_bare_and_replaced_checkout(self):
        with patch.object(git.subprocess, 'run') as command:
            marker = self.path / '.git'
            marker.write_text('gitdir: ../outside')
            self.assertEqual(git.work(self.path, PROJECT, True, None)['state'], 'conflict')
            marker.unlink()
            marker.symlink_to('../outside')
            self.assertEqual(git.work(self.path, PROJECT, True, None)['state'], 'conflict')
            marker.unlink()
            (self.path.parent / '.git').mkdir()
            self.assertEqual(git.work(self.path, PROJECT, True, None)['state'], 'parent')
            (self.path.parent / '.git').rmdir()
            revision = git.work(self.path, PROJECT, False, None)['revision']
            self.assertEqual(git.work(self.path, 'b' * 32, True, revision)['state'], 'stale')
            self.path.rename(self.path.parent / 'old')
            self.path.mkdir()
            self.assertEqual(git.work(self.path, PROJECT, True, revision)['state'], 'stale')
            (self.path / 'HEAD').touch()
            (self.path / 'objects').mkdir()
            self.assertEqual(git.work(self.path, PROJECT, True, None)['state'], 'conflict')
            command.assert_not_called()

    def test_competing_editor_wins_without_replacement(self):
        publish = git.publish
        marker = self.path / '.git'
        def race(stage, root):
            marker.mkdir()
            publish(stage, root)
        with patch.object(git, 'publish', side_effect=race), self.assertRaises(FileExistsError):
            git.work(self.path, PROJECT, True, None)
        self.assertEqual(list(marker.iterdir()), [])
        self.assertEqual(list(self.path.iterdir()), [marker])


class LocalGitController(unittest.TestCase):
    def test_worker_refuses_root_before_opening_a_project(self):
        with patch.object(git.os, 'geteuid', return_value=0), patch.object(git.os, 'open') as opened:
            with self.assertRaises(ValueError):
                git.work(Path('/unused'), PROJECT, True, None)
            opened.assert_not_called()

    def test_later_opt_in_requires_fresh_revision_and_admin(self):
        with (patch.object(core, 'ensure_engine_idle'), patch.object(core, 'require_local_git_admin') as admin,
              patch.object(git, 'operate', return_value={'state': 'created', 'message': 'Git'}) as operate):
            data = {'slug': 'demo', 'revision': 'a' * 64}
            for bad in ({'slug': 'demo'}, dict(data, revision=None), dict(data, flags='--force')):
                with self.assertRaises(core.InputError):
                    core.initialize_local_git(bad)
            admin.side_effect = core.InputError('denied')
            with self.assertRaises(core.InputError):
                core.initialize_local_git(data)
            operate.assert_not_called()
            admin.side_effect = None
            core.initialize_local_git(data)
            operate.assert_called_once_with('demo', initialize=True, expected=data['revision'])
            self.assertIn('initialize_local_git', core.PROJECT_WRITERS)

    def test_no_git_by_default_and_no_mutation_when_not_authorized(self):
        with (patch.object(core, 'create_environment', return_value={'message': 'ok'}) as create,
              patch.object(core, 'defer_php_fpm_reload') as reload_fpm,
              patch.object(core, 'ensure_engine_idle'), patch.object(core, 'require_local_git_admin') as admin,
              patch.object(git, 'operate', return_value={'state': 'created', 'message': 'Git'}) as operate):
            core.create({'slug': 'demo'})
            operate.assert_not_called()
            with self.assertRaises(core.InputError):
                core.create({'slug': 'demo', 'local_git': 'yes'})
            admin.side_effect = core.InputError('denied')
            with self.assertRaises(core.InputError):
                core.create({'slug': 'demo', 'local_git': True})
            create.assert_called_once()
            admin.side_effect = None
            reload_fpm.side_effect = lambda: operate.assert_called_once_with('demo', initialize=True)
            self.assertIn('Git', core.create({'slug': 'demo', 'webroot':'public/', 'local_git': True})['message'])
            self.assertEqual(create.call_args.args[0]['webroot'], 'public')
            reload_fpm.assert_called_once()
            operate.assert_called_once_with('demo', initialize=True)

    def test_project_specific_idle_check_does_not_stop_or_revoke(self):
        entry = {'request': {'project_id': PROJECT}, 'state': 'authorized'}
        journal = SimpleNamespace(base=Path('/unused'), records={'f' * 32: entry})
        with (patch.object(sessions, 'Journal', return_value=journal),
              patch.object(sessions, 'require_tracked_resources', return_value=set()),
              patch.object(sessions, 'paperclip_run', return_value=None) as marker):
            git.require_idle(PROJECT)
            for state in ('starting', 'running', 'recovery_required'):
                entry['state'] = state
                with self.assertRaises(ValueError):
                    git.require_idle(PROJECT)
                git.require_idle('b' * 32)
            entry['state'] = 'authorized'
            marker.return_value = {'state': 'pending'}
            with self.assertRaises(ValueError):
                git.require_idle(PROJECT)

    def test_project_ready_and_unprivileged_service_are_required(self):
        project = {'project_id': PROJECT, 'domain': 'demo.test', 'path': '/home/dev/projects/demo',
                   'webroot': 'public', 'database': False, 'https': False, 'engine_status': 'ready'}
        config = {'dev_user': 'dev', 'projects_dir': '/home/dev/projects'}
        def read(path):
            return config if path == preflight.CONFIG else {'demo': project}
        account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir='/home/dev')
        with (patch.object(preflight, 'read_control_json', side_effect=read),
              patch.object(git.pwd, 'getpwnam', return_value=account), patch.object(git, 'require_idle') as idle,
              patch.object(git.subprocess, 'run', return_value=SimpleNamespace(stdout='{"state":"created"}')) as run):
            for key, value in (('engine_status', 'failed'), ('isolation_publish_pending', True),
                               ('project_id', ''), ('path', '/elsewhere')):
                with patch.dict(project, {key: value}), self.assertRaises(ValueError):
                    git.operate('demo', initialize=True)
            run.assert_not_called()
            git.operate('demo', initialize=True)
            idle.assert_called_once_with(PROJECT)
            command = run.call_args.args[0]
            self.assertIn('--uid=dev', command)
            self.assertIn('--property=PrivateNetwork=yes', command)
            self.assertIn('--property=ReadWritePaths=/home/dev/projects/demo', command)
            self.assertNotIn('/usr/bin/git', command)
