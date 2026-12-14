"""Durable admission fence and exact-run drain for the Paperclip integration."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import secrets
import time

import paperclip_pc01 as pilot
import project_executor_sessions as sessions
from project_isolation_preflight import protected_parents

STATE = Path('/var/lib/devstack/paperclip-admission.json')
OWNER_RECOVERY_WITNESS = Path('/run/devstack-paperclip-owner-recovery/restore.json')
INITIAL = {'mode': 'open', 'revision': '0' * 32, 'targets': []}
ACTIONS = {'disable': 'off', 'enable': 'open'}
FIELDS = ('project_id', 'session_id', 'run_id')
MAX_STATE = 16 * 1024


class StaleRevision(ValueError):
    pass


def read():
    try:
        protected_parents(STATE)
        fd = sessions.private_file(STATE, MAX_STATE)
    except FileNotFoundError:
        return dict(INITIAL)
    with os.fdopen(fd, 'rb') as stream:
        state = pilot.json_object(stream.read(MAX_STATE + 1))
    if set(state) != set(INITIAL) or state['mode'] not in ('open', 'draining', 'off'):
        raise sessions.SessionError('Invalid Paperclip admission state')
    revision, targets = sessions.identifier(state['revision']), state['targets']
    if (revision == INITIAL['revision'] or state['mode'] == 'open' and targets != []
            or targets is None and state['mode'] != 'draining'
            or targets is not None and (not isinstance(targets, list) or len(targets) > sessions.MAX_RESERVATIONS)):
        raise sessions.SessionError('Invalid Paperclip admission revision or drain targets')
    seen = set()
    for target in targets or ():
        if not isinstance(target, dict) or set(target) != set(FIELDS):
            raise sessions.SessionError('Invalid Paperclip drain target')
        sid = sessions.identifier(target['session_id'])
        if target['project_id'] is not None:
            sessions.identifier(target['project_id'])
        pilot.uuid(target['run_id'])
        if sid in seen:
            raise sessions.SessionError('Duplicate Paperclip drain session')
        seen.add(sid)
    return state


def require_open(expected_revision=None):
    if os.path.lexists(OWNER_RECOVERY_WITNESS):
        raise pilot.Refused('Paperclip owner recovery is in progress')
    state = read()
    if state['mode'] != 'open' or (expected_revision is not None and state['revision'] != expected_revision):
        raise pilot.Refused('Paperclip admissions are closed or changed')
    return state['revision']


def save(state):
    protected_parents(STATE)
    sessions.replace_private(STATE, sessions.encoded(state), scratch='.paperclip-admission.tmp')


def inventory(journal, *, deadline=None):
    # The shared inventory validates that resources belong to protected
    # session records. It only observes unrelated work.
    resources = sessions.require_tracked_resources(journal, deadline=deadline)
    targets = []
    for sid, entry in sorted(journal.records.items()):
        req = entry['request']
        if req['agent_id'] != pilot.AGENT:
            continue
        worker = sessions.DurableSession(journal.base, sid, entry)
        marker = sessions.paperclip_run(worker)
        if marker is not None:
            targets.append({'project_id': req['project_id'], 'session_id': sid, 'run_id': marker['run_id']})
        elif (entry['state'] not in sessions.TERMINAL | {'authorized'}
              or {worker.unit, sessions.BROWSER_PREFIX + sid + '.service'} & resources
              or os.path.lexists(worker.output) or os.path.lexists(worker.record / 'paperclip-lease.sock')):
            raise sessions.SessionError('Paperclip resource ownership or settlement is unconfirmed')
    return targets


def confirmed(state):
    return {'state': 'confirmed', 'mode': state['mode'], 'revision': state['revision']}


def settle_target(target):
    sid, run = target['session_id'], target['run_id']
    journal = sessions.Journal()
    session = sessions.lookup(journal, sid)
    req = session.request()
    if req['agent_id'] != pilot.AGENT or req['project_id'] != target['project_id']:
        raise sessions.SessionError('Paperclip drain target changed')
    marker = sessions.paperclip_run(session)
    if marker is not None:
        if marker['run_id'] != run:
            raise sessions.SessionError('Paperclip drain run changed')
        native = 'native_task_id' in marker
        if not native or sessions.finish_confirmed_native_stop(session, marker) is None:
            if native and sessions.native_host_state(session.record, marker) == 'owner-lost':
                sessions.verify_reaped_stop(session, marker)
            sessions.settle_paperclip(journal, session, run)
    receipt = pilot.read_settlement(run, sid)
    if receipt is None or any(receipt[key] != target[key] for key in FIELDS):
        raise sessions.SessionError('Paperclip drain settlement is unconfirmed')
    pilot.check_settlement_request(receipt, req)


def close_chat(journal, state):
    # Older Core versions cannot read projectless hot records. Keep all
    # terminal evidence and generation uniqueness in the existing archive.
    for sid, entry in list(journal.records.items()):
        if entry['request']['project_id'] is not None:
            continue
        if entry['state'] == 'authorized':
            ended = sessions.stop(journal, sessions.lookup(journal, sid), 'revoked')
            if ended['state'] not in sessions.TERMINAL:
                raise sessions.SessionError('Conversation cleanup is unconfirmed')
        journal.retire(sessions.lookup(journal, sid))
    return {**state, 'mode': 'off', 'targets': [t for t in state['targets'] if t['project_id'] is not None]}


@contextmanager
def operation_lock(deadline):
    while time.monotonic() < deadline:
        with ExitStack() as locks:
            try:
                locks.enter_context(sessions.registry_lock(blocking=False))
            except BlockingIOError:
                time.sleep(.05)
            else:
                yield
                return
    raise sessions.SessionError('Paperclip maintenance timed out')


def change(action, previous_revision, *, verified_installation):
    if action not in ACTIONS:
        raise ValueError('Invalid Paperclip admission action')
    sessions.identifier(previous_revision)
    deadline = time.monotonic() + 18
    with sessions.update_read_lock():
        with operation_lock(deadline):
            verified_installation()
            state = read()
            if state['revision'] != previous_revision:
                raise StaleRevision('Paperclip admission revision changed')
            if action == 'enable':
                if os.path.lexists(OWNER_RECOVERY_WITNESS):
                    raise sessions.SessionError('Paperclip owner recovery is in progress')
                if state['mode'] != 'off' or inventory(sessions.Journal()):
                    raise sessions.SessionError('Paperclip drain is unconfirmed')
                pilot.load_policy()
                opened = {'mode': 'open', 'revision': secrets.token_hex(16), 'targets': []}
                save(opened)
                return confirmed(opened)

            if state['mode'] == 'off':
                journal = sessions.Journal()
                if inventory(journal):
                    raise sessions.SessionError('Unexpected Paperclip work behind a closed fence')
                stopped = close_chat(journal, state)
                if stopped != state:
                    save(stopped)
                sessions.sync_directory(STATE.parent)
                return confirmed(stopped)

            if state['mode'] == 'open':
                state = {'mode': 'draining', 'revision': secrets.token_hex(16), 'targets': None}
                save(state)
            else:
                # A previous rename may have succeeded before its directory sync.
                sessions.sync_directory(STATE.parent)
            live = inventory(sessions.Journal())
            if state['targets'] is None:
                state = {**state, 'targets': live}
                save(state)
            elif any(target not in state['targets'] for target in live):
                raise sessions.SessionError('Unexpected Paperclip run behind the admission fence')

        # Release the shared project lock between exact settlements. The
        # durable fence prevents newly admitted runs, including on retry.
        for target in state['targets']:
            with operation_lock(deadline):
                verified_installation()
                if state != read():
                    raise StaleRevision('Paperclip admission revision changed')
                settle_target(target)

        with operation_lock(deadline):
            verified_installation()
            if state != read():
                raise StaleRevision('Paperclip admission revision changed')
            journal = sessions.Journal()
            if inventory(journal):
                raise sessions.SessionError('Paperclip drain is unconfirmed')
            stopped = close_chat(journal, state)
            save(stopped)
            return confirmed(stopped)
