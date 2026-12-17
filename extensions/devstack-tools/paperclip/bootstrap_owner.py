#!/usr/bin/python3 -ISB
"""Enroll a fresh private Paperclip owner and the DevStack Board connection.

The host installs and verifies the sealed helpers before launching Python.
Run inside the private Core network namespace BEFORE opening the bridge.
"""
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import pwd
import re
import resource
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time
import urllib.request

TOOLS = Path('/opt/devstack-paperclip-setup')
DAEMON = Path('/opt/devstack/daemon')
RUNTIME = Path('/etc/paperclip-sdk-check')
CORE = '/opt/paperclip-sdk-core-2026.1207.0-d9afd1d'
NODE = '/opt/paperclip-node-7fde7b8afa19/bin/node'
PORT = 17443
COMMIT = '89c6e38ad182962d6deb99f58580b822131316f2'
ORIGIN = 'https://paperclip.local'
EMAIL = 'paperclip@devstack.local'
LOCK = Path('/var/lib/devstack/paperclip-setup.lock')
CONFIRM = 'CREATE-SOLE-OWNER-AND-ENABLE-DEVSTACK-BOARD'


class Stop(Exception):
    """Only locally defined messages without response data may be printed."""


def require(condition, reason='Unexpected local setup state'):
    if not condition:
        raise Stop(reason)


def protected(path):
    for parent in path.parents:
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and not info.st_uid and not info.st_mode & 0o022)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not info.st_uid and not info.st_mode & 0o022 and info.st_nlink == 1)


def installed():
    require(os.geteuid() == os.getegid() == 0 and sys.flags.isolated and sys.flags.no_site
            and sys.dont_write_bytecode and Path(__file__) == TOOLS / 'bootstrap_owner.py')
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    protected(Path(__file__))
    protected(DAEMON / 'paperclip_projects.py')
    for path in DAEMON.glob('*.py'):
        protected(path)
    sys.pycache_prefix = '/dev/null'
    sys.path.append(str(DAEMON))
    import paperclip_projects as pp
    pp.sessions.check_installation()
    return pp


@contextmanager
def exclusive(pp):
    pp.protected_parents(LOCK)
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def idle(pp, fence):
    require(fence['mode'] == 'off' and pp.admission.read() == fence
            and not os.path.lexists(pp.admission.OWNER_RECOVERY_WITNESS)
            and pp.admin.owner_settled(), 'Close admission and settle Native first')
    records, markers = pp.admin.pilot_records()
    require(not markers and all(row['state'] in pp.sessions.TERMINAL
            for row in records.values() if row['request']['agent_id'] == pp.pc.AGENT),
            'Unsettled Paperclip authorization')


def tls():
    ca, leaf = RUNTIME / 'devstack-public-ca.pem', RUNTIME / 'tls.crt'
    for path in (ca, leaf):
        protected(path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.hostname_checks_common_name = False
    context.load_verify_locations(cafile=str(ca))
    der = ssl.PEM_cert_to_DER_cert(leaf.read_text(encoding='ascii'))
    return context, hashlib.sha256(der).hexdigest()


def isolation():
    require(not os.path.samefile('/proc/self/ns/net', '/proc/1/ns/net')
            and [name for _, name in socket.if_nameindex()] == ['lo'], 'Private namespace required')
    snapshot = {}
    for role in ('bridge', 'db', 'core', 'tls'):
        name = 'paperclip-sdk-check-' + role + '.service'
        properties = 'Id,MainPID,ActiveState,SubState,PrivateNetwork,User,WorkingDirectory,InvocationID,LoadState'
        lines = subprocess.check_output(
            ['/usr/bin/systemctl', 'show', '--all', '--property=' + properties, '--', name],
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, text=True,
            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        values = dict(line.split('=', 1) for line in lines.splitlines())
        require(values['Id'] == name)
        if role == 'bridge':
            require(values['LoadState'] in ('loaded', 'not-found')
                    and values['ActiveState'] == 'inactive' and values['MainPID'] == '0',
                    'Bridge must stay closed')
            continue
        pid = int(values['MainPID'])
        require(values['ActiveState'] == 'active' and values['SubState'] == 'running' and pid > 1)
        require(values['User'] == 'paperclip-sdk-check' + ('-tls' if role == 'tls' else ''))
        if role == 'core':
            protected(Path(NODE))
            require(values['WorkingDirectory'] == CORE and os.path.samefile('/proc/%d/exe' % pid, NODE))
        if role != 'db':
            require(values['PrivateNetwork'] == 'yes' and os.path.samefile('/proc/self/ns/net', '/proc/%d/ns/net' % pid))
        snapshot[role] = (pid, values['InvocationID'])
    return snapshot


def healthy(health, expected='ready', *, public=False):
    # Authenticated Paperclip omits authReady from the public health response.
    # Check that field only on the newly signed-in or authorized Board request.
    require(health['status'] == 'ok' and health['commit'] == COMMIT
            and health['deploymentMode'] == 'authenticated' and health['deploymentExposure'] == 'private'
            and health['bootstrapStatus'] == expected and health['bootstrapInviteActive'] is False
            and not health.get('cloud') and (expected != 'ready' or public or health.get('authReady') is True),
            'Unexpected build, security mode or bootstrap state')


def sole_owner(get, owner, companies):
    require(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', owner))
    users = get('admin/users')
    require(isinstance(users, list) and len(users) == 1 and users[0]['id'] == owner
            and users[0]['email'] == EMAIL and users[0]['isInstanceAdmin'] is True
            and users[0]['activeCompanyMembershipCount'] == len(companies), 'Unexpected instance users')
    for path in ('companies', 'companies?scope=accessible'):
        require([row['id'] for row in get(path)] == companies, 'Unexpected organization')


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


class FirstOwner:
    """Only the fixed local peer, with no redirects, retries, proxies or DNS."""
    def __init__(self, context, pin):
        self.context, self.pin = context, pin
        self.cookies = http.cookiejar.CookieJar()

    def request(self, path, body=None, *, board=None):
        request = urllib.request.Request(
            ORIGIN + '/api/' + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Accept': 'application/json', 'Origin': ORIGIN, 'Content-Type': 'application/json'})
        if board is None:
            self.cookies.add_cookie_header(request)
        else:
            require(body is None and re.fullmatch(r'[!-~]{16,2048}', board))
            request.add_header('Authorization', 'Bearer ' + board)
        conn = http.client.HTTPSConnection('paperclip.local', timeout=10, context=self.context)
        try:
            with socket.create_connection(('127.0.0.1', PORT), timeout=10) as raw:
                conn.sock = self.context.wrap_socket(raw, server_hostname='devstack.test')
            require(hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == self.pin,
                    'Private TLS certificate changed')
            conn.request(request.get_method(), request.selector, request.data, dict(request.header_items()))
            with conn.getresponse() as response:
                require(response.status in (200, 201) and response.headers.get_content_type() == 'application/json',
                        'Paperclip rejected a request (HTTP %d)' % response.status)
                if board is None:
                    self.cookies.extract_cookies(response, request)
                    require(all(cookie.secure and cookie.domain == 'paperclip.local' for cookie in self.cookies))
                raw = response.read(1_048_577)
                require(len(raw) <= 1_048_576)
                return json.loads(raw, object_pairs_hook=unique)
        finally:
            conn.close()

    def authorize(self, owner):
        sole_owner(self.request, owner, [])
        challenge = self.request('cli-auth/challenges', {'command': 'DevStack project catalogue',
                                 'clientName': 'DevStack', 'requestedAccess': 'board'})
        key = challenge['id']
        require(re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', key)
                and re.fullmatch(r'pcp_cli_auth_[0-9a-f]{48}', challenge['token'])
                and re.fullmatch(r'pcp_board_[0-9a-f]{48}', challenge['boardApiToken']))
        # Approve only the challenge created here, in the NEW owner's session.
        approval = self.request('cli-auth/challenges/' + key + '/approve', {'token': challenge['token']})
        require(approval['approved'] is True and approval['status'] == 'approved'
                and approval['userId'] == owner and approval['keyId']
                and approval['companyId'] is None and approval['agentId'] is None)
        auth = {'owner': owner, 'token': challenge['boardApiToken']}
        require(self.verify(auth) == approval['keyId'])
        return auth

    def verify(self, auth, companies=()):
        require(set(auth) == {'owner', 'token'})

        def get(path):
            return self.request(path, board=auth['token'])

        healthy(get('health'))
        me = get('cli-auth/me')
        require(me['userId'] == auth['owner'] and me['isInstanceAdmin'] is True
                and me['source'] == 'board_key' and me['keyId'] and me['companyIds'] == list(companies))
        sole_owner(get, auth['owner'], list(companies))
        return me['keyId']

    def bootstrap(self, stream):
        healthy(self.request('health'), 'bootstrap_pending')
        require(stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode), 'Expected password via private stdin pipe')
        value = stream.read(515)
        require(len(value) < 515)
        password = value.removesuffix(b'\n').removesuffix(b'\r').decode('utf-8')
        require(8 <= len(password.encode('utf-16-le')) // 2 <= 128 and not re.search(r'[\x00-\x1f\x7f]', password))
        try:
            account = self.request('auth/sign-up/email', {'name': 'Paperclip', 'email': EMAIL, 'password': password})
            del password, value
            owner = account['user']['id']
            require(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', owner) and account['user']['email'] == EMAIL
                    and len(self.cookies))
            del account
            signed_in = self.request('auth/get-session')
            require(signed_in['user']['id'] == owner and signed_in['user']['email'] == EMAIL)
            receipt = self.request('bootstrap/claim', {})
            require(receipt['claimed'] is True and receipt['userId'] == owner)
            healthy(self.request('health'))
            return self.authorize(owner)
        finally:
            if len(self.cookies):
                require(self.request('auth/sign-out', {}).get('success') is True)


def unprivileged_signup(api):
    """Only a restricted child sees the supplied password and session cookies."""
    info = os.fstat(0)
    require(stat.S_ISFIFO(info.st_mode) and not info.st_mode & 0o077
            and os.readlink('/proc/self/fd/0') == 'pipe:[%d]' % info.st_ino,
            'Expected password via anonymous stdin pipe')
    user = pwd.getpwnam('nobody')
    require(user.pw_uid > 0 and user.pw_gid > 0)
    reader, writer = os.pipe2(os.O_CLOEXEC)
    supervisor = os.getpid()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(reader)
            os.closerange(1, writer)
            os.closerange(writer + 1, resource.getrlimit(resource.RLIMIT_NOFILE)[0])
            os.chdir('/')
            os.setgroups([])
            os.setresgid(user.pw_gid, user.pw_gid, user.pw_gid)
            os.setresuid(user.pw_uid, user.pw_uid, user.pw_uid)
            require(os.getresuid() == (user.pw_uid,) * 3 and os.getresgid() == (user.pw_gid,) * 3 and not os.getgroups())
            # Linux clears PR_SET_PDEATHSIG on credential changes. Arm it
            # afterwards, before reading stdin or sending any request.
            libc = ctypes.CDLL(None)
            require(libc.prctl(4, 0, 0, 0, 0) == 0)  # PR_SET_DUMPABLE
            require(libc.prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == supervisor)
            data = json.dumps(api.bootstrap(sys.stdin.buffer)).encode()
            require(len(data) <= 4096 and os.write(writer, data) == len(data))
            os._exit(0)
        except BaseException:
            os._exit(1)
    os.close(writer)
    os.close(0)
    with os.fdopen(reader, 'rb') as pipe:
        raw = pipe.read(4097)
    require(os.waitpid(pid, 0)[1] == 0 and 0 < len(raw) <= 4096,
            'Signup, claim or CLI approval unconfirmed. Keep the bridge closed')
    return json.loads(raw, object_pairs_hook=unique)


def enroll(pp, api, guard):
    """Never claim an existing login or replace an unrelated enrollment."""
    guard()
    board, recovery = pp.BOARD, pp.admin.RECOVERY_ENROLLMENT
    for path in (board, recovery, pp.PENDING):
        pp.protected_parents(path)
    require(not os.path.lexists(pp.PENDING), 'Another pending Board link exists')
    existing = os.path.lexists(board)
    if existing:
        auth = pp.private(board)
    else:
        require(not os.path.lexists(recovery), 'Owner enrollment already exists')
        auth = unprivileged_signup(api)
    # Verify the exact enrolled identity on the same route independently
    # of the unprivileged child, now with no active enrollment session.
    api.verify(auth)
    enrollment = {'owner_user_id': auth['owner']}
    with pp.admission.operation_lock(time.monotonic() + 3):
        guard()
        require(not os.path.lexists(pp.PENDING))
        if existing:
            require(pp.private(board) == auth)
        else:
            require(not os.path.lexists(board) and not os.path.lexists(recovery))
            pp.sessions.replace_private(board, pp.sessions.encoded(auth))
        if not os.path.lexists(recovery):
            pp.sessions.replace_private(recovery, pp.sessions.encoded(enrollment))
        require(pp.private(board) == auth and pp.private(recovery) == enrollment, 'Owner enrollment mismatch')


def main():
    pp = installed()
    create = sys.argv[1:] == ['create', '--confirm', CONFIRM]
    require(create or sys.argv[1:] == ['check'], 'Expected check or explicit owner enrollment')
    services, fence = isolation(), pp.admission.read()
    api = FirstOwner(*tls())

    def guard():
        idle(pp, fence)
        require(isolation() == services and tls()[1] == api.pin and not os.path.lexists(pp.pc.CONFIG),
                'Unexpected service change or existing policy')

    if not create:
        guard()
        healthy(api.request('health'), 'bootstrap_pending')
        return 'isolated-bootstrap-pending'
    with exclusive(pp):
        enroll(pp, api, guard)
    return 'enrolled'


if __name__ == '__main__':
    try:
        print(json.dumps({'state': main()}))
    except Stop as exc:
        sys.exit('STOP: ' + str(exc))
    except Exception:
        sys.exit('STOP: owner enrollment unconfirmed. Keep the bridge closed.')
