"""Private pair inside one Native workspace unit. No address or public listener.

The privileged end revalidates the protected grant for every check and open.
Only the dropped TLS helper receives a temporary one-repository credential.
No project worker ever inherits either descriptor.
"""
from contextlib import contextmanager, ExitStack
import os
import re
import signal
import socket
import struct
import threading


_REQUEST = struct.Struct('!cBQ')
_AWAITING = 'DEVSTACK AWAITING APPROVAL'


def validate_scope(scope, slug, session_id, run_id):
    from github_access import IDENTIFIER, validate_repositories
    from project_isolation_preflight import SLUG
    from paperclip_pc01 import uuid

    if (type(scope) is not dict or set(scope) != {'repositories', 'slug', 'session_id', 'revision', 'run_id'}
            or scope['run_id'] != uuid(run_id)
            or type(slug) is not str or scope['slug'] != slug or not SLUG.fullmatch(slug)
            or type(session_id) is not str or scope['session_id'] != session_id or not IDENTIFIER.fullmatch(session_id)
            or type(scope['revision']) is not str or not IDENTIFIER.fullmatch(scope['revision'])
            or not scope['repositories']):
        raise ValueError('Missing GitHub project binding')
    validate_repositories(scope['repositories'])


def _send(sock, data):
    if sock.send(data) != len(data):
        raise OSError('Incomplete private message')


def _serve(sock, scope, authorize):
    active = None
    with sock, ExitStack() as lease:
        while True:
            packet = sock.recv(_REQUEST.size + 1)
            if len(packet) != _REQUEST.size:
                return
            operation, write, repo = _REQUEST.unpack(packet)
            if (write > 1 or repo not in scope['repositories'].values()
                    or active is not None and active != (repo, write)):
                return
            if operation == b'X' and active:
                lease.close()
                active = None
                sock.settimeout(None)
                _send(sock, b'OK')
                continue
            if operation != b'C' and (operation != b'O' or active):
                return
            try:
                app = authorize(scope, repo, bool(write))
                if not callable(getattr(app, 'token', None)):
                    raise PermissionError
            except PermissionError as error:
                _send(sock, b'WAIT' if error.args == (_AWAITING,) else b'NO')
                continue
            if operation == b'C':
                _send(sock, b'OK')
                continue
            # One request at a time. A dead, malformed or silent peer exits
            # the stack and retires the token just like the normal close.
            ticket = lease.enter_context(app.token(repo, write=bool(write)))
            active = (repo, write)
            sock.settimeout(45)
            _send(sock, b'T ' + ticket.encode('ascii'))


class _Session:
    def __init__(self, sock, repositories):
        self._sock = sock
        self._lock = threading.RLock()
        self.repositories = repositories.copy()
        self.installation = self

    def _call(self, operation, repo, write):
        if type(repo) is not int or repo not in self.repositories.values() or type(write) is not bool:
            raise PermissionError
        with self._lock:
            try:
                self._sock.settimeout(45 if operation == b'O' else 15)
                _send(self._sock, _REQUEST.pack(operation, write, repo))
                result = self._sock.recv(4099)
            except OSError:
                self._sock.close()
                raise
            if result == b'WAIT':
                raise PermissionError(_AWAITING)
            if result == b'NO':
                raise PermissionError
            if operation == b'O' and re.fullmatch(rb'T [!-~]{1,4096}', result):
                return result[2:].decode('ascii')
            if operation != b'O' and result == b'OK':
                return True
            self._sock.close()
            raise OSError('Private GitHub channel unavailable')

    def authorize(self, repo_id, write):
        return self._call(b'C', repo_id, write)

    @contextmanager
    def token(self, repo_id, *, write):
        with self._lock:
            ticket = self._call(b'O', repo_id, write)
            try:
                yield ticket
            finally:
                self._call(b'X', repo_id, write)


def _terminate(*_):
    raise SystemExit


def start(scope):
    """Called only by the network helper after setns and before dropping UID."""
    if os.geteuid() != 0:
        raise PermissionError
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    if os.fork() == 0:
        try:
            client.close()
            from project_workspace import close_extra_fds
            close_extra_fds({server.fileno()})
            signal.signal(signal.SIGTERM, _terminate)
            from github_projects import authorize
            _serve(server, scope, authorize)
        finally:
            os._exit(0)
    server.close()
    return _Session(client, scope['repositories'])
