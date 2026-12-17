"""One owner-approved Paperclip board connection, projects and explicit Qwen hire."""
import grp
import http.client
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path

import panel_domains as panels
import paperclip_admin as admin
import paperclip_maintenance as admission
import paperclip_pc01 as pc
import paperclip_project_cap as caps
import project_executor_sessions as sessions
from project_isolation_preflight import REGISTRY, SLUG, protected_parents, read_control_json
from project_pilot import registered

BOARD = Path('/etc/devstack/paperclip-board.json')
PENDING = Path('/run/devstack/paperclip-board.pending')
ERRORS = sessions.ERRORS + (http.client.HTTPException, TypeError, AttributeError)
RESTART_RECHECK_SECONDS = 15
QWEN_HIRE_LOCK = threading.Lock()
_COMPANY_CHANGE = threading.Lock()
QWEN_CONFIG = {'command': pc.COMMAND, 'args': [*pc.ARGS, 'qwen'], 'timeoutSec': 960, 'graceSec': 10}


class Failure(ValueError):
    def __init__(self, state):
        self.state = state
        super().__init__('Nie potwierdzono operacji Paperclip.')


def require(condition, state='invalid'):
    if not condition:
        raise Failure(state)


@contextmanager
def company_change():
    # Keep an archive and any new local enrollment or project mapping
    # mutually exclusive. Never queue the daemon's Stop loop behind HTTP.
    require(_COMPANY_CHANGE.acquire(blocking=False), 'busy')
    try:
        yield
    finally:
        _COMPANY_CHANGE.release()


def digest(value):
    return sha256(sessions.encoded(value)).hexdigest()


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def private(path):
    protected_parents(path)
    with os.fdopen(sessions.private_file(path, 4096), 'rb') as stream:
        return pc.json_object(stream.read(4097))


class Board:
    """Only the enrolled canonical ingress. No redirects, proxies, DNS or caller URLs."""
    def __init__(self):
        self.route = panels.observe_paperclip()
        require(self.route, 'offline')
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.sslsocket_class = pc.AdmissionSocket
        self.context.load_verify_locations(cafile=panels.CA)
        self.token = None

    def request(self, path, body=None, *, run_id=None, patch_issue=False, method=None):
        # Only the panel client supplies an explicit verb. No path or verb
        # comes from a browser. Preserve the separate issue mutation proof.
        if method is not None:
            resource = r'(?:companies|agents|tool-connections)/[a-f0-9-]{36}'
            require(not patch_issue and run_id is None and re.fullmatch(resource, path)
                    and ((method == 'PATCH' and type(body) is dict)
                         or (method == 'DELETE' and body is None and not path.startswith('companies/'))))
        large = path == 'openapi.json' or path.endswith(('/tools/gallery', '/agents', '/heartbeat-runs?limit=100&summary=true'))
        limit = 8 * 1024 * 1024 if large else pc.MAX_API_BODY
        # Paperclip can spend up to 20s on a built-in adapter's model discovery.
        timeout = 23 if path.endswith('/models') else 10 if large or path.endswith('/ai-connections') else 3
        deadline = time.monotonic() + timeout
        if patch_issue:
            require(run_id is not None and body is not None and path.startswith('issues/')
                    and pc.UUID.fullmatch(path[7:]))
        headers = {'Accept': 'application/json', 'Origin': 'https://paperclip.local'}
        if run_id is not None:
            headers['X-Paperclip-Run-Id'] = pc.uuid(run_id)
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body).encode()
        with closing(http.client.HTTPSConnection(panels.PAPERCLIP_NAME, panels.HTTPS_PORT,
                                                 context=self.context, timeout=3)) as connection:
            try:
                with socket.create_connection(('127.0.0.1', panels.HTTPS_PORT), timeout=3) as sock:
                    sock.settimeout(pc.admission_time_left(deadline))
                    connection.sock = self.context.wrap_socket(sock, server_hostname=panels.PAPERCLIP_NAME)
            except (OSError, pc.Refused):
                if path.endswith('/agent-hires'):
                    # A TLS connection failure precedes any HTTP request.
                    raise Failure('not-sent') from None
                raise
            connection.sock.deadline = deadline
            method = method or ('PATCH' if patch_issue else ('GET' if body is None else 'POST'))
            connection.request(method, '/api/' + path, body, headers)
            with connection.getresponse() as reply:
                require(reply.headers.get_all('X-DevStack-Paperclip-Route') == [self.route.witness], 'offline')
                require(reply.status not in (401, 403), 'denied')
                if path.endswith('/agent-hires'):
                    require(reply.status not in (400, 422), 'unsupported')
                    require(reply.status != 409, 'conflict')
                require(reply.status not in (404, 409, 410), 'stale')
                require(reply.status in (200, 201) and reply.headers.get_content_type() == 'application/json', 'api')
                raw = reply.read(limit + 1)
                require(len(raw) <= limit, 'api')
                return json.loads(raw, object_pairs_hook=unique)

    def authorize(self, path=BOARD, *, owner_of=None):
        try:
            auth = private(path)
        except FileNotFoundError:
            raise Failure('connect') from None
        owner = private(admin.RECOVERY_ENROLLMENT)['owner_user_id']
        require(auth['owner'] == owner and re.fullmatch(r'[!-~]{16,2048}', auth['token']), 'denied')
        self.token = auth['token']
        me = self.request('cli-auth/me')
        require(me['userId'] == owner, 'denied')
        self.identity = me
        if owner_of is not None:
            require(me['isInstanceAdmin'] is True and owner_of in me['companyIds'] and any(
                row['companyId'] == owner_of and row['membershipRole'] == 'owner' and row['status'] == 'active'
                for row in me['memberships']), 'denied')
        return auth

    def companies(self, *, active_only=False):
        rows = self.request('companies?scope=accessible')
        if active_only:
            require(isinstance(rows, list), 'api')
            rows = [row for row in rows if row['status'] == 'active']
        return directory(rows, company=True)

    def projects(self, company):
        return directory(self.request('companies/' + pc.uuid(company) + '/projects'), parent=company)

    def create(self, company, name, key):
        row = self.request('companies/' + pc.uuid(company) + '/projects',
                           {'name': name, 'idempotencyKey': 'devstack-' + key})
        require(row['companyId'] == company and row['name'] == name, 'stale')
        return pc.uuid(row['id'])


def directory(rows, *, company=False, parent=None):
    require(isinstance(rows, list) and len(rows) <= 1000, 'api')
    found = {}
    for row in rows:
        key = pc.uuid(row['id'])
        require(key not in found and (company or row['companyId'] == parent), 'api')
        if row.get('archivedAt') or row.get('status') in ('archived', 'deleted'):
            continue
        name = row['name']
        require(isinstance(name, str) and 0 < len(name.strip()) <= 255, 'api')
        item = {'id': key, 'name': name}
        if company:
            require(re.fullmatch(r'[a-zA-Z0-9_-]{1,48}', row['issuePrefix']), 'api')
            item['prefix'] = row['issuePrefix']
        item['revision'] = digest([item, row.get('updatedAt'), parent])
        found[key] = item
    return found


def connect(data):
    """The CLI approval link contains a one-use challenge, never the board key."""
    require(data in ({'action': 'connect'}, {'action': 'confirm'}))
    board = Board()
    if data['action'] == 'connect':
        owner = private(admin.RECOVERY_ENROLLMENT)['owner_user_id']
        result = board.request('cli-auth/challenges', {'command': 'DevStack project catalogue',
                               'clientName': 'DevStack', 'requestedAccess': 'board'})
        path = result['approvalPath']
        require(re.fullmatch(r'/cli-auth/[a-zA-Z0-9_-]+\?token=[a-zA-Z0-9_%-]+', path))
        protected_parents(PENDING)
        sessions.replace_private(PENDING, sessions.encoded({'owner': owner, 'token': result['boardApiToken']}))
        return {'state': 'approval', 'path': path}
    auth = board.authorize(PENDING)
    board.companies()
    protected_parents(BOARD)
    sessions.replace_private(BOARD, sessions.encoded(auth))
    PENDING.unlink()
    return {'state': 'confirmed'}


def _qwen_channel():
    # Inspect the optional Process socket without connecting to it or starting a model.
    try:
        policy = admin.pilot_policy()
        info = os.stat(pc.SOCKET, follow_symlinks=False)
        return (policy and 'native_environment_id' in policy and caps.native_workspace_policy(policy)
                and stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o660 and info.st_uid == 0
                and info.st_gid == grp.getgrnam('paperclip-sdk-check').gr_gid)
    except ERRORS:
        return False


def process_config(key):
    require(isinstance(key, str) and pc.SCOPE.fullmatch(key), 'unsupported')
    return dict(QWEN_CONFIG, args=[*QWEN_CONFIG['args'], key])


def process_command(config):
    # Managed instructions are provided through the Paperclip API. Paths
    # never participate in the command, arguments, or access policy.
    if config.get('instructionsBundleMode') != 'managed':
        return config
    metadata = {'instructionsBundleMode', 'instructionsFilePath', 'instructionsRootPath', 'instructionsEntryFile'}
    return {key: value for key, value in config.items() if key not in metadata}


def process_binding(config):
    config = process_command(config)
    args = config.get('args', [])
    if isinstance(args, list) and args[:-1] == QWEN_CONFIG['args'] and isinstance(args[-1], str):
        if pc.SCOPE.fullmatch(args[-1]) and config == process_config(args[-1]):
            return args[-1]
    return None


def _qwen_agent(agent, company, local, expected=QWEN_CONFIG):
    key = pc.uuid(agent['id'])
    require(agent['companyId'] == company, 'unconfirmed')
    config, runtime = agent['adapterConfig'], agent['runtimeConfig']
    heartbeat = runtime.get('heartbeat', {})
    require(agent['adapterType'] == 'process' and agent['defaultEnvironmentId'] == local
            and all(config.get(k) == v for k, v in expected.items())
            and not any(config.get(k) for k in ('cwd', 'env', 'shell'))
            and not runtime.get('aiConnection') and heartbeat.get('enabled') is False
            and heartbeat.get('wakeOnDemand') is True and 'setup' not in agent.get('lifecycleHolds', []),
            'conflict')
    return key


def _qwen_approval(approval, company, agent_id):
    require(approval['companyId'] == company and approval['type'] == 'hire_agent'
            and approval['status'] == 'pending' and approval['payload']['agentId'] == agent_id,
            'unconfirmed')
    pc.uuid(approval['id'])
    return 'approval'


def _qwen_existing(board, root, company, local, expected=QWEN_CONFIG, target='Qwen'):
    agents = board.request(root + '/agents')
    require(isinstance(agents, list), 'unconfirmed')
    def normalized(value):
        return re.sub('[^a-z0-9]+', '-', value.lower()).strip('-')

    match = None
    for row in agents:
        require(row['companyId'] == company, 'unconfirmed')
        # Paperclip normalizes names for URLs and silently suffixes collisions.
        # Also recognize a renamed Process agent by its fixed wrapper.
        if normalized(row['name']) == normalized(target) or (row['adapterType'] == 'process'
                                                            and row['adapterConfig'].get('args') == expected['args']):
            require(match is None, 'conflict')
            match = row
    if match is None:
        return None
    key = _qwen_agent(match, company, local, expected)
    if match['status'] == 'pending_approval':
        approvals = board.request(root + '/approvals?status=pending')
        linked = [a for a in approvals if a['type'] == 'hire_agent' and a['payload'].get('agentId') == key]
        require(len(linked) == 1, 'unconfirmed')
        return _qwen_approval(linked[0], company, key)
    require(match['status'] in ('active', 'paused', 'idle', 'running', 'error'), 'conflict')
    return 'existing'


def _hire_qwen(company, revision, *, profile=None):
    config, target, scope = QWEN_CONFIG, 'Qwen', company
    if profile:
        import llama_launchers
        key = llama_launchers.model_key(profile['model'])
        config, target, scope = process_config(key), profile['name'], [company, key]
    board = Board()
    board.authorize(owner_of=company)
    root = 'companies/' + company
    require(board.companies(active_only=True).get(company, {}).get('revision') == revision, 'stale')
    environments = board.request(root + '/environments')
    active = [pc.uuid(row['id']) for row in environments
              if row['driver'] == 'local' and row['status'] == 'active']
    require(len(active) == 1, 'unsupported')
    local = active[0]
    # The Board API has no idempotency key for direct hires. Keep only a
    # zero-byte, company-scoped witness across lost replies and daemon restarts.
    # No timers or startup jobs retry a hire. A later click can only observe it.
    pending = REGISTRY.with_name('paperclip-qwen-' + digest(scope) + '.pending')
    protected_parents(pending)
    prior = _qwen_existing(board, root, company, local, config, target)
    if prior:
        pending.unlink(missing_ok=True)
        return prior
    require(_qwen_channel(), 'unsupported')
    try:
        fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return 'unconfirmed'
    os.close(fd)
    sessions.sync_directory(pending.parent)
    try:
        result = board.request(root + '/agent-hires', {
            'name': target, 'role': 'general', 'adapterType': 'process', 'runner': 'legacy',
            'defaultEnvironmentId': local, 'adapterConfig': config,
            'runtimeConfig': {'heartbeat': {'enabled': False, 'wakeOnDemand': True}},
        })
    except Failure as exc:
        if exc.state in ('not-sent', 'denied', 'stale', 'unsupported', 'conflict'):
            pending.unlink()
            raise
        return 'unconfirmed'
    except ERRORS:
        return 'unconfirmed'
    agent, approval = result['agent'], result['approval']
    key = _qwen_agent(agent, company, local, config)
    require(agent['name'] == target and agent['role'] == 'general', 'conflict')
    if agent['status'] == 'pending_approval':
        outcome = _qwen_approval(approval, company, key)
    else:
        # Paperclip persists the hire before it prepares the environment.
        # This confirms creation only. Readiness is still owned by Paperclip.
        preparing = (agent['status'] == 'paused' and agent.get('lifecycleState') == 'preparing'
                     and agent.get('lifecycleHolds') == [])
        require((agent['status'] == 'idle' or preparing) and approval is None, 'unconfirmed')
        outcome = 'added'
    pending.unlink()
    return outcome


def add_qwen(data, *, profile=None):
    """Only this owner action can request a hire. Project access is independent."""
    if (not isinstance(data, dict) or set(data) != {'company', 'company_revision'}
            or not isinstance(data['company_revision'], str) or not pc.SCOPE.fullmatch(data['company_revision'])):
        return {'state': 'stale'}
    try:
        company = pc.uuid(data['company'])
    except pc.Refused:
        return {'state': 'stale'}
    try:
        admin.require_admin_mode()
    except ERRORS:
        return {'state': 'unsupported'}
    if not QWEN_HIRE_LOCK.acquire(blocking=False):
        return {'state': 'unconfirmed'}
    try:
        return {'state': _hire_qwen(company, data['company_revision'], profile=profile)}
    except Failure as exc:
        state = {'denied': 'unsupported', 'connect': 'offline', 'not-sent': 'offline'}.get(exc.state, exc.state)
        return {'state': state if state in ('offline', 'stale', 'unsupported', 'conflict') else 'unconfirmed'}
    except (OSError, http.client.HTTPException):
        return {'state': 'offline'}
    except ERRORS:
        return {'state': 'unconfirmed'}
    finally:
        QWEN_HIRE_LOCK.release()


def _organization_directory(policy, fence, *, attach=None):
    """Only explicit enrollment grants projectless use independently of a mapping."""
    manual = set(policy.get('native_companies', []))
    mapped = {pc.project_company(policy, key) for key in policy['projects']}
    local = manual | mapped
    if policy['company_id']:
        local.add(policy['company_id'])
    def render(companies, active, local_only):
        for key in sorted(local - companies.keys()):
            companies[key] = {'id': key, 'name': 'Organizacja niedostępna', 'prefix': 'ID-' + digest(key)[:12],
                              'revision': digest(['unavailable', key])}
        prefixes = set()
        for key, row in companies.items():
            prefix = row['prefix'].upper()
            require(prefix not in prefixes and re.fullmatch(r'[^\x00-\x1f\x7f]{1,255}', row['name']), 'api')
            prefixes.add(prefix)
            source = ('default' if key == policy['company_id'] else 'manual' if key in manual
                      else 'project' if key in mapped else 'none')
            row.update(source=source, active=key in active, mapped=key in mapped)
            row['revision'] = digest(row)
        view = {'state': 'ready', 'revision': admin.mapping_revision(policy, fence),
                'companies': list(companies.values()), 'localOnly': local_only}
        # Match the PHP catalogue and RPC line limits before returning a
        # choice. A malformed remote row must not prevent local withdrawal.
        require(len(companies) <= 1000 and len(json.dumps({'ok': True, 'result': view})) < 131071, 'api')
        return view

    try:
        board = Board()
        board.authorize(owner_of=attach)
        rows = board.request('companies?scope=accessible')
        companies = directory(rows, company=True)
        active = {row['id'] for row in rows if row['status'] == 'active'}
        if attach:
            require(attach in active and attach in companies, 'stale')
            environments = board.request('companies/' + attach + '/environments')
            require([row['driver'] for row in environments
                     if row['id'] == policy['native_environment_id'] and row['status'] == 'active']
                    == ['plugin'], 'blocked')
        return render(companies, active, False)
    except ERRORS:
        # A local withdrawal never requires a live Board connection.
        if attach or not local:
            raise
        return render({}, set(), True)


def _change_organization(data, policy, fence):
    require(set(data) == {'action', 'company', 'company_revision', 'revision'}
            and data['action'] in ('attach', 'detach'), 'stale')
    company = pc.uuid(data['company'])
    attach = data['action'] == 'attach'
    require(data['revision'] == admin.mapping_revision(policy, fence), 'stale')
    require(fence['mode'] in ('open', 'off') and (not attach or fence['mode'] == 'open'), 'blocked')
    # Finish Board I/O before taking the shared execution registry lock.
    view = _organization_directory(policy, fence, attach=company if attach else None)
    row = next((item for item in view['companies'] if item['id'] == company), None)
    require(row and row['revision'] == data['company_revision'], 'stale')
    require(not row['mapped'], 'mapped')
    require(row['source'] == ('none' if attach else 'manual'), 'blocked')
    raw = {k: v for k, v in policy.items() if k != 'config_stamp'}
    manual = set(policy.get('native_companies', []))
    if attach:
        manual.add(company)
    else:
        manual.remove(company)
    if manual:
        raw['native_companies'] = sorted(manual)
    else:
        raw.pop('native_companies')
    # A legacy project uses the pre-edit stamp as its binding revision.
    if policy['projects'] and 'project_revisions' not in policy:
        raw['project_revisions'] = dict.fromkeys(policy['projects'], list(policy['config_stamp']))
    with sessions.update_read_lock(), admission.operation_lock(time.monotonic() + 4):
        require(admin.pilot_policy() == policy and admission.read() == fence, 'stale')
        if attach:
            admission.require_open(fence['revision'])
        journal = sessions.Journal(recover=False)
        require(not admission.inventory(journal) and admin.owner_settled(), 'busy')
        return {'state': admin.save_native_policy(policy, fence, raw, journal)}


def organizations(data):
    """No company mutation, agent hire, project right or login is part of this action."""
    try:
        admin.require_admin_mode()
        policy, fence = admin.pilot_policy(), admission.read()
        require(policy and 'native_environment_id' in policy and caps.native_workspace_policy(policy), 'blocked')
        if data == {}:
            return _organization_directory(policy, fence)
        require(isinstance(data, dict), 'stale')
        if data.get('action') == 'attach':
            with company_change():
                return _change_organization(data, policy, fence)
        return _change_organization(data, policy, fence)
    except Failure as exc:
        return {'state': exc.state if exc.state in (
            'offline', 'denied', 'blocked', 'connect', 'busy', 'mapped', 'stale') else 'unconfirmed'}
    except (OSError, http.client.HTTPException):
        return {'state': 'unconfirmed' if data else 'offline'}
    except ERRORS:
        return {'state': 'unconfirmed'}


def current(project=None, *, retry_missing_policy=False):
    policy, fence = admin.pilot_policy(), admission.read()
    if retry_missing_policy and policy is None:
        # A missing file during startup does not prove that native access was disabled.
        raise Failure('offline')
    require(policy and 'native_environment_id' in policy and caps.native_workspace_policy(policy), 'disabled')
    remote = next((key for key, local in policy['projects'].items() if local == project), None)
    cap, intent = caps.records(project) if project else (None, None)
    binding = caps.project_binding(project, policy) if remote else None
    view = caps.snapshot(project, cap, intent, binding) if remote else None
    if view and intent and intent['after']['binding'] == binding and intent['after']['profile'] != 'none':
        view['recovery'] = {key: intent['after'][key] for key in ('profile', 'services')}
    revision = digest([project, admin.mapping_revision(policy, fence), cap, intent])
    return policy, fence, remote, view, revision


def availability(policy, spec, account):
    browser = caps.browser_runtime_available(policy)
    return [service for service in caps.NATIVE_ORDER
            if admin.service_supported(caps, service, policy, spec, account, browser) is True]


def catalogue(data):
    require(set(data) <= {'slug', 'company'})
    project = None
    spec, account = {'isolated_database': True}, None
    eligible = True
    if 'slug' in data:
        slug = data['slug']
        require(SLUG.fullmatch(slug))
        record = read_control_json(REGISTRY)[slug]
        project = sessions.identifier(record['project_id'])
        eligible = admin.mapping_eligible(record, project, slug)
        if eligible:
            try:
                spec, actual, account = registered(None, project_id=project)
                eligible = actual == project and spec['isolated']
            except ERRORS:
                # A failed preflight prevents granting, never withdrawal.
                eligible = False
    policy, fence, remote, cap, revision = current(project)
    company = pc.project_company(policy, remote) if remote else None
    view = {'project_id': project, 'revision': revision, 'eligible': eligible, 'gate': fence['mode'],
            'company': company, 'remote': remote, 'cap': None, 'grant': 'unknown', 'state': 'offline',
            'supported': []}
    if eligible:
        try:
            view['supported'] = availability(policy, spec, account)
        except ERRORS:
            view['eligible'] = False
    if cap:
        view['cap'] = {'profile': cap['profile'], 'services': cap.get('services', []), 'draining': cap['draining']}
        if 'recovery' in cap:
            view['recovery'] = cap['recovery']
        if not cap['draining'] and fence['mode'] == 'open':
            try:
                with sessions.registry_lock(blocking=False):
                    require(current(project)[-1] == revision, 'stale')
                    view['grant'] = admin.native_grant_status(project, cap['profile'], cap['binding'],
                                                             *admin.pilot_records(), cap.get('services', [])) or 'unknown'
            except ERRORS:
                # Mutations still check the exact revision under the controller lock.
                pass
    try:
        board = Board()
        board.authorize()
        companies = board.companies()
        selected = pc.uuid(data['company']) if data.get('company') else company
        view['companies'] = list(companies.values())
        if selected:
            require(selected in companies, 'missing')
            projects = board.projects(selected)
            view['projects'] = list(projects.values())
            view['selected'] = selected
            if selected == company and remote and 'company' not in data:
                require(remote in projects, 'missing')
        view['state'] = 'ready'
    except Failure as exc:
        view['state'] = exc.state
    except ERRORS:
        pass
    return view


def validate(choice):
    require(isinstance(choice, dict) and set(choice) == {
        'company', 'company_revision', 'remote', 'remote_revision', 'profile', 'services', 'revision'})
    pc.uuid(choice['company'])
    if choice['remote'] is not None:
        pc.uuid(choice['remote'])
        require(pc.SCOPE.fullmatch(choice['remote_revision']))
    else:
        require(choice['remote_revision'] is None)
    require(pc.SCOPE.fullmatch(choice['revision']) and pc.SCOPE.fullmatch(choice['company_revision']))
    caps.validated_services(choice['profile'], choice['services'])
    require(choice['profile'] in sessions.AGENT_PROFILES and choice['services'] in caps.NATIVE_SELECTIONS)


def verified_remote(choice, project, name):
    board = Board()
    board.authorize()
    company, remote = choice['company'], choice['remote']
    require(board.companies().get(company, {}).get('revision') == choice['company_revision'], 'stale')
    if remote is None:
        # The same immutable registration and owner replay Paperclip's own receipt.
        remote = board.create(company, name, digest([company, project]))
    row = board.projects(company).get(remote)
    require(row and (row['revision'] == choice['remote_revision'] if choice['remote'] else row['name'] == name), 'stale')
    return remote


def restart_targets(pending=None, rejected=None):
    """Merge newly settled grants under registry_lock while the recovery worker is idle."""
    if pending is None:
        pending = {}
    try:
        policy = admin.pilot_policy()
    except ERRORS:
        # Optional integration failures must never delay local site recovery.
        return pending
    if not policy or 'native_environment_id' not in policy or not caps.native_workspace_policy(policy):
        return pending
    for project in policy['projects'].values():
        try:
            receipt = caps.restart_record(project)
            if receipt and receipt['phase'] == 'settling':
                receipt = caps.confirm_restart(project, receipt)
        except ERRORS:
            # Invalid evidence for one registration does not authorize or block its peers.
            continue
        if not receipt or receipt['phase'] != 'settled':
            pending.pop(project, None)
            continue
        expected = receipt['digest']
        if rejected is not None and rejected.get(project) == expected:
            continue
        if project not in pending or pending[project][0] != expected:
            pending[project] = (expected, 0)
    return pending


def verify_restart_target(project, expected):
    """Read the real catalogue outside controller locks. Never create or re-map a project."""
    admin.require_admin_mode()
    policy, fence, remote, cap, _ = current(project, retry_missing_policy=True)
    receipt = caps.restart_record(project)
    require(receipt and receipt['phase'] == 'settled' and receipt['digest'] == expected, 'stale')
    require(remote and cap['profile'] in sessions.AGENT_PROFILES and not cap['draining'], 'stale')
    admission.require_open(fence['revision'])
    company = pc.project_company(policy, remote)
    board = Board()
    board.authorize()
    require(company in board.companies() and remote in board.projects(company), 'missing')
    return cap, fence['revision'], receipt


def restore_one(pending, rejected=None):
    """One bounded, fair recovery check. No task, model or queue operations."""
    try:
        admission.require_open()
    except ERRORS:
        return
    now = time.monotonic()
    for project, (expected, due) in tuple(pending.items()):
        if due > now:
            continue
        # Rotate on delays so an unavailable optional service cannot starve another project.
        del pending[project]
        pending[project] = (expected, now + RESTART_RECHECK_SECONDS)
        try:
            receipt = caps.restart_record(project)
            if not receipt or receipt['phase'] != 'settled' or receipt['digest'] != expected:
                del pending[project]
                continue
            result = sessions.run(['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                                   'restore-paperclip-project-grant', project, expected], timeout=40)
            if result.returncode == sessions.PAPERCLIP_CAP_STALE_EXIT and rejected is not None:
                # Do not keep resubmitting this exact decision on every discovery pass.
                rejected[project] = expected
            if result.returncode in (0, sessions.PAPERCLIP_CAP_STALE_EXIT):
                del pending[project]
        except ERRORS:
            pass
        return


def confirmed(result):
    require(result.get('state') == 'confirmed', result.get('state', 'unconfirmed'))
    return result


def change(data, *, newly_registered=False):
    action = data['action']
    apply = action == 'share'
    require(action in ('share', 'unlink', 'revoke'))
    require(set(data) == {'action', 'project_id', 'choice' if apply else 'revision'})
    project = sessions.identifier(data['project_id'])
    policy, fence, previous, cap, revision = current(project)
    choice = data.get('choice')
    if apply:
        validate(choice)
        require(fence['mode'] == 'open', 'blocked')
        if newly_registered:
            require(not previous and current()[-1] == choice['revision'], 'stale')
        else:
            require(revision == choice['revision'], 'stale')
        spec, actual, account = registered(None, project_id=project)
        record = read_control_json(REGISTRY)[spec['slug']]
        require(actual == project and spec['isolated'] and admin.mapping_eligible(record, project, spec['slug']), 'ineligible')
        require(set(choice['services']) <= set(availability(policy, spec, account)), 'unsupported')
        company = choice['company']
        remote = verified_remote(choice, project, record['name'])
        require(remote not in policy['projects'] or policy['projects'][remote] == project, 'duplicate')
        require(current(project)[-1] == revision, 'stale')
        replacing = previous != remote or pc.project_company(policy, previous) != company
    else:
        require(cap and revision == data['revision'], 'stale')
        remote, replacing = None, action == 'unlink'

    if previous and (replacing or not apply):
        result = confirmed(admin.access({'project_id': project, 'profile': 'none', 'previous_revision': cap['revision']}))
        require(result['drain'] == 'confirmed', 'unconfirmed')
    if replacing:
        mapping = {'project_id': project, 'paperclip_project_id': remote,
                   'previous_revision': admin.mapping_revision(policy, fence)}
        if remote:
            mapping['paperclip_company_id'] = company
        receipt = confirmed(admin.mapping(mapping, scoped=True))
        if apply:
            policy, after, linked, cap, _ = current(project)
            require(linked == remote and pc.project_company(policy, remote) == company and after == fence
                    and cap['profile'] == 'none' and cap['revision'] == receipt['cap_revision'], 'stale')
    if not apply:
        return {'state': 'confirmed', 'action': action, 'project_id': project, 'drain': 'confirmed'}

    target = {'project_id': project, 'profile': choice['profile'], 'previous_revision': cap['revision']}
    if cap['draining'] or cap['profile'] != target['profile'] or cap.get('services', []) != choice['services']:
        options = {'services': choice['services']} if target['profile'] == 'developer' else {}
        saved = confirmed(admin.access({**target, **options}, bundle=True))
        target['previous_revision'] = saved['cap']['revision']
    grant = confirmed(admin.access({**target, 'activation_revision': fence['revision']}))
    require(grant['grant'] == 'authorized', 'unconfirmed')
    return {'state': 'confirmed', 'action': action, 'project_id': project, 'remote': remote, 'company': company}


def dispatch(data, *, newly_registered=False):
    try:
        admin.require_admin_mode()
        if data.get('action') in ('connect', 'confirm'):
            return connect(data)
        if 'action' not in data:
            return catalogue(data)
        if data['action'] == 'share':
            with company_change():
                return change(data, newly_registered=newly_registered)
        return change(data, newly_registered=newly_registered)
    except Failure as exc:
        return {'state': exc.state}
    except ERRORS:
        return {'state': 'unconfirmed'}
