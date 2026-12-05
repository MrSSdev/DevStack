"""Protected Paperclip ceilings. Callers hold the controller registry lock."""

import os
import secrets

import project_executor_sessions as sessions
from project_pilot import registered


PROFILES = {'none': 0, 'read-only': 1, 'developer': 2}
INITIAL_REVISION = '0' * 32
INITIAL = {'profile': 'none', 'revision': INITIAL_REVISION}


class StaleRevision(ValueError):
    pass


def state_directory():
    return sessions.SESSION_STATE / 'paperclip-project-caps'


def state_path(project, suffix):
    return state_directory() / (sessions.identifier(project) + suffix)


def read_record(path):
    from paperclip_pc01 import json_object

    try:
        sessions.private_directory(path.parent)
        fd = sessions.private_file(path, 1024)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        return json_object(stream.read(1025))


def valid_cap(cap):
    if (not isinstance(cap, dict) or set(cap) != {'profile', 'revision'}
            or not isinstance(cap['profile'], str) or cap['profile'] not in PROFILES):
        raise ValueError('Invalid protected Paperclip project cap')
    sessions.identifier(cap['revision'])
    if cap['revision'] == INITIAL_REVISION and cap != INITIAL:
        raise ValueError('Invalid initial Paperclip project cap')
    return cap


def records(project):
    current = read_record(state_path(project, '.json'))
    current = INITIAL.copy() if current is None else valid_cap(current)
    intent = read_record(state_path(project, '.pending'))
    if intent is not None:
        if not isinstance(intent, dict) or set(intent) != {'before', 'after'}:
            raise ValueError('Invalid pending Paperclip project cap')
        before, after = valid_cap(intent['before']), valid_cap(intent['after'])
        if (current not in (before, after) or before['profile'] == after['profile']
                or before['revision'] == after['revision'] or after['revision'] == INITIAL_REVISION):
            raise ValueError('Paperclip project cap requires administrator recovery')
    return current, intent


def read(project):
    current, intent = records(project)
    return {**current, 'draining': intent is not None}


def allows(cap, profile, *, revision=None):
    return (not cap['draining'] and profile in ('read-only', 'developer')
            and (revision is None or cap['revision'] == revision)
            and PROFILES[profile] <= PROFILES[cap['profile']])


def allows_running(project, profile):
    current, intent = records(project)
    maximum = PROFILES[current['profile']]
    if intent is not None:
        maximum = min(PROFILES[intent['before']['profile']], PROFILES[intent['after']['profile']])
    return PROFILES[profile] <= maximum


def require_project(project, *, allow_previous):
    from paperclip_pc01 import CHECKOUTS, load_policy

    spec, _, _ = registered(None, project_id=project)
    if not spec['isolated'] or spec['slug'] not in CHECKOUTS:
        raise ValueError('Paperclip project requires a registered isolated checkout')
    if allow_previous:
        # A saved scope can be narrowed even if its adapter mapping has disappeared.
        return
    if project not in load_policy()['projects'].values():
        raise ValueError('Project is outside the managed Paperclip mapping')


def prepare(project, intent):
    directory = state_directory()
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    sessions.private_directory(directory.parent)
    directory.mkdir(mode=0o700, exist_ok=True)
    sessions.private_directory(directory)
    sessions.sync_directory(directory.parent)
    path = state_path(project, '.pending')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    # Keep even an invalid or partial fence on failure. It must never be
    # interpreted as an absent transaction or guessed at on a later retry.
    with os.fdopen(fd, 'wb') as stream:
        sessions.sync_directory(directory)
        stream.write(sessions.encoded(intent))
        stream.flush()
        os.fsync(stream.fileno())


def drain(project, profile):
    from paperclip_pc01 import MANAGED_GRANT_AGENTS

    journal = sessions.Journal()
    with sessions.permit_lock():
        affected = set()
        for entry in journal.records.values():
            req = entry['request']
            if (req['project_id'] == project and req['agent_id'] in MANAGED_GRANT_AGENTS
                    and req['profile'] in ('read-only', 'developer') and entry['state'] not in sessions.TERMINAL
                    and PROFILES[req['profile']] > PROFILES[profile]):
                affected.add(req['agent_id'])
        for agent in sorted(MANAGED_GRANT_AGENTS):
            permit = sessions.read_permit(sessions.permit_path(project, agent))
            if permit is not None and PROFILES[permit['request']['profile']] > PROFILES[profile]:
                affected.add(agent)
        for agent in sorted(affected):
            sessions.revoke_agent(journal, project, agent)
            if sessions.read_permit(sessions.permit_path(project, agent)) is not None:
                raise sessions.SessionError('Paperclip project grant withdrawal is unconfirmed')
        sessions.require_tracked_resources(journal, project_id=project)


def set_cap(project, expected_revision, profile):
    sessions.identifier(expected_revision)
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError('Invalid Paperclip project cap profile')
    current, intent = records(project)
    if intent is None and current['revision'] != expected_revision:
        raise StaleRevision('Paperclip project cap revision changed')
    if intent is not None and (expected_revision not in (intent['before']['revision'], current['revision'])
                               or intent['after']['profile'] != profile):
        raise StaleRevision('Paperclip project cap requires the pending change to finish')
    require_project(project, allow_previous=profile == 'none' and (current != INITIAL or intent is not None))
    if intent is None:
        if current['profile'] == profile:
            return {'state': 'confirmed', 'project_id': project, 'cap': current, 'drain': 'not_required'}
        after = {'profile': profile, 'revision': secrets.token_hex(16)}
        intent = {'before': current, 'after': after}
        prepare(project, intent)
    else:
        # A previous attempt may have returned after writing the whole intent
        # but before its file or directory fsync. Make it durable before drain.
        fd = sessions.private_file(state_path(project, '.pending'), 1024)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        sessions.sync_directory(state_directory())
    after = intent['after']
    reduced = PROFILES[profile] < PROFILES[intent['before']['profile']]
    if reduced:
        drain(project, profile)
    directory = state_directory()
    sessions.replace_private(state_path(project, '.json'), sessions.encoded(after),
                             scratch='.' + project + '.cap-tmp')
    state_path(project, '.pending').unlink()
    sessions.sync_directory(directory)
    return {'state': 'confirmed', 'project_id': project, 'cap': after,
            'drain': 'confirmed' if reduced else 'not_required'}
