"""Panel connection to one GitHub App. Network I/O is outside the registry lock."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import time

from github_installation import Installation
import project_executor_sessions as sessions
from project_isolation_preflight import protected_parents

ROOT = Path('/var/lib/devstack/github-service')
ACCOUNT = Path('/etc/devstack/github-projects.json')
CONNECTION = 'connection.json'
REGISTRATION = 'registration.json'
ORIGIN = 'https://devstack.local'
PERMISSIONS = {'contents': 'write', 'issues': 'write', 'pull_requests': 'write',
               'checks': 'read', 'actions': 'read', 'statuses': 'read'}


def manifest(origin, name):
    return {'name': name, 'url': 'https://github.com/MrSSdev/DevStack',
            'redirect_url': origin + '/api/github/callback',
            'public': False,
            'default_permissions': PERMISSIONS, 'default_events': []}


def convert(code, owner):
    if not re.fullmatch(r'[A-Za-z0-9_-]{8,256}', code):
        raise ValueError('Missing registration code')
    client = http.client.HTTPSConnection('api.github.com', timeout=20)
    try:
        client.request('POST', '/app-manifests/' + code + '/conversions',
                       headers={'User-Agent': 'DevStack-manifest',
                                'Accept': 'application/vnd.github+json'})
        response = client.getresponse()
        if response.status != 201:
            raise ValueError('Registration was not confirmed')
        row = json.loads(response.read(256 * 1024))
    finally:
        client.close()
    if (row['owner']['login'].casefold() != owner.casefold()
            or type(row['id']) is not int or row['id'] < 1
            or not re.fullmatch(r'[a-z0-9-]+', row['slug'])
            or not row['pem'].startswith('-----BEGIN ')):
        raise ValueError('Unexpected registration')
    return {key: row[key] for key in ('id', 'slug', 'pem')}


def require(condition):
    if not condition:
        raise ValueError('Nie potwierdzono operacji GitHub. Odśwież stan połączenia.')


def digest(value):
    return hashlib.sha256(sessions.encoded(value)).hexdigest()


def read(name, default=None):
    try:
        sessions.private_directory(ROOT)
        fd = sessions.private_file(ROOT / name, 1048576)
    except FileNotFoundError:
        return default
    with os.fdopen(fd, 'rb') as stream:
        return json.load(stream)


def save(name, value):
    protected_parents(ROOT)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    sessions.private_directory(ROOT)
    sessions.replace_private(ROOT / name, sessions.encoded(value))


def forget(name):
    sessions.private_directory(ROOT)
    (ROOT / name).unlink(missing_ok=True)
    sessions.sync_directory(ROOT)


def account():
    # Deliberately separate from the registration returned by GitHub. A web
    # request cannot promote a restricted acceptance installation to full use.
    protected_parents(ACCOUNT)
    with os.fdopen(sessions.private_file(ACCOUNT, 16384), 'rb') as stream:
        configuration = json.load(stream)
    owner = configuration['owner']
    require(isinstance(owner, str) and re.fullmatch('[a-zA-Z0-9-]{1,39}', owner))
    if configuration.keys() == {'owner', 'mode'} and configuration['mode'] == 'installation':
        return owner, None
    require(configuration.keys() == {'owner', 'mode', 'repositories'}
            and configuration['mode'] == 'acceptance'
            and type(configuration['repositories']) is dict
            and len(configuration['repositories']) == 2)
    return owner, configuration['repositories']


def registration(row):
    protected = read(REGISTRATION)
    require(protected and protected['revision'] == row['revision']
            and protected['app']['slug'] == row['registration']['slug']
            and protected['app']['id'] == row['registration']['id'])
    return protected['app']


def installation(row):
    owner, allowed = account()
    require(row['boundary'] == digest([owner, allowed]) and row.get('verified')
            and (allowed is None or allowed == row['repositories']))
    require(row.get('identity'))
    return Installation(registration(row), owner, row['repositories'], acceptance=allowed is not None,
                        identity=row['identity'])


def catalogue_revision(row):
    require(row and row.get('verified') and row.get('identity'))
    return digest([row['revision'], row['identity'], row['boundary'], row['repositories']])


def public(row):
    result = dict(state='disconnected', message='GitHub nie jest połączony.',
                  revision='0' * 32, repositories=[])
    if not row:
        try:
            account()
        except sessions.ERRORS:
            result.update(configured=False, message='GitHub App wymaga lokalnej konfiguracji właściciela i zakresu repozytoriów.')
        return result
    result.update(revision=row['revision'], state='pending', message='Oczekiwanie na rejestrację w GitHub.')
    if 'settling' in row:
        result.update(state='unavailable', message='Dostęp GitHub wyłączony. Ponów rozłączenie, aby potwierdzić Stop.')
        return result
    if 'registration' not in row:
        return result
    slug = row['registration']['slug']
    require(re.fullmatch('[a-z0-9-]+', slug))
    result.update(owner=row['owner'], manage_url='https://github.com/apps/' + slug + '/installations/new',
                  message='Dokończ instalację na GitHub i odśwież listę.')
    if row.get('identity'):
        result['manage_url'] = 'https://github.com/settings/installations/' + str(row['identity'][0])
    if row.get('verified'):
        result.update(state='ready', message='Potwierdzono dostęp do repozytoriów.',
                      catalogue_revision=catalogue_revision(row),
                      repositories=[dict(id=value, name=key) for key, value in sorted(row['repositories'].items())])
        if row.get('boundary') == digest([row['owner'], None]):
            result['create_url'] = 'https://github.com/new'
    elif row.get('checked'):
        result.update(state='unavailable', message='Nie potwierdzono instalacji lub zakresu. Sprawdź dostęp na GitHub.')
    return result


def begin(data):
    require(set(data) == {'browser'} and re.fullmatch('[0-9a-f]{64}', data['browser']))
    owner, allowed = account()
    state = secrets.token_hex(32)
    with sessions.registry_lock():
        before = read(CONNECTION)
        require(not before or 'registration' not in before and 'expires' in before and before['expires'] <= time.time())
        row = dict(owner=owner, revision=secrets.token_hex(16), expires=int(time.time()) + 3500,
                   challenge=digest([state, data['browser']]), boundary=digest([owner, allowed]))
        save(CONNECTION, row)
    body = manifest(ORIGIN, 'DevStack-' + secrets.token_hex(6))
    return dict(**public(row), form={'url': 'https://github.com/settings/apps/new?state=' + state,
                                   'manifest': json.dumps(body)})


def callback(data):
    require(set(data) == {'browser', 'state', 'code'} and all(isinstance(v, str) for v in data.values()))
    before = read(CONNECTION)
    require(before and 'registration' not in before and time.time() < before['expires']
            and secrets.compare_digest(before['challenge'], digest([data['state'], data['browser']])))
    registration = convert(data['code'], before['owner'])
    with sessions.registry_lock():
        require(read(CONNECTION) == before and time.time() < before['expires'])
        row = dict(owner=before['owner'], revision=secrets.token_hex(16),
                   registration={k: registration[k] for k in ('id', 'slug')},
                   boundary=before['boundary'], repositories={})
        save(REGISTRATION, {'revision': row['revision'], 'app': registration})
        save(CONNECTION, row)
    return public(row)


def refresh():
    before = read(CONNECTION)
    if not before or 'registration' not in before:
        return public(before)
    identity = before.get('identity')
    try:
        owner, allowed = account()
        require(owner == before['owner'] and digest([owner, allowed]) == before['boundary'])
        client = Installation(registration(before), owner, allowed if allowed is not None else {},
                              acceptance=allowed is not None, identity=identity)
        repositories = client.discover()
        identity = client.identity
        verified = True
    except (OSError, ValueError, RuntimeError, http.client.HTTPException):
        verified = False
        repositories = before['repositories']
    with sessions.registry_lock():
        require(read(CONNECTION) == before)
        row = {**before, 'repositories': repositories, 'verified': verified,
               'identity': identity, 'checked': int(time.time())}
        save(CONNECTION, row)
    return public(row)


def disconnect(data):
    from github_projects import affected, outstanding, settle
    require(set(data) == {'revision'})
    with sessions.registry_lock():
        row = read(CONNECTION)
        require(row and row['revision'] == data['revision'])
        targets = outstanding(row) if 'settling' in row else affected(row['revision'])
        fence = dict(revision=row['revision'], settling=targets)
        save(CONNECTION, fence)
        forget(REGISTRATION)
    settle(targets)
    with sessions.registry_lock():
        require(read(CONNECTION) == fence)
        forget(CONNECTION)
    return public(None)


def dispatch(data):
    from paperclip_admin import require_admin_mode
    try:
        require_admin_mode()
        op = data['action']
        payload = data['payload']
        require(type(payload) is dict)
        if op == 'connect':
            return begin(payload)
        if op == 'callback':
            return callback(payload)
        if op == 'disconnect':
            return disconnect(payload)
        if op == 'status' and not payload:
            return refresh()
        from github_projects import project_api
        return project_api(op, payload)
    except Exception:
        # The payload may contain a single-use conversion code.
        return {'state': 'error', 'message': 'Nie potwierdzono zmiany GitHub. Sprawdź bieżący stan i uprawnienia.'}
