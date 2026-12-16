"""Exercise the actual panel decisions and private run handoff with synthetic state."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import github_connection as store
import github_projects as projects
import paperclip_admin as admin
import paperclip_native_exec as native
import paperclip_native_owner as owner
import paperclip_native_postdrain as drain
import paperclip_pc01 as pc
import paperclip_maintenance as gate
import project_executor_sessions as sessions
import project_local_git


class ProjectTests(unittest.TestCase):
    def mock(self, module, name, **options):
        manager = patch.object(module, name, **options)
        self.addCleanup(manager.stop)
        return manager.start()

    def setUp(self):
        self.account = ('Team', {'Team/code': 101, 'Team/docs': 202})
        self.key = 'a' * 32
        self.sid = 'b' * 32
        self.cap = dict(binding='e' * 64, revision='f' * 32, profile='developer', draining=False)
        self.conn = dict(revision='c' * 32, owner='Team', repositories=self.account[1].copy(), verified=True,
                         boundary=store.digest(self.account), registration=dict(slug='test', id=11), identity=[19, 12])
        self.files = {store.CONNECTION: self.conn}
        self.mock(sessions, 'registry_lock', side_effect=lambda **_: nullcontext())
        self.mock(admin, 'require_admin_mode')
        self.mock(store, 'account', return_value=self.account)
        self.mock(store, 'read', side_effect=lambda name: deepcopy(self.files.get(name)))
        self.mock(store, 'forget', side_effect=lambda name: self.files.pop(name, None))
        self.mock(store, 'save', side_effect=lambda name, data: self.files.update({name: deepcopy(data)}))
        self.mock(store, 'ROOT').exists.return_value = True
        self.mock(projects, 'read_control_json', return_value={'example': dict(project_id=self.key)})
        self.mock(sessions, 'current_registration', return_value=SimpleNamespace(path=Path('/work/example')))
        self.stamp = self.mock(projects.caps, 'checkout_stamp', return_value='1' * 64)
        self.mock(projects.caps, 'read', return_value=self.cap)
        self.tools = self.mock(projects, 'available', return_value=True)
        self.idle = self.mock(project_local_git, 'require_idle')
        self.records = {}
        self.mock(admin, 'hot_records', return_value=self.records)
        self.mock(admin, 'stop_receipt', return_value={'settlement': 'unconfirmed'})
        self.stop = self.mock(admin, 'stop', return_value={'settlement': 'confirmed'})
        self.clock = self.mock(projects, 'clock', return_value=50)
        self.install = self.mock(store, 'installation')
        self.request = dict(project_id=self.key, profile='developer', session_id=self.sid, generation='2' * 32)
        self.marker = dict(mode=native.MODE, paperclip_binding=self.cap['binding'], cap_revision=self.cap['revision'],
                           native_task_id=str(uuid4()), native_lease_id=str(uuid4()), native_agent_id=str(uuid4()),
                           native_owner_unit='devstack-paperclip-native@0-123-456.service',
                           native_owner_invocation='5' * 32, run_id=str(uuid4()))
        self.worker = SimpleNamespace(session_id=self.sid, request=lambda: self.request)
        self.mock(sessions, 'DurableSession', return_value=self.worker)
        self.mock(sessions, 'paperclip_run', return_value=self.marker)

    def start(self):
        self.records[self.sid] = dict(state='running', invocation='3' * 32, request=self.request,
                                      paperclip_binding=self.cap['binding'])
        self.gate = self.mock(gate, 'read', return_value={'mode': 'open'})
        self.mock(admin, 'live_worker', return_value=True)
        self.mock(owner, 'controller_runtime', return_value=(Path('/synthetic'), {}))
        self.mock(owner, 'load_settings')
        self.mock(pc, 'load_policy')
        self.mock(pc, 'native_enrolled', return_value=True)
        self.mock(drain, 'verify_root')
        record = dict(schema=1, phase='running', snapshotDigest=None, taskId=self.marker['native_task_id'],
                      leaseId=self.marker['native_lease_id'], session=self.request.copy(),
                      owner=[self.marker['native_owner_unit'], self.marker['native_owner_invocation']],
                      writer=[100, 200, 1, 2], boot=str(uuid4()), rootIdentity=[1, 2],
                      scope=dict(runId=self.marker['run_id'], agentId=self.marker['native_agent_id'],
                                 companyId=str(uuid4()), environmentId=str(uuid4()), issueId=str(uuid4())))
        self.record = record
        self.mock(drain, 'load', return_value=record)
        self.mock(sessions, 'current_boot_id', return_value=record['boot'])
        return self.scope()

    def scope(self):
        return projects.scope_for(self.worker, {'path': '/work/example'}, self.marker)

    def api(self, action='project', **data):
        return store.dispatch(dict(action=action, payload=dict(slug='example', **data)))

    def save(self, *rows, revision=None):
        data = [dict(id=key, access=level) for key, level in rows]
        return self.api('save', repositories=data, revision=revision or self.api()['revision'])

    def test_stale_catalogue_and_renamed_kept_id(self):
        old = self.save((101, 'write'))
        self.assertEqual(old['selected'][0]['name'], 'Team/code')
        self.conn['repositories'] = {'Team/renamed': 101, 'Team/docs': 202}
        self.assertEqual(self.save((101, 'write'), revision=old['revision'])['state'], 'error')
        self.assertEqual(self.save((101, 'write'), (202, 'read'))['state'], 'error')
        self.assertIsNone(self.scope())
        self.assertFalse(self.save()['selected'])
        self.assertEqual(self.save((101, 'read'))['selected'][0]['name'], 'Team/renamed')

    def test_no_scope_without_matching_project_tools_or_grant(self):
        self.assertIsNone(self.scope())
        self.save((101, 'read'))
        self.assertEqual(self.scope()['repositories'], {'Team/code': 101})
        self.tools.return_value = False
        self.assertIsNone(self.scope())
        self.assertEqual(self.save((101, 'write'))['state'], 'error')
        self.tools.return_value = True
        self.request['profile'] = 'read-only'
        self.assertIsNone(self.scope())
        self.request['profile'] = 'developer'
        self.cap['revision'] = '1' * 32
        self.assertIsNone(self.scope())
        self.stamp.return_value = '2' * 64
        self.assertFalse(self.api()['editable'])
        self.conn['verified'] = False
        self.assertEqual(self.save()['selected'], [])

    def test_single_decision_for_exact_scope_and_live_execution(self):
        self.save((101, 'ask'), (202, 'ask'))
        scope = self.start()
        self.assertIsNotNone(scope)
        for repo in (101, 202):
            with self.assertRaisesRegex(PermissionError, 'AWAITING'):
                projects.authorize(scope, repo, True)
        self.install.assert_not_called()
        pending = self.api()['pending']
        self.assertEqual(pending['repositories'], ['Team/code', 'Team/docs'])
        self.assertEqual([x['id'] for x in projects.notifications()], [pending['id']])
        args = dict(id=pending['id'], revision=pending['revision'], allow=True)
        self.assertEqual(self.api('approval', **dict(args, revision='0' * 64))['state'], 'error')
        self.assertNotIn('pending', self.api('approval', **args))
        self.assertEqual(self.api('approval', **args)['state'], 'error')
        for repo in (101, 101, 202):
            projects.authorize(scope, repo, True)
        self.assertEqual(self.install.call_count, 3)
        self.assertFalse(projects.notifications())
        self.marker['run_id'] = self.record['scope']['runId'] = str(uuid4())
        successor = self.scope()
        self.assertNotEqual(scope, successor)
        with self.assertRaises(PermissionError):
            projects.authorize(scope, 101, False)
        with self.assertRaises(PermissionError):
            projects.authorize(scope, 101, True)
        self.assertEqual(self.api('approval', **args)['state'], 'error')
        self.assertEqual(self.install.call_count, 3)

    def test_transient_registry_contention_rechecks_current_project(self):
        self.save((101, 'read'))
        scope = self.start()
        sessions.registry_lock.side_effect = [BlockingIOError(), nullcontext()]
        with patch.object(sessions.time, 'sleep') as pause:
            projects.authorize(scope, 101, False)
        pause.assert_called_once()
        self.install.assert_called_once()

    def test_withdrawal_while_waiting_does_not_authorize_stale_scope(self):
        self.save((101, 'write'))
        scope = self.start()
        sessions.registry_lock.side_effect = [BlockingIOError(), nullcontext()]
        with patch.object(sessions.time, 'sleep', side_effect=lambda _: self.files.pop(self.key + '.policy')) as pause:
            with self.assertRaises(PermissionError):
                projects.authorize(scope, 101, True)
        pause.assert_called_once()
        self.install.assert_not_called()

    def test_busy_registry_has_a_deadline(self):
        self.save((101, 'read'))
        scope = self.start()
        sessions.registry_lock.side_effect = BlockingIOError()
        with patch.object(sessions.time, 'monotonic', return_value=0) as clock, patch.object(
                sessions.time, 'sleep', side_effect=lambda _: setattr(clock, 'return_value', 10)) as pause:
            with self.assertRaises(PermissionError):
                projects.authorize(scope, 101, False)
        pause.assert_called_once()
        self.install.assert_not_called()

    def test_native_stdio_pending_notice_while_starting(self):
        self.save((101, 'ask'))
        scope = self.start()
        entry = self.records[self.sid]
        entry['state'] = 'starting'
        with self.assertRaisesRegex(PermissionError, 'AWAITING'):
            projects.authorize(scope, 101, True)
        pending = self.api()['pending']
        before = deepcopy(self.files)
        admin.live_worker.reset_mock()
        self.assertEqual([x['id'] for x in projects.notifications()], [pending['id']])
        admin.live_worker.assert_not_called()
        self.assertEqual(self.files, before)
        for change in (dict(invocation=None), dict(state='stopping')):
            with patch.dict(entry, change):
                self.assertFalse(projects.notifications())
        for change in (dict(mode='other'), dict(run_id=str(uuid4()))):
            with patch.dict(self.marker, change):
                self.assertFalse(projects.notifications())
        admin.live_worker.return_value = False
        self.assertEqual(self.api('approval', id=pending['id'], revision=pending['revision'],
                                  allow=True)['state'], 'error')
        self.install.assert_not_called()

    def test_expiry_denial_no_reprompt_and_read_only(self):
        self.save((101, 'read'), (202, 'ask'))
        scope = self.start()
        projects.authorize(scope, 101, False)
        for repo in (101, 202, 303):
            with self.assertRaises(PermissionError):
                projects.authorize(scope, repo, True)
        old = self.api()['pending']
        self.clock.return_value += 3600
        self.assertEqual(self.api('approval', id=old['id'], revision=old['revision'], allow=True)['state'], 'error')
        with self.assertRaisesRegex(PermissionError, 'AWAITING'):
            projects.authorize(scope, 202, True)
        current = self.api()['pending']
        self.api('approval', id=current['id'], revision=current['revision'], allow=False)
        with self.assertRaises(PermissionError):
            projects.authorize(scope, 202, True)
        self.assertFalse(projects.notifications())
        projects.authorize(scope, 202, False)
        self.gate.return_value = {'mode': 'closed'}
        with self.assertRaises(PermissionError):
            projects.authorize(scope, 202, False)

    def test_reduce_active_grant_and_settle_exact_participant(self):
        self.save((101, 'write'), (202, 'ask'))
        scope = self.start()
        projects.authorize(scope, 101, True)
        self.idle.side_effect = ValueError()
        self.stop.return_value = {'settlement': 'unconfirmed'}
        self.assertEqual(self.save((101, 'ask'), (202, 'read'))['state'], 'error')
        self.assertTrue(self.api()['settling'])
        self.assertEqual([r['access'] for r in self.api()['selected']], ['ask', 'read'])
        with self.assertRaises(PermissionError):
            projects.authorize(scope, 101, False)
        self.assertIsNone(self.scope())
        self.stop.return_value = {'settlement': 'confirmed'}
        self.save((101, 'ask'), (202, 'read'))
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(self.stop.call_args_list[0], self.stop.call_args_list[1])
        self.stop.assert_called_with(dict(project_id=self.key, session_id=self.sid, run_id=self.marker['run_id']))

    def test_no_stop_without_participation(self):
        self.save((101, 'write'))
        self.conn['verified'] = False
        self.assertIsNone(self.start())
        self.save()
        self.stop.assert_not_called()

    def test_disconnect_is_fenced_and_retries_only_unsettled(self):
        targets = [dict(project_id=self.key, run_id=str(uuid4()), session_id=c * 32) for c in 'bd']
        self.mock(projects, 'affected', return_value=targets)
        self.stop.side_effect = [{'settlement': s} for s in ('unconfirmed', 'confirmed', 'confirmed')]
        data = {'revision': self.conn['revision']}
        with self.assertRaises(ValueError):
            store.disconnect(data)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(store.refresh()['state'], 'unavailable')
        admin.stop_receipt.side_effect = [{'settlement': s} for s in ('unconfirmed', 'confirmed')]
        self.assertEqual(store.disconnect(data)['state'], 'disconnected')
        self.assertEqual(self.stop.call_count, 3)
        self.stop.assert_called_with(targets[0])

    def test_create_with_catalogue_then_verify_same_registration_and_ids(self):
        state = store.public(self.conn)
        self.assertNotIn('create_url', state)
        self.assertEqual(store.public(dict(self.conn, boundary=store.digest(['Team', None])))['create_url'],
                         'https://github.com/new')
        choice = dict(revision=state['catalogue_revision'], repositories=[dict(id=101, access='ask')])
        projects.validate_creation(choice)
        with self.assertRaises(ValueError):
            projects.assign_new('example', 'c' * 32, choice)
        self.conn['repositories']['Team/docs'] = 999
        with self.assertRaises(ValueError):
            projects.assign_new('example', self.key, choice)
        self.assertFalse(self.api()['selected'])
        self.conn['repositories']['Team/docs'] = 202
        projects.assign_new('example', self.key, choice)
        self.assertEqual(self.api()['selected'], [dict(id=101, access='ask', name='Team/code')])
        with self.assertRaises(ValueError):
            projects.assign_new('example', self.key, choice)

    def test_registration_browser_binding_and_no_webhook_or_key_in_public_result(self):
        self.files.clear()
        form = store.begin({'browser': '5' * 64})['form']
        manifest = json.loads(form['manifest'])
        self.assertRegex(manifest['name'], '^DevStack-[a-f0-9]{12}$')
        self.assertEqual(manifest['url'], 'https://github.com/MrSSdev/DevStack')
        self.assertNotIn('hook_attributes', manifest)
        self.assertEqual(manifest['redirect_url'], 'https://devstack.local/api/github/callback')
        self.assertNotIn('administration', manifest['default_permissions'])
        data = dict(state=form['url'].split('state=')[1], code='synthetic', browser='5' * 64)
        convert = self.mock(store, 'convert', return_value=dict(slug='app', id=11, pem='private-material'))
        with self.assertRaises(ValueError):
            store.callback(dict(data, browser='1' * 64))
        convert.assert_not_called()
        public = store.callback(data)
        self.assertNotIn('private-material', json.dumps([public, self.files[store.CONNECTION]]))
        with self.assertRaises(ValueError):
            store.callback(data)
        convert.assert_called_once()

    def test_refresh_lost_and_replaced_installation(self):
        self.mock(store, 'registration')
        app = self.mock(store, 'Installation').return_value
        app.identity = [19, 12]
        app.discover.return_value = self.account[1]
        self.assertEqual(store.refresh()['state'], 'ready')
        app.discover.side_effect = RuntimeError()
        self.assertEqual(store.refresh()['state'], 'unavailable')
        self.assertFalse(self.api()['editable'])
        self.assertEqual(store.Installation.call_args.kwargs['identity'], [19, 12])
