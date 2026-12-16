"""Repository assignments for a registered project and its live Native checkout."""
from dataclasses import dataclass
from pathlib import Path
import secrets
import time

import github_access as access
import github_connection as store
from github_connection import digest, require
import paperclip_admin as admin
import paperclip_project_cap as caps
import project_executor_sessions as sessions
from project_isolation_preflight import REGISTRY, read_control_json


def clock():
    return int(time.clock_gettime(time.CLOCK_BOOTTIME))


def available():
    from extension_manifest import supports_github
    try:
        with caps._tool_publication() as (_, _, info):
            return supports_github(info)
    except sessions.ERRORS:
        return False


def outstanding(row):
    return [target for target in row.get('settling', ())
            if admin.stop_receipt(target, pending=True)['settlement'] != 'confirmed']


@dataclass
class Project:
    slug: str
    key: str
    connection: dict
    assignment: dict
    seal: str | None
    cap: dict

    @property
    def policy(self):
        return self.assignment['policy']

    @property
    def revision(self):
        # The panel may save against this exact view. A catalogue refresh
        # with identical results does not invalidate an unfinished edit.
        return digest([self.key, self.seal, self.assignment, self.connection.get('revision'),
                       self.connection.get('verified'), self.connection.get('repositories')])

    @property
    def current(self):
        return bool(self.seal and self.assignment.get('seal') == self.seal)

    def repositories(self):
        require(self.current and self.policy['repositories'])
        repos = {item['name']: item['id'] for item in self.policy['repositories']}
        require(repos.items() <= self.connection['repositories'].items())
        return repos

    def scope(self, sid, run_id):
        return dict(slug=self.slug, session_id=sid, run_id=run_id, revision=self.policy['revision'],
                    repositories=self.repositories())


def project(slug):
    registry = read_control_json(REGISTRY)
    key = sessions.identifier(registry[slug]['project_id'])
    connection = store.read(store.CONNECTION) or {}
    assignment = store.read(key + '.policy') or {
        'policy': dict(project_id=key, revision='0' * 32, repositories=[])}
    require(access.validate_policy(assignment['policy'])['project_id'] == key)
    cap, seal = {}, None
    if connection.get('verified') and not outstanding(assignment):
        try:
            require(connection['boundary'] == digest(store.account()))
            registration = sessions.current_registration(key)
            require(registration.path.name == slug)
            cap = caps.read(key, require_policy=True)
            require(not cap['draining'])
            # The choice belongs to the local project. Neither a boot permit
            # nor a service edit is itself a new GitHub assignment.
            seal = digest([key, caps.checkout_stamp(registration), connection['revision'],
                           connection['boundary']])
        except sessions.ERRORS:
            # Even an unavailable runtime cannot prevent withdrawal.
            pass
    return Project(slug, key, connection, assignment, seal, cap)


def scope_for(session, binding, marker):
    """Called under the launch lock. No signing material in a checkout process."""
    request = session.request()
    key = request['project_id']
    if not key or request['profile'] != 'developer' or not store.ROOT.exists():
        return None
    try:
        if not store.read(sessions.identifier(key) + '.policy') or not available():
            return None
        context = project(Path(binding['path']).name)
        require(context.key == key and context.current and context.policy['repositories'])
        require(caps.allows(context.cap, 'developer', binding=marker['paperclip_binding'],
                            revision=marker['cap_revision']))
        scope = context.scope(session.session_id, marker['run_id'])
        store.save(key + '.participant', dict(session_id=session.session_id, run_id=marker['run_id'],
                                             revision=scope['revision']))
        return scope
    except sessions.ERRORS:
        return None


def live(context, sid):
    """Re-establish the complete live identity before any remote operation."""
    import paperclip_native_postdrain as drain
    import paperclip_pc01 as pc
    from paperclip_maintenance import read as admission
    from paperclip_native_owner import controller_runtime, load_settings
    from paperclip_native_exec import MODE

    require(admission()['mode'] == 'open')
    entry = admin.hot_records()[sid]
    worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
    request = worker.request()
    marker = sessions.paperclip_run(worker)
    require(marker and marker['mode'] == MODE and not marker.get('native_chat')
            and request['project_id'] == context.key and request['session_id'] == sid
            and request['profile'] == 'developer' and context.current
            and store.read(context.key + '.participant') == dict(session_id=sid, run_id=marker['run_id'],
                                                                 revision=context.policy['revision'])
            and caps.allows(context.cap, 'developer', binding=marker['paperclip_binding'],
                            revision=marker['cap_revision'])
            and entry['paperclip_binding'] == marker['paperclip_binding']
            and admin.live_worker(worker, marker, timeout=1))
    task = marker['native_task_id']
    runtime, _ = controller_runtime(load_settings(), task)
    root = runtime / ('task-' + pc.uuid(task))
    record = drain.load(root / drain.RECORD)
    require(record and record['owner'] == [marker['native_owner_unit'], marker['native_owner_invocation']]
            and pc.native_enrolled(pc.load_policy(), record['scope'])
            and record['scope']['agentId'] == marker['native_agent_id'])
    drain.verify_root(root, record['rootIdentity'])
    grant = {key: request[key] for key in access.SESSION}
    grant.update(confirmed=True, boot=sessions.current_boot_id(), task_id=task,
                 lease_id=marker['native_lease_id'], run_id=marker['run_id'],
                 binding=marker['paperclip_binding'], cap_revision=marker['cap_revision'],
                 policy_revision=context.policy['revision'])
    return record, grant


def decision(context, record, grant, now):
    row = store.read(context.key + '.decision')
    if row:
        try:
            access.verify_request(context.policy, record, grant, row['request'], now=now,
                                  revision=row['request']['revision'])
            return row
        except ValueError:
            pass  # An expired request or a different run never carries over.
    return None


def check(context, sid, repo_id, write):
    record, grant = live(context, sid)
    now = clock()
    args = (context.policy, record, grant)
    outcome = access.decide(*args, repo_id, write=write, now=now)
    if outcome == 'ask':
        row = decision(context, record, grant, now)
        if not row:
            ids = [r['id'] for r in context.policy['repositories'] if r['access'] == 'ask']
            request = access.request_write(*args, ids, now=now, expires_at=now + access.MAX_APPROVAL_SECONDS,
                                           nonce=secrets.token_hex(16))
            row = dict(request=request, session_id=sid, run_id=grant['run_id'], stamp=int(time.time()),
                       state='pending', slug=context.slug)
            store.save(context.key + '.decision', row)
        if row['state'] == 'pending':
            raise PermissionError('DEVSTACK AWAITING APPROVAL')
        require(row['state'] == 'approved')
        outcome = access.decide(*args, repo_id, write=True, now=now, approval=row['approval'])
    require(outcome == 'allow')


def authorize(scope, repo_id, write):
    # No remote traffic under the registry lock. The relay repeats this
    # check after minting, before transmission and before returning data.
    from paperclip_pc01 import REGISTRY_WAIT_SECONDS

    try:
        # A Git transfer needs several checks. Wait only for the registry,
        # then read the current grant from scratch. Never retry a transfer.
        with sessions.native_registry_lock(time.monotonic() + REGISTRY_WAIT_SECONDS):
            context = project(scope['slug'])
            sid = scope['session_id']
            participant = store.read(context.key + '.participant')
            require(participant and context.scope(sid, participant['run_id']) == scope)
            check(context, sid, repo_id, write)
            return store.installation(context.connection)
    except PermissionError:
        raise
    except sessions.ERRORS:
        raise PermissionError from None


def pending(context):
    row = store.read(context.key + '.decision')
    if not row or row.get('state') != 'pending' or not context.current:
        return None
    repos = context.repositories()
    record, grant = live(context, row['session_id'])
    now = clock()
    if decision(context, record, grant, now) != row:
        return None
    req = row['request']
    view = dict(id=req['id'], revision=req['revision'], issue=record['scope']['issueId'],
                expires_in=req['expires_at'] - now,
                repositories=[name for name, key in repos.items() if key in req['repository_ids']])
    return row, record, grant, view


def reply(context, data):
    require(data.keys() == {'slug', 'id', 'revision', 'allow'} and type(data['allow']) is bool)
    row, record, grant, view = pending(context)
    require(data['id'] == view['id'] and data['revision'] == view['revision'])
    if data['allow']:
        row['approval'] = access.approve(context.policy, record, grant, row['request'],
                                         now=clock(), revision=data['revision'])
    row['state'] = 'approved' if data['allow'] else 'denied'
    store.save(context.key + '.decision', row)


def notifications():
    """Cheap snapshot only. The panel separately checks the live receipt."""
    from paperclip_native_exec import MODE

    if not store.ROOT.exists() or not (store.read(store.CONNECTION) or {}).get('verified'):
        return []
    notices = []
    for sid, entry in admin.hot_records().items():
        key = entry['request']['project_id']
        # Native stdio workers can stay in starting. Only check() after live()
        # can publish a pending request for this exact session and run.
        if not key or entry['state'] not in ('starting', 'running') or entry['invocation'] is None:
            continue
        row = store.read(key + '.decision')
        if (row and row['state'] == 'pending' and row['session_id'] == sid
                and row['request']['created_at'] <= clock() < row['request']['expires_at']):
            marker = sessions.paperclip_run(sessions.DurableSession(sessions.SESSION_STATE, sid, entry))
            if marker and marker['mode'] == MODE and row['run_id'] == marker['run_id']:
                notices.append(dict(id=row['request']['id'], slug=row['slug'], stamp=row['stamp']))
    return notices


def affected(revision, project_id=None):
    """Exact participating runs only. Never terminate unrelated checkouts."""
    from paperclip_native_exec import MODE

    targets = []
    for sid, entry in admin.hot_records().items():
        key = entry['request']['project_id']
        if not key or project_id and project_id != key or entry['state'] not in ('running', 'starting'):
            continue
        saved = store.read(key + '.policy')
        if not saved or saved.get('connection') != revision or not saved['policy']['repositories']:
            continue
        marker = sessions.paperclip_run(sessions.DurableSession(sessions.SESSION_STATE, sid, entry))
        if (marker and marker['mode'] == MODE and entry['request']['profile'] == 'developer'
                and store.read(key + '.participant') == dict(session_id=sid, run_id=marker['run_id'],
                                                            revision=saved['policy']['revision'])):
            targets.append(dict(project_id=key, session_id=sid, run_id=marker['run_id']))
    return targets


def settle(targets):
    confirmed = True
    for target in targets:
        try:
            if admin.stop(target)['settlement'] != 'confirmed':
                confirmed = False
        except sessions.ERRORS:
            confirmed = False
    require(confirmed)


def validate_creation(choice):
    """Twice under the registry lock. No network or registration side effects."""
    require(type(choice) is dict and choice.keys() == {'revision', 'repositories'} and available())
    connection = store.read(store.CONNECTION)
    require(choice['revision'] == store.catalogue_revision(connection)
            and connection['boundary'] == digest(store.account()))
    names = {key: name for name, key in connection['repositories'].items()}
    rows = choice['repositories']
    require(type(rows) is list and rows)
    seen = set()
    for row in rows:
        require(type(row) is dict and row.keys() == {'id', 'access'} and type(row['id']) is int
                and row['id'] not in seen and row['id'] in names and row['access'] in ('ask', 'read', 'write'))
        seen.add(row['id'])


def assign_new(slug, key, choice):
    admin.require_admin_mode()
    validate_creation(choice)
    context = project(slug)
    require(key == context.key and context.seal and context.policy['revision'] == '0' * 32)
    targets = save_policy(context, dict(slug=slug, revision=context.revision, repositories=choice['repositories']))
    require(not targets)


def save_policy(context, data):
    require(data.keys() == {'slug', 'revision', 'repositories'} and context.revision == data['revision'])
    rows = data['repositories']
    require(type(rows) is list and all(type(r) is dict and r.keys() == {'id', 'access'} for r in rows))
    previous = context.policy['repositories']
    old = {r['id']: r for r in previous}
    levels = {'read': 1, 'ask': 2, 'write': 3}
    require(all(type(r['id']) is int and r['access'] in levels for r in rows))
    remove_only = all(r['id'] in old and levels[r['access']] <= levels[old[r['id']]['access']] for r in rows)
    # A removal cannot re-enable another stale assignment.
    if remove_only:
        names = {key: r['name'] for key, r in old.items()}
        updated = dict(context.assignment)
    else:
        require(context.seal and (not previous or context.current) and available())
        names = {key: name for name, key in context.connection['repositories'].items()}
        require(all(r['id'] in names and (r['id'] not in old or old[r['id']]['name'] == names[r['id']])
                    for r in rows))
        updated = dict(seal=context.seal, connection=context.connection['revision'])
    updated['policy'] = access.validate_policy(dict(project_id=context.key, revision=secrets.token_hex(16),
        repositories=[dict(**r, name=names[r['id']]) for r in rows]))
    targets = outstanding(context.assignment)
    if updated['policy']['repositories'] == previous:
        require(targets)
        return targets
    if not remove_only:
        from project_local_git import require_idle
        require_idle(context.key)
    if previous:
        targets += affected(context.assignment.get('connection'), context.key)
    updated['settling'] = targets
    store.save(context.key + '.policy', updated)
    store.forget(context.key + '.decision')
    return targets


def view(context):
    result = store.public(context.connection)
    selected = context.policy['repositories']
    editable = bool(context.seal and (not selected or context.current) and available())
    result.update(revision=context.revision, selected=selected, editable=editable)
    if outstanding(context.assignment):
        result.update(settling=True, state='unavailable',
                      message='Wstrzymano dostęp. Oczekiwanie na potwierdzenie Stop w Paperclip.')
    elif selected and not context.current:
        result.update(message='Przydział nieaktywny. Sprawdź projekt i połączenie. Po zmianie powiązania cofnij i nadaj dostęp ponownie.')
    elif selected and not caps.allows(context.cap, 'developer', binding=context.cap.get('binding')):
        result.update(message='Zapisano wybór. Wykonanie wymaga aktywnego przydziału projektu z zapisem.')
    try:
        current = pending(context)
        if current:
            result['pending'] = current[-1]
    except sessions.ERRORS:
        pass
    return result


def project_api(action, data):
    require(type(data.get('slug')) is str and sessions.SLUG.fullmatch(data['slug']))
    targets = []
    with sessions.registry_lock():
        context = project(data['slug'])
        if action == 'save':
            targets = save_policy(context, data)
        elif action == 'approval':
            reply(context, data)
        else:
            require(action == 'project' and data.keys() == {'slug'})
            return view(context)
    settle(targets)
    with sessions.registry_lock():
        return view(project(data['slug']))
