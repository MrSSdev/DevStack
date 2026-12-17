"""Owner-only projections and commands for the pinned Paperclip Board API."""
import json
import re
import threading
import time
from contextlib import nullcontext

import llama_launchers
import paperclip_agent_setup as setup
from paperclip_projects import (Board, ERRORS, Failure, admin, admission, caps, digest,
                                directory, pc, require, sessions, add_qwen, QWEN_CONFIG,
                                _qwen_agent, _qwen_channel, company_change, process_binding, process_command)

UPSTREAM = '89c6e38ad182962d6deb99f58580b822131316f2'
ORG = '/companies/{companyId}'
AGENT = '/agents/{id}'
AI = ORG + '/ai-connections'
# Exact methods, parameters, request and response schemas, including referenced
# components. Recheck route behavior in source before changing these signatures.
ROUTES = {
    'companies': {
        '/companies': 'get post', '/companies/stats': 'get', ORG: 'get patch',
        ORG + '/archive': 'post', '/cli-auth/me': 'get', '/cli-auth/challenges': 'post',
    },
    'connections': {
        AI: 'get post', AI + '/{connectionId}/active-runs': 'get',
        ORG + '/tools/gallery': 'get', '/tool-connections/{connectionId}': 'patch delete',
        AI + '/local/attempts': 'post', AI + '/local/check': 'post', AI + '/local': 'post',
    },
    'agents': {
        ORG + '/agents': 'get post', ORG + '/agent-hires': 'post', AGENT: 'get patch delete',
        AGENT + '/configuration': 'get', AGENT + '/lifecycle/retry': 'post', AGENT + '/pause': 'post', AGENT + '/resume': 'post',
        AGENT + '/qualify-runner': 'post', ORG + '/environments': 'get',
        ORG + '/approvals': 'get', '/approvals/{id}/approve': 'post',
        '/instance/settings': 'get', '/adapters': 'get', '/adapters/{type}/config-schema': 'get',
        ORG + '/adapters/{type}/models': 'get', ORG + '/heartbeat-runs': 'get',
    },
}
EXPECTED = {
    'companies': '390b6cb5c77435075160e185905344482f37862dec5b2abfb131e9615d128066',
    'connections': '4939678e60aea14143cc585ba74b626a16b3ab470757e9f8cd6378fa7432c122',
    'agents': '7915bfc1a8e8df89bdf0037b4812f2c4ca8d9703e3bb81ab8c938891330af3a6',
}
_cache = None
_contract_lock = threading.Lock()


def signature(doc, endpoints):
    used = {}
    def visit(value):
        if isinstance(value, dict):
            if '$ref' in value and value['$ref'] not in used:
                ref = value['$ref']
                target = doc
                for part in ref.split('/')[1:]:
                    target = target[part]
                used[ref] = target
                visit(target)
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    for path, methods in endpoints.items():
        definition = doc['paths']['/api' + path]
        if 'parameters' in definition:
            used[path] = definition['parameters']
            visit(used[path])
        for method in methods.split():
            route = definition[method]
            used[method + path] = route
            visit(route)
    return digest([doc['openapi'], doc['info']['version'], used])


def inspect_contract(doc):
    compatible = []
    for group, routes in ROUTES.items():
        try:
            if signature(doc, routes) == EXPECTED[group]:
                compatible.append(group)
        except ERRORS:
            continue
    roles = []
    if 'agents' in compatible:
        body = doc['paths']['/api' + ORG + '/agents']['post']['requestBody']
        roles = body['content']['application/json']['schema']['properties']['role']['enum']
    return compatible, roles


def contract(board, refresh=False):
    global _cache
    health = board.request('health')
    require(health['status'] == 'ok', 'offline')
    commit = health.get('commit')
    if commit != UPSTREAM or health.get('deploymentMode') != 'authenticated':
        return commit if re.fullmatch('[a-f0-9]{40}', commit or '') else None, [], []
    with _contract_lock:
        key = (board.route.witness, commit)
        if refresh or not _cache or _cache[0] != key or time.monotonic() >= _cache[1]:
            _cache = key, time.monotonic() + 60, inspect_contract(board.request('openapi.json'))
        return commit, *_cache[2]


def label(value, limit=160):
    require(setup._text(value) and len(value) <= limit and value.strip() == value, 'invalid')
    return value


def description(value):
    require(isinstance(value, str) and len(value) <= 3000 and '\0' not in value)
    return value.strip() or None


def owner(board, company=None):
    account = board.authorize(owner_of=company)
    require(board.identity['isInstanceAdmin'] is True, 'denied')
    return account['owner']


def overview(board, version, groups):
    view = dict(state='overview', version=version, groups=groups, companies=[])
    try:
        owner(board)
    except Failure as exc:
        if exc.state not in ('connect', 'denied'):
            raise
        return dict(view, authorization=exc.state)
    if 'companies' not in groups:
        return dict(view, authorization='authorized')
    rows = board.request('companies?scope=accessible')
    stats = board.request('companies/stats')
    policy = admin.pilot_policy()
    projects = list(policy['projects']) if policy else []
    visible = directory(rows, company=True)
    owned = {m['companyId'] for m in board.identity['memberships']
             if m['membershipRole'] == 'owner' and m['status'] == 'active'}
    for row in rows:
        key = row['id']
        if key in visible:
            count = sum(pc.project_company(policy, k) == key for k in projects)
            view['companies'].append(dict(**visible[key], owned=key in owned, status=row['status'],
                description=row.get('description'), approval=row['requireBoardApprovalForNewAgents'],
                projects=count, agents=stats.get(key, {}).get('agentCount', 0)))
    return dict(view, authorization='authorized')


def change_company(board, data):
    action = data['action']
    if action == 'archive':
        policy = admin.pilot_policy()
        require(policy and not pc.company_enrolled(policy, data['company']), 'mapped')
        path = 'companies/' + data['company']
        board.request(path + '/archive', {})
        row = board.request(path)
        require(row['id'] == data['company'] and row['status'] == 'archived', 'unconfirmed')
        return dict(state='confirmed')
    name = label(data['name'])
    fields = dict(name=name, description=description(data['description']))
    if action == 'company-create':
        rows = board.companies()
        require(all(r['name'].casefold() != name.casefold() for r in rows.values()), 'conflict')
        key = pc.uuid(board.request('companies', fields)['id'])
        owner(board, key)
    else:
        key = data['company']
        board.request('companies/' + key, fields, method='PATCH')
    row = board.request('companies/' + key)
    require(row['id'] == key and all(row[k] == v for k, v in fields.items()), 'unconfirmed')
    return dict(state='confirmed', company=key)


# The pinned built-ins verified for a model-only, held Paperclip setup.
# These compatibility rules follow shared/ai-connections.ts. Inventory,
# provider methods, connection visibility, and models always come from Board.
DRAFT_ADAPTERS = {
    'claude_local': {'anthropic': ('api_key', 'subscription')},
    'codex_local': {'openai': ('api_key', 'subscription')},
    'gemini_local': {'google': ('api_key',)},
    'grok_local': {'xai': ('api_key', 'subscription')},
    'cursor': {}, 'kimi_local': {},
    'opencode_local': {'openrouter': ('api_key',)},
    'pi_local': {key: ('api_key',) for key in ('openrouter', 'openai', 'anthropic', 'google')},
}


# Pinned shared/agent-runner.ts profiles. A held setup has no environment
# selection. A catalog advertising only Runner cannot accept a legacy profile.
RUNNER_DRAFTS = {
    'claude_local': dict(provider='acpx', acpxAgent='claude'),
    'grok_local': dict(provider='acpx', acpxAgent='grok'),
    'pi_local': dict(provider='acpx', acpxAgent='pi'),
    'opencode_local': dict(provider='opencode'),
}


def draft_inventory(inventory):
    active = {a['type']: a for a in inventory if a['source'] == 'builtin' and a['loaded'] and not a['disabled']}
    runner = active.get('paperclip_runner')
    choices = {}
    for key, row in active.items():
        modes = row.get('supportedRunners')
        if key not in DRAFT_ADAPTERS or not isinstance(modes, list):
            continue
        if 'legacy' in modes:
            choices[key] = 'legacy'
        elif ('paperclip' in modes and key in RUNNER_DRAFTS and runner
              and ('supportedAdapters' not in runner or key in runner['supportedAdapters'])):
            choices[key] = 'paperclip'
    return choices


def draft_bindings(item):
    if item.get('routing'):
        return []
    return [adapter for adapter, methods in DRAFT_ADAPTERS.items()
            if item['method'] in methods.get(item['provider'], ())]


def draft_models(board, company, adapter, inventory=None):
    # No caller-supplied path, query, credential, environment or refresh flag.
    if inventory is None:
        inventory = draft_inventory(board.request('adapters?companyId=' + company))
    require(adapter in DRAFT_ADAPTERS and adapter in inventory, 'unsupported')
    rows = board.request('companies/' + company + '/adapters/' + adapter + '/models')
    models = list(dict.fromkeys(r['id'] for r in rows if re.fullmatch('[a-zA-Z0-9._:/+-]{1,240}', r['id'])))
    require(models or not rows, 'unsupported')
    return models


def draft_connection(board, company, user, data):
    if data['connection'] is None:
        return None
    adapter = data['adapter']
    visible = accounts(board, company, user)['connections']
    matches = [item for item in visible if account_ref(item) == data['connection']
               and adapter in draft_bindings(item) and setup.active_account(item, user)]
    require(len(matches) == 1, 'connection')
    item = matches[0]
    require(sum(setup.active_account(a, user) and a['name'].strip().casefold() == item['name'].strip().casefold()
                and all(a[k] == item[k] for k in ('provider', 'method', 'ownership')) for a in visible) == 1, 'ambiguous')
    if adapter in ('opencode_local', 'pi_local'):
        require(data['model'].startswith(item['provider'] + '/'), 'connection')
    return setup.explicit_binding(item)


def create_held_draft(board, company, user, roles, data):
    # setupOnly never installs the connection or requests a hire. The
    # environment remains undecided. Never use a local executor as fallback.
    key, adapter, model = pc.uuid(data['agent']), data['adapter'], data['model']
    require(data['budget'] == 0, 'unsupported')
    agents = roster(board, company)
    base = basics(data, agents, roles)
    require(not any(a['id'] == key for a in agents), 'conflict')
    unique_name(agents, base['name'])
    inventory = draft_inventory(board.request('adapters?companyId=' + company))
    models = draft_models(board, company, adapter, inventory)
    mode = inventory[adapter]
    require(model in models or (mode == 'legacy' and not models and model == ''), 'unsupported')
    config = dict(model=model) if model else {}
    if adapter == 'codex_local':
        # The upstream Local adapter otherwise defaults to bypassing its sandbox.
        config['dangerouslyBypassApprovalsAndSandbox'] = False
    runtime = dict(heartbeat=dict(enabled=False, wakeOnDemand=False))
    binding = draft_connection(board, company, user, data)
    if binding:
        runtime['aiConnection'] = binding
    if mode == 'paperclip':
        config.update(RUNNER_DRAFTS[adapter])
        adapter = 'paperclip_runner'
    request = dict(**base, setupId=key, runner=mode, adapterType=adapter, adapterConfig=config,
                   defaultEnvironmentId=None, runtimeConfig=runtime)
    created = board.request('companies/' + company + '/agents', request)
    require(created['id'] == key and created['companyId'] == company and setup._draft(created), 'unconfirmed')
    row = setup._agent(board, company, user, key)
    require(setup._draft(row) and revision(created) == revision(row)
            and all(row[k] == v for k, v in base.items()) and row['adapterType'] == adapter
            and row['defaultEnvironmentId'] is None and all(row['adapterConfig'].get(k) == v for k, v in config.items())
            and row['runtimeConfig'].get('aiConnection') == binding
            and all(row['runtimeConfig']['heartbeat'].get(k) is False for k in ('enabled', 'wakeOnDemand')),
            'unconfirmed')
    return dict(state='saved')


def gallery(board, root):
    methods = []
    for app in board.request(root + '/tools/gallery')['apps']:
        for method in app.get('methods', []):
            if method.get('purpose') != 'ai' or method.get('transport') != 'runtime_auth':
                continue
            ai = method.get('ai', {})
            if ai.get('method') not in ('subscription', 'api_key'):
                continue
            slug = app['slug']
            require(re.fullmatch('[a-z0-9_-]+', slug) and re.fullmatch('[a-z0-9_-]+', method['key']), 'unsupported')
            methods.append(dict(slug=slug, name=label(app['name']), key=method['key'], provider=ai['provider'],
                method=ai['method'], draftAdapters=draft_bindings(ai) if slug == catalog_slug(ai) else [], scopes=[s for s in method['grantKinds'] if s in ('user', 'organization')],
                direct=ai['method'] == 'api_key' and slug == ai['provider'] and not ai.get('routing')))
    return methods


def accounts(board, company, user, agent=None):
    path = 'companies/' + company + '/ai-connections'
    view = board.request(path + ('?agentId=' + agent if agent else ''))
    require(view['currentUserId'] == user and all(c['companyId'] == company for c in view['connections']), 'denied')
    return view


def account_ref(item):
    return digest([pc.uuid(item['id']), pc.uuid(item['grantId']), item['name'], item['ownership'],
                   item['provider'], item['method'], item['status'], item.get('routing')])


def catalog_slug(item):
    # Paperclip's aiConnectionCatalogSlug, only used to join against
    # the live gallery. Never expose a routing URL or account metadata.
    route = item.get('routing')
    if not route:
        return {'github': 'github-copilot', 'google': 'antigravity'}.get(item['provider'], item['provider'])
    if route.get('kind') == 'gateway':
        return {'messages': 'messages-api', 'chat': 'chat-completions-api'}.get(route.get('protocol'), 'responses-api')
    return route.get('kind')


def account_summary(item, user, manage):
    own = item['ownership'] == 'personal' and item.get('ownerUserId') == user
    return dict(id=pc.uuid(item['id']), revision=account_ref(item), name=label(item['name']),
                provider=item['provider'], slug=catalog_slug(item), method=item['method'], scope=item['ownership'],
                status=item['status'], available=setup.selectable(item, user), default=item['isDefault'],
                draftAdapters=draft_bindings(item) if setup.active_account(item, user) else [],
                manage=item['status'] != 'revoked' and (own or (item['ownership'] == 'shared' and manage)), routed=bool(item.get('routing')))


def change_account(board, root, user, data):
    company = data['company']
    view = accounts(board, company, user)
    items = view['connections']
    if data['action'] == 'key-create':
        name = label(data['name'])
        require(data['scope'] in ('user', 'organization') and type(data['allAgents']) is bool)
        require(data['scope'] == 'user' or view['canManageConnections'], 'denied')
        methods = [m for m in gallery(board, root) if m['slug'] == data['slug'] and m['direct']
                   and data['scope'] in m['scopes']]
        require(len(methods) == 1, 'unsupported')
        require(not any(item['status'] != 'revoked' and item['name'].casefold() == name.casefold()
                        for item in items), 'conflict')
        key = data['apiKey']
        require(isinstance(key, str) and re.fullmatch('[!-~]{1,8192}', key))
        scope = 'personal' if data['scope'] == 'user' else 'shared'
        fields = dict(name=name, ownership=scope, provider=methods[0]['provider'], method='api_key',
                      allAgents=data['allAgents'], agentIds=[])
        result = board.request(root + '/ai-connections', dict(fields, apiKey=key))
        identifier = pc.uuid(result['connectionId'])
        require(identifier not in {i['id'] for i in items}, 'conflict')
    else:
        matches = [i for i in items if account_ref(i) == data['connection']]
        require(len(matches) == 1, 'stale')
        item = matches[0]
        require(account_summary(item, user, view['canManageConnections'])['manage'], 'denied')
        identifier = item['id']
        path = 'tool-connections/' + identifier
        if data['action'] == 'connection-remove':
            require(board.request(root + '/ai-connections/' + identifier + '/active-runs') == [], 'busy')
            require(board.request(path, method='DELETE')['id'] == identifier, 'unconfirmed')
            require(all(i['id'] != identifier or i['status'] == 'revoked' for i in accounts(board, company, user)['connections']), 'unconfirmed')
            return dict(state='confirmed')
        name = label(data['name'])
        board.request(path, {'name': name}, method='PATCH')
    result = accounts(board, company, user)['connections']
    require(any(i['id'] == identifier and i['name'] == name and (data['action'] != 'key-create' or
                (i['status'] == 'connected' and all(i[k] == fields[k] for k in ('ownership','provider','method'))))
                for i in result), 'unconfirmed')
    return dict(state='confirmed')


def enrolled(policy, company):
    return bool(policy and 'native_environment_id' in policy and caps.native_workspace_policy(policy)
                and pc.company_enrolled(policy, company))


def environment(board, company):
    policy, fence = admin.pilot_policy(), admission.read()
    require(enrolled(policy, company) and fence['mode'] == 'open', 'blocked')
    org, env = setup._context(board, company, policy)
    return policy, fence, org, env


def catalogue(board, company, native=None):
    query = '?companyId=' + company + ('&environmentId=' + native if native else '')
    inventory = board.request('adapters' + query)
    adapters = [label(a['type']) for a in inventory if a['loaded'] and not a['disabled']]
    runner = next((a for a in inventory if a['type'] == 'paperclip_runner' and a['source'] == 'builtin'
                   and a['loaded'] and not a['disabled']), None)
    if not runner:
        return dict(adapters=adapters, models=[], efforts=[], native=False)
    schema = board.request('adapters/paperclip_runner/config-schema')
    fields = {f['key']: f for f in schema['fields']}
    require('codex' in [o['value'] for o in fields['provider']['options']]
            and fields['lifecycleMode']['default'] == 'per_turn', 'unsupported')
    models = board.request('companies/' + company + '/adapters/paperclip_runner/models?provider=codex')
    models = [m['id'] for m in models if re.fullmatch('[A-Za-z0-9._-]{1,240}', m['id'])]
    efforts = [o['value'] for o in fields.get('modelReasoningEffort', {}).get('options', [])]
    codex = next((a for a in inventory if a['type'] == 'codex_local' and a['source'] == 'builtin'
                  and a['loaded'] and not a['disabled']), None)
    compatible = bool(native and codex and 'paperclip' in codex.get('supportedRunners', [])
                      and ('supportedAdapters' not in runner or 'codex_local' in runner['supportedAdapters']))
    return dict(adapters=adapters, models=models, efforts=efforts, native=compatible)


def roster(board, company):
    agents = board.request('companies/' + company + '/agents')
    require(all(a['companyId'] == company for a in agents), 'denied')
    require(len({pc.uuid(a['id']) for a in agents}) == len(agents), 'unsupported')
    return agents


def revision(row):
    # Detail has additional fields compared with the list.
    return digest([row.get(k) for k in ('id', 'companyId', 'name', 'role', 'reportsTo', 'title', 'updatedAt',
                   'lifecycleVersion', 'status', 'adapterType', 'adapterConfig', 'runtimeConfig',
                   'defaultEnvironmentId', 'budgetMonthlyCents')])


def is_codex(row, native):
    return bool(native and row.get('defaultEnvironmentId') == native and row['adapterType'] == 'paperclip_runner'
                and row['adapterConfig'].get('provider') == 'codex'
                and row['adapterConfig'].get('lifecycleMode', 'per_turn') == 'per_turn')


def agent_summary(row, user, envs, native, local_models=()):
    config = row['adapterConfig']
    binding = row['runtimeConfig'].get('aiConnection') or {}
    env = envs.get(row.get('defaultEnvironmentId'))
    state = row['lifecycleState']
    draft = setup._draft(row)
    held = None
    if draft and row['adapterType'] == 'paperclip_runner' and row['defaultEnvironmentId'] is None:
        held = next((name for name, profile in RUNNER_DRAFTS.items()
                     if all(config.get(k) == v for k, v in profile.items())), None)
    local = row['adapterType'] == 'process' and env and env['driver'] == 'local'
    qwen = local and process_command(config) == QWEN_CONFIG
    bound = process_binding(config) if local else None
    local_model = next((r['model'] for r in local_models if llama_launchers.model_key(r['model']) == bound), None)
    def display(value):
        return value if setup._text(value) else None

    name = row['name']
    readable = bool(setup._text(name))
    return dict(id=row['id'], revision=revision(row), name=name if readable else 'Nietypowa nazwa · ' + row['id'][:8],
                role=row['role'], title=row['title'], manager=row['reportsTo'], budget=row['budgetMonthlyCents'],
                adapter='Qwen Process' if qwen else 'llama.cpp Process' if bound else row['adapterType'], harness=held, provider=display(config.get('provider')),
                model='Qwen' if qwen else local_model if bound else display(config.get('model')), method=display(binding.get('method')),
                mode=display(binding.get('mode')),
                connection=binding.get('connectionId'), environment=env['name'] if env else None,
                codex=is_codex(row, native), status=row['status'], lifecycle=state,
                failed=bool(row.get('lifecycleError')), draft=draft, owner=readable and row.get('createdByUserId') == user)


def scope(board, company, user, groups, roles):
    root = 'companies/' + company
    out = dict(state='scope', company=company, roles=roles, connections=[], providers=[], agents=[],
               native=False, models=[], adapters=[], draftAdapters=[], efforts=[], issues=[], runs=[])
    if 'connections' in groups:
        try:
            view = accounts(board, company, user)
            out['connections'] = [account_summary(item, user, view['canManageConnections'])
                                  for item in view['connections']]
            out['providers'] = gallery(board, root)
        except ERRORS:
            out['issues'].append('connections')
    if 'agents' not in groups:
        return out
    policy = admin.pilot_policy()
    envs = {pc.uuid(e['id']): e for e in board.request(root + '/environments')}
    native = policy['native_environment_id'] if enrolled(policy, company) else None
    if native:
        env = envs.get(native, {})
        if not (env.get('status') == 'active' and env.get('driver') == 'plugin'
                and env.get('config') == setup._NATIVE and env.get('envVars') == {}):
            native = None
    # The dashboard can remove a launcher without changing a Paperclip agent.
    # Only the model identity is sent to Paperclip, never a Windows path.
    local_models = []
    try:
        if llama_launchers.CATALOG.exists():
            local_models = llama_launchers.inventory()['launchers']
    except (OSError, ValueError):
        pass
    out['localModels'] = [dict(id=item['id'], model=item['model'], name=item['name'])
                          for item in local_models if item['valid']]
    out['agents'] = [agent_summary(a, user, envs, native, local_models) for a in roster(board, company)]
    try:
        drafts = draft_inventory(board.request('adapters?companyId=' + company))
        out['draftAdapters'] = list(drafts)
        out['runnerDrafts'] = [key for key, mode in drafts.items() if mode == 'paperclip']
        out.update(catalogue(board, company, native))
    except ERRORS:
        out['issues'].append('models')
    try:
        runs = board.request(root + '/heartbeat-runs?limit=100&summary=true')
        out['runs'] = [dict(id=pc.uuid(r['id']), agent=pc.uuid(r['agentId']), started=r.get('startedAt'),
                            status=r['status'], workspaceError=r.get('errorCode') == 'workspace_validation_failed')
                       for r in runs if r['companyId'] == company]
    except ERRORS:
        out['issues'].append('runs')
    return out


def selection(board, company, user, env, data, agent=None):
    catalog = catalogue(board, company, env['id'])
    require(catalog['native'] and data['model'] in catalog['models'], 'unsupported')
    if data.get('effort'):
        require(data['effort'] in catalog['efforts'], 'unsupported')
    view = accounts(board, company, user, agent)
    matches = [item for item in view['connections'] if setup.selectable(item, user)
               and account_ref(item) == data['connection']]
    require(len(matches) == 1, 'connection')
    item = matches[0]
    require(sum(setup.selectable(other, user) and other['name'] == item['name'] and other['ownership'] == item['ownership']
                for other in view['connections']) == 1, 'connection')
    return setup.explicit_binding(item)


def check_saved_subscription(board, user, row):
    binding = row['runtimeConfig'].get('aiConnection')
    require(binding, 'connection')
    accounts_for_agent = list(setup._accounts(board, user, row))
    if binding == dict(mode='responsible_user', provider='openai', method='subscription'):
        setup._default(accounts_for_agent)
        return
    require(any(binding == setup.explicit_binding(item) for item in accounts_for_agent), 'connection')


def basics(data, agents, roles):
    manager = data['manager']
    require(data['role'] in roles and type(data['budget']) is int and 0 <= data['budget'] <= 2147483647)
    if manager is not None:
        require(manager != data['agent'] and any(a['id'] == pc.uuid(manager) and not setup._draft(a)
                and a['lifecycleState'] not in ('terminated', 'rejected', 'pending_approval', 'deleting')
                for a in agents), 'stale')
    return dict(name=label(data['name']), role=data['role'], title=label(data['title']) if data['title'] else None,
                reportsTo=manager, budgetMonthlyCents=data['budget'])


def check_gate(policy, fence):
    require(admin.pilot_policy() == policy, 'stale')
    admission.require_open(fence['revision'])


def unique_name(agents, name, exclude=None):
    # Paperclip suffixes collisions of normalizeAgentUrlKey on creation.
    def short(value):
        return re.sub('[^a-z0-9]+', '-', value.lower()).strip('-')
    candidate = short(name)
    for row in agents:
        if row['id'] == exclude or row['status'] == 'terminated':
            continue
        require(row['name'].strip().casefold() != name.casefold()
                and (not candidate or short(row['name']) != candidate), 'conflict')


def create_agent(board, company, user, roles, data):
    policy, fence, org, env = environment(board, company)
    key = pc.uuid(data['agent'])
    root = 'companies/' + company
    agents = roster(board, company)
    base = basics(data, agents, roles)
    require(not any(a['id'] == key for a in agents), 'conflict')
    unique_name(agents, base['name'])
    binding = selection(board, company, user, env, data)
    description(data['instructions'])
    adapter = dict(provider='codex', model=data['model'])
    if data['effort']:
        adapter['modelReasoningEffort'] = data['effort']
    # As in the pinned setup wizard, no timer starts on save. Only the
    # authorized lifecycle can install a connection and qualify the Runner.
    request = dict(**base, setupId=key, runner='paperclip', adapterType='paperclip_runner',
                   adapterConfig=adapter, defaultEnvironmentId=env['id'],
                   runtimeConfig=dict(heartbeat=dict(enabled=False, wakeOnDemand=True), aiConnection=binding))
    check_gate(policy, fence)
    try:
        created = board.request(root + '/agents', request)
        require(created['id'] == key and created['companyId'] == company, 'conflict')
    except Failure as exc:
        if exc.state in ('denied', 'conflict', 'stale', 'unsupported'):
            raise
        return dict(state='unconfirmed')
    # After the first write distinguish a saved setup from a refusal before
    # creation. An uncertain hire is reconciled by reads only.
    try:
        result = finish_created(board, user, data, policy, fence, org, env, created, request)
        if result['state'] != 'unconfirmed':
            return result
    except ERRORS:
        pass
    try:
        if setup._draft(setup._agent(board, company, user, key)):
            return dict(state='draft')
    except ERRORS:
        pass
    return dict(state='unconfirmed')


def finish_created(board, user, data, policy, fence, org, env, created, request):
    key, company = created['id'], org['id']
    binding = request['runtimeConfig']['aiConnection']
    row = setup._agent(board, company, user, key)
    require(setup._draft(created) and revision(created) == revision(row)
            and all(row[k] == request[k] for k in ('name', 'role', 'title', 'reportsTo', 'budgetMonthlyCents'))
            and all(row['adapterConfig'].get(k) == v for k, v in request['adapterConfig'].items())
            and row['runtimeConfig']['aiConnection'] == binding, 'conflict')
    body = setup._payload(board, row, env['id'])
    latest, active = setup._context(board, company, policy)
    require(active == env and latest['requireBoardApprovalForNewAgents'] == org['requireBoardApprovalForNewAgents']
            and latest['name'] == org['name'], 'stale')
    require(selection(board, company, user, active, data, key) == binding, 'connection')
    choices = setup._choices(board, user, latest, active, row, admin.mapping_revision(policy, fence))
    target = setup._target(row, binding)
    require(target in choices and choices[target][1] == binding, 'connection')
    setup.add_instructions(body, data['instructions'])
    return setup.submit_hire(board, user, row, policy, fence, body, target)


def check_approval_payload(row, payload):
    # activatePendingApproval applies the request payload. Reject any
    # replacement of the reviewed configuration, including hidden fields.
    fields = ('name', 'role', 'title', 'icon', 'appearance', 'reportsTo', 'capabilities',
              'adapterType', 'adapterConfig', 'runtimeConfig', 'budgetMonthlyCents')
    require(all(k in payload and payload[k] == row[k] for k in fields)
            and all(k not in payload or payload[k] == row[k] for k in ('permissions', 'defaultEnvironmentId'))
            and (payload.get('metadata') or {}) == (row.get('metadata') or {}), 'stale')


def approve(board, company, user, row, policy, fence):
    require(row['status'] == row['lifecycleState'] == 'pending_approval' and row.get('createdByUserId') == user,
            'stale')
    pending = board.request('companies/' + company + '/approvals?status=pending')
    matches = [a for a in pending if a['companyId'] == company and a['status'] == 'pending'
               and a['type'] == 'hire_agent' and a['payload'].get('agentId') == row['id']
               and a.get('requestedByUserId') == user and not a.get('requestedByAgentId')]
    require(len(matches) == 1, 'approval_missing')
    key = pc.uuid(matches[0]['id'])
    check_approval_payload(row, matches[0]['payload'])
    require(revision(setup._agent(board, company, user, row['id'])) == revision(row), 'stale')
    check_gate(policy, fence)
    board.request('approvals/' + key + '/approve', {})


def agent_action(board, company, user, roles, data):
    key, action = pc.uuid(data['agent']), data['action']
    path = 'agents/' + key
    row = setup._agent(board, company, user, key)
    require(revision(row) == data['revision'], 'stale')
    if action == 'agent-delete':
        require(row['status'] in ('paused', 'terminated') and row['lifecycleState'] == row['status']
                and not row.get('lifecycleError'), 'blocked')
        require(board.request(path, method='DELETE')['ok'] is True, 'unconfirmed')
        require(all(a['id'] != key for a in roster(board, company)), 'unconfirmed')
        return dict(state='confirmed')
    if action == 'pause':
        require(row['lifecycleState'] == 'ready', 'stale')
        board.request(path + '/pause', {})
    else:
        if row['adapterType'] == 'process':
            require(action in ('resume', 'approve') and _qwen_channel(), 'unsupported')
            policy, fence = admin.pilot_policy(), admission.read()
            require(fence['mode'] == 'open', 'blocked')
            local = [e['id'] for e in board.request('companies/' + company + '/environments')
                     if e['status'] == 'active' and e['driver'] == 'local']
            config = row['adapterConfig']
            require(len(local) == 1 and (process_command(config) == QWEN_CONFIG or process_binding(config)), 'unsupported')
            _qwen_agent(row, company, local[0], config)
        else:
            policy, fence, _, env = environment(board, company)
            require(is_codex(row, env['id']) and not setup._draft(row), 'unsupported')
            if action in ('approve', 'resume', 'retry'):
                check_saved_subscription(board, user, row)
        if action == 'agent-edit':
            agents = roster(board, company)
            body = basics(data, agents, roles)
            unique_name(agents, body['name'], key)
            require(row['lifecycleState'] in ('ready', 'paused'), 'blocked')
            config = board.request(path + '/configuration')
            stamp = config['configurationRevision']
            require(pc.SCOPE.fullmatch(stamp) and all(config[k] == row[k] for k in (
                'id', 'companyId', 'updatedAt', 'adapterConfig', 'runtimeConfig', *body)), 'stale')
        elif action == 'runtime':
            require(row['lifecycleState'] in ('ready', 'paused'), 'blocked')
            expected = dict(model=row['adapterConfig'].get('model'), aiConnection=row['runtimeConfig'].get('aiConnection'))
            settings = dict(harness='codex_local', model=data['model'], expected=expected)
            if data['connection'] is None:
                binding = expected['aiConnection']
                require(binding and binding.get('mode') == 'responsible_user', 'connection')
                check_saved_subscription(board, user, row)
                catalog = catalogue(board, company, env['id'])
                require(catalog['native'] and data['model'] in catalog['models'], 'unsupported')
            else:
                binding = selection(board, company, user, env, data, key)
                settings['aiConnection'] = binding
            body = dict(runtimeSettings=settings)
        check_gate(policy, fence)
        if action == 'agent-edit':
            board.request(path, dict(body, expectedConfigurationRevision=stamp), method='PATCH')
        elif action == 'runtime':
            board.request(path, body, method='PATCH')
        elif action == 'approve':
            approve(board, company, user, row, policy, fence)
        elif action == 'resume':
            require(row['lifecycleState'] == 'paused' and not row.get('lifecycleError'), 'blocked')
            board.request(path + '/resume', {})
        elif action == 'retry':
            require(row.get('lifecycleError') and row['lifecycleState'] in ('preparing', 'verifying'), 'blocked')
            board.request(path + '/lifecycle/retry', {})
        else:
            raise Failure('unsupported')
    result = setup._agent(board, company, user, key)
    if action == 'agent-edit':
        require(all(result[k] == v for k, v in body.items()), 'unconfirmed')
    elif action == 'runtime':
        require(result['adapterConfig']['model'] == data['model']
                and result['runtimeConfig'].get('aiConnection') == binding, 'unconfirmed')
    elif action == 'pause':
        require(result['lifecycleState'] in ('paused', 'pausing'), 'unconfirmed')
    else:
        expected_states = {'ready', 'preparing', 'verifying'}
        if action == 'resume':
            expected_states.add('resuming')
        require(result['lifecycleVersion'] != row['lifecycleVersion']
                and result['lifecycleState'] in expected_states, 'unconfirmed')
    if result.get('lifecycleError'):
        return dict(state='failed')
    return dict(state=result['lifecycleState'] if result['lifecycleState'] in ('preparing', 'verifying', 'pausing', 'resuming')
                else 'confirmed')


_BASE = 'company companyRevision'
_PERSON = 'agent name role title manager budget'
_AGENT = _BASE + ' agent revision'
COMMANDS = {
    'overview': '', 'scope': 'company', 'models': 'company adapter', 'company-create': 'name description',
    'agent-draft': _BASE + ' ' + _PERSON + ' adapter connection model',
    'company-edit': _BASE + ' name description', 'archive': _BASE,
    'key-create': _BASE + ' slug name scope allAgents apiKey',
    'connection-edit': _BASE + ' connection name', 'connection-remove': _BASE + ' connection',
    'llama': _BASE + ' launcher name', 'qwen': _BASE, 'agent-create': _BASE + ' ' + _PERSON + ' connection model effort instructions',
    'agent-edit': _BASE + ' ' + _PERSON + ' revision', 'runtime': _AGENT + ' connection model',
    **{action: _AGENT for action in ('pause', 'resume', 'retry', 'approve', 'agent-delete')},
}


def execute(data, action):
    board = Board()
    version, groups, roles = contract(board, refresh=action not in ('overview', 'scope', 'models'))
    if action == 'overview':
        return overview(board, version, groups)
    require('companies' in groups, 'incompatible')
    company = pc.uuid(data['company']) if 'company' in data else None
    user = owner(board, company)
    if action == 'models':
        require('agents' in groups, 'incompatible')
        return dict(state='models', company=company, adapter=data['adapter'],
                    models=draft_models(board, company, data['adapter']))
    if action == 'company-create':
        return change_company(board, data)
    if action == 'scope':
        return scope(board, company, user, groups, roles)
    require(board.companies(active_only=True).get(company, {}).get('revision') == data['companyRevision'], 'stale')
    if action == 'archive':
        with company_change():
            return change_company(board, data)
    if action == 'company-edit':
        return change_company(board, data)
    if action in ('key-create', 'connection-edit', 'connection-remove'):
        require('connections' in groups, 'incompatible')
        return change_account(board, 'companies/' + company, user, data)
    require('agents' in groups, 'incompatible')
    if action == 'agent-draft':
        require(data['connection'] is None or 'connections' in groups, 'incompatible')
        return create_held_draft(board, company, user, roles, data)
    if action == 'llama':
        try:
            profile = llama_launchers.resolve(data['launcher'])
            profile['name'] = llama_launchers.display_name(data['name'])
        except (OSError, ValueError):
            return dict(state='stale')
        return add_qwen(dict(company=company, company_revision=data['companyRevision']), profile=profile)
    if action == 'qwen':
        return add_qwen(dict(company=company, company_revision=data['companyRevision']))
    if action in ('agent-create', 'runtime', 'approve', 'resume', 'retry'):
        require('connections' in groups, 'incompatible')
    if action == 'agent-create':
        return create_agent(board, company, user, roles, data)
    return agent_action(board, company, user, roles, data)


def panel(data):
    writing = False
    try:
        admin.require_admin_mode()
        action = data.get('action')
        require(action in COMMANDS and set(data) == {'action', *COMMANDS[action].split()})
        writing = action not in ('overview', 'scope', 'models')
        if writing:
            require(setup._FINISH.acquire(blocking=False), 'busy')
        try:
            with sessions.update_read_lock() if writing else nullcontext():
                result = execute(data, action)
                require(len(json.dumps(result)) < 130000, 'unsupported')
                return result
        finally:
            if writing:
                setup._FINISH.release()
    except Failure as exc:
        return dict(state={'not-sent': 'offline', 'api': 'unconfirmed'}.get(exc.state, exc.state))
    except (OSError, ConnectionError):
        return dict(state='unconfirmed' if writing else 'offline')
    except ERRORS:
        return dict(state='unconfirmed')
