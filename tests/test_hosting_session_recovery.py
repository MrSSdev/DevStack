"""Deterministic startup recovery with the production session gate."""
from contextlib import ExitStack, nullcontext, redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import devstackd as core
import project_executor_sessions as sessions
import project_pilot as pilot

PROJECTS = {'target': '1' * 32, 'neighbor': '2' * 32, 'healthy': '3' * 32}
SESSION = '4' * 32
HOST_WRITES = ('set_isolated_route', 'replace_host_config', 'test_project_host_configs',
               'reload_isolated_route', 'retire_project_pool', 'write_json_atomic')


class HostingSessionRecovery(unittest.TestCase):
    def scenario(self, case, *, journal_error=None, untracked=False):
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            root = Path(work)
            state = root / 'projects.json'
            registry = {slug: {'isolation_id': pid} for slug, pid in PROJECTS.items()}
            if case == 'unpublished':
                registry['target']['isolation_publish_pending'] = True
            state.write_text(json.dumps(registry))
            data = root / 'source-untouched'
            data.write_text('fixture data')
            route = root / 'target.site'
            installed = root / 'isolated.conf'
            installed.write_text('isolated')
            if case == 'unpublished':
                route.symlink_to(installed)
            elif case != 'delete':
                route.write_text('ordinary')
            if case == 'legacy-socket':
                (root / 'target.socket').touch()
            original = {item.name: item.read_bytes() for item in root.iterdir()}
            target_state = {'degraded': 'degraded', 'stopped': 'stopped'}.get(case, 'running')
            pairs = {slug: Mock(**{'status.return_value': status})
                     for slug, status in (('target', target_state), ('neighbor', 'degraded'), ('healthy', 'running'))}
            events = []

            def use(obj, name, **options):
                return stack.enter_context(patch.object(obj, name, **options))

            use(pilot, 'registered', side_effect=lambda slug, *, for_hosting: (slug, PROJECTS[slug], None))
            use(pilot, 'pair_for', side_effect=lambda slug, pid: pairs[slug])
            use(core, 'STATE_FILE', new=state)
            use(core, 'project_host_configs', return_value=('ordinary', 'isolated', 'legacy'))
            use(core, 'isolated_route_matches', side_effect=lambda slug, *_: (
                slug != 'target' or case not in ('cutover', 'delete', 'unpublished')))
            for method, suffix in (('site_path', '.site'), ('site_link_path', '.enabled'),
                                   ('pool_path', '.pool'), ('legacy_fpm_socket', '.socket')):
                use(core, method, side_effect=lambda slug, ext=suffix: root / (slug + ext))
            use(core, 'isolated_site_path', return_value=installed)
            use(core, 'managed_site_link', return_value=True)
            use(core, 'protected_config_matches', side_effect=lambda path, value: path.read_text() == value)
            writes = [use(core, method, side_effect=lambda *_args, name=method, **_kw: events.append(name))
                      for method in HOST_WRITES]
            use(core, 'run', side_effect=lambda args: events.append(tuple(args)))

            entry = {'state': 'recovery_required', 'request': {'project_id': PROJECTS['target']}}
            journal = SimpleNamespace(base=root, records={SESSION: entry})
            journal_reader = use(sessions, 'Journal', return_value=journal, side_effect=journal_error)
            use(sessions, 'boot_receipts', return_value=[])
            inventory = use(sessions, 'resource_units', return_value={
                sessions.UNIT_PREFIX + '5' * 32 + '.service'} if untracked else set())
            revoke = use(sessions, 'stop', side_effect=lambda *_: (
                events.append('revoke') or {'state': 'recovery_required'}))

            with redirect_stderr(io.StringIO()):
                core.recover_isolated_projects()
            for write in writes:
                write.assert_not_called()
            for slug in ('target', 'healthy'):
                for method in ('start', 'restart', 'stop'):
                    getattr(pairs[slug], method).assert_not_called()
            if journal_error or untracked:
                pairs['neighbor'].restart.assert_not_called()
                if journal_error:
                    revoke.assert_not_called()
                else:
                    revoke.assert_called_once()
                    self.assertEqual(revoke.call_args.args[1].session_id, SESSION)
            else:
                pairs['neighbor'].restart.assert_called_once()
            self.assertEqual({item.name: item.read_bytes() for item in root.iterdir()}, original)

            # An administrator resolves the cause. The same coherent route
            # can now finish recovery, and a healthy pair stays running.
            journal_reader.side_effect = None
            inventory.return_value = set()
            revoke.side_effect = lambda *_: events.append('revoke') or {'state': 'finished'}
            events.clear()
            core.recover_isolated_projects()
            self.assertEqual(events[0], 'revoke')
            expected = {
                'cutover': ['set_isolated_route', 'test_project_host_configs', 'reload_isolated_route'],
                'delete': ['set_isolated_route', 'replace_host_config', 'test_project_host_configs', 'reload_isolated_route'],
                'unpublished': ['replace_host_config', 'replace_host_config', ('/usr/sbin/nginx', '-t'),
                                ('/usr/bin/systemctl', 'reload', 'nginx'), 'write_json_atomic'],
                'legacy-socket': ['retire_project_pool'],
            }.get(case, [])
            self.assertEqual(events[1:], expected)
            self.assertEqual(pairs['target'].restart.call_count, int(case == 'degraded'))
            self.assertEqual(pairs['target'].start.call_count, int(case in ('stopped', 'unpublished')))
            pairs['target'].stop.assert_not_called()
            pairs['healthy'].restart.assert_not_called()

    def test_recovery_required_blocks_all_host_writes_for_its_project(self):
        for case in ('cutover', 'delete', 'unpublished', 'legacy-socket', 'degraded', 'stopped'):
            with self.subTest(case=case):
                self.scenario(case)

    def test_unreadable_or_unparseable_journal_blocks_mutation(self):
        for error in (OSError('unreadable journal'), sessions.SessionError('invalid journal')):
            with self.subTest(error=error):
                self.scenario('cutover', journal_error=error)

    def test_untracked_resources_block_mutation_without_adoption(self):
        self.scenario('legacy-socket', untracked=True)

    def test_existing_isolated_route_without_enabled_link_is_not_republished(self):
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            root = Path(work)
            project = PROJECTS['target']
            state = root / 'projects.json'
            state.write_text(json.dumps({'target': {'isolation_id': project}}))
            target, site, enabled = (root / name for name in ('isolated.conf', 'site', 'enabled'))
            target.write_text('isolated')
            site.symlink_to(target)
            for name, options in {
                'STATE_FILE': {'new': state},
                'project_host_configs': {'return_value': ('ordinary', 'isolated', 'legacy')},
                'isolated_site_path': {'return_value': target},
                'site_path': {'return_value': site},
                'site_link_path': {'return_value': enabled},
                'pool_path': {'return_value': root / 'pool'},
            }.items():
                stack.enter_context(patch.object(core, name, **options))
            stack.enter_context(patch.object(pilot, 'registered', return_value=({}, project, None)))
            start = stack.enter_context(patch.object(pilot, 'pair_for'))
            write = stack.enter_context(patch.object(core, 'set_isolated_route'))
            with redirect_stderr(io.StringIO()):
                core.recover_isolated_projects()
            start.assert_not_called()
            write.assert_not_called()
            self.assertFalse(enabled.exists())

    def test_startup_requests_windows_sync_once_after_recovery(self):
        events = []
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            root = Path(work)
            for name, options in {
                'config': {'return_value': {'dev_user': 'dev'}},
                'ensure_project_registry': {},
                'recover_engine_job': {},
                'recover_isolated_projects': {'side_effect': lambda: events.append('recovered')},
                'SOCKET_FILE': {'new': root / 'socket'},
                'request_windows_hosts_sync': {},
            }.items():
                stack.enter_context(patch.object(core, name, **options))
            stack.enter_context(patch.object(sessions, 'recovery_registry_lock', return_value=nullcontext()))
            stack.enter_context(patch.object(sessions, 'reconcile'))
            stack.enter_context(patch.object(core.os, 'chown'))
            stack.enter_context(patch.object(core.os, 'chmod'))
            stack.enter_context(patch.object(core.socket, 'socket'))
            stack.enter_context(patch.object(core.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000)))

            def finish():
                events.append('sync')
                raise StopIteration

            core.request_windows_hosts_sync.side_effect = finish
            with self.assertRaises(StopIteration):
                core.serve()
            self.assertEqual(events, ['recovered', 'sync'])
            core.request_windows_hosts_sync.assert_called_once_with()


class PendingHostingRecoveryTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(work)
        project_dir = self.root / 'projects' / 'demo'
        project_dir.mkdir(parents=True)
        self.source = project_dir / 'artisan'
        self.source.write_text('fixture source')
        self.site, self.enabled, self.target, self.pool, legacy = (
            self.root / name for name in ('site', 'enabled', 'protected', 'pool', 'socket'))
        self.certificate = self.root / 'demo.pem'
        self.certificate.write_text('fixture certificate')
        (self.root / 'demo-key.pem').touch()
        self.target.write_text('isolated')
        self.site.symlink_to(self.target)
        self.key = '5' * 32
        self.project = {'project_id': self.key, 'isolation_id': self.key, 'isolation_publish_pending': True,
                        'engine_status': 'failed', 'name': 'Demo', 'domain': 'demo.test',
                        'path': str(project_dir), 'webroot': 'public', 'https': True, 'database': False}
        self.state = self.root / 'projects.json'
        self.state.write_text(json.dumps({'demo': self.project}))
        for name, options in {
            'config': {'return_value': {'projects_dir': str(project_dir.parent)}},
            'STATE_FILE': {'new': self.state},
            'SECRET_FILE': {'new': self.root / 'credentials.json'},
            'ENGINE_JOB_FILE': {'new': self.root / 'engine.json'},
            'CERT_DIR': {'new': self.root},
            'site_path': {'return_value': self.site},
            'site_link_path': {'return_value': self.enabled},
            'pool_path': {'return_value': self.pool},
            'legacy_fpm_socket': {'return_value': legacy},
            'isolated_site_path': {'return_value': self.target},
            'nginx_backup_path': {'return_value': self.root / 'backup'},
            'project_host_configs': {'return_value': ('ordinary', 'isolated', 'legacy')},
            'protected_config_matches': {'side_effect': lambda path, text: path.is_file() and path.read_text() == text},
            'revoke_executor_sessions': {},
            'request_windows_hosts_sync': {'return_value': ''},
            'defer_php_fpm_reload': {},
            'run': {},
        }.items():
            self.enterContext(patch.object(core, name, **options))
        self.enterContext(patch.object(core.managed_services, 'action_pending', return_value=False))
        self.enterContext(patch.object(pilot, 'registry_lock', return_value=nullcontext()))
        self.enterContext(patch.object(pilot, 'registered', return_value=({'isolated': True}, self.key, None)))
        self.pair = self.enterContext(patch.object(pilot, 'pair_for')).return_value

    def delete(self):
        payload = {'op': 'delete_project', 'data': {'slug': 'demo', 'confirmation': 'demo', 'delete_database': False}}
        return json.loads(core.handle(json.dumps(payload).encode(), serialize=True))

    def test_activate_retries_and_syncs_the_original_hostname_after_commit(self):
        def verify_export_state():
            record = json.loads(self.state.read_text())['demo']
            self.assertEqual(record['domain'], 'demo.test')
            self.assertEqual(record['project_id'], self.key)
            self.assertEqual(record['engine_status'], 'ready')
            self.assertNotIn('isolation_publish_pending', record)
            self.assertTrue(self.enabled.is_symlink())
            return ''

        core.request_windows_hosts_sync.side_effect = verify_export_state
        self.assertEqual(core.change_project_isolation('demo', activate=True)['status'], 'running')
        self.pair.start.assert_called_once_with()
        core.revoke_executor_sessions.assert_called_once_with(self.key)
        core.request_windows_hosts_sync.assert_called_once_with()
        self.assertEqual(self.enabled.readlink(), self.site)
        self.assertEqual(self.site.readlink(), self.target)
        self.assertFalse(self.pool.exists())
        self.assertEqual(self.certificate.read_text(), 'fixture certificate')

    def mail_routes(self):
        self.project['local_mail'] = True
        self.state.write_text(json.dumps({'demo': self.project}))
        public = Path(self.project['path']) / 'public'
        old = core.nginx_conf('demo', 'demo.test', public, True, isolation_id=self.key)
        new = core.nginx_conf('demo', 'demo.test', public, True, isolation_id=self.key, local_mail=True)
        core.project_host_configs.return_value = ('ordinary', new, 'legacy')
        return old, new

    def test_active_mail_recovery_reloads_the_outer_route_once_without_restarting_the_pair(self):
        del self.project['isolation_publish_pending']
        old, new = self.mail_routes()
        self.target.write_text(old)
        self.enabled.symlink_to(self.site)
        self.pair.status.return_value = 'running'
        core.recover_isolated_projects()
        self.assertEqual(self.target.read_text(), new)
        core.revoke_executor_sessions.assert_called_once_with(self.key)
        core.run.assert_any_call(['/usr/bin/systemctl', 'reload', 'nginx'])
        core.run.reset_mock()
        core.recover_isolated_projects()
        core.run.assert_not_called()
        self.pair.start.assert_not_called()
        self.pair.restart.assert_not_called()

    def test_pending_mail_upgrades_only_the_exact_old_route_before_publication(self):
        old, new = self.mail_routes()
        self.target.write_text(old + '# unrelated\n')
        with self.assertRaises(core.InputError):
            core.change_project_isolation('demo', activate=True)
        core.revoke_executor_sessions.assert_not_called()
        self.target.write_text(old)
        core.revoke_executor_sessions.side_effect = lambda _: self.assertEqual(self.target.read_text(), old)
        self.pair.start.side_effect = lambda: self.assertEqual(self.target.read_text(), new)
        core.change_project_isolation('demo', activate=True)
        core.revoke_executor_sessions.assert_called_once_with(self.key)
        self.pair.start.assert_called_once_with()
        core.run.assert_any_call(['/usr/bin/systemctl', 'reload', 'nginx'])

    def test_pending_delete_cleans_only_verified_artifacts_and_preserves_source(self):
        def verify_export_state():
            self.assertEqual(json.loads(self.state.read_text()), {})
            return ''

        core.request_windows_hosts_sync.side_effect = verify_export_state
        self.assertTrue(self.delete()['ok'])
        self.pair.stop.assert_called_once_with()
        self.pair.start.assert_not_called()
        core.revoke_executor_sessions.assert_called_once_with(self.key)
        core.run.assert_not_called()
        core.defer_php_fpm_reload.assert_not_called()
        core.request_windows_hosts_sync.assert_called_once_with()
        self.assertFalse(self.site.is_symlink())
        self.assertFalse(self.target.exists())
        self.assertFalse(self.certificate.exists())
        self.assertEqual(self.source.read_text(), 'fixture source')

    def test_pending_controls_refuse_foreign_links_and_ordinary_deactivation(self):
        foreign = self.root / 'foreign'
        foreign.write_text('unrelated')
        self.enabled.symlink_to(foreign)
        with self.assertRaisesRegex(core.InputError, 'oczekujacego izolowanego HTTPS'):
            core.change_project_isolation('demo', activate=True)
        self.assertFalse(self.delete()['ok'])
        self.enabled.unlink()
        with self.assertRaisesRegex(core.InputError, 'Ponow aktywacje'):
            core.change_project_isolation('demo', activate=False)
        self.assertEqual(json.loads(self.state.read_text()), {'demo': self.project})
        self.assertEqual(foreign.read_text(), 'unrelated')
        self.assertFalse(self.pool.exists())
        self.pair.start.assert_not_called()
        self.pair.stop.assert_not_called()
        core.revoke_executor_sessions.assert_not_called()
        core.request_windows_hosts_sync.assert_not_called()


if __name__ == '__main__':
    unittest.main()
