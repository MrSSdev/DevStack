"""Panel connection to one GitHub App. Network I/O is outside the registry lock."""
import hashlib
import http.client
import json
from pathlib import Path
import re
import secrets
import time

from github_installation import Installation
import github_store as store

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
    return hashlib.sha256(store.encoded(value)).hexdigest()


def read(name, default=None):
    return store.read(ROOT / name, default)


def save(name, value):
    store.save(ROOT / name, value)


def forget(name):
    (ROOT / name).unlink(missing_ok=True)
    store.sync(ROOT)


def account():
    # Deliberately separate from the registration returned by GitHub. A web
    # request cannot promote a restricted acceptance installation to full use.
    configuration = store.read(ACCOUNT, required=True)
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
    require(protected and protected['revision'] == row.get('registration_revision', row['revision'])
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
    return digest([row['revision'], row['identity'], row['boundary'], row['repositories'], row.get('catalogue_epoch')])


def public(row):
    result = dict(state='disconnected', message='GitHub nie jest połączony.',
                  revision='0' * 32, repositories=[])
    if not row or row.get('disconnected'):
        try:
            account()
        except (OSError, KeyError, ValueError, TypeError):
            result.update(configured=False, message='GitHub App wymaga lokalnej konfiguracji właściciela i zakresu repozytoriów.')
        return result
    result.update(revision=row['revision'], state='pending', message='Oczekiwanie na rejestrację w GitHub.')
    if 'registration' not in row:
        return result
    slug = row['registration']['slug']
    require(re.fullmatch('[a-z0-9-]+', slug))
    result.update(app_slug=slug, owner=row['owner'], manage_url='https://github.com/apps/' + slug + '/installations/new',
                  message='Dokończ instalację na GitHub i odśwież listę.')
    if row.get('identity'):
        result['installation_id'] = row['identity'][0]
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
    # Reconnect an intentionally disconnected App without making a second one.
    with store.lock():
        row = read(CONNECTION)
        if row and row.get('disconnected'):
            registration(row)
            require(row['boundary'] == digest(account()))
            del row['disconnected']
            row.update(verified=False, revision=secrets.token_hex(16))
            save(CONNECTION, row)
        else:
            require(not read(REGISTRATION))
            row = None
    if row:
        return refresh()
    return create(data)


def create(data):
    require(set(data) == {'browser'} and re.fullmatch('[0-9a-f]{64}', data['browser']))
    owner, allowed = account()
    state = secrets.token_hex(32)
    with store.lock():
        before = read(CONNECTION)
        require(not read(REGISTRATION))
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
    with store.lock():
        require(read(CONNECTION) == before and time.time() < before['expires'])
        row = dict(owner=before['owner'], revision=secrets.token_hex(16),
                   registration={k: registration[k] for k in ('id', 'slug')},
                   boundary=before['boundary'], repositories={})
        save(REGISTRATION, {'revision': row['revision'], 'app': registration})
        save(CONNECTION, row)
    return public(row)


def refresh():
    before = read(CONNECTION)
    if not before or before.get('disconnected') or 'registration' not in before:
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
    with store.lock():
        if read(CONNECTION) != before:
            return public(read(CONNECTION))
        if verified != before.get('verified') or repositories != before.get('repositories'):
            before['catalogue_epoch'] = secrets.token_hex(16)
        row = {**before, 'repositories': repositories, 'verified': verified,
               'identity': identity, 'checked': int(time.time())}
        save(CONNECTION, row)
    return public(row)


def disconnect(data):
    import github_projects as projects
    require(set(data) == {'revision'})
    with store.lock():
        row = read(CONNECTION)
        require(row and row['revision'] == data['revision'])
        if 'registration' in row:
            # Fence access before retiring any credentials or grants.
            row.setdefault('registration_revision', row['revision'])
            row.update(disconnected=True, verified=False, repositories={}, revision=secrets.token_hex(16))
            save(CONNECTION, row)
        else:
            forget(CONNECTION)
        projects.retire_all()
    return public(None)


def dispatch(data):
    from github_projects import project_api
    op, payload = data['action'], data['payload']
    require(type(payload) is dict)
    if op == 'connect':
        require(set(payload) == {'browser'} and re.fullmatch('[0-9a-f]{64}', payload['browser']))
        return begin(payload)
    if op == 'callback':
        return callback(payload)
    if op == 'disconnect':
        return disconnect(payload)
    if op == 'status' and not payload:
        return refresh()
    return project_api(op, payload)
