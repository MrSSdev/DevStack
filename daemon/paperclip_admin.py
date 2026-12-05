"""Sanitized administrator operations for the installed PC-01 pilot."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
from types import SimpleNamespace
import time

import paperclip_pc01 as pc01
import project_executor_sessions as sessions
from project_isolation_preflight import protected_control, protected_parents
from project_pilot import registered

AUTH_MODE = Path('/etc/devstack/auth.mode')
TARGET_FIELDS = {'project_id', 'session_id', 'run_id'}
CAP_FIELDS = {'project_id', 'profile', 'previous_revision'}
CAP_PROFILES = ('none', 'read-only', 'developer')
VERIFY_CHECKOUT = '''
import sys
sys.dont_write_bytecode = True
sys.pycache_prefix = '/dev/null'
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as sessions
sessions.check_installation()
from paperclip_admin import hot_records
sid, run_id, invocation = sys.argv[1:]
entry = hot_records()[sid]
worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
marker = sessions.paperclip_run(worker)
if not marker or marker['run_id'] != run_id or entry['invocation'] != invocation:
    raise SystemExit(2)
sessions.verified_binding(worker, expected_binding=entry['binding'], live=True)
'''


def require_admin_mode():
    # PHP checks the password-bound session. The private socket additionally
    # refuses these operations if the installed policy permits passwordless use.
    try:
        protected_parents(AUTH_MODE)
        protected_control(AUTH_MODE, directory=False)
        if AUTH_MODE.read_text().strip() == 'required':
            return
    except (OSError, ValueError):
        pass
    raise ValueError('Paperclip requires administrator password authentication')


def hot_records():
    # Journal() can repair/retire durable records. The admin read must remain
    # observational. Only live records are retained in the hot journal.
    try:
        sessions.private_directory(sessions.SESSION_STATE)
        fd = sessions.private_file(sessions.SESSION_STATE / 'journal.json', sessions.MAX_JOURNAL)
    except FileNotFoundError:
        if any(sessions.read_permit(path) is not None for path in sessions.boot_receipts()):
            raise sessions.SessionError('Missing hot journal') from None
        return {}
    with os.fdopen(fd, 'rb') as stream:
        raw = json.load(stream)
    if (not isinstance(raw, dict) or type(raw.get('schema')) is not int or raw['schema'] not in (1, 2, 3)
            or not isinstance(raw.get('records'), dict) or len(raw['records']) > sessions.MAX_RESERVATIONS):
        raise sessions.SessionError('Invalid hot journal')
    for sid, record in raw['records'].items():
        sessions.validate_record(sid, record)
    return raw['records']


def pilot_policy():
    try:
        return pc01.load_policy()
    except FileNotFoundError:
        return None


def pilot_records():
    records = hot_records()
    markers = {}
    for sid, record in records.items():
        if record['request']['agent_id'] != pc01.AGENT:
            continue
        worker = sessions.DurableSession(sessions.SESSION_STATE, sid, record)
        marker = sessions.paperclip_run(worker)
        if marker is not None:
            markers[sid] = marker
    return records, markers


def live_worker(worker, marker, *, timeout=5):
    entry = worker.entry
    if entry['state'] not in ('starting', 'running') or entry['invocation'] is None:
        return False
    # The isolated worker can emit ready only after the private lease receives
    # '+' from the broker following the authenticated run/issue ownership check.
    state, invocation = worker.observe(timeout=timeout)
    if (state, invocation) != ('active', entry['invocation']) or not sessions.permitted(worker):
        return False
    worker.identity()
    events = (sessions.CGROUP / worker.cgroup.lstrip('/') / 'cgroup.events').read_text().splitlines()
    return (worker.proof() == 'ready' and 'populated 1' in events
            and time.clock_gettime_ns(time.CLOCK_BOOTTIME) < marker['deadline'])


def cap_controller():
    try:
        import paperclip_project_cap
    except ModuleNotFoundError as exc:
        if exc.name != 'paperclip_project_cap':
            raise
        return None
    return paperclip_project_cap


def browser_runtime_available(policy):
    if not policy or not policy.get('browser_issue_ids'):
        return False
    from project_browser import available
    from project_workspace import tools_release

    try:
        with tools_release() as (release, _):
            return available(release)
    except sessions.ERRORS:
        return False


def fixed_browser_checkout(spec, account):
    from ai_project_tools import FIXTURE_HOMEPAGE
    from project_access import PATH_FLAGS, descriptor_path
    from project_isolation_preflight import directory_chain
    from project_mounts import mount_id
    from project_registered_executor import check_source_node, checkout_descriptor

    owner = (account.pw_uid, account.pw_gid)
    path = Path(account.pw_dir) / 'projects' / spec['slug']
    expected = FIXTURE_HOMEPAGE.encode('utf-8')
    try:
        with checkout_descriptor(SimpleNamespace(path=path, developer=owner)) as checkout:
            mount = mount_id(checkout)
            with directory_chain(checkout, ('public',), mount) as public:
                fd = os.open('paperclip-browser.html', PATH_FLAGS, dir_fd=public)
                try:
                    info = check_source_node(fd, owner, mount, directory=False, marker=False)
                    if info.st_size != len(expected):
                        return False
                    with open(descriptor_path(fd), 'rb') as stream:
                        return stream.read(len(expected) + 1) == expected
                finally:
                    os.close(fd)
    except sessions.ERRORS:
        return False


def observe_projects(view, policy, caps, browser_available=False):
    rows, caps_by_project = [], {}
    if policy is not None:
        for project in sorted(policy['projects'].values()):
            try:
                spec, _, account = registered(None, project_id=project)
                if not spec['isolated']:
                    continue
            except sessions.ERRORS:
                continue
            row = {'project_id': project, 'name': spec['slug'], 'cap': None,
                   'access': {'state': 'unknown'}, 'set_cap_profiles': [],
                   'browser': {'consent': 'unknown', 'effective': 'unknown', 'set_consent': []}}
            rows.append(row)
            if caps is None:
                continue
            try:
                binding = caps.project_binding(project, policy)
                caps.require_project(project, binding, allow_previous=False)
                saved, intent = caps.records(project)
                cap = caps.snapshot(project, saved, intent, binding)
            except sessions.ERRORS:
                continue
            caps_by_project[project] = cap
            row['cap'] = {key: cap[key] for key in ('profile', 'revision')}
            allowed = cap.get('services') == ['browser']
            row['browser'] = {'consent': 'on' if allowed else 'off', 'effective': 'unknown', 'set_consent': []}
            supported = (browser_available and cap['profile'] == 'developer'
                         and fixed_browser_checkout(spec, account))
            if intent is None:
                row['set_cap_profiles'] = list(CAP_PROFILES)
                if supported and not allowed:
                    row['browser']['set_consent'] = ['on']
                elif allowed:
                    row['browser']['set_consent'] = ['off']
            else:
                row['access'] = {'state': 'recovery_required'}
                after = intent['after']
                if not caps.needs_service_selection(intent, binding):
                    row['set_cap_profiles'] = [after['profile'] if after['binding'] == binding else 'none']
                elif after['binding'] == binding and after['profile'] == 'developer':
                    if not after['services']:
                        row['browser']['set_consent'] = ['off']
                    elif supported:
                        row['browser']['set_consent'] = ['on']
    view['projects'] = rows
    view['capabilities']['project_profile_write'] = any(row['set_cap_profiles'] for row in rows)
    view['capabilities']['revoke_and_drain'] = any('none' in row['set_cap_profiles'] for row in rows)
    return caps_by_project


def recheck_bound_worker(worker, marker, deadline):
    # The parent holds the registry lock. Bound the read-only checkout
    # verifier as a whole and resample this exact worker after it exits.
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        checked = sessions.run(['/usr/bin/python3', '-I', '-S', '-c', VERIFY_CHECKOUT,
                                worker.session_id, marker['run_id'], worker.entry['invocation']],
                               timeout=min(remaining, 1.7))
        remaining = deadline - time.monotonic()
        return (checked.returncode == 0 and remaining > 0
                and live_worker(worker, marker, timeout=min(remaining, 0.8)))
    except sessions.ERRORS:
        return False


def verified_profiles(active, records, markers, caps_by_project, caps, deadline):
    verified = {}
    for run in active:
        project, sid, profile = run['project_id'], run['session_id'], run['profile']
        marker, cap = markers[sid], caps_by_project.get(project)
        binding, revision = marker.get('paperclip_binding'), marker.get('cap_revision')
        browser = marker['mode'] == pc01.BROWSER_MODE
        worker = sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid])
        cap_matches = (cap is not None and binding is not None and revision is not None
                and records[sid].get('paperclip_binding') == binding
                and caps.allows(cap, profile, revision=revision, binding=binding, browser=browser))
        if (cap_matches and recheck_bound_worker(worker, marker, deadline)
                and (not browser or browser_companion(worker, deadline))):
            verified[sid] = profile
    return verified


def browser_companion(worker, deadline):
    from project_browser import companion_ready

    remaining = deadline - time.monotonic()
    if remaining <= 0 or (worker.entry['binding'] or {}).get('services') != ['browser']:
        return False
    group = sessions.CGROUP / 'system.slice' / (sessions.BROWSER_PREFIX + worker.session_id + '.service')
    try:
        return (companion_ready(worker, timeout=min(remaining, 0.8))
                and 'populated 1' in (group / 'cgroup.events').read_text().splitlines())
    except sessions.ERRORS:
        return False


def snapshot(data):
    require_admin_mode()
    if data:
        raise ValueError('Paperclip state does not accept parameters')
    view = {
        'integration': {'state': 'unknown'},
        'projects': [],
        'active': {'state': 'unknown'},
        'default_project_access': 'none',
        'executors': {'model_free': 'unknown', 'qwen': 'unknown', 'codex': 'unknown'},
        'capabilities': {'stop_exact_run': False, 'project_profile_write': False,
                         'revoke_and_drain': False, 'emergency_stop': False, 'services_write': False},
    }
    try:
        caps = cap_controller()
        policy = pilot_policy()
        browser_available = browser_runtime_available(policy)
        with sessions.registry_lock(blocking=False):
            if policy != pilot_policy():
                return view
            records, markers = pilot_records()
            observe_projects(view, policy, caps, browser_available)

        # Do not hold the admission lock while querying systemd. Recheck the
        # exact snapshot before reporting observations made outside that lock.
        resources = sessions.resource_units()
        tracked = {prefix + sid + '.service' for sid in records
                   for prefix in (sessions.UNIT_PREFIX, sessions.BROWSER_PREFIX)}
        if resources - tracked:
            return view
        if len(markers) > sessions.MAX_LIVE:
            return view
        deadline = time.monotonic() + 8
        active = []
        for sid, entry in records.items():
            request = entry['request']
            if request['agent_id'] != pc01.AGENT:
                continue
            marker = markers.get(sid)
            if marker is None:
                if (entry['state'] not in sessions.TERMINAL | {'authorized', 'reserved'}
                        or any(prefix + sid + '.service' in resources
                               for prefix in (sessions.UNIT_PREFIX, sessions.BROWSER_PREFIX))):
                    return view
                continue
            worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            if time.monotonic() >= deadline or not live_worker(worker, marker):
                return view
            active.append({'project_id': request['project_id'], 'session_id': sid,
                           'run_id': marker['run_id'], 'state': 'running', 'can_stop': True,
                           'profile': request['profile']})

        with sessions.registry_lock(blocking=False):
            current_policy = pilot_policy()
            current_caps = observe_projects(view, current_policy, caps, browser_available and policy == current_policy)
            if (policy != current_policy or (records, markers) != pilot_records()
                    or any(time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= marker['deadline']
                           for marker in markers.values())):
                return view
            verified = verified_profiles(active, records, markers, current_caps, caps,
                                         min(deadline, time.monotonic() + 2.5))
            if current_policy != pilot_policy():
                return view
            for row in view['projects']:
                runs = [run for run in active if run['project_id'] == row['project_id']]
                profiles = {run['profile'] for run in runs}
                exact = all(run['session_id'] in verified for run in runs)
                if len(profiles) == 1 and exact:
                    row['access'] = {'state': 'confirmed', 'profile': profiles.pop()}
                cap = current_caps.get(row['project_id'])
                if cap is not None and exact and not cap['draining']:
                    observed = any(markers[run['session_id']]['mode'] == pc01.BROWSER_MODE for run in runs)
                    companion = any(sessions.BROWSER_PREFIX + run['session_id'] + '.service' in resources for run in runs)
                    if observed or not companion:
                        row['browser']['effective'] = 'active' if observed else 'inactive'
            if active and len(verified) == len(active):
                view['integration'] = {'state': 'verified'}
                view['executors']['model_free'] = 'verified'
        view['active'] = {'state': 'confirmed', 'runs': active}
        view['capabilities']['stop_exact_run'] = bool(active)
        if not active and policy is None:
            view['integration'] = {'state': 'blocked', 'reason': 'disabled'}
            view['executors']['model_free'] = 'disabled'
    except sessions.ERRORS:
        pass
    return view


def access(data):
    require_admin_mode()
    services = data.get('services')
    explicit = 'services' in data
    if (set(data) != CAP_FIELDS | ({'services'} if explicit else set()) or data['profile'] not in CAP_PROFILES
            or explicit and (data['profile'] != 'developer' or services not in ([], ['browser']))):
        raise ValueError('Paperclip access requires a project, profile and previous revision')
    project = sessions.identifier(data['project_id'])
    revision = sessions.identifier(data['previous_revision'])
    profile = data['profile']
    unconfirmed = {'state': 'unconfirmed', 'project_id': project}
    caps = cap_controller()
    if caps is None:
        return unconfirmed
    try:
        if explicit:
            policy = pilot_policy() if services else None
            if services and not browser_runtime_available(policy):
                return unconfirmed
            with stop_scope_lock():
                current = caps.read(project)
                if current['revision'] == revision and current['profile'] != 'developer':
                    return unconfirmed
                if services:
                    if policy != pilot_policy() or project not in policy['projects'].values():
                        return unconfirmed
                    spec, _, account = registered(None, project_id=project)
                    if not spec['isolated'] or spec['slug'] not in pc01.CHECKOUTS or not fixed_browser_checkout(spec, account):
                        return unconfirmed
        argv = ['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                'set-paperclip-project-cap', project, revision, profile]
        if explicit:
            argv.extend(('--services', 'browser' if services else ''))
        response = sessions.run(argv, timeout=21 if explicit else 24)
        if response.returncode == sessions.PAPERCLIP_CAP_STALE_EXIT:
            return {'state': 'stale', 'project_id': project}
        if response.returncode or len(response.stdout) > 1024:
            return unconfirmed
        result = pc01.json_object(response.stdout)
        if (set(result) != {'state', 'project_id', 'cap', 'drain'} or result['state'] != 'confirmed'
                or result['project_id'] != project or result['drain'] not in ('confirmed', 'not_required')):
            return unconfirmed
        cap = result['cap']
        fields = {'profile', 'revision'} | ({'services'} if explicit else set())
        if (not isinstance(cap, dict) or set(cap) != fields or cap['profile'] != profile
                or explicit and cap['services'] != services):
            return unconfirmed
        sessions.identifier(cap['revision'])
        return result
    except sessions.ERRORS:
        return unconfirmed


@contextmanager
def stop_scope_lock():
    # A concurrent registry reader can briefly delay the scope decision. Retry
    # only the lock acquisition, before consulting or acting on any target.
    for _ in range(12):
        with ExitStack() as locks:
            try:
                locks.enter_context(sessions.registry_lock(blocking=False))
            except BlockingIOError:
                time.sleep(0.05)
            else:
                yield
                return
    raise BlockingIOError('Paperclip scope observation is busy')


def settlement_evidence(run_id):
    # Discover the stored identity from the protected run-keyed ledger,
    # then ask the controller's reader to validate the complete record.
    try:
        data = pc01.protected_bytes(pc01.ledger_path(run_id), 4096)
    except FileNotFoundError:
        return None
    if not data:
        return None
    owner = sessions.identifier(pc01.json_object(data).get('session_id'))
    entry = pc01.settlement_entry(run_id, owner)
    if entry is None:
        raise sessions.SessionError('Settlement evidence changed')
    if entry['settlement'] == 'confirmed':
        entry = pc01.read_settlement(run_id, owner)
        if entry is None:
            raise sessions.SessionError('Settlement evidence changed')
    return entry


def stop(data):
    require_admin_mode()
    if set(data) != TARGET_FIELDS:
        raise ValueError('Paperclip Stop requires the exact project, session and run')
    project = sessions.identifier(data['project_id'])
    sid = sessions.identifier(data['session_id'])
    run_id = pc01.uuid(data['run_id'])
    target = {'project_id': project, 'session_id': sid, 'run_id': run_id}
    stale = {**target, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'}
    unavailable = {**stale, 'reason': 'unavailable'}
    try:
        with stop_scope_lock():
            evidence = settlement_evidence(run_id)
            if evidence is not None and evidence['settlement'] == 'confirmed':
                if any(evidence[key] != value for key, value in target.items()):
                    return stale
                return {**target, 'settlement': 'confirmed', 'outcome': evidence['outcome']}
            if evidence is not None and any(evidence[key] != value for key, value in target.items()):
                return unavailable
            entry = hot_records().get(sid)
            if (entry is None or entry['request']['agent_id'] != pc01.AGENT
                    or entry['request']['project_id'] != project):
                return unavailable if evidence is not None else stale
            worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            marker = sessions.paperclip_run(worker)
            if marker is None or marker['run_id'] != run_id:
                return unavailable if evidence is not None else stale

        # Only the installed controller performs settlement. It rechecks the
        # exact run before acting, even when this session has a successor.
        try:
            sessions.run(['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                          'stop-paperclip', sid, run_id], timeout=24)
        except sessions.ERRORS:
            pass
        receipt = pc01.read_settlement(run_id, sid)
        if receipt is None:
            return unavailable
        if any(receipt[key] != value for key, value in target.items()):
            return stale
        return {**target, 'settlement': 'confirmed', 'outcome': receipt['outcome']}
    except sessions.ERRORS:
        return unavailable
