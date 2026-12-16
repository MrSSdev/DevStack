"""Single-repository GitHub App credentials for the trusted project service.

Only the service may call token(), after authorization and just before sending
the operation. Neither the registration nor the result belongs in a project.
"""
import base64
from contextlib import closing, contextmanager
from datetime import datetime
import http.client
import json
import os
import re
import subprocess
import time


_MAX_RESPONSE = 256 * 1024
_PAGE_SIZE = 100


class InstallationError(RuntimeError):
    """Errors never include a GitHub response, headers or signing material."""


def _require(ok, stage):
    if not ok:
        raise InstallationError(f'GitHub App: {stage}')


def _id(value):
    return type(value) is int and 0 < value < 2**53


def _name(value, owner):
    if not isinstance(value, str) or not value.startswith(owner + '/'):
        return False
    name = value.split('/', 1)[1]
    return (re.fullmatch(r'[A-Za-z0-9._-]{1,100}', name) and name not in ('.', '..')
            and not name.lower().endswith('.git'))


def _permissions(write):
    level = 'write' if write else 'read'
    return {'contents': level, 'issues': level, 'pull_requests': level,
            'checks': 'read', 'actions': 'read', 'statuses': 'read', 'metadata': 'read'}


def _encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=')


def _jwt(app_id, pem):
    now = int(time.time())
    claims = {'iss': str(app_id), 'iat': now - 60, 'exp': now + 300}
    message = _encode(b'{"alg":"RS256","typ":"JWT"}') + b'.' + _encode(json.dumps(claims).encode())
    try:
        # Feed the small unsigned message on a separate pipe. The key goes
        # directly to OpenSSL on stdin, never through argv, environment or disk.
        source, sink = os.pipe()
        with os.fdopen(source, 'rb'):
            with os.fdopen(sink, 'wb') as pipe:
                pipe.write(message)
            signed = subprocess.run(
                ['/usr/bin/openssl', 'dgst', '-sha256', '-sign', '/dev/stdin',
                 '-passin', 'pass:', f'/proc/self/fd/{source}'],
                input=pem, pass_fds=(source,), env={'LC_ALL': 'C'}, timeout=5,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    except (OSError, subprocess.SubprocessError):
        raise InstallationError('GitHub App: signing failed') from None
    _require(len(signed.stdout) >= 256, 'invalid signature')
    return (message + b'.' + _encode(signed.stdout)).decode('ascii')


def _unique(items):
    data = dict(items)
    _require(len(data) == len(items), 'ambiguous response')
    return data


def _request(method, path, credential, status, body=None, *, catalog_page=False):
    headers = {'User-Agent': 'DevStack-GitHub', 'Accept': 'application/vnd.github+json',
               'X-GitHub-Api-Version': '2026-03-10', 'Authorization': 'Bearer ' + credential}
    if body is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(body).encode()
    try:
        with closing(http.client.HTTPSConnection('api.github.com', timeout=10)) as client:
            client.request(method, path, body=body, headers=headers)
            response = client.getresponse()
            _require(response.status == status, f'{method} refused (HTTP {response.status})')
            if status == 204:
                return
            _require(catalog_page or not response.getheader('Link'), 'unexpected pagination')
            limit = 4 * 1024 * 1024 if catalog_page else _MAX_RESPONSE
            raw = response.read(limit + 1)
            _require(len(raw) <= limit and response.length in (None, 0), 'incomplete response')
            return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise InstallationError(f'GitHub App: {method} not confirmed') from None


def _valid_expiry(value):
    try:
        expires = datetime.strptime(value, '%Y-%m-%dT%H:%M:%S%z').timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return False
    return 0 < expires - time.time() <= 3660


def _credential(result):
    _require(isinstance(result, dict) and isinstance(result.get('token'), str)
             and re.fullmatch(r'[!-~]{1,4096}', result['token']), 'missing credential')
    return result['token']


def _check_scope(result, permissions, selection):
    _require(result.get('permissions') == permissions and result.get('repository_selection') == selection
             and _valid_expiry(result.get('expires_at')), 'token scope not confirmed')


class Installation:
    def __init__(self, registration: dict, owner: str, repositories: dict[str, int], *, acceptance=True, identity=None):
        _require(isinstance(registration, dict) and set(registration) == {'id', 'slug', 'pem'}
                 and _id(registration['id']) and isinstance(registration['slug'], str)
                 and re.fullmatch('[a-z0-9-]+', registration['slug'])
                 and isinstance(registration['pem'], str) and registration['pem'].isascii()
                 and re.match(r'-----BEGIN (?:RSA )?PRIVATE KEY-----\r?\n', registration['pem'])
                 and len(registration['pem']) <= 16 * 1024, 'invalid registration')
        _require(isinstance(owner, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}', owner)
                 and type(acceptance) is bool and isinstance(repositories, dict)
                 and (not acceptance or len(repositories) == 2)
                 and all(_name(name, owner) and _id(key) for name, key in repositories.items())
                 and len({name.lower() for name in repositories}) == len(repositories)
                 and len(set(repositories.values())) == len(repositories), 'invalid repositories')
        self._owner = owner
        self._acceptance = acceptance
        self._app_id = registration['id']
        self._slug = registration['slug']
        self._pem = registration['pem'].encode('ascii')
        self._names = {value: name for name, value in repositories.items()}
        _require(identity is None or type(identity) is list and len(identity) == 2 and all(map(_id, identity)),
                 'invalid installation identity')
        self.identity = identity

    def _installation(self, jwt):
        rows = _request('GET', '/app/installations', jwt, 200)
        _require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
                 'expected one installation')
        row = rows[0]
        account = row.get('account')
        _require(_id(row.get('id')) and _id(row.get('app_id')) and row['app_id'] == self._app_id
                 and row.get('app_slug') == self._slug
                 and row.get('repository_selection') in (('selected',) if self._acceptance else ('selected', 'all'))
                 and row.get('suspended_at', False) is None and row.get('suspended_by') is None
                 and row.get('permissions') == _permissions(True)
                 and isinstance(account, dict) and account.get('login') == self._owner
                 and _id(account.get('id')) and _id(row.get('target_id')) and row['target_id'] == account['id']
                 and account.get('type') in ('User', 'Organization') and row.get('target_type') == account['type'],
                 'installation not confirmed')
        identity = [row['id'], account['id']]
        _require(self.identity is None or self.identity == identity, 'installation changed')
        self.identity = identity
        return identity[0], identity[1], row['repository_selection']

    def _identity(self, repo, owner_id):
        _require(isinstance(repo, dict) and _id(repo.get('id')) and _name(repo.get('full_name'), self._owner)
                 and type(repo.get('private')) is bool, 'invalid repository')
        owner = repo.get('owner')
        _require(isinstance(owner, dict) and owner.get('login') == self._owner
                 and _id(owner.get('id')) and owner['id'] == owner_id, 'repository owner not confirmed')
        if self._acceptance:
            _require(repo['private'] and repo.get('visibility', 'private') == 'private',
                     'expected private repository')
        return repo['full_name'], repo['id']

    def _repository(self, rows, repo_id, owner_id):
        _require(isinstance(rows, list) and len(rows) == 1
                 and self._identity(rows[0], owner_id) == (self._names[repo_id], repo_id),
                 'repository not confirmed')

    @classmethod
    def catalog(cls, registration: dict, owner: str, allowed: dict[str, int] | None) -> dict[str, int]:
        """Only explicit None opts into the installation's metadata catalog.

        A configured acceptance list never requests an installation-wide token.
        Returned names and IDs are discovery data, not a project grant.
        """
        client = cls(registration, owner, allowed if allowed is not None else {}, acceptance=allowed is not None)
        return client.discover()

    def discover(self):
        if self._acceptance:
            self.verify()
            return {name: key for key, name in self._names.items()}

        jwt = _jwt(self._app_id, self._pem)
        installation_id, owner_id, selection = self._installation(jwt)
        permissions = {'metadata': 'read'}
        result = _request('POST', f'/app/installations/{installation_id}/access_tokens', jwt, 201,
                          {'permissions': permissions})
        token = _credential(result)
        try:
            _check_scope(result, permissions, selection)
            return self._pages(token, owner_id)
        finally:
            _request('DELETE', '/installation/token', token, 204)

    def _pages(self, token, owner_id):
        catalog, names, ids = {}, set(), set()
        total, page = None, 1
        while True:
            # Never follow a server-supplied link or add public search results.
            path = f'/installation/repositories?per_page={_PAGE_SIZE}&page={page}'
            data = _request('GET', path, token, 200, catalog_page=True)
            _require(isinstance(data, dict) and type(data.get('total_count')) is int
                     and 0 <= data['total_count'] < 2**53 and isinstance(data.get('repositories'), list)
                     and total in (None, data['total_count']), 'invalid catalog page')
            total = data['total_count']
            _require(len(data['repositories']) == min(_PAGE_SIZE, total - len(catalog)),
                     'incomplete catalog')
            for repo in data['repositories']:
                name, key = self._identity(repo, owner_id)
                _require(name.lower() not in names and key not in ids, 'ambiguous catalog')
                names.add(name.lower())
                ids.add(key)
                catalog[name] = key
            if len(catalog) == total:
                return catalog
            page += 1

    def verify(self):
        """Check configured repositories separately with read-only tokens.

        GitHub's installation list reports 'selected', not the selected IDs.
        A scoped token cannot prove absence of a third selection on GitHub.
        Acceptance mode never requests a broader token and rejects any third ID.
        """
        _require(self._names, 'no repositories to verify')
        for repo_id in self._names:
            with self.token(repo_id, write=False):
                pass

    @contextmanager
    def token(self, repo_id: int, *, write: bool):
        """Check a fresh credential for one operation, then revoke it."""
        _require(_id(repo_id) and repo_id in self._names and type(write) is bool,
                 'unknown repository or access')
        jwt = _jwt(self._app_id, self._pem)
        installation_id, owner_id, _ = self._installation(jwt)
        permissions = _permissions(write)
        result = _request('POST', f'/app/installations/{installation_id}/access_tokens', jwt, 201,
                          {'repository_ids': [repo_id], 'permissions': permissions})
        token = _credential(result)
        try:
            _check_scope(result, permissions, 'selected')
            if 'repositories' in result:
                self._repository(result['repositories'], repo_id, owner_id)
            check = _request('GET', '/installation/repositories', token, 200)
            _require(isinstance(check, dict) and _id(check.get('total_count'))
                     and check['total_count'] == 1, 'token scope not confirmed')
            self._repository(check.get('repositories'), repo_id, owner_id)
            yield token
        finally:
            _request('DELETE', '/installation/token', token, 204)
