"""Contract tests for the owner catalogue, receipts and the post-install boundary."""
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_projects as flow
import devstackd as core

COMPANY = '40000000-0000-4000-8000-000000000033'
OTHER = '40000000-0000-4000-8000-000000000044'
REMOTE = '40000000-0000-4000-8000-000000000001'
LOCAL = 'a' * 32
NAME = 'Projekt przykładowy'
RECORD = {'name': NAME, 'project_id': LOCAL, 'isolation_id': LOCAL, 'engine_status': 'ready',
          'engine': 'laravel', 'db_name': '', 'db_user': ''}


class ProjectFlow(unittest.TestCase):
    def setUp(self):
        def replace(obj, name, **options):
            return self.enterContext(patch.object(obj, name, **options))
        self.policy = {'native_environment_id': OTHER, 'company_id': COMPANY, 'projects': {}, 'late_write_issue_ids': [],
                       'config_stamp': [1, 2, 3, 4, 5], 'api_port': 17443, 'api_cert_sha256': 'c' * 64}
        self.fence = {'revision': 'b' * 32, 'mode': 'open'}
        self.saved = flow.caps.INITIAL.copy()
        self.remote = {'id': REMOTE, 'companyId': COMPANY, 'name': NAME}
        self.calls, self.created = [], {}
        replace(flow.admin, 'require_admin_mode')
        replace(flow.admin, 'pilot_policy', return_value=self.policy)
        replace(flow.admission, 'read', return_value=self.fence)
        replace(flow.caps, 'records', side_effect=lambda _: (self.saved, None))
        replace(flow, 'registered', return_value=({'slug': 'alpha', 'isolated': True}, LOCAL, None))
        self.registry = replace(flow, 'read_control_json', return_value={'alpha': RECORD})
        replace(flow, 'availability', return_value=list(flow.caps.NATIVE_ORDER))
        replace(flow.sessions, 'registry_lock', return_value=nullcontext())
        replace(flow.admin, 'pilot_records', return_value=({}, {}))
        replace(flow.admin, 'native_grant_status', return_value='inactive')
        replace(flow.Board, '__init__', return_value=None)
        replace(flow.Board, 'authorize')
        self.http = replace(flow.Board, 'request', side_effect=self.request)
        self.map = replace(flow.admin, 'mapping', side_effect=self.mapping)
        self.save = replace(flow.admin, 'access', side_effect=self.access)
        self.choice = {'company': COMPANY, 'company_revision': flow.Board().companies()[COMPANY]['revision'],
                       'remote': None, 'remote_revision': None, 'revision': flow.current(LOCAL)[-1],
                       'profile': 'developer', 'services': list(flow.caps.NATIVE_ORDER)}
        self.data = {'action': 'share', 'project_id': LOCAL, 'choice': self.choice}

    def request(self, path, body=None):
        if path == 'companies?scope=accessible':
            return [{'id': COMPANY, 'name': 'Organizacja', 'issuePrefix': 'OR', 'private': 'omitted'}]
        self.assertEqual(path, 'companies/' + COMPANY + '/projects')
        if body is not None:
            self.assertEqual(body['name'], NAME)
            self.assertEqual(set(body), {'name', 'idempotencyKey'})
            return self.created.setdefault(body['idempotencyKey'], self.remote)
        return [self.remote]

    def mapping(self, data, *, scoped):
        self.assertTrue(scoped)
        self.calls.append('map')
        self.policy['projects'] = {REMOTE: LOCAL} if data['paperclip_project_id'] else {}
        if self.policy['company_id'] is None:
            self.policy['project_companies'] = {key: data['paperclip_company_id'] for key in self.policy['projects']}
            self.policy['project_revisions'] = {key: self.policy['config_stamp'] for key in self.policy['projects']}
        return {'state': 'confirmed', 'cap_revision': flow.current(LOCAL)[3]['revision'] if self.policy['projects'] else None}

    def access(self, data, *, bundle=False):
        self.assertEqual(data['previous_revision'], flow.current(LOCAL)[3]['revision'])
        if 'activation_revision' in data:
            self.calls.append('activate')
            self.assertEqual(data['activation_revision'], self.fence['revision'])
            return {'state': 'confirmed', 'grant': 'authorized'}
        self.calls.append(data['profile'])
        if data['profile'] == 'developer':
            self.assertTrue(bundle)
            self.assertEqual(data['services'], self.choice['services'])
        self.saved = dict(profile=data['profile'], services=data.get('services', []), revision='f' * 32,
                          binding=flow.caps.project_binding(LOCAL, self.policy))
        return {'state': 'confirmed', 'cap': self.saved, 'drain': 'confirmed'}

    def test_first_organization_appears_in_catalogue_but_needs_confirmed_share(self):
        self.policy.update(company_id=None, project_companies={}, project_revisions={})
        self.http.side_effect = lambda path: []
        empty = flow.dispatch({})
        self.assertEqual((empty['state'], empty['companies']), ('ready', []))
        self.choice['revision'] = empty['revision']
        self.assertEqual(flow.dispatch(self.data, newly_registered=True)['state'], 'stale')
        self.http.side_effect = self.request
        ready = flow.dispatch({})
        self.assertEqual(ready['companies'][0]['id'], COMPANY)
        self.assertFalse(flow.pc.company_enrolled(self.policy, COMPANY))
        self.assertFalse(self.calls or self.created)
        self.choice['revision'] = ready['revision']
        self.assertEqual(flow.dispatch(self.data, newly_registered=True)['state'], 'confirmed')
        self.assertEqual(self.calls, ['map', 'developer', 'activate'])
        self.assertIsNone(self.policy['company_id'])
        self.assertEqual(self.policy['project_companies'], {REMOTE: COMPANY})

    def test_create_receipt_retry_and_whole_set_then_revoke_and_unlink(self):
        self.map.side_effect = TimeoutError
        self.assertEqual(flow.dispatch(self.data)['state'], 'unconfirmed')
        self.assertEqual(self.calls, [])
        self.map.side_effect = self.mapping
        self.assertEqual(flow.dispatch(self.data)['state'], 'confirmed')
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.calls, ['map', 'developer', 'activate'])
        self.assertEqual(flow.dispatch(self.data)['state'], 'stale')
        for action in ('revoke', 'unlink'):
            state = flow.dispatch({'slug': 'alpha'})
            self.assertNotIn('omitted', str(state))
            self.assertEqual(state['remote'], REMOTE)
            self.assertEqual(flow.dispatch({'action': action, 'project_id': LOCAL, 'revision': state['revision']})['drain'], 'confirmed')
        self.assertEqual(self.policy['projects'], {})
        self.assertEqual(len(self.created), 1)

    def test_existing_rechecked_wrong_company_or_stale_never_grants(self):
        version = flow.Board().projects(COMPANY)[REMOTE]['revision']
        self.choice.update(remote=REMOTE, remote_revision=version)
        self.remote.update(companyId=OTHER)
        self.assertEqual(flow.dispatch(self.data)['state'], 'api')
        self.remote.update(companyId=COMPANY, name='Changed')
        self.assertEqual(flow.dispatch(self.data)['state'], 'stale')
        self.assertEqual(self.calls, [])
        self.remote.update(name=NAME)
        self.assertEqual(flow.dispatch(self.data)['state'], 'confirmed')
        self.assertEqual(self.created, {})

    def test_installer_does_not_run_on_partial_registration_or_changed_fence(self):
        self.choice['revision'] = flow.current()[-1]
        self.registry.return_value = {'alpha': {**RECORD, 'isolation_publish_pending': True}}
        self.assertEqual(flow.dispatch(self.data, newly_registered=True)['state'], 'ineligible')
        self.registry.return_value = {'alpha': RECORD}
        self.fence['revision'] = 'c' * 32
        self.assertEqual(flow.dispatch(self.data, newly_registered=True)['state'], 'stale')
        self.assertFalse(self.created or self.calls)

    def test_installer_preserves_local_success_on_connection_failure(self):
        self.choice['revision'] = flow.current()[-1]
        job = {'state': 'succeeded', 'message': 'OK', 'share_registration': LOCAL, 'paperclip': self.choice}
        with patch.object(core, 'write_json_atomic'), patch.object(flow.Board, 'authorize', side_effect=TimeoutError):
            core.share_installed_project(job)
        self.assertEqual(job['state'], 'succeeded')
        self.assertIn('Ponów', job['message'])
        self.assertNotIn('paperclip', job)
        self.assertEqual(self.calls, [])

    def test_restart_after_registration_never_replays_consent(self):
        job = {'state': 'succeeded', 'message': 'OK', 'share_registration': LOCAL, 'paperclip': self.choice}
        with patch.object(core, 'engine_job', return_value=job), patch.object(core, 'write_json_atomic') as write:
            core.recover_engine_job()
            core.recover_engine_job()
        write.assert_called_once()
        self.assertIn('Ponów', job['message'])
        self.assertNotIn('paperclip', job)
        self.assertNotIn('share_registration', job)
        self.assertFalse(self.calls or self.created)

    def test_read_only_never_inherits_services(self):
        self.choice.update(profile='read-only')
        self.assertNotEqual(flow.dispatch(self.data)['state'], 'confirmed')
        self.assertFalse(self.created or self.calls)

    def test_offline_with_failed_preflight_and_busy_observation_still_allows_revoke(self):
        self.assertEqual(flow.dispatch(self.data)['state'], 'confirmed')
        with (patch.object(flow, 'registered', side_effect=ValueError),
              patch.object(flow.sessions, 'registry_lock', side_effect=BlockingIOError),
              patch.object(flow.Board, 'authorize', side_effect=TimeoutError)):
            state = flow.dispatch({'slug': 'alpha'})
            self.assertFalse(state['eligible'])
            self.assertEqual((state['grant'], state['remote'], state['state']), ('unknown', REMOTE, 'offline'))
            result = flow.dispatch({'action': 'revoke', 'project_id': LOCAL, 'revision': state['revision']})
            self.assertEqual(result['drain'], 'confirmed')
