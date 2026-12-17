"""Contract-level Board fixture. No live credentials, environment test, queue or task."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import json
import sys
import os
import socket
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_panel as panel

ORG, NATIVE, ACCOUNT, GRANT, CEO, QA, OTHER = [
    '42000000-0000-4000-8000-00000000000' + n for n in '1234567']
ROOT = 'companies/' + ORG


class Board:
    def __init__(self):
        self.org = dict(name='Studio', id=ORG, issuePrefix='TT', status='active',
                        requireBoardApprovalForNewAgents=False, description=None, updatedAt='t0')
        self.identity = dict(isInstanceAdmin=True, memberships=[dict(companyId=ORG, membershipRole='owner', status='active')])
        self.rows = {}
        self.posts = []
        self.pending = []
        self.active = []
        self.failure = None
        self.accounts = [dict(id=ACCOUNT, companyId=ORG, grantId=GRANT, provider='openai', method='subscription',
                              status='connected', name='Team', ownership='shared', isDefault=False)]
        self.environment = dict(id=NATIVE, name='DevStack Native', config=panel.setup._NATIVE, envVars={},
                                status='active', driver='plugin', updatedAt='t0')

    def authorize(self, owner_of=None):
        panel.require(owner_of in (None, ORG), 'denied')
        return dict(owner='owner')

    def companies(self, **kwargs):
        return panel.directory([self.org], company=True)

    def request(self, path, body=None, *, method=None):
        if body is not None or method:
            self.posts.append((path, method or 'POST'))
            result = self.write(path, body, method)
            if self.failure == path:
                raise TimeoutError('private')
            return deepcopy(result)
        if path.startswith('agents/'):
            row = deepcopy(self.rows[path.split('/')[1].split('?')[0]])
            return dict(row, configurationRevision='e'*64) if path.endswith('/configuration') else row
        if path.startswith(ROOT + '/ai-connections/') and path.endswith('/active-runs'):
            return self.active
        if path.startswith(ROOT + '/ai-connections'):
            return dict(currentUserId='owner', connections=deepcopy(self.accounts), canManageConnections=True)
        if path.startswith('adapters?companyId='):
            return [dict(type=k, loaded=True, disabled=False, source='builtin',
                         supportedRunners=getattr(self, 'runners', ['paperclip', 'legacy'])) for k in ('claude_local', 'paperclip_runner', 'codex_local')]
        if path == ROOT + '/adapters/claude_local/models':
            return [dict(id='claude-test')]
        return deepcopy({
            ROOT: self.org, ROOT + '/agents': list(self.rows.values()), ROOT + '/environments': [self.environment],
            ROOT + '/approvals?status=pending': self.pending,
            'adapters/paperclip_runner/config-schema': {'fields': [
                dict(key='provider', options=[dict(value='codex')]), dict(key='lifecycleMode', default='per_turn')]},
            ROOT + '/adapters/paperclip_runner/models?provider=codex': [dict(id='alpha'), dict(id='beta')],
            ROOT + '/heartbeat-runs?limit=100&summary=true': [],
            ROOT + '/tools/gallery': {'apps': [dict(slug='fixture', name='Example', methods=[
                dict(key='ai-api_key', purpose='ai', transport='runtime_auth', grantKinds=['user', 'organization'],
                     ai=dict(provider='fixture', method='api_key'))])]},
            'companies?scope=accessible': [self.org], 'companies/stats': {ORG: dict(agentCount=len(self.rows))},
        }[path])

    def write(self, path, body, method):
        if path == ROOT + '/agents':
            key = body['setupId']
            row = dict(body, id=key, companyId=ORG, createdByUserId='owner', status='paused', lifecycleState='paused',
                       lifecycleHolds=['setup'], pauseReason='setup', lifecycleVersion=1, updatedAt='t0', metadata=None,
                       permissions=dict(canCreateAgents=True, canCreateSkills=True), icon=None, appearance={}, capabilities=None)
            if row['role'] == 'ceo':
                row['adapterConfig']['paperclipSkillSync'] = dict(desiredSkills=[
                    'paperclipai/paperclip/paperclip-board', 'paperclipai/paperclip/paperclip-converting-plans-to-tasks',
                    'paperclipai/paperclip/paperclip-create-agent', 'paperclipai/paperclip/para-memory-files'])
            self.rows[key] = row
            return row
        if path == ROOT + '/agent-hires':
            key = body['setupAgentId']
            row = self.rows[key]
            assert 'paperclipSkillSync' not in body['adapterConfig']
            assert body['runtimeConfig']['aiConnection']['grantId'] == GRANT
            row.update(status='idle', lifecycleState='ready', lifecycleHolds=[], pauseReason=None, lifecycleVersion=2)
            if self.org['requireBoardApprovalForNewAgents']:
                row.update(status='pending_approval', lifecycleState='pending_approval')
                self.pending.append(dict(id=OTHER, type='hire_agent', status='pending', companyId=ORG,
                                         requestedByUserId='owner', payload=dict(deepcopy(row), agentId=key)))
            return dict(agent=row)
        if path == ROOT + '/ai-connections':
            assert body['apiKey'] == 'example-only'
            self.accounts.append(dict(self.accounts[0], id=OTHER, grantId=QA, **body))
            return dict(connectionId=OTHER, grantId=QA)
        if path == 'tool-connections/' + OTHER:
            if method == 'DELETE':
                return self.accounts.pop()
            self.accounts[-1].update(body)
            return self.accounts[-1]
        if path == 'approvals/' + OTHER + '/approve':
            self.rows[CEO].update(status='paused', lifecycleState='preparing', lifecycleVersion=3)
            return {}
        if path.startswith('agents/' + CEO):
            row = self.rows[CEO]
            if method == 'PATCH':
                if 'runtimeSettings' in body:
                    settings = body['runtimeSettings']
                    assert settings['expected']['model'] == row['adapterConfig']['model']
                    row['adapterConfig']['model'] = settings['model']
                    if 'aiConnection' in settings:
                        row['runtimeConfig']['aiConnection'] = settings['aiConnection']
                else:
                    assert body.pop('expectedConfigurationRevision') == 'e'*64
                    row.update(body)
            elif path.endswith('/pause'):
                row.update(lifecycleState='paused', status='paused', lifecycleVersion=3)
            elif path.endswith('/resume'):
                row.update(lifecycleState='ready', status='idle', lifecycleVersion=4)
            elif path.endswith('/lifecycle/retry'):
                row.update(lifecycleState='verifying', lifecycleVersion=5, lifecycleError=None)
            else:
                raise AssertionError(path)
            return row
        raise AssertionError(path)


class Panel(unittest.TestCase):
    def setUp(self):
        def fake(obj, name, **kwargs):
            return self.enterContext(patch.object(obj, name, **kwargs))
        self.board = Board()
        self.policy = dict(native_environment_id=NATIVE, company_id=None, projects={}, project_companies={},
                           native_companies=[ORG], late_write_issue_ids=[], config_stamp=(1, 2, 3))
        self.gate = dict(panel.admission.INITIAL)
        fake(panel, 'Board', return_value=self.board)
        fake(panel.admin, 'pilot_policy', return_value=self.policy)
        fake(panel.admin, 'require_admin_mode')
        fake(panel.admission, 'read', return_value=self.gate)
        fake(panel.admission, 'OWNER_RECOVERY_WITNESS', new=Path('/nonexistent/owner-recovery'))
        fake(panel.sessions, 'update_read_lock', return_value=nullcontext())
        self.contract = fake(panel, 'contract', return_value=(panel.UPSTREAM, list(panel.ROUTES), ['qa', 'ceo']))
        self.org = dict(company=ORG, companyRevision=self.board.companies()[ORG]['revision'])
        self.choice = panel.account_ref(self.board.accounts[0])
        self.input = dict(self.org, action='agent-create', agent=CEO, role='ceo', name='Anna', model='alpha',
                          connection=self.choice, manager=None, budget=0, instructions='Example', title='', effort='')

    def execute(self, action, **fields):
        return panel.panel(dict(self.org, action=action, agent=CEO, revision=panel.revision(self.board.rows[CEO]), **fields))

    def test_held_agent_uses_its_own_adapter_and_account_without_hire(self):
        self.policy['native_companies'] = []
        self.board.accounts[0].update(provider='anthropic', method='api_key')
        choice = panel.account_ref(self.board.accounts[0])
        data = dict(self.org, action='agent-draft', agent=CEO, role='qa', name='Test', model='claude-test',
                    connection=choice, manager=None, budget=0, title='', adapter='claude_local')
        self.assertEqual(panel.panel(dict(action='models', company=ORG, adapter='claude_local'))['models'], ['claude-test'])
        for changes in (dict(adapter='process'), dict(adapter='http'), dict(adapter='../agents'),
                        dict(adapter='codex_local', model='alpha'), dict(connection=self.choice),
                        dict(model='alpha'), dict(company=OTHER), dict(defaultEnvironmentId=NATIVE)):
            self.assertNotEqual(panel.panel(dict(data, **changes))['state'], 'saved')
        with patch.dict(self.board.accounts[0], dict(status='expired')):
            self.assertEqual(panel.panel(dict(data, connection=panel.account_ref(self.board.accounts[0])))['state'], 'connection')
        self.assertFalse(self.board.posts)
        self.assertEqual(panel.panel(data), {'state':'saved'})
        saved = self.board.rows[CEO]
        self.assertTrue(panel.setup._draft(saved))
        self.assertEqual(saved['runtimeConfig']['aiConnection']['provider'], 'anthropic')
        self.assertEqual(saved['runtimeConfig']['aiConnection']['method'], 'api_key')
        self.assertEqual(saved['runtimeConfig']['heartbeat'], dict(wakeOnDemand=False, enabled=False))
        self.assertIsNone(saved['defaultEnvironmentId'])
        self.assertEqual(panel.panel(data)['state'], 'conflict')
        self.assertNotEqual(self.execute('resume')['state'], 'confirmed')
        self.assertEqual(self.board.posts, [(ROOT+'/agents', 'POST')])

    def test_claude_subscription_reuse_and_ambiguous_identity(self):
        item = self.board.accounts[0]
        item.update(provider='anthropic')
        data = dict(self.org, action='agent-draft', agent=CEO, role='ceo', name='Test', model='claude-test',
                    connection=panel.account_ref(item), manager=None, budget=0, title='', adapter='claude_local')
        self.board.accounts.append(dict(item, id=OTHER, grantId=QA))
        self.assertEqual(panel.panel(data)['state'], 'ambiguous')
        self.board.accounts.pop()
        self.assertEqual(panel.panel(data)['state'], 'saved')
        self.assertEqual(panel.panel(dict(data, name='Ewa', role='qa', agent=QA))['state'], 'saved')
        for row in self.board.rows.values():
            self.assertEqual(row['runtimeConfig']['aiConnection'], dict(provider='anthropic', method='subscription',
                connectionId=ACCOUNT, grantId=GRANT, mode='shared'))
        self.assertEqual(self.board.posts, [(ROOT+'/agents', 'POST')]*2)

    def test_runner_only_claude_is_a_held_setup_without_native_or_legacy_fallback(self):
        self.board.runners = ['paperclip']
        self.board.accounts[0].update(provider='anthropic')
        data = dict(self.org, action='agent-draft', agent=CEO, role='qa', name='Test', model='claude-test',
                    connection=panel.account_ref(self.board.accounts[0]), manager=None, budget=0, title='', adapter='claude_local')
        with patch.object(panel, 'draft_models', return_value=[]):
            self.assertEqual(panel.panel(dict(data, model=''))['state'], 'unsupported')
            self.assertFalse(self.board.posts)
        self.assertEqual(panel.panel(data), {'state':'saved'})
        row = self.board.rows[CEO]
        self.assertEqual((row['runner'], row['adapterType']), ('paperclip', 'paperclip_runner'))
        self.assertEqual(row['adapterConfig'], dict(provider='acpx', acpxAgent='claude', model='claude-test'))
        self.assertIsNone(row['defaultEnvironmentId'])
        self.assertEqual(row['runtimeConfig']['aiConnection']['method'], 'subscription')
        self.assertTrue(panel.setup._draft(row))
        self.assertEqual(panel.agent_summary(row, 'owner', {}, NATIVE)['harness'], 'claude_local')
        self.assertEqual(self.board.posts, [(ROOT+'/agents', 'POST')])
        self.board.runners = []
        self.assertEqual(panel.panel(dict(data, agent=QA, name='Anna'))['state'], 'unsupported')
        self.assertEqual(len(self.board.posts), 1)

    def test_llama_prefill_only_uses_enrolled_model(self):
        request = dict(self.org, action='llama', launcher='e'*64, name='Test')
        with (patch.object(panel.llama_launchers, 'resolve', return_value=dict(model='model-x')) as resolve,
              patch.object(panel, 'add_qwen', return_value={'state':'added'}) as hire):
            self.assertNotEqual(panel.panel(dict(request, command='my-tool'))['state'], 'added')
            hire.assert_not_called()
            self.assertEqual(panel.panel(request)['state'], 'added')
            resolve.assert_called_once_with('e'*64)
            hire.assert_called_once_with(dict(company=ORG, company_revision=self.org['companyRevision']),
                                         profile=dict(name='Test', model='model-x'))
            resolve.side_effect = ValueError()
            self.assertEqual(panel.panel(request)['state'], 'stale')
            hire.assert_called_once()

    def test_unusual_name_does_not_break_scope(self):
        panel.panel(self.input)
        self.board.rows[CEO].update(name='a'*256)
        view = panel.panel(dict(action='scope', company=ORG))
        self.assertEqual(view['state'], 'scope')
        self.assertFalse(view['agents'][0]['owner'])
        self.assertEqual(len(view['connections']), 1)

    def test_create_two_reuses_shared_connection_and_does_not_assign(self):
        before = deepcopy(self.policy)
        self.assertEqual(panel.panel(self.input), dict(state='ready'))
        self.assertEqual(panel.panel(dict(self.input, agent=QA, role='qa', name='Jan', manager=CEO)), dict(state='ready'))
        self.assertEqual(self.board.posts, [(ROOT+'/agents', 'POST'), (ROOT+'/agent-hires', 'POST')]*2)
        self.assertEqual(self.policy, before)
        self.assertEqual(panel.panel(self.input), dict(state='conflict'))
        self.assertEqual(len(self.board.posts), 4)

    def test_stale_selection_expiry_cross_company_wrong_environment_and_api_key(self):
        for key, value in (('model', 'other'), ('manager', OTHER), ('role', 'admin'), ('company', OTHER),
                           ('companyRevision', '0'*64), ('connection', 'a'*64), ('method', 'api_key'),
                           ('role', None), ('budget', True), ('adapterConfig', {})):
            self.assertNotEqual(panel.panel(dict(self.input, **{key: value}))['state'], 'ready')
        for change in (dict(status='expired'), dict(method='api_key'), dict(ownership='personal', ownerUserId='other'),
                       dict(routing={'kind':'other'}), dict(companyId=OTHER)):
            with patch.dict(self.board.accounts[0], change):
                self.assertIn(panel.panel(dict(self.input, connection=panel.account_ref(self.board.accounts[0])))['state'],
                              ('connection', 'denied'))
        self.board.environment.update(driver='local')
        self.assertEqual(panel.panel(self.input)['state'], 'blocked')
        self.board.identity.update(isInstanceAdmin=False)
        self.assertEqual(panel.panel(self.input)['state'], 'denied')
        self.assertFalse(self.board.posts)

    def test_lost_reply_keeps_draft_or_reads_hire_without_reposting(self):
        self.board.failure = ROOT + '/agents'
        self.assertEqual(panel.panel(self.input)['state'], 'unconfirmed')
        self.assertTrue(panel.setup._draft(self.board.rows[CEO]))
        self.assertEqual(panel.panel(self.input)['state'], 'conflict')
        self.board.failure = ROOT + '/agent-hires'
        self.assertEqual(panel.panel(dict(self.input, name='Other', agent=QA, role='qa'))['state'], 'ready')
        self.assertEqual(len(self.board.posts), 3)

    def test_approval_is_separate_and_explicit(self):
        self.board.org['requireBoardApprovalForNewAgents'] = True
        self.assertEqual(panel.panel(self.input)['state'], 'approval')
        self.assertEqual(len(self.board.posts), 2)
        with patch.dict(self.board.pending[0]['payload']['adapterConfig'], dict(model='beta')):
            self.assertEqual(self.execute('approve')['state'], 'stale')
            self.assertEqual(len(self.board.posts), 2)
        self.assertEqual(self.execute('approve')['state'], 'preparing')
        self.assertEqual(self.board.posts[-1], ('approvals/' + OTHER + '/approve', 'POST'))

    def test_draft_survives_change_of_connection_before_hire(self):
        initial = panel.setup.explicit_binding(self.board.accounts[0])
        with patch.object(panel, 'selection', side_effect=[initial, panel.Failure('connection')]):
            self.assertEqual(panel.panel(self.input)['state'], 'draft')
        self.assertTrue(panel.setup._draft(self.board.rows[CEO]))
        self.assertEqual(self.board.posts, [(ROOT+'/agents', 'POST')])

    def test_archive_cannot_race_local_enrollment(self):
        with panel.company_change():
            self.assertEqual(panel.panel(dict(self.org, action='archive'))['state'], 'busy')
        self.assertFalse(self.board.posts)

    def test_edit_by_revision_and_reject_duplicate_url_key(self):
        self.assertEqual(panel.panel(self.input)['state'], 'ready')
        self.assertEqual(self.execute('agent-edit', name='Dev Ops', title='Team lead', role='ceo',
                                      manager=None, budget=13)['state'], 'confirmed')
        self.assertEqual(self.board.rows[CEO]['name'], 'Dev Ops')
        self.assertEqual(panel.panel(dict(self.input, name='dev-ops', agent=QA))['state'], 'conflict')
        self.assertEqual(len(self.board.posts), 3)

    def test_preserve_responsible_user_binding_on_model_change(self):
        self.assertEqual(panel.panel(self.input)['state'], 'ready')
        binding = dict(mode='responsible_user', provider='openai', method='subscription')
        row = self.board.rows[CEO]
        row['runtimeConfig']['aiConnection'] = binding
        self.board.accounts[0].update(ownership='personal', ownerUserId='owner', isDefault=True)
        self.assertEqual(self.execute('runtime', model='beta', connection=None)['state'], 'confirmed')
        self.assertEqual(row['runtimeConfig']['aiConnection'], binding)
        self.assertEqual(row['adapterConfig']['model'], 'beta')

    def test_unavailable_or_ambiguous_subscription_prevents_hire_and_resume(self):
        self.board.accounts.append(dict(self.board.accounts[0], id=OTHER, grantId=QA))
        self.assertEqual(panel.panel(self.input)['state'], 'connection')
        self.assertFalse(self.board.posts)
        self.board.accounts.pop()
        self.assertEqual(panel.panel(self.input)['state'], 'ready')
        self.assertEqual(self.execute('pause')['state'], 'confirmed')
        self.board.accounts[0]['status'] = 'expired'
        self.assertEqual(self.execute('resume')['state'], 'connection')
        self.assertEqual(len(self.board.posts), 3)

    def test_hidden_or_disabled_runner_cannot_be_substituted(self):
        real = self.board.request
        def get(path, *args, **kwargs):
            result = real(path, *args, **kwargs)
            if path.startswith('adapters?'):
                result[-1]['supportedRunners'] = ['legacy']
            return result
        with patch.object(self.board, 'request', side_effect=get):
            self.assertEqual(panel.panel(self.input)['state'], 'unsupported')
        self.assertFalse(self.board.posts)

    def test_error_is_not_failed_qualification_and_runtime_edit_is_narrow(self):
        panel.panel(self.input)
        row = self.board.rows[CEO]
        row.update(status='error', errorReason='private')
        self.board.accounts[0].update(apiKey='private')
        view = panel.panel(dict(action='scope', company=ORG))
        self.assertNotIn('private', json.dumps(view))
        self.assertNotIn(GRANT, json.dumps(view))
        agent, = view['agents']
        self.assertEqual((agent['lifecycle'], agent['status'], agent['failed']), ('ready', 'error', False))
        self.assertEqual(self.execute('retry')['state'], 'blocked')
        self.board.accounts.append(dict(self.board.accounts[0], id=OTHER, grantId=QA, name='Other'))
        self.assertEqual(self.execute('runtime', connection=panel.account_ref(self.board.accounts[1]), model='beta')['state'], 'confirmed')
        self.assertEqual(row['runtimeConfig']['aiConnection']['grantId'], QA)
        self.assertEqual(self.execute('pause')['state'], 'confirmed')
        self.assertEqual(self.execute('resume')['state'], 'confirmed')
        row.update(lifecycleState='verifying', lifecycleError={'code': 'failed'})
        self.assertEqual(self.execute('retry')['state'], 'verifying')

    def test_key_only_transits_to_paperclip(self):
        data = dict(self.org, action='key-create', slug='fixture', name='Demo', scope='user', allAgents=False, apiKey='example-only')
        self.assertEqual(panel.panel(data), dict(state='confirmed'))
        self.assertNotIn('example-only', json.dumps(panel.panel(dict(action='scope', company=ORG))))
        account = self.board.accounts[-1]
        account.update(ownerUserId='owner')
        self.assertEqual(panel.panel(dict(self.org, action='connection-edit', connection=panel.account_ref(account),
                                         name='Renamed')), dict(state='confirmed'))
        self.assertEqual(panel.panel(dict(self.org, action='connection-remove', connection=panel.account_ref(account))),
                         dict(state='confirmed'))

    def test_pending_lifecycle_and_active_work_protect_against_deletion(self):
        panel.panel(self.input)
        self.board.rows[CEO].update(status='paused', lifecycleState='preparing')
        self.assertEqual(self.execute('agent-delete')['state'], 'blocked')
        self.board.active = [{'id': QA}]
        remove = dict(self.org, action='connection-remove', connection=self.choice)
        self.assertEqual(panel.panel(remove)['state'], 'busy')
        self.assertEqual(len(self.board.posts), 2)

    def test_qwen_resume_requires_original_process_profile_and_channel(self):
        panel.panel(self.input)
        row = self.board.rows[CEO]
        row.update(adapterType='process', adapterConfig=deepcopy(panel.QWEN_CONFIG), status='paused',
                   lifecycleState='paused', runtimeConfig=dict(heartbeat=dict(enabled=False, wakeOnDemand=True)))
        self.board.environment.update(driver='local')
        with patch.object(panel, '_qwen_channel', return_value=False):
            self.assertEqual(self.execute('resume')['state'], 'unsupported')
        with patch.object(panel, '_qwen_channel', return_value=True):
            with patch.dict(row['adapterConfig'], dict(shell=True)):
                self.assertEqual(self.execute('resume')['state'], 'unsupported')
            self.assertEqual(self.execute('resume')['state'], 'confirmed')
        self.assertEqual(len(self.board.posts), 3)

    def test_slow_catalogue_does_not_block_local_stop(self):
        import devstackd
        started, finish = threading.Event(), threading.Event()

        def slow(data):
            started.set()
            return dict(state='overview' if finish.wait(4) else 'offline')

        def send(op, data):
            client, server = socket.socketpair()
            self.addCleanup(client.close)
            client.settimeout(1)
            client.sendall(json.dumps(dict(op=op, data=data)).encode() + b'\n')
            devstackd.serve_client(server, os.getuid(), threading.BoundedSemaphore(1))
            return client

        with (patch.dict(devstackd.OPS, {'paperclip_admin_panel': slow, 'paperclip_admin_stop': lambda data: data}),
              patch.object(devstackd, 'PAPERCLIP_PANEL_SLOTS', threading.BoundedSemaphore(1))):
            try:
                first = send('paperclip_admin_panel', {'action': 'overview'})
                self.assertTrue(started.wait(1))
                busy = send('paperclip_admin_panel', {'action': 'overview'})
                self.assertEqual(json.loads(busy.recv(1024))['result']['state'], 'busy')
                target = dict(project_id=None, session_id='1'*32, run_id=OTHER)
                receipt = send('paperclip_admin_stop', target)
                self.assertEqual(json.loads(receipt.recv(1024))['result'], target)
            finally:
                finish.set()
            self.assertEqual(json.loads(first.recv(1024))['result']['state'], 'overview')

    def test_contract_drift_and_foreign_commands(self):
        for key in panel.ROUTES:
            self.contract.return_value = (panel.UPSTREAM, [k for k in panel.ROUTES if k != key], ['ceo'])
            self.assertEqual(panel.panel(self.input)['state'], 'incompatible')
        self.assertEqual(panel.panel(dict(self.input, path='companies'))['state'], 'invalid')
        self.assertFalse(self.board.posts)
        doc = dict(openapi='3.1', info=dict(version='1'), paths={'/api/demo': {'get': {
            'responses': {'200': {'$ref': '#/components/schemas/Test'}}}}}, components={'schemas': {'Test': {}}})
        original = panel.signature(doc, {'/demo': 'get'})
        doc['components']['schemas']['Test']['required'] = ['changed']
        self.assertNotEqual(original, panel.signature(doc, {'/demo': 'get'}))


if __name__ == '__main__':
    unittest.main()
