"""Canonical repository assignments. Missing rights confer no access."""
import re

IDENTIFIER = re.compile(r'[0-9a-f]{32}')
REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}/[A-Za-z0-9._-]{1,100}')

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
