"""Engine coordinator tests; no root, systemd, network or Composer required."""
from contextlib import ExitStack, nullcontext
import importlib.util
import json
import pathlib
import queue
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "daemon"))
import paperclip_project_cap as caps
import project_pilot as pilot

spec = importlib.util.spec_from_file_location(
    "engine_daemon", pathlib.Path(__file__).resolve().parents[1] / "daemon" / "devstackd.py"
)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


class EngineJobTests(unittest.TestCase):
    def create_installer_project(self, *, database=False, https=True, failure=None, backend_error=None,
                                 isolated_mariadb=False, scaffold_failure=None, share=False, git_result=None,
                                 github=None, logical=False, local_mail=False, explicit_transport=True):
        slug = "demo"
        neighbor = {"project_id": "a" * 32, "engine_status": "ready"}
        tool = {"installed": "5.33.0", "starter_kits": [{"id": "none", "label": "Blade"}],
                "installer_options": []}
        driver = "mariadb" if database else "sqlite"
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            root = pathlib.Path(work)

            def use(module, name, **options):
                return stack.enter_context(patch.object(module, name, **options))

            def start_engine_phase(job, state, action, args, message, settings=None):
                self.assertIs(settings.get('local_mail', False), local_mail)
                self.assertNotIn('local_git', job['request'])
                self.assertNotIn('local_git', settings)
                self.assertNotIn('github', job['request'])
                self.assertNotIn('github', settings)
                if share:
                    self.assertNotIn('paperclip', job['request'])
                    self.assertNotIn('paperclip', settings)
                    self.assertNotIn(job['paperclip']['company'], json.dumps([args, settings]))
                if isolated_mariadb:
                    self.assertEqual(settings['database_transport'], 'isolated-unix')
                    self.assertEqual((settings['db_name'], settings['db_user']), d._isolated_db_identifiers(slug))
                job.update(state=state, unit=f"devstack-engine-{job['id']}-{action}", message=message)
                d.write_json_atomic(d.ENGINE_JOB_FILE, job)

            def registration(_cfg, state, slug):
                record = state[slug]
                self.assertIs(record["local_mail"], local_mail)
                self.assertEqual(record["project_id"], record["isolation_id"])
                if isolated_mariadb:
                    self.assertIn("isolated_database_owner", record)
                    self.assertTrue(record['database'])
                    self.assertEqual(d.read_json(d.SECRET_FILE)[slug]['project_id'], record['project_id'])
                else:
                    self.assertTrue(pilot.supports_isolated_https(record["webroot"], record))
                return {"isolated": True}, record["project_id"], None

            def run(args):
                if (failure == "validation" and args == ["/usr/sbin/nginx", "-t"]
                        or failure == "reload" and args == ["/usr/bin/systemctl", "reload", "nginx"]):
                    raise RuntimeError("private diagnostic")

            use(d, "config", return_value={"dev_user": "dev", "projects_dir": str(root / "projects")})
            use(d, "STATE_FILE", new=root / "projects.json")
            use(d, "SECRET_FILE", new=root / "credentials.json")
            use(d, "ENGINE_JOB_FILE", new=root / "job.json")
            use(d, "ENGINE_DB_FILE", new=root / "reservation.json")
            use(d, "ENGINE_RESULTS", new=queue.SimpleQueue())
            use(d, "require_engine_auth")
            use(d, "engine_tool_status", return_value=tool)
            use(d, "start_engine_phase", side_effect=start_engine_phase)
            use(d, "require_mariadb_available")
            use(d, "mailpit_status", return_value="active")
            if isolated_mariadb:
                import project_isolation_preflight as preflight
                witness = ['a1b23456-aaaa-bbbb-cccc-a123456789ab', 'b'*32, 436, 21, 7342]
                def pin(*, expected=None):
                    if expected is not None and expected != witness:
                        raise ValueError('stale pin')
                    return nullcontext((71, witness))

                use(d, '_isolated_mariadb_pin', side_effect=pin)
                account = use(d.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=1234))
                use(d, '_recorded_project_fpm_socket', return_value=witness)
                use(d, 'protected_config_matches', side_effect=lambda path, text: path.read_text() == text)
                import project_lifecycle as lifecycle
                use(lifecycle, 'unit_state', return_value='absent')
                use(pilot, 'registered', side_effect=lambda name, **_: registration(None, d.read_json(d.STATE_FILE), name))
                use(pilot, 'journal', side_effect=lambda key: root / ('pilot-' + key))
                def show(argv, **kwargs):
                    self.assertEqual(argv[:2], ['/usr/bin/systemctl', 'show'])
                    self.assertEqual(argv[-1], 'devstack-engine-' + d.engine_job()['id'] + '-scaffold.service')
                    if scaffold_failure == 'unit':
                        return SimpleNamespace(stdout='Id=' + argv[-1] + '\nLoadState=loaded\nActiveState=active\n')
                    return SimpleNamespace(stdout='Id=' + argv[-1] + '\nLoadState=not-found\nActiveState=inactive\n')
                use(d.subprocess, 'run', side_effect=show)
                drop = use(d, 'drop_db')
                use(d, '_create_isolated_db', side_effect=lambda slug, fd, password:
                    (*d._isolated_db_identifiers(slug), password))
                use(preflight, 'read_control_json', side_effect=lambda path, **options: d.read_json(path))
            else:
                db = (*d.db_identifiers(slug), "fixture")
                use(d, "reserve_engine_database", return_value=db)
                use(d, "prepared_engine_database", return_value=db)
            use(d, "ensure_project_paths", return_value=root / "projects" / slug / "public")
            public_access = use(d, "grant_public_access")
            use(d, "mkcert_for", return_value=[])
            use(d, "request_windows_hosts_sync", return_value="")
            deferred_fpm = use(d, "defer_php_fpm_reload")
            use(d, "revoke_executor_sessions")
            for name, suffix in (("site_path", ".site"), ("site_link_path", ".enabled"),
                                 ("pool_path", ".pool"), ("legacy_fpm_socket", ".socket")):
                use(d, name, side_effect=lambda slug, suffix=suffix: root / (slug + suffix))
            use(d.managed_services, "action_pending", return_value=False)
            use(pilot, "registry_lock", return_value=nullcontext())
            use(pilot, "registration", side_effect=registration)
            backend_check = use(pilot, "require_backend", side_effect=(
                [None, pilot.UnsupportedIsolationBackend("backend lost")] if failure == "backend lost" else backend_error))
            pair_for = use(pilot, "pair_for")
            pair = pair_for.return_value
            pair.php.endpoint = root / 'php' / 'sockets' / 'php.sock'
            pair.http.endpoint = root / 'http' / 'sockets' / 'http.sock'
            pair.start.return_value = "running"
            if failure == "startup":
                pair.start.side_effect = RuntimeError("private diagnostic")
            elif failure == "backend recheck":
                pair_for.side_effect = pilot.UnsupportedIsolationBackend("backend changed")
            command = use(d, "run", side_effect=run)
            d.write_json_atomic(d.STATE_FILE, {"neighbor": neighbor})

            payload = {"slug": slug, "name": "Demo", "domain": "demo.test", "webroot": "public",
                       "database": database, "https": https, "engine": "laravel", "starter_kit": "none"}
            if logical:
                payload["database"] = driver
            if local_mail:
                payload["local_mail"] = True
            def setup_git(slug, *, initialize):
                self.assertTrue(initialize)
                self.assertEqual(d.read_json(d.STATE_FILE)[slug]['engine_status'], 'ready')
                return {'state': git_result, 'message': 'Git'}
            import project_local_git
            git = use(project_local_git, 'operate', side_effect=setup_git)
            if git_result:
                use(d, 'require_local_git_admin')
                payload['local_git'] = True
            if github:
                import github_projects
                use(github_projects, 'validate_creation')
                assignment = use(github_projects, 'assign_new', side_effect=ValueError() if github == 'stale' else None)
                payload['github'] = dict(revision='c' * 64, repositories=[dict(id=101, access='ask')])
            if isolated_mariadb:
                self.assertFalse(d.SECRET_FILE.exists(), "Cover a first database project with no credentials file")
                if not logical and explicit_transport:
                    payload['database_transport'] = 'isolated-unix'
            if share:
                import paperclip_admin
                use(paperclip_admin, 'require_admin_mode')
                payload['paperclip'] = {
                    'company': '40000000-0000-4000-8000-000000000033', 'company_revision': 'a' * 64,
                    'remote': None, 'remote_revision': None, 'revision': 'b' * 64,
                    'profile': 'developer', 'services': ['mariadb'] if isolated_mariadb else [],
                }
            reply = json.loads(d.handle(json.dumps({"op": "create", "data": payload}).encode(), serialize=True))
            self.assertTrue(reply["ok"], reply)
            job = d.engine_job()
            self.assertEqual(reply["result"]["job_id"], job["id"])
            self.assertNotIn(slug, d.read_json(d.STATE_FILE))
            source = root / "projects" / slug / "source.txt"
            source.parent.mkdir(parents=True)
            source.write_text("scaffolded source")
            receipt = {"scaffolded": True, "driver": driver, "webroot": "public", "installer_options": {}}
            if local_mail:
                receipt["local_mail"] = True
            if isolated_mariadb:
                self.assertEqual(d.engine_database_record(job)['project_id'], job['project_id'])
                receipt['database_transport'] = 'isolated-unix'
            if scaffold_failure:
                record = d.read_json(d.ENGINE_DB_FILE)
                if scaffold_failure == 'uid':
                    account.return_value.pw_uid += 1
                elif scaffold_failure == 'pin':
                    witness[1] = 'd' * 32
                elif scaffold_failure == 'job':
                    record['id'] = 'f' * 32
                elif scaffold_failure == 'phase':
                    record['phase'] = 'preparing'
                elif scaffold_failure == 'identity':
                    record['project_id'] = 'b' * 32
                elif scaffold_failure == 'legacy-record':
                    del record['installer_uid']
                d.write_json_atomic(d.ENGINE_DB_FILE, record)
                original = d.ENGINE_DB_FILE.read_bytes()
                d.ENGINE_RESULTS.put((job['id'], job['unit'], 'scaffold',
                                      {'ok': False, 'keep_db': scaffold_failure == 'uncertain'}))
                d.poll_engine_results()
                self.assertEqual(d.public_engine_job()['state'], 'failed')
                self.assertNotIn('paperclip', d.engine_job())
                self.assertNotIn('share_registration', d.engine_job())
                self.assertNotIn('installer_uid', d.public_engine_job())
                self.assertNotIn(slug, d.read_json(d.STATE_FILE))
                held = d._held_database_path(slug)
                if scaffold_failure == 'confirmed':
                    self.assertFalse(d.ENGINE_DB_FILE.exists())
                    self.assertTrue(held.read_bytes() == original)
                    with self.assertRaisesRegex(d.InputError, 'rezerwację MariaDB'):
                        d.create({k: v for k, v in payload.items() if k not in ('database_transport', 'paperclip')})
                else:
                    self.assertTrue(d.ENGINE_DB_FILE.read_bytes() == original)
                    self.assertFalse(held.exists())
                drop.assert_not_called()
                return
            d.ENGINE_RESULTS.put((job["id"], job["unit"], "scaffold", {"ok": True, "result": receipt}))
            d.poll_engine_results()
            if git_result and not failure:
                git.assert_called_once_with(slug, initialize=True)
            else:
                git.assert_not_called()
            self.assertNotIn('local_git', d.engine_job())
            self.assertEqual(source.read_text(), "scaffolded source")
            registry = d.read_json(d.STATE_FILE)
            self.assertEqual(registry["neighbor"], neighbor)
            job = d.public_engine_job()
            site, link, pool = (root / f"{slug}.{suffix}" for suffix in ("site", "enabled", "pool"))
            backend_unsupported = isinstance(backend_error, pilot.UnsupportedIsolationBackend)
            if isolated_mariadb or share or github:
                self.assertEqual(backend_check.call_count, 2)
            elif database or not https:
                backend_check.assert_not_called()
            else:
                backend_check.assert_called_once_with()
            if (backend_error is not None and not backend_unsupported) or failure in ("backend recheck", "backend lost"):
                self.assertEqual(registry, {"neighbor": neighbor})
                self.assertEqual(job["state"], "failed")
                self.assertIn("Nie potwierdzono izolowanego HTTPS", job["message"])
                self.assertFalse(any(path.exists() or path.is_symlink() for path in (site, link, pool)))
                self.assertEqual(pair_for.call_count, int(failure == "backend recheck"))
                command.assert_not_called()
                deferred_fpm.assert_not_called()
                return

            project = registry[slug]
            project_id = project["project_id"]
            if github:
                self.assertNotIn('github', d.engine_job())
                self.assertNotIn('github', project)
                if git_result == 'created' and not failure:
                    assignment.assert_called_once_with(slug, project_id, payload['github'])
                    self.assertIn('Nie potwierdzono przypisania' if github == 'stale' else 'Przypisano repozytoria',
                                  job['message'])
                    self.assertEqual(project['engine_status'], 'ready')
                else:
                    assignment.assert_not_called()
            if share:
                self.assertNotIn('paperclip', job)
                self.assertNotIn('share_registration', job)
                self.assertNotIn('paperclip', project)
                if failure or git_result and git_result != 'created':
                    self.assertNotIn('paperclip', d.engine_job())
                    self.assertNotIn('share_registration', d.engine_job())
                    if not failure:
                        self.assertIn('Wstrzymano', job['message'])
                else:
                    self.assertEqual(d.engine_job()['paperclip'], payload['paperclip'])
                    self.assertEqual(d.engine_job()['share_registration'], project_id)
            self.assertNotIn("agent_grants", project)
            binding = "e" * 64
            with patch.object(caps, "state_directory", return_value=root / "caps"), \
                 patch.object(caps.sessions, "private_directory", side_effect=pathlib.Path.lstat), \
                 patch.object(caps, "live_binding", return_value=binding):
                cap = caps.read(project_id)
                self.assertEqual(cap["profile"], "none")
                for profile in ("read-only", "developer"):
                    self.assertFalse(caps.allows(cap, profile, binding=binding))

            if database and not isolated_mariadb or not https or backend_unsupported:
                pair_for.assert_not_called()
                public_access.assert_called_once()
                deferred_fpm.assert_called_once()
                self.assertNotIn("isolation_id", project)
                self.assertTrue(pool.is_file() and not site.is_symlink() and link.is_symlink())
                self.assertEqual((job["state"], project["engine_status"]), ("succeeded", "ready"))
                if backend_unsupported:
                    self.assertIn("Projekt dziala przez zwykle HTTPS", job["message"])
                    self.assertIn("Bubblewrap 0.13.1 lub nowszego", job["message"])
                    self.assertIs(project["https"], True)
                    self.assertIn("ssl_certificate ", site.read_text())
                else:
                    self.assertIn("Projekt bez izolowanego HTTPS", job["message"])
                return

            self.assertEqual(project["isolation_id"], project_id)
            self.assertFalse(pool.exists())
            public_access.assert_called_once()
            deferred_fpm.assert_not_called()
            self.assertEqual(pair_for.call_count, 1 + int(bool(isolated_mariadb and failure)))
            pair_for.assert_any_call({"isolated": True}, project_id, provision=True)
            pair.start.assert_called_once_with()
            expected_commands = []
            if failure != "startup":
                self.assertTrue(site.is_symlink())
                self.assertIn(f"/run/devstack-pilot-{project_id}-http/sockets/http.sock", site.read_text())
                expected_commands.append(["/usr/sbin/nginx", "-t"])
                if failure != "validation":
                    expected_commands.append(["/usr/bin/systemctl", "reload", "nginx"])
            else:
                self.assertFalse(site.exists() or site.is_symlink())
            self.assertEqual([call.args[0] for call in command.call_args_list], expected_commands)
            if failure:
                self.assertEqual((job["state"], project["engine_status"]), ("failed", "failed"))
                self.assertIn("Nie potwierdzono izolowanego HTTPS", job["message"])
                self.assertNotIn("private diagnostic", job["message"])
                self.assertIs(project["isolation_publish_pending"], True)
                self.assertFalse(link.is_symlink())
                pair.stop.assert_called_once_with()
            else:
                self.assertEqual((job["state"], project["engine_status"]), ("succeeded", "ready"))
                self.assertIn("Izolowane HTTPS aktywne", job["message"])
                self.assertNotIn("isolation_publish_pending", project)
                self.assertTrue(link.is_symlink())
                pair.stop.assert_not_called()
            if isolated_mariadb:
                self.assertEqual(d.read_json(d.SECRET_FILE)[slug]['project_id'], project_id)
                self.assertFalse(d.ENGINE_DB_FILE.exists())
                held = d._held_database_path(slug)
                self.assertEqual(held.exists(), bool(failure))
                if not failure:
                    self.assertEqual(project['isolated_database_run_boot'], witness[0])
                    return
                self.assertNotIn('isolated_database_run_boot', project)
                original = held.read_bytes()
                credentials = d.SECRET_FILE.read_bytes()
                legacy = {'id': 'c' * 32, 'slug': 'neighbor-db'}
                use(d, 'create_db', side_effect=lambda name, password: (*d.db_identifiers(name), password))
                self.assertEqual(d.reserve_engine_database(legacy)[:2], d.db_identifiers(legacy['slug']))
                active = d.ENGINE_DB_FILE.read_bytes()
                self.assertTrue(held.read_bytes() == original)
                self.assertEqual(d.engine_database_record(legacy)['id'], legacy['id'])
                account.return_value.pw_uid += 1
                with self.assertRaises(RuntimeError), d._project_fpm_database_pin(slug, project_id=project_id):
                    self.fail('Changed installer may not adopt a held claim')
                account.return_value.pw_uid -= 1
                witness[1] = 'c' * 32
                with self.assertRaises(ValueError), d._project_fpm_database_pin(slug, project_id=project_id):
                    self.fail('Changed database may not adopt a held claim')
                witness[1] = 'b' * 32
                self.assertTrue(held.read_bytes() == original)
                pair.start.side_effect = None
                d.change_project_isolation(slug, activate=True)
                self.assertFalse(held.exists())
                self.assertTrue(link.is_symlink())
                self.assertEqual(d.read_json(d.STATE_FILE)[slug]['isolated_database_run_boot'], witness[0])
                self.assertTrue(d.SECRET_FILE.read_bytes() == credentials)
                self.assertTrue(d.ENGINE_DB_FILE.read_bytes() == active)
                drop.assert_not_called()

    def test_create_rpc_isolated_mariadb_uses_owned_reservation_for_first_project(self):
        for failure in (None, "startup"):
            with self.subTest(failure=failure):
                self.create_installer_project(database=True, isolated_mariadb=True, failure=failure)

    def test_paperclip_choice_preserves_isolated_database_recovery_and_stays_private(self):
        for scenario in ({}, {'failure': 'startup'}, {'scaffold_failure': 'confirmed'}, {'scaffold_failure': 'uncertain'}):
            with self.subTest(scenario=scenario):
                self.create_installer_project(database=True, isolated_mariadb=True, share=True, **scenario)
        self.create_installer_project(share=True)

    def test_logical_database_selection_and_legacy_requests(self):
        for choice, engine, https, expected, isolated in (
                ('none', 'none', True, False, False), ('sqlite', 'laravel', True, False, False),
                ('mariadb', 'laravel', True, True, True), (True, 'laravel', True, True, True)):
            resolved = d.creation_database(dict(database=choice, engine=engine, https=https))
            self.assertIs(resolved['database'], expected)
            self.assertEqual(resolved.get('database_transport'), 'isolated-unix' if isolated else None)
        for invalid in (dict(database='sqlite'), dict(database='none', engine='laravel'),
                        dict(database='mariadb', engine='laravel', https=True, database_transport='isolated-unix'),
                        dict(database=True, engine='laravel', https=True, database_transport='tcp'),
                        dict(database=False, engine='laravel', https=True, database_transport='isolated-unix'),
                        dict(database='isolated-mariadb'), dict(database=1)):
            with self.subTest(invalid=invalid), self.assertRaises(d.InputError):
                d.creation_database(invalid)

    def test_automatic_transport_and_independent_local_mail_opt_in(self):
        self.create_installer_project(logical=True, local_mail=True, share=True, git_result='created',
                                      github='ok', database=True, isolated_mariadb=True)
        self.create_installer_project(database=True, isolated_mariadb=True, explicit_transport=False)
        self.create_installer_project(logical=True, local_mail=True)

    def test_create_refuses_nonisolated_database_before_any_project_side_effect(self):
        with patch.object(d, 'ensure_engine_idle') as idle, patch.object(d, 'create_environment') as create, \
             patch.object(d, 'reserve_engine_database') as reserve, patch.object(d, 'write_json_atomic') as write:
            for value in (True, 'mariadb'):
                for engine, https in (('none', True), ('none', False), ('laravel', False), ('other', True)):
                    with self.subTest(value=value, engine=engine, https=https), self.assertRaisesRegex(d.InputError, 'HTTPS'):
                        d.create(dict(database=value, engine=engine, https=https))
            for op in (idle, create, reserve, write):
                op.assert_not_called()

    def test_required_isolation_cannot_fall_back_to_shared_pool(self):
        request = dict(slug="demo", name="Demo", domain="demo.test", database="mariadb",
                       https=True, engine="laravel", starter_kit="none")
        with patch.object(d, 'ensure_engine_idle'), patch.object(d, 'require_engine_auth'), \
             patch.object(pilot, 'require_backend', side_effect=pilot.UnsupportedIsolationBackend()), \
             patch.object(d, 'reserve_engine_database') as reserve, patch.object(d, 'write_json_atomic') as write, \
             self.assertRaisesRegex(d.InputError, 'izolacji PHP'):
            d.create(request)
        reserve.assert_not_called()
        write.assert_not_called()
        self.create_installer_project(logical=True, failure="backend lost", database=True, isolated_mariadb=True)
        self.create_installer_project(logical=True, failure="backend lost", share=True)
        self.create_installer_project(logical=True, failure="backend lost", git_result='created', github='ok')

    def test_local_git_only_after_publication_and_before_paperclip(self):
        for scenario in ({'git_result': 'created'}, {'git_result': 'conflict'},
                         {'git_result': 'created', 'failure': 'startup'},
                         {'git_result': 'created', 'database': True, 'isolated_mariadb': True}):
            with self.subTest(scenario=scenario):
                self.create_installer_project(share=True, **scenario)

    def test_github_only_after_publication_and_confirmed_git(self):
        for scenario in (dict(git_result='created', github='ok'),
                         dict(git_result='created', github='stale'),
                         dict(git_result='conflict', github='ok'),
                         dict(git_result='created', database=True, isolated_mariadb=True, github='ok')):
            with self.subTest(scenario=scenario):
                self.create_installer_project(share=True, **scenario)

    def test_only_confirmed_failed_scaffold_can_leave_the_global_slot(self):
        for case in ('confirmed', 'uid', 'pin', 'job', 'phase', 'identity', 'legacy-record', 'unit', 'uncertain'):
            with self.subTest(case=case):
                self.create_installer_project(database=True, isolated_mariadb=True, scaffold_failure=case)

    def test_database_probe_timeout_retries_only_before_restarting_hosting(self):
        import project_isolation_preflight as preflight
        import project_lifecycle as lifecycle

        slug, key = 'demo', 'a' * 32
        witness = ['a1b23456-aaaa-bbbb-cccc-a123456789ab', 'b' * 32, 436, 21, 7342]
        state = {slug: dict(project_id=key, isolated_database_owner='e' * 32, engine_status='ready')}
        self.enterContext(patch.object(preflight, 'read_control_json', return_value=state))
        self.enterContext(patch.object(d, 'engine_busy', return_value=False))
        self.enterContext(patch.object(d.managed_services, 'action_pending', return_value=False))
        self.enterContext(patch.object(d, '_isolated_mariadb_pin', side_effect=lambda **_: nullcontext((71, witness))))
        self.enterContext(patch.object(d, '_registered_isolated_database'))
        self.enterContext(patch.object(pilot, 'registered', return_value=({}, key, None)))
        self.enterContext(patch.object(d, 'project_host_configs', return_value=('', 'canonical', '')))
        self.enterContext(patch.object(d, 'isolated_route_matches', return_value=True))
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(d, 'legacy_fpm_socket', return_value=root / 'legacy'))
        pair = self.enterContext(patch.object(pilot, 'pair_for')).return_value
        pair.status.side_effect = [lifecycle.LifecycleBusy(), lifecycle.EndpointProbeTimeout('php'), 'running']
        self.enterContext(patch.object(d, '_recorded_project_fpm_socket',
                                       return_value=[witness[0], 'c' * 32, 427, 21, 7324]))
        revoke = self.enterContext(patch.object(d, 'revoke_executor_sessions'))
        check = self.enterContext(patch.object(d, '_require_project_fpm_database',
                                               side_effect=lifecycle.EndpointProbeTimeout('http')))

        snapshot = {}
        d.recover_registered_mariadb_sites(snapshot)
        d.recover_registered_mariadb_sites(snapshot)
        revoke.assert_not_called()
        pair.restart.assert_not_called()
        d.recover_registered_mariadb_sites(snapshot)
        d.recover_registered_mariadb_sites(snapshot)
        self.assertEqual(pair.status.call_count, 3)
        revoke.assert_called_once_with(key, database_restart=True)
        pair.restart.assert_called_once_with()
        check.assert_called_once_with(slug, key, witness)

    def test_cold_database_pair_requires_changed_boot_and_durable_run_intent(self):
        import project_isolation_preflight as preflight
        import project_lifecycle as lifecycle

        slug, key = 'demo', 'a' * 32
        previous = 'a1b23456-aaaa-bbbb-cccc-a123456789ab'
        witness = ['b' + previous[1:], 'c' * 32, 436, 21, 7342]
        name, user = d._isolated_db_identifiers(slug)
        project = dict(project_id=key, isolation_id=key, isolated_database_owner='e' * 32, engine_status='ready',
                       database=True, https=True, webroot='public', engine='laravel', db_name=name, db_user=user)
        spec = dict(isolated_database=True, isolated=True, settings={'local_mail': False})
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            root = pathlib.Path(work)
            def use(module, name, **options):
                return stack.enter_context(patch.object(module, name, **options))
            stack.enter_context(patch.dict(sys.modules, {'devstackd': d}))
            use(d, 'STATE_FILE', new=root / 'projects.json')
            use(d, 'engine_busy', return_value=False)
            use(d.managed_services, 'action_pending', return_value=False)
            use(d, 'SECRET_FILE', new=root / 'credentials.json')
            credential = dict(project_id=key, reservation_id=project['isolated_database_owner'],
                              name=name, user=user, password='x' * 48)
            d.write_json_atomic(d.SECRET_FILE, {slug: credential})
            use(d, 'project_host_configs', return_value=('', 'canonical', ''))
            route = use(d, 'isolated_route_matches', return_value=True)
            use(d, 'legacy_fpm_socket', return_value=root / 'legacy')
            use(d, '_isolated_mariadb_pin', side_effect=lambda **_: nullcontext((71, witness)))
            use(d, '_recorded_project_fpm_socket', return_value=witness)
            revoke = use(d, 'revoke_executor_sessions')
            use(preflight, 'read_control_json', side_effect=lambda path, **_: d.read_json(path))
            use(pilot, 'registered', return_value=(spec, key, None))
            use(pilot, 'read_control_json', side_effect=lambda *a, **k: d.read_json(d.STATE_FILE))
            use(pilot, 'protected_control')
            use(pilot, 'journal', return_value=root)
            use(pilot, 'revoke_registered_sessions')
            pair = use(pilot, 'pair_for').return_value
            use(pilot, 'RegisteredPair', return_value=pair)
            pair.php.endpoint = root / 'php' / 'sockets' / 'php.sock'
            pair.http.endpoint = root / 'http' / 'sockets' / 'http.sock'
            unit = use(lifecycle, 'unit_state', return_value='absent')
            pair.status.return_value = 'stopped'
            def persist(**changes):
                d.write_json_atomic(d.STATE_FILE, {slug: {**project, **changes}, 'neighbor': {'engine_status': 'ready'}})
            def intent():
                return d.read_json(d.STATE_FILE)[slug]['isolated_database_run_boot']
            for fields in ({}, {'isolated_database_run_boot': None}, {'isolated_database_run_boot': 'bad'},
                           {'isolated_database_run_boot': witness[0]},
                           {'isolated_database_run_boot': previous, 'isolation_publish_pending': True}):
                persist(**fields)
                d.recover_registered_mariadb_sites({})
            persist(isolated_database_run_boot=previous)
            d.write_json_atomic(d.SECRET_FILE, {slug: dict(credential, reservation_id='f' * 32)})
            d.recover_registered_mariadb_sites({})
            d.write_json_atomic(d.SECRET_FILE, {slug: credential})
            for state in ('inactive', 'failed'):
                unit.return_value = state
                d.recover_registered_mariadb_sites({})
            unit.return_value = 'absent'
            route.return_value = False
            d.recover_registered_mariadb_sites({})
            route.return_value = True
            pair.http.endpoint.parent.parent.mkdir()
            d.recover_registered_mariadb_sites({})
            pair.http.endpoint.parent.parent.rmdir()
            pair.start.assert_not_called()
            revoke.assert_not_called()

            def launch():
                if pair.start.call_count == 1:
                    self.assertEqual(intent(), witness[0])
                pair.status.return_value = 'running'
                return 'running'
            pair.start.side_effect = launch
            d.recover_registered_mariadb_sites({})
            pair.start.assert_called_once_with()
            revoke.assert_called_once_with(key, database_restart=False)
            self.assertEqual(d.read_json(d.STATE_FILE)['neighbor'], {'engine_status': 'ready'})
            pair.status.return_value = 'stopped'
            d.recover_registered_mariadb_sites({})  # Core restarted in the same boot
            pair.start.assert_called_once_with()
            for action, target in (('stop', slug), ('stop-id', key)):
                persist(isolated_database_run_boot=previous)
                pair.stop.side_effect = RuntimeError('unconfirmed stop')
                with self.assertRaises(RuntimeError):
                    pilot.control(action, target)
                self.assertIsNone(intent())
                d.recover_registered_mariadb_sites({})
                pair.start.assert_called_once_with()
            pair.restart.assert_not_called()
            pilot.control('start', slug)
            self.assertEqual(intent(), witness[0])
            witness[0] = 'c' + previous[1:]
            pair.status.return_value = 'stopped'
            pair.start.reset_mock()
            pair.start.side_effect = RuntimeError('failed cold launch')
            for _ in range(2):
                d.recover_registered_mariadb_sites({})
            pair.start.assert_called_once_with()
            self.assertEqual(intent(), witness[0])

    def test_create_rpc_auto_isolates_supported_laravel_and_keeps_paperclip_denied(self):
        self.create_installer_project()

    def test_create_rpc_reports_unsupported_hosting_without_enrolling(self):
        self.create_installer_project(https=False)

    def test_create_rpc_keeps_ordinary_https_when_backend_is_known_unsupported(self):
        self.create_installer_project(backend_error=pilot.UnsupportedIsolationBackend("old or missing"))

    def test_create_rpc_fails_closed_when_backend_check_is_inconclusive(self):
        self.create_installer_project(backend_error=ValueError("could not verify backend"))

    def test_create_rpc_reports_isolation_failure_without_ordinary_fallback(self):
        for failure in ("backend recheck", "startup", "validation", "reload"):
            with self.subTest(failure=failure):
                self.create_installer_project(failure=failure)

    def test_unit_runs_official_adapter_as_developer_not_root(self):
        with patch.object(d, "config", return_value={"dev_user": "dev"}), \
             patch.object(d.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1000, pw_dir="/home/dev")):
            args = d.engine_unit_args("devstack-engine-" + "a"*32 + "-scaffold",
                                      "scaffold", ["demo", "livewire"], 950)
        self.assertIn("--uid=dev", args)
        self.assertIn("--property=NoNewPrivileges=yes", args)
        self.assertIn("--property=ProtectSystem=strict", args)
        self.assertIn("--setenv=HOME=/home/dev", args)
        self.assertEqual(args[-5:], [d.ENGINE_RUNNER, "laravel", "scaffold", "demo", "livewire"])
        self.assertNotIn("--force", args)

    def test_engine_refuses_existing_path_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            (base / "demo").mkdir()
            with patch.object(d, "ENGINE_JOB_FILE", base / "job.json"), \
                 patch.object(d, "STATE_FILE", base / "state.json"), \
                 patch.object(d, "config", return_value={"projects_dir": str(base)}), \
                 patch.object(d, "start_engine_phase") as start:
                with self.assertRaises(d.InputError):
                    d.create({"slug":"demo", "name":"Demo", "domain":"demo.test", "webroot":"public",
                              "database":True, "https":True, "engine":"laravel", "starter_kit":"livewire"})
                start.assert_not_called()
            self.assertTrue((base / "demo").is_dir())

    def test_no_engine_uses_existing_create_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(d, "ENGINE_JOB_FILE", pathlib.Path(tmp) / "job.json"), \
                 patch.object(d, "create_environment", return_value={"message":"ok"}) as create:
                self.assertEqual(d.create({"engine":"none"}), {"message":"ok"})
                create.assert_called_once_with({"engine":"none"})

    def test_completed_isolated_publication_survives_interrupted_job_finalization(self):
        slug = 'demo'
        project, job_id = 'e'*32, 'f'*32
        job = {'id':job_id, 'project_id':project, 'slug':slug, 'engine':'laravel', 'action':'create'}
        for actual in (project, 'a'*32):
            with self.subTest(actual=actual):
                state = {slug:{'project_id':actual, 'isolation_id':actual, 'engine':'laravel',
                               'engine_status':'ready', 'isolated_database_owner':job_id}}
                with patch.object(d, 'read_json', return_value=state), \
                     patch.object(d, 'write_json_atomic') as write, \
                     patch.object(d, 'release_engine_database', return_value=''):
                    d.finish_engine_job(dict(job), success=False, message='Interrupted')
                    write.assert_called_once()
                    self.assertEqual(write.call_args.args[0], d.ENGINE_JOB_FILE)
                    self.assertEqual(write.call_args.args[1]['state'], 'failed')
                    self.assertEqual(state[slug]['engine_status'], 'ready')

    def test_job_state_hides_internal_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "job.json"
            with patch.object(d, "ENGINE_JOB_FILE", path):
                d.write_json_atomic(path, {"id":"a"*32, "action":"create", "state":"scaffolding",
                                           "message":"working", "request":{"internal":"value"}})
                self.assertTrue(d.engine_busy())
                self.assertNotIn("request", d.public_engine_job())
                with self.assertRaises(d.InputError):
                    d.engine_tool_action({"engine":"laravel", "action":"update-tool"})

    def test_invalid_tool_result_is_rejected(self):
        self.assertEqual(d.sanitize_tool_result({"composer":True,"installed":"5.33.0"}),
                         {"composer":True,"installed":"5.33.0"})
        with self.assertRaises(RuntimeError):
            d.sanitize_tool_result({"composer":True,"installed":"arbitrary output"})

    def test_discovered_kit_metadata_is_sanitized(self):
        base = {"composer": True, "installed": "5.33.0"}
        kits = [{"id": "none", "label": "Blade"}, {"id": "new-kit", "label": "New Kit"}]
        self.assertEqual(d.sanitize_tool_result({**base, "starter_kits": kits})["starter_kits"], kits)
        for invalid in ([{"id": "--force", "label": "Bad"}], [kits[0], kits[0]],
                        [{"id": "none", "label": "Bad\ntext"}], [{"id": "none", "label": "Blade", "flags": ["--force"]}], []):
            with self.assertRaises(RuntimeError):
                d.sanitize_tool_result({**base, "starter_kits": invalid})

    def test_framework_options_and_public_root_are_checked_before_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            fields = [{"id": "teams", "label": "Teams", "default": "no", "kits": ["livewire"],
                       "when": {}, "choices": [{"id":"no","label":"No"}, {"id":"yes","label":"Yes"}]}]
            tool = {"composer":True, "installed":"5.33.0",
                    "starter_kits":[{"id":"none","label":"Blade"},{"id":"livewire","label":"Livewire"}],
                    "installer_options":fields}
            self.assertEqual(d.sanitize_tool_result(tool), tool)
            for invalid in ([{**fields[0], "flags": ["--force"]}], [{**fields[0], "when": {"unknown": ["yes"]}}],
                            [{**fields[0], "kits": ["missing"]}], [{**fields[0], "default": "--force"}]):
                with self.assertRaises(RuntimeError):
                    d.sanitize_tool_result({**tool, "installer_options":invalid})
            with patch.object(d, "ENGINE_JOB_FILE", base / "job.json"), \
                 patch.object(d, "STATE_FILE", base / "state.json"), \
                 patch.object(d, "config", return_value={"projects_dir": str(base)}), \
                 patch.object(d, "require_engine_auth"), \
                 patch.object(d, "engine_tool_status", return_value=tool), \
                 patch.object(d, "reserve_engine_database") as reserve, \
                 patch.object(d, "start_engine_phase") as start:
                payload = {"slug":"demo","name":"Demo","domain":"demo.test",
                           "database":False,"https":True,"engine":"laravel","starter_kit":"livewire"}
                for extra in ({"webroot":"."}, {"webroot":"other"}, {"installer_options":{"teams":"--force"}},
                              {"starter_kit":"none","installer_options":{"teams":"yes"}},
                              {"starter_kit":"blank-livewire"}):
                    with self.assertRaises(d.InputError):
                        d.create({**payload, **extra})
                reserve.assert_not_called()
                start.assert_not_called()
                self.assertFalse((base / "job.json").exists())
                d.create({**payload, "installer_options":{"teams":"yes"}})
                request = d.engine_job()["request"]
                self.assertEqual(request["webroot"], "public")
                self.assertEqual(request["installer_options"], {"teams":"yes"})
                self.assertEqual(start.call_args.args[-1]["installer_options"], {"teams":"yes"})
                reserve.assert_not_called()

    def test_stale_kit_is_rejected_before_database_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            with patch.object(d, "ENGINE_JOB_FILE", base / "job.json"), \
                 patch.object(d, "STATE_FILE", base / "state.json"), \
                 patch.object(d, "config", return_value={"projects_dir": str(base)}), \
                 patch.object(d, "require_engine_auth"), patch.object(pilot, "require_backend"), \
                 patch.object(d, "engine_tool_status", return_value={"installed": "5.33.0", "starter_kits": [{"id":"none","label":"Blade"}]}), \
                 patch.object(d, "reserve_engine_database") as reserve:
                with self.assertRaisesRegex(d.InputError, "nie jest juz dostepny"):
                    d.create({"slug":"demo", "name":"Demo", "domain":"demo.test", "webroot":"public",
                              "database":True, "https":True, "engine":"laravel", "starter_kit":"livewire"})
                reserve.assert_not_called()
                self.assertFalse((base / "job.json").exists())

    def test_stopped_mariadb_rejects_installer_before_job_or_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            tool = {"composer":True, "installed":"5.33.0",
                    "starter_kits":[{"id":"none","label":"Blade"}],
                    "installer_options":[]}
            with patch.object(d, "ENGINE_JOB_FILE", base/"job.json"), \
                 patch.object(d, "ENGINE_DB_FILE", base/"reservation.json"), \
                 patch.object(d, "STATE_FILE", base/"projects.json"), \
                 patch.object(d, "config", return_value={"projects_dir":str(base), "dev_user":"dev"}), \
                 patch.object(pilot, "require_backend"), \
                 patch.object(d.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1000)), \
                 patch.object(d, "require_engine_auth"), \
                 patch.object(d, "engine_tool_status", return_value=tool), \
                 patch.object(d, "site_path", return_value=base/"site.conf"), \
                 patch.object(d, "site_link_path", return_value=base/"link.conf"), \
                 patch.object(d, "pool_path", return_value=base/"pool.conf"), \
                 patch.object(d, "require_mariadb_available", side_effect=d.InputError("MariaDB unavailable")), \
                 patch.object(d, "reserve_engine_database") as reserve, \
                 patch.object(d, "start_engine_phase") as start:
                with self.assertRaisesRegex(d.InputError,"MariaDB"):
                    d.create({"slug":"demo","name":"Demo","domain":"demo.test",
                              "database":True,"https":True,"engine":"laravel",
                              "starter_kit":"none","installer_options":{}})
                reserve.assert_not_called()
                start.assert_not_called()
                self.assertEqual(list(base.iterdir()), [])

    def test_frontend_failure_code_is_allowlisted(self):
        import json
        unit = "devstack-engine-" + "a"*32 + "-scaffold"
        for code, expected in (("frontend_npm", "frontend_npm"), ("arbitrary output", None), ([], None)):
            outcome = SimpleNamespace(returncode=1, stdout=json.dumps({
                "ok": False, "code": code, "error": "private diagnostic",
                "log": "laravel-test.log",
            }))
            with patch.object(d, "engine_unit_args", return_value=["fake"]), \
                 patch.object(d.subprocess, "run", return_value=outcome):
                result = d.adapter_call(unit, "scaffold", ["demo", "livewire"])
            self.assertEqual(result, {"ok": False, "code": expected, "log": "laravel-test.log"})

    def test_passwordless_mode_requires_explicit_installer_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            mode = pathlib.Path(tmp) / "auth.mode"
            consent = pathlib.Path(tmp) / "engine-access.mode"
            mode.write_text("disabled")
            with patch.object(d, "AUTH_MODE_FILE", mode), \
                 patch.object(d, "ENGINE_ACCESS_FILE", consent):
                self.assertFalse(d.engine_access_allowed())
                with self.assertRaises(d.InputError):
                    d.engine_tool_status({"engine": "laravel"})
                with self.assertRaises(d.InputError):
                    d.engine_tool_action({"engine": "laravel", "action": "check"})
                with patch.object(d, "ENGINE_JOB_FILE", pathlib.Path(tmp) / "job.json"), \
                     patch.object(d, "start_engine_phase") as start:
                    with self.assertRaises(d.InputError):
                        d.create({"engine": "laravel"})
                    start.assert_not_called()
                for value in ("invalid", "deny-passwordless", ""):
                    consent.write_text(value)
                    self.assertFalse(d.engine_access_allowed())
                consent.write_text("allow-passwordless\n")
                self.assertTrue(d.engine_access_allowed())
                d.require_engine_auth()
                consent.unlink()
                self.assertFalse(d.engine_access_allowed())
                mode.write_text("required\n")
                self.assertTrue(d.engine_access_allowed())

    def test_mariadb_reservation_is_private_and_cleanup_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            job = {"id": "b"*32, "slug": "demo", "engine": "laravel", "action": "create"}
            name, user = d.db_identifiers("demo")
            with patch.object(d, "ENGINE_DB_FILE", base / "reservation.json"), \
                 patch.object(d, "STATE_FILE", base / "state.json"), \
                 patch.object(d, "SECRET_FILE", base / "credentials.json"), \
                 patch.object(d, "create_db", side_effect=lambda slug, password: (name, user, password)) as create_db, \
                 patch.object(d, "drop_db") as drop_db:
                reservation = d.reserve_engine_database(job)
                self.assertEqual(reservation[:2], (name, user))
                self.assertEqual(d.ENGINE_DB_FILE.stat().st_mode & 0o777, 0o600)
                create_db.assert_called_once()
                self.assertEqual(d.prepared_engine_database(job), reservation)
                self.assertNotIn("password", d.public_engine_job() or {})
                self.assertIn("wymaga", d.release_engine_database(job, allow_cleanup=False))
                drop_db.assert_not_called()
                d.release_engine_database(job, allow_cleanup=True)
                drop_db.assert_called_once_with(name, user)
                self.assertFalse(d.ENGINE_DB_FILE.exists())

    def test_success_keeps_registered_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            name, user = d.db_identifiers("demo")
            job = {"id": "c"*32, "slug": "demo", "engine": "laravel", "action": "create"}
            with patch.object(d, "ENGINE_DB_FILE", base / "reservation.json"), \
                 patch.object(d, "STATE_FILE", base / "state.json"), \
                 patch.object(d, "SECRET_FILE", base / "credentials.json"), \
                 patch.object(d, "drop_db") as drop_db:
                d.write_json_atomic(d.ENGINE_DB_FILE, {"id": job["id"], "slug": "demo", "name": name,
                    "user": user, "password": "fixture", "phase": "ready"})
                d.write_json_atomic(d.STATE_FILE, {"demo": {"db_name": name, "db_user": user}})
                d.write_json_atomic(d.SECRET_FILE, {"demo": {"password": "fixture"}})
                self.assertEqual(d.release_engine_database(job, allow_cleanup=True), "")
                drop_db.assert_not_called()
                self.assertFalse(d.ENGINE_DB_FILE.exists())

    def test_existing_mariadb_user_is_not_dropped(self):
        statements = []
        def sql(statement):
            statements.append(statement)
            if statement.startswith("CREATE USER"):
                raise RuntimeError("existing user")
        with patch.object(d, "mariadb_execute", side_effect=sql):
            with self.assertRaises(RuntimeError):
                d.create_db("demo", password="fixture")
        self.assertTrue(any(s.startswith("DROP DATABASE") for s in statements))
        self.assertFalse(any(s.startswith("DROP USER") for s in statements))

    def test_restart_does_not_retry_running_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "job.json"
            unit = "devstack-engine-" + "a"*32 + "-update-tool"
            with patch.object(d, "ENGINE_JOB_FILE", path), \
                 patch.object(d, "stop_engine_unit") as stop, \
                 patch.object(d, "start_engine_phase") as start:
                d.write_json_atomic(path, {"id":"a"*32, "action":"update-tool",
                                           "state":"updating", "unit":unit})
                d.recover_engine_job()
                self.assertEqual(d.engine_job()["state"], "failed")
                stop.assert_called_once_with(unit)
                start.assert_not_called()
