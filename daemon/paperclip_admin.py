"""Sanitized administrator read and exact Stop for the installed PC-01 pilot."""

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


def live_worker(worker, marker):
    entry = worker.entry
    if entry['state'] not in ('starting', 'running') or entry['invocation'] is None:
        return False
    # The isolated worker can emit ready only after the private lease receives
    # '+' from the broker following the authenticated run/issue ownership check.
    state, invocation = worker.observe()
    if (state, invocation) != ('active', entry['invocation']) or not sessions.permitted(worker):
        return False
    worker.identity()
    events = (sessions.CGROUP / worker.cgroup.lstrip('/') / 'cgroup.events').read_text().splitlines()
    return (worker.proof() == 'ready' and 'populated 1' in events
            and time.clock_gettime_ns(time.CLOCK_BOOTTIME) < marker['deadline'])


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
        with sessions.registry_lock(blocking=False):
            policy = pilot_policy()
            records, markers = pilot_records()
            mapped = set(policy['projects'].values()) if policy is not None else set()
            for project in sorted(mapped):
                try:
                    spec, _, _ = registered(None, project_id=project)
                except sessions.ERRORS:
                    continue
                if spec['isolated']:
                    view['projects'].append({'project_id': project, 'name': spec['slug'], 'cap': None,
                                             'access': {'state': 'unknown'}, 'set_cap_profiles': []})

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
            if (policy != pilot_policy() or (records, markers) != pilot_records()
                    or any(time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= marker['deadline']
                           for marker in markers.values())):
                return view
        view['active'] = {'state': 'confirmed', 'runs': active}
        view['capabilities']['stop_exact_run'] = bool(active)
        # The current marker proves a live admitted run. It does not record
        # which policy admitted it, so it cannot verify the policy loaded now.
        if not active and policy is None:
            view['integration'] = {'state': 'blocked', 'reason': 'disabled'}
            view['executors']['model_free'] = 'disabled'
    except sessions.ERRORS:
        pass
    return view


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
