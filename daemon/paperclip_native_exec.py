#!/usr/bin/env python3
"""One protected stdio stream for the registered native Codex executor."""
from array import array
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import resource
import select
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

MODE = 'native-exec'
ENVIRONMENT = 'devstack'
INSTALLED_RELAY = '/opt/devstack/daemon/paperclip_native_exec.py'
CODEX = Path('/opt/devstack-pc01-codex/codex')
CODEX_DIGEST = '880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971'
EXEC_CODEX = '/opt/pc01-codex'
RELAY_SOCKET = 'native-exec.sock'
RELAY_RECEIVE_SECONDS = 3
PYTHON = '/usr/bin/python3'
# Linux exposes this even on builds of Python that omit the symbolic name.
PEER_PIDFD = getattr(socket, 'SO_PEERPIDFD', 77)
AUTH_BYTES = 65_536
PRIVATE_PRP_PORT = 43127
SECOND_PRP_PORT = 43128

MANAGED_CODEX_DEFAULTS = '''cli_auth_credentials_store = "file"
forced_login_method = "chatgpt"
model_provider = "openai"
web_search = "disabled"
check_for_update_on_startup = false
'''
MANAGED_CODEX_ANALYTICS = '[analytics]\nenabled = false\n'
MANAGED_CODEX_CONFIG = MANAGED_CODEX_DEFAULTS + MANAGED_CODEX_ANALYTICS

# The selected Exec Server still enforces the task's filesystem and network profile.
MANAGED_NATIVE_CODEX_CONFIG = MANAGED_CODEX_DEFAULTS + 'mcp_servers = {}\n' + MANAGED_CODEX_ANALYTICS + '''
[agents]
enabled = false

[features]
code_mode = { enabled = false, direct_only_tool_namespaces = ["functions"] }
code_mode_host = { enabled = false, disable_in_process_fallback = true }
apps = false
plugins = false
hooks = false
shell_snapshot = false
goals = false
view_image = false
image_generation = false
multi_agent_v2 = false
sleep_tool = false
memories = false
request_permissions_tool = false
exec_permission_approvals = false
browser_use = false
computer_use = false
'''


@dataclass(frozen=True)
class RunnerHost:
    """Operator-provided immutable binary and private home for a fresh host Runner."""
    binary: Path
    digest: str
    uid: int
    gid: int
    home: Path
    codex_home: Path
    state: Path
    secondary: bool = False

    def verify_installation(self):
        from project_isolation_preflight import protected_control, protected_parents

        protected_parents(self.binary)
        protected_control(self.binary, directory=False)
        with self.binary.open('rb') as binary:
            if self.digest != 'sha256:' + hashlib.file_digest(binary, 'sha256').hexdigest():
                raise ValueError('Unverified host Runner binary')
        protected_parents(self.home)
        for directory in (self.home, self.codex_home, self.state):
            info = directory.lstat()
            if (not self.uid or not self.gid or not stat.S_ISDIR(info.st_mode)
                    or stat.S_IMODE(info.st_mode) != 0o700
                    or (info.st_uid, info.st_gid) != (self.uid, self.gid)):
                raise ValueError('Expected separate private Runner directories')

    def verify(self):
        self.verify_installation()
        if (self.codex_home != self.home / 'codex' or self.state != self.home / 'runner'
                or any(self.state.iterdir()) or (self.codex_home / 'environments.toml').exists()):
            raise ValueError('Native Runner requires a fresh private launch directory')
        # Core updates preserve the separately enrolled binary. Refuse an
        # incompatible build before qualification or staging any credentials.
        probe = subprocess.run([str(self.binary), 'reap-lineage', '--capabilities'],
                               user=self.uid, group=self.gid, extra_groups=(), cwd=self.home,
                               env={'PATH': '/usr/bin:/bin', 'HOME': str(self.home)}, timeout=3,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if probe.returncode or probe.stdout != b'retained-writer-v1\n':
            raise ValueError('The enrolled Runner does not support retained lineage')


def subscription_account(content):
    """Recognize the pinned Codex auth-file shape. Core owns account authority."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate Codex credential property')
            result[key] = value
        return result

    if type(content) is not str or not 0 < len(content.encode()) <= AUTH_BYTES:
        raise ValueError('Invalid managed Codex credential')
    try:
        credential = json.loads(content, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError('Invalid managed Codex credential') from None
    if (type(credential) is not dict or set(credential) - {'auth_mode', 'OPENAI_API_KEY', 'tokens', 'last_refresh'}
            or credential.get('OPENAI_API_KEY') is not None
            or credential.get('auth_mode', 'chatgpt') != 'chatgpt'):
        raise ValueError('Managed Codex subscription required')
    tokens = credential.get('tokens')
    if (type(tokens) is not dict or set(tokens) != {'id_token', 'access_token', 'refresh_token', 'account_id'}
            or not all(type(value) is str and value.strip() and '\x00' not in value for value in tokens.values())
            or len(tokens['account_id']) > 255):
        raise ValueError('Invalid managed Codex subscription tokens')
    return tokens['account_id']


class ManagedCodexAuth:
    """The SDK supplies one selected subscription to the existing local owner.

    The model and Exec Server never receive this object or any file from this
    home. After staging, the stock App Server alone refreshes the credential.
    """
    def __init__(self, host, account_identity, credential_identity, content):
        if not all(type(value) is str and 0 < len(value) <= 1024 and value.strip() and '\x00' not in value
                   for value in (account_identity, credential_identity)):
            raise ValueError('Invalid managed Codex account selection')
        self.host = host
        self._account_identity = account_identity
        self._account = subscription_account(content)
        self._input = content
        self._stage_attempted = False
        self._staged = False
        self._launching = False

    @staticmethod
    @contextmanager
    def directory(host):
        fd = os.open(host.codex_home, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if ((info.st_uid, info.st_gid) != (host.uid, host.gid)
                    or stat.S_IMODE(info.st_mode) != 0o700):
                raise ValueError('Unprotected managed Codex home')
            yield fd
        finally:
            os.close(fd)

    def stage(self, *, native_executor=False, browser=False):
        self._stage_attempted = True
        content, self._input = self._input, None
        if content is None:
            raise ValueError('Managed Codex credential was already consumed')
        config = MANAGED_NATIVE_CODEX_CONFIG if native_executor else MANAGED_CODEX_CONFIG
        if native_executor and browser:
            # The stock image tool reads through the sole selected Exec Server.
            config = config.replace('view_image = false', 'view_image = true')
        with self.directory(self.host) as directory:
            for name, value in (
                ('config.toml', config),
                ('auth.json', content),
            ):
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=directory)
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                        os.fchmod(stream.fileno(), 0o600)
                        os.fchown(stream.fileno(), self.host.uid, self.host.gid)
                        stream.write(value)
                except BaseException:
                    os.unlink(name, dir_fd=directory)
                    raise
            self._staged = True

    def launching(self):
        if not self._staged:
            raise ValueError('Managed Codex credential is not staged')
        # Mark the attempted exec before it can create any child. An ambiguous
        # spawn cannot discard a credential which an App Server may refresh.
        self._launching = True

    @classmethod
    def read_staged(cls, host):
        with cls.directory(host) as directory:
            fd = os.open('auth.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(stream.fileno())
                if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                        or (before.st_uid, before.st_gid) != (host.uid, host.gid)
                        or stat.S_IMODE(before.st_mode) != 0o600 or not 0 < before.st_size <= AUTH_BYTES):
                    raise ValueError('Unprotected managed Codex credential')
                content = stream.read(AUTH_BYTES + 1).decode('utf-8')
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                        after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError('Managed Codex credential changed during observation')
        return content

    def snapshot(self, account_identity):
        if account_identity != self._account_identity or not self._staged or not self._launching:
            raise ValueError('Managed Codex credential does not match this execution')
        content = self.read_staged(self.host)
        if subscription_account(content) != self._account:
            raise ValueError('Managed Codex subscription changed accounts')
        # Do not apply freshness/merge here. Core's native writeback does it.
        return {'type': 'auth-file', 'provider': 'codex', 'content': content}

    def forget(self, *, writeback_complete=False):
        self._input = None
        if self._launching and not writeback_complete:
            raise ValueError('Managed Codex writeback is unconfirmed')
        if self._staged:
            with self.directory(self.host) as directory:
                os.unlink('auth.json', dir_fd=directory)
            self._staged = False


def runner_runtime_cap_ms(limits):
    positive = []
    for key in ('maxRuntimeMs', 'maxLifetimeMs'):
        if key in limits:
            limit = limits[key]
            if type(limit) is not int or not 0 <= limit <= 2**53 - 1:
                raise ValueError('Invalid native launch limit')
            if limit:
                positive.append(limit)
    return min(positive) if positive else None


@contextmanager
def launch_runner(reservation, authorize_start, host, *, ticket, identity, version,
                  connect_url=None, managed_auth=None, launch_limits=None,
                  observe_spawn=None, observe_handoff=None, observe_pre_spawn=None,
                  checkpoint_dispatch=None, checkpoint_runner=None, checkpoint_reap=None):
    """Launch stock runnerd without inheriting the Exec Server descriptor.

    The inputs come from the trusted process owner, never from checkout code
    or an environment driver request directly.
    """
    import re
    from urllib.parse import urlsplit

    host.verify()
    if connect_url is None and managed_auth is None:
        raise ValueError('Native private PRP launch requires a managed Codex subscription')
    if managed_auth is not None and (type(managed_auth) is not ManagedCodexAuth or managed_auth.host != host):
        raise ValueError('Managed Codex credential is outside the selected host')
    task = reservation._assignment
    binding = reservation._grant_binding[1]
    identities = [binding['executor'][1:3]]
    if task.project_id is not None:
        identities.extend((binding['developer'], binding['pilot']))
    if any(host.uid == uid or host.gid == gid for uid, gid in identities):
        raise ValueError('Expected a dedicated Runner identity outside the checkout')
    fields = {'runnerInstanceId': '--runner-id', 'environmentLeaseId': '--environment-lease-id',
              'runId': '--run-id', 'normalizedSessionId': '--session-id', 'turnId': '--turn-id', 'itemId': '--item-id'}
    if (set(identity) != set(fields) or (identity['runId'], identity['environmentLeaseId']) != (task.run_id, task.lease_id)
            or any(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}', value) is None for value in identity.values())
            or not 0 < len(ticket) <= 65536 or '\x00' in ticket
            or re.fullmatch(r'[A-Za-z0-9._+-]{1,64}', version) is None):
        raise ValueError('Unbound native Runner launch')
    if connect_url is None:
        transport = ['--listen-address', '127.0.0.1', '--listen-port', str(SECOND_PRP_PORT if host.secondary else PRIVATE_PRP_PORT),
                     '--listen-path', private_prp_path(task.run_id)]
    else:
        route = urlsplit(connect_url)
        if (route.scheme != 'ws' or route.hostname != '127.0.0.1' or route.port is None
                or route.path != '/durableRecovery/connect' or route.username is not None or route.password is not None
                or route.query or route.fragment or managed_auth is not None):
            raise ValueError('Nonlocal PRP route or managed credentials on a fixture connection')
        transport = ['--connect-url', connect_url]
    argv = [str(host.binary), *transport, '--state-dir', str(host.state),
            '--runner-version', version, '--runner-digest', host.digest,
            '--lifecycle-mode', 'per_turn', '--reconnect-grace-ms', '1000']
    limits = launch_limits or {}
    runtime_cap_ms = runner_runtime_cap_ms(limits)
    for key, flag, ceiling in (('maxOutboxBytes', '--max-outbox-bytes', 16 * 1024 * 1024),
                               ('p0ReserveBytes', '--p0-reserve-bytes', 1024 * 1024)):
        if key in limits:
            number = limits[key]
            if type(number) is not int or not 0 < number <= ceiling:
                raise ValueError('Invalid native Runner launch budget')
            argv.extend((flag, str(number)))
    for name, flag in fields.items():
        argv.extend((flag, identity[name]))
    environment = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(host.home),
                   'CODEX_HOME': str(host.codex_home), 'PAPERCLIP_RUNNER_HOME_MODE': 'preconfigured',
                   'PAPERCLIP_RUNNER_BOOTSTRAP_TICKET': ticket}
    account = {'user': host.uid, 'group': host.gid, 'extra_groups': ()}
    try:
        with relay_listener(host) as (listener, relay_path):
            path = host.codex_home / 'environments.toml'
            config = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(config, 'w', encoding='utf-8') as stream:
                stream.write(app_environment(relay_path))
                stream.flush()
                os.fchown(stream.fileno(), host.uid, host.gid)
            callbacks = {'observe_pre_spawn': observe_pre_spawn}
            if checkpoint_dispatch is not None:
                callbacks['checkpoint_dispatch'] = checkpoint_dispatch
            with reservation.exec_server(authorize_start, **callbacks) as app:
                readonly = task.read_only or task.project_id is None
                if readonly:
                    # exec_server has confirmed this exact RO invocation and grant.
                    environment['PAPERCLIP_RUNNER_DEVSTACK_RO_EXECUTOR'] = '1'
                if managed_auth is not None:
                    try:
                        managed_auth.stage(native_executor=True, browser=(
                            not readonly and 'browser' in binding.get('services', ())))
                    except (OSError, ValueError, RuntimeError):
                        if observe_pre_spawn is not None:
                            observe_pre_spawn('credential_stage')
                        raise

                def spawn(remaining_ms):
                    # The protected launch gate supplies the remaining worker
                    # budget after credential staging and its durable claim.
                    # A zero remainder denotes the stream-owned, uncapped
                    # case, not an expired finite deadline (that raises).
                    runtime_ms = remaining_ms if runtime_cap_ms is None else (
                        min(remaining_ms, runtime_cap_ms) if remaining_ms else runtime_cap_ms)
                    if managed_auth is not None:
                        try:
                            managed_auth.launching()
                        except ValueError:
                            if observe_pre_spawn is not None:
                                observe_pre_spawn('credential_stage')
                            raise
                    if observe_pre_spawn is not None:
                        observe_pre_spawn('spawn_entered')
                    try:
                        process = spawn_runner([*argv, '--max-runtime-ms', str(runtime_ms)],
                                               host.home, environment, account)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        if observe_spawn is not None:
                            observe_spawn(None)
                        raise
                    if observe_spawn is not None:
                        observe_spawn(process)
                    return process

                process = reservation.launch_native_runner(app, spawn, observe_pre_spawn=observe_pre_spawn)
                started = None
                try:
                    if checkpoint_runner is not None:
                        # Keep the unreaped child's identity in memory before
                        # any durable write, including a failed directory sync.
                        started = process_start_ticks(process.pid)
                        checkpoint_runner(process.pid, started)
                    with serve_relay(listener, relay_path, host, process, reservation, app, observe_handoff):
                        yield process
                finally:
                    try:
                        reservation.fence()
                    finally:
                        drain_native_runner(process, host, account, started=started)
                        try:
                            if checkpoint_reap is not None:
                                checkpoint_reap()
                        finally:
                            # A checkpoint write failure must not hold up Stop
                            # after the native lineage was actually reaped.
                            reservation.native_host_drained()
    finally:
        if managed_auth is not None and not managed_auth._launching:
            managed_auth.forget()


def drain_native_runner(process, host, account, *, started=None):
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
    reap_lineage(host, process.pid, started, account)


def reap_lineage(host, pid, started, account):
    writer = str(pid) if started is None else f'{pid}:{started}'
    # Only the pinned Runner can confirm that its own App Server lineage drained.
    subprocess.run([str(host.binary), 'reap-lineage', '--state-dir', str(host.state),
                    '--runner-pid', writer], cwd=host.home, **account,
                   env={'PATH': '/usr/bin:/bin', 'HOME': str(host.home)},
                   check=True, timeout=12, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def private_prp_path(run_id):
    from paperclip_pc01 import uuid

    return '/api/runner/v1/connect/' + uuid(run_id)


def private_prp_endpoint(runner, run_id, generation, *, secondary=False):
    """Use native PRP authentication on the preconfigured private TLS route."""
    from paperclip_pc01 import uuid

    if not owns_prp_listener(runner, secondary=secondary):
        raise ValueError('Exact private Runner listener is unavailable')
    require_local_prp_name()
    return {'kind': 'authenticated_websocket', 'websocketUrl': 'wss://devstack.test' + private_prp_path(run_id),
            'generation': uuid(generation),
            'secretHeaders': [{'name': 'X-DevStack-Runner', 'value': '2'}] if secondary else []}


def require_local_prp_name():
    addresses = socket.getaddrinfo('devstack.test', 443, type=socket.SOCK_STREAM)
    if not addresses or any(family != socket.AF_INET or address[0] != '127.0.0.1'
                            for family, _, _, _, address in addresses):
        raise ValueError('DevStack PRP ingress did not resolve only to loopback')


def owns_prp_listener(runner, *, secondary=False):
    if runner.poll() is not None:
        return False
    fd_dir = Path(f'/proc/{runner.pid}/fd')
    port = SECOND_PRP_PORT if secondary else PRIVATE_PRP_PORT
    address = f'0100007F:{port:04X}'
    try:
        sockets = {os.readlink(fd) for fd in fd_dir.iterdir() if fd.is_symlink()}
        with Path(f'/proc/{runner.pid}/net/tcp').open(encoding='ascii') as net:
            next(net)
            listening = any(row[1] == address and row[3] == '0A' and f'socket:[{row[9]}]' in sockets
                            for row in map(str.split, net))
        return listening and runner.poll() is None
    except (OSError, StopIteration):
        return False


def process_start_ticks(pid):
    try:
        stat_line = Path(f'/proc/{pid}/stat').read_text(encoding='ascii')
    except FileNotFoundError:
        return None
    ticks = int(stat_line.rsplit(')', 1)[1].split()[19])
    if ticks <= 0:
        raise ValueError('Native process identity unavailable')
    return ticks


def spawn_runner(argv, cwd, environment, account):
    return subprocess.Popen(argv, cwd=cwd, env=environment, **account, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


@contextmanager
def relay_listener(host):
    # The launch profile's parent is root-owned and dedicated to this task.
    endpoint = host.home.parent / RELAY_SOCKET
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(endpoint))
        try:
            os.chown(endpoint, host.uid, host.gid)
            endpoint.chmod(0o600)
            listener.listen(1)
            yield listener, endpoint
        finally:
            endpoint.unlink(missing_ok=True)


def process_parent(pid):
    with Path(f'/proc/{pid}/status').open(encoding='ascii') as status:
        for line in status:
            if line.startswith('PPid:'):
                return int(line.split()[1])
    raise ValueError('Missing native relay parent identity')


def relay_arguments(endpoint):
    return [PYTHON, '-I', '-S', INSTALLED_RELAY, '--receive', str(endpoint)]


def verify_relay_peer(peer, endpoint, host, runner):
    pid, uid, gid = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if pid <= 1 or (uid, gid) != (host.uid, host.gid) or runner.poll() is not None:
        raise ValueError('Unexpected native relay identity')
    peer_fd = peer.getsockopt(socket.SOL_SOCKET, PEER_PIDFD)
    try:
        live = select.poll()
        live.register(peer_fd, select.POLLIN)
        process = Path(f'/proc/{pid}')
        parent = process_parent(pid)
        app = Path(f'/proc/{parent}')
        argv = (process / 'cmdline').read_bytes().split(b'\0')
        if (live.poll(0) or parent <= 1 or process_parent(parent) != runner.pid
                or not os.path.samefile(process / 'exe', PYTHON)
                or not os.path.samefile(app / 'exe', CODEX)
                or b'app-server' not in (app / 'cmdline').read_bytes().split(b'\0')
                or argv != [*map(os.fsencode, relay_arguments(endpoint)), b'']
                or runner.poll() is not None or live.poll(0)):
            raise ValueError('Native relay is not the pinned App Server child')
    finally:
        os.close(peer_fd)


@contextmanager
def serve_relay(listener, endpoint, host, runner, reservation, app, observe_handoff=None):
    closed = threading.Event()

    def handoff():
        try:
            peer, _ = listener.accept()
            deadline = time.monotonic() + RELAY_RECEIVE_SECONDS
            with peer:
                verify_relay_peer(peer, endpoint, host, runner)
                # No pathname remains for a second attach.
                endpoint.unlink()
                reservation.send_native_app_descriptor(
                    app, peer, relay_closed=closed, relay_deadline=deadline,
                    verify_peer=lambda: verify_relay_peer(peer, endpoint, host, runner))
                if observe_handoff is not None:
                    observe_handoff()
        except (OSError, ValueError, RuntimeError):
            # An unbound or stopped peer receives no descriptor.
            return

    accept = threading.Thread(target=handoff, daemon=True)
    accept.start()
    try:
        yield
    finally:
        closed.set()
        close_stream(listener)
        accept.join()


def mariadb_mounts(fd):
    if not stat.S_ISSOCK(os.fstat(fd).st_mode):
        raise ValueError('Expected a pinned MariaDB socket')
    mounts = ('--ro-bind-fd', str(fd), '/run/mysqld/mysqld.sock')
    for index, name in enumerate(('mysqlnd', 'pdo_mysql'), start=90):
        mounts += ('--ro-bind', f'/etc/php/8.5/mods-available/{name}.ini',
                   f'/etc/php/devstack-cli/{index}-{name}.ini')
    return mounts


def checkout_mounts(readonly, mariadb_fd):
    from project_isolation_preflight import protected_control, protected_parents

    protected_parents(CODEX)
    protected_control(CODEX, directory=False)
    with CODEX.open('rb') as binary:
        if hashlib.file_digest(binary, 'sha256').hexdigest() != CODEX_DIGEST:
            raise ValueError('Unverified stock Codex executable')
    mounts = ('--ro-bind', str(CODEX), EXEC_CODEX)
    if mariadb_fd is not None:
        if readonly:
            raise ValueError('Read-only Exec Server cannot mount MariaDB')
        mounts += mariadb_mounts(mariadb_fd)
    return mounts


def checkout_command(view_fd, filter_fd, *, readonly, mariadb_fd=None):
    from project_executor import sandbox_argv
    mounts = checkout_mounts(readonly, mariadb_fd)
    return sandbox_argv(view_fd, None, None, filter_fd, {
        'profile': 'read' if readonly else 'write-cli',
        'argv': [EXEC_CODEX, 'exec-server', '--listen', 'stdio'],
    }, extra_mounts=mounts, developer_tmp=not readonly)


def prepare_checkout(resources, view_fd, mapping, marker, *, readonly, mariadb_fd=None, workspace=None,
                     tool_endpoint=None, github=None):
    from types import SimpleNamespace
    from paperclip_pc01 import require_worker_window
    from project_executor import DEVELOPER_FILE_BYTES, EXECUTOR_FILE_BYTES, drop_credentials, socket_filter
    from project_executor_sessions import native_lease_socket
    from project_mounts import exec_pinned

    if github is not None:
        from github_channel import validate_scope
        if (readonly or workspace is None or tool_endpoint is not None or marker.get('mode') != MODE
                or marker.get('native_chat') or not marker.get('paperclip_binding')):
            raise ValueError('GitHub requires a registered Native Developer workspace')
        session, _, binding, _, _ = workspace
        request = session.request()
        if (request != binding.get('request') or request.get('profile') != 'developer'
                or ('mariadb' in binding.get('services', ())) != (mariadb_fd is not None)
                or not request.get('project_id') or request.get('session_id') != session.session_id):
            raise ValueError('GitHub project session changed')
        validate_scope(github, Path(binding['path']).name, session.session_id, marker.get('run_id'))

    view = os.dup(view_fd)
    resources.callback(os.close, view)
    pinned = SimpleNamespace(fds=[view])
    if mariadb_fd is not None:
        pinned.fds.append(mariadb_fd)
    tools = tool_endpoint is not None
    if tools:
        from paperclip_pc01 import QWEN_MODE
        from project_workspace import file_data
        if marker['mode'] != QWEN_MODE or readonly and mariadb_fd is not None:
            raise ValueError('Unexpected tool lease')
        source = file_data(Path(__file__).with_name('ai_project_tools.py').read_text(), pinned)
        resources.callback(os.close, int(source))
        mounts = mariadb_mounts(mariadb_fd) if mariadb_fd is not None else ()
    if workspace is None:
        filter_fd = socket_filter()
        resources.callback(os.close, filter_fd)
        pinned.fds.append(filter_fd)
        if tools:
            from project_executor import sandbox_argv
            command = sandbox_argv(view, None, source, filter_fd, {
                'profile': 'read' if readonly else 'write-cli',
                'argv': ['/usr/bin/python3', '-I', '-S', '/run/devstack-proof.py', 'paperclip',
                         'conversation' if marker.get('native_chat') else 'read-only' if readonly else 'developer'],
            }, extra_mounts=mounts, developer_tmp=not readonly)
        else:
            command = checkout_command(view, filter_fd, readonly=readonly, mariadb_fd=mariadb_fd)
    else:
        from project_workspace import prepare_network, workspace_args
        from project_browser import start_browser
        session, work, binding, release, lock = workspace
        services = binding['services']
        if (readonly or release is None or lock is None
                or (github is None and not set(services).intersection({'dependencies', 'browser', 'private_mail'}))):
            raise ValueError('Developer Tools are unavailable')
        if tools:
            mounts = (*mounts, '--ro-bind-data', source, '/run/programmer/project-tools.py')
        else:
            mounts = checkout_mounts(False, mariadb_fd)
        domain = binding['routing'][0]
        net, package_cert = prepare_network(mapping, Path(binding['path']).name, domain, lock, work,
                                           browser='browser' in services, dependencies='dependencies' in services,
                                           **({'github': github} if github is not None else {}))
        browser_dir = None
        if net is not None:
            try:
                browser_dir = start_browser(session, work, domain, release, net, native=True)
            finally:
                os.close(net)
        if ('browser' in services) != (browser_dir is not None):
            raise ValueError('Missing or unexpected project browser')
        pinned.path = work
        first = len(pinned.fds)
        try:
            command = workspace_args(pinned, view, mapping, binding, release, package_cert,
                                     browser_dir=browser_dir, private_mail='private_mail' in services,
                                     **({'github': True} if github is not None else {}),
                                     native_mounts=mounts, **({'project_tools': True} if tools else {}))
        finally:
            for fd in pinned.fds[first:]:
                resources.callback(os.close, fd)

    def launch():
        require_worker_window(marker)
        if 'native_owner_unit' in marker:
            from paperclip_native_lifetime import verify_lifetime_owner
            verify_lifetime_owner(marker['native_owner_unit'], marker['native_owner_invocation'])
        endpoint = tool_endpoint if tools else native_lease_socket(marker)
        if endpoint is None:
            raise ValueError('Native Exec Server lease is unavailable')
        if tools:
            with socket.socket(socket.AF_UNIX) as stream:
                stream.connect(str(endpoint))
                root_peer(stream)
                os.dup2(stream.fileno(), 0)
        else:
            attach_checkout_stdio(endpoint)
        drop_credentials(mapping)
        hard_limit = EXECUTOR_FILE_BYTES if readonly else DEVELOPER_FILE_BYTES
        if resource.getrlimit(resource.RLIMIT_FSIZE) != (EXECUTOR_FILE_BYTES, hard_limit):
            raise ValueError('Native Exec Server inherited unexpected file bounds')
        if not readonly:
            # fd 2 still leads to the protected unit output file. Keep that
            # file bounded; stock Exec Server delivers tool stderr over stdio.
            with open(os.devnull, 'wb', buffering=0) as sink:
                os.dup2(sink.fileno(), 2)
            resource.setrlimit(resource.RLIMIT_FSIZE, (hard_limit, hard_limit))
        os.chdir('/')
        exec_pinned(command, pinned)

    return launch


def root_peer(stream):
    pid, uid, _ = struct.unpack('3i', stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != 0 or pid <= 1:
        raise ValueError('Unverified native Exec Server peer')
    return pid


def peer_cgroup(stream):
    return Path(f'/proc/{root_peer(stream)}/cgroup').read_text().splitlines()


def attach_checkout_stdio(endpoint):
    # The controller checks the session, marker and systemd invocation before
    # calling this. The boot-local endpoint is inside a root-only directory.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.connect(str(endpoint))
        root_peer(stream)
        os.dup2(stream.fileno(), 0)
        os.dup2(stream.fileno(), 1)


def close_stream(stream, direction=socket.SHUT_RDWR):
    try:
        stream.shutdown(direction)
    except OSError:
        pass


@contextmanager
def app_stream(worker, owner):
    """Bridge two preopened streams. The app owns only the peer of owner."""
    def copy(origin, target):
        try:
            while data := origin.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        finally:
            close_stream(target, socket.SHUT_WR)

    threads = []
    try:
        for origin, target in ((worker, owner), (owner, worker)):
            thread = threading.Thread(target=copy, args=(origin, target), daemon=True)
            thread.start()
            threads.append(thread)
        yield
    finally:
        close_stream(worker)
        close_stream(owner)
        for thread in threads:
            thread.join()


def app_environment(endpoint):
    """Stock environments.toml fragment for the one task-only relay."""
    if not isinstance(endpoint, Path) or not endpoint.is_absolute() or endpoint.name != RELAY_SOCKET:
        raise ValueError('Missing native Exec Server relay endpoint')
    args = relay_arguments(endpoint)[1:]
    return (f'default = "{ENVIRONMENT}"\ninclude_local = false\n[[environments]]\n'
            f'id = "{ENVIRONMENT}"\nprogram = "/usr/bin/python3"\nargs = {json.dumps(args)}\n')


def relay(stream, source, destination):
    """Pass only stock stdio bytes. EOF on input closes the executor's stdin."""
    def send():
        try:
            while data := source.read1(65536):
                stream.sendall(data)
        except OSError:
            pass
        finally:
            close_stream(stream, socket.SHUT_WR)

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    try:
        with stream.makefile('rb') as reader:
            # read1 returns a protocol frame as soon as its bytes are available.
            while data := reader.read1(65536):
                destination.write(data)
                destination.flush()
    except BrokenPipeError:
        pass
    finally:
        close_stream(stream)


def receive_app_descriptor(peer):
    received = array('i')
    payload, control, flags, _ = peer.recvmsg(1, socket.CMSG_SPACE(received.itemsize), socket.MSG_CMSG_CLOEXEC)
    for level, kind, data in control:
        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            received.frombytes(data[:len(data) - len(data) % received.itemsize])
    if payload != b'S' or len(received) != 1 or flags & socket.MSG_CTRUNC:
        for fd in received:
            os.close(fd)
        raise ValueError('Unconfirmed native Exec Server descriptor')
    return received[0]


def main(argv):
    if (os.geteuid() == 0 or not sys.flags.isolated or not sys.flags.no_site
            or len(argv) != 2 or argv[0] != '--receive'):
        raise ValueError('Expected a trusted App Server stdio invocation')
    endpoint = Path(argv[1])
    app_environment(endpoint)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(RELAY_RECEIVE_SECONDS)
        peer.connect(str(endpoint))
        root_peer(peer)
        fd = receive_app_descriptor(peer)
    with socket.socket(fileno=fd) as stream:
        if stream.family != socket.AF_UNIX or stream.type != socket.SOCK_STREAM:
            raise ValueError('Expected a protected Unix stream')
        stream.getpeername()
        root_peer(stream)
        relay(stream, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (OSError, ValueError):
        sys.exit('Native Exec Server stdio unavailable')
