"""Finish an existing owner draft through Paperclip's setupAgentId contract."""
import json
import re
import threading

from paperclip_projects import (Board, ERRORS, Failure, admin, admission, caps,
                                digest, pc, require, sessions)

_FINISH = threading.Lock()
_NATIVE = {'pluginKey': 'devstack.native-environment', 'driverKey': 'devstack-native',
           'driverConfig': {}, 'runnerLifecycleMode': 'per_turn'}
# Do not replay redacted values, custom commands, secrets or another harness.
_CODEX = {'provider', 'model', 'codexPermissionMode', 'modelReasoningEffort', 'search',
          'timeoutSec', 'graceSec', 'lifecycleMode', 'opencodePermissionMode',
          'acpxAgent', 'acpxPermissionMode'}
_FIELDS = {'list': {'company'}, 'preview': {'company', 'agent'},
           'finish': {'company', 'agent', 'target', 'revision'},
           'status': {'company', 'agent', 'target'}}


def _text(value):
    return isinstance(value, str) and value.strip() and re.fullmatch(r'[^\x00-\x1f\x7f]{1,255}', value)


def _draft(row):
    return (row.get('status') == row.get('lifecycleState') == 'paused'
            and row.get('pauseReason') == 'setup' and row.get('lifecycleHolds') == ['setup'])


def _identity(row):
    require(_text(row['name']) and re.fullmatch('[a-z_]{1,48}', row['role']), 'unsupported')
    return {'id': pc.uuid(row['id']), 'name': row['name'], 'role': row['role']}


def _agent(board, company, owner, key):
    row = board.request('agents/' + key + '?companyId=' + company)
    require(row['companyId'] == company and row['id'] == key and row.get('createdByUserId') == owner, 'denied')
    return row


def _context(board, company, policy):
    root = 'companies/' + company
    org = board.request(root)
    require(org['id'] == company and org['status'] == 'active' and not org.get('archivedAt')
            and isinstance(org['requireBoardApprovalForNewAgents'], bool), 'stale')
    matches = [e for e in board.request(root + '/environments') if e['id'] == policy['native_environment_id']]
    require(len(matches) == 1 and matches[0]['driver'] == 'plugin' and matches[0]['status'] == 'active'
            and matches[0]['config'] == _NATIVE and matches[0]['envVars'] == {}, 'blocked')
    return org, matches[0]


def _payload(board, row, environment):
    require(_draft(row), 'stale')
    selected = row['defaultEnvironmentId']
    if selected is None:
        selected = board.request('instance/settings')['defaultEnvironmentId']
    adapter, runtime = row['adapterConfig'], row['runtimeConfig']
    # setupId creation seeds these four role skills for CEO. Paperclip
    # applies them again on hire. Never forward arbitrary skill selections.
    if 'paperclipSkillSync' in adapter:
        require(row['role'] == 'ceo' and adapter['paperclipSkillSync'] == {'desiredSkills': [
            'paperclipai/paperclip/paperclip-board', 'paperclipai/paperclip/paperclip-converting-plans-to-tasks',
            'paperclipai/paperclip/paperclip-create-agent', 'paperclipai/paperclip/para-memory-files']}, 'unsupported')
        adapter = {k: v for k, v in adapter.items() if k != 'paperclipSkillSync'}
    require(row['adapterType'] == 'paperclip_runner' and selected == environment
            and adapter.get('provider') == 'codex' and set(adapter) <= _CODEX
            and re.fullmatch('[A-Za-z0-9._-]{1,240}', adapter.get('model') or '')
            and adapter.get('lifecycleMode', 'per_turn') == 'per_turn'
            and row.get('metadata') in (None, {}, {'setupAdapterPending': False})
            and set(runtime) <= {'heartbeat', 'aiConnection'}
            and runtime.get('heartbeat', {}).get('enabled') is False
            and set(row['permissions']) <= {'canCreateAgents', 'canCreateSkills', 'interactions',
                                             'trustPreset', 'authorizationPolicy'}
            and all(isinstance(row['permissions'].get(k), bool) for k in ('canCreateAgents', 'canCreateSkills'))
            and not row['appearance'].get('customAvatarAssetId'), 'unsupported')
    # No onboardingFirstAgent, role inference, approval override or source issue.
    # Paperclip alone carries interaction permissions from the locked setup.
    permissions = {k: v for k, v in row['permissions'].items() if k != 'interactions'}
    return {'setupAgentId': row['id'], 'adapterConfig': adapter, 'permissions': permissions, 'defaultEnvironmentId': selected, **{k: row[k] for k in (
        'name', 'role', 'title', 'icon', 'appearance', 'reportsTo', 'capabilities',
        'adapterType', 'runtimeConfig', 'budgetMonthlyCents')}}


def _target(row, binding, default=None):
    # Reconstructible after hire, even when the response was lost. Paperclip
    # adds role skills and instructions when it prepares the final agent.
    adapter = row['adapterConfig']
    return digest([row['companyId'], _identity(row), row['defaultEnvironmentId'], row['adapterType'],
                   {k: v for k, v in adapter.items() if k in _CODEX},
                   dict(row['runtimeConfig'], aiConnection=binding), row['reportsTo'],
                   row['budgetMonthlyCents'], row['permissions'], default])


def active_account(item, owner):
    return (item['status'] == 'connected' and not item.get('routing') and not item.get('unavailableReason')
            and (item['ownership'] == 'shared' or
                 (item['ownership'] == 'personal' and item.get('ownerUserId') == owner)))


def selectable(item, owner):
    return item['provider'] == 'openai' and item['method'] == 'subscription' and active_account(item, owner)


def explicit_binding(item):
    return dict(mode='shared' if item['ownership'] == 'shared' else 'delegated',
                provider=item['provider'], method=item['method'],
                connectionId=pc.uuid(item['id']), grantId=pc.uuid(item['grantId']))


def _accounts(board, owner, row):
    view = board.request('companies/' + row['companyId'] + '/ai-connections?agentId=' + row['id'])
    require(view['currentUserId'] == owner, 'denied')
    for item in view['connections']:
        require(item['companyId'] == row['companyId'], 'denied')
        if selectable(item, owner):
            yield item


def _default(accounts):
    matches = [a for a in accounts if a['ownership'] == 'personal' and a.get('isDefault') is True]
    require(len(matches) == 1, 'connection')
    return [pc.uuid(matches[0]['id']), pc.uuid(matches[0]['grantId'])]


def _choices(board, owner, org, env, row, stamp):
    accounts = list(_accounts(board, owner, row))
    saved = row['runtimeConfig'].get('aiConnection')
    # Preserve the wizard's "Your default" binding only when already chosen.
    dynamic = saved == dict(provider='openai', method='subscription', mode='responsible_user')
    default = _default(accounts) if dynamic else None
    choices = {}
    for item in accounts:
        if dynamic:
            if [item['id'], item['grantId']] != default:
                continue
            binding = saved
        else:
            binding = explicit_binding(item)
        if saved is not None and saved != binding:
            continue
        mode = binding['mode']
        target = _target(dict(row, defaultEnvironmentId=env['id']), binding, default)
        label = item['name']
        require(_text(label) and target not in choices, 'connection')
        revision = digest([stamp, org['name'], org['issuePrefix'], org['requireBoardApprovalForNewAgents'],
                           env['updatedAt'], row, target, label, mode])
        choices[target] = (dict(label=label, mode=mode, target=target, revision=revision), binding)
    require(choices and len(choices) <= 1000, 'connection')
    # An owner must be able to tell two subscriptions apart before selecting.
    require(len({(v['label'], v['mode']) for v, _ in choices.values()}) == len(choices), 'connection')
    return choices


def _status(board, owner, row, target):
    if _draft(row):
        return 'draft'
    binding = row['runtimeConfig'].get('aiConnection')
    require(binding, 'conflict')
    default = _default(_accounts(board, owner, row)) if binding['mode'] == 'responsible_user' else None
    require(_target(row, binding, default) == target, 'conflict')
    state, status = row['lifecycleState'], row['status']
    if row.get('lifecycleError') or state in ('rejected', 'terminated'):
        return 'failed'
    if state == status == 'pending_approval':
        approvals = board.request('companies/' + row['companyId'] + '/approvals?status=pending')
        matches = [a for a in approvals if a['companyId'] == row['companyId'] and a['type'] == 'hire_agent'
                   and a['status'] == 'pending' and a['payload'].get('agentId') == row['id']]
        return 'approval' if len(matches) == 1 else 'approval_missing'
    if state == 'paused' and status == 'paused':
        return 'paused'
    if not row['lifecycleHolds']:
        if state == 'ready' and status in ('idle', 'active', 'running', 'error'):
            return 'ready'
        if state in ('preparing', 'verifying') and status == 'paused':
            return state
    return 'unconfirmed'


def add_instructions(body, value):
    require(isinstance(value, str) and len(value) <= 3000 and '\0' not in value, 'stale')
    if value.strip():
        body['instructionsBundle'] = dict(entryFile='AGENTS.md', files={'AGENTS.md': value.strip()})


def _run(data):
    action = data.get('action')
    extra = {'instructions'} if action == 'finish' and 'instructions' in data else set()
    require(action in _FIELDS and set(data) == _FIELDS[action] | {'action'} | extra, 'stale')
    company = pc.uuid(data['company'])
    for k in ('target', 'revision'):
        if k in data:
            require(isinstance(data[k], str) and pc.SCOPE.fullmatch(data[k]), 'stale')
    policy = admin.pilot_policy()
    require(policy and 'native_environment_id' in policy and caps.native_workspace_policy(policy)
            and pc.company_enrolled(policy, company), 'blocked')
    board = Board()
    owner = board.authorize(owner_of=company)['owner']
    if action == 'finish':
        from paperclip_panel import contract
        _, groups, _ = contract(board, refresh=True)
        require({'companies', 'agents', 'connections'} <= set(groups), 'unsupported')
    root = 'companies/' + company
    org, env = _context(board, company, policy)
    if action == 'list':
        rows = board.request(root + '/agents')
        require(all(a['companyId'] == company for a in rows), 'denied')
        drafts = [_identity(a) for a in rows if a.get('createdByUserId') == owner and _draft(a)]
        require(len({a['id'] for a in drafts}) == len(drafts) <= 1000, 'stale')
        return {'state': 'drafts', 'drafts': drafts}

    key = pc.uuid(data['agent'])
    row = _agent(board, company, owner, key)
    if action == 'status' or (action == 'finish' and not _draft(row)):
        return {'state': _status(board, owner, row, data['target'])}
    body = _payload(board, row, env['id'])
    fence = admission.read()
    require(fence['mode'] == 'open', 'blocked')
    choices = _choices(board, owner, org, env, row, admin.mapping_revision(policy, fence))
    if action == 'preview':
        return dict(state='preview', name=row['name'], role=row['role'], model=row['adapterConfig']['model'],
                    approval=org['requireBoardApprovalForNewAgents'], bound=bool(row['runtimeConfig'].get('aiConnection')),
                    choices=[v for v, _ in choices.values()])

    target = data['target']
    require(target in choices and choices[target][0]['revision'] == data['revision'], 'stale')
    body['runtimeConfig'] = dict(row['runtimeConfig'], aiConnection=choices[target][1])
    add_instructions(body, data.get('instructions', ''))
    return submit_hire(board, owner, row, policy, fence, body, target)


def submit_hire(board, owner, row, policy, fence, body, target):
    key, company = row['id'], row['companyId']
    root = 'companies/' + company
    # The hire route has a setup-ID lock but no If-Match for concurrent draft edits.
    require(row == _agent(board, company, owner, key) and admin.pilot_policy() == policy, 'stale')
    admission.require_open(fence['revision'])
    try:
        result = board.request(root + '/agent-hires', body)
        require(result['agent']['id'] == key and result['agent']['companyId'] == company, 'conflict')
    except Failure as exc:
        if exc.state in ('not-sent', 'denied', 'unsupported', 'conflict', 'stale'):
            raise
        # The server may have committed before returning an error.
    except ERRORS:
        pass
    outcome = _status(board, owner, _agent(board, company, owner, key), target)
    return {'state': 'unconfirmed' if outcome == 'draft' else outcome}


def agent_setup(data):
    try:
        admin.require_admin_mode()
        if data.get('action') == 'finish':
            require(_FINISH.acquire(blocking=False), 'busy')
            try:
                with sessions.update_read_lock():
                    return _run(data)
            finally:
                _FINISH.release()
        result = _run(data)
        require(len(json.dumps(result)) < 130000, 'unsupported')
        return result
    except Failure as exc:
        return {'state': {'not-sent': 'offline', 'connect': 'offline', 'api': 'unconfirmed'}.get(exc.state, exc.state)}
    except ERRORS:
        return {'state': 'unconfirmed'}
