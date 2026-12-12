#!/usr/bin/env python3
"""Verify the stock App Server account boundary without login or task admission."""

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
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
ENV = {'HOME': CODEX_HOME, 'CODEX_HOME': CODEX_HOME,
       'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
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


def unix_socket_filter(output):
    """Keep process-local Unix sockets available and deny other socket families."""
    class Comparison(ctypes.Structure):
        _fields_ = [('arg', ctypes.c_uint), ('op', ctypes.c_int),
                    ('datum_a', ctypes.c_uint64), ('datum_b', ctypes.c_uint64)]

    lib = ctypes.CDLL('libseccomp.so.2')
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                           ctypes.c_uint, ctypes.POINTER(Comparison)]
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    allow = 0x7fff0000  # SCMP_ACT_ALLOW
    deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
    compare = Comparison(0, 1, socket.AF_UNIX, 0)  # SCMP_CMP_NE
    context = lib.seccomp_init(allow)
    if not context:
        raise RuntimeError('Cannot initialize the offline socket filter')
    try:
        for name in (b'socket', b'socketpair'):
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0 or lib.seccomp_rule_add_array(context, deny, number, 1, ctypes.byref(compare)):
                raise RuntimeError('Cannot construct the offline socket filter')
        if lib.seccomp_export_bpf(context, output.fileno()):
            raise RuntimeError('Cannot export the offline socket filter')
    finally:
        lib.seccomp_release(context)
    output.seek(0)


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


def probe(host_network_inode, caller_uid):
    home = Path(CODEX_HOME)
    config = home / 'config.toml'
    assert dict(os.environ) == ENV and os.geteuid() == caller_uid != 0
    assert home.stat().st_uid == caller_uid and stat.S_IMODE(home.stat().st_mode) == 0o700
    assert set(home.iterdir()) == {config} and config.read_text() == CONFIG
    assert os.statvfs(config).f_flag & os.ST_RDONLY
    assert os.stat('/proc/self/ns/net').st_ino != host_network_inode
    interfaces = Path('/proc/net/dev').read_text().splitlines()[2:]
    assert {row.split(':')[0].strip() for row in interfaces} == {'lo'}
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            with socket.socket(family, socket.SOCK_STREAM):
                raise AssertionError('Offline context opened an IP socket')
        except OSError as error:
            assert error.errno == errno.EPERM
    version = subprocess.check_output([CODEX, '--version'], env=ENV, text=True, timeout=5)
    assert version.strip() == VERSION
    with subprocess.Popen([CODEX, 'app-server', '--listen', 'stdio://'], env=ENV,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child:
        try:
            assert signed_out_account(child), 'App Server account boundary is not signed out'
            status = Path(f'/proc/{child.pid}/status').read_text().splitlines()
            fields = dict(line.split(':', 1) for line in status)
            assert set(fields['Uid'].split()) == {str(caller_uid)}
            assert int(fields['CapEff'].strip(), 16) == 0 and fields['NoNewPrivs'].strip() == '1'
            child.stdin.close()
            assert child.wait(timeout=5) == 0, 'App Server did not exit cleanly'
        finally:
            if child.poll() is None:
                child.kill()
    assert not os.path.lexists(home / 'auth.json'), 'Unexpected credential record'
    print('PASS stock Codex App Server is signed out; no task or executor requested')
    print('PASS unprivileged process, fresh private home, IPv4 and IPv6 sockets denied')


def run(binary):
    if sys.flags.optimize or os.getuid() != os.geteuid() or os.geteuid() == 0:
        raise SystemExit('Run the fixture as an unprivileged user without Python optimization')
    if os.uname().machine != 'x86_64':
        raise SystemExit('This fixture pins the official Linux x64 package')
    with tempfile.TemporaryDirectory(prefix='devstack-codex-preflight-') as directory:
        work = Path(directory)
        stock = work / 'codex'
        shutil.copyfile(binary, stock)
        with stock.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != BINARY_SHA256:
                raise SystemExit('Codex binary SHA-256 does not match the reviewed pin')
        stock.chmod(0o500)
        config = work / 'config.toml'
        config.write_text(CONFIG)
        with tempfile.TemporaryFile(dir=work) as policy:
            unix_socket_filter(policy)
            command = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
                       '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
                       '--seccomp', str(policy.fileno()), '--clearenv',
                       '--ro-bind', '/usr/bin', '/usr/bin', '--ro-bind', '/usr/lib', '/usr/lib',
                       '--ro-bind', '/usr/lib64', '/usr/lib64', '--symlink', 'usr/bin', '/bin',
                       '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                       '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/state',
                       '--perms', '0700', '--dir', CODEX_HOME, '--chdir', CODEX_HOME,
                       '--ro-bind', str(stock), CODEX, '--ro-bind', str(config), CODEX_HOME + '/config.toml',
                       '--ro-bind', str(Path(__file__).resolve()), '/preflight.py', '--remount-ro', '/']
            for name, value in ENV.items():
                command.extend(('--setenv', name, value))
            command.extend(('/usr/bin/env', '-u', 'PWD', '/usr/bin/python3',
                            '-I', '-S', '-B', '/preflight.py', '--inside',
                            str(os.stat('/proc/self/ns/net').st_ino), str(os.getuid())))
            subprocess.run(command, env={}, stdin=subprocess.DEVNULL,
                           pass_fds=(policy.fileno(),), timeout=20, check=True)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--inside':
        probe(int(sys.argv[2]), int(sys.argv[3]))
    elif len(sys.argv) == 2:
        run(Path(sys.argv[1]))
    else:
        raise SystemExit('Usage: signed-out-app-server.py /path/to/verified/codex')
