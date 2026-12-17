#!/usr/bin/python3 -ISB
"""Upgrade or restore the existing local Native provider under closed admission."""
import fcntl
import hashlib
import os
from pathlib import Path
import resource
import stat
import sys
import tempfile
import time

STAGE = Path('/opt/devstack-paperclip-upgrade')
DAEMON = Path('/opt/devstack/daemon')
PACKAGE = Path('/opt/devstack/paperclip-native')
BACKUP = Path('/var/backups/devstack/paperclip-provider-before-beta1')
OLD = {'manifest.js': '8650cf10fe567fa064e3afbfd40722abe24d4a2c8a6223bbdec7facb58c32a4d',
       'worker.js': '168e86668e50d03ffc4c6848967190a1afc2c6927c931f168143bdfee9cdac6c'}
NEW = {'manifest.js': '360a9ecdc529069053e7c96d503f28417c37f10d783e5a4058fdec7061d9381d',
       'worker.js': '7d717fa7dec22d5b5c5eca1b736e9eb3b89bec6afe9e41f28d893f64b7a2b253'}
KEY = 'devstack.native-environment'


def require(ok):
    if not ok:
        raise ValueError('Provider installation or admission changed')


def protected(path):
    for directory in path.parents:
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and not info.st_uid and not info.st_mode & 0o022)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not info.st_uid and not info.st_mode & 0o022 and info.st_nlink == 1)


def read(path, digests):
    protected(path)
    require(path.stat().st_size <= 4 * 1024**2)
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() in digests)
    return data


def write(path, data, mode):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.replace(temporary, path)
        sync(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def plugin(board, pc, *, restoring=False):
    rows = [r for r in board.request('plugins') if r['pluginKey'] == KEY or r.get('packagePath') == str(PACKAGE)]
    require(len(rows) == 1)
    row = rows[0]
    manifest = row['manifestJson']
    require(row['pluginKey'] == manifest['id'] == KEY and row['packagePath'] == str(PACKAGE)
            and row['packageName'] == '@paperclipai/plugin-devstack-native'
            and row['version'] == manifest['version'] == '0.1.0-alpha.1'
            and (row['status'] == 'ready' and not row.get('lastError') or restoring and row['status'] == 'error')
            and manifest['entrypoints'] == {'worker': './dist/worker.js', 'ui': './dist/ui'}
            and set(manifest['capabilities']) == {'environment.drivers.register', 'ui.action.register'})
    driver, = manifest['environmentDrivers']
    driver = dict(driver)
    version = driver.pop('freshWorkspaceVersion', None)
    require((version is None or type(version) is int and version == 1)
            and driver == dict(driverKey='devstack-native', kind='environment_driver', displayName='DevStack Native',
                               supportsTasks=True, taskStartAuthorizationVersion=1, taskReadinessVersion=1,
                               configSchema=dict(type='object', properties={}, additionalProperties=False)))
    return pc.uuid(row['id']), version, row['status']


def files(directory, digests):
    return {name: read(directory / name, {value}) for name, value in digests.items()}


def install(board, pp, action):
    pid, version, status = plugin(board, pp.pc, restoring=action == 'restore')
    read(PACKAGE / 'package.json', {'6e85e90a5675d3032d89d0b1c41b33f7ba78c275e7c39b407b39bfd3b2818d4a'})
    read(PACKAGE / 'dist/ui/index.js', {'c16b2166cc0d5e6faca27f95074641435ddecf5b1a70599e1ccf24e4dff114d6'})
    dist = PACKAGE / 'dist'
    if action == 'install':
        require(version is None)
        current = files(dist, OLD)
        payload = files(STAGE, NEW)
        if not os.path.lexists(BACKUP):
            BACKUP.mkdir(mode=0o700)
            pp.sessions.private_directory(BACKUP)
            for name, data in current.items():
                write(BACKUP / name, data, 0o600)
            sync(BACKUP.parent)
        pp.sessions.private_directory(BACKUP)
        require(files(BACKUP, OLD) == current)
        target = 1
    elif action == 'restore':
        pp.sessions.private_directory(BACKUP)
        payload = files(BACKUP, OLD)
        # A previous interrupted installation may have published one file.
        for name in OLD:
            read(dist / name, {OLD[name], NEW[name]})
        target = None
    else:
        require(action == 'check')
        files(dist, NEW if version else OLD)
        target = version
    if action != 'check':
        for name in ('worker.js', 'manifest.js'):
            write(dist / name, payload[name], 0o644)
        require(files(dist, NEW if target else OLD) == payload)
        # Pinned Paperclip re-reads the registered local path, updates the
        # stored manifest and restarts the worker. Never reinstall or retry.
        try:
            method = '/enable' if status == 'error' else '/upgrade'
            row = board.request('plugins/' + pid + method, {})
            require(row['id'] == pid)
        except TimeoutError:
            # Expire the pre-upgrade owner heartbeat before readback.
            # No second POST, including after an ambiguous response.
            time.sleep(31)
    deadline = time.monotonic() + 45
    while True:
        if plugin(board, pp.pc) == (pid, target, 'ready'):
            health = board.request('plugins/' + pid + '/health')
            if (health['pluginId'] == pid and health['healthy'] is True and health['status'] == 'ready'
                    and all(item['passed'] is True for item in health['checks'])
                    and pp.admin.idle_channel_observed() == 2):
                return target
        require(time.monotonic() < deadline)
        time.sleep(1)


def main(action):
    require(action in ('check', 'install', 'restore') and Path(__file__) == STAGE / 'upgrade_provider.py'
            and os.geteuid() == os.getegid() == 0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    protected(Path(__file__))
    protected(DAEMON / 'paperclip_fresh_workspace.py')
    for path in DAEMON.glob('*.py'):
        protected(path)
    sys.pycache_prefix = '/dev/null'
    sys.path.append(str(DAEMON))
    import paperclip_projects as pp
    sessions = pp.sessions
    with os.fdopen(sessions.private_file(sessions.MAINTENANCE_LOCK, 0), 'rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sessions.check_installation()
        state = pp.admission.read()
        require(action == 'check' or state['mode'] == 'off')
        require(not os.path.lexists(pp.admission.OWNER_RECOVERY_WITNESS))
        with sessions.registry_lock():
            require(not pp.admission.inventory(sessions.Journal()) and pp.admin.owner_settled())
        board = pp.Board()
        board.authorize()
        require(board.identity['isInstanceAdmin'] is True and board.identity['source'] == 'board_key')
        policy = pp.pc.load_policy()
        require('native_environment_id' in policy)
        version = install(board, pp, action)
        require(pp.admission.read() == state and pp.pc.load_policy() == policy and pp.admin.owner_settled())
    print('Native provider verified, two idle channels, freshWorkspaceVersion', version)


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Exception as error:
        sys.exit('Provider unconfirmed. Keep admission closed and verify installed files and registry. '
                 + type(error).__name__)
