"""Administrator-selected source views for disposable registered executors."""
from contextlib import contextmanager
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys

from project_access import PATH_FLAGS, descriptor_path, fingerprint, has_xattr
from project_data_views import validate_shared_tree
from project_executor import (Session, close_inherited_fds, drop_credentials, identifier,
                              private_work_directory, sandbox_argv, socket_filter)
from project_idmap import IdMapping
from project_isolation_preflight import (REGISTRY, directory_chain, protected_control,
                                        protected_parents, read_control_json)
from project_lifecycle import SYSTEMCTL, run
from project_mounts import DIR_FLAGS, PinnedProject, exec_pinned, mount_id, reject_nested_mounts
from project_pilot import mapped_view, pair_for, registered, registry_lock, require_backend, runtime_dir
from project_runtime_identity import verify_binding

PROFILE = 'registered-read-proof'
CHECKOUT_RO = 'registered-checkout-ro'
CHECKOUT_RW = 'registered-checkout-rw'
AGENT_PROFILES = ('read-only', 'developer')
DEVELOPER_SERVICES = ('dependencies', 'browser', 'private_mail')
CHECKOUT_PROFILES = (CHECKOUT_RO, CHECKOUT_RW)
DIRECT_PROFILES = (*CHECKOUT_PROFILES, *AGENT_PROFILES)
MARKER = 'source.txt'
BOOT = Path('/proc/sys/kernel/random/boot_id')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
SOURCE_HOME = Path('/home')
INSTALLED_CORE = Path('/opt/devstack/daemon/devstackd.py')
PROOF = """
import errno, os, pathlib, socket, subprocess, sys, time
source = pathlib.Path('source.txt')
expected = ('DevStack executor proof ' + sys.argv[1] + '\\n').encode('ascii')
assert list(pathlib.Path('.').iterdir()) == [source]
assert source.read_bytes() == expected
assert (source.stat().st_uid, source.stat().st_gid) == (os.getuid(), os.getgid())
flags = os.statvfs('.').f_flag
assert flags & (os.ST_RDONLY | os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC) == (
    os.ST_RDONLY | os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC)
try:
    source.write_bytes(b'changed')
except OSError as exc:
    assert exc.errno == errno.EROFS
else:
    raise AssertionError('Writable registered proof')
assert all(not pathlib.Path(name).exists() for name in (
    '/home', '/mnt/c', '/opt', '/usr/lib/wsl/libd3d12.so', '/run/devstack', '/run/git'))
assert subprocess.run(['/usr/bin/git', 'rev-parse', '--git-dir'],
                      capture_output=True, check=False).returncode != 0
assert not {'SSH_AUTH_SOCK', 'WSL_INTEROP', 'INVOCATION_ID', 'NOTIFY_SOCKET',
            'GIT_DIR', 'GITHUB_TOKEN'} & os.environ.keys()
assert pathlib.Path.home() == pathlib.Path('/tmp/home')
assert not list(pathlib.Path.home().iterdir())
pathlib.Path.home().joinpath('private').write_text(sys.argv[1])
try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except OSError as exc:
    assert exc.errno == errno.EAFNOSUPPORT
else:
    raise AssertionError('IPv4 available inside registered proof')
print('ready', os.getuid(), os.getgid(), flush=True)
time.sleep(int(sys.argv[2]))
assert source.read_bytes() == expected
print('PASS: isolated registered read-only source', flush=True)
"""

# Fixed installed code. Arguments come exclusively from the protected
# reservation. A checkout cannot supply commands, Python modules or paths.
CHECKOUT_PROBE = r"""
import errno, json, os, stat, sys, time
from pathlib import Path

project, generation, mode, projects, seconds = sys.argv[1:]
owner = (os.getuid(), os.getgid())
assert Path.cwd() == Path('/workspace')
flags = os.statvfs('.').f_flag
required = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
assert flags & required == required and bool(flags & os.ST_RDONLY) == (mode == 'ro')
assert (os.stat('.').st_uid, os.stat('.').st_gid) == owner

def checked_file(path, flags):
    fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW)
    info = os.fstat(fd)
    assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (info.st_uid, info.st_gid) == owner
    return fd

with os.fdopen(checked_file('composer.json', os.O_RDONLY), 'rb') as manifest:
    assert os.fstat(manifest.fileno()).st_size <= 65536
    assert 'laravel/framework' in json.loads(manifest.read(65537))['require']

fixture = '.devstack-checkout-fixture'
with os.fdopen(checked_file(fixture, os.O_RDONLY), 'rb') as own:
    assert own.read(128) == (project + '\n').encode('ascii')
for external in (Path('/var/tmp') / fixture, *(Path(projects) / slug / fixture for slug in
                 ('executor-accept-checkout-a', 'executor-accept-checkout-b'))):
    for access in (os.O_RDONLY, os.O_WRONLY):
        try:
            fd = os.open(external, access | os.O_NONBLOCK)
        except OSError as exc:
            assert exc.errno in (errno.EACCES, errno.ENOENT, errno.ENOTDIR)
        else:
            os.close(fd)
            raise AssertionError('External fixture accessible')

stem = '.devstack-checkout-' + generation
initial = (project + ' ' + generation + '\n').encode('ascii')
if mode == 'rw':
    with os.fdopen(os.open(stem + '.new', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as created:
        created.write(initial)
    with os.fdopen(checked_file(stem + '.edit', os.O_RDWR), 'r+b') as edited:
        assert edited.read(128) == initial
        edited.write(b'edited\n')
    with os.fdopen(checked_file(stem + '.delete', os.O_RDONLY), 'rb') as removed:
        assert removed.read(128) == initial
        os.unlink(stem + '.delete')
else:
    for name, flags in ((stem + '.edit', os.O_WRONLY), (stem + '.new', os.O_CREAT | os.O_EXCL | os.O_WRONLY)):
        try:
            fd = os.open(name, flags | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            assert exc.errno == errno.EROFS
        else:
            os.close(fd)
            raise AssertionError('Read-only checkout accepted a write')
print('ready', *owner, flush=True)
time.sleep(int(seconds))
print('PASS: isolated registered checkout ' + mode, flush=True)
"""


# The installed broker has one bounded local workload. Keep its input and
# output independent of project-supplied commands, hooks and module paths.
AGENT_WORKER = r"""
import errno, json, os, stat, sys, time
from pathlib import Path

project, generation, mode, projects, seconds = sys.argv[1:]
assert Path.cwd() == Path('/workspace')
owner = (os.getuid(), os.getgid())
assert (os.stat('.').st_uid, os.stat('.').st_gid) == owner
flags = os.statvfs('.').f_flag
required = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
assert flags & required == required and bool(flags & os.ST_RDONLY) == (mode == 'ro')
for outside in (projects, '/var/tmp', '/var/lib/devstack', '/opt/devstack', '/run/devstack'):
    assert not os.path.lexists(outside)
fd = os.open('composer.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, 'rb') as manifest:
    info = os.fstat(manifest.fileno())
    assert stat.S_ISREG(info.st_mode) and info.st_size <= 65536
    assert 'laravel/framework' in json.loads(manifest.read(65537))['require']
name = '.devstack-agent-' + generation
try:
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
except OSError as exc:
    assert mode == 'ro' and exc.errno == errno.EROFS
else:
    with os.fdopen(fd, 'w') as receipt:
        assert mode == 'rw'
        receipt.write(project + ' ' + generation + '\n')
print('ready', *owner, flush=True)
time.sleep(int(seconds))
print('PASS: agent checkout ' + mode, flush=True)
"""


def marker_directory(generation):
    return 'devstack-executor-proof-' + identifier(generation)


def marker_bytes(generation):
    return ('DevStack executor proof ' + identifier(generation) + '\n').encode('ascii')


class RegisteredSession(Session):
    identity_slot = 'e'

    def request(self):
        value = read_control_json(self.record / 'launch.json')
        if (set(value) != {'schema', 'session_id', 'project_id', 'agent_id', 'profile', 'generation'}
                or type(value['schema']) is not int or value['schema'] != 1
                or value['session_id'] != self.session_id or value['profile'] != PROFILE
                or not isinstance(value['agent_id'], str)
                or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}', value['agent_id'])):
            raise ValueError('Invalid registered proof request')
        identifier(value['project_id'])
        identifier(value['generation'])
        return value

    def launch_command(self):
        return [*super().launch_command(), '--registered-proof']


@dataclass(frozen=True)
class Registration:
    path: Path
    developer: tuple[int, int]
    pilot: tuple[int, int]
    routing: tuple[str, bool]
    invocations: tuple[str, str]
    database_owner: str | None = None


def installed_core():
    for path in (INSTALLED_CORE, INSTALLED_CORE.with_name('managed_services.py'), INSTALLED_CORE.with_name('project_removal.py'),
                 INSTALLED_CORE.parents[1] / 'framework-installers/common.py'):
        protected_parents(path)
        protected_control(path, directory=False)
    spec = importlib.util.spec_from_file_location('devstack_executor_core', INSTALLED_CORE)
    module = importlib.util.module_from_spec(spec)
    # A fixture may load an older installed core before its own bootstrap
    # has run. Disable cache reads and writes for the loader and its imports.
    prefix, write_flag = sys.pycache_prefix, sys.dont_write_bytecode
    sys.pycache_prefix = '/dev/null'
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.pycache_prefix = prefix
        sys.dont_write_bytecode = write_flag
    return module


def runtime_invocation(unit):
    result = run([SYSTEMCTL, 'show', '--value', '-p', 'InvocationID', '--', unit])
    value = result.stdout.strip()
    if result.returncode or not re.fullmatch(r'[0-9a-f]{32}', value) or int(value, 16) == 0:
        raise ValueError('Unknown isolated runtime invocation')
    return value


def legacy_socket_exists(path):
    # Ubuntu's PHP-FPM tmpfiles configuration owns /run/php as www-data.
    # Verify that fixed directory separately from the root-owned pool config.
    protected_parents(path.parent)
    parent = os.open(path.parent, DIR_FLAGS)
    try:
        info = os.fstat(parent)
        if info.st_uid not in (0, pwd.getpwnam('www-data').pw_uid) or info.st_mode & 0o022:
            raise ValueError('Unexpected legacy PHP socket directory')
        try:
            os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True
    finally:
        os.close(parent)


def ready_laravel_checkout(record):
    return (record.get('engine') == 'laravel' and record.get('engine_status') == 'ready'
            and record.get('db_name') == '' and record.get('db_user') == '')


def current_registration(project_id):
    # Call only under registry_lock. The pilot takes its lifecycle lock inside
    # that lock, as the existing activate, recovery, stop and delete paths do.
    spec, _, developer = registered(None, project_id=project_id)
    slug = spec['slug']
    record = read_control_json(REGISTRY)[slug]
    if not spec['isolated']:
        raise ValueError('Registration does not have isolated HTTPS')
    core = installed_core()
    owner = None
    if spec.get('isolated_database') is True:
        owner = core._registered_isolated_database(slug, project_id=project_id)['reservation_id']
    elif not ready_laravel_checkout(record):
        raise ValueError('Registered proof requires a ready installer-managed Laravel/SQLite project')
    for path in (core.site_path(slug), core.site_link_path(slug), core.pool_path(slug),
                 core.isolated_site_path(project_id)):
        protected_parents(path)
    try:
        expected = core.project_host_configs(slug, record, project_id)[1]
    except core.InputError:
        raise ValueError('Unsupported registered proof hosting settings') from None
    if (not core.isolated_route_matches(slug, project_id, expected)
            or core.site_path(slug).lstat().st_uid or core.site_link_path(slug).lstat().st_uid
            or legacy_socket_exists(core.legacy_fpm_socket(slug))):
        raise ValueError('Protected isolated route or legacy pool state is inconsistent')
    if run([SYSTEMCTL, 'is-active', '--quiet', 'nginx.service']).returncode:
        raise ValueError('HTTPS ingress is unavailable')
    pair = pair_for(spec, project_id)
    if pair.status() != 'running':
        raise ValueError('Registered PHP/HTTP runtime is missing or degraded')
    return Registration(Path(record['path']), (developer.pw_uid, developer.pw_gid),
                        (pair.identity['uid'], pair.identity['gid']),
                        (record['domain'], spec['settings']['local_mail']),
                        tuple(runtime_invocation(unit) for unit in pair.units), owner)


def check_source_node(fd, uid_gid, expected_mount, *, directory, marker=True):
    info = os.fstat(fd)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or mount_id(fd) != expected_mount
            or (info.st_uid, info.st_gid) != uid_gid or info.st_mode & 0o7022
            or (not directory and info.st_nlink != 1)):
        raise ValueError('Unsafe registered proof metadata')
    if marker and (has_xattr(fd, 'system.posix_acl_access')
                   or directory and has_xattr(fd, 'system.posix_acl_default')
                   or not directory and has_xattr(fd, 'security.capability')):
        raise ValueError('Unsupported registered proof permissions')
    return info


def match_as_developer(fd, owner, expected):
    """Read only the pinned, regular marker as its developer, with no groups."""
    worker = os.fork()
    if worker == 0:
        try:
            os.setgroups([])
            os.setresgid(owner[1], owner[1], owner[1])
            os.setresuid(owner[0], owner[0], owner[0])
            with open(descriptor_path(fd), 'rb', buffering=0) as stream:
                matches = stream.read(len(expected) + 1) == expected
            os._exit(0 if matches else 1)
        except BaseException:
            os._exit(1)
    if os.waitpid(worker, 0)[1] != 0:
        raise ValueError('Registered proof marker does not match the expected bytes')


@contextmanager
def checkout_descriptor(registration):
    """Pin the canonical registered directory on the approved home mount."""
    project, owner = registration.path, registration.developer
    root = os.open('/', DIR_FLAGS)
    try:
        with directory_chain(root, SOURCE_HOME.parts[1:]) as home:
            expected_mount = mount_id(home)
            with directory_chain(home, project.relative_to(SOURCE_HOME).parts, expected_mount) as checkout:
                check_source_node(checkout, owner, expected_mount, directory=True, marker=False)
                reject_nested_mounts(project)
                yield checkout
    finally:
        os.close(root)


@contextmanager
def source_descriptors(registration, generation):
    """Pin the canonical root and two selected entries; never walk the checkout."""
    owner = registration.developer
    with checkout_descriptor(registration) as checkout:
        expected_mount = mount_id(checkout)
        device = os.fstat(checkout).st_dev
        with directory_chain(checkout, (marker_directory(generation),), expected_mount) as parent:
            parent_info = check_source_node(parent, owner, expected_mount, directory=True)
            marker = os.open(MARKER, PATH_FLAGS, dir_fd=parent)
            try:
                marker_info = check_source_node(marker, owner, expected_mount, directory=False)
                if parent_info.st_dev != device or marker_info.st_dev != device:
                    raise ValueError('Unexpected registered source device')
                yield checkout, parent, marker
            finally:
                os.close(marker)


def source_reference(fds, *, live=False):
    reference = [list(fingerprint(os.fstat(fd))) for fd in fds]
    if live:
        # The checkout itself was never mounted into the worker. Entries
        # outside the selected generation can change its directory timestamps.
        reference[0] = reference[0][:5]
    return reference


def valid_boot_id(value):
    return isinstance(value, str) and BOOT_ID.fullmatch(value) is not None and int(value.replace('-', ''), 16) != 0


def current_boot_id():
    value = BOOT.read_text(encoding='ascii').strip()
    if not valid_boot_id(value):
        raise ValueError('Kernel boot identity unavailable')
    return value


def binding_for(request, registration, source, account):
    return {
        'request': request, 'boot': current_boot_id(),
        'path': str(registration.path), 'developer': list(registration.developer),
        'pilot': list(registration.pilot), 'routing': list(registration.routing),
        'invocations': list(registration.invocations), 'source': source,
        'executor': [account['account'], account['uid'], account['gid']],
    }


def grant_services(profile, configured=None):
    if configured is None:
        return list(DEVELOPER_SERVICES) if profile == 'developer' else []
    if profile == 'developer' and type(configured) is list and 'mariadb' in configured:
        from paperclip_project_cap import NATIVE_SELECTIONS
        if configured in NATIVE_SELECTIONS:
            return list(configured)
    if (profile != 'developer' or type(configured) is not list or
            any(type(service) is not str or service not in DEVELOPER_SERVICES for service in configured) or
            len(configured) != len(set(configured))):
        raise ValueError('Invalid Developer service selection')
    return [service for service in DEVELOPER_SERVICES if service in configured]


def registered_identity(session, identity_slot):
    request = session.request()
    registration = current_registration(request['project_id'])
    if registration.database_owner is not None:
        from paperclip_pc01 import AGENT
        if request['agent_id'] != AGENT or request['profile'] not in AGENT_PROFILES:
            raise ValueError('Isolated MariaDB checkout requires a native Paperclip grant')
    account = verify_binding(session.record, identity_slot)
    mapping = IdMapping(*registration.developer, account['uid'], account['gid'])
    if (mapping.runtime_uid == registration.pilot[0]
            or mapping.runtime_gid == registration.pilot[1]):
        raise ValueError('The session and hosting runtime must have separate credentials')
    return request, registration, account, mapping


@contextmanager
def checkout_binding(session, expected_binding):
    request, registration, account, mapping = registered_identity(session, session.identity_slot)
    with checkout_descriptor(registration) as root:
        # Mutable directory timestamps and child counts are not a project
        # identity. The actual hosting mounts keep this inode alive.
        reference = list(fingerprint(os.fstat(root))[:5])
        project_id = request['project_id']
        for kind, invocation in zip(('php', 'http'), registration.invocations, strict=True):
            stamp = runtime_dir(project_id, kind) / 'config/checkout-root.json'
            if read_control_json(stamp) != {'project_id': project_id, 'invocation': invocation,
                                             'root': reference[:2]}:
                raise ValueError('Checkout differs from the active hosting registration')
        binding = binding_for(request, registration, [reference], account)
        if registration.database_owner is not None:
            binding['database_owner'] = registration.database_owner
        if request['profile'] in AGENT_PROFILES:
            if run([SYSTEMCTL, 'is-active', '--quiet', 'devstackd.service']).returncode:
                raise ValueError('Agent grant controller is unavailable')
            binding['controller'] = runtime_invocation('devstackd.service')
            if expected_binding is not None and 'services' in expected_binding:
                binding['services'] = grant_services(request['profile'], expected_binding['services'])
        if expected_binding is not None and binding != expected_binding:
            raise ValueError('Registered checkout binding changed')
        yield root, binding, mapping


def verified_binding(session, *, enroll=False, identity_slot='e', expected_binding=None, live=False):
    request = session.request()
    if request['project_id'] is None:
        from paperclip_pc01 import AGENT
        from types import SimpleNamespace
        if request['agent_id'] != AGENT or request['profile'] != 'read-only':
            raise ValueError('Invalid native conversation account')
        account = verify_binding(session.record, session.identity_slot)
        binding = {'request': request, 'boot': current_boot_id(), 'controller': runtime_invocation('devstackd.service'),
                   'executor': [account['account'], account['uid'], account['gid']]}
        if not enroll and binding != expected_binding:
            raise ValueError('Conversation executor binding changed')
        return binding, SimpleNamespace(runtime_uid=account['uid'], runtime_gid=account['gid']), None
    if session.request()['profile'] in DIRECT_PROFILES:
        if expected_binding is None and not enroll:
            raise ValueError('Missing enrolled checkout binding')
        with checkout_binding(session, expected_binding) as (_, binding, mapping):
            return binding, mapping, None
    # The read and second canonical lookup happen while descriptors stay
    # open, so a rename cannot retarget either the read or the reference.
    request, registration, account, mapping = registered_identity(session, identity_slot)
    generation = request['generation']
    expected = marker_bytes(generation)
    with source_descriptors(registration, generation) as fds:
        reference = source_reference(fds, live=live)
        # Reject drift in enrollment before opening even the approved marker.
        binding = binding_for(request, registration, reference, account)
        if not enroll:
            previous = (expected_binding if expected_binding is not None else
                        read_control_json(session.record / 'binding.json'))
            if live:
                root, *selected = previous['source']
                previous = {**previous, 'source': [root[:5], *selected]}
            if json.dumps(binding, sort_keys=True) != json.dumps(previous, sort_keys=True):
                raise ValueError('Registered proof binding changed')
        if os.fstat(fds[-1]).st_size != len(expected):
            raise ValueError('Invalid registered proof marker size')
        if not live:
            match_as_developer(fds[-1], registration.developer, expected)
        with source_descriptors(registration, generation) as current:
            if (source_reference(current, live=live) != reference
                    or source_reference(fds, live=live) != reference
                    or tuple(map(mount_id, current)) != tuple(map(mount_id, fds))):
                raise ValueError('Registered proof source changed during verification')
    return binding, mapping, expected


def launch_registered(session):
    close_inherited_fds()
    require_backend()
    with registry_lock():
        launch_registered_locked(session)


def launch_registered_locked(session, *, binding=None, hold_seconds=6, paperclip=None, resources=None, fresh_fd=None):
    work = private_work_directory(session)
    if session.request()['profile'] in DIRECT_PROFILES:
        if binding is None:
            raise ValueError('Missing enrolled checkout binding')
        return launch_checkout(session, work, binding, hold_seconds, paperclip=paperclip, resources=resources,
                               fresh_fd=fresh_fd)
    options = {'identity_slot': session.identity_slot, 'expected_binding': binding}
    binding, mapping, approved = verified_binding(session, **options)
    # Only the approved constant bytes and a fresh inode enter the view.
    backing = work / 'backing'
    backing.mkdir(mode=0o700)
    source = backing / 'source'
    source.mkdir(mode=0o700)
    marker = source / MARKER
    marker.write_bytes(approved)
    os.chmod(marker, 0o600)
    os.chown(marker, *mapping.developer)
    os.chown(source, *mapping.developer)
    # The root-only parent shields the backing view from the developer.
    with PinnedProject(source) as pinned:
        pinned.fds.append(mapped_view(pinned.root, work / 'workspace', mapping, readonly=True))
        pinned.fds.append(socket_filter())
        args = sandbox_argv(pinned.fds[0], None, None, pinned.fds[1], {
            'profile': PROFILE, 'argv': ['/usr/bin/python3', '-I', '-S', '-c',
                                        PROOF, binding['request']['generation'], str(hold_seconds)],
        })
        # The registry lock is CLOEXEC, so the payload never holds it.
        if verified_binding(session, **options)[0] != binding:
            raise ValueError('Registered proof changed before launch')
        drop_credentials(mapping)
        os.chdir('/')
        exec_pinned(args, pinned)


def launch_checkout(session, work, binding, hold_seconds, *, paperclip=None, resources=None, fresh_fd=None):
    request = session.request()
    profile = request['profile']
    if profile not in DIRECT_PROFILES:
        raise ValueError('Unsupported checkout profile')
    from paperclip_pc01 import BROWSER_MODE, CODEX_MODES, CODEX_SUBSCRIPTION, MAIL_MODE, SERVICE_WORKLOADS
    from paperclip_native_exec import MODE as NATIVE_EXEC, prepare_checkout

    from paperclip_pc01 import QWEN_MODE
    mode = paperclip['mode'] if paperclip is not None else None
    managed_checkout = mode in (NATIVE_EXEC, QWEN_MODE)
    if (fresh_fd is not None) != (mode == NATIVE_EXEC and 'native_fresh' in paperclip):
        raise ValueError('Retry requires an independently prepared checkout')
    if request['project_id'] is None or (paperclip and paperclip.get('native_chat')):
        from paperclip_pc01 import require_worker_window
        if (request['project_id'] is not None or not managed_checkout or paperclip.get('native_chat') is not True
                or resources is None or profile != 'read-only' or not paperclip.get('native_agent_id')):
            raise ValueError('Missing managed conversation binding')
        require_worker_window(paperclip)
        _, mapping, _ = verified_binding(session, expected_binding=binding)
        # No checkout descriptor, project tools, service socket or network.
        empty = work / 'conversation'
        empty.mkdir(mode=0o755)
        fd = os.open(empty, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            os.fchmod(fd, 0o755)
            if mode == QWEN_MODE:
                return prepare_checkout(resources, fd, mapping, paperclip, readonly=True,
                                        tool_endpoint=session.record / 'paperclip-lease.sock')
            return prepare_checkout(resources, fd, mapping, paperclip, readonly=True)
        finally:
            os.close(fd)
    readonly = mode in SERVICE_WORKLOADS or profile in (CHECKOUT_RO, 'read-only')
    with checkout_binding(session, binding) as (root, _, mapping), PinnedProject(work) as pinned:
        validate_shared_tree(root, mapping, mount_id(root), checkout=True)
        channel = profile in AGENT_PROFILES and os.path.lexists(session.record / 'terminal.sock')
        terminal = profile == 'developer' and channel
        if paperclip is not None and (channel or profile not in AGENT_PROFILES):
            raise ValueError('Invalid Paperclip checkout mode')
        services = binding.get('services', [] if readonly else None)
        if ('database_owner' in binding or 'mariadb' in (services or ())) and not managed_checkout:
            raise ValueError('MariaDB checkout is native-only')
        if managed_checkout:
            from paperclip_project_cap import NATIVE_SELECTIONS
            if (resources is None or services not in NATIVE_SELECTIONS
                    or services and (profile != 'developer' or not paperclip.get('paperclip_binding'))
                    or 'mariadb' in services and 'database_owner' not in binding):
                raise ValueError('Native Exec Server requires an exact supported service selection')
        # Use the same executable idmapped view as the regular Programmer
        # (still nosuid,nodev), only for the admitted writable native checkout.
        native_developer = managed_checkout and profile == 'developer' and not readonly
        source = root if fresh_fd is None else fresh_fd
        pinned.fds.append(mapped_view(source, work / 'workspace', mapping, readonly=readonly,
                                      executable=terminal or native_developer))
        if channel:
            from project_workspace import connect_terminal, terminal_descriptor, workspace_output
            terminal_fd = terminal_descriptor(session)
        if terminal:
            from project_workspace import prepare_network, tools_release, workspace_args
            from project_browser import available, start_browser
            with tools_release() as (release, lock):
                domain = binding['routing'][0]
                services = grant_services(profile, binding.get('services'))
                net, package_cert = prepare_network(mapping, Path(binding['path']).name, domain, lock, work,
                                      browser='browser' in services and available(release),
                                      dependencies='dependencies' in services)
                browser_dir = None
                if net is not None:
                    try:
                        browser_dir = start_browser(session, work, domain, release, net)
                    finally:
                        os.close(net)
                args = workspace_args(pinned, pinned.fds[0], mapping, binding, release, package_cert, browser_dir,
                                      private_mail='private_mail' in services)
        elif channel:
            from project_workspace import file_data
            tool = Path(__file__).with_name('ai_project_tools.py')
            protected_parents(tool)
            protected_control(tool, directory=False)
            source = file_data(tool.read_text(), pinned)
            pinned.fds.append(socket_filter())
            args = sandbox_argv(pinned.fds[0], None, source, pinned.fds[-1], {
                'profile': 'read', 'argv': ['/usr/bin/python3', '-I', '-S', '/run/devstack-proof.py', 'read'],
            })
        elif mode == BROWSER_MODE:
            from paperclip_pc01 import browser_argv
            args = browser_argv(pinned, binding, mapping, session, paperclip)
        elif mode == MAIL_MODE:
            from paperclip_pc01 import mail_argv
            args = mail_argv(pinned, binding, paperclip)
        elif managed_checkout:
            # Prepare only after revalidating the pinned checkout below.
            pass
        elif mode in CODEX_MODES:
            expected = 'read-only' if mode == CODEX_SUBSCRIPTION else 'developer'
            if resources is None or profile != expected or binding.get('services') or readonly != (expected == 'read-only'):
                raise ValueError('Codex requires the exact reserved offline checkout profile')
        elif paperclip is not None:
            from paperclip_pc01 import worker_argv
            args = worker_argv(pinned, binding, readonly, paperclip)
        else:
            args = checkout_probe_argv(pinned, request, profile, readonly, binding, hold_seconds)

        # Compare a fresh canonical lookup while the exact source FD and
        # its nonrecursive mapped view are still pinned in this namespace.
        with checkout_binding(session, binding) as (current, _, _):
            if mount_id(current) != mount_id(root) or not os.path.samestat(os.fstat(root), os.fstat(current)):
                raise ValueError('Registered checkout changed before launch')
        if channel:
            workspace_output(mapping, readonly=readonly)
        if paperclip is not None:
            from paperclip_pc01 import connect_worker_lease, require_worker_window
            require_worker_window(paperclip)
            if managed_checkout:
                # Connect only after main releases the registry lock. The
                # owner can then verify the exact invocation before handoff.
                options = {}
                if mode == QWEN_MODE:
                    options['tool_endpoint'] = session.record / 'paperclip-lease.sock'
                if 'mariadb' in services:
                    core = installed_core()
                    project = request['project_id']
                    slug = Path(binding['path']).name
                    owner = core._paperclip_isolated_database_selection(
                        slug, project_id=project, profile=profile, services=['mariadb'],
                        binding=paperclip['paperclip_binding'], revision=paperclip['cap_revision'])
                    if not owner or owner['reservation_id'] != binding['database_owner']:
                        raise ValueError('MariaDB project reservation changed')
                    fd, witness = resources.enter_context(core._isolated_mariadb_pin())
                    core._require_project_fpm_database(slug, project, witness)
                    options['mariadb_fd'] = fd
                if mode == NATIVE_EXEC and native_developer:
                    from github_projects import scope_for
                    scope = scope_for(session, binding, paperclip)
                    if scope:
                        options['github'] = scope
                if set(services) - {'mariadb'} or 'github' in options:
                    from paperclip_project_cap import allows, native_services, read, require_dependencies
                    project = request['project_id']
                    bound = paperclip['paperclip_binding']
                    cap = read(project)
                    if (services != native_services(cap) or not allows(cap, profile, binding=bound,
                            revision=paperclip['cap_revision'], service=tuple(services) or None)):
                        raise ValueError('Stale native Developer services')
                    release, lock = resources.enter_context(require_dependencies(project, bound, services))
                    options['workspace'] = (session, work, binding, release, lock)
                return prepare_checkout(resources, pinned.fds[0], mapping, paperclip, readonly=readonly, **options)
            connect_worker_lease(session.record)
        if mode in CODEX_MODES:
            from paperclip_codex_fixture import prepare
            return prepare(resources, work, pinned.fds[0], mapping, paperclip['deadline'],
                           subscription_account=paperclip.get('account_sha256'),
                           business_workspace=paperclip.get('business_prolite_workspace_id'))
        drop_credentials(mapping)
        if channel:
            connect_terminal(terminal_fd)
        os.chdir('/')
        exec_pinned(args, pinned)


def checkout_probe_argv(pinned, request, profile, readonly, binding, hold_seconds):
    pinned.fds.append(socket_filter())
    return sandbox_argv(pinned.fds[0], None, None, pinned.fds[1], {
        'profile': 'read' if readonly else 'write-cli',
        'argv': ['/usr/bin/python3', '-I', '-S', '-c',
                 AGENT_WORKER if profile in AGENT_PROFILES else CHECKOUT_PROBE, request['project_id'],
                 request['generation'], 'ro' if readonly else 'rw',
                 str(Path(binding['path']).parent), str(hold_seconds)],
    })
