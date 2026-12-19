"""One private capability per registered project, independent of the client."""
from dataclasses import dataclass
import re
import secrets
import time

from github_access import IDENTIFIER, validate_policy
import github_connection as conn
from github_connection import digest, require
import github_store as store

SLUG = re.compile('[a-z][a-z0-9-]{1,39}')
TTL = 900


def clock():
    return int(time.clock_gettime(time.CLOCK_BOOTTIME))


def credential(key):
    require(isinstance(key, str) and IDENTIFIER.fullmatch(key))
    return store.ROOT / 'clients' / (key + '.json')


def retire(key):
    credential(key).unlink(missing_ok=True)
    for suffix in ('.policy', '.decisions'):
        conn.forget(key + suffix)


def retire_all():
    for path in (store.ROOT / 'clients').glob('*.json'):
        if IDENTIFIER.fullmatch(path.stem):
            retire(path.stem)
    for pattern in ('*.policy', '*.decisions'):
        for path in store.ROOT.glob(pattern):
            if IDENTIFIER.fullmatch(path.stem):
                retire(path.stem)


@dataclass
class Project:
    slug: str
    key: str
    connection: dict
    assignment: dict
    seal: str | None

    @property
    def policy(self):
        return self.assignment['policy']

    @property
    def revision(self):
        return digest([self.key, self.seal, self.assignment, self.connection.get('revision'),
                       self.connection.get('verified'), self.connection.get('catalogue_epoch'),
                       self.connection.get('repositories')])

    @property
    def current(self):
        return bool(self.seal and self.assignment.get('seal') == self.seal)

    def repositories(self):
        require(self.current and self.policy['repositories'])
        repos = {r['name']: r['id'] for r in self.policy['repositories']}
        require(repos.items() <= self.connection['repositories'].items())
        return repos


def project(slug):
    require(isinstance(slug, str) and SLUG.fullmatch(slug))
    registry = store.read(store.REGISTRY, required=True)
    registered = registry[slug]
    key = registered['project_id']
    require(sum(r.get('project_id') == key for r in registry.values()) == 1)
    credential(key)  # strict filename validation
    assignment = conn.read(key + '.policy') or {
        'policy': dict(project_id=key, revision='0' * 32, repositories=[])}
    require(validate_policy(assignment['policy'])['project_id'] == key)
    row = conn.read(conn.CONNECTION) or {}
    seal = None
    if row.get('verified') and not row.get('disconnected') and registered.get('engine_status', 'ready') == 'ready':
        try:
            root = store.Path(store.read(store.CONFIG, required=True)['projects_dir']) / slug
            require(str(root) == registered['path'] and root.is_dir() and root.resolve(strict=True) == root)
            info = root.stat()
            require(row['boundary'] == digest(conn.account()))
            seal = digest([key, slug, str(root), info.st_dev, info.st_ino, row['revision'],
                           row['identity'], row['boundary']])
        except (KeyError, OSError, TypeError, ValueError):
            pass  # The operator can still withdraw a stale assignment.
    return Project(slug, key, row, assignment, seal)


def selected(rows, names, key, revision):
    require(type(rows) is list and len(rows) <= 256)
    require(all(type(r) is dict and r.keys() == {'id', 'access'} and type(r['id']) is int for r in rows))
    return validate_policy(dict(project_id=key, revision=revision,
                           repositories=[dict(**r, name=names[r['id']]) for r in rows]))


def validate_creation(choice):
    require(type(choice) is dict and choice.keys() == {'revision', 'repositories'} and choice['repositories'])
    row = conn.read(conn.CONNECTION)
    require(choice['revision'] == conn.catalogue_revision(row) and row['boundary'] == digest(conn.account()))
    selected(choice['repositories'], {v: k for k, v in row['repositories'].items()}, '0'*32, '0'*32)


def save_policy(ctx, data):
    require(data.keys() == {'slug', 'revision', 'repositories'} and ctx.revision == data['revision'])
    rows = data['repositories']
    if not rows:
        require(rows == [])
        retire(ctx.key)
        return
    require(ctx.seal and (not ctx.policy['repositories'] or ctx.current))
    names = {v: k for k, v in ctx.connection['repositories'].items()}
    prior = {r['id']: r['name'] for r in ctx.policy['repositories']}
    policy = selected(rows, names, ctx.key, secrets.token_hex(16))
    require(all(prior.get(r['id'], r['name']) == r['name'] for r in policy['repositories']))
    require(policy['repositories'] != ctx.policy['repositories'])
    secret = secrets.token_hex(32)
    # A partial update always fails closed. Never reuse a previous credential.
    credential(ctx.key).unlink(missing_ok=True)
    conn.save(ctx.key + '.policy', dict(policy=policy, seal=ctx.seal, slug=ctx.slug, verifier=digest(secret)))
    conn.forget(ctx.key + '.decisions')
    store.save(credential(ctx.key), dict(project=ctx.key, secret=secret))


def epoch():
    return store.read(store.RUNTIME / 'epoch', required=True)['generation']


def decisions(ctx):
    state = conn.read(ctx.key + '.decisions', {})
    now = clock()
    generation = epoch()
    return {k: v for k, v in state.items() if v['generation'] == generation
            and v['scope'] == ctx.revision and v['created'] <= now < v['until']}


def request_write(ctx, repo_id):
    entries = decisions(ctx)
    old = entries.get(str(repo_id))
    if not old:
        now = clock()
        revision = secrets.token_hex(32)
        old = dict(state='pending', revision=revision, id='op-' + revision[:32],
                   scope=ctx.revision, generation=epoch(), created=now, until=now + TTL,
                   stamp=int(time.time()))
        entries[str(repo_id)] = old
        conn.save(ctx.key + '.decisions', entries)
    if old['state'] == 'pending':
        raise PermissionError('DEVSTACK AWAITING APPROVAL')
    if old['state'] != 'approved':
        raise PermissionError
    return old['revision']


def pending(ctx):
    if not ctx.current or not ctx.policy['repositories']:
        return []
    names = {str(v): k for k, v in ctx.repositories().items()}
    result = []
    for key, entry in decisions(ctx).items():
        if entry['state'] == 'pending' and key in names:
            result.append(dict(id=entry['id'], revision=entry['revision'],
                context=ctx.policy['revision'][:12], expires_in=entry['until'] - clock(),
                repositories=[names[key]], stamp=entry['stamp']))
    return sorted(result, key=lambda x: x['stamp'])


def reply(ctx, data):
    require(data.keys() == {'slug', 'id', 'revision', 'allow'} and type(data['allow']) is bool)
    require(ctx.current)
    ctx.repositories()
    entries = decisions(ctx)
    match, = [e for e in entries.values() if e['id'] == data['id'] and e['revision'] == data['revision']]
    require(match['state'] == 'pending' and match['until'] > clock())
    match['state'] = 'approved' if data['allow'] else 'denied'
    conn.save(ctx.key + '.decisions', entries)


def view(ctx):
    result = conn.public(ctx.connection)
    rows = ctx.policy['repositories']
    result.update(revision=ctx.revision, selected=rows, editable=bool(ctx.seal and (not rows or ctx.current)))
    if rows and not ctx.current:
        result.update(message='Przydział nieaktywny. Sprawdź projekt i połączenie. Cofnij i nadaj dostęp ponownie.')
    try:
        requests = pending(ctx)
    except (OSError, ValueError, KeyError):
        requests = []
    result['pending_requests'] = requests
    if requests:
        result['pending'] = requests[0]
    return result


def notifications():
    result = []
    for path in store.ROOT.glob('*.decisions'):
        try:
            require(IDENTIFIER.fullmatch(path.stem))
            ctx = project(conn.read(path.stem + '.policy')['slug'])
            require(ctx.key == path.stem)
            for entry in pending(ctx):
                result.append(dict(id=entry['id'], slug=ctx.slug, stamp=entry['stamp']))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return result


def project_api(action, data):
    with store.lock():
        if action == 'notifications':
            return dict(requests=notifications())
        if action == 'validate':
            validate_creation(data)
            return dict(valid=True)
        if action == 'retire':
            require(all(r.get('project_id') != data['key'] for r in store.read(store.REGISTRY, required=True).values()))
            retire(data['key'])
            return dict(removed=True)
        ctx = project(data['slug'])
        if action == 'assign':
            choice = data['choice']
            validate_creation(choice)
            require(data['key'] == ctx.key and not ctx.policy['repositories'])
            save_policy(ctx, dict(slug=ctx.slug, revision=ctx.revision, repositories=choice['repositories']))
        elif action == 'save':
            save_policy(ctx, data)
        elif action == 'approval':
            reply(ctx, data)
        else:
            require(action == 'project' and data.keys() == {'slug'})
        return view(project(ctx.slug))


class Scope:
    """One HTTP request, pinned even across a token refresh or a new approval."""
    def __init__(self, project_id, secret):
        require(type(secret) is str and re.fullmatch('[a-f0-9]{64}', secret))
        self.key = project_id
        self.verifier = digest(secret)
        self.approval = None
        with store.lock():
            ctx = self.current()
            self.revision = ctx.revision
            self.generation = epoch()
            self.repositories = ctx.repositories()
            self.installation = conn.installation(ctx.connection)

    def current(self):
        require(store.enabled())
        value = store.read(credential(self.key), required=True)
        require(value['project'] == self.key and secrets.compare_digest(digest(value['secret']), self.verifier))
        record = conn.read(self.key + '.policy')
        require(record and secrets.compare_digest(record['verifier'], self.verifier))
        ctx = project(record['slug'])
        require(ctx.key == self.key and ctx.current and ctx.assignment == record)
        conn.registration(ctx.connection)
        return ctx

    def authorize(self, repo_id, write):
        try:
            with store.lock():
                ctx = self.current()
                require(ctx.revision == self.revision and epoch() == self.generation)
                require(ctx.repositories() == self.repositories)
                item, = [r for r in ctx.policy['repositories'] if r['id'] == repo_id]
                if not write:
                    return True
                if item['access'] == 'ask':
                    if self.approval is None:
                        self.approval = request_write(ctx, repo_id)
                    else:
                        entry = decisions(ctx).get(str(repo_id))
                        require(entry and entry['state'] == 'approved' and entry['revision'] == self.approval)
                    return True
                return item['access'] == 'write'
        except (ValueError, KeyError, TypeError, OSError) as exc:
            if isinstance(exc, PermissionError) and exc.args == ('DEVSTACK AWAITING APPROVAL',):
                raise
            raise PermissionError from None
