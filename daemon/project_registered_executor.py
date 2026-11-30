"""Read-only source proof for the disposable executor, booked by an administrator."""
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
from project_executor import (Session, close_inherited_fds, drop_credentials, identifier,
                              private_work_directory, sandbox_argv, socket_filter)
from project_idmap import IdMapping
from project_isolation_preflight import (REGISTRY, directory_chain, protected_control,
                                        protected_parents, read_control_json)
from project_lifecycle import SYSTEMCTL, run
from project_mounts import DIR_FLAGS, PinnedProject, exec_pinned, mount_id, reject_nested_mounts
from project_pilot import mapped_view, pair_for, registered, registry_lock, require_backend
from project_runtime_identity import verify_binding

PROFILE = 'registered-read-proof'
MARKER = 'source.txt'
BOOT = Path('/proc/sys/kernel/random/boot_id')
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


def installed_core():
    for path in (INSTALLED_CORE, INSTALLED_CORE.with_name('managed_services.py'),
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


def current_registration(project_id):
    # Call only under registry_lock. The pilot takes its lifecycle lock inside
    # that lock, as the existing activate, recovery, stop and delete paths do.
    spec, _, developer = registered(None, project_id=project_id)
    slug = spec['slug']
    record = read_control_json(REGISTRY)[slug]
    if not spec['isolated']:
        raise ValueError('Registration does not have isolated HTTPS')
    if (record.get('engine') != 'laravel' or record.get('engine_status') != 'ready'
            or record.get('db_name') != '' or record.get('db_user') != ''):
        raise ValueError('Registered proof requires a ready installer-managed Laravel/SQLite project')
    core = installed_core()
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
                        tuple(runtime_invocation(unit) for unit in pair.units))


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
def source_descriptors(registration, generation):
    """Pin the canonical root and two selected entries; never walk the checkout."""
    project, owner = registration.path, registration.developer
    root = os.open('/', DIR_FLAGS)
    try:
        with directory_chain(root, SOURCE_HOME.parts[1:]) as home:
            expected_mount = mount_id(home)
            with directory_chain(home, project.relative_to(SOURCE_HOME).parts, expected_mount) as checkout:
                device = check_source_node(checkout, owner, expected_mount,
                                           directory=True, marker=False).st_dev
                reject_nested_mounts(project)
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
    finally:
        os.close(root)


def source_reference(fds, *, live=False):
    reference = [list(fingerprint(os.fstat(fd))) for fd in fds]
    if live:
        # The checkout itself was never mounted into the worker. Entries
        # outside the selected generation can change its directory timestamps.
        reference[0] = reference[0][:5]
    return reference


def binding_for(request, registration, source, account):
    return {
        'request': request, 'boot': BOOT.read_text(encoding='ascii').strip(),
        'path': str(registration.path), 'developer': list(registration.developer),
        'pilot': list(registration.pilot), 'routing': list(registration.routing),
        'invocations': list(registration.invocations), 'source': source,
        'executor': [account['account'], account['uid'], account['gid']],
    }


def verified_binding(session, *, enroll=False, identity_slot='e', expected_binding=None, live=False):
    # The read and second canonical lookup happen while descriptors stay
    # open, so a rename cannot retarget either the read or the reference.
    request = session.request()
    registration = current_registration(request['project_id'])
    generation = request['generation']
    account = verify_binding(session.record, identity_slot)
    mapping = IdMapping(*registration.developer, account['uid'], account['gid'])
    if (mapping.runtime_uid == registration.pilot[0]
            or mapping.runtime_gid == registration.pilot[1]):
        raise ValueError('The session and hosting runtime must have separate credentials')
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


def launch_registered_locked(session, *, binding=None, hold_seconds=6):
    work = private_work_directory(session)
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
