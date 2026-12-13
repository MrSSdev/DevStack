#!/usr/bin/env python3
"""Model-free MariaDB socket boundary proof, only in the hosted test job.

No installed DevStack project, permission, Paperclip account or schema is used.
The fixed socket presentation is test-only; passing is not approval of a native
provider grant or a replacement for the real Laravel/Runner acceptance.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'daemon'))
from project_executor import EXECUTOR_PROPERTIES, drop_credentials, sandbox_argv, socket_filter
from project_idmap import IdMapping
from project_lifecycle import RUNTIME_SECURITY_PROPERTIES
from project_mounts import (PinnedProject, SHARED_DATA, exec_pinned, mount_id, open_directory,
                            reject_nested_mounts)
from project_pilot import PrivateSources, make_mounts_private, mapped_view
from project_runtime import PHP_CONFIG, RuntimePlan, fpm_config

SOCKET = Path('/run/mysqld/mysqld.sock')
UNIT = 'mariadb.service'
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
PREFIX = 'devstack-mariadb-socket-proof-'
TOKEN = re.compile(r'[a-z0-9]{12}\Z')
KINDS = ('php-a', 'php-b', 'rw-a', 'rw-b', 'ro-a', 'rw-off-a')

APP = r"""<?php
$c = json_decode(file_get_contents(dirname(__DIR__) . '/fixture.json'), true, flags: JSON_THROW_ON_ERROR);
$result = ['uid' => posix_geteuid(), 'gid' => posix_getegid(),
    'socket' => file_exists($c['socket']), 'driver' => extension_loaded('pdo_mysql'),
    'private_net' => readlink('/proc/self/ns/net') !== $c['host_net'],
    'outside_hidden' => !is_readable($c['other_file']) && !is_dir('/run/devstack') && !is_dir('/mnt/c'),
    'no_credentials' => getenv('DEVSTACK_SYNTHETIC_HOST_AUTH') === false];
if (!$result['socket']) {
    echo json_encode($result, JSON_THROW_ON_ERROR);
    exit;
}
try {
    $db = new PDO('mysql:unix_socket=' . $c['socket'] . ';dbname=' . $c['db'],
        $c['user'], $c['password'], [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
} catch (PDOException $error) {
    $result['connected'] = false;
    echo json_encode($result, JSON_THROW_ON_ERROR);
    exit;
}
$result['connected'] = true;
$result['schema_account'] = $db->query('SELECT CURRENT_USER()')->fetchColumn() === $c['user'] . '@localhost';
$result['own_value'] = (int) $db->query('SELECT value FROM proof')->fetchColumn();
function unauthorized(PDO $db, string $query): bool {
    try {
        $db->query($query);
        return false;
    } catch (PDOException $error) {
        return $error->getCode() === '42000' && in_array((int) $error->errorInfo[1], [1044, 1142], true);
    }
}
$result['sibling_denied'] = unauthorized($db, 'SELECT value FROM ' . $c['other_db'] . '.proof WHERE 1=0');
$result['administration_denied'] = unauthorized($db, 'SELECT 1 FROM mysql.global_priv WHERE 1=0');
echo json_encode($result, JSON_THROW_ON_ERROR);
"""


def call(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, timeout=30, env=ENV, **kwargs)


def sql(statement):
    # Never render an SQL statement, stderr, or credential to hosted CI logs.
    result = call('/usr/bin/mariadb', '--no-defaults', '--protocol=socket', '--socket=' + str(SOCKET),
                  '--batch', '--skip-column-names', '--silent', input=statement,
                  capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError('Disposable SQL setup or cleanup refused')
    return result.stdout.strip()


def witness():
    result = call('/usr/bin/systemctl', 'show', '-p', 'ActiveState', '-p', 'MainPID',
                  '-p', 'InvocationID', UNIT, capture_output=True, text=True)
    state = dict(line.split('=', 1) for line in result.stdout.splitlines())
    assert state['ActiveState'] == 'active' and re.fullmatch(r'[0-9a-f]{32}', state['InvocationID'])
    mysql = pwd.getpwnam('mysql')
    assert SOCKET.resolve(strict=True) == SOCKET
    for directory in SOCKET.parents:
        info = directory.lstat()
        assert stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o022
        assert info.st_uid in ((0, mysql.pw_uid) if directory == SOCKET.parent else (0,))
    info = SOCKET.lstat()
    assert stat.S_ISSOCK(info.st_mode) and info.st_uid == mysql.pw_uid
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(str(SOCKET))
        pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    assert pid == int(state['MainPID']) and uid == mysql.pw_uid
    assert os.path.samestat(info, SOCKET.lstat())
    return [state['InvocationID'], info.st_dev, info.st_ino]


def socket_fd(expected):
    # Match the controller's original socket independently in the launch
    # namespace. A substituted socket, symlink or regular file is refused.
    assert witness() == expected
    fd = os.open(SOCKET, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if not stat.S_ISSOCK(info.st_mode) or [info.st_dev, info.st_ino] != expected[1:]:
        os.close(fd)
        raise ValueError('Socket identity changed before fixture mount')
    return fd


def php_mounts(base, work, project, mapping):
    sources = PrivateSources(project)
    try:
        with PinnedProject(project) as original:
            sources.root = mapped_view(original.root, work / 'code', mapping, readonly=True)
            sources.device = mount_id(sources.root)
            for i, relative in enumerate(SHARED_DATA):
                fd = open_directory(original.root, relative, original.device)
                try:
                    sources.writable[relative] = mapped_view(fd, work / f'write-{i}', mapping, readonly=False)
                finally:
                    os.close(fd)
        active = RuntimePlan(project, work / 'config/fpm.conf', work / 'sockets', mapped_data=True)
        args = active.argv(sources)
        mount = socket_fd(base['socket'])
        sources.fds.append(mount)
        args[args.index('--'):args.index('--')] = ['--ro-bind-fd', str(mount), str(SOCKET)]
        drop_credentials(mapping)
        os.chdir('/')
        exec_pinned(args, sources)
    finally:
        sources.close()


def cli_mounts(base, work, project, mapping, *, readonly, selected):
    with PinnedProject(project) as original, ExitStack() as cleanup:
        view = mapped_view(original.root, work / 'workspace', mapping, readonly=readonly)
        filter_fd = socket_filter()
        cleanup.callback(os.close, view)
        cleanup.callback(os.close, filter_fd)
        mounts = ()
        fds = [view, filter_fd]
        if selected:
            mount = socket_fd(base['socket'])
            cleanup.callback(os.close, mount)
            fds.append(mount)
            mounts = ('--ro-bind-fd', str(mount), str(SOCKET))
            for i, name in enumerate(('mysqlnd', 'pdo_mysql'), start=90):
                ini = str(PHP_CONFIG / f'mods-available/{name}.ini')
                mounts += ('--ro-bind', ini, f'/etc/php/devstack-cli/{i}-{name}.ini')
        command = sandbox_argv(view, None, None, filter_fd,
                               {'profile': 'read' if readonly else 'write-cli',
                                'argv': ['/usr/bin/php8.5', '/workspace/public/index.php']},
                               extra_mounts=mounts)
        drop_credentials(mapping)
        os.chdir('/')
        # Only the read-only original source witnesses and prechecked mount
        # FDs survive until Bubblewrap. Its existing helpers close setup FDs.
        exec_pinned(command, SimpleNamespace(fds=fds))


def launch(root, kind):
    assert kind in KINDS and root.parent == Path('/var/lib') and root.resolve() == root
    assert root.name.startswith(PREFIX)
    meta = root.stat()
    assert meta.st_uid == 0 and stat.S_IMODE(meta.st_mode) == 0o711
    plan = json.loads((root / 'plan.json').read_text())
    project = root / ('project-' + kind[-1])
    work = root / kind
    assert project.resolve() == project and work.resolve() == work
    mapping = IdMapping(*plan['source'], *plan['identities'][kind])
    make_mounts_private()
    if kind.startswith('php-'):
        php_mounts(plan, work, project, mapping)
    else:
        cli_mounts(plan, work, project, mapping, readonly=kind == 'ro-a', selected=kind in ('rw-a', 'rw-b'))


def fixture_files(root, slot, token, identity, source):
    path = root / ('project-' + slot)
    path.mkdir(mode=0o700)
    for rel in ('public', 'storage', 'bootstrap', 'bootstrap/cache', 'database'):
        (path / rel).mkdir(mode=0o700)
    (path / 'public/index.php').write_text(APP)
    (path / 'fixture.json').write_text(json.dumps({
        **identity,
        'socket': str(SOCKET), 'host_net': os.readlink('/proc/self/ns/net'),
        'other_db': f'dsproof{token}{"b" if slot == "a" else "a"}',
        'other_file': str(root / ('project-' + ('b' if slot == 'a' else 'a')) / 'fixture.json'),
    }))
    for item in (path, *path.rglob('*')):
        os.chown(item, *source)
        item.chmod(0o700 if item.is_dir() else 0o600)


def stop(unit):
    result = call('/usr/bin/systemctl', 'stop', unit, check=False, capture_output=True)
    state = call('/usr/bin/systemctl', 'show', '-p', 'LoadState', '-p', 'ActiveState',
                 '-p', 'ControlGroup', '-p', 'MainPID', '-p', 'ControlPID', unit, check=False,
                 capture_output=True, text=True)
    values = dict(line.split('=', 1) for line in state.stdout.splitlines() if '=' in line)
    if values.get('LoadState') == 'not-found':
        return
    assert result.returncode == 0 and values.get('ActiveState') in ('inactive', 'failed')
    assert values.get('MainPID') == values.get('ControlPID') == '0'
    if cgroup := values.get('ControlGroup'):
        assert cgroup == '/system.slice/' + unit
        events = Path('/sys/fs/cgroup') / cgroup[1:] / 'cgroup.events'
        assert not events.exists() or 'populated 0' in events.read_text().splitlines()


def start(root, kind, token):
    name = f'{PREFIX}{token}-{kind}.service'
    profile = (RUNTIME_SECURITY_PROPERTIES if kind.startswith('php-') else EXECUTOR_PROPERTIES)
    call('/usr/bin/systemd-run', '--quiet', '--collect', '--service-type=exec', '--unit=' + name,
         *([] if kind.startswith('php-') else ['--wait']),
         *profile, '--property=PrivateMounts=yes', '--property=KillMode=control-group',
         '--property=RuntimeMaxSec=120s', '--property=StandardOutput=file:' + str(root / kind / 'receipt'),
         '--setenv=GITHUB_ACTIONS=true', '--setenv=RUNNER_ENVIRONMENT=github-hosted',
         '--setenv=DEVSTACK_DB_SOCKET_CI=1', '--setenv=DEVSTACK_SYNTHETIC_HOST_AUTH=fixture',
         '/usr/bin/python3', '-I', '-S', '-B', str(Path(__file__).resolve()), str(root), kind,
         capture_output=True)
    return name


def fpm_query(root, kind):
    path = root / kind / 'sockets/php.sock'
    deadline = time.monotonic() + 10
    while not path.is_socket():
        if time.monotonic() >= deadline:
            raise TimeoutError('Isolated fixture PHP socket did not appear')
        time.sleep(0.05)
    result = subprocess.run(['/usr/bin/cgi-fcgi', '-bind', '-connect', str(path)],
                            env={**ENV, 'REQUEST_METHOD': 'GET',
                                 'SCRIPT_FILENAME': str(root / ('project-' + kind[-1]) / 'public/index.php')},
                            timeout=5, check=True, capture_output=True)
    _, sep, body = result.stdout.partition(b'\r\n\r\n')
    assert sep
    return json.loads(body)


def assert_open(result, identity, value):
    assert [result['uid'], result['gid']] == identity
    assert result['own_value'] == value
    assert all(result[key] is True for key in ('socket', 'driver', 'private_net', 'outside_hidden',
                                               'no_credentials', 'connected', 'schema_account',
                                               'sibling_denied', 'administration_denied'))


def exercise():
    initial = witness()
    token = secrets.token_hex(6)
    assert TOKEN.fullmatch(token)
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir='/var/lib'))
    root.chmod(0o711)
    # Dedicated high, unprivileged numeric pairs as in native execution, with
    # no account membership. Never allocate them if the runner has these IDs.
    identities = {kind: [1_500_100_000 + i, 1_500_100_000 + i] for i, kind in enumerate(KINDS)}
    assert all(uid not in {p.pw_uid for p in pwd.getpwall()} for uid, _ in identities.values())
    plan = root / 'plan.json'
    checkout = Path(__file__).stat()
    source = [checkout.st_uid, checkout.st_gid]
    assert all(value > 0 for value in source)
    assert not any(set(source) & set(pair) for pair in identities.values())
    plan.write_text(json.dumps({'socket': initial, 'source': source, 'identities': identities}))
    plan.chmod(0o600)
    units = []
    cleanup_sql = []
    try:
        for index, slot in enumerate(('a', 'b'), start=1):
            database, user, password = f'dsproof{token}{slot}', f'dsuser{token}{slot}', secrets.token_hex(24)
            sql(f'CREATE DATABASE {database};')
            cleanup_sql.append(f'DROP DATABASE {database};')
            sql(f"CREATE USER '{user}'@'localhost' IDENTIFIED BY '{password}';")
            cleanup_sql.append(f"DROP USER '{user}'@'localhost';")
            sql(f"GRANT ALL PRIVILEGES ON {database}.* TO '{user}'@'localhost';"
                f"CREATE TABLE {database}.proof (value INT); INSERT INTO {database}.proof VALUES ({index});")
            fixture_files(root, slot, token, {'db': database, 'user': user, 'password': password}, source)
        for kind in KINDS:
            work = root / kind
            work.mkdir(mode=0o711)
            if kind.startswith('php-'):
                config = work / 'config'
                config.mkdir(mode=0o755)
                (config / 'fpm.conf').write_text(fpm_config())
                sockets = work / 'sockets'
                sockets.mkdir(mode=0o700)
                os.chown(sockets, *identities[kind])
            unit = f'{PREFIX}{token}-{kind}.service'
            units.append(unit)
            start(root, kind, token)
            if kind in ('ro-a', 'rw-off-a'):
                result = json.loads((work / 'receipt').read_bytes())
                assert [result['uid'], result['gid']] == identities[kind]
                assert result['private_net'] and result['no_credentials'] and result['outside_hidden']
                assert not result['socket'] and not result['driver']
            elif kind.startswith('rw-'):
                assert_open(json.loads((work / 'receipt').read_bytes()), identities[kind], 1 if kind[-1] == 'a' else 2)
            else:
                assert_open(fpm_query(root, kind), identities[kind], 1 if kind[-1] == 'a' else 2)
        # Exact scoped Stop must leave the other PHP context operational.
        stop(units[0])
        assert_open(fpm_query(root, 'php-b'), identities['php-b'], 2)
        # Replacement within this hosted CI runner only; no workstation or
        # deployed service is touched. Existing PHP has the original inode.
        call('/usr/bin/systemctl', 'restart', UNIT, capture_output=True)
        assert witness() != initial
        try:
            old_fd = socket_fd(initial)
        except (AssertionError, ValueError):
            pass
        else:
            os.close(old_fd)
            raise AssertionError('Previous socket witness still authorized a launch')
        stale = fpm_query(root, 'php-b')
        assert stale['socket'] and not stale['connected']
        print('PASS: disposable isolated socket boundary, both PHP/CLI identities, scoped stop, stale socket refusal')
    finally:
        for unit in reversed(units):
            stop(unit)
        for statement in reversed(cleanup_sql):
            sql(statement)
        # Use the standard library only after all known mounted units stopped.
        import shutil
        reject_nested_mounts(root)
        shutil.rmtree(root)


if __name__ == '__main__':
    if (os.geteuid() != 0 or os.getenv('GITHUB_ACTIONS') != 'true'
            or os.getenv('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.getenv('DEVSTACK_DB_SOCKET_CI') != '1'
            or Path('/proc/1/comm').read_text().strip() != 'systemd'):
        raise SystemExit('Only for the disposable hosted database fixture')
    if len(sys.argv) == 1:
        exercise()
    elif len(sys.argv) == 3:
        launch(Path(sys.argv[1]), sys.argv[2])
    else:
        raise SystemExit('Unexpected fixture command')
