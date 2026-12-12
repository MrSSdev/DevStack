#!/usr/bin/env python3
"""Verify the stock App Server account boundary without login or task admission."""

import errno
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import tempfile


VERSION = 'codex-cli 0.170.0'
BINARY_SHA256 = '880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971'
CODEX = '/codex'
CODEX_HOME = '/state/home'
APP = 'pc01-codex-fixture-app'
WORKER = 'pc01-codex-fixture-work'
BASE_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
APP_ENV = {**BASE_ENV, 'HOME': CODEX_HOME, 'CODEX_HOME': CODEX_HOME}
WORKER_ENV = {**BASE_ENV, 'HOME': '/tmp/home'}
SYNTHETIC_PARENT = {'OPENAI_API_KEY': 'synthetic-only', 'HTTP_PROXY': 'http://127.0.0.1:1',
                    'CODEX_HOME': '/synthetic-parent-home'}
MARKER = 'isolation-canary'
CANARY = b'devstack-synthetic-control-file\n'
CONFIG = '''model_provider = "openai"
forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
web_search = "disabled"
sqlite_home = "/tmp"
log_dir = "/tmp"
[analytics]
enabled = false
[features]
apps = false
hooks = false
plugins = false
shell_snapshot = false
[shell_environment_policy]
inherit = "none"
'''


def signed_out_account(child):
    def send(message):
        child.stdin.write(json.dumps(message).encode() + b'\n')
        child.stdin.flush()

    def receive(expected):
        for _ in range(32):
            line = child.stdout.readline(65537)
            if not line.endswith(b'\n') or len(line) > 65536:
                raise RuntimeError('Invalid App Server frame')
            message = json.loads(line)
            if message.get('id') == expected and 'result' in message and 'error' not in message:
                return message['result']
            if 'id' in message or 'method' not in message:
                raise RuntimeError('Unexpected App Server reply or callback')
        raise RuntimeError('App Server reply was not observed')

    send({'id': 1, 'method': 'initialize', 'params': {
        'clientInfo': {'name': 'devstack-signed-out-preflight', 'version': '1'},
        'capabilities': {'experimentalApi': True}}})
    receive(1)
    send({'method': 'initialized'})
    send({'id': 2, 'method': 'account/read', 'params': {'refreshToken': False}})
    account = receive(2)
    return 'account' in account and account['account'] is None and account.get('requiresOpenaiAuth') is True


def process_boundary(pid, uid, gid):
    fields = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines())
    assert set(fields['Uid'].split()) == {str(uid)} and uid != 0
    assert set(fields['Gid'].split()) == {str(gid)} and gid != 0
    assert not fields['Groups'].split()
    assert int(fields['CapEff'].strip(), 16) == 0 and fields['NoNewPrivs'].strip() == '1'


def verify_offline(host_network_inode, uid, gid, env):
    assert dict(os.environ) == env, 'Unexpected environment'
    process_boundary('self', uid, gid)
    assert os.stat('/proc/self/ns/net').st_ino != host_network_inode
    interfaces = Path('/proc/net/dev').read_text().splitlines()[2:]
    assert {row.split(':')[0].strip() for row in interfaces} == {'lo'}
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            with socket.socket(family, socket.SOCK_STREAM):
                raise AssertionError('Offline context opened an IP socket')
        except OSError as error:
            assert error.errno == errno.EAFNOSUPPORT


def probe_app(host_network_inode, uid, gid):
    verify_offline(host_network_inode, uid, gid, APP_ENV)
    home = Path(CODEX_HOME)
    info = home.stat()
    config = home / 'config.toml'
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (uid, gid, 0o700)
    assert set(home.iterdir()) == {config} and config.read_text() == CONFIG
    assert os.statvfs(config).f_flag & os.ST_RDONLY
    version = subprocess.check_output([CODEX, '--version'], env=APP_ENV, text=True, timeout=5)
    assert version.strip() == VERSION
    with subprocess.Popen([CODEX, 'app-server', '--listen', 'stdio://'], env=APP_ENV,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child:
        try:
            assert signed_out_account(child), 'App Server account boundary is not signed out'
            process_boundary(child.pid, uid, gid)
            entries = Path(f'/proc/{child.pid}/environ').read_bytes().split(b'\0')
            assert {entry.decode() for entry in entries if entry} == {
                f'{name}={value}' for name, value in APP_ENV.items()
            }, 'Unexpected App Server environment'
            child.stdin.close()
            assert child.wait(timeout=5) == 0, 'App Server did not exit cleanly'
        finally:
            if child.poll() is None:
                child.kill()
    assert not os.path.lexists(home / 'auth.json'), 'Unexpected credential record'
    print('PASS stock App Server signed out, account/read without refresh, no auth.json')
    print('PASS dedicated App Server identity, private home, clean environment, IPv4/IPv6 prohibited')


def deny_read(path, expected_errno):
    try:
        # Never consume or print file contents, even if a fence fails.
        with Path(path).open('rb'):
            raise AssertionError('Worker opened the synthetic private-state marker')
    except OSError as error:
        assert error.errno == expected_errno


def probe_worker(host_network_inode, uid, gid, marker):
    verify_offline(host_network_inode, uid, gid, WORKER_ENV)
    deny_read(marker, errno.ENOENT)
    deny_read(Path(CODEX_HOME) / MARKER, errno.ENOENT)
    print('PASS separate sandboxed worker has no App Server mount, credential environment or IP sockets')


def identity(name):
    account = pwd.getpwnam(name)
    assert account.pw_uid > 0 and account.pw_gid > 0
    assert os.getgrouplist(name, account.pw_gid) == [account.pw_gid]
    return account.pw_uid, account.pw_gid


def run_child(command, ids, env, *, fds=()):
    uid, gid = ids
    subprocess.run(command, env=env, stdin=subprocess.DEVNULL, cwd='/',
                   user=uid, group=gid, extra_groups=(), pass_fds=fds, timeout=25, check=True)


def sandbox(script, ids, mode, env, filter_fd, mounts=(), extra=()):
    command = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
               '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
               '--seccomp', str(filter_fd), '--clearenv',
               '--ro-bind', '/usr/bin', '/usr/bin', '--ro-bind', '/usr/lib', '/usr/lib',
               '--ro-bind', '/usr/lib64', '/usr/lib64', '--symlink', 'usr/bin', '/bin',
               '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
               '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
               '--perms', '0700', '--dir', '/tmp/home',
               '--ro-bind', str(script), '/preflight.py', *mounts,
               '--chdir', env['HOME'], '--remount-ro', '/']
    for name, value in env.items():
        command.extend(('--setenv', name, value))
    command.extend(('/usr/bin/env', '-u', 'PWD', '/usr/bin/python3', '-I', '-S', '-B', '/preflight.py',
                    mode, str(os.stat('/proc/self/ns/net').st_ino), *map(str, ids), *map(str, extra)))
    run_child(command, ids, SYNTHETIC_PARENT, fds=(filter_fd,))


def run_ci(binary):
    if (os.geteuid() != 0 or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.uname().machine != 'x86_64'):
        raise SystemExit('Expected the opted-in, disposable GitHub-hosted Linux x64 job')
    # Reuse the executor's stock non-developer filter without starting an executor task.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'daemon'))
    from project_executor import socket_filter

    app, worker = identity(APP), identity(WORKER)
    assert app[0] != worker[0] and app[1] != worker[1]
    with tempfile.TemporaryDirectory(prefix='pc01-offline-account-', dir='/var/tmp') as directory:
        root = Path(directory)
        root.chmod(0o711)
        stock = root / 'codex'
        shutil.copyfile(binary, stock)
        with stock.open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == BINARY_SHA256, 'Unexpected stock binary hash'
        stock.chmod(0o555)
        script = root / 'probe.py'
        shutil.copyfile(__file__, script)
        script.chmod(0o444)
        config = root / 'config.toml'
        config.write_text(CONFIG)
        config.chmod(0o444)
        home = root / 'app-home'
        home.mkdir(mode=0o700)
        os.chown(home, *app)
        with os.fdopen(socket_filter(), 'rb') as policy:
            sandbox(script, app, '--app-probe', APP_ENV, policy.fileno(),
                    ('--bind', str(home), CODEX_HOME, '--ro-bind', str(config), CODEX_HOME + '/config.toml',
                     '--ro-bind', str(stock), CODEX))
            # The marker is introduced only after the clean-start check.
            marker = home / MARKER
            with marker.open('xb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                os.fchown(stream.fileno(), *app)
                stream.write(CANARY)
            run_child(['/usr/bin/python3', '-I', '-S', '-B', str(script), '--worker-dac', str(marker),
                       *map(str, worker)], worker, WORKER_ENV)
            policy.seek(0)
            sandbox(script, worker, '--worker-probe', WORKER_ENV, policy.fileno(), extra=(marker,))


if __name__ == '__main__':
    if sys.flags.optimize:
        raise SystemExit('Preflight assertions must be enabled')
    match sys.argv[1:]:
        case ['--offline-ci', binary]:
            run_ci(Path(binary))
        case ['--app-probe', network, uid, gid]:
            probe_app(int(network), int(uid), int(gid))
        case ['--worker-probe', network, uid, gid, marker]:
            probe_worker(int(network), int(uid), int(gid), marker)
        case ['--worker-dac', marker, uid, gid]:
            assert os.getresuid() == (int(uid),) * 3 and os.getresgid() == (int(gid),) * 3
            deny_read(marker, errno.EACCES)
            print('PASS separate worker UID denied by private-home permissions')
        case _:
            raise SystemExit('This fixture runs only in the opt-in hosted preflight job')
