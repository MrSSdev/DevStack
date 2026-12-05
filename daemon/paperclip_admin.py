"""Sanitized administrator operations for the installed PC-01 pilot."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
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


def observe_projects(view, policy, caps):
    rows, caps_by_project = [], {}
    if policy is not None:
        for project in sorted(policy['projects'].values()):
            try:
                spec, _, _ = registered(None, project_id=project)
                if not spec['isolated']:
                    continue
            except sessions.ERRORS:
                continue
            row = {'project_id': project, 'name': spec['slug'], 'cap': None,
                   'access': {'state': 'unknown'}, 'set_cap_profiles': []}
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
            if intent is None:
                row['set_cap_profiles'] = list(CAP_PROFILES)
            else:
                row['access'] = {'state': 'recovery_required'}
                after = intent['after']
                if not caps.needs_service_selection(intent, binding):
                    row['set_cap_profiles'] = [after['profile'] if after['binding'] == binding else 'none']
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
        if (cap is not None and binding is not None and revision is not None
                and records[sid].get('paperclip_binding') == binding
                and caps.allows(cap, profile, revision=revision, binding=binding)
                and recheck_bound_worker(sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid]),
                                         marker, deadline)):
            verified[sid] = profile
    return verified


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
        with sessions.registry_lock(blocking=False):
            policy = pilot_policy()
            records, markers = pilot_records()
            observe_projects(view, policy, caps)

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
                        or sessions.UNIT_PREFIX + sid + '.service' in resources):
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
            current_caps = observe_projects(view, current_policy, caps)
            if (policy != current_policy or (records, markers) != pilot_records()
                    or any(time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= marker['deadline']
                           for marker in markers.values())):
                return view
            verified = verified_profiles(active, records, markers, current_caps, caps,
                                         min(deadline, time.monotonic() + 2.5))
            for row in view['projects']:
                profiles = {run['profile'] for run in active if run['project_id'] == row['project_id']}
                if len(profiles) == 1 and all(run['session_id'] in verified for run in active
                                              if run['project_id'] == row['project_id']):
                    row['access'] = {'state': 'confirmed', 'profile': profiles.pop()}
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
    if set(data) != CAP_FIELDS or data['profile'] not in CAP_PROFILES:
        raise ValueError('Paperclip access requires a project, profile and previous revision')
    project = sessions.identifier(data['project_id'])
    revision = sessions.identifier(data['previous_revision'])
    profile = data['profile']
    unconfirmed = {'state': 'unconfirmed', 'project_id': project}
    if cap_controller() is None:
        return unconfirmed
    try:
        response = sessions.run(['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                                 'set-paperclip-project-cap', project, revision, profile], timeout=24)
        if response.returncode == sessions.PAPERCLIP_CAP_STALE_EXIT:
            return {'state': 'stale', 'project_id': project}
        if response.returncode or len(response.stdout) > 1024:
            return unconfirmed
        result = pc01.json_object(response.stdout)
        if (set(result) != {'state', 'project_id', 'cap', 'drain'} or result['state'] != 'confirmed'
                or result['project_id'] != project or result['drain'] not in ('confirmed', 'not_required')):
            return unconfirmed
        cap = result['cap']
        if not isinstance(cap, dict) or set(cap) != {'profile', 'revision'} or cap['profile'] != profile:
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
