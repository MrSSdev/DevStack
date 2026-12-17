"""Owner choices for Native are distinct from the project mapping and grant."""
import json
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_projects as flow

COMPANY, OTHER, ENV, REMOTE = ['40000000-0000-4000-8000-00000000000' + n for n in '1234']
LOCAL = 'a' * 32


class NativeOrganizations(unittest.TestCase):
    def setUp(self):
        def fake(obj, name, *args, **options):
            return self.enterContext(patch.object(obj, name, *args, **options))

        self.policy = dict(native_environment_id=ENV, company_id=None, projects={}, project_companies={},
                           project_revisions={}, late_write_issue_ids=[], config_stamp=(1, 2, 3, 4, 5),
                           api_port=17443, api_cert_sha256='1' * 64)
        self.companies = [dict(id=COMPANY, name='Firma', issuePrefix='FIR', status='active'),
                          dict(id=OTHER, name='Firma', issuePrefix='ALT', status='active')]
        self.environment = dict(driver='plugin', status='active', id=ENV)
        self.fence = dict(flow.admission.INITIAL)
        self.authentication = fake(flow.admin, 'require_admin_mode')
        fake(flow.pc, 'load_policy', side_effect=lambda: self.policy)
        fake(flow.admission, 'read', side_effect=lambda: self.fence)
        self.inventory = fake(flow.admission, 'inventory', return_value=[])
        self.idle = fake(flow.admin, 'owner_settled', return_value=True)
        fake(flow.admission, 'operation_lock', return_value=nullcontext())
        fake(flow.admission, 'OWNER_RECOVERY_WITNESS', Path('/nonexistent/owner-recovery'))
        fake(flow.sessions, 'Journal')
        fake(flow.sessions, 'update_read_lock', return_value=nullcontext())
        self.permits = fake(flow.sessions, 'read_permit', return_value=None)
        self.saved = fake(flow.sessions, 'replace_private', side_effect=self.replace)
        fake(flow.Board, '__init__', return_value=None)
        self.auth = fake(flow.Board, 'authorize')
        self.http = fake(flow.Board, 'request', side_effect=self.request)

    def replace(self, path, payload):
        self.assertEqual(path, flow.pc.CONFIG)
        self.policy = dict(json.loads(payload), config_stamp=(1, 1 + self.policy['config_stamp'][1], 3, 4, len(payload)))

    def request(self, path, body=None):
        self.assertIsNone(body)
        if path == 'companies?scope=accessible':
            return self.companies
        self.assertIn(path, ['companies/' + c + '/environments' for c in (COMPANY, OTHER)])
        return [self.environment]

    def choice(self, action='attach', company=COMPANY):
        view = flow.organizations({})
        self.assertEqual(view['state'], 'ready')
        row, = [item for item in view['companies'] if item['id'] == company]
        return dict(company=company, revision=view['revision'], company_revision=row['revision'], action=action)

    def change(self, choice, state):
        self.assertEqual(flow.organizations(choice), {'state': state})

    def test_explicit_decision_does_not_assign_a_project_or_create_an_agent(self):
        original = dict(self.policy)
        with (patch.object(flow.admin, 'mapping') as mapping, patch.object(flow.admin, 'access') as access):
            choice = self.choice()
            self.change(choice, 'confirmed')
            self.auth.assert_called_with(owner_of=COMPANY)
            self.assertEqual(self.policy['native_companies'], [COMPANY])
            self.assertTrue(flow.pc.company_enrolled(self.policy, COMPANY))
            self.assertFalse(flow.pc.company_enrolled(self.policy, OTHER))
            self.assertEqual(self.policy['projects'], {})
            self.assertEqual([r['source'] for r in flow.organizations({})['companies']], ['manual', 'none'])
            self.change(choice, 'stale')
            self.change(self.choice('attach', OTHER), 'confirmed')
            self.change(self.choice('detach'), 'confirmed')
            self.assertEqual(self.policy['native_companies'], [OTHER])
            self.change(self.choice('detach', OTHER), 'confirmed')
            mapping.assert_not_called()
            access.assert_not_called()
        self.assertEqual(dict(self.policy, config_stamp=original['config_stamp']), original)

    def test_no_project_binding_drift_and_no_implicit_revocation(self):
        self.policy.update(company_id=OTHER, projects={REMOTE: LOCAL})
        self.policy.pop('project_companies')
        self.policy.pop('project_revisions')
        before = flow.caps.project_binding(LOCAL, self.policy)
        self.change(self.choice(), 'confirmed')
        self.assertEqual(flow.caps.project_binding(LOCAL, self.policy), before)
        self.change(self.choice('detach', OTHER), 'mapped')
        self.policy['project_companies'] = {REMOTE: COMPANY}
        self.change(self.choice('detach'), 'mapped')
        self.change(self.choice('detach', OTHER), 'blocked')
        self.assertEqual(self.saved.call_count, 1)

    def test_freshness_identity_and_running_work(self):
        data = self.choice()
        self.change({**data, 'action': 'connect'}, 'stale')
        self.change({**data, 'profile': 'developer'}, 'stale')
        self.change({**data, 'company': OTHER}, 'stale')
        self.companies[0]['status'] = 'paused'
        self.change(data, 'stale')
        self.companies[0]['status'] = 'active'
        self.companies[0]['name'] = 'Renamed'
        self.change(data, 'stale')
        self.companies[0]['name'] = 'Firma'
        self.environment['driver'] = 'local'
        self.change(data, 'blocked')
        self.environment['driver'] = 'plugin'
        self.idle.return_value = False
        self.change(data, 'busy')
        self.idle.return_value = True
        self.inventory.return_value = [{'project_id': None}]
        self.change(data, 'busy')
        self.inventory.return_value = []
        self.fence['mode'] = 'off'
        self.change(data, 'blocked')
        self.fence['mode'] = 'open'
        self.auth.side_effect = flow.Failure('denied')
        self.change(data, 'denied')
        self.auth.side_effect = None
        self.authentication.side_effect = ValueError()
        self.change(data, 'unconfirmed')
        self.saved.assert_not_called()

    def test_concurrent_change_before_lock_and_lost_write_reply(self):
        data = self.choice()

        def raced(*_):
            self.policy = dict(self.policy, config_stamp=(1, 2, 3, 5, 6))
            return nullcontext()

        with patch.object(flow.admission, 'operation_lock', side_effect=raced):
            self.change(data, 'stale')
        self.saved.assert_not_called()

        def lost(*args):
            self.replace(*args)
            raise OSError()

        self.saved.side_effect = lost
        retry = self.choice()
        self.change(retry, 'unconfirmed')
        self.change(retry, 'stale')
        self.assertEqual(flow.organizations({})['companies'][0]['source'], 'manual')
        self.saved.assert_called_once()

    def test_withdraw_deleted_or_unreachable_company_without_contacting_agents(self):
        self.change(self.choice(), 'confirmed')
        self.companies.clear()
        self.assertFalse(flow.organizations({})['companies'][0]['active'])
        self.http.side_effect = OSError()
        view = flow.organizations({})
        self.assertTrue(view['localOnly'])
        self.assertEqual(len(view['companies']), 1)
        self.change(self.choice('detach'), 'confirmed')
        self.assertEqual(flow.organizations({}), {'state': 'offline'})

    def test_unrepresentable_catalogue_cannot_hide_local_withdrawal(self):
        self.change(self.choice(), 'confirmed')
        pending = self.choice(company=OTHER)
        for name in ('Broken\nname', 'X' + ' ' * 255):
            self.companies[1]['name'] = name
            self.assertTrue(flow.organizations({})['localOnly'])
            self.assertNotEqual(flow.organizations(pending)['state'], 'confirmed')
        self.companies[1]['name'] = 'Firma'
        self.companies.extend(dict(self.companies[0], issuePrefix='C' + str(i),
                                   id=f'50000000-0000-4000-8000-{i:012}', name='ą' * 220)
                              for i in range(100))
        self.assertTrue(flow.organizations({})['localOnly'])
        self.change(self.choice('detach'), 'confirmed')

    def test_chat_permit_requires_positive_idle_proof_before_retiring_only_chat(self):
        data = self.choice()
        permit = dict(request=dict(session_id='b' * 32))
        self.permits.return_value = permit
        with (patch.object(flow.sessions, 'lookup') as lookup, patch.object(flow.sessions, 'permitted', return_value=True),
              patch.object(flow.sessions, 'paperclip_run') as marker, patch.object(flow.sessions, 'stop') as stop):
            chat = lookup.return_value
            chat.request.return_value = dict(project_id=None)
            chat.entry = dict(state='authorized')
            marker.return_value = dict(run_id=OTHER)
            self.change(data, 'blocked')
            self.saved.assert_not_called()
            stop.assert_not_called()
            marker.return_value = None
            self.permits.side_effect = [permit, None]
            stop.return_value = dict(state='finished', reason='revoked')
            self.change(data, 'confirmed')
            self.assertEqual(stop.call_args.args[1:], (chat, 'revoked'))
