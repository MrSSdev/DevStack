#!/usr/bin/env python3
"""Durable administrator-only lifecycle for disposable registered executors."""
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

INSTALLED = Path('/opt/devstack/daemon/project_executor_sessions.py')
MODULES = (
    'project_executor_sessions.py', 'project_registered_executor.py', 'project_executor.py',
    'project_pilot.py', 'project_isolation_preflight.py', 'project_runtime_identity.py',
    'project_idmap.py', 'project_mounts.py', 'project_access.py', 'project_data_views.py',
    'project_runtime.py', 'project_http.py', 'project_lifecycle.py', 'devstackd.py',
    'managed_services.py',
)


def check_installation(*, staged=False):
    controller = Path(__file__).absolute()
    tree = controller.parents[1]
    allowed_path = (tree.parent == INSTALLED.parents[2]
                    and re.fullmatch(r'\.devstack-stage\.[a-zA-Z0-9]{8}', tree.name)
                    and controller == tree / 'daemon' / INSTALLED.name) if staged else controller == INSTALLED
    if (os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site
            or not allowed_path):
        raise ValueError('Run the installed session controller as root with python3 -I -S')
    files = [*(controller.parent / name for name in MODULES),
             tree / 'framework-installers/common.py']
    directories = {*controller.parents, files[-1].parent}
    snapshot = {}
    for path in (*sorted(directories, key=lambda p: len(p.parts)), *files):
        info = path.lstat()
        directory = path in directories
        if (not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
                or info.st_uid or info.st_mode & 0o022 or not directory and info.st_nlink != 1):
            raise ValueError('Unprotected session controller installation')
        snapshot[path] = (info.st_dev, info.st_ino) if directory else (
            info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
    return snapshot


if __name__ == '__main__':
    try:
        STAGED_CHECK = sys.argv[1:] == ['check-staged-update-locked']
        INSTALLATION = check_installation(staged=STAGED_CHECK)
    except (OSError, ValueError):
        sys.exit('Session controller requires a protected installation and an isolated root interpreter')
    sys.dont_write_bytecode = True
    sys.pycache_prefix = '/dev/null'
    sys.path.append(str(Path(__file__).absolute().parent))

from project_executor import EXECUTOR_PROPERTIES, close_inherited_fds, identifier
from project_isolation_preflight import SLUG, USER, protected_parents, read_control_json
from project_lifecycle import LIVE, STOPPED, SYSTEMCTL, SYSTEMD_RUN, run
from project_pilot import registry_lock, require_backend
from project_registered_executor import (AGENT_PROFILES, CHECKOUT_PROFILES, CHECKOUT_RO, CHECKOUT_RW,
                                         DIRECT_PROFILES, PROFILE,
                                         RegisteredSession, current_registration, installed_core,
                                         launch_registered_locked, verified_binding)
from project_runtime_identity import (SESSION_STATE, account_name, exists, provision_registered_session,
                                      sync_directory, verify_binding)

MAX_RESERVATIONS = 64
MAX_PROOFS = 4
MAX_LIVE = 8
RUNTIME_SECONDS = 35
MAX_JOURNAL = 128 * 1024
UNIT_PREFIX = 'devstack-executor-session-'
FIXTURE = re.compile(r'executor-accept-[a-z0-9][a-z0-9-]{0,23}\Z')
AGENT = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}\Z')
STATES = {'reserved', 'authorized', 'starting', 'running', 'stopping', 'finished', 'failed', 'recovery_required'}
TERMINAL = {'finished', 'failed'}
REASONS = {'proof-passed', 'proof-incomplete', 'stopped', 'revoked', 'controller-restarted',
           'binding-changed', 'readiness-lost', 'start-failed', 'cleanup-unconfirmed',
           'unit-unconfirmed', 'identity-unconfirmed', 'output-unconfirmed',
           'unit-still-active', 'runtime-still-present', 'cgroup-still-populated',
           'mounts-still-visible', 'credentials-still-in-use'}
RUNTIME = Path('/run')
CGROUP = Path('/sys/fs/cgroup')
MAINTENANCE_LOCK = SESSION_STATE.with_name('executor-update.lock')
ERRORS = (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError, RecursionError)
LIVE_DIAGNOSTICS = frozenset({
    'Registered proof binding changed', 'Registered proof source changed during verification',
    'Unsafe registered proof metadata', 'Invalid registered proof marker size',
    'Registered PHP/HTTP runtime is missing or degraded', 'Unknown isolated runtime invocation',
    'Protected isolated route or legacy pool state is inconsistent', 'HTTPS ingress is unavailable',
    'Cannot verify private endpoint: php', 'Cannot verify private endpoint: http',
})


class SessionError(RuntimeError):
    pass


class CleanupPending(SessionError):
    pass


def private_file(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_gid
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > maximum):
            raise SessionError('Invalid protected session file')
        return fd
    except BaseException:
        os.close(fd)
        raise


def private_directory(path):
    protected_parents(path)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_gid
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise SessionError('Invalid protected session directory')


def numbers(value, count, *, positive=False):
    return (isinstance(value, list) and len(value) == count
            and all(type(n) is int and (n > 0 if positive else n >= 0) for n in value))


def validate_record(session_id, record):
    if (not isinstance(record, dict) or set(record) != {
            'request', 'nonce', 'state', 'binding', 'invocation', 'identity', 'reason'}):
        raise SessionError('Invalid session record')
    identifier(session_id)
    identifier(record['nonce'])
    request = record['request']
    if (not isinstance(request, dict) or set(request) != {
            'schema', 'session_id', 'project_id', 'agent_id', 'profile', 'generation'}
            or type(request['schema']) is not int or request['schema'] != 1
            or request['session_id'] != session_id or request['profile'] not in (PROFILE, *DIRECT_PROFILES)
            or not isinstance(request['agent_id'], str) or not AGENT.fullmatch(request['agent_id'])):
        raise SessionError('Invalid registered proof request')
    identifier(request['project_id'])
    identifier(request['generation'])
    state, reason = record['state'], record['reason']
    if (not isinstance(state, str) or state not in STATES
            or (state in TERMINAL | {'recovery_required'}
                and (not isinstance(reason, str) or reason not in REASONS))
            or (state not in TERMINAL | {'recovery_required'} and reason is not None)):
        raise SessionError('Invalid session state')
    identity = record['identity']
    if identity is not None and (not numbers(identity, 2, positive=True)
                                 or any(n >= 2**32 - 1 for n in identity)):
        raise SessionError('Invalid session credentials')
    invocation = record['invocation']
    if invocation is not None:
        identifier(invocation)
        if int(invocation, 16) == 0 or identity is None:
            raise SessionError('Invalid session invocation')
    binding = record['binding']
    if state in TERMINAL and (binding is not None or invocation is not None):
        raise SessionError('Terminal session retains launch evidence')
    if ((state == 'reserved' and (binding is not None or invocation is not None or identity is not None))
            or (state in {'authorized', 'starting', 'running'} and binding is None)
            or (state == 'authorized' and (request['profile'] not in AGENT_PROFILES or invocation is not None))
            or (state == 'running' and invocation is None)):
        raise SessionError('Incomplete launch evidence')
    if binding is None:
        return
    agent = request['profile'] in AGENT_PROFILES
    fields_required = {'request', 'boot', 'path', 'developer', 'pilot', 'routing',
                       'invocations', 'source', 'executor'}
    if agent:
        fields_required.add('controller')
    count, fields = (3, 8) if request['profile'] == PROFILE else (1, 5)
    if (not isinstance(binding, dict) or set(binding) != fields_required
            or binding['request'] != request or identity is None
            or binding['executor'] != [account_name('s', session_id), *identity]
            or not isinstance(binding['path'], str) or len(binding['path']) > 4096
            or not Path(binding['path']).is_relative_to('/home') or '..' in Path(binding['path']).parts
            or (not agent and not FIXTURE.fullmatch(Path(binding['path']).name))
            or not all(numbers(binding[key], 2, positive=True) for key in ('developer', 'pilot'))
            or not isinstance(binding['routing'], list) or len(binding['routing']) != 2
            or not isinstance(binding['routing'][0], str) or len(binding['routing'][0]) > 253
            or type(binding['routing'][1]) is not bool
            or not isinstance(binding['invocations'], list) or len(binding['invocations']) != 2
            or not isinstance(binding['source'], list) or len(binding['source']) != count
            or not all(numbers(item, fields) for item in binding['source'])
            or not isinstance(binding['boot'], str)
            or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', binding['boot'])):
        raise SessionError('Invalid registered proof binding')
    if agent:
        parts = Path(binding['path']).parts
        if (len(parts) != 5 or parts[1] != 'home' or not USER.fullmatch(parts[2])
                or parts[3] != 'projects' or not SLUG.fullmatch(parts[4]) or parts[4] == 'devstack-source'
                or int(identifier(binding['controller']), 16) == 0):
            raise SessionError('Invalid agent checkout registration')
    for value in binding['invocations']:
        if int(identifier(value), 16) == 0:
            raise SessionError('Invalid hosting runtime invocation')


def encoded(data):
    return (json.dumps(data, sort_keys=True) + '\n').encode()


def replace_private(path, payload):
    fd, temporary = tempfile.mkstemp(prefix='.journal-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Journal:
    """The registry lock serializes the hot journal and immutable retirement receipts."""

    def __init__(self, base=SESSION_STATE):
        self.base = base
        self.path = base / 'journal.json'
        self.records = {}
        self.hot = {}
        self.archive = None
        if not os.path.lexists(base):
            return
        private_directory(base)
        try:
            os.close(private_file(self.path, MAX_JOURNAL))
            data = read_control_json(self.path)
            if (type(data.get('schema')) is not int or
                    not (data['schema'] == 1 and set(data) == {'schema', 'records'} or
                         data['schema'] == 2 and set(data) == {'schema', 'records', 'archive'}
                         and isinstance(data['archive'], str))
                    or not isinstance(data['records'], dict) or len(data['records']) > MAX_RESERVATIONS):
                raise SessionError('Unsupported session journal')
            self.hot = data['records']
            self.records = self.hot.copy()
            digest = self.archive = data.get('archive')
            while digest is not None:
                if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
                    raise SessionError('Invalid retirement checkpoint')
                path = base / ('retired-' + digest + '.json')
                os.close(private_file(path, MAX_JOURNAL))
                batch = read_control_json(path)
                if (hashlib.sha256(encoded(batch)).hexdigest() != digest
                        or set(batch) != {'previous', 'records'} or not isinstance(batch['records'], dict)
                        or not 1 <= len(batch['records']) <= MAX_RESERVATIONS):
                    raise SessionError('Invalid retirement receipt')
                for sid, entry in batch['records'].items():
                    if sid in self.records or not isinstance(entry, dict) or entry.get('state') not in ('finished', 'failed'):
                        raise SessionError('Invalid retired session')
                    self.records[sid] = entry
                digest = batch['previous']
            generations, grants, uids, gids = set(), set(), set(), set()
            for sid, record in self.records.items():
                validate_record(sid, record)
                generation = record['request']['generation']
                if generation in generations:
                    raise SessionError('Duplicate session generation')
                generations.add(generation)
                request = record['request']
                if request['profile'] in AGENT_PROFILES and record['state'] not in TERMINAL:
                    scope = request['project_id'], request['agent_id']
                    if scope in grants:
                        raise SessionError('Duplicate outstanding agent grant')
                    grants.add(scope)
                if record['identity'] is not None:
                    uid, gid = record['identity']
                    if uid in uids or gid in gids:
                        raise SessionError('Duplicate reserved session identity')
                    uids.add(uid)
                    gids.add(gid)
            for child in base.iterdir():
                if child.name.startswith('session-'):
                    if child.name[8:] not in self.records:
                        raise SessionError('Untracked session resources')
                    private_directory(child)
        except ERRORS:
            raise SessionError('Executor journal requires administrator recovery') from None

    def commit(self, hot, archive):
        data = {'schema': 1, 'records': hot}
        if archive is not None:
            data.update(schema=2, archive=archive)
        payload = encoded(data)
        if len(payload) > MAX_JOURNAL:
            raise SessionError('Executor journal size limit reached')
        if not os.path.lexists(self.base):
            self.base.mkdir(mode=0o700)
            sync_directory(self.base.parent)
        private_directory(self.base)
        replace_private(self.path, payload)
        self.hot, self.archive = hot, archive

    def save(self, sid, record):
        record = json.loads(json.dumps(record))
        validate_record(sid, record)
        if sid in self.records and sid not in self.hot:
            raise SessionError('Session is permanently retired')
        hot = {**self.hot, sid: record}
        if len(hot) > MAX_RESERVATIONS:
            raise SessionError('Session reservation limit reached')
        self.commit(hot, self.archive)
        self.records = {**self.records, sid: record}
        return record

    def retire(self, session):
        if session.entry['state'] not in TERMINAL:
            raise SessionError('Retirement requires a terminal receipt')
        sid = session.session_id
        if sid not in self.hot:
            return
        identity = session.entry['identity']
        if identity is not None:
            if session.identity() != identity:
                raise SessionError('Retired executor identity changed')
        elif (exists(pwd.getpwnam, account_name('s', sid)) or exists(grp.getgrnam, account_name('s', sid))):
            raise SessionError('Unexpected executor account')
        if os.path.lexists(session.record):
            private_directory(session.record)
            expected = {'identity-s.json'} if identity is not None else set()
            if {p.name for p in session.record.iterdir()} != expected:
                raise SessionError('Session directory requires cleanup')
        confirm_cleanup(session)
        if identity is not None and credentials_in_use(*identity):
            raise CleanupPending('credentials-still-in-use')
        # Leave locked NSS accounts, groups and allocation evidence in place.
        # Detached mounts, ACLs and offline volumes cannot be globally enumerated.
        payload = encoded({'previous': self.archive, 'records': {sid: session.entry}})
        digest = hashlib.sha256(payload).hexdigest()
        replace_private(self.base / ('retired-' + digest + '.json'), payload)
        self.commit({k: v for k, v in self.hot.items() if k != sid}, digest)

    def make_room(self):
        if len(self.hot) < MAX_RESERVATIONS:
            return
        for sid, record in self.hot.items():
            if record['state'] in TERMINAL:
                try:
                    self.retire(DurableSession(self.base, sid, record))
                    return
                except CleanupPending:
                    continue
        raise SessionError('No session is confirmed eligible for retirement')


class DurableSession(RegisteredSession):
    identity_slot = 's'

    def __init__(self, base, session_id, entry):
        super().__init__(base, session_id)
        self.entry = entry

    @property
    def runtime_directory(self):
        return UNIT_PREFIX + self.session_id

    @property
    def description(self):
        return 'DevStack registered proof ' + self.session_id + ' ' + self.entry['nonce']

    @property
    def cgroup(self):
        return '/system.slice/' + self.unit

    @property
    def output(self):
        return self.record / 'output'

    def request(self):
        return self.entry['request']

    def launch_command(self):
        return ['/usr/bin/python3', '-I', '-S', str(INSTALLED), 'launch',
                self.session_id, self.entry['nonce']]

    def enqueue(self):
        return run([SYSTEMD_RUN, '--quiet', '--collect', '--service-type=exec',
                    '--unit=' + self.unit, '--description=' + self.description,
                    '--slice=system.slice', *EXECUTOR_PROPERTIES,
                    f'--property=RuntimeMaxSec={RUNTIME_SECONDS}s', '--property=TimeoutStartSec=10s',
                    '--property=MemoryMax=256M', '--property=CPUQuota=100%',
                    '--property=LimitFSIZE=64K', '--property=Restart=no',
                    '--property=RuntimeDirectory=' + self.runtime_directory,
                    '--property=RuntimeDirectoryMode=0711',
                    '--property=StandardOutput=file:' + str(self.output),
                    *self.launch_command()], timeout=12)

    def observe(self):
        result = run([SYSTEMCTL, 'show', '--no-pager', '--all',
                      '--property=Id,LoadState,ActiveState,Transient,User,Description,'
                      'ExecStart,ExecStartPre,ExecStartPost,FragmentPath,DropInPaths,'
                      'ControlGroup,InvocationID,RuntimeDirectory,KillMode,Restart,'
                      'PrivateMounts,NoNewPrivileges',
                      '--', self.unit], timeout=5)
        pairs = [line.split('=', 1) for line in result.stdout.splitlines() if '=' in line]
        fields = dict(pairs)
        state = fields.get('ActiveState')
        if (len(fields) != len(pairs) or fields.get('Id') != self.unit
                or state not in (STOPPED - {'absent'}) | LIVE):
            raise SessionError('Cannot identify executor unit')
        if (fields.get('LoadState') == 'not-found' and state == 'inactive'
                and result.returncode in (0, 1)
                and not fields.get('ControlGroup') and not fields.get('FragmentPath')):
            return 'absent', None
        command = '{ path=/usr/bin/python3 ; argv[]=' + ' '.join(self.launch_command())
        invocation = fields.get('InvocationID')
        expected = self.entry['invocation']
        if (result.returncode or fields.get('LoadState') != 'loaded'
                or fields.get('Transient') != 'yes' or fields.get('User') not in ('', 'root')
                or fields.get('Description') != self.description
                or fields.get('FragmentPath') != '/run/systemd/transient/' + self.unit
                or fields.get('DropInPaths') != ''
                or fields.get('ExecStartPre', '') or fields.get('ExecStartPost', '')
                or not re.fullmatch(re.escape(command) + r' ; ignore_errors=no ; [^{}\n]* }',
                                    fields.get('ExecStart', ''))
                or fields.get('RuntimeDirectory') != self.runtime_directory
                or fields.get('KillMode') != 'control-group' or fields.get('Restart') != 'no'
                or fields.get('PrivateMounts') != 'yes' or fields.get('NoNewPrivileges') != 'yes'
                or fields.get('ControlGroup') not in ('', self.cgroup)
                or state == 'active' and fields.get('ControlGroup') != self.cgroup
                or not isinstance(invocation, str) or not re.fullmatch(r'[0-9a-f]{32}', invocation)
                or state == 'active' and int(invocation, 16) == 0
                or (expected is not None and invocation != expected
                    and not (state in STOPPED and int(invocation, 16) == 0
                             and not fields.get('ControlGroup')))):
            raise SessionError('Foreign or ambiguous executor unit')
        return state, invocation

    def identity(self):
        private_directory(self.record)
        account = verify_binding(self.record, self.identity_slot)
        numbers = [account['uid'], account['gid']]
        if self.entry['identity'] is not None and self.entry['identity'] != numbers:
            raise SessionError('Executor credentials changed')
        return numbers

    def proof(self):
        fd = private_file(self.output, 65536)
        with os.fdopen(fd, 'rb') as stream:
            proof = stream.read(65537).splitlines()
        uid, gid = self.entry['identity']
        ready = f'ready {uid} {gid}'.encode('ascii')
        passed = {PROFILE: b'PASS: isolated registered read-only source',
                  CHECKOUT_RO: b'PASS: isolated registered checkout ro',
                  CHECKOUT_RW: b'PASS: isolated registered checkout rw',
                  'read-only': b'PASS: agent checkout ro', 'developer': b'PASS: agent checkout rw'}
        if proof == [ready, passed[self.request()['profile']]]:
            return 'passed'
        return 'ready' if proof and proof[0] == ready else None


def credentials_in_use(uid, gid):
    # The retained account prevents reuse even if detached references elsewhere
    # cannot be enumerated. Any visible real/effective/saved/fs IDs or group
    # use is an additional reason to refuse project cutover.
    for process in Path('/proc').iterdir():
        if not process.name.isdecimal():
            continue
        try:
            # Linux credentials belong to a thread. Include non-leader threads.
            for task in (process / 'task').iterdir():
                try:
                    with (task / 'status').open() as stream:
                        for line in stream:
                            key, _, values = line.partition(':')
                            if (key == 'Uid' and str(uid) in values.split()
                                    or key in ('Gid', 'Groups') and str(gid) in values.split()):
                                return True
                except (FileNotFoundError, ProcessLookupError):
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def confirm_cleanup(session):
    if session.observe()[0] not in STOPPED:
        raise CleanupPending('unit-still-active')
    if os.path.lexists(RUNTIME / session.runtime_directory):
        raise CleanupPending('runtime-still-present')
    try:
        events = (CGROUP / session.cgroup.lstrip('/') / 'cgroup.events').read_text().splitlines()
    except FileNotFoundError:
        events = ['populated 0']
    if 'populated 0' not in events:
        raise CleanupPending('cgroup-still-populated')
    expected_mount = str(RUNTIME / session.runtime_directory)
    with Path('/proc/self/mountinfo').open() as stream:
        for line in stream:
            mountpoint = line.split()[4]
            if mountpoint == expected_mount or mountpoint.startswith(expected_mount + '/'):
                raise CleanupPending('mounts-still-visible')


def result(record):
    return {**record['request'], 'state': record['state'], 'reason': record['reason']}


def wait_for_cleanup(session, identity):
    # The manager's inactive reply can precede collection of the transient
    # cgroup, RuntimeDirectory or a recently killed process. Recheck only
    # observations here. Never retry the stop or execute a command again.
    deadline = time.monotonic() + 2
    while True:
        try:
            confirm_cleanup(session)
            if identity is not None and credentials_in_use(*identity):
                raise CleanupPending('credentials-still-in-use')
            return
        except (SessionError, FileNotFoundError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def stop(journal, session, reason='stopped'):
    sid, entry = session.session_id, session.entry
    if entry['state'] in TERMINAL:
        return result(entry)
    session.entry = entry = journal.save(sid, {**entry, 'state': 'stopping', 'reason': None})
    uncertain = 'unit-unconfirmed'
    try:
        if session.observe()[0] not in STOPPED:
            run([SYSTEMCTL, 'stop', '--', session.unit], timeout=8)
        uncertain = 'identity-unconfirmed'
        name = account_name('s', sid)
        identity_path = session.record / 'identity-s.json'
        if os.path.lexists(identity_path):
            identity = session.identity()
        else:
            if entry['identity'] is not None or exists(pwd.getpwnam, name) or exists(grp.getgrnam, name):
                raise SessionError('Executor allocation is unconfirmed')
            identity = None
        uncertain = 'cleanup-unconfirmed'
        wait_for_cleanup(session, identity)
        uncertain = 'output-unconfirmed'
        if os.path.lexists(session.output):
            private_directory(session.record)
            os.close(private_file(session.output, 65536))
            session.output.unlink()
            sync_directory(session.record)
        return result(journal.save(sid, {**entry, 'binding': None, 'invocation': None,
                                        'identity': identity, 'reason': reason,
                                        'state': 'finished' if reason in {
                                            'proof-passed', 'stopped', 'revoked'} else 'failed'}))
    except CleanupPending as exc:
        uncertain = exc.args[0]
    except ERRORS:
        pass
    return result(journal.save(sid, {**entry, 'state': 'recovery_required', 'reason': uncertain}))


def refresh(journal, session):
    entry = session.entry
    if entry['state'] in TERMINAL | {'recovery_required'}:
        return result(entry)
    if entry['state'] == 'authorized':
        try:
            verified_binding(session, identity_slot='s', expected_binding=entry['binding'], live=True)
            return result(entry)
        except ERRORS:
            return stop(journal, session, 'binding-changed')
    if entry['state'] in {'reserved', 'stopping'}:
        return stop(journal, session, 'start-failed')
    try:
        state, invocation = session.observe()
    except ERRORS:
        # A systemctl query can straddle collection. Re-read the manager
        # before interpreting missing properties as a change in ownership.
        try:
            state, invocation = session.observe()
        except ERRORS:
            return stop(journal, session, 'proof-incomplete')
    if state == 'deactivating':
        return result({**entry, 'state': 'stopping'})
    if state in STOPPED:
        try:
            passed = entry['invocation'] is not None and session.proof() == 'passed'
        except ERRORS:
            passed = False
        return stop(journal, session, 'proof-passed' if passed else 'proof-incomplete')
    try:
        verified_binding(session, identity_slot='s', expected_binding=entry['binding'], live=True)
    except ERRORS:
        if session.request()['profile'] in AGENT_PROFILES:
            return stop(journal, session, 'binding-changed')
        # Reconcile read-only host evidence once more if a listener probe or
        # metadata read overlapped a transition. A repeated discrepancy revokes.
        try:
            verified_binding(session, identity_slot='s', expected_binding=entry['binding'], live=True)
        except ERRORS as exc:
            diagnostic = str(exc) if str(exc) in LIVE_DIAGNOSTICS else type(exc).__name__
            print(f'Executor {session.session_id} live binding refused ({diagnostic})', file=sys.stderr)
            return stop(journal, session, 'binding-changed')
    try:
        ready = (state == 'active' and invocation == entry['invocation']
                 and session.proof() in {'ready', 'passed'})
        if ready and entry['state'] == 'starting':
            entry = journal.save(session.session_id, {**entry, 'state': 'running'})
        elif not ready and entry['state'] == 'running':
            return stop(journal, session, 'readiness-lost')
        return result(entry)
    except ERRORS:
        return stop(journal, session, 'readiness-lost')


def lookup(journal, value):
    sid = identifier(value)
    entry = journal.records.get(sid)
    if entry is None:
        raise SessionError('Unknown executor session')
    return DurableSession(journal.base, sid, entry)


def revoke_agent(journal, project_id, agent_id):
    identifier(project_id)
    if not AGENT.fullmatch(agent_id):
        raise SessionError('Invalid logical agent ID')
    for sid, entry in journal.records.items():
        request = entry['request']
        if (entry['state'] not in TERMINAL and request['profile'] in AGENT_PROFILES
                and (request['agent_id'], request['project_id']) == (agent_id, project_id)):
            receipt = stop(journal, DurableSession(journal.base, sid, entry), 'revoked')
            if receipt['state'] not in TERMINAL:
                raise SessionError('Prior agent session requires recovery')
    # Even an untracked resource elsewhere must not keep a known grant alive.
    # Refuse a replacement or a clean receipt until inventory is confirmed.
    require_tracked_resources(journal, project_id=project_id)
    return {'agent_id': agent_id, 'project_id': project_id, 'profile': 'none', 'state': 'revoked'}


def start(journal, project_id, generation, agent_id, *, profile=PROFILE):
    identifier(project_id)
    identifier(generation)
    if not isinstance(agent_id, str) or not AGENT.fullmatch(agent_id):
        raise SessionError('Invalid logical agent ID')
    if profile not in (PROFILE, *DIRECT_PROFILES):
        raise SessionError('Unsupported registered executor profile')
    agent = profile in AGENT_PROFILES
    for sid, entry in journal.records.items():
        previous = entry['request']
        if previous['generation'] == generation:
            if (previous['project_id'], previous['agent_id'], previous['profile']) != (project_id, agent_id, profile):
                raise SessionError('Proof generation already belongs to another request')
            return refresh(journal, DurableSession(journal.base, sid, entry))
    if agent:
        # Replacing or downgrading a grant first drains just its predecessor.
        revoke_agent(journal, project_id, agent_id)
    active = [e for e in journal.records.values() if e['state'] not in TERMINAL]
    if (len(active) >= MAX_LIVE or not agent and
            sum(e['request']['profile'] not in AGENT_PROFILES for e in active) >= MAX_PROOFS):
        raise SessionError('Executor has reached its active session limit')
    registration = current_registration(project_id)
    if not agent and not FIXTURE.fullmatch(registration.path.name):
        raise SessionError('Expected an explicitly named disposable Laravel registration')
    if installed_core().managed_services.action_pending():
        raise SessionError('A managed service operation is pending')
    require_backend()
    # Never allocate over deleted or drifted reservations. Retaining the
    # locked accounts protects numbers even beyond the bounded proof journal.
    for sid, entry in journal.records.items():
        if entry['identity'] is not None:
            DurableSession(journal.base, sid, entry).identity()
        elif entry['state'] == 'recovery_required':
            raise SessionError('Unconfirmed executor allocation requires recovery')
    journal.make_room()
    sid = secrets.token_hex(16)
    if sid in journal.records:
        raise SessionError('Session ID collision')
    request = {'schema': 1, 'session_id': sid, 'project_id': project_id,
               'generation': generation, 'agent_id': agent_id, 'profile': profile}
    entry = journal.save(sid, {'request': request, 'nonce': secrets.token_hex(16),
                               'state': 'reserved', 'binding': None, 'invocation': None,
                               'identity': None, 'reason': None})
    session = DurableSession(journal.base, sid, entry)
    try:
        if session.observe()[0] != 'absent' or os.path.lexists(RUNTIME / session.runtime_directory):
            raise SessionError('Executor unit or runtime already exists')
        session.record.mkdir(mode=0o700)
        sync_directory(journal.base)
        account = provision_registered_session(session.record, sid, agent=agent)
        identity = [account['uid'], account['gid']]
        if credentials_in_use(*identity):
            raise SessionError('Allocated credentials already in use')
        binding, _, _ = verified_binding(session, enroll=True, identity_slot='s')
        if agent:
            session.entry = journal.save(sid, {**entry, 'identity': identity,
                                               'binding': binding, 'state': 'authorized'})
            return result(session.entry)
    except ERRORS:
        return stop(journal, session, 'start-failed')
    return enqueue(journal, session, identity, binding)


def enqueue(journal, session, identity, binding):
    try:
        fd = os.open(session.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        os.close(fd)
        sync_directory(session.record)
        session.entry = journal.save(session.session_id, {**session.entry, 'identity': identity,
                                                          'binding': binding, 'state': 'starting'})
        # Type=exec acknowledges Python's exec, before it needs the registry
        # lock. Only the verified payload can publish readiness afterwards.
        if session.enqueue().returncode:
            raise SessionError('Executor launch rejected by systemd')
        return result(session.entry)
    except ERRORS:
        return stop(journal, session, 'start-failed')


def dispatch(journal, sid, project_id, generation, agent_id, profile):
    session = lookup(journal, sid)
    request = session.request()
    if (profile not in AGENT_PROFILES or
            (profile, project_id, generation, agent_id) !=
            tuple(request[k] for k in ('profile', 'project_id', 'generation', 'agent_id'))):
        raise SessionError('No matching agent grant')
    if session.entry['state'] != 'authorized':
        raise SessionError('Agent grant is no longer available')
    try:
        if installed_core().managed_services.action_pending():
            raise SessionError('A managed service operation is pending')
        verified_binding(session, expected_binding=session.entry['binding'])
    except ERRORS:
        return stop(journal, session, 'binding-changed')
    return enqueue(journal, session, session.entry['identity'], session.entry['binding'])


def launch(journal, session, nonce):
    require_backend()
    entry = session.entry
    if (entry['state'] != 'starting' or entry['invocation'] is not None
            or nonce != entry['nonce']):
        raise SessionError('Executor launch is not reserved')
    state, invocation = session.observe()
    cgroup = Path('/proc/self/cgroup').read_text().splitlines()
    if (state != 'active' or invocation != os.getenv('INVOCATION_ID')
            or cgroup != ['0::' + session.cgroup]):
        raise SessionError('Executor launch does not match the systemd invocation')
    fd = private_file(session.output, 65536)
    try:
        if any(not os.path.samestat(os.fstat(fd), os.fstat(n)) for n in (1, 2)):
            raise SessionError('Executor output is not attached to the protected record')
    finally:
        os.close(fd)
    session.entry = journal.save(session.session_id, {**entry, 'invocation': invocation})
    launch_registered_locked(session, binding=entry['binding'], hold_seconds=20)


def resource_units():
    units = run([SYSTEMCTL, 'list-units', '--all', '--no-legend', '--no-pager',
                 '--plain', '--full', UNIT_PREFIX + '*.service'], timeout=5)
    if units.returncode:
        raise SessionError('Cannot inventory executor units')
    names = {line.split()[0] for line in units.stdout.splitlines() if line.strip()}
    for kind, directory in (('runtime', RUNTIME), ('cgroup', CGROUP / 'system.slice')):
        for path in directory.iterdir():
            if path.name.startswith(UNIT_PREFIX):
                names.add(path.name if kind == 'cgroup' else path.name + '.service')
    with Path('/proc/self/mountinfo').open() as stream:
        for line in stream:
            parts = Path(line.split()[4]).parts
            if len(parts) >= 3 and parts[1] == 'run' and parts[2].startswith(UNIT_PREFIX):
                names.add(parts[2] + '.service')
    return names


def require_tracked_resources(journal, *, project_id=None):
    owned = {UNIT_PREFIX + sid + '.service': (sid, entry)
             for sid, entry in journal.records.items()}
    resources = resource_units()
    if resources - owned.keys():
        raise SessionError('Untracked executor resources require administrator recovery')
    for unit in resources:
        sid, entry = owned[unit]
        if (entry['state'] in TERMINAL
                and (project_id is None or entry['request']['project_id'] == project_id)):
            # A collected unit can still briefly have an inactive manager
            # record. Check its resources, without stopping any terminal unit.
            confirm_cleanup(DurableSession(journal.base, sid, entry))
    return resources


def reconcile(*, restart=False, project_id=None, revoke=False):
    """Called with the registry lock, before any conflicting hosting change."""
    journal = Journal()
    if restart or revoke:
        require_tracked_resources(journal, project_id=project_id)
    blocked = []
    for sid, entry in journal.records.items():
        if entry['state'] in TERMINAL:
            continue
        if project_id is not None and entry['request']['project_id'] != project_id:
            continue
        session = DurableSession(journal.base, sid, entry)
        if restart or revoke:
            observed = stop(journal, session, 'controller-restarted' if restart else 'revoked')
        else:
            observed = refresh(journal, session)
        if observed['state'] == 'recovery_required':
            blocked.append(sid)
    if blocked and (restart or revoke):
        raise SessionError('Executor cleanup requires administrator recovery: ' + ', '.join(blocked))


def assert_idle():
    journal = Journal()
    if any(entry['state'] not in TERMINAL for entry in journal.records.values()):
        raise SessionError('Executor update refused: stop or recover all sessions before swapping code')
    if require_tracked_resources(journal):
        raise SessionError('Executor update refused: transient units or runtime directories remain')
    for sid, entry in journal.records.items():
        if entry['identity'] is not None:
            session = DurableSession(journal.base, sid, entry)
            if credentials_in_use(*session.identity()):
                raise SessionError('Executor update refused: retired credentials remain in use')


@contextmanager
def update_read_lock():
    protected_parents(MAINTENANCE_LOCK)
    fd = os.open(MAINTENANCE_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        other = private_file(MAINTENANCE_LOCK, 0)
        try:
            if not os.path.samestat(os.fstat(fd), os.fstat(other)):
                raise SessionError('Executor maintenance lock changed')
        finally:
            os.close(other)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SessionError('Executor start refused during a DevStack update') from None
        yield
    finally:
        os.close(fd)


def require_current_installation():
    if __name__ == '__main__' and check_installation(staged=STAGED_CHECK) != INSTALLATION:
        raise SessionError('Installed session controller changed, retry the operation')


def main(argv):
    match argv:
        case ['check-update-locked'] | ['check-staged-update-locked']:
            # The installed updater owns the project operations flock.
            require_current_installation()
            assert_idle()
            return None
        case ['grant', 'none', project, agent]:
            with registry_lock():
                require_current_installation()
                return revoke_agent(Journal(), project, agent)
        case ['grant', ('read-only' | 'developer') as profile, project, generation, agent]:
            with update_read_lock(), registry_lock():
                require_current_installation()
                return start(Journal(), project, generation, agent, profile=profile)
        case ['start', '--agent', profile, project, generation, agent, sid]:
            with update_read_lock(), registry_lock():
                require_current_installation()
                return dispatch(Journal(), sid, project, generation, agent, profile)
        case ['retire', sid]:
            with registry_lock():
                require_current_installation()
                journal = Journal()
                session = lookup(journal, sid)
                journal.retire(session)
                return result(session.entry)
        case ['start', '--disposable', project, generation, agent]:
            with update_read_lock(), registry_lock():
                require_current_installation()
                return start(Journal(), project, generation, agent)
        case ['start', '--disposable-checkout', ('ro' | 'rw') as mode, project, generation, agent]:
            with update_read_lock(), registry_lock():
                require_current_installation()
                return start(Journal(), project, generation, agent,
                             profile=CHECKOUT_RO if mode == 'ro' else CHECKOUT_RW)
        case [action, sid] if action in ('status', 'stop'):
            with registry_lock():
                require_current_installation()
                journal = Journal()
                session = lookup(journal, sid)
                return refresh(journal, session) if action == 'status' else stop(journal, session)
        case ['launch', sid, nonce]:
            close_inherited_fds()
            with registry_lock():
                require_current_installation()
                journal = Journal()
                launch(journal, lookup(journal, sid), nonce)
        case _:
            raise SessionError('Expected grant, start, status, stop or retire with exact session arguments')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        receipt = main(sys.argv[1:])
        if receipt is not None:
            print(json.dumps(receipt, sort_keys=True))
            if receipt['state'] in {'failed', 'recovery_required'}:
                sys.exit(2)
    except ERRORS as exc:
        # Administrative invocations get diagnostics. The systemd route can
        # expose only a fixed failure marker, never raw exceptions or paths.
        if sys.argv[1:2] == ['launch']:
            detail = 'registered proof preparation failed'
        elif isinstance(exc, (OSError, KeyError, subprocess.SubprocessError)):
            detail = 'cannot read or verify protected session state'
        else:
            detail = str(exc)
        print('DevStack executor: ' + detail[:400], file=sys.stderr)
        sys.exit(2)
