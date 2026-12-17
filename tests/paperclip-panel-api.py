"""Opt-in upstream contract exercise on a disposable, uncredentialed test server.

Requires an isolated Paperclip on 127.0.0.1:19347 with local_trusted, no
provider credentials, no scheduler and its own database. Creates synthetic
companies and three pending approvals. Never approves, runs or connects.
"""
import http.client
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_panel as panel
import paperclip_projects as projects


class Isolated:
    def request(self, path, body=None, *, method=None):
        conn = http.client.HTTPConnection('127.0.0.1', 19347, timeout=10)
        try:
            conn.request(method or ('POST' if body is not None else 'GET'), '/api/' + path,
                         json.dumps(body) if body is not None else None,
                         {'Content-Type': 'application/json', 'Origin': 'http://127.0.0.1:19347'})
            response = conn.getresponse()
            if response.status not in (200, 201):
                raise RuntimeError(f'Unexpected HTTP {response.status}')
            return json.loads(response.read())
        finally:
            conn.close()


def main():
    if not __debug__ or sys.argv[1:] != ['--disposable']:
        raise SystemExit('Only for an isolated test server. Pass --disposable.')
    board = Isolated()
    call = board.request
    if call('health')['deploymentMode'] != 'local_trusted':
        raise SystemExit('Refusing to modify a managed installation')
    groups, roles = panel.inspect_contract(call('openapi.json'))
    assert set(groups) == set(panel.ROUTES) and {'ceo', 'engineer'} <= set(roles)
    org = call('companies', dict(name='DevStack acceptance ' + uuid.uuid4().hex[:8]))
    root = 'companies/' + org['id']
    call(root, {'requireBoardApprovalForNewAgents': True}, method='PATCH')
    assert call(root)['requireBoardApprovalForNewAgents'] is True
    assert not call(root + '/agents') and not call(root + '/ai-connections')['connections']
    env, = [e for e in call(root + '/environments') if e['driver'] == 'local']
    model = call(root + '/adapters/paperclip_runner/models?provider=codex')[0]['id']
    methods = panel.gallery(board, root)
    assert any(m['slug'] == m['provider'] == 'anthropic' and m['method'] == 'subscription'
               and m['key'] == 'ai-subscription' and set(m['scopes']) == {'organization', 'user'}
               and 'claude_local' in m['draftAdapters'] for m in methods)
    for role in ('ceo', 'engineer'):
        key = str(uuid.uuid4())
        row = call(root + '/agents', dict(setupId=key, name=role, role=role, runner='paperclip',
                   adapterType='paperclip_runner', adapterConfig=dict(provider='codex', model=model),
                   defaultEnvironmentId=env['id'], runtimeConfig=dict(heartbeat=dict(enabled=False, wakeOnDemand=True))))
        assert row['id'] == key and panel.setup._draft(row)
        stored = panel.setup._agent(board, org['id'], 'local-board', key)
        assert panel.revision(row) == panel.revision(stored)
        # Exercise only upstream draft/hire shapes. The production integration
        # separately requires a verified Native environment and subscription.
        body = panel.setup._payload(board, stored, env['id'])
        assert 'aiConnection' not in body['runtimeConfig']
        body['instructionsBundle'] = dict(entryFile='AGENTS.md', files={'AGENTS.md': 'Offline API contract test.'})
        assert call(root)['requireBoardApprovalForNewAgents'] is True
        post = call(root + '/agent-hires', body)
        hired = panel.setup._agent(board, org['id'], 'local-board', key)
        assert post['agent']['id'] == key and hired['status'] == hired['lifecycleState'] == 'pending_approval'
        assert panel.setup._target(stored, None) == panel.setup._target(hired, None)
        pending = call(root + '/approvals?status=pending')
        match, = [a for a in pending if a['payload']['agentId'] == key]
        assert match['requestedByUserId'] == 'local-board'
        panel.check_approval_payload(hired, match['payload'])
        config = call('agents/' + key + '/configuration')
        assert panel.pc.SCOPE.fullmatch(config['configurationRevision'])
        assert all(config[k] == hired[k] for k in ('id', 'companyId', 'updatedAt', 'adapterConfig', 'runtimeConfig',
                                                  'name', 'role', 'title', 'reportsTo', 'budgetMonthlyCents'))
    assert len(call(root + '/agents')) == 2 and not call(root + '/projects')
    assert not call(root + '/heartbeat-runs?limit=100&summary=true')
    print('PASS two distinct drafts and pending hires. No approvals granted, projects or runs.')

    model_key = panel.llama_launchers.model_key('fixture-model')
    expected = projects.process_config(model_key)
    pending = call(root + '/agent-hires', dict(name='Local model', role='general', adapterType='process',
        runner='legacy', defaultEnvironmentId=env['id'], adapterConfig=expected,
        runtimeConfig=dict(heartbeat=dict(enabled=False, wakeOnDemand=True))))
    process = pending['agent']
    assert process['status'] == 'pending_approval'
    assert projects._qwen_agent(process, org['id'], env['id'], expected) == process['id']
    assert projects.process_binding(process['adapterConfig']) == model_key
    assert not call(root + '/heartbeat-runs?limit=100&summary=true')
    print('PASS Local Process retained the model binding pending approval. No execution.')

    # Agent creation independent of Native enrollment, across companies.
    other = call('companies', dict(name='DevStack adapters ' + uuid.uuid4().hex[:8]))
    other_root = 'companies/' + other['id']
    profiles = panel.draft_inventory(call('adapters?companyId=' + other['id']))
    assert set(panel.DRAFT_ADAPTERS) == set(profiles)
    for adapter in profiles:
        models = panel.draft_models(board, other['id'], adapter)
        values = dict(agent=str(uuid.uuid4()), name='Test ' + adapter, title='', role='general',
                      manager=None, budget=0, adapter=adapter, model=models[0] if models else '', connection=None)
        result = panel.create_held_draft(board, other['id'], 'local-board', roles, values)
        assert result == {'state': 'saved'}
    assert len(call(other_root + '/agents')) == len(profiles)
    assert len(call(root + '/agents')) == 3 and not call(other_root + '/projects')
    assert not call(other_root + '/heartbeat-runs?limit=100&summary=true')
    assert not call(other_root + '/approvals?status=pending')
    print('PASS held Paperclip setups without hires:', ', '.join(profiles))

    class RunnerOnly(Isolated):
        def request(self, path, *args, **kwargs):
            reply = super().request(path, *args, **kwargs)
            # Reproduce the managed inventory. All writes and reads use the real API.
            if path == 'adapters?companyId=' + other['id']:
                for item in reply:
                    if item['type'] in panel.RUNNER_DRAFTS:
                        item['supportedRunners'] = ['paperclip']
            return reply

    for adapter, expected in panel.RUNNER_DRAFTS.items():
        models = panel.draft_models(board, other['id'], adapter)
        if not models:
            assert adapter != 'claude_local'
            continue
        values = dict(agent=str(uuid.uuid4()), name='Runner ' + adapter, title='', role='general',
                      manager=None, budget=0, adapter=adapter, model=models[0], connection=None)
        assert panel.create_held_draft(RunnerOnly(), other['id'], 'local-board', roles, values) == {'state':'saved'}
        stored = panel.setup._agent(board, other['id'], 'local-board', values['agent'])
        assert stored['adapterType'] == 'paperclip_runner' and stored['defaultEnvironmentId'] is None
        assert all(stored['adapterConfig'][key] == value for key, value in dict(expected, model=models[0]).items())
        print('PASS held Runner setup', adapter)

    # Test the upstream *shape* of a held binding. These random references do
    # not name a real account or grant. No hire or credential validation.
    binding = dict(provider='anthropic', method='subscription', mode='shared',
                   connectionId=str(uuid.uuid4()), grantId=str(uuid.uuid4()))
    model = panel.draft_models(board, other['id'], 'claude_local')[0]
    for index in range(2):
        key = str(uuid.uuid4())
        call(other_root + '/agents', dict(setupId=key, name=f'Claude contract {index}', role='qa',
             runner='paperclip' if index else 'legacy', adapterType='paperclip_runner' if index else 'claude_local',
             adapterConfig=dict(model=model, **(panel.RUNNER_DRAFTS['claude_local'] if index else {})),
             defaultEnvironmentId=None, runtimeConfig=dict(aiConnection=binding,
             heartbeat=dict(enabled=False, wakeOnDemand=False))))
        stored = panel.setup._agent(board, other['id'], 'local-board', key)
        assert panel.setup._draft(stored) and stored['runtimeConfig']['aiConnection'] == binding
        assert stored['defaultEnvironmentId'] is None and stored['adapterConfig']['model'] == model
    assert not call(other_root + '/heartbeat-runs?limit=100&summary=true')
    assert not call(other_root + '/approvals?status=pending')
    assert not call(other_root + '/ai-connections')['connections']
    print('PASS two Claude drafts persisted the same synthetic subscription reference. No credentials or hires.')


if __name__ == '__main__':
    main()
