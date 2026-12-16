"""Pure access decisions for the optional GitHub project service.

The controller supplies a fresh protected Native record, a live confirmed
grant and CLOCK_BOOTTIME seconds. It keeps requests and approvals private,
consumes pending requests atomically and retires them on Stop or revocation.
Only the notice ID and expected revision come back from the panel. A revision
detects changes and never authenticates the person making a decision.
"""
from hashlib import sha256
import json
import re

from paperclip_native_lifetime import owner_invocation_id, owner_unit_name
from paperclip_pc01 import uuid


MAX_APPROVAL_SECONDS = 3600
IDENTIFIER = re.compile(r'[0-9a-f]{32}')
REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}/[A-Za-z0-9._-]{1,100}')
SESSION = {'project_id', 'session_id', 'generation', 'profile'}
GRANT = SESSION | {'confirmed', 'boot', 'run_id', 'task_id', 'lease_id',
                   'binding', 'cap_revision', 'policy_revision'}


def _require(condition):
    if not condition:
        raise ValueError('Invalid or stale GitHub project access')


def _identifier(value):
    _require(type(value) is str and IDENTIFIER.fullmatch(value))
    return value


def _repository_id(value):
    # IDs must round-trip exactly through the panel's JSON representation.
    _require(type(value) is int and 0 < value < 2**53)
    return value


def validate_repositories(repositories):
    _require(type(repositories) is dict and repositories)
    names = set()
    for name, key in repositories.items():
        _repository_id(key)
        _require(type(name) is str and REPOSITORY.fullmatch(name)
                 and name.split('/')[1] not in ('.', '..') and not name.lower().endswith('.git')
                 and name.lower() not in names)
        names.add(name.lower())
    _require(len(set(repositories.values())) == len(repositories))
    return repositories


def validate_policy(policy):
    """Return a canonical copy. Absent relationships confer no access."""
    _require(type(policy) is dict and policy.keys() == {'project_id', 'revision', 'repositories'})
    _identifier(policy['project_id'])
    _identifier(policy['revision'])
    _require(type(policy['repositories']) is list)
    rows, names = {}, {}
    for row in policy['repositories']:
        _require(type(row) is dict and row.keys() == {'id', 'name', 'access'})
        key, name = _repository_id(row['id']), row['name']
        _require(type(name) is str and row['access'] in ('read', 'write', 'ask'))
        _require(key not in rows and name not in names)
        rows[key] = row.copy()
        names[name] = key
    if names:
        validate_repositories(names)
    return {**policy, 'repositories': [rows[key] for key in sorted(rows)]}


def _current(policy, record, grant):
    """Check both sides of the binding already verified by the controller.

    record comes from paperclip_native_postdrain.load(). Only the controller
    can confirm the live worker, open gate, mapping, cap and service revision.
    A grant generation can be reused by successive runs within one session.
    """
    policy = validate_policy(policy)
    _require(type(grant) is dict and grant.keys() == GRANT and grant['confirmed'] is True
             and grant['project_id'] == policy['project_id'] and grant['policy_revision'] == policy['revision']
             and grant['profile'] == 'developer' and type(grant['binding']) is str
             and re.fullmatch('[0-9a-f]{64}', grant['binding']))
    for key in ('session_id', 'generation', 'cap_revision'):
        _identifier(grant[key])
    _require(type(record) is dict and type(record.get('schema')) is int and record['schema'] == 1
             and record.get('phase') == 'running' and record.get('snapshotDigest', False) is None
             and record.get('session') == {key: grant[key] for key in SESSION}
             and record.get('boot') == uuid(grant['boot']) and record.get('taskId') == uuid(grant['task_id'])
             and record.get('leaseId') == uuid(grant['lease_id']))
    scope = record.get('scope')
    _require(type(scope) is dict and scope.keys() == {'companyId', 'environmentId', 'agentId', 'issueId', 'runId'}
             and scope['runId'] == grant['run_id'])
    for value in scope.values():
        uuid(value)
    owner, writer = record.get('owner'), record.get('writer')
    _require(type(owner) is list and len(owner) == 2 and owner_unit_name(owner[0]) and owner_invocation_id(owner[1])
             and type(writer) is list and len(writer) == 4 and all(type(v) is int and v > 0 for v in writer)
             and writer[0] > 1)
    return policy


def _time(value):
    _require(type(value) is int and value >= 0)
    return value


def request_write(policy, record, grant, repository_ids, *, now, expires_at, nonce):
    """Bind one request to its exact run and set of ask-mode repositories.

    The controller generates a new 32-hex nonce for each new request, even
    if another request had the same scope in the same second.
    """
    policy = _current(policy, record, grant)
    _require(_time(now) < _time(expires_at) <= now + MAX_APPROVAL_SECONDS)
    _require(type(repository_ids) is list and repository_ids)
    ids = sorted(_repository_id(value) for value in repository_ids)
    ask = {row['id'] for row in policy['repositories'] if row['access'] == 'ask'}
    _require(len(set(ids)) == len(ids) and set(ids) <= ask)
    request = {'repository_ids': ids, 'created_at': now, 'expires_at': expires_at, 'nonce': _identifier(nonce)}
    data = json.dumps(['github-write-v1', policy, record, grant, request], sort_keys=True, allow_nan=False)
    revision = sha256(data.encode()).hexdigest()
    return {**request, 'id': 'op-' + revision[:32], 'revision': revision}


def verify_request(policy, record, grant, request, *, now, revision):
    """Return the reviewed IDs after checking current state and the panel revision."""
    _require(type(request) is dict and type(revision) is str and revision == request.get('revision'))
    expected = request_write(policy, record, grant, request.get('repository_ids'),
                             now=request.get('created_at'), expires_at=request.get('expires_at'),
                             nonce=request.get('nonce'))
    _require(request == expected and expected['created_at'] <= _time(now) < expected['expires_at'])
    return expected['repository_ids']


def approve(policy, record, grant, request, *, now, revision):
    """Called on an explicit owner decision for the current pending request."""
    ids = verify_request(policy, record, grant, request, now=now, revision=revision)
    return {'request': {**request, 'repository_ids': ids}, 'approved_at': now}


def decide(policy, record, grant, repository_id, *, write, now, approval=None):
    """Only 'allow' permits use. 'ask' requires a separate owner decision."""
    try:
        current = _current(policy, record, grant)
        _time(now)
        _repository_id(repository_id)
        _require(type(write) is bool)
        access = next((row['access'] for row in current['repositories'] if row['id'] == repository_id), None)
        _require(access is not None)
        if not write:
            return 'allow'
        if approval is None:
            return {'read': 'deny', 'write': 'allow', 'ask': 'ask'}[access]
        _require(type(approval) is dict and approval.keys() == {'request', 'approved_at'} and access == 'ask')
        request = approval['request']
        _require(type(request) is dict)
        ids = verify_request(current, record, grant, request, now=now, revision=request.get('revision'))
        _require(request['created_at'] <= _time(approval['approved_at']) <= now and repository_id in ids)
        return 'allow'
    except (ValueError, TypeError):
        return 'deny'
