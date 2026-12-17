"""Private SDK lifecycle endpoint for the installed native Paperclip driver."""
from contextlib import contextmanager
from dataclasses import replace
import errno
import fcntl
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
import paperclip_native_postdrain as postdrain
from paperclip_native_lifetime import (Watchdog, lifetime_owner_stopped, owner_invocation_id,
                                       owner_unit_name, require_lifetime_owner)
from paperclip_pc01 import (LedgerFull, LedgerUnavailable, NativeTaskAssignment, admission_time_left,
                            company_enrolled, json_object, load_policy, native_enrolled, peer_gone, uuid)
from project_executor_sessions import (ERRORS, PendingNativeStart, SessionError, encoded, native_registry_lock,
                                       private_file, replace_private, sync_directory)
from project_registered_executor import current_boot_id, valid_boot_id
from project_isolation_preflight import protected_control, protected_parents


CONFIG = Path('/etc/devstack/paperclip-native.json')
PRIMARY = Path('/run/devstack-paperclip-native')
SECONDARY = Path('/run/devstack-paperclip-native-2')
# One accepted systemd service process, one immutable choice before serving RPCs.
RUNTIME = PRIMARY
CODEX = str(native.CODEX)
FRAME_BYTES = 256 * 1024
PROVIDER = 'devstack-native'
IDENTITY = {'runnerInstanceId', 'environmentLeaseId', 'runId', 'normalizedSessionId', 'turnId', 'itemId'}
SCOPE = {'companyId', 'environmentId', 'issueId', 'agentId', 'runId'}
TLS_CA = Path('/var/lib/devstack/ca/rootCA.pem')
JOURNAL_SOCKET = '/run/systemd/journal/socket'
# Enrollment has no pending-channel callback. Keep its short bound.
ENROLLMENT_WAIT_SECONDS = 0.25
OWNER_PREPARE_SECONDS = 13  # OwnerChannel request window, not job runtime.
PRP_AUTHENTICATION_SECONDS = 30  # Initial, before reconnect semantics can apply.
PRESTART_POLL_GRACE = 1.0  # Repeated reconciliation polls, never a turn or preparation deadline.
NOTICE_ROOT = Path('/run/devstack')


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
    return pid


def enrolled_settings():
    protected_parents(CONFIG)
    with os.fdopen(private_file(CONFIG, 4096), 'rb') as stream:
        settings = json_object(stream.read(4096))
    if (set(settings) - {'second_runner_user'} != {'core_user', 'core_unit', 'runner_user', 'version', 'runner', 'digest'}
            or re.fullmatch(r'[A-Za-z0-9_.@-]+\.service', settings['core_unit']) is None
            or re.fullmatch(r'[A-Za-z0-9._+-]{1,64}', settings['version']) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', settings['digest']) is None
            or settings['runner'] != '/opt/devstack/paperclip-native/paperclip-runnerd'):
        raise ValueError('Invalid protected native owner configuration')
    if 'second_runner_user' in settings:
        accounts = [pwd.getpwnam(settings[key]) for key in ('core_user', 'runner_user', 'second_runner_user')]
        if any(len({getattr(user, field) for user in accounts} | {0}) != 4 for field in ('pw_uid', 'pw_gid')):
            raise ValueError('Native Runner identities must be independent')
    return settings


def runtime_settings(settings, runtime):
    if runtime == SECONDARY:
        return {**settings, 'runner_user': settings['second_runner_user']}
    return settings


def controller_runtime(settings, task_id):
    """Resolve the protected witness before checking its exact run, lease and owner."""
    if 'second_runner_user' not in settings:
        return RUNTIME, settings
    name = 'task-' + uuid(task_id)
    matches = []
    for root in (PRIMARY, SECONDARY):
        protected_control(root, directory=True)
        try:
            (root / name).lstat()
        except FileNotFoundError:
            continue
        matches.append(root)
    if len(matches) != 1:
        raise ValueError('Native task directory is ambiguous')
    return matches[0], runtime_settings(settings, matches[0])


def select_runtime(settings, frames):
    if 'second_runner_user' not in settings:
        return PRIMARY
    # Core sends the binding before passing this channel to the trusted Worker.
    frame = frames.read()
    if frame == {'id': 0, 'op': 'bind', 'params': {'slot': 'primary'}}:
        return PRIMARY
    if frame == {'id': 0, 'op': 'bind', 'params': {'slot': 'secondary'}}:
        return SECONDARY
    raise ValueError('Missing native owner binding')


def load_settings():
    settings = enrolled_settings()
    binary = Path(settings['runner'])
    protected_parents(binary)
    protected_control(binary, directory=False)
    with binary.open('rb') as stream:
        if settings['digest'] != 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest():
            raise ValueError('Wrong enrolled Runner artifact')
    return runtime_settings(settings, RUNTIME)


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


def journal_event(record):
    message = json.dumps(record, separators=(',', ':')).encode('ascii')
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as journal:
            journal.sendto(b'PRIORITY=6\nMESSAGE=' + message + b'\n', JOURNAL_SOCKET)
    except OSError:
        # Drop this event when the journal cannot accept it immediately.
        pass


def start_refusals(path):
    """Bounded notification history only. Never read it for admission or cleanup."""
    protected_parents(path)
    try:
        with os.fdopen(private_file(path, 4096), 'rb') as stream:
            data = json_object(stream.read(4096))
    except FileNotFoundError:
        return []
    now = int(time.time())
    return [{'id': key, 'stamp': stamp} for key, stamp in data.items()
            if re.fullmatch(r'op-[0-9a-f]{32}', key) and type(stamp) is int and now - 3600 <= stamp <= now][:16]


def notice_path(runtime):
    return NOTICE_ROOT / ('native-start-secondary.json' if runtime == SECONDARY else 'native-start-primary.json')


def start_refusal_notices():
    rows = []
    for path in (notice_path(PRIMARY), notice_path(SECONDARY), NOTICE_ROOT / 'process-project.json'):
        try:
            rows.extend(start_refusals(path))
        except ERRORS:
            continue
    return sorted(rows, key=lambda row: row['stamp'], reverse=True)[:32]


def notify_missing_project(run_id):
    # Distinct writer from the Native slots, same private notification format.
    _notify_refusal(NOTICE_ROOT / 'process-project.json', run_id)


def notify_missing_start(run_id):
    _notify_refusal(notice_path(RUNTIME), run_id)


def _notify_refusal(path, run_id):
    # Each slot has a single writer. No issue, company, account or run IDs
    # cross the notification boundary. A failed notice cannot block Stop.
    try:
        rows = sorted(start_refusals(path), key=lambda row: row['stamp'])
        recent = {row['id']: row['stamp'] for row in rows[-15:]}
        key = 'op-' + hashlib.sha256(('native-start:' + run_id).encode()).hexdigest()[:32]
        recent[key] = int(time.time())
        replace_private(path, encoded(recent))
    except ERRORS:
        journal_event({'event': 'devstack.native-start-notice-unavailable'})


class RunnerStartupObservation:
    """Best-effort systemd journal record, independent of task settlement."""

    def __init__(self):
        self.started_ns = time.monotonic_ns()
        self.phases = {}
        self.process = None
        self.reported = False

    def elapsed_ms(self):
        return min(180_000, (time.monotonic_ns() - self.started_ns) // 1_000_000)

    def note(self, phase, outcome):
        # Only the first observation of each phase is kept, including stops
        # racing between the owner, the worker and executor revocation.
        self.phases.setdefault(phase, {'outcome': outcome, 'elapsedMs': self.elapsed_ms()})

    def spawned(self, process):
        self.process = process
        self.note('spawn', 'started' if process is not None else 'failed')

    def journal(self, drained):
        if self.reported:
            return
        self.reported = True
        status = self.process.returncode if self.process is not None else None
        runner_exit = {'outcome': 'unknown'}
        if type(status) is int:
            if 0 <= status <= 255:
                runner_exit = {'outcome': 'exit', 'code': status}
            elif -64 <= status < 0:
                runner_exit = {'outcome': 'signal', 'number': -status}
        record = {'event': 'devstack.native-runner-startup', 'elapsedMs': self.elapsed_ms(),
                  'processDrain': 'confirmed' if drained else 'unknown', 'runnerExit': runner_exit}
        for phase in ('preSpawn', 'spawn', 'prpEndpoint', 'execHandoff', 'firstStop'):
            record[phase] = self.phases.get(phase, {'outcome': 'unknown'})
        journal_event(record)


@contextmanager
def enrollment_lock(scope, settings, task_id=None):
    # Every organization except an explicit default can lose enrollment via a mapping edit.
    # Publish their runtime directory under the same lock as the final unlink.
    policy = load_policy()
    dual = 'second_runner_user' in settings
    if not dual and policy['company_id'] is not None and scope['companyId'] == policy['company_id']:
        yield
        return
    with native_registry_lock(time.monotonic() + ENROLLMENT_WAIT_SECONDS):
        if not native_enrolled(load_policy(), scope):
            raise ValueError('Native organization changed before allocation')
        if dual:
            # Both task creation and qualification publish directories under
            # this lock. Do not reuse the other owner's current or retired ID.
            other = PRIMARY if RUNTIME == SECONDARY else SECONDARY
            protected_control(other, directory=True)
            if task_id is None:
                if RUNTIME != PRIMARY or native_task_resources_present(other):
                    raise ValueError('Qualification requires both owners idle')
            else:
                record = load_qualification_record(PRIMARY)
                if (record and record.get('state') != 'settled'
                        or any(p.name.startswith('qualification-') and p.name != QUALIFICATION_RECORD
                               for p in PRIMARY.iterdir())
                        or any(p.name == 'task-' + task_id for p in other.iterdir())
                        or any(row and row['taskId'] == task_id for row in (
                            protected_never_staged(other / NEVER_STAGED_RETIRED), postdrain.load(other / postdrain.RETIRED)))):
                    raise ValueError('Native task is already bound or qualification is pending')
        yield


class Allocation:
    def __init__(self, settings, scope, creation, expiry):
        if set(scope) != SCOPE:
            raise ValueError('Invalid native scope')
        for value in (*scope.values(), creation):
            uuid(value)
        policy = load_policy()
        if not native_enrolled(policy, scope):
            raise ValueError('Native scope is not enrolled')
        verify_local_profile()
        # Translate the accepted expiry once, conservatively sampling
        # BOOTTIME before wall time. Neither retries, a wall-clock rollback,
        # nor suspend can extend the owner-local execution window.
        boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        now_ns = time.time_ns()
        now = now_ns // 1_000_000
        if expiry is not None and (type(expiry) is not int or not now < expiry <= 8_640_000_000_000_000):
            raise ValueError('Invalid or expired SDK lease')
        # All deployed jobs need the same watchdog-owned process lifetime;
        # a long explicit expiry is no safer than an uncapped expiry on an
        # old owner. Finite expiry separately retains its exact native bound.
        self._lifetime_owner = require_lifetime_owner()
        self.expiry = expiry
        self.lease_deadline_ns = None if expiry is None else boot_ns + (expiry * 1_000_000 - now_ns)
        self.scope = scope.copy()
        self.id = creation
        self.settings = settings
        self.prepared = None
        self.start_requested = False
        self.first_prestart_poll = None
        self.reservation = None
        self.generation = None
        self.managed = None
        self.process = None
        self.worker = None
        self._worker_progress = None
        self.stopped = threading.Event()
        self.drained = threading.Event()
        self.completed = False
        self.credential_observed = False
        self._postdrain_retired = False
        self._dispatch_checkpoint_attempted = False
        self.exit_code = None
        self.startup = None
        account = pwd.getpwnam(settings['runner_user'])
        if not account.pw_uid or account.pw_uid == pwd.getpwnam(settings['core_user']).pw_uid:
            raise ValueError('Native Runner requires its own non-Core account')
        protected_parents(RUNTIME)
        protected_control(RUNTIME, directory=True)
        # Each owner admits one Core channel. A prior private directory left
        # by an interrupted owner is not an authority to read or start anew.
        if native_resources_present():
            raise ValueError('Prior native allocation requires reconciliation')
        for old in (protected_never_staged(RUNTIME / NEVER_STAGED_RETIRED), postdrain.load(RUNTIME / postdrain.RETIRED)):
            if old is not None and old['taskId'] == self.id:
                raise ValueError('Native allocation was already retired')
        self.root = RUNTIME / ('task-' + self.id)
        with enrollment_lock(scope, settings, self.id):
            self.root.mkdir(mode=0o700)
        self.root.chmod(0o711)
        home = self.root / 'private'
        self.host = native.RunnerHost(Path(settings['runner']), settings['digest'], account.pw_uid, account.pw_gid,
                                      home, home / 'codex', home / 'runner', secondary=RUNTIME == SECONDARY)
        try:
            for path in (home, self.host.codex_home, self.host.state):
                path.mkdir(mode=0o700)
                os.chown(path, account.pw_uid, account.pw_gid)
            info = self.root.lstat()
            self._prelaunch = {
                'schema': 2, 'taskId': self.id, 'scope': self.scope.copy(), 'boot': current_boot_id(),
                'pid': os.getpid(), 'start': owner_start_ticks(os.getpid()), 'owner': list(self._lifetime_owner),
                'rootIdentity': [info.st_dev, info.st_ino], 'prepared': None, 'acceptedGeneration': None,
                'phase': 'never-staged',
            }
            replace_private(self.root / NEVER_STAGED_RECORD, encoded(self._prelaunch))
            sync_directory(RUNTIME)
        except BaseException:
            shutil.rmtree(self.root)
            raise

    _instruction_release = None

    def prepare(self, project_id, identity, account_identity, read_only, *, check_channel=None, fresh=None):
        self.admission_phase = 'prepare_state'
        if self.stopped.is_set() or self.reservation is not None:
            raise ValueError('Protected preparation is unavailable')
        self.admission_phase = 'prepare_identity'
        if set(identity) != IDENTITY:
            raise ValueError('Protected preparation is unavailable')
        if (identity['runId'] != self.scope['runId']
                or any(not isinstance(v, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}', v) is None
                       for v in identity.values())):
            raise ValueError('Prepared Runner identity changed')
        workspace = None
        if fresh is not None:
            if (type(fresh) is not dict or set(fresh) != {'attemptId', 'sourceRunId', 'previousWorkspaceId',
                                                         'recoverySnapshots'} or fresh['recoverySnapshots'] != []):
                raise ValueError('Unsupported native recovery input')
            workspace = (fresh['attemptId'], fresh['sourceRunId'], fresh['previousWorkspaceId'])
        row = NativeTaskAssignment(self.scope['companyId'], self.scope['environmentId'], identity['environmentLeaseId'],
                                   self.id, self.scope['runId'], self.scope['issueId'], self.scope['agentId'], project_id,
                                   read_only=read_only, fresh=workspace)
        now = time.monotonic()
        deadline = now + OWNER_PREPARE_SECONDS
        if self.lease_deadline_ns is not None:
            deadline = min(deadline, now + (self.lease_deadline_ns - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 1e9)

        def check_prepare():
            if self.stopped.is_set() or self.reservation is not None:
                raise ValueError('Protected preparation is unavailable')
            if (self.lease_deadline_ns is not None
                    and time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= self.lease_deadline_ns):
                raise ValueError('The SDK lease expired')

        from paperclip_project_cap import native_tool_skills
        self.admission_phase = 'prepare_registry'
        # Prepare and request_start can wait through ordinary reconciliation.
        # Both poll this same channel for Stop or disconnect while waiting.
        with native_registry_lock(deadline, check=check_prepare, check_wait=check_channel) as waited:
            self.admission_phase = 'prepare_grant'
            try:
                _, session, revision = PendingNativeStart.project_grant(row, preparing=True)
            except SessionError:
                if project_id is not None:
                    notify_missing_start(row.run_id)
                raise
            row = replace(row, read_only=session.request()['profile'] == 'read-only')
            grant = PendingNativeStart.grant_identity(session, revision)
            skills, publication = [], None
            if not read_only and not row.read_only:
                skills, publication = native_tool_skills(session.entry['binding'])
        self.admission_phase = 'prepare_account'
        if (not isinstance(account_identity, str) or not account_identity.strip()
                or len(account_identity) > 1024 or '\x00' in account_identity):
            raise ValueError('Invalid managed account binding')
        workspace_key = json.dumps(workspace, separators=(',', ':')) if workspace else None
        suffix = ':' + hashlib.sha256(workspace_key.encode()).hexdigest() if workspace_key else ''
        config_id = self.id + suffix + (':protected-read-only' if row.read_only else ':protected')
        attempt = (row, identity.copy(), account_identity, config_id, grant, read_only)
        self.admission_phase = 'prepare_checkpoint'
        if self.prepared is not None and (self.prepared != attempt or self._instruction_release != publication):
            raise ValueError('Protected preparation changed')
        check_prepare()
        if waited and check_channel is not None:
            check_channel()
        admission_time_left(deadline)
        self._instruction_release = publication
        self.prepared = attempt
        return {**({'workspaceKey': workspace_key} if workspace_key else {}),
                'configurationId': config_id, 'home': str(self.host.home), 'codexHome': str(self.host.codex_home),
                'state': str(self.host.state), 'cwd': '/workspace', 'command': CODEX, 'toolSkills': skills}

    def request_start(self, request, *, check_channel=None):
        self.start_requested = True
        self.admission_phase = 'start_state'
        if self.stopped.is_set() or self.reservation is not None or self.prepared is None:
            raise ValueError('Protected start is unavailable')
        self.admission_phase = 'start_scope'
        assignment, identity, account, config_id, grant, requested_read_only = self.prepared
        gate, launch = request['gate'], request['launch']
        clock = time.monotonic()
        now = int(time.time() * 1000)
        proof = json.dumps({'configurationId': config_id, 'projectIds': [] if assignment.project_id is None
                            else [assignment.project_id], 'provider': 'openai'},
                           separators=(',', ':'), sort_keys=True).encode()
        if (request['identity'] != identity or request.get('readOnly') is not requested_read_only
                or gate['leaseId'] != assignment.lease_id
                or gate['projectId'] != assignment.project_id or gate['projectAuthDigest'] != hashlib.sha256(proof).hexdigest()):
            raise ValueError('Native launch scope changed')
        self.admission_phase = 'start_deadline'
        if (type(gate['deadlineAtMs']) is not int or not now < gate['deadlineAtMs'] <= now + 15_000
                or (self.expiry is not None and gate['deadlineAtMs'] > self.expiry)):
            raise ValueError('Native launch scope changed')
        self.admission_phase = 'start_runner'
        if (launch['runnerVersion'] != self.settings['version'] or launch['runnerDigest'] != self.settings['digest']
                or launch['lifecyclePolicy'] != {'mode': 'per_turn', 'idleTimeoutMs': None}):
            raise ValueError('Native launch scope changed')
        self.admission_phase = 'start_bootstrap'
        ticket = request['ticket']
        if not isinstance(ticket, str) or not 0 < len(ticket) <= 65_536 or '\x00' in ticket:
            raise ValueError('Invalid PRP bootstrap input')
        self.admission_phase = 'start_budget'
        runtime_limit_ms = native.runner_runtime_cap_ms(launch)
        for key in ('maxOutboxBytes', 'p0ReserveBytes'):
            if key in launch and (type(launch[key]) is not int or launch[key] < 0):
                raise ValueError('Invalid native launch limit')
        if not 0 < launch['p0ReserveBytes'] < launch['maxOutboxBytes'] <= 16 * 1024 * 1024 or launch['p0ReserveBytes'] > 1024 * 1024:
            raise ValueError('Invalid native PRP budget')
        self.admission_phase = 'start_managed_binding'
        managed = request.get('managed')
        if managed is None:
            raise ValueError('Missing selected managed subscription')
        credential = managed['credential']
        if (managed['accountIdentity'] != account
                or (credential['type'], credential['provider']) != ('auth-file', 'codex')):
            raise ValueError('Managed Codex credential belongs to another selection')
        self.admission_phase = 'start_managed_shape'
        self.managed = native.ManagedCodexAuth(self.host, account, managed['credentialIdentity'], credential['content'])
        self.admission_phase = 'start_generation'
        self.generation = uuid(gate['generation'])
        self.deadline = clock + (gate['deadlineAtMs'] - now) / 1000

        def check_start():
            if self.stopped.is_set() or self.reservation is not None:
                raise ValueError('Protected start is unavailable')

        self.admission_phase = 'start_reservation'
        self.reservation = PendingNativeStart(assignment, self.generation, deadline=self.deadline,
                                              lease_deadline_ns=self.lease_deadline_ns, runtime_limit_ms=runtime_limit_ms,
                                              prepared_grant=grant,
                                              check_start=check_start, check_wait=check_channel,
                                              lifetime_owner=self._lifetime_owner)
        self.launch_spec = ticket, launch
        return {'generation': self.generation}

    def check_prelaunch(self):
        proof = protected_never_staged(self.root / NEVER_STAGED_RECORD)
        if (proof is None or proof != self._prelaunch or proof['taskId'] != self.id or proof['scope'] != self.scope
                or proof['boot'] != current_boot_id() or proof['pid'] != os.getpid()
                or proof['start'] != owner_start_ticks(os.getpid()) or proof['owner'] != list(self._lifetime_owner)
                or postdrain.witness_exists(RUNTIME, self.id)):
            raise ValueError('Native prelaunch witness changed')
        checked_no_stage_root(self.root, proof)
        return proof

    def prepared_binding(self):
        return {'leaseId': uuid(self.prepared[1]['environmentLeaseId']),
                'accountDigest': postdrain.account_digest(self.prepared[2])}

    def record_prelaunch(self, *, accepted=False):
        proof = self.check_prelaunch()
        binding = self.prepared_binding()
        if accepted and proof['prepared'] != binding:
            raise ValueError('Native prelaunch binding changed')
        updated = {**proof, 'prepared': binding,
                   'acceptedGeneration': uuid(self.generation) if accepted else None}
        replace_private(self.root / NEVER_STAGED_RECORD, encoded(updated))
        self._prelaunch = updated

    def withdraw_prelaunch(self):
        policy = load_policy()
        proof = self.check_prelaunch()
        if (proof['acceptedGeneration'] is None or proof['acceptedGeneration'] != self.generation
                or proof['prepared'] != self.prepared_binding()
                or not native_enrolled(policy, self.scope)
                or require_lifetime_owner() != self._lifetime_owner):
            raise ValueError('Native accepted start changed')
        # The owner channel serializes decisions. Lose recovery authority durably
        # before creating even the launch thread, relay or configuration file.
        def check_deadline():
            admission_time_left(self.deadline)
            if (self.lease_deadline_ns is not None
                    and time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= self.lease_deadline_ns):
                raise ValueError('The SDK lease expired')

        check_deadline()
        (self.root / NEVER_STAGED_RECORD).unlink()
        sync_directory(self.root)
        self._prelaunch = None
        check_deadline()

    def decide_start(self, generation, allowed):
        if (self.stopped.is_set() or self.reservation is None or self.worker is not None
                or generation != self.generation or self.launch_spec is None):
            raise ValueError('No matching native start decision')
        ticket, launch = self.launch_spec
        self.launch_spec = None
        if allowed is not True or time.monotonic() >= self.deadline:
            self.stop()
            raise ValueError('Core did not authorize this native launch')
        self.withdraw_prelaunch()
        _, identity, *_ = self.prepared
        startup = self.startup = RunnerStartupObservation()
        checkpoint = self.postdrain_scope()
        recovery_callbacks = {}
        if checkpoint is not None:
            checkpoint['original_owner'] = checkpoint.pop('owner')
            account = self.prepared[2]
            checkpoint.update(host=self.host, account_identity=account, subscription=self.managed._account)

            def checkpoint_dispatch(session):
                self._dispatch_checkpoint_attempted = True
                checkpoint['session'] = session
                postdrain.bind_dispatch(RUNTIME, **checkpoint)

            def checkpoint_runner(pid, started):
                checkpoint['writer'] = postdrain.bind_runner(RUNTIME, pid, started, **checkpoint)

            def checkpoint_reap():
                postdrain.seal_reaped(RUNTIME, **checkpoint, snapshot=self.managed.snapshot(account))

            recovery_callbacks = {'checkpoint_dispatch': checkpoint_dispatch, 'checkpoint_runner': checkpoint_runner,
                                  'checkpoint_reap': checkpoint_reap}

        def execute():
            try:
                from paperclip_project_cap import prepared_tools
                with prepared_tools(self._instruction_release), native.launch_runner(
                    self.reservation, lambda current, *, deadline: current == generation and time.monotonic() < deadline,
                    self.host, ticket=ticket, identity=identity, version=self.settings['version'],
                    managed_auth=self.managed, launch_limits=launch,
                    observe_spawn=startup.spawned, observe_handoff=lambda: startup.note('execHandoff', 'sent'),
                    observe_pre_spawn=lambda outcome: startup.note('preSpawn', outcome),
                    **recovery_callbacks,
                ) as runner:
                    self.process = runner
                    auth_deadline = time.monotonic() + PRP_AUTHENTICATION_SECONDS
                    welcome_published = False
                    while runner.poll() is None and not self.stopped.wait(0.05):
                        self._worker_progress = time.monotonic()
                        if auth_deadline is not None and self._lifetime_owner is not None:
                            # Runner persists this witness only after validating
                            # the welcome. A listening socket alone is not PRP.
                            if self.prp_authenticated():
                                auth_deadline = None
                            elif self._worker_progress >= auth_deadline:
                                startup.note('firstStop', 'prp_authentication_timeout')
                                self.stopped.set()
                                break
                        if auth_deadline is None and not welcome_published:
                            welcome_published = self.reservation.confirm_native_welcome()
                        if self.reservation.native_stop_requested():
                            startup.note('firstStop', 'executor_fence')
                            self.stopped.set()
                            break
                    self.exit_code = runner.poll()
                    if self.exit_code is not None:
                        startup.note('firstStop', 'runner_exit')
                self.seal_postdrain()
                self.drained.set()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                startup.note('firstStop', 'owner_failure')
                self.stopped.set()
                # A controller Stop can win before host launch. Accept only
                # its exact receipt (or finish settling this same run).
                try:
                    self.confirm_stop()
                except ERRORS:
                    pass

        self._worker_progress = time.monotonic()
        self.worker = threading.Thread(target=execute, daemon=True)
        self.worker.start()
        return None

    def reconcile_prestart(self):
        # On the pinned SDK a normal Chat submits its authorized request_start
        # before polling. A rejected submit can instead poll forever without
        # crossing that boundary. Never infer a refusal from projectId alone.
        if (self.prepared is None or self.prepared[0].project_id is not None
                or self.start_requested or self.stopped.is_set() or self.drained.is_set()
                or self.generation is not None or self.reservation is not None
                or self.managed is not None or self.worker is not None or self.process is not None
                or self._dispatch_checkpoint_attempted or getattr(self, 'launch_spec', None) is not None):
            return
        now = time.monotonic()
        if self.first_prestart_poll is None:
            self.first_prestart_poll = now
            return
        if now - self.first_prestart_poll < PRESTART_POLL_GRACE:
            return
        proof = self.check_prelaunch()
        if (proof['phase'] != 'never-staged' or proof['acceptedGeneration'] is not None
                or proof['prepared'] != self.prepared_binding()
                or require_lifetime_owner() != self._lifetime_owner):
            raise ValueError('Native preparation stop is unconfirmed')
        # Frames are serialized on this exact owner. Fence a late request
        # before attesting either stop. Normal Complete / retire still owns
        # credential handoff and removal of the protected directory.
        self.stop()
        journal_event({'event': 'devstack.native-start-refused', 'reason': 'projectless_start_not_received'})
        notify_missing_start(self.scope['runId'])

    def observe(self):
        if self.drained.is_set():
            result = {'phase': 'cancelled' if self.stopped.is_set() else 'completed' if self.exit_code == 0 else 'failed',
                      'taskId': self.id, 'runId': self.scope['runId'],
                      'executionStopped': True, 'preparationStopped': True}
            if self.exit_code is not None:
                result['exitCode'] = self.exit_code
            return result
        return {'phase': 'running' if self.process is not None and native.owns_prp_listener(self.process, secondary=self.host.secondary) else 'preparing'}

    def connection(self):
        if self.stopped.is_set() or self.process is None:
            raise ValueError('Native private connection is unavailable')
        endpoint = native.private_prp_endpoint(self.process, self.scope['runId'], self.generation,
                                               secondary=self.host.secondary)
        # This confirms only the protected listener and endpoint, not PRP authentication.
        self.startup.note('prpEndpoint', 'available')
        return endpoint

    def watchdog_healthy(self, window):
        return (self._worker_progress is None or self.drained.is_set()
                or (self.worker is not None and self.worker.is_alive()
                    and time.monotonic() - self._worker_progress < window))

    def prp_authenticated(self):
        try:
            state = self._runner_state()
        except (OSError, ValueError):
            return False
        version = state.get('lastConnectionProtocolVersion')
        # The pinned stock Runner and Core negotiate secure PRP versions 1 to 3.
        return type(version) is int and version in (1, 2, 3)

    def _runner_state(self):
        _, identity, *_ = self.prepared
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
        return disk

    def state(self):
        disk = self._runner_state()
        _, identity, *_ = self.prepared
        return {**identity, 'schema': disk['schema'], 'lifecycle': disk['lifecycle']}

    def postdrain_scope(self):
        owner = getattr(self, '_lifetime_owner', None)
        if owner is None or self.prepared is None:
            return None
        return {'task_id': self.id, 'lease_id': self.prepared[1]['environmentLeaseId'], 'scope': self.scope, 'owner': owner}

    def seal_postdrain(self):
        # Called only after the actual stock launch context exited and
        # confirmed both native lineage reap and exact executor settlement.
        authority = self.postdrain_scope()
        if authority is not None and self.reservation._native_host_reaped and self.managed._launching:
            receipt = self.reservation.stop()
            owner = authority.pop('owner')
            account = self.prepared[2]
            postdrain.seal(RUNTIME, **authority, original_owner=owner, host=self.host, receipt=receipt,
                           account_identity=account, snapshot=self.managed.snapshot(account))

    def credentials(self, account_identity):
        if (not self.drained.is_set() or self.prepared is None or not account_identity
                or self.prepared[2] != account_identity):
            raise ValueError('Managed Codex credential requires an exact drained task')
        if self.completed or self.managed is None or not self.managed._launching:
            return None
        snapshot = self.managed.snapshot(account_identity)
        authority = self.postdrain_scope()
        if authority is not None:
            postdrain.mark_live_offered(RUNTIME, **authority, account_identity=account_identity, snapshot=snapshot)
        self.credential_observed = True
        return snapshot

    def confirm_stop(self):
        receipt = self.reservation.stop()
        if receipt.get('settlement') != 'confirmed' or receipt.get('run_id') != self.scope['runId']:
            raise ValueError('DevStack stop is unconfirmed')
        self.drained.set()

    def stop(self, *, initiator='core_request'):
        if self.startup is not None:
            self.startup.note('firstStop', initiator)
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
            authority = self.postdrain_scope()
            unlaunched_host = None
            if (authority is not None and self.managed._launching is False and self.managed._stage_attempted is False
                    and self.managed._staged is False and self.process is None and self.reservation is not None
                    and self.reservation._runner_launched is False):
                # Stop has joined the launch worker and confirmed this run.
                # Forgetting a staged file never clears the attempt witness.
                unlaunched_host = self.host
            if authority is not None and postdrain.complete_live(
                    RUNTIME, **authority, settings=self.settings, unlaunched_host=unlaunched_host):
                self._postdrain_retired = True
            else:
                self.managed.forget(writeback_complete=True)
        self.completed = True

    def retire(self):
        self.stop()
        if not self.can_retire():
            raise ValueError('Managed Codex writeback is unconfirmed')

    def can_retire(self):
        if not self.drained.is_set():
            return False
        if self.completed or self.managed is None:
            return True
        if self.managed._launching:
            return False
        # A dispatch checkpoint must pass live Complete before cleanup can
        # remove it, even when the owner believes credentials were never used.
        return not getattr(self, '_dispatch_checkpoint_attempted', False)

    def journal_startup(self):
        if self.startup is not None:
            self.startup.journal(self.drained.is_set())

    def cleanup(self):
        try:
            self.stop(initiator='owner_cleanup')
            if self.can_retire() and not getattr(self, '_postdrain_retired', False):
                if (getattr(self, '_prelaunch', None) is not None
                        or protected_never_staged(self.root / NEVER_STAGED_RECORD) is not None):
                    retire_never_staged(self.check_prelaunch())
                else:
                    shutil.rmtree(self.root)
        finally:
            self.journal_startup()


class OwnerFrames:
    """Bounded newline framing with visible, unconsumed input."""

    def __init__(self, stream):
        self.stream = stream
        self.buffer = bytearray()

    def has_buffered_input(self):
        return bool(self.buffer)

    def read(self, wait=None):
        scanned = 0
        while (end := self.buffer.find(b'\n', scanned)) < 0:
            scanned = len(self.buffer)
            if scanned == FRAME_BYTES:
                raise ValueError('Invalid private SDK frame')
            if wait is not None and not scanned:
                wait()
            data = self.stream.read(min(8192, FRAME_BYTES - scanned))
            if not data:
                if scanned:
                    raise ValueError('Invalid private SDK frame')
                return None
            self.buffer.extend(data)
        row = self.buffer[:end + 1]
        del self.buffer[:end + 1]
        frame = json_object(row)
        if set(frame) != {'id', 'op', 'params'} or type(frame['id']) is not int or type(frame['params']) is not dict:
            raise ValueError('Invalid private SDK request')
        return frame


QUALIFICATION = 'paperclip.runner.qualification.v1'
QUALIFICATION_RECORD = 'qualification-settlement.json'
QUALIFICATION_SCOPE = {
    'lifecycleOperationId', 'companyId', 'agentId', 'environmentId',
    'connectionId', 'model', 'expiresAtUnixMs',
}
# Fixed exit statuses from the pinned one-shot Runner's QualificationFailure.
# Read only from its private child process. No App Server frames enter this record.
QUALIFICATION_FAILURES = {
    20: ('start', 'unknown', None),
    21: ('initialize', 'confirmed', None),
    22: ('initialize', 'unconfirmed', None),
    23: ('thread_start', 'confirmed', None),
    24: ('thread_start', 'unconfirmed', None),
    25: ('shutdown', 'unconfirmed', None),
    26: ('receipt', 'confirmed', None),
    27: ('shutdown', 'unconfirmed', 'stdout_read_or_drain'),
    28: ('shutdown', 'unconfirmed', 'malformed_frame'),
    29: ('shutdown', 'unconfirmed', 'unexpected_request'),
    30: ('shutdown', 'unconfirmed', 'unexpected_notification'),
    31: ('shutdown', 'unconfirmed', 'unexpected_response'),
    32: ('shutdown', 'unconfirmed', 'process_wait'),
    33: ('shutdown', 'unconfirmed', 'process_exit'),
    34: ('shutdown', 'unconfirmed', 'deadline'),
    35: ('shutdown', 'unconfirmed', 'process_reap'),
    36: ('shutdown', 'unconfirmed', 'request_auth_refresh'),
    37: ('shutdown', 'unconfirmed', 'notification_app_list'),
    38: ('shutdown', 'unconfirmed', 'notification_mcp_startup'),
    39: ('shutdown', 'unconfirmed', 'notification_skills_changed'),
    40: ('shutdown', 'unconfirmed', 'notification_remote_control'),
    41: ('shutdown', 'unconfirmed', 'notification_warning'),
    42: ('shutdown', 'unconfirmed', 'process_signal'),
}


def qualification_outcome(admission, returncode, output, deadline):
    expected = {'protocol': QUALIFICATION, 'lifecycleOperationId': admission['lifecycleOperationId'],
                'observedModel': admission['model'], 'appServerStopped': True}
    if returncode == 0 and output and len(output) <= 4096 and time.monotonic() < deadline:
        try:
            row = json_object(output)
            if row == expected and row['appServerStopped'] is True:
                return expected, None
        except ValueError:
            pass  # Still settle a possible refresh after confirmed drain.
    # None denotes communicate() timing out. Only a completed, empty stdout
    # can accompany one of the pinned child's failure statuses.
    phase, shutdown, detail = ('receipt', 'unknown', None)
    if output is None:
        detail = 'runner_output_deadline'
    elif returncode is not None and returncode < 0:
        detail = 'runner_signal'
    elif output == b'':
        phase, shutdown, detail = QUALIFICATION_FAILURES.get(returncode, (phase, shutdown, detail))
    failure = {'phase': phase, 'appServerShutdown': shutdown}
    if detail is not None:
        failure['detail'] = detail
    return None, failure


def load_qualification_record(runtime=None):
    try:
        fd = private_file((runtime or RUNTIME) / QUALIFICATION_RECORD, 8192)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        return json_object(stream.read(8192))


def save_qualification_record(record):
    replace_private(RUNTIME / QUALIFICATION_RECORD, encoded(record))


# Only this versioned witness can attest that a lost owner never handed a
# task to the executor or staged its subscription. V1/unknown allocations
# still require recovery; discovering a directory or zero PIDs is not proof.
NEVER_STAGED_RECORD = 'never-staged.json'
NEVER_STAGED_RETIRED = 'never-staged-retirement.json'


def protected_never_staged(path):
    try:
        protected_parents(path)
        fd = private_file(path, 4096)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        saved = json_object(stream.read(4096))
    fields = {'schema', 'taskId', 'scope', 'boot', 'pid', 'start', 'rootIdentity', 'prepared', 'phase'}
    if saved.get('schema') == 2:
        fields.update(('owner', 'acceptedGeneration'))
    elif (saved.get('schema') != 1 or path not in (RUNTIME / NEVER_STAGED_RETIRED, PRIMARY / NEVER_STAGED_RETIRED)
          or saved.get('phase') not in ('retiring', 'retired')):
        raise ValueError('Invalid native no-stage version')
    if (set(saved) != fields or type(saved['schema']) is not int
            or uuid(saved['taskId']) != saved['taskId'] or not valid_boot_id(saved['boot'])
            or type(saved['pid']) is not int or saved['pid'] <= 1
            or type(saved['start']) is not int or saved['start'] <= 0
            or type(saved['rootIdentity']) is not list or len(saved['rootIdentity']) != 2
            or any(type(n) is not int or n <= 0 for n in saved['rootIdentity'])
            or saved['phase'] not in ('never-staged', 'retiring', 'retired')
            or type(saved['scope']) is not dict or set(saved['scope']) != SCOPE):
        raise ValueError('Invalid native no-stage checkpoint')
    if saved['schema'] == 2:
        original = saved['owner']
        if (type(original) is not list or len(original) != 2 or not owner_unit_name(original[0])
                or not owner_invocation_id(original[1])):
            raise ValueError('Invalid native no-stage owner')
        if saved['acceptedGeneration'] is not None:
            uuid(saved['acceptedGeneration'])
            if saved['prepared'] is None:
                raise ValueError('Missing accepted native lease')
    for value in saved['scope'].values():
        uuid(value)
    prepared = saved['prepared']
    if prepared is not None:
        if (type(prepared) is not dict or set(prepared) != {'leaseId', 'accountDigest'}
                or uuid(prepared['leaseId']) != prepared['leaseId']
                or not isinstance(prepared['accountDigest'], str)
                or re.fullmatch(r'[0-9a-f]{64}', prepared['accountDigest']) is None):
            raise ValueError('Invalid native no-stage preparation')
    return saved


owner_start_ticks = native.process_start_ticks


def no_stage_root(saved):
    return RUNTIME / ('task-' + saved['taskId'])


def checked_no_stage_root(root, saved, *, allow_missing=False):
    try:
        info = root.lstat()
    except FileNotFoundError:
        if allow_missing:
            return False
        raise
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_gid or stat.S_IMODE(info.st_mode) != 0o711
            or [info.st_dev, info.st_ino] != saved['rootIdentity']):
        raise ValueError('Native no-stage directory identity changed')
    if saved['phase'] == 'retiring':
        remaining = protected_never_staged(root / NEVER_STAGED_RECORD)
        if remaining is not None and remaining != {**saved, 'phase': 'never-staged'}:
            raise ValueError('Native no-stage retirement witness changed')
    # Only the empty allocation layout can be retired. Never follow a link
    # or treat an unknown file (including a launch checkpoint) as disposable.
    for directory, names in ((root, {'private', NEVER_STAGED_RECORD}), (root / 'private', {'codex', 'runner'}),
                             (root / 'private/codex', set()), (root / 'private/runner', set())):
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode) or any(p.name not in names for p in directory.iterdir()):
                raise ValueError('Native no-stage proof conflicts with runtime residue')
        except FileNotFoundError:
            if not allow_missing:
                raise
    return True


def retire_never_staged(saved):
    root = no_stage_root(saved)
    path = RUNTIME / NEVER_STAGED_RETIRED
    if saved['phase'] == 'retired':
        if os.path.lexists(root):
            raise ValueError('Retired native no-stage directory reappeared')
        sync_directory(RUNTIME)
        return
    if checked_no_stage_root(root, saved, allow_missing=saved['phase'] == 'retiring'):
        # The protected receipt must be durable before the only deletion.
        replace_private(path, encoded({**saved, 'phase': 'retiring'}))
        shutil.rmtree(root)
        sync_directory(RUNTIME)
    replace_private(path, encoded({**saved, 'phase': 'retired'}))


def confirm_empty_retired_snapshot(params, run_id):
    """Late copyback on the same channel, for a task that never launched."""
    saved = protected_never_staged(RUNTIME / NEVER_STAGED_RETIRED)
    if (not saved or saved['schema'] != 2 or saved['phase'] != 'retired'
            or saved['taskId'] != params['taskId'] or saved['scope']['runId'] != run_id
            or saved['boot'] != current_boot_id() or saved['pid'] != os.getpid()
            or saved['start'] != owner_start_ticks(os.getpid())
            or saved['owner'] != list(require_lifetime_owner())
            or saved['acceptedGeneration'] is None
            or saved['prepared'] != {'leaseId': uuid(params['leaseId']),
                                     'accountDigest': postdrain.account_digest(params['accountIdentity'])}
            or os.path.lexists(no_stage_root(saved)) or postdrain.witness_exists(RUNTIME, saved['taskId'])):
        raise ValueError('Retired native no-stage snapshot is unconfirmed')
    # A null snapshot is the only possible response. Never consult a successor.
    return None


def settle_never_staged(params):
    operation = params.get('operation')
    fields = {'operation', 'taskId', 'scope', 'leaseId'}
    if operation == 'credentials':
        fields.add('accountIdentity')
    if set(params) != fields or operation not in ('status', 'stop', 'credentials', 'complete', 'retire'):
        raise ValueError('Native no-stage settlement requires an exact termination request')
    task_id = uuid(params['taskId'])
    old = protected_never_staged(RUNTIME / NEVER_STAGED_RETIRED)
    if old is not None and old['phase'] == 'retiring' and old['taskId'] != task_id:
        raise ValueError('Another native no-stage retirement is unconfirmed')
    if old is not None and old['taskId'] == task_id:
        if old['phase'] not in ('retiring', 'retired'):
            raise ValueError('Native no-stage retirement is unconfirmed')
        saved = old
    else:
        saved = protected_never_staged(RUNTIME / ('task-' + task_id) / NEVER_STAGED_RECORD)
        if saved is None or saved['phase'] != 'never-staged':
            raise ValueError('Native no-stage evidence is unavailable')
    if saved['schema'] != 2:
        raise ValueError('Legacy native retirement is not owner evidence')
    policy = load_policy()
    if (saved['taskId'] != task_id or saved['scope'] != params['scope']
            or not native_enrolled(policy, saved['scope'])
            or saved['boot'] != current_boot_id() or owner_start_ticks(saved['pid']) == saved['start']):
        raise ValueError('Native prior owner or task scope is unconfirmed')
    current = require_lifetime_owner()
    if (current[0] == saved['owner'][0] or current[1] == saved['owner'][1]
            or not lifetime_owner_stopped(*saved['owner'])):
        raise ValueError('Native prior owner cgroup is unconfirmed')
    assert_qualification_cgroup_idle()
    prepared = saved['prepared']
    if saved['acceptedGeneration'] is not None and params['leaseId'] is None:
        raise ValueError('Native accepted start requires the Core lease')
    if params['leaseId'] is not None and (prepared is None or uuid(params['leaseId']) != prepared['leaseId']):
        raise ValueError('Native no-stage Core lease changed')
    if operation == 'credentials':
        identity = params['accountIdentity']
        if (prepared is None or params['leaseId'] is None or not isinstance(identity, str)
                or hashlib.sha256(identity.encode()).hexdigest() != prepared['accountDigest']):
            raise ValueError('Native no-stage managed account changed')
    root_exists = checked_no_stage_root(no_stage_root(saved), saved, allow_missing=saved['phase'] != 'never-staged')
    if saved['phase'] in ('retiring', 'retired') and operation not in ('complete', 'retire'):
        sync_directory(RUNTIME)
    if saved['phase'] == 'retired' and root_exists:
        raise ValueError('Retired native no-stage directory reappeared')
    # No credential bytes are read: the pre-dispatch proof is the authority
    # for returning no credentials. Status never executes or grants access.
    if operation in ('complete', 'retire'):
        retire_never_staged(saved)
    return {'phase': 'interrupted', 'taskId': task_id, 'runId': saved['scope']['runId'],
            'executionStopped': True, 'preparationStopped': True,
            'retired': saved['phase'] == 'retired' or operation in ('complete', 'retire')}


def settle_prior_termination(params, settings):
    if postdrain.witness_exists(RUNTIME, params['taskId']):
        assert_qualification_cgroup_idle()
        return {**postdrain.restore_termination(RUNTIME, params, settings), 'proof': 'post_drain'}
    return {**settle_never_staged(params), 'proof': 'never_staged'}


def native_task_resources_present(runtime=None):
    runtime = runtime or RUNTIME
    # The owner publishes "retiring" before removing its directory. Read
    # every settlement witness after enumeration, even for qualification.
    present = any(path.name not in (QUALIFICATION_RECORD, NEVER_STAGED_RETIRED, postdrain.RETIRED)
                  for path in runtime.iterdir())
    for retired in (protected_never_staged(runtime / NEVER_STAGED_RETIRED), postdrain.load(runtime / postdrain.RETIRED)):
        if retired is not None and retired['phase'] != 'retired':
            return True
    return present


def native_resources_present():
    if native_task_resources_present():
        return True
    record = load_qualification_record()
    return record is not None and record.get('state') != 'settled'


def qualification_settlement(settings, params):
    record = load_qualification_record()
    if (record is None or params['admission'] != record['admission']
            or params['accountIdentity'] != record['accountIdentity']
            or settings['digest'] != record['runnerDigest']):
        raise ValueError('Native qualification settlement does not match the protected scope')
    assert_qualification_cgroup_idle()
    if params['kind'] == 'discard' and record.get('receipt') is not None:
        record['receipt'] = None
        save_qualification_record(record)
    if record['state'] == 'settled':
        return {'kind': 'settled', 'receipt': record.get('receipt')}
    root_name = record['root']
    if re.fullmatch(r'qualification-[a-z0-9_]{8}', root_name) is None:
        raise ValueError('Invalid native qualification record')
    root = RUNTIME / root_name
    if params['kind'] == 'recover' and record['state'] in ('drain_pending', 'stopped'):
        policy = load_policy()
        admission = record['admission']
        if not native_enrolled(policy, admission):
            raise ValueError('Native qualification scope is no longer enrolled')
        account = pwd.getpwnam(settings['runner_user'])
        home = root / 'private'
        host = native.RunnerHost(Path(settings['runner']), settings['digest'], account.pw_uid, account.pw_gid,
                                 home, home / 'codex', home / 'runner')
        protected_parents(host.home)
        content = native.ManagedCodexAuth.read_staged(host)
        digest = hashlib.sha256(content.encode()).hexdigest()
        if record['state'] == 'drain_pending':
            account_digest = hashlib.sha256(native.subscription_account(content).encode()).hexdigest()
            if account_digest != record['accountDigest']:
                raise ValueError('Protected qualification subscription changed')
            record.update(state='stopped', credentialDigest=digest)
            save_qualification_record(record)
        elif digest != record['credentialDigest']:
            raise ValueError('Protected qualification snapshot changed')
        return {'kind': 'stopped', 'receipt': record['receipt'],
                'credential': {'type': 'auth-file', 'provider': 'codex', 'content': content}}
    if ((record['state'] == 'stopped' and params['kind'] in ('settle', 'discard'))
            or (record['state'] == 'drain_pending' and params['kind'] == 'discard')):
        record['state'] = 'retiring'
        save_qualification_record(record)
    if record['state'] != 'retiring':
        raise ValueError('Native qualification teardown unconfirmed')
    if root.exists():
        shutil.rmtree(root)
    if native_task_resources_present():
        raise ValueError('Native qualification resources still exist')
    save_qualification_record({key: record[key] for key in ('admission', 'accountIdentity', 'runnerDigest')}
                              | {'state': 'settled', 'receipt': record.get('receipt'),
                                 'failure': record.get('failure')})
    return {'kind': 'settled', 'receipt': record.get('receipt')}


def assert_qualification_cgroup_idle():
    # The protected socket instance is the only persistent member. Check
    # recursively so a stopped Runner PID cannot hide a surviving descendant.
    entries = Path('/proc/self/cgroup').read_text(encoding='ascii').splitlines()
    if len(entries) != 1 or not entries[0].startswith('0::/system.slice/'):
        raise ValueError('Native qualification owner cgroup is unconfirmed')
    group = Path('/sys/fs/cgroup') / entries[0][len('0::/'):]
    if re.fullmatch(r'devstack-paperclip-native@[^/]+\.service', group.name) is None:
        raise ValueError('Native qualification owner cgroup is unconfirmed')
    assert_cgroup_members(group, str(os.getpid()))


def assert_cgroup_members(group, owner):
    if (group / 'cgroup.procs').read_text(encoding='ascii').split() != [owner]:
        raise ValueError('Native qualification owner still has running processes')
    pending = [group]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                    child = Path(entry.path)
                    if (child / 'cgroup.procs').read_text(encoding='ascii').strip():
                        raise ValueError('Native qualification descendant cgroup is populated')
                    pending.append(child)


def assert_no_qualification_mounts(root, cwd):
    protected_parents(cwd)
    protected_control(cwd, directory=True)
    if any(cwd.iterdir()):
        raise ValueError('Native qualification workspace is not empty')
    path = os.fsencode(root)
    with open('/proc/self/mountinfo', 'rb') as stream:
        for line in stream:
            mount = line.split()[4]
            if mount == path or mount.startswith(path + b'/'):
                raise ValueError('Native qualification workspace has a mounted resource')


def qualification_deadline(admission):
    if (type(admission) is not dict or admission.keys() not in (QUALIFICATION_SCOPE, QUALIFICATION_SCOPE | {'runnerDigest'})
            or ('runnerDigest' in admission and (type(admission['runnerDigest']) is not str
                or re.fullmatch(r'sha256:[a-f0-9]{64}', admission['runnerDigest']) is None))
            or type(admission['model']) is not str
            or re.fullmatch(r'[A-Za-z0-9._:/-]{1,240}', admission['model']) is None
            or type(admission['expiresAtUnixMs']) is not int):
        raise ValueError('Invalid native qualification scope')
    for field in QUALIFICATION_SCOPE - {'model', 'expiresAtUnixMs'}:
        uuid(admission[field])
    policy = load_policy()
    if not native_enrolled(policy, admission):
        raise ValueError('Native qualification scope is not enrolled')
    now = time.time_ns() // 1_000_000
    if not now < admission['expiresAtUnixMs'] <= now + 30_000:
        raise ValueError('Native qualification scope expired')
    return time.monotonic() + (admission['expiresAtUnixMs'] - now) / 1000


class Qualification:
    """One projectless protected Runner and its managed credential until settlement."""

    def __init__(self, settings, admission, managed):
        self.admission = admission.copy()
        self.deadline = qualification_deadline(admission)
        if (type(managed) is not dict or set(managed) != {'accountIdentity', 'credentialIdentity', 'credential'}
                or type(managed['credential']) is not dict
                or set(managed['credential']) != {'type', 'provider', 'content'}
                or (managed['credential']['type'], managed['credential']['provider']) != ('auth-file', 'codex')):
            raise ValueError('Native qualification requires a selected subscription')
        account = pwd.getpwnam(settings['runner_user'])
        if not account.pw_uid or account.pw_uid == pwd.getpwnam(settings['core_user']).pw_uid:
            raise ValueError('Native qualification requires the enrolled Runner account')
        if native_resources_present():
            raise ValueError('Unsettled native allocation')
        with enrollment_lock(admission, settings):
            self.root = Path(tempfile.mkdtemp(prefix='qualification-', dir=RUNTIME))
        self.root.chmod(0o711)
        home = self.root / 'private'
        self.cwd = self.root / 'empty'
        self.host = native.RunnerHost(Path(settings['runner']), settings['digest'], account.pw_uid, account.pw_gid,
                                     home, home / 'codex', home / 'runner')
        self.account = {'user': account.pw_uid, 'group': account.pw_gid, 'extra_groups': ()}
        self.account_identity = managed['accountIdentity']
        self.runner_digest = settings['digest']
        try:
            self.cwd.mkdir(mode=0o700)
            self.cwd.chmod(0o555)
            for path in (home, self.host.codex_home, self.host.state):
                path.mkdir(mode=0o700)
                os.chown(path, account.pw_uid, account.pw_gid)
            self.host.verify()
            self.auth = native.ManagedCodexAuth(self.host, self.account_identity,
                                                managed['credentialIdentity'], managed['credential']['content'])
            self.auth.stage()
        except BaseException:
            shutil.rmtree(self.root)
            raise

    def start(self, confirm_core):
        assert_qualification_cgroup_idle()
        assert_no_qualification_mounts(self.root, self.cwd)
        protected_parents(native.CODEX)
        protected_control(native.CODEX, directory=False)
        with native.CODEX.open('rb') as binary:
            if hashlib.file_digest(binary, 'sha256').hexdigest() != native.CODEX_DIGEST:
                raise ValueError('Wrong protected qualification App Server')
        # No checkout, environments.toml, Exec listener or task reservation.
        # The approved native Core promotion and protected owner channel supply
        # both values; the separate pipe has no access to the project executor.
        # The digest binds the Core/owner exchange; the pinned Runner still
        # receives the original projectless qualification protocol.
        runner_admission = {key: value for key, value in self.admission.items() if key != 'runnerDigest'}
        payload = json.dumps(runner_admission, separators=(',', ':')).encode() + b'\n'
        payload += json.dumps({'protocol': QUALIFICATION, 'admission': runner_admission},
                              separators=(',', ':')).encode()
        confirm_core()
        qualification_deadline(self.admission)
        if time.monotonic() >= self.deadline:
            raise ValueError('Native qualification scope expired')
        self.auth.launching()
        try:
            process = subprocess.Popen(
                [str(self.host.binary), '--projectless-qualification', str(native.CODEX), str(self.host.state)],
                cwd=self.cwd, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(self.host.home),
                                   'CODEX_HOME': str(self.host.codex_home)},
                **self.account, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, start_new_session=True)
        except OSError as error:
            # Popen reports these synchronous setup/exec failures before the
            # Runner can execute. A populated or unreadable cgroup retains the
            # original launch fence and private state.
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.ENOENT, errno.ENOEXEC, errno.EPERM):
                assert_qualification_cgroup_idle()
                self.auth._launching = False
            raise
        output = None
        try:
            output, _ = process.communicate(payload, timeout=max(0.001, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        finally:
            native.drain_native_runner(process, self.host, self.account)
            if process.stdout is not None:
                process.stdout.close()
            if process.stdin is not None:
                process.stdin.close()
        receipt, failure = qualification_outcome(self.admission, process.returncode, output, self.deadline)
        # The Runner and its recorded lineage have exited. Persist that fact
        # before checking the cgroup so a failed scan can be retried in place.
        record = {'state': 'drain_pending', 'admission': self.admission, 'root': self.root.name,
                  'accountIdentity': self.account_identity, 'runnerDigest': self.runner_digest,
                  'receipt': receipt, 'failure': failure,
                  'accountDigest': hashlib.sha256(self.auth._account.encode()).hexdigest()}
        save_qualification_record(record)
        assert_qualification_cgroup_idle()
        credential = self.auth.snapshot(self.account_identity)
        record.update(state='stopped', credentialDigest=hashlib.sha256(credential['content'].encode()).hexdigest())
        save_qualification_record(record)
        return {'kind': 'drained', 'receipt': receipt}

    def close_unstarted(self):
        # Never destroy the only refreshed copy after a lost owner response.
        if not self.auth._launching:
            self.auth.forget()
            shutil.rmtree(self.root)


def serve(conn, settings, *, watchdog=None, frames=None):
    peer_pid = expected_core(conn, settings)
    allocation = None
    allocation_cleaned = False
    qualification = None
    consumed = {}
    retired = None

    with conn.makefile('rb', buffering=0) as stream:
        frames = frames or OwnerFrames(stream)

        def check_channel():
            # Detect queued input without consuming any part of the next
            # frame. Even a fragment can be the beginning of Stop.
            if frames.has_buffered_input() or peer_gone(conn):
                raise ValueError('Native owner channel has pending input or closed')

        def wait_for_frame():
            if watchdog is None:
                return
            while True:
                healthy = allocation is None or allocation.watchdog_healthy(watchdog.poll_seconds * 2)
                watchdog.heartbeat(can_kick=healthy, peer_pid=None if peer_gone(conn) else peer_pid)
                if select.select([conn], [], [], watchdog.poll_seconds)[0]:
                    return

        try:
            while (frame := frames.read(wait_for_frame)) is not None:
                response = {'id': frame['id']}
                report_startup = False
                operation, params = frame['op'], frame['params']
                entered = time.monotonic_ns() if operation in ('prepare', 'request_start') else None
                admission_allocation = None
                admission_phase = 'task_binding'
                admission_outcome = 'accepted'
                try:
                    if operation == 'check_readiness':
                        policy = load_policy()
                        target = set(params) == {'companyId', 'agentId', 'runnerDigest'}
                        agent = uuid(params['agentId']) if target else None
                        if ((not target and set(params) != {'companyId'})
                                or not company_enrolled(policy, uuid(params['companyId']))
                                or (target and (('agent_id' in policy and agent != policy['agent_id'])
                                    or params['runnerDigest'] != settings['digest']))):
                            raise ValueError('Native readiness scope is unavailable')
                        expected_core(conn, settings)
                        if load_settings() != settings:
                            raise ValueError('Native readiness owner configuration changed')
                        verify_local_profile()
                        protected_parents(RUNTIME)
                        protected_control(RUNTIME, directory=True)
                        if allocation is not None and not allocation_cleaned:
                            if target:
                                raise ValueError('Native requalification requires an idle protected owner')
                            if not allocation.can_retire():
                                raise ValueError('Native readiness requires a drained allocation')
                            allocation.cleanup()
                            allocation_cleaned = True
                            # Keep both the current identity and previous receipt.
                            # Readiness must not advance the replay window.
                        if native_resources_present():
                            raise ValueError('Native readiness requires an idle protected owner')
                        if target:
                            if 'second_runner_user' in settings:
                                protected_control(SECONDARY, directory=True)
                                if RUNTIME != PRIMARY or native_task_resources_present(SECONDARY):
                                    raise ValueError('Qualification requires both owners idle')
                            assert_qualification_cgroup_idle()
                        value = {'ready': True, 'runnerDigest': settings['digest']} if target else {'ready': True}
                    elif operation == 'qualify':
                        if RUNTIME == SECONDARY:
                            raise ValueError('Qualification requires the primary owner')
                        expected_core(conn, settings)
                        if load_settings() != settings:
                            raise ValueError('Native qualification owner configuration changed')
                        if params.get('kind') == 'start' and params.keys() == {'kind', 'admission', 'managed'}:
                            admission = params['admission']
                            qualification_deadline(admission)
                            if admission.get('runnerDigest', settings['digest']) != settings['digest']:
                                raise ValueError('Native qualification Runner artifact changed')
                            operation_id = admission['lifecycleOperationId']
                            now = time.time_ns() // 1_000_000
                            consumed = {key: expiry for key, expiry in consumed.items() if expiry > now}
                            saved = load_qualification_record()
                            if (qualification is not None or operation_id in consumed or len(consumed) >= 128
                                    or saved is not None and saved['admission']['lifecycleOperationId'] == operation_id):
                                raise ValueError('Native qualification already admitted')
                            if allocation is not None and not allocation_cleaned:
                                if not allocation.can_retire():
                                    raise ValueError('Native qualification requires a drained allocation')
                                allocation.cleanup()
                                allocation_cleaned = True
                            verify_local_profile()
                            assert_qualification_cgroup_idle()
                            consumed[operation_id] = admission['expiresAtUnixMs']
                            qualification = Qualification(settings, admission, params['managed'])
                            try:
                                value = qualification.start(lambda: expected_core(conn, settings))
                            except BaseException:
                                if not qualification.auth._launching:
                                    qualification.close_unstarted()
                                    qualification = None
                                raise
                        elif (params.get('kind') in ('recover', 'settle', 'discard')
                              and params.keys() == {'kind', 'admission', 'accountIdentity'}):
                            value = qualification_settlement(settings, params)
                            if value['kind'] == 'settled':
                                qualification = None
                        else:
                            raise ValueError('Unsupported native qualification phase')
                    elif operation == 'acquire':
                        if retired and retired['taskId'] == params['creationId']:
                            raise ValueError('Native acquisition was already retired')
                        if allocation is not None and allocation.can_retire() and allocation.id != params['creationId']:
                            retired = allocation.observe()
                            if not allocation_cleaned:
                                allocation.cleanup()
                            allocation = None
                            allocation_cleaned = False
                        if allocation is None:
                            allocation = Allocation(settings, params['scope'], params['creationId'], params['expiresAt'])
                        if (allocation.id != params['creationId'] or allocation.scope != params['scope']
                                or allocation.stopped.is_set()):
                            raise ValueError('A different native allocation is active')
                        value = {'taskId': allocation.id, 'expiresAt': allocation.expiry, 'runner': {
                            'digest': settings['digest'], 'version': settings['version']}}
                    elif operation == 'settle_prior_termination':
                        expected_core(conn, settings)
                        if (load_settings() != settings or allocation is not None and not allocation_cleaned
                                or qualification is not None):
                            raise ValueError('Native replacement owner is not idle')
                        value = settle_prior_termination(params, settings)
                    elif operation == 'credentials' and retired and params.get('taskId') == retired['taskId']:
                        value = confirm_empty_retired_snapshot(params, retired['runId'])
                    elif operation == 'credentials' and allocation_cleaned and params.get('taskId') == allocation.id:
                        value = confirm_empty_retired_snapshot(params, allocation.scope['runId'])
                    elif retired and params.get('taskId') == retired['taskId'] and operation in ('stop', 'complete', 'retire', 'status'):
                        value = retired if operation == 'status' else None
                    elif allocation is None or params.pop('taskId', None) != allocation.id:
                        raise ValueError('Unknown protected native task')
                    elif allocation_cleaned:
                        admission_phase = 'task_retired'
                        if operation not in ('status', 'stop', 'complete', 'retire'):
                            raise ValueError('Native task was already cleaned')
                        value = allocation.observe() if operation == 'status' else None
                    elif operation == 'prepare':
                        admission_allocation = allocation
                        allocation.admission_phase = 'prepare_parameters'
                        value = allocation.prepare(params['projectId'], params['identity'], params.get('accountIdentity'),
                                                   params['readOnly'], check_channel=check_channel, fresh=params.get('fresh'))
                        allocation.record_prelaunch()
                    elif operation == 'request_start':
                        admission_allocation = allocation
                        allocation.admission_phase = 'start_scope'
                        value = allocation.request_start(params, check_channel=check_channel)
                        allocation.record_prelaunch(accepted=True)
                    elif operation == 'decide_start':
                        value = allocation.decide_start(params['generation'], params['allowed'])
                    elif operation == 'status':
                        allocation.reconcile_prestart()
                        value = allocation.observe()
                    elif operation == 'connection':
                        value = allocation.connection()
                    elif operation == 'state':
                        value = allocation.state()
                    elif operation == 'credentials':
                        value = allocation.credentials(params['accountIdentity'])
                    elif operation == 'stop':
                        value = allocation.stop()
                        report_startup = True
                    elif operation == 'complete':
                        value = allocation.complete()
                        report_startup = True
                    elif operation == 'retire':
                        value = allocation.retire()
                        report_startup = True
                    else:
                        raise ValueError('Unsupported private SDK method')
                    response['result'] = value
                except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
                    # Do not serialize opaque startup arguments, credentials or
                    # child error details into the parent worker's logs.
                    response['error'] = 'DevStack native owner could not confirm the requested operation'
                    admission_outcome = 'busy' if isinstance(exc, BlockingIOError) else 'refused'
                    if operation == 'request_start' and isinstance(exc, LedgerUnavailable):
                        admission_allocation.admission_phase = (
                            'start_ledger_capacity' if isinstance(exc, LedgerFull) else 'start_ledger_storage')
                try:
                    conn.sendall(json.dumps(response, separators=(',', ':')).encode() + b'\n')
                finally:
                    if entered is not None:
                        # The entry and result are recorded together after the reply.
                        # The trusted journal envelope identifies this owner instance.
                        journal_event({'event': 'devstack.native-runner-admission', 'operation': operation,
                                       'entered': True, 'outcome': admission_outcome,
                                       'phase': (admission_allocation.admission_phase if admission_allocation is not None
                                                 else admission_phase),
                                       'elapsedMs': min(180_000, (time.monotonic_ns() - entered) // 1_000_000)})
                if report_startup:
                    # Core can retain the channel after release. Record the
                    # observed drain after acknowledging it, before the next task.
                    allocation.journal_startup()
        finally:
            if watchdog is not None:
                watchdog.clear_channel()
            if qualification is not None:
                qualification.close_unstarted()
            if allocation is not None and not allocation_cleaned:
                allocation.cleanup()


if __name__ == '__main__':
    try:
        os.umask(0o077)
        with socket.socket(fileno=os.dup(0)) as peer, peer.makefile('rb', buffering=0) as source:
            settings = load_settings()
            expected_core(peer, settings)
            frames = OwnerFrames(source)
            RUNTIME = select_runtime(settings, frames)
            protected_parents(RUNTIME)
            protected_control(RUNTIME, directory=True)
            if (RUNTIME.stat().st_gid, stat.S_IMODE(RUNTIME.stat().st_mode)) != (0, 0o711):
                raise ValueError('Invalid native owner runtime directory')
            # Keep the lock for this process lifetime, including final cleanup.
            directory = os.open(RUNTIME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            serve(peer, runtime_settings(settings, RUNTIME), watchdog=Watchdog.from_environment(), frames=frames)
    except (KeyError, TypeError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        sys.exit('Protected native owner unavailable')
