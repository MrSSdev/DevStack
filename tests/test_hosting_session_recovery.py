"""Deterministic startup recovery with the production session gate."""
from contextlib import ExitStack, redirect_stderr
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


if __name__ == '__main__':
    unittest.main()
