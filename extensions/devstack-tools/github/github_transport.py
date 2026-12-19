"""Classify one request against the live, trusted project repository map.

The caller owns transport, GitHub identity verification and authorization for
the returned repository ID. Forward exactly this method and origin-form target
with server-selected headers. Never forward a client credential, method override
or redirect. Git packet bodies and release assets are opaque.
"""
from dataclasses import dataclass
import json
import re
from urllib.parse import unquote_plus


@dataclass(frozen=True)
class Route:
    repo_id: int
    write: bool


def _require(condition):
    if not condition:
        raise ValueError('Unapproved GitHub request')


def _repository(owner, name, repos):
    _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}', owner)
             and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name)
             and name not in ('.', '..') and not name.lower().endswith('.git'))
    key = f'{owner}/{name}'.lower()
    matches = [value for path, value in repos.items()
               if isinstance(path, str) and path.isascii() and path.lower() == key]
    _require(len(matches) == 1 and type(matches[0]) is int and 0 < matches[0] < 2**53
             and sum(value == matches[0] for value in repos.values()) == 1)
    return matches[0]


def _git(method, path, query, repos):
    match = re.fullmatch(r'/([^/]+)/([^/]+)/(info/refs|git-upload-pack|git-receive-pack)', path)
    _require(match)
    owner, name, service = match.groups()
    repo_id = _repository(owner, name.removesuffix('.git'), repos)
    if service == 'info/refs':
        _require(method == 'GET' and query in ('service=git-upload-pack', 'service=git-receive-pack'))
        return Route(repo_id, query == 'service=git-receive-pack')
    _require(method == 'POST' and not query)
    return Route(repo_id, service == 'git-receive-pack')


def _parameters(query, allowed):
    values = {}
    if query:
        for field in query.split('&'):
            key, _, raw = field.partition('=')
            _require(key in allowed and key not in values and raw
                     and not re.search(r'%(?![a-fA-F0-9]{2})|[;?]', raw))
            value = unquote_plus(raw, errors='strict')
            _require(value.isprintable() and not set(value).intersection('\\&#;%'))
            values[key] = value
    return values


_NUMBER = r'[1-9][0-9]{0,19}'
_NAME = r'[a-zA-Z0-9._~+@-]+'
_PATH = rf'{_NAME}(?:/{_NAME})*'
_WORKFLOW = rf'(?:{_NUMBER}|{_NAME}\.ya?ml)'
_RUN = rf'actions/runs/{_NUMBER}'
_PR = rf'pulls/{_NUMBER}'
_ISSUE = rf'issues/{_NUMBER}'
_REF = rf'git/refs/(?:heads|tags)/{_PATH}'

# Explicit resource families. A prefix such as /actions or /git would also
# admit unrelated settings and endpoints with different authority.
_READ = (
    r'', r'branches', r'tags', r'readme', rf'branches/{_NAME}',
    rf'contents(?:/{_PATH})?', rf'compare/{_PATH}',
    rf'commits(?:/{_NAME}(?:/(?:check-runs|check-suites|comments|pulls|status|statuses|branches-where-head))?)?',
    rf'git/(?:ref|refs|matching-refs)/{_PATH}', r'git/refs',
    rf'git/(?:commits|blobs|tags|trees)/{_NAME}', rf'statuses/{_NAME}',
    rf'check-runs/{_NUMBER}(?:/annotations)?', rf'check-suites/{_NUMBER}(?:/check-runs)?',
    rf'labels(?:/{_NAME})?', rf'milestones(?:/{_NUMBER}(?:/labels)?)?', r'assignees',
    rf'issues(?:/events(?:/{_NUMBER})?|/comments(?:/{_NUMBER})?)?',
    rf'{_ISSUE}(?:/comments|/events|/timeline|/labels|/reactions)?',
    rf'pulls(?:/comments(?:/{_NUMBER})?)?', rf'{_PR}(?:/comments|/commits|/files|/merge|/requested_reviewers)?',
    rf'{_PR}/reviews(?:/{_NUMBER}(?:/comments)?)?',
    rf'actions/workflows(?:/{_WORKFLOW}(?:/runs)?)?', r'actions/runs',
    rf'{_RUN}(?:/attempts/{_NUMBER})?(?:/jobs|/logs|/artifacts)?',
    rf'actions/jobs/{_NUMBER}(?:/logs)?', rf'actions/artifacts(?:/{_NUMBER}(?:/zip)?)?',
    rf'releases(?:/latest|/tags/{_PATH}|/{_NUMBER}(?:/assets)?|/assets/{_NUMBER})?',
)
_FILTERS = frozenset('page per_page state sort direction since until labels assignee creator mentioned milestone '
                     'head base sha ref path author committer recursive protected status filter check_name '
                     'app_id actor branch event created exclude_pull_requests check_suite_id head_sha name'.split())

# Check resource/method combinations and top-level parameters. Leave data,
# Git objects, review contents and all branch rules to the official API.
_WRITE = (
    ('POST', 'issues', 'title body assignee assignees milestone labels type'),
    ('PATCH', _ISSUE, 'title body assignee assignees milestone labels type state state_reason'),
    ('POST', rf'{_ISSUE}/comments', 'body'),
    ('PATCH', rf'(?:issues|pulls)/comments/{_NUMBER}', 'body'),
    ('DELETE', rf'(?:issues|pulls)/comments/{_NUMBER}', ''),
    ('POST PUT', rf'{_ISSUE}/labels', 'labels'),
    ('DELETE', rf'{_ISSUE}/labels(?:/{_NAME})?', ''),
    ('POST DELETE', rf'{_ISSUE}/assignees', 'assignees'),
    ('POST', 'pulls', 'title head base body draft issue maintainer_can_modify'),
    ('PATCH', _PR, 'title body state base maintainer_can_modify'),
    ('POST DELETE', rf'{_PR}/requested_reviewers', 'reviewers team_reviewers'),
    ('POST', rf'{_PR}/reviews', 'commit_id body event comments'),
    ('PUT', rf'{_PR}/reviews/{_NUMBER}', 'body'),
    ('DELETE', rf'{_PR}/reviews/{_NUMBER}', ''),
    ('POST', rf'{_PR}/reviews/{_NUMBER}/events', 'body event'),
    ('POST', rf'{_PR}/comments', 'body commit_id path position side line start_line start_side in_reply_to subject_type'),
    ('POST', rf'{_PR}/comments/{_NUMBER}/replies', 'body'),
    ('PUT', rf'{_PR}/merge', 'commit_title commit_message sha merge_method'),
    ('POST', rf'{_RUN}/(?:rerun|rerun-failed-jobs)|actions/jobs/{_NUMBER}/rerun', 'enable_debug_logging'),
    ('POST', rf'{_RUN}/cancel', ''),
    ('POST', rf'actions/workflows/{_WORKFLOW}/dispatches', 'ref inputs'),
    ('POST', 'releases/generate-notes', 'tag_name target_commitish previous_tag_name configuration_file_path'),
    ('POST', 'releases', 'tag_name target_commitish name body draft prerelease generate_release_notes make_latest'),
    ('PATCH', rf'releases/{_NUMBER}', 'tag_name target_commitish name body draft prerelease make_latest'),
    ('PATCH', rf'releases/assets/{_NUMBER}', 'name label'),
    ('DELETE', rf'releases/(?:assets/)?{_NUMBER}', ''),
    ('POST', 'git/tags', 'tag message object type tagger'),
    ('POST', 'git/refs', 'ref sha'),
    ('PATCH', _REF, 'sha force'),
    ('DELETE', _REF, ''),
    ('POST', 'git/blobs', 'content encoding'),
    ('POST', 'git/trees', 'tree base_tree'),
    ('POST', 'git/commits', 'message tree parents author committer signature'),
    ('PUT DELETE', rf'contents/{_PATH}', 'message content sha branch author committer'),
)


def _unique(items):
    fields = dict(items)
    _require(len(fields) == len(items))
    return fields


def _write(method, resource, body):
    for methods, pattern, fields in _WRITE:
        if method in methods.split() and re.fullmatch(pattern, resource):
            try:
                data = json.loads(body.decode('utf-8'), object_pairs_hook=_unique,
                                  parse_constant=lambda _: _require(False)) if body else {}
            except (RecursionError, ValueError):
                raise ValueError('Invalid GitHub JSON') from None
            _require(isinstance(data, dict) and data.keys() <= set(fields.split()))
            # A fork-qualified head is a different repository. No cross-repo
            # selection through head_repo, and no branch update in a fork.
            for key in ('head', 'base', 'branch', 'ref'):
                if key in data:
                    value = data[key]
                    _require(isinstance(value, str) and value.isprintable() and ':' not in value)
            if resource == 'git/refs':
                _require(data.get('ref', '').startswith(('refs/heads/', 'refs/tags/')))
            return
    raise ValueError('Unapproved GitHub operation')


def classify(host: str, method: str, target: str, body: bytes, repos: dict[str, int]) -> Route:
    """Return repository ID and required access. Unknown or ambiguous requests fail closed."""
    _require(isinstance(repos, dict) and repos and isinstance(body, bytes)
             and isinstance(target, str) and 0 < len(target) <= 8192
             and re.fullmatch(r'[!-~]+', target) and '#' not in target and '\\' not in target
             and method in ('GET', 'HEAD', 'POST', 'PATCH', 'PUT', 'DELETE'))
    read = method in ('GET', 'HEAD')
    _require(not (read and body))
    path, separator, query = target.partition('?')
    _require(not separator or query)
    if host == 'github.com':
        return _git(method, path, query, repos)
    _require(host in ('api.github.com', 'uploads.github.com'))
    parts = path.split('/')
    _require(len(parts) >= 4 and parts[:2] == ['', 'repos']
             and all(part not in ('', '.', '..') for part in parts[2:]))
    repo_id = _repository(parts[2], parts[3], repos)
    resource = '/'.join(parts[4:])
    if host == 'uploads.github.com':
        _require(method == 'POST' and re.fullmatch(rf'releases/{_NUMBER}/assets', resource))
        params = _parameters(query, {'name', 'label'})
        _require('name' in params and '/' not in params['name'])
    elif read:
        _require(any(re.fullmatch(pattern, resource) for pattern in _READ))
        _parameters(query, _FILTERS)
    else:
        _require(not query)
        _write(method, resource, body)
    return Route(repo_id, not read)
