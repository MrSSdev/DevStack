"""A simulated Board, no installed server, agent execution or credentials."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_agent_setup as setup
import paperclip_panel as panel

COMPANY, AGENT, ENV, CONNECTION, GRANT, OTHER = [
    '42000000-0000-4000-8000-00000000000' + n for n in '123456']
ROOT = 'companies/' + COMPANY
SCOPE = {'company': COMPANY, 'agent': AGENT}


class Setup(unittest.TestCase):
    def setUp(self):
        def fake(obj, name, **kwargs):
            return self.enterContext(patch.object(obj, name, **kwargs))

        self.policy = dict(native_environment_id=ENV, company_id=None, projects={}, project_companies={},
                           native_companies=[COMPANY], late_write_issue_ids=[], config_stamp=(1, 2, 3))
        self.fence = dict(setup.admission.INITIAL)
        self.org = dict(name='Test', id=COMPANY, issuePrefix='TT', status='active',
                        requireBoardApprovalForNewAgents=False)
        self.env = dict(id=ENV, status='active', driver='plugin', config=dict(setup._NATIVE),
                        envVars={}, updatedAt='t0')
        self.agent = dict(id=AGENT, companyId=COMPANY, name='Anna', role='qa', title='Tester', icon=None,
                          reportsTo=OTHER, capabilities=None, budgetMonthlyCents=1200,
                          appearance=dict(schemaVersion=1, characterVersion='cap-v1', paletteId='orchid-peach'),
                          createdByUserId='owner', defaultEnvironmentId=ENV, adapterType='paperclip_runner',
                          adapterConfig=dict(provider='codex', model='test-model', codexPermissionMode='never'),
                          metadata={'setupAdapterPending': False},
                          permissions=dict(canCreateAgents=False, canCreateSkills=True, interactions={'limit': True}),
                          runtimeConfig=dict(heartbeat=dict(enabled=False, maxConcurrentRuns=1)),
                          status='paused', lifecycleState='paused', lifecycleHolds=['setup'], pauseReason='setup',
                          updatedAt='t0', lifecycleVersion=1, lifecycleError=None)
        self.accounts = [dict(id=CONNECTION, grantId=GRANT, provider='openai', method='subscription',
                              companyId=COMPANY, name='Test', status='connected', ownership='shared')]
        self.binding = dict(connectionId=CONNECTION, grantId=GRANT, provider='openai',
                            method='subscription', mode='shared')
        self.default = ENV
        self.approvals = []
        self.after = None
        self.posts = []
        self.auth = fake(setup.admin, 'require_admin_mode')
        fake(setup.admin, 'pilot_policy', side_effect=lambda: self.policy)
        fake(setup.admission, 'read', side_effect=lambda: self.fence)
        fake(setup.admission, 'OWNER_RECOVERY_WITNESS', new=Path('/nonexistent/owner-recovery'))
        fake(setup.sessions, 'update_read_lock', return_value=nullcontext())
        fake(setup.Board, '__init__', return_value=None)
        self.contract = fake(panel, 'contract', return_value=(panel.UPSTREAM, list(panel.ROUTES), ['qa']))
        self.board = fake(setup.Board, 'authorize', return_value={'owner': 'owner'})
        self.http = fake(setup.Board, 'request', side_effect=self.request)

    def request(self, path, body=None):
        if body is not None:
            self.assertEqual(path, ROOT + '/agent-hires')
            self.posts.append(deepcopy(body))
            self.assertEqual(body['setupAgentId'], AGENT)
            self.agent.update(status='paused', lifecycleState='preparing', lifecycleHolds=[], pauseReason=None,
                              defaultEnvironmentId=body['defaultEnvironmentId'], runtimeConfig=body['runtimeConfig'])
            if self.after:
                self.after()
            return {'agent': deepcopy(self.agent), 'approval': None}
        return deepcopy({
            'instance/settings': {'defaultEnvironmentId': self.default},
            ROOT: self.org, ROOT + '/environments': [self.env], ROOT + '/agents': [self.agent],
            'agents/' + AGENT + '?companyId=' + COMPANY: self.agent,
            ROOT + '/ai-connections?agentId=' + AGENT: dict(currentUserId='owner', connections=self.accounts),
            ROOT + '/approvals?status=pending': self.approvals,
        }[path])

    def preview(self):
        return setup.agent_setup(dict(SCOPE, action='preview'))

    def selection(self):
        reply = self.preview()
        self.assertEqual(reply['state'], 'preview')
        choice, = reply['choices']
        self.assertNotIn(GRANT, json.dumps(reply))
        self.assertNotIn(CONNECTION, json.dumps(reply))
        return dict(SCOPE, action='finish', target=choice['target'], revision=choice['revision'])

    def status(self, selection):
        return setup.agent_setup(dict(SCOPE, action='status', target=selection['target']))['state']

    def test_instructions_recovered_from_interrupted_wizard(self):
        choice = self.selection()
        self.assertEqual(setup.agent_setup(dict(choice, instructions='x'*3001))['state'], 'stale')
        self.assertFalse(self.posts)
        self.assertEqual(setup.agent_setup(dict(choice, instructions=' Check first. '))['state'], 'preparing')
        self.assertEqual(self.posts[0]['instructionsBundle'],
                         dict(entryFile='AGENTS.md', files={'AGENTS.md': 'Check first.'}))

    def test_contract_mismatch_stops_hire_but_keeps_status(self):
        choice = self.selection()
        self.contract.return_value = (None, [], [])
        self.assertEqual(setup.agent_setup(choice)['state'], 'unsupported')
        self.assertFalse(self.posts)
        self.assertEqual(self.status(choice), 'draft')

    def test_owner_drafts_only_and_no_writes_from_reads(self):
        query = {'action': 'list', 'company': COMPANY}
        self.assertEqual(setup.agent_setup(query), dict(state='drafts', drafts=[dict(id=AGENT, name='Anna', role='qa')]))
        self.board.assert_called_with(owner_of=COMPANY)
        self.assertEqual(self.status(self.selection()), 'draft')
        self.agent['createdByUserId'] = 'another'
        self.assertEqual(setup.agent_setup(query)['drafts'], [])
        self.assertEqual(self.preview()['state'], 'denied')
        self.agent['companyId'] = OTHER
        self.assertEqual(setup.agent_setup(query)['state'], 'denied')
        self.assertFalse(self.posts)

    def test_existing_binding_and_different_roles_keep_identity_and_permissions(self):
        self.agent['runtimeConfig']['aiConnection'] = self.binding
        self.accounts.append(dict(self.accounts[0], id=OTHER, name='Other', grantId=OTHER))
        for role in ('general', 'qa', 'engineer', 'ceo'):
            with self.subTest(role=role):
                self.agent.update(role=role, status='paused', lifecycleState='paused', lifecycleHolds=['setup'],
                                  pauseReason='setup')
                self.assertTrue(self.preview()['bound'])
                selection = self.selection()
                self.assertEqual(setup.agent_setup(selection)['state'], 'preparing')
                post = self.posts[-1]
                for field in ('role', 'name', 'appearance', 'title', 'reportsTo', 'defaultEnvironmentId',
                              'adapterType', 'budgetMonthlyCents', 'adapterConfig'):
                    self.assertEqual(post[field], self.agent[field])
                self.assertEqual(post['runtimeConfig']['aiConnection'], self.binding)
                self.assertFalse(post['runtimeConfig']['heartbeat']['enabled'])
                self.assertEqual(post['permissions'], dict(canCreateAgents=False, canCreateSkills=True))
                self.assertTrue(set(post).isdisjoint({'sourceIssueId', 'onboardingFirstAgent', 'status', 'setupId'}))
        self.assertEqual(len(self.posts), 4)

    def test_unbound_explicit_personal_subscription_only(self):
        self.accounts.append(dict(self.accounts[0], id=OTHER, grantId=OTHER, ownership='personal', ownerUserId='owner'))
        self.accounts.append(dict(self.accounts[-1], grantId=ENV, ownerUserId='another'))
        reply = self.preview()
        self.assertFalse(reply['bound'])
        self.assertEqual([x['mode'] for x in reply['choices']], ['shared', 'delegated'])
        choice = reply['choices'][1]
        setup.agent_setup(dict(SCOPE, action='finish', target=choice['target'], revision=choice['revision']))
        self.assertEqual(self.posts[0]['runtimeConfig']['aiConnection'],
                         dict(self.binding, mode='delegated', connectionId=OTHER, grantId=OTHER))

    def test_inherited_native_is_verified_and_pinned(self):
        self.agent['defaultEnvironmentId'] = None
        selection = self.selection()
        self.default = OTHER
        self.assertEqual(setup.agent_setup(selection)['state'], 'unsupported')
        self.assertFalse(self.posts)
        self.default = ENV
        self.assertEqual(setup.agent_setup(selection)['state'], 'preparing')
        self.assertEqual(self.posts[0]['defaultEnvironmentId'], ENV)

    def test_preserve_existing_personal_default_and_detect_change(self):
        binding = dict(mode='responsible_user', method='subscription', provider='openai')
        self.agent['runtimeConfig']['aiConnection'] = binding
        self.assertEqual(self.preview()['state'], 'connection')
        self.accounts[0].update(ownership='personal', ownerUserId='owner', isDefault=True)
        selection = self.selection()
        with patch.dict(self.accounts[0], grantId=OTHER):
            self.assertEqual(setup.agent_setup(selection)['state'], 'stale')
        self.assertFalse(self.posts)
        self.assertEqual(setup.agent_setup(selection)['state'], 'preparing')
        self.assertEqual(self.posts[0]['runtimeConfig']['aiConnection'], binding)
        self.accounts[0]['grantId'] = OTHER
        self.assertEqual(self.status(selection), 'conflict')

    def test_no_substitution_or_unknown_subscription(self):
        self.agent['runtimeConfig']['aiConnection'] = self.binding
        account = self.accounts[0]
        for changed in (dict(id=OTHER), dict(grantId=ENV), dict(status='revoked'), dict(method='api_key'),
                        dict(routing={'kind': 'local'}), dict(companyId=OTHER), dict(unavailableReason='private')):
            self.accounts = [dict(account, **changed)]
            self.assertIn(self.preview()['state'], ('connection', 'denied'))
        self.agent['runtimeConfig'].pop('aiConnection')
        self.accounts = [account, dict(account, id=OTHER, grantId=OTHER)]
        self.assertEqual(self.preview()['state'], 'connection')
        self.assertFalse(self.posts)

    def test_stale_preview_and_closed_access_never_hire(self):
        selection = self.selection()
        for row, changes in (
            (self.policy, dict(native_companies=[])), (self.fence, dict(mode='off')),
            (self.org, dict(requireBoardApprovalForNewAgents=True, status='archived')),
            (self.env, dict(status='archived', config={}, updatedAt='t2', envVars={'changed': True})),
            (self.agent, dict(updatedAt='t2', role='general', defaultEnvironmentId=OTHER, createdByUserId='other',
                              metadata={'setupAdapterPending': True}, adapterType='process', companyId=OTHER)),
            (self.agent['runtimeConfig']['heartbeat'], dict(enabled=True)),
            (self.agent['adapterConfig'], dict(model='new', provider='other', env={}, command='custom')),
            (self.agent['permissions'], dict(canCreateAgents=True, ceoHiringDeniedBy={})),
            (self.accounts[0], dict(grantId=OTHER, status='expired', name='different')),
        ):
            for key, value in changes.items():
                with self.subTest(key=key), patch.dict(row, {key: value}):
                    self.assertIn(setup.agent_setup(selection)['state'],
                                  ('blocked', 'stale', 'connection', 'unsupported', 'denied'))
        self.assertFalse(self.posts)

    def test_refuse_mutation_inputs_and_concurrent_write(self):
        selection = self.selection()
        for invalid in [dict(selection, agent='../agents'), dict(selection, action='create'),
                        dict(selection, role='ceo'), dict(selection, target='a' * 64), dict(selection, revision=None)]:
            self.assertNotEqual(setup.agent_setup(invalid)['state'], 'preparing')
        with setup._FINISH:
            self.assertEqual(setup.agent_setup(selection)['state'], 'busy')
        def change_during_read(path, body=None):
            if '/ai-connections' in path:
                self.agent['name'] = 'changed'
            return self.request(path, body)
        self.http.side_effect = change_during_read
        self.assertEqual(setup.agent_setup(selection)['state'], 'stale')
        self.assertFalse(self.posts)

    def test_lost_reply_and_repeated_confirmation_never_duplicate(self):
        selection = self.selection()
        def lost():
            self.agent.update(lifecycleState='verifying')
            raise TimeoutError('private')
        self.after = lost
        self.assertEqual(setup.agent_setup(selection)['state'], 'verifying')
        self.assertEqual(setup.agent_setup(selection)['state'], 'verifying')
        self.agent.update(lifecycleState='ready', status='idle')
        self.assertEqual(self.status(selection), 'ready')
        self.assertEqual(setup.agent_setup(selection)['state'], 'ready')
        self.agent['lifecycleError'] = {'message': 'private'}
        self.assertEqual(self.status(selection), 'failed')
        self.assertEqual(len(self.posts), 1)

    def test_approval_is_observed_never_granted(self):
        self.org['requireBoardApprovalForNewAgents'] = True
        selection = self.selection()
        self.after = lambda: self.agent.update(status='pending_approval', lifecycleState='pending_approval')
        self.assertEqual(setup.agent_setup(selection)['state'], 'approval_missing')
        self.approvals.append(dict(companyId=COMPANY, status='pending', type='hire_agent', payload=dict(agentId=AGENT)))
        self.assertEqual(self.status(selection), 'approval')
        self.assertEqual(setup.agent_setup(selection)['state'], 'approval')
        self.assertEqual(len(self.posts), 1)

    def test_idempotent_response_for_different_configuration_is_not_success(self):
        selection = self.selection()
        self.after = lambda: self.agent.update(status='idle', lifecycleState='ready')
        self.assertEqual(setup.agent_setup(selection)['state'], 'ready')
        for row, key, value in [(self.agent, 'name', 'other'), (self.agent['runtimeConfig']['heartbeat'], 'enabled', True),
                                (self.agent['adapterConfig'], 'codexPermissionMode', 'different'),
                                (self.agent['runtimeConfig']['aiConnection'], 'grantId', OTHER)]:
            with patch.dict(row, {key: value}):
                self.assertEqual(setup.agent_setup(selection)['state'], 'conflict')
        self.assertEqual(len(self.posts), 1)


if __name__ == '__main__':
    unittest.main()
