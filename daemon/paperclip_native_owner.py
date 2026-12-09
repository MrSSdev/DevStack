"""Private SDK lifecycle endpoint for the installed native Paperclip driver."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

if __name__ == '__main__':
    # Python isolated mode omits the script directory. Load installed modules
    # only after checking the fixed entrypoint and every parent.
    entrypoint = Path(__file__).absolute()
    if (entrypoint != Path('/opt/devstack/daemon/paperclip_native_owner.py')
            or os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site or len(sys.argv) != 1):
        sys.exit('Protected native owner unavailable')
    try:
        for path in (*entrypoint.parents, entrypoint):
            info = path.lstat()
            kind = stat.S_ISREG if path == entrypoint else stat.S_ISDIR
            if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError('Unprotected native owner installation')
    except (OSError, ValueError):
        sys.exit('Protected native owner unavailable')
    sys.dont_write_bytecode = True
    sys.path.append(str(entrypoint.parent))

import paperclip_native_exec as native
from paperclip_pc01 import NativeTaskAssignment, json_object, load_policy, uuid
from project_executor_sessions import ERRORS, PendingNativeStart, private_file, registry_lock
from project_isolation_preflight import protected_control, protected_parents


CONFIG = Path('/etc/devstack/paperclip-native.json')
RUNTIME = Path('/run/devstack-paperclip-native')
CODEX = str(native.CODEX)
FRAME_BYTES = 256 * 1024
PROVIDER = 'devstack-native'
IDENTITY = {'runnerInstanceId', 'environmentLeaseId', 'runId', 'normalizedSessionId', 'turnId', 'itemId'}
SCOPE = {'companyId', 'environmentId', 'issueId', 'agentId', 'runId'}
TLS_CA = Path('/var/lib/devstack/ca/rootCA.pem')


def expected_core(conn, settings):
    pid, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    account = pwd.getpwnam(settings['core_user'])
    if pid <= 1 or uid == 0 or uid != account.pw_uid:
        raise ValueError('Unverified native SDK peer')
    live = conn.getsockopt(socket.SOL_SOCKET, native.PEER_PIDFD)
    try:
        watch = select.poll()
        watch.register(live, select.POLLIN)
        expected = subprocess.check_output(
            ['/usr/bin/systemctl', 'show', '--property=MainPID', '--value', '--', settings['core_unit']],
            timeout=3).strip()
        if expected != str(pid).encode() or watch.poll(0):
            raise ValueError('Native SDK peer is not the enrolled Core process')
    finally:
        os.close(live)


def load_settings():
    protected_parents(CONFIG)
    with os.fdopen(private_file(CONFIG, 4096), 'rb') as stream:
        settings = json_object(stream.read(4096))
    if (set(settings) != {'core_user', 'core_unit', 'runner_user', 'version', 'runner', 'digest'}
            or re.fullmatch(r'[A-Za-z0-9_.@-]+\.service', settings['core_unit']) is None
            or re.fullmatch(r'[A-Za-z0-9._+-]{1,64}', settings['version']) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', settings['digest']) is None
            or settings['runner'] != '/opt/devstack/paperclip-native/paperclip-runnerd'):
        raise ValueError('Invalid protected native owner configuration')
    binary = Path(settings['runner'])
    protected_parents(binary)
    protected_control(binary, directory=False)
    with binary.open('rb') as stream:
        if settings['digest'] != 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest():
            raise ValueError('Wrong enrolled Runner artifact')
    return settings


def verify_local_profile():
    native.require_local_prp_name()
    workspace = Path('/workspace')
    protected_parents(workspace)
    protected_control(workspace, directory=True)
    if any(workspace.iterdir()):
        raise ValueError('Trusted App Server requires an empty host workspace')
    protected_parents(TLS_CA)
    protected_control(TLS_CA, directory=False)
    context = ssl.create_default_context(cafile=str(TLS_CA))
    with socket.create_connection(('127.0.0.1', 443), timeout=2) as conn:
        with context.wrap_socket(conn, server_hostname='devstack.test') as tls:
            if tls.version() not in ('TLSv1.2', 'TLSv1.3'):
                raise ValueError('Native local PRP TLS is unavailable')


class Allocation:
    def __init__(self, settings, scope, creation, expiry):
        if set(scope) != SCOPE:
            raise ValueError('Invalid native scope')
        for value in (*scope.values(), creation):
            uuid(value)
        policy = load_policy()
        if (scope['companyId'], scope['agentId']) != (policy['company_id'], policy['agent_id']):
            raise ValueError('Native scope is not enrolled')
        verify_local_profile()
        now = int(time.time() * 1000)
        if expiry is not None and (type(expiry) is not int or expiry <= now):
            raise ValueError('The SDK lease expired')
        self.expiry = min(expiry or now + 120_000, now + 120_000)
        self.scope = scope.copy()
        self.id = creation
        self.settings = settings
        self.prepared = None
        self.reservation = None
        self.generation = None
        self.managed = None
        self.process = None
        self.worker = None
        self.stopped = threading.Event()
        self.drained = threading.Event()
        self.completed = False
        self.credential_observed = False
        self.exit_code = None
        account = pwd.getpwnam(settings['runner_user'])
        if not account.pw_uid or account.pw_uid == pwd.getpwnam(settings['core_user']).pw_uid:
            raise ValueError('Native Runner requires its own non-Core account')
        protected_parents(RUNTIME)
        protected_control(RUNTIME, directory=True)
        # The socket admits one Core channel. A prior private directory left
        # by an interrupted owner is not an authority to read or start anew.
        if any(RUNTIME.iterdir()):
            raise ValueError('Prior native allocation requires reconciliation')
        self.root = Path(tempfile.mkdtemp(prefix='task-', dir=RUNTIME))
        self.root.chmod(0o711)
        home = self.root / 'private'
        self.host = native.RunnerHost(Path(settings['runner']), settings['digest'], account.pw_uid, account.pw_gid,
                                      home, home / 'codex', home / 'runner')
        try:
            for path in (home, self.host.codex_home, self.host.state):
                path.mkdir(mode=0o700)
                os.chown(path, account.pw_uid, account.pw_gid)
        except BaseException:
            shutil.rmtree(self.root)
            raise

    def prepare(self, project_id, identity, account_identity, read_only):
        if self.stopped.is_set() or self.reservation is not None or set(identity) != IDENTITY:
            raise ValueError('Protected preparation is unavailable')
        if (identity['runId'] != self.scope['runId']
                or any(not isinstance(v, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}', v) is None
                       for v in identity.values())):
            raise ValueError('Prepared Runner identity changed')
        row = NativeTaskAssignment(self.scope['companyId'], self.scope['environmentId'], identity['environmentLeaseId'],
                                   self.id, self.scope['runId'], self.scope['issueId'], self.scope['agentId'], project_id,
                                   read_only=read_only)
        with registry_lock(blocking=False):
            _, session, revision = PendingNativeStart.project_grant(row)
            grant = PendingNativeStart.grant_identity(session, revision)
        if (not isinstance(account_identity, str) or not account_identity.strip()
                or len(account_identity) > 1024 or '\x00' in account_identity):
            raise ValueError('Invalid managed account binding')
        config_id = self.id + (':protected-read-only' if row.read_only else ':protected')
        attempt = (row, identity.copy(), account_identity, config_id, grant)
        if self.prepared is not None and self.prepared != attempt:
            raise ValueError('Protected preparation changed')
        self.prepared = attempt
        return {'configurationId': config_id, 'home': str(self.host.home), 'codexHome': str(self.host.codex_home),
                'state': str(self.host.state), 'cwd': '/workspace', 'command': CODEX}

    def request_start(self, request):
        if self.stopped.is_set() or self.reservation is not None or self.prepared is None:
            raise ValueError('Protected start is unavailable')
        assignment, identity, account, config_id, grant = self.prepared
        gate, launch = request['gate'], request['launch']
        now = int(time.time() * 1000)
        proof = json.dumps({'configurationId': config_id, 'projectIds': [assignment.project_id], 'provider': 'openai'},
                           separators=(',', ':'), sort_keys=True).encode()
        if (request['identity'] != identity or request.get('readOnly') is not assignment.read_only
                or gate['leaseId'] != assignment.lease_id
                or gate['projectId'] != assignment.project_id or gate['projectAuthDigest'] != hashlib.sha256(proof).hexdigest()
                or type(gate['deadlineAtMs']) is not int or not now < gate['deadlineAtMs'] <= min(self.expiry, now + 15_000)
                or launch['runnerVersion'] != self.settings['version'] or launch['runnerDigest'] != self.settings['digest']
                or launch['lifecyclePolicy'] != {'mode': 'per_turn', 'idleTimeoutMs': None}):
            raise ValueError('Native launch scope changed')
        ticket = request['ticket']
        if not isinstance(ticket, str) or not 0 < len(ticket) <= 65_536 or '\x00' in ticket:
            raise ValueError('Invalid PRP bootstrap input')
        for key in ('maxRuntimeMs', 'maxLifetimeMs', 'maxOutboxBytes', 'p0ReserveBytes'):
            if key in launch and (type(launch[key]) is not int or launch[key] < 0):
                raise ValueError('Invalid native launch limit')
        if not 0 < launch['p0ReserveBytes'] < launch['maxOutboxBytes'] <= 16 * 1024 * 1024 or launch['p0ReserveBytes'] > 1024 * 1024:
            raise ValueError('Invalid native PRP budget')
        managed = request.get('managed')
        if managed is None:
            raise ValueError('Missing selected managed subscription')
        credential = managed['credential']
        if (managed['accountIdentity'] != account
                or (credential['type'], credential['provider']) != ('auth-file', 'codex')):
            raise ValueError('Managed Codex credential belongs to another selection')
        self.managed = native.ManagedCodexAuth(self.host, account, managed['credentialIdentity'], credential['content'])
        self.generation = uuid(gate['generation'])
        self.deadline = time.monotonic() + (gate['deadlineAtMs'] - now) / 1000
        self.reservation = PendingNativeStart(assignment, self.generation, deadline=self.deadline, prepared_grant=grant)
        self.launch_spec = ticket, launch
        return {'generation': self.generation}

    def decide_start(self, generation, allowed):
        if (self.stopped.is_set() or self.reservation is None or self.worker is not None
                or generation != self.generation):
            raise ValueError('No matching native start decision')
        ticket, launch = self.launch_spec
        self.launch_spec = None
        if allowed is not True or time.monotonic() >= self.deadline:
            self.stop()
            raise ValueError('Core did not authorize this native launch')
        _, identity, _, _, _ = self.prepared

        def execute():
            try:
                with native.launch_runner(
                    self.reservation, lambda current, *, deadline: current == generation and time.monotonic() < deadline,
                    self.host, ticket=ticket, identity=identity, version=self.settings['version'],
                    managed_auth=self.managed, launch_limits=launch,
                ) as runner:
                    self.process = runner
                    while runner.poll() is None and not self.stopped.wait(0.05):
                        if self.reservation.native_stop_requested():
                            self.stopped.set()
                            break
                    self.exit_code = runner.poll()
                self.drained.set()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                self.stopped.set()
                # A controller Stop can win before host launch. Accept only
                # its exact receipt (or finish settling this same run).
                try:
                    self.confirm_stop()
                except ERRORS:
                    pass

        self.worker = threading.Thread(target=execute, daemon=True)
        self.worker.start()
        return None

    def observe(self):
        if self.drained.is_set():
            result = {'phase': 'cancelled' if self.stopped.is_set() else 'completed' if self.exit_code == 0 else 'failed',
                      'taskId': self.id, 'runId': self.scope['runId'],
                      'executionStopped': True, 'preparationStopped': True}
            if self.exit_code is not None:
                result['exitCode'] = self.exit_code
            return result
        return {'phase': 'running' if self.process is not None and native.owns_prp_listener(self.process) else 'preparing'}

    def connection(self):
        if self.stopped.is_set() or self.process is None:
            raise ValueError('Native private connection is unavailable')
        return native.private_prp_endpoint(self.process, self.scope['runId'], self.generation)

    def state(self):
        _, identity, _, _, _ = self.prepared
        directory = os.open(self.host.state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            parent = os.fstat(directory)
            if (parent.st_uid, parent.st_gid, stat.S_IMODE(parent.st_mode)) != (self.host.uid, self.host.gid, 0o700):
                raise ValueError('Native Runner state directory changed')
            fd = os.open('runner-state.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=directory)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (info.st_uid, info.st_gid) != (self.host.uid, self.host.gid)
                        or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4 * 1024 * 1024):
                    raise ValueError('Unprotected Runner state')
                disk = json_object(stream.read(4 * 1024 * 1024 + 1))
        finally:
            os.close(directory)
        if (disk.get('schema') != 'paperclip.runner.durable.state.v1'
                or any(disk.get(k) != v for k, v in identity.items())
                or disk.get('lifecycle') not in ('ready', 'suspended', 'closed', 'recoverable_failure')):
            raise ValueError('Native checkpoint does not match this task')
        return {**identity, 'schema': disk['schema'], 'lifecycle': disk['lifecycle']}

    def credentials(self, account_identity):
        if (not self.drained.is_set() or self.prepared is None or not account_identity
                or self.prepared[2] != account_identity):
            raise ValueError('Managed Codex credential requires an exact drained task')
        if self.completed or self.managed is None or not self.managed._launching:
            return None
        snapshot = self.managed.snapshot(account_identity)
        self.credential_observed = True
        return snapshot

    def confirm_stop(self):
        receipt = self.reservation.stop()
        if receipt.get('settlement') != 'confirmed' or receipt.get('run_id') != self.scope['runId']:
            raise ValueError('DevStack stop is unconfirmed')
        self.drained.set()

    def stop(self):
        self.stopped.set()
        self.launch_spec = None
        if self.reservation is None:
            self.drained.set()
        else:
            self.reservation.fence()
            if self.worker is not None:
                self.worker.join(10)
                if self.worker.is_alive():
                    raise ValueError('Native Runner stop is unconfirmed')
            self.confirm_stop()
        if self.managed is not None and not self.managed._launching:
            self.managed.forget()
        return None

    def complete(self):
        # Core performs its native copyback before calling complete.
        self.stop()
        if self.managed is not None and not self.completed:
            if self.managed._launching and not self.credential_observed:
                raise ValueError('Managed Codex writeback is unconfirmed')
            self.managed.forget(writeback_complete=True)
        self.completed = True

    def retire(self):
        self.stop()
        if not self.can_retire():
            raise ValueError('Managed Codex writeback is unconfirmed')

    def can_retire(self):
        return self.drained.is_set() and (self.completed or self.managed is None or not self.managed._launching)

    def cleanup(self):
        self.stop()
        if self.can_retire():
            shutil.rmtree(self.root)


def decode(stream):
    row = stream.readline(FRAME_BYTES + 1)
    if not row:
        return None
    if len(row) > FRAME_BYTES or not row.endswith(b'\n'):
        raise ValueError('Invalid private SDK frame')
    frame = json_object(row)
    if set(frame) != {'id', 'op', 'params'} or type(frame['id']) is not int or type(frame['params']) is not dict:
        raise ValueError('Invalid private SDK request')
    return frame


def serve(conn, settings):
    expected_core(conn, settings)
    allocation = None
    retired = None
    with conn.makefile('rb') as stream:
        try:
            while (frame := decode(stream)) is not None:
                response = {'id': frame['id']}
                operation, params = frame['op'], frame['params']
                try:
                    if operation == 'acquire':
                        if retired and retired['taskId'] == params['creationId']:
                            raise ValueError('Native acquisition was already retired')
                        if allocation is not None and allocation.can_retire() and allocation.id != params['creationId']:
                            retired = allocation.observe()
                            allocation.cleanup()
                            allocation = None
                        if allocation is None:
                            allocation = Allocation(settings, params['scope'], params['creationId'], params['expiresAt'])
                        if (allocation.id != params['creationId'] or allocation.scope != params['scope']
                                or allocation.stopped.is_set()):
                            raise ValueError('A different native allocation is active')
                        value = {'taskId': allocation.id, 'expiresAt': allocation.expiry, 'runner': {
                            'digest': settings['digest'], 'version': settings['version']}}
                    elif retired and params.get('taskId') == retired['taskId'] and operation in ('stop', 'complete', 'retire', 'status'):
                        value = retired if operation == 'status' else None
                    elif allocation is None or params.pop('taskId', None) != allocation.id:
                        raise ValueError('Unknown protected native task')
                    elif operation == 'prepare':
                        value = allocation.prepare(params['projectId'], params['identity'], params.get('accountIdentity'),
                                                   params['readOnly'])
                    elif operation == 'request_start':
                        value = allocation.request_start(params)
                    elif operation == 'decide_start':
                        value = allocation.decide_start(params['generation'], params['allowed'])
                    elif operation == 'status':
                        value = allocation.observe()
                    elif operation == 'connection':
                        value = allocation.connection()
                    elif operation == 'state':
                        value = allocation.state()
                    elif operation == 'credentials':
                        value = allocation.credentials(params['accountIdentity'])
                    elif operation == 'stop':
                        value = allocation.stop()
                    elif operation == 'complete':
                        value = allocation.complete()
                    elif operation == 'retire':
                        value = allocation.retire()
                    else:
                        raise ValueError('Unsupported private SDK method')
                    response['result'] = value
                except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                    # Do not serialize opaque startup arguments, credentials or
                    # child error details into the parent worker's logs.
                    response['error'] = 'DevStack native owner could not confirm the requested operation'
                conn.sendall(json.dumps(response, separators=(',', ':')).encode() + b'\n')
        finally:
            if allocation is not None:
                allocation.cleanup()


if __name__ == '__main__':
    try:
        os.umask(0o077)
        protected_parents(RUNTIME)
        protected_control(RUNTIME, directory=True)
        if (RUNTIME.stat().st_gid, stat.S_IMODE(RUNTIME.stat().st_mode)) != (0, 0o711):
            raise ValueError('Invalid native owner runtime directory')
        with socket.socket(fileno=os.dup(0)) as peer:
            serve(peer, load_settings())
    except (KeyError, TypeError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        sys.exit('Protected native owner unavailable')
