#!/usr/bin/env python3
"""Durable administrator-only lifecycle for disposable registered executors."""
from contextlib import ExitStack, closing, contextmanager, nullcontext
import errno
import fcntl
import grp
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time

INSTALLED = Path('/opt/devstack/daemon/project_executor_sessions.py')
MODULES = (
    'project_executor_sessions.py', 'project_registered_executor.py', 'project_executor.py', 'project_workspace.py', 'project_browser.py',
    'github_access.py', 'github_connection.py', 'github_installation.py',
    'github_projects.py', 'github_transport.py', 'github_relay.py', 'github_channel.py',
    'extension_manifest.py',
    'programmer_browser.cjs', 'programmer_browser_client.cjs',
    'project_pilot.py', 'project_isolation_preflight.py', 'project_runtime_identity.py',
    'project_idmap.py', 'project_mounts.py', 'project_access.py', 'project_data_views.py',
    'project_runtime.py', 'project_http.py', 'project_lifecycle.py', 'devstackd.py',
    'managed_services.py', 'project_removal.py', 'ai_project_tools.py', 'paperclip_qwen.py', 'local_ai.py', 'llama_launchers.py', 'llama_cpp_protocol.py',
    'llama_cpp_transport.py', 'panel_domains.py', 'paperclip_admin.py', 'paperclip_projects.py', 'paperclip_agent_setup.py', 'paperclip_panel.py', 'paperclip_pc01.py', 'paperclip_project_cap.py', 'paperclip_maintenance.py',
    'paperclip_codex_fixture.py', 'paperclip_native_exec.py', 'paperclip_native_owner.py',
    'paperclip_native_lifetime.py', 'paperclip_native_postdrain.py', 'paperclip_fresh_workspace.py',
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

from project_executor import (DEVELOPER_FILE_BYTES, DEVELOPER_RESOURCE_PROPERTIES, EXECUTOR_FILE_BYTES,
                              EXECUTOR_PROPERTIES, close_inherited_fds, identifier)
from project_isolation_preflight import SLUG, USER, mount_id, protected_parents, read_control_json
from project_lifecycle import EndpointProbeTimeout, LIVE, STOPPED, SYSTEMCTL, SYSTEMD_RUN, run
from project_pilot import registry_lock, require_backend
from project_registered_executor import (AGENT_PROFILES, CHECKOUT_PROFILES, CHECKOUT_RO, CHECKOUT_RW,
                                         DIRECT_PROFILES, PROFILE,
                                         RegisteredSession, current_boot_id, current_registration, grant_services, installed_core,
                                         launch_registered_locked, valid_boot_id, verified_binding)
from project_runtime_identity import (AGENT_END, AGENT_FIRST, HOME, SHELL, SESSION_STATE, account_name,
                                      check_agent_range, comment, exists, provision_registered_session, read_record,
                                      sync_directory, verify_binding)

MAX_RESERVATIONS = 64
MAX_PROOFS = 4
MAX_LIVE = 8
PAPERCLIP_CAP_STALE_EXIT = 3
RUNTIME_SECONDS = 35
DEVELOPER_RUNTIME_SECONDS = 1800
MAX_JOURNAL = 128 * 1024
UNIT_PREFIX = 'devstack-executor-session-'
BROWSER_PREFIX = 'devstack-browser-'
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
EMPTY_HISTORY = '0' * 64
PERMITS = Path('/run/devstack-agent-permits')
REVOKED_RECEIPT_TAG = '.revoked-'
ERRORS = (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError, RecursionError)
LIVE_DIAGNOSTICS = frozenset({
    'Registered proof binding changed', 'Registered proof source changed during verification',
    'Unsafe registered proof metadata', 'Invalid registered proof marker size',
    'Registered PHP/HTTP runtime is missing or degraded', 'Unknown isolated runtime invocation',
    'Protected isolated route or legacy pool state is inconsistent', 'HTTPS ingress is unavailable',
    'Cannot verify private endpoint: php', 'Cannot verify private endpoint: http',
})


class SessionError(RuntimeError):
    pass


class CoreUpdateBusy(SessionError):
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
    if (not isinstance(record, dict) or set(record) - {'stop_reason', 'paperclip_binding'} != {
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
    if request['project_id'] is None:
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT
        if (request['agent_id'] != PAPERCLIP_AGENT or request['profile'] != 'read-only'
                or 'paperclip_binding' not in record):
            raise SessionError('Invalid native conversation request')
    else:
        identifier(request['project_id'])
    identifier(request['generation'])
    if 'paperclip_binding' in record:
        from paperclip_pc01 import MANAGED_GRANT_AGENTS, SCOPE

        binding = record['paperclip_binding']
        if (request['agent_id'] not in MANAGED_GRANT_AGENTS or request['profile'] not in AGENT_PROFILES
                or not isinstance(binding, str) or not SCOPE.fullmatch(binding)):
            raise SessionError('Invalid Paperclip grant binding')
    state, reason = record['state'], record['reason']
    if (not isinstance(state, str) or state not in STATES
            or (state in TERMINAL | {'recovery_required'}
                and (not isinstance(reason, str) or reason not in REASONS))
            or (state not in TERMINAL | {'recovery_required'} and reason is not None)):
        raise SessionError('Invalid session state')
    if 'stop_reason' in record:
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT

        requested = record['stop_reason']
        if (request['agent_id'] != PAPERCLIP_AGENT or request['profile'] not in AGENT_PROFILES
                or state not in ('stopping', 'recovery_required')
                or not isinstance(requested, str) or requested not in REASONS):
            raise SessionError('Invalid pending Paperclip stop reason')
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
    if request['project_id'] is None:
        if (not isinstance(binding, dict) or set(binding) != {'request', 'boot', 'executor', 'controller'}
                or binding['request'] != request or identity is None or not valid_boot_id(binding['boot'])
                or int(identifier(binding['controller']), 16) == 0
                or binding['executor'] != [account_name('s', session_id), *identity]):
            raise SessionError('Invalid native conversation binding')
        return
    agent = request['profile'] in AGENT_PROFILES
    fields_required = {'request', 'boot', 'path', 'developer', 'pilot', 'routing',
                       'invocations', 'source', 'executor'}
    if agent:
        fields_required.add('controller')
        if isinstance(binding, dict) and 'database_owner' in binding:
            if 'paperclip_binding' not in record:
                raise SessionError('Unmanaged database checkout')
            identifier(binding['database_owner'])
            fields_required.add('database_owner')
        if isinstance(binding, dict) and 'services' in binding:
            fields_required.add('services')
            if (binding['services'] is None or
                    (isinstance(binding['services'], list) and 'mariadb' in binding['services'] and 'database_owner' not in binding) or
                    binding['services'] != grant_services(request['profile'], binding['services'])):
                raise SessionError('Invalid bound service selection')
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
            or not valid_boot_id(binding['boot'])):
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


def replace_private(path, payload, *, scratch=None):
    if scratch is None:
        fd, temporary = tempfile.mkstemp(prefix='.journal-', dir=path.parent)
        temporary = Path(temporary)
    else:
        # The caller holds the registry lock across both writing and rename.
        temporary = path.with_name(scratch)
        temporary.unlink(missing_ok=True)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


class Journal:
    """The registry lock serializes the hot journal and immutable retirement receipts."""

    def __init__(self, base=SESSION_STATE, *, recover=True, deadline=None):
        self.base = base
        self.recover = recover
        self.deadline = deadline
        self.path = base / 'journal.json'
        self.records = {}
        self.hot = {}
        self.archive = None
        self.indexed = False
        self.ambiguous_dirs = False
        self.next_id = AGENT_FIRST
        self.index = base / 'retired.sqlite3'
        self.prepared = base / 'retired.prepared'
        try:
            base.lstat()
        except FileNotFoundError:
            if boot_receipts():
                raise SessionError('Executor journal missing while boot-local permissions remain')
            return
        private_directory(base)
        try:
            os.close(private_file(self.path, MAX_JOURNAL))
            data = read_control_json(self.path)
            self.indexed = type(data.get('schema')) is int and data['schema'] == 3
            if (type(data.get('schema')) is not int or
                    not (data['schema'] == 1 and set(data) == {'schema', 'records'} or
                         data['schema'] == 2 and set(data) == {'schema', 'records', 'archive'}
                         and isinstance(data['archive'], str) or self.indexed
                         and set(data) == {'schema', 'records', 'archive', 'next_id'}
                         and isinstance(data['archive'], str) and re.fullmatch('[0-9a-f]{64}', data['archive'])
                         and type(data['next_id']) is int and AGENT_FIRST <= data['next_id'] <= AGENT_END)
                    or not isinstance(data['records'], dict) or len(data['records']) > MAX_RESERVATIONS):
                raise SessionError('Unsupported session journal')
            self.hot = data['records']
            self.records = self.hot.copy()
            digest = self.archive = data.get('archive')
            if self.indexed:
                self.next_id = data['next_id']
                if not os.path.lexists(self.index) and os.path.lexists(self.prepared):
                    self.publish_index()
            elif os.path.lexists(self.index):
                raise SessionError('Legacy journal conflicts with committed retirement catalog')
            while not self.indexed and digest is not None:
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
            if self.indexed:
                self.check_checkpoint()
            for child in base.iterdir():
                if child.name.startswith('session-'):
                    sid = child.name[8:]
                    try:
                        private_directory(child)
                        if sid not in self.hot:
                            if self.record_for(sid) is None:
                                self.ambiguous_dirs = True
                            elif self.indexed:
                                self.park(child)
                    except ERRORS:
                        self.ambiguous_dirs = True
                elif self.indexed and re.fullmatch(r'retired-[0-9a-f]{64}\.json', child.name):
                    self.park(child)
            if not recover and self.ambiguous_dirs:
                raise SessionError('Untracked executor resources require administrator recovery')
        except ERRORS:
            raise SessionError('Executor journal requires administrator recovery') from None

    def park(self, path):
        if not self.recover:
            raise SessionError('Retirement evidence requires recovery')
        directory = self.base / 'retained'
        directory.mkdir(mode=0o700, exist_ok=True)
        private_directory(directory)
        target = directory / path.name
        if os.path.lexists(target):
            raise SessionError('Conflicting retirement evidence')
        path.rename(target)
        sync_directory(directory)
        sync_directory(self.base)

    def publish_index(self):
        if not self.recover:
            raise SessionError('Retirement index requires recovery')
        os.close(private_file(self.prepared, 2**63 - 1))
        self.prepared.rename(self.index)
        sync_directory(self.base)

    @contextmanager
    def database(self):
        fd = private_file(self.index, 2**63 - 1)
        try:
            parent = os.open(self.base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                if mount_id(fd) != mount_id(parent):
                    raise SessionError('Retirement catalog is on a different mount')
            finally:
                os.close(parent)
        finally:
            os.close(fd)
        mode = 'rw' if self.recover else 'ro'
        if self.deadline is not None:
            inventory_timeout(self.deadline)
        # A scoped inventory already holds the registry lock. A busy catalog
        # must fail closed instead of starting another independent wait.
        with closing(sqlite3.connect(self.index.as_uri() + '?mode=' + mode, uri=True,
                                     timeout=5 if self.deadline is None else 0)) as db:
            if self.deadline is not None:
                db.set_progress_handler(lambda: time.monotonic() >= self.deadline, 1000)
            db.execute('PRAGMA trusted_schema=OFF')
            with db:
                yield db

    @staticmethod
    def append(db, sid, record, previous):
        payload = encoded(record)
        digest = hashlib.sha256(previous.encode('ascii') + payload).hexdigest()
        uid, gid = record['identity'] or (None, None)
        db.execute('INSERT INTO receipts VALUES (?,?,?,?,?,?,?)', (
            sid, record['request']['generation'], uid, gid, payload, previous, digest))
        return digest

    def ensure_index(self):
        if self.indexed:
            return
        if not os.path.lexists(self.base):
            self.commit(self.hot, None)
        fd, name = tempfile.mkstemp(prefix='.history-', dir=self.base)
        os.close(fd)
        digest = EMPTY_HISTORY
        try:
            with closing(sqlite3.connect(name)) as db, db:
                db.execute('CREATE TABLE receipts (sid TEXT UNIQUE NOT NULL, gen TEXT UNIQUE NOT NULL, '
                           'uid INTEGER UNIQUE, gid INTEGER UNIQUE, body BLOB NOT NULL, '
                           'previous TEXT NOT NULL, digest TEXT NOT NULL)')
                for sid, record in self.records.items():
                    if sid not in self.hot:
                        digest = self.append(db, sid, record, digest)
            os.replace(name, self.prepared)
            sync_directory(self.base)
        finally:
            Path(name).unlink(missing_ok=True)
        self.indexed = True
        self.commit(self.hot, digest)
        self.publish_index()
        self.records = self.hot.copy()

    def check_checkpoint(self):
        with self.database() as db:
            row = db.execute('SELECT rowid,sid,body,previous,digest FROM receipts '
                             'ORDER BY rowid DESC LIMIT 1').fetchone()
            if row and hashlib.sha256(row[3].encode('ascii') + row[2]).hexdigest() != row[4]:
                raise SessionError('Corrupt retirement checkpoint')
            tip = row[4] if row else EMPTY_HISTORY
            if tip != self.archive:
                # A crash can leave exactly one prepared terminal receipt ahead
                # of the checkpoint. Only discard a byte-exact duplicate still hot.
                if (not self.recover or row is None or row[3] != self.archive or row[1] not in self.hot
                        or self.hot[row[1]]['state'] not in TERMINAL or encoded(self.hot[row[1]]) != row[2]
                        or hashlib.sha256(row[3].encode('ascii') + row[2]).hexdigest() != tip):
                    raise SessionError('Retirement checkpoint mismatch')
                prior = db.execute('SELECT digest FROM receipts WHERE rowid < ? ORDER BY rowid DESC LIMIT 1',
                                   (row[0],)).fetchone()
                if (prior[0] if prior else EMPTY_HISTORY) != self.archive:
                    raise SessionError('Missing prior retirement checkpoint')
                db.execute('DELETE FROM receipts WHERE rowid=?', (row[0],))
            if self.hot:
                marks = ','.join('?' for _ in self.hot)
                gens = [entry['request']['generation'] for entry in self.hot.values()]
                if db.execute(f'SELECT 1 FROM receipts WHERE sid IN ({marks}) OR gen IN ({marks}) LIMIT 1',
                              (*self.hot, *gens)).fetchone():
                    raise SessionError('Retired session replay in working journal')
            if db.execute('SELECT 1 FROM receipts WHERE uid >= ? AND uid < ? LIMIT 1',
                          (self.next_id, AGENT_END)).fetchone():
                raise SessionError('Agent allocation watermark regressed')

    def archived(self, key, value):
        if not self.indexed:
            return None
        query = {'sid': 'SELECT body,previous,digest FROM receipts WHERE sid=?',
                 'gen': 'SELECT body,previous,digest FROM receipts WHERE gen=?'}[key]
        with self.database() as db:
            row = db.execute(query, (value,)).fetchone()
        if row is None:
            return None
        body, previous, digest = row
        if hashlib.sha256(previous.encode('ascii') + body).hexdigest() != digest:
            raise SessionError('Invalid indexed retirement receipt')
        entry = json.loads(body)
        request = entry['request']
        validate_record(request['session_id'], entry)
        if entry['state'] not in TERMINAL or request['session_id' if key == 'sid' else 'generation'] != value:
            raise SessionError('Invalid retired session')
        return entry

    def record_for(self, sid):
        return self.records.get(sid) or self.archived('sid', sid)

    def generation(self, generation):
        for record in self.records.values():
            if record['request']['generation'] == generation:
                return record
        return self.archived('gen', generation)

    def allocate_number(self):
        self.ensure_index()
        number = self.next_id
        if number >= AGENT_END:
            raise SessionError('Dedicated agent identity range exhausted')
        self.next_id += 1
        self.commit(self.hot, self.archive)
        return number

    def commit(self, hot, archive):
        data = {'schema': 1, 'records': hot}
        if archive is not None:
            data.update(schema=2, archive=archive)
        if self.indexed:
            data.update(schema=3, next_id=self.next_id, archive=archive)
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
        if sid not in self.hot and self.record_for(sid) is not None:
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
        self.ensure_index()
        with self.database() as db:
            digest = self.append(db, sid, session.entry, self.archive)
        self.commit({k: v for k, v in self.hot.items() if k != sid}, digest)
        self.records = self.hot.copy()
        if os.path.lexists(session.record):
            self.park(session.record)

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
        self._verified_reap = None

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
        developer = self.request()['profile'] == 'developer'
        terminal = developer and os.path.lexists(self.record / 'terminal.sock')
        native_developer = False
        runtime = f'{RUNTIME_SECONDS}s'
        file_limit = str(EXECUTOR_FILE_BYTES)
        paperclip = paperclip_run(self)
        if paperclip is not None:
            from paperclip_native_exec import MODE as NATIVE_EXEC
            from paperclip_pc01 import CODEX_MODE, CODEX_SUBSCRIPTION, QWEN_MODE, worker_runtime_ms, worker_seconds

            if paperclip['mode'] in (NATIVE_EXEC, QWEN_MODE):
                runtime_ms = worker_runtime_ms(paperclip)
                runtime = f'{runtime_ms}ms' if runtime_ms else 'infinity'
                native_developer = developer and not paperclip.get('native_chat')
            else:
                runtime = f"{worker_seconds(paperclip['mode'])}s"
            if paperclip['mode'] == CODEX_MODE or native_developer or 'native_fresh' in paperclip:
                # The trusted launcher keeps the baseline soft limit. Only the
                # exact Developer checkout adopts the existing write bound.
                file_limit += ':' + str(DEVELOPER_FILE_BYTES)
            elif paperclip['mode'] == CODEX_SUBSCRIPTION:
                from paperclip_codex_fixture import APP_FILE_BYTES

                file_limit += ':' + str(APP_FILE_BYTES)
        developer_resources = terminal or native_developer
        if terminal:
            runtime = f'{DEVELOPER_RUNTIME_SECONDS}s'
            file_limit = str(DEVELOPER_FILE_BYTES)
        # Native Exec shares the existing Programmer resource envelope, not
        # the terminal's deadline or its dependency/network setup.
        limits = [f'--property=RuntimeMaxSec={runtime}', '--property=LimitFSIZE=' + file_limit]
        limits += (DEVELOPER_RESOURCE_PROPERTIES if developer_resources else
                   ('--property=MemoryMax=256M', '--property=CPUQuota=100%'))
        if terminal:
            project = identifier(self.request()['project_id'])
            services = ' '.join(['devstackd.service',
                                 *(f'devstack-pilot-{project}-{kind}.service' for kind in ('php', 'http'))])
            limits += ['--property=BindsTo=' + services, '--property=After=' + services]
        properties = [p for p in EXECUTOR_PROPERTIES
                      if not developer_resources or not p.startswith('--property=TasksMax=')]
        if paperclip is not None:
            if paperclip['mode'] == CODEX_MODE:
                # The synthetic provider stays on the session's private loopback.
                properties.append('--property=PrivateNetwork=yes')
            if 'native_owner_unit' in paperclip:
                from paperclip_native_lifetime import verify_lifetime_owner

                owner = paperclip['native_owner_unit']
                verify_lifetime_owner(owner, paperclip['native_owner_invocation'])
                limits += ['--property=BindsTo=' + owner, '--property=After=' + owner]
        return run([SYSTEMD_RUN, '--quiet', '--collect', '--service-type=exec',
                    '--unit=' + self.unit, '--description=' + self.description,
                    '--slice=system.slice', *properties,
                    *limits, '--property=TimeoutStartSec=10s', '--property=Restart=no',
                    '--property=RuntimeDirectory=' + self.runtime_directory,
                    '--property=RuntimeDirectoryMode=0711',
                    '--property=StandardOutput=file:' + str(self.output),
                    *self.launch_command()], timeout=12)

    def observe(self, *, timeout=5):
        result = run([SYSTEMCTL, 'show', '--no-pager', '--all',
                      '--property=Id,LoadState,ActiveState,Transient,User,Description,'
                      'ExecStart,ExecStartPre,ExecStartPost,FragmentPath,DropInPaths,'
                      'ControlGroup,InvocationID,RuntimeDirectory,KillMode,Restart,'
                      'PrivateMounts,NoNewPrivileges',
                      '--', self.unit], timeout=timeout)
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


def process_credentials():
    uids, gids = set(), set()
    for process in Path('/proc').iterdir():
        if not process.name.isdecimal():
            continue
        try:
            for task in (process / 'task').iterdir():
                try:
                    with (task / 'status').open() as stream:
                        for line in stream:
                            key, _, values = line.partition(':')
                            if key == 'Uid':
                                uids.update(map(int, values.split()))
                            elif key in ('Gid', 'Groups'):
                                gids.update(map(int, values.split()))
                except (FileNotFoundError, ProcessLookupError):
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
    return uids, gids


def credentials_in_use(uid, gid):
    uids, gids = process_credentials()
    return uid in uids or gid in gids


def audit_reservations(journal, *, idle=False, agent=False):
    # The hot set is bounded. Historical numeric reservations are represented
    # by one never-decreasing cursor; only legacy named rows need enumeration.
    named = {}
    for sid, entry in journal.records.items():
        if entry['identity'] is None:
            if entry['state'] == 'recovery_required':
                raise SessionError('Unconfirmed executor allocation requires recovery')
            continue
        uid, gid = entry['identity']
        record = read_record(DurableSession(journal.base, sid, entry).record, 's')
        if (record['state'] != 'ready' or (record['uid'], record['gid']) != (uid, gid)):
            raise SessionError('Executor credentials changed')
        if record.get('allocation') == 'numeric':
            if uid >= journal.next_id:
                raise SessionError('Agent allocation watermark regressed')
        else:
            named[account_name('s', sid)] = (sid, uid, gid)
    if journal.indexed:
        with journal.database() as db:
            for sid, uid, gid in db.execute('SELECT sid,uid,gid FROM receipts WHERE uid < ? '
                                            'UNION ALL SELECT sid,uid,gid FROM receipts WHERE uid >= ?',
                                            (AGENT_FIRST, AGENT_END)):
                named[account_name('s', sid)] = (sid, uid, gid)
    users, groups = pwd.getpwall(), grp.getgrall()
    dedicated = agent or journal.indexed
    if dedicated:
        check_agent_range(users, groups)
    uids = {uid: name for name, (_, uid, _) in named.items()}
    gids = {gid: name for name, (_, _, gid) in named.items()}
    if named:
        seen_users, seen_groups, locked = set(), set(), set()
        for u in users:
            name = u.pw_name
            if name in named:
                sid, uid, gid = named[name]
                if ((u.pw_uid, u.pw_gid, u.pw_dir, u.pw_shell, u.pw_gecos)
                        != (uid, gid, HOME, SHELL, comment(sid, 's')) or name in seen_users):
                    raise SessionError('Retained account changed')
                seen_users.add(name)
            if uids.get(u.pw_uid, name) != name or gids.get(u.pw_gid, name) != name:
                raise SessionError('Retained account alias')
        for g in groups:
            name = g.gr_name
            if name in named:
                if g.gr_gid != named[name][2] or g.gr_mem or name in seen_groups:
                    raise SessionError('Retained group changed')
                seen_groups.add(name)
            if gids.get(g.gr_gid, name) != name or any(member in named for member in g.gr_mem):
                raise SessionError('Retained group alias')
        # Session accounts are local, created by useradd. Keep only names and
        # lock status; no password field leaves this process.
        with Path('/etc/shadow').open() as stream:
            for line in stream:
                name, _, rest = line.partition(':')
                if name in named and rest.startswith(('!', '*')):
                    locked.add(name)
        if seen_users != named.keys() or seen_groups != named.keys() or locked != named.keys():
            raise SessionError('Retained executor account missing or unlocked')
    if idle:
        live_uids, live_gids = process_credentials()
        if (live_uids.intersection(uids) or live_gids.intersection(gids)
                or dedicated and any(AGENT_FIRST <= n < AGENT_END for n in live_uids | live_gids)):
            raise SessionError('Executor update refused: retired credentials remain in use')


def confirm_cleanup(session, *, deadline=None):
    state, _ = session.observe() if deadline is None else session.observe(timeout=inventory_timeout(deadline))
    if state not in STOPPED:
        raise CleanupPending('unit-still-active')
    if os.path.lexists(RUNTIME / session.runtime_directory):
        raise CleanupPending('runtime-still-present')
    group = CGROUP / session.cgroup.lstrip('/')
    browser = group.parent / (BROWSER_PREFIX + session.session_id + '.service')
    # The socket and durable directory can disappear before the kernel has
    # drained the companion. Only the validated session ID identifies it.
    for group in (group, browser):
        try:
            events = (group / 'cgroup.events').read_text().splitlines()
        except FileNotFoundError:
            continue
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
    # On natural terminal exit, the dependency stop of its browser may still
    # be running (TimeoutStopSec=3s). Require actual cgroup collection.
    terminal = session.request()['profile'] == 'developer'
    deadline = time.monotonic() + (6 if terminal else 2)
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


def permit_path(project, agent):
    if project is None:
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT
        if agent != PAPERCLIP_AGENT:
            raise SessionError('Invalid conversation owner')
        return PERMITS / 'native-chat.permit'
    identifier(project)
    if not isinstance(agent, str) or not AGENT.fullmatch(agent):
        raise SessionError('Invalid logical agent ID')
    return PERMITS / (project + '.' + agent + '.permit')


def boot_receipts():
    try:
        PERMITS.lstat()
    except FileNotFoundError:
        return []
    private_directory(PERMITS)
    return [path for path in PERMITS.iterdir() if path.name != 'lock']


def read_permit(path):
    try:
        private_directory(PERMITS)
        os.close(private_file(path, MAX_JOURNAL))
    except FileNotFoundError:
        return None
    entry = read_control_json(path)
    request = entry.get('request')
    if not isinstance(request, dict):
        raise SessionError('Invalid boot-local agent permission')
    validate_record(request.get('session_id'), entry)
    expected = permit_path(request['project_id'], request['agent_id'])
    # A second withdrawal for an occupied filename retains its own evidence.
    separate = re.fullmatch(request['session_id'] + r'\.[a-zA-Z0-9_-]{1,64}\.withdrawn', path.name)
    if (request['profile'] not in AGENT_PROFILES or entry['state'] not in ('authorized', 'starting')
            or not (path in (expected, expected.with_suffix('.withdrawn')) or path.parent == PERMITS and separate)):
        raise SessionError('Invalid boot-local agent permission')
    return entry


def publish_permit(entry):
    PERMITS.mkdir(mode=0o700, exist_ok=True)
    private_directory(PERMITS)
    req = entry['request']
    path = permit_path(req['project_id'], req['agent_id'])
    if read_permit(path.with_suffix('.withdrawn')) is not None:
        raise SessionError('Prior permission withdrawal requires recovery')
    other = read_permit(path)
    if other is not None and (other['nonce'], other['request']) != (entry['nonce'], req):
        raise SessionError('Conflicting boot-local agent permission')
    replace_private(path, encoded(entry))


def permitted(session):
    req = session.request()
    permit = read_permit(permit_path(req['project_id'], req['agent_id']))
    return permit is not None and all(permit.get(k) == session.entry.get(k)
                                      for k in ('request', 'nonce', 'identity', 'binding', 'paperclip_binding'))


def invalidate_activation(req):
    from paperclip_pc01 import AGENT as PAPERCLIP_AGENT
    if req['project_id'] and req['agent_id'] == PAPERCLIP_AGENT:
        from paperclip_project_cap import forget_activation
        forget_activation(req['project_id'], session=req['session_id'])


def withdraw(path, entry, *, revoked=False, emergency=False):
    original = read_permit(path)
    if original is not None and (original['nonce'], original['request']) == (entry['nonce'], entry['request']):
        sid = entry['request']['session_id']
        # A cold boot loses /run, including any withdrawal marker. Retire
        # only this generation's evidence first. Storage failure must never
        # prevent the physical fence and the caller's independent drain.
        failure = None
        if revoked or emergency:
            try:
                invalidate_activation(entry['request'])
            except ERRORS as exc:
                failure = exc
        prefix = sid + (REVOKED_RECEIPT_TAG if revoked else '.')
        # Preserve explicit PC-01 revocation in the same atomic rename that
        # fences access. A controller restart can recover it before any
        # durable stopping checkpoint was written.
        target = path.with_name(prefix + '0.withdrawn') if revoked else path.with_suffix('.withdrawn')
        if os.path.lexists(target):
            # Never overwrite an older or unrecognized receipt. Reserve a
            # distinct protected destination before moving the positive permit.
            fd, name = tempfile.mkstemp(prefix=prefix, suffix='.withdrawn', dir=PERMITS)
            os.close(fd)
            target = Path(name)
        os.replace(path, target)
        sync_directory(PERMITS)
        if failure is not None:
            raise SessionError('Paperclip restart evidence withdrawal unconfirmed') from failure
        return target


def drain_known(session):
    if session.observe()[0] not in STOPPED:
        run([SYSTEMCTL, 'stop', '--', session.unit], timeout=8)


def drain_and_confirm(session):
    drain_known(session)
    wait_for_cleanup(session, session.entry['identity'])


def wait_response_reader(path):
    # A pending inference reader pins this exact permit only while it owns
    # the model socket. Renaming the inode wakes its withdrawal watcher.
    # Wait for the reader to close before acknowledging cleanup.
    fd = private_file(path, MAX_JOURNAL)
    try:
        deadline = time.monotonic() + 3
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SessionError('Model response cleanup unconfirmed')
                time.sleep(.025)
    finally:
        os.close(fd)


def retained_reader_receipt(permit, entry):
    sid = entry['request']['session_id']
    matches = []
    alternates = (p for p in boot_receipts() if p.name.startswith(sid + '.') and p.suffix == '.withdrawn')
    for path in (permit, permit.with_suffix('.withdrawn'), *alternates):
        prior = read_permit(path)
        if prior is None or prior['request']['session_id'] != sid:
            continue
        if any(prior[key] != entry[key] for key in ('request', 'nonce', 'identity', 'binding')):
            raise SessionError('Inconsistent retained withdrawal receipt')
        matches.append(path)
    if len(matches) > 1:
        raise SessionError('Ambiguous retained withdrawal receipt')
    return matches[0] if matches else None


def drain_boot_receipts(*, project=None, agent=None, sid=None, journal=None):
    """Caller holds the registry or boot lock. Only validated receipts identify a worker."""
    failures = []
    for path in boot_receipts():
        try:
            entry = read_permit(path)
            if entry is None:
                continue
            req = entry['request']
            if ((project is not None and project != req['project_id'])
                    or (agent is not None and agent != req['agent_id'])
                    or (sid is not None and sid != req['session_id'])):
                continue
            session = DurableSession(SESSION_STATE, req['session_id'], entry)
            try:
                if path.suffix == '.permit':
                    path = withdraw(path, entry, emergency=journal is None) or path.with_suffix('.withdrawn')
            finally:
                # Even if the boot filesystem rejects the rename or fsync, a
                # readable receipt can still identify a worker to stop.
                drain_and_confirm(session)
            if path is not None:
                wait_response_reader(path)
            if journal is None and path.suffix == '.withdrawn':
                # Retry an earlier failure even if /run was already fenced.
                invalidate_activation(req)
            if journal is not None:
                durable = journal.record_for(session.session_id)
                if (durable is None or durable['state'] not in TERMINAL or durable['request'] != req
                        or durable['nonce'] != entry['nonce'] or durable['identity'] != entry['identity']):
                    raise SessionError('Permission withdrawal lacks a matching terminal receipt')
                forget_withdrawal(entry, path)
        except ERRORS as exc:
            failures.append(exc)
    if failures:
        raise SessionError('Boot-local permission cleanup requires administrator recovery') from failures[0]


@contextmanager
def recover_on_storage_error(*, skip_busy=False, **scope):
    """Enclose only lock acquisition and durable lookup, before making a policy decision."""
    try:
        yield
    except ERRORS as exc:
        if skip_busy and isinstance(exc, BlockingIOError):
            raise
        try:
            PERMITS.lstat()
        except FileNotFoundError:
            pass
        else:
            with permit_lock():
                drain_boot_receipts(**scope)
        raise


def forget_withdrawal(entry, path=None):
    req = entry['request']
    if path is None:
        path = permit_path(req['project_id'], req['agent_id']).with_suffix('.withdrawn')
    prior = read_permit(path)
    if prior is not None and (prior['nonce'], prior['request']) == (entry['nonce'], req):
        path.unlink()
        sync_directory(PERMITS)


def remove_channel(session):
    for name in ('terminal.sock', 'paperclip-lease.sock'):
        endpoint = session.record / name
        if os.path.lexists(endpoint):
            private_directory(session.record)
            info = endpoint.lstat()
            if info.st_uid or not stat.S_ISSOCK(info.st_mode):
                raise SessionError('Unexpected executor endpoint')
            endpoint.unlink()
            sync_directory(session.record)


def clear_reaped_markers(session, marker, receipt):
    # Only the terminal journal and a durable controller receipt authorize
    # marker cleanup. The replacement owner may already have retired the task.
    if (session.entry['state'] not in TERMINAL or session.entry['identity'] is None
            or session.entry.get('paperclip_binding') != marker['paperclip_binding']
            or receipt['settlement'] != 'confirmed' or receipt['run_id'] != marker['run_id']
            or receipt['outcome'] not in ('stopped', 'revoked')
            or any(receipt[k] != v for k, v in result(session.entry).items())
            or paperclip_run(session) != marker):
        raise SessionError('Native terminal settlement does not match the retained marker')
    # Keep the run-keyed marker until its companion is durably gone.
    state = session.record / NATIVE_HOST_STATE
    try:
        state.lstat()
    except FileNotFoundError:
        pass
    else:
        if native_host_state(session.record, marker) != 'owner-lost':
            raise SessionError('Unexpected retained native host state')
        state.unlink()
    sync_directory(session.record)
    (session.record / 'paperclip-pc01.json').unlink()
    sync_directory(session.record)
    return receipt


def finish_confirmed_native_stop(session, marker):
    from paperclip_pc01 import read_settlement

    if session.entry['state'] in TERMINAL and 'native_task_id' in marker:
        receipt = read_settlement(marker['run_id'], session.session_id)
        if receipt is not None and native_host_state(session.record, marker) in ('owner-lost', 'ready'):
            return clear_reaped_markers(session, marker, receipt)
    return None


def publish_paperclip_settlement(session, pilot):
    from paperclip_pc01 import record_settlement

    if not fence_native_host(session, pilot):
        raise SessionError('Native Runner host drain is unconfirmed')
    # Re-sync an observed checkpoint in case the last rename completed but
    # its directory sync failed. The marker fences reuse until publication.
    sync_directory(session.base)
    receipt = record_settlement(pilot['run_id'], result(session.entry))
    if 'native_task_id' in pilot and session._verified_reap is not None:
        return clear_reaped_markers(session, pilot, receipt)
    marker = session.record / 'paperclip-pc01.json'
    marker.unlink()
    if pilot.get('native_host_fence') is True:
        (session.record / NATIVE_HOST_STATE).unlink(missing_ok=True)
    sync_directory(session.record)
    return receipt


NATIVE_HOST_STATE = 'paperclip-native-host.json'


def native_lease_path(marker):
    from paperclip_pc01 import uuid

    return RUNTIME / 'devstack-pc-leases' / uuid(marker['run_id'])


def native_lease_socket(marker):
    path = native_lease_path(marker)
    try:
        private_directory(path.parent)
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISSOCK(info.st_mode):
        raise SessionError('Unexpected native Exec Server lease')
    return path


def native_host_state(record, marker):
    if marker.get('native_host_fence') is not True:
        raise SessionError('Native Runner host drain evidence is unavailable')
    try:
        with os.fdopen(private_file(record / NATIVE_HOST_STATE, 1024), 'rb') as stream:
            state = json.load(stream)
    except FileNotFoundError:
        # For a fenced invocation only, absence means no host launch was claimed.
        return 'ready'
    if (not isinstance(state, dict) or set(state) != {'run_id', 'state'}
            or state['state'] not in ('launching', 'authenticated', 'stopping', 'drained', 'owner-lost')):
        raise SessionError('Native Runner host state is invalid')
    if state['run_id'] != marker['run_id']:
        from paperclip_pc01 import read_settlement
        sid = record.name.removeprefix('session-')
        if state['state'] == 'drained' and read_settlement(state['run_id'], sid) is not None:
            return 'ready'
        raise SessionError('Native Runner host state belongs to another run')
    return state['state']


def save_native_host_state(record, marker, state):
    replace_private(record / NATIVE_HOST_STATE, encoded({'run_id': marker['run_id'], 'state': state}))


def record_native_host_drain(record, marker):
    if read_paperclip_marker(record) != marker:
        raise SessionError('Native Runner invocation changed')
    state = native_host_state(record, marker)
    if state == 'drained':
        return
    if state not in ('launching', 'authenticated', 'stopping'):
        raise SessionError('Unexpected native Runner drain')
    save_native_host_state(record, marker, 'drained')


def fence_native_host(session, marker):
    if marker is None:
        return True
    from paperclip_native_exec import MODE

    from paperclip_pc01 import QWEN_MODE
    if marker.get('mode') == QWEN_MODE:
        from paperclip_qwen import fence
        return fence(session, marker)
    if marker.get('mode') != MODE:
        return True
    # The exact worker lease lives on /run. Withdraw it before updating the
    # durable host state so a failed journal write cannot authorize a start
    # or release of an already connected stream. The grant is independent.
    lease_error = None
    try:
        lease = native_lease_socket(marker)
        if lease is not None:
            lease.unlink()
    except ERRORS as exc:
        lease_error = exc
    state = native_host_state(session.record, marker)
    if state == 'ready':
        save_native_host_state(session.record, marker, 'drained')
    elif state in ('launching', 'authenticated'):
        save_native_host_state(session.record, marker, 'stopping')
    if lease_error is not None:
        raise lease_error
    if state == 'drained':
        sync_directory(session.record)
    if state == 'owner-lost':
        return session._verified_reap == (marker, session.request())
    return state in ('ready', 'drained')


def read_paperclip_marker(record):
    marker = record / 'paperclip-pc01.json'
    try:
        fd = private_file(marker, 1024)
    except FileNotFoundError:
        return None
    from paperclip_pc01 import CODEX_MODES, CODEX_SUBSCRIPTION, SERVICE_WORKLOADS, SCOPE, QWEN_MODE, uuid
    from paperclip_native_exec import MODE as NATIVE_EXEC

    with os.fdopen(fd, 'rb') as stream:
        invocation = json.load(stream)
    owner_fields = {'native_owner_unit', 'native_owner_invocation'}
    task_fields = {'native_task_id', 'native_lease_id'}
    if (not isinstance(invocation, dict)
            or set(invocation) - {'cap_revision', 'paperclip_binding', 'account_sha256',
                                  'business_prolite_workspace_id', 'native_host_fence', 'native_chat', 'native_agent_id', 'native_fresh'} - owner_fields - task_fields
               != {'run_id', 'mode', 'deadline'}
            or invocation['mode'] not in ('probe', 'late-write', *CODEX_MODES, *SERVICE_WORKLOADS, QWEN_MODE, NATIVE_EXEC)):
        raise SessionError('Invalid Paperclip invocation')
    deadline = invocation['deadline']
    owner_fields_present = owner_fields & invocation.keys()
    process_chat = invocation['mode'] == QWEN_MODE and invocation.get('native_chat') is True
    if invocation['mode'] == QWEN_MODE:
        expected = {'run_id', 'mode', 'deadline', 'paperclip_binding', 'cap_revision'}
        if process_chat:
            expected.update(('native_chat', 'native_agent_id'))
        if set(invocation) != expected or deadline is None:
            raise SessionError('Invalid Qwen invocation')
    if 'native_fresh' in invocation:
        fresh = invocation['native_fresh']
        if (invocation['mode'] != NATIVE_EXEC or 'native_chat' in invocation or 'native_agent_id' not in invocation
                or type(fresh) is not list or len(fresh) != 2 or not isinstance(fresh[1], str)
                or not SCOPE.fullmatch(fresh[1])):
            raise SessionError('Invalid native Retry marker')
        uuid(fresh[0])
    if 'native_chat' in invocation or 'native_agent_id' in invocation:
        if not process_chat and (not task_fields.issubset(invocation) or invocation.get('native_chat', True) is not True):
            raise SessionError('Invalid native conversation binding')
        uuid(invocation.get('native_agent_id'))
    if task_fields & invocation.keys():
        if not task_fields.issubset(invocation) or owner_fields_present != owner_fields:
            raise SessionError('Incomplete native task binding')
        for field in task_fields:
            uuid(invocation[field])
    if owner_fields_present or deadline is None:
        from paperclip_native_lifetime import owner_invocation_id, owner_unit_name
        if (owner_fields_present != owner_fields or invocation['mode'] != NATIVE_EXEC
                or invocation.get('native_host_fence') is not True
                or not owner_unit_name(invocation['native_owner_unit'])
                or not owner_invocation_id(invocation['native_owner_invocation'])):
            raise SessionError('Invalid native lifetime owner')
    if deadline is not None and (type(deadline) is not int or deadline <= 0):
        raise SessionError('Invalid Paperclip invocation deadline')
    if 'native_host_fence' in invocation and (invocation['mode'] != NATIVE_EXEC
                                             or invocation['native_host_fence'] is not True):
        raise SessionError('Invalid native host fence')
    account = invocation.get('account_sha256')
    if invocation['mode'] == CODEX_SUBSCRIPTION:
        if not isinstance(account, str) or not SCOPE.fullmatch(account):
            raise SessionError('Invalid subscription account binding')
        if 'business_prolite_workspace_id' in invocation:
            uuid(invocation['business_prolite_workspace_id'])
    elif 'account_sha256' in invocation or 'business_prolite_workspace_id' in invocation:
        raise SessionError('Unexpected subscription account binding')
    uuid(invocation['run_id'])
    if 'cap_revision' in invocation:
        identifier(invocation['cap_revision'])
    if 'paperclip_binding' in invocation:
        binding = invocation['paperclip_binding']
        if 'cap_revision' not in invocation or not isinstance(binding, str) or not SCOPE.fullmatch(binding):
            raise SessionError('Invalid Paperclip invocation binding')
    if invocation['mode'] in (*SERVICE_WORKLOADS, *CODEX_MODES, QWEN_MODE, NATIVE_EXEC) and 'paperclip_binding' not in invocation:
        raise SessionError('Service workload requires a bound Paperclip revision')
    return invocation


def paperclip_run(session):
    invocation = read_paperclip_marker(session.record)
    if invocation is not None:
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT

        request = session.request()
        if (request['agent_id'] != PAPERCLIP_AGENT or request['profile'] not in AGENT_PROFILES
                or (request['project_id'] is None) != bool(invocation.get('native_chat'))):
            raise SessionError('Invalid Paperclip invocation')
    return invocation


def verify_reaped_stop(session, marker):
    """Only for exact Stop under the registry lock, after the lost-owner fence."""
    from paperclip_native_owner import controller_runtime, load_settings
    from paperclip_native_postdrain import verify_controller_reap
    from paperclip_pc01 import check_settlement_request, ledger_path, load_policy, settlement_entry
    from paperclip_project_cap import project_binding

    entry, request = session.entry, session.request()
    policy = load_policy()
    permit = permit_path(request['project_id'], request['agent_id'])
    if (entry['state'] not in TERMINAL | {'recovery_required', 'stopping'}
            or entry['identity'] is None or marker['paperclip_binding'] != entry.get('paperclip_binding')
            or project_binding(request['project_id'], policy) != marker['paperclip_binding']
            or native_lease_socket(marker) is not None or read_permit(permit) is not None
            or session.observe()[0] not in STOPPED):
        raise SessionError('Native interrupted session is not fenced')
    # A partially published settlement may be retried only for this same
    # interrupted run. Never create a claim or restore an authorized grant.
    intent = settlement_entry(marker['run_id'], session.session_id)
    if intent is None:
        # settlement_entry also returns None for a missing claim.
        path = ledger_path(marker['run_id'])
        private_directory(path.parent)
        with os.fdopen(private_file(path, 4096), 'rb') as claim:
            if os.fstat(claim.fileno()).st_size:
                raise SessionError('Native interrupted run claim changed')
    else:
        check_settlement_request(intent, request)
        if (intent['state'] not in TERMINAL or intent['outcome'] not in ('stopped', 'revoked')
                or intent['settlement'] == 'confirmed' and any(intent[k] != v for k, v in result(entry).items())):
            raise SessionError('Unexpected native settlement intent')
    if entry['state'] in TERMINAL:
        if intent is None:
            raise SessionError('Missing terminal native settlement intent')
    else:
        if not entry['binding'] or entry['binding']['boot'] != current_boot_id():
            raise SessionError('Native interrupted session boot changed')
        withdrawn = retained_reader_receipt(permit, entry)
        if withdrawn is None:
            raise SessionError('Native interrupted session withdrawal is unconfirmed')
        wait_response_reader(withdrawn)
    owner_runtime, settings = controller_runtime(load_settings(), marker['native_task_id'])
    verify_controller_reap(owner_runtime, settings, marker, request, policy)
    wait_for_cleanup(session, session.identity())
    # This object exists for one registry-locked Stop only. Leave owner-lost
    # on disk until the ordinary controller publishes the exact receipt.
    session._verified_reap = (marker.copy(), request.copy())


def stop_paperclip_run(sid, run_id, output_fd=None, *, expected_marker=None, outcome='stopped', proof=None,
                      native_host_reaped=False):
    from paperclip_pc01 import read_settlement, uuid

    identifier(sid)
    uuid(run_id)
    # The session ID is reused by successive runs. Before the run is
    # positively matched, neither a failed lock nor an unreadable journal
    # authorizes the grant-wide storage recovery used by administrative stop.
    with ExitStack() as locks:
        try:
            locks.enter_context(registry_lock())
            require_current_installation()
            record = SESSION_STATE / ('session-' + sid)
            try:
                private_directory(record)
                marker = read_paperclip_marker(record)
            except FileNotFoundError:
                marker = None
            if (marker is None or marker['run_id'] != run_id
                    or expected_marker is not None and marker != expected_marker):
                raise SessionError('Paperclip invocation is no longer active')
            journal = Journal(SESSION_STATE)
            session = lookup(journal, sid)
            if paperclip_run(session) != marker:
                raise SessionError('Paperclip invocation changed before exact stop')
        except ERRORS:
            historical = read_settlement(run_id, sid)
            if historical is None:
                raise
            return historical
        if native_host_reaped:
            if expected_marker is None:
                raise SessionError('Native Runner drain requires the exact invocation')
            record_native_host_drain(record, expected_marker)
        elif expected_marker is None and 'native_task_id' in marker:
            confirmed = finish_confirmed_native_stop(session, marker)
            if confirmed is not None:
                return confirmed
            if native_host_state(record, marker) == 'owner-lost':
                verify_reaped_stop(session, marker)
        return settle_paperclip(journal, session, run_id, output_fd, outcome=outcome, proof=proof)


@contextmanager
def native_registry_lock(deadline, *, check=None, check_wait=None, owner_lock=None, update=False,
                         wait_seconds=None):
    """Wait only to enter the registry, with no locks held between attempts."""
    from paperclip_pc01 import REGISTRY_WAIT_SECONDS, admission_time_left

    wait_until = time.monotonic() + (REGISTRY_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    retrying = False
    while True:
        admission_time_left(deadline)
        if check is not None:
            check()
        if retrying:
            if check_wait is not None:
                check_wait()
            if time.monotonic() >= wait_until:
                raise BlockingIOError('Native Runner project registry is busy')
        with ExitStack() as locks:
            if owner_lock is None or owner_lock.acquire(blocking=False):
                if owner_lock is not None:
                    locks.callback(owner_lock.release)
                if update:
                    locks.enter_context(update_read_lock())
                try:
                    locks.enter_context(registry_lock(blocking=False))
                except BlockingIOError:
                    pass
                else:
                    admission_time_left(deadline)
                    if check is not None:
                        check()
                    if retrying and check_wait is not None:
                        check_wait()
                    yield retrying
                    return
        retrying = True
        remaining = min(admission_time_left(deadline), wait_until - time.monotonic())
        if remaining > 0:
            time.sleep(min(remaining, 0.025))


class PendingNativeStart:
    """Private reservation owned by the trusted provider's local lifecycle.

    The installed transport must route exact pending Stop to this same live
    owner and fence owner loss. The ledger survives it, so a restart cannot
    reconstruct start authority. No existing Process or CLI route uses this.
    """

    def __init__(self, assignment, core_generation, *, deadline, lease_deadline_ns, runtime_limit_ms=None,
                 prepared_grant=None, check_start=None, check_wait=None,
                 lifetime_owner=None):
        from paperclip_maintenance import require_open
        from paperclip_pc01 import NativeTaskAssignment, RUN_ADMISSION_SECONDS, admission_time_left, claim_run, uuid

        if (type(assignment) is not NativeTaskAssignment or type(deadline) not in (int, float)
                or not math.isfinite(deadline)
                or (lease_deadline_ns is not None and (type(lease_deadline_ns) is not int or lease_deadline_ns <= 0))
                or (lease_deadline_ns is None and lifetime_owner is None)
                or (runtime_limit_ms is not None
                    and (type(runtime_limit_ms) is not int or runtime_limit_ms <= 0))):
            raise SessionError('Invalid native Runner reservation')
        if lifetime_owner is not None:
            from paperclip_native_lifetime import verify_lifetime_owner
            if (not isinstance(lifetime_owner, tuple) or len(lifetime_owner) != 2):
                raise SessionError('Invalid native lifetime owner')
            verify_lifetime_owner(*lifetime_owner)
        self._lifetime_owner = lifetime_owner
        self._lease_deadline_ns = lease_deadline_ns
        self._runtime_limit_ms = runtime_limit_ms
        self._require_lease()
        self._assignment = assignment
        self._core_generation = uuid(core_generation)
        self._deadline = min(deadline, time.monotonic() + RUN_ADMISSION_SECONDS)
        self._owner = os.getpid()
        self._lock = threading.Lock()
        self._requested = self._stopped = self._handed_off = False
        self._native_stream = None
        self._native_app = None
        self._native_marker = None
        self._native_session = None
        self._runner_launched = False
        self._native_app_claim = None
        self._native_app_sent = False
        self._native_host_reaped = False
        with native_registry_lock(self._deadline, check=check_start, check_wait=check_wait, update=True) as waited:
            require_current_installation()
            self._admission_revision = require_open()
            _, session, self._cap_revision = self._current_grant()
            if prepared_grant is not None and prepared_grant != self.grant_identity(session, self._cap_revision):
                raise SessionError('Prepared native Runner project session changed before reservation')
            self._ending = result(session.entry)
            self._grant_binding = (session.entry['nonce'], session.entry['binding'])
            if check_start is not None:
                check_start()
            if waited and check_wait is not None:
                check_wait()
            admission_time_left(self._deadline)
            self._require_lease()
            claim_run(assignment.run_id, deadline=self._deadline)

    def _require_owner(self):
        if self._owner != os.getpid():
            raise SessionError('Native Runner reservation owner changed')

    def _require_lease(self):
        if self._lease_deadline_ns is not None and time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= self._lease_deadline_ns:
            raise SessionError('Native Runner execution lease expired')

    def _require_pending(self):
        if self._stopped:
            raise SessionError('Native Runner start is no longer pending')
        self._require_lease()

    def _current_grant(self, *, expected_revision=None):
        return self.project_grant(self._assignment, expected_revision=expected_revision)

    @staticmethod
    def grant_identity(session, revision):
        return (session.session_id, session.request()['generation'], session.entry['nonce'], revision)

    @staticmethod
    def project_grant(task, *, expected_revision=None, preparing=False):
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT, load_policy, native_enrolled, project_company
        from paperclip_project_cap import allows, native_services, project_binding, read

        policy = load_policy()
        project = policy['projects'].get(task.project_id)
        chat = task.project_id is None and 'native_environment_id' in policy
        if ((not chat and (project is None or project_company(policy, task.project_id) != task.company_id))
                or 'codex_subscription' in policy or not native_enrolled(policy, {
                'companyId': task.company_id, 'environmentId': task.environment_id, 'agentId': task.agent_id})):
            raise SessionError('Native Runner task is outside the approved mapping')
        approval = project_binding(project, policy)
        cap = read(project)
        # Preparation reads the organization's grant. Paperclip handles its own
        # planning mode. Reservation and launch recheck the identical profile.
        profile = task.profile
        if preparing and ('native_environment_id' in policy or cap['profile'] == 'read-only'):
            profile = cap['profile']
        if cap['profile'] != profile or not allows(cap, profile, binding=approval, revision=expected_revision):
            raise SessionError('Native Runner project cap does not allow the requested access')
        permit = read_permit(permit_path(project, PAPERCLIP_AGENT))
        create_chat = chat and preparing and permit is None
        journal = Journal(SESSION_STATE, recover=create_chat)
        if create_chat:
            # Allocate the normal isolated numeric identity once, under the
            # registry lock. This permit can only start an empty workspace.
            from paperclip_maintenance import require_open
            require_open()
            with permit_lock():
                if any(e['request']['project_id'] is None and e['state'] not in TERMINAL
                       for e in journal.records.values()):
                    raise SessionError('Native conversation requires recovery')
                issue(journal, None, secrets.token_hex(16), PAPERCLIP_AGENT, 'read-only', paperclip_binding=approval)
                permit = read_permit(permit_path(None, PAPERCLIP_AGENT))
        if permit is None:
            raise SessionError('Native Runner project grant is unavailable')
        session = lookup(journal, permit['request']['session_id'])
        if (session.entry['state'] != 'authorized' or session.request()['profile'] != profile
                or session.request()['project_id'] != project or session.request()['agent_id'] != PAPERCLIP_AGENT
                or session.entry.get('paperclip_binding') != approval or not permitted(session)
                or session.entry['binding'].get('services', [] if profile == 'read-only' else None) != native_services(cap)
                or paperclip_run(session) is not None
                or session.observe()[0] != 'absent'
                or os.path.lexists(RUNTIME / session.runtime_directory)):
            raise SessionError('Native Runner project grant is unavailable')
        return journal, session, cap['revision']

    @contextmanager
    def admit(self, authorize_start, *, mark_handoff=True):
        """Use the active SDK invocation, then hold the lock through local enqueue.

        authorize_start must call the authenticated Core SDK for this reservation's
        generation and honor the supplied monotonic deadline. The caller may use
        the yielded grant only for the existing protected executor launch.
        """
        from paperclip_maintenance import require_open
        from paperclip_pc01 import admission_time_left, ledger_path

        self._require_owner()
        with self._lock:
            if self._requested:
                raise SessionError('Native Runner start is no longer pending')
            self._require_pending()
            admission_time_left(self._deadline)
            self._requested = True
        if authorize_start(self._core_generation, deadline=self._deadline) is not True:
            raise SessionError('Core refused the native Runner start')
        with native_registry_lock(self._deadline, check=self._require_pending,
                                  owner_lock=self._lock, update=True):
            require_current_installation()
            require_open(self._admission_revision)
            journal, session, _ = self._current_grant(expected_revision=self._cap_revision)
            if (result(session.entry) != self._ending
                    or (session.entry['nonce'], session.entry['binding']) != self._grant_binding):
                raise SessionError('Native Runner project session changed before start')
            if installed_core().managed_services.action_pending():
                raise SessionError('A managed service operation is pending')
            verified_binding(session, expected_binding=session.entry['binding'])
            if writer_conflict(journal, session, session.entry['binding'], True) is not None:
                raise SessionError('A developer worker already occupies the project checkout')
            path = ledger_path(self._assignment.run_id)
            private_directory(path.parent)
            fd = private_file(path, 4096)
            try:
                if os.fstat(fd).st_size:
                    raise SessionError('Native Runner reservation was already settled')
            finally:
                os.close(fd)
            if not permitted(session):
                raise SessionError('Native Runner project grant was withdrawn')
            admission_time_left(self._deadline)
            if mark_handoff:
                self._handed_off = True
            yield journal, session

    @contextmanager
    def exec_server(self, authorize_start, *, observe_pre_spawn=None, checkpoint_dispatch=None):
        """Own one raw exec stream for the lifetime of the trusted Runner task.

        The authorized native provider is the only intended caller. It must
        retain this context and pass a duplicate solely to its App Server.
        """
        from paperclip_maintenance import require_open
        from paperclip_native_exec import MODE, app_stream, close_stream, peer_cgroup
        from paperclip_pc01 import admission_time_left, require_worker_window, uuid
        from paperclip_project_cap import allows, read

        committed = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            phase = 'exec_setup'
            try:
                with self.admit(authorize_start, mark_handoff=False) as (journal, session):
                    deadline = self._lease_deadline_ns
                    if self._runtime_limit_ms is not None:
                        # The acquired lease and authenticated SDK limits
                        # bound both the executor and the Runner, once.
                        cap = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + self._runtime_limit_ms * 1_000_000
                        deadline = cap if deadline is None else min(deadline, cap)
                    marker = {'run_id': self._assignment.run_id, 'mode': MODE, 'native_host_fence': True,
                              'paperclip_binding': session.entry['paperclip_binding'],
                              'cap_revision': self._cap_revision, 'deadline': deadline}
                    if self._lifetime_owner is not None:
                        marker['native_owner_unit'], marker['native_owner_invocation'] = self._lifetime_owner
                        if checkpoint_dispatch is not None:
                            # Bind the authenticated allocation independently of the owner's task directory.
                            marker['native_task_id'] = uuid(self._assignment.task_id)
                            marker['native_lease_id'] = uuid(self._assignment.lease_id)
                            marker['native_agent_id'] = uuid(self._assignment.agent_id)
                    if self._assignment.fresh is not None:
                        if 'native_agent_id' not in marker:
                            raise SessionError('Retry requires a protected owner')
                        marker['native_fresh'] = self._assignment.fresh_scope()
                    if self._assignment.project_id is None:
                        if 'native_agent_id' not in marker:
                            raise SessionError('Native conversation requires a managed owner')
                        marker['native_chat'] = True

                    def check_dispatch(*, commit=False):
                        nonlocal committed
                        self._require_pending()
                        require_open(self._admission_revision)
                        if not permitted(session):
                            raise SessionError('Native Runner project grant was withdrawn')
                        require_worker_window(marker)
                        admission_time_left(self._deadline)
                        if commit:
                            if checkpoint_dispatch is not None:
                                checkpoint_dispatch({key: session.request()[key] for key in (
                                    'session_id', 'project_id', 'generation', 'profile')})
                                admission_time_left(self._deadline)
                            # Only exact invocation Stop may settle an enqueue
                            # attempt once it can publish its durable marker.
                            self._native_marker = marker
                            committed = True
                            self._handed_off = True

                    req = session.request()
                    started = dispatch(journal, req['session_id'], req['project_id'], req['generation'],
                                       req['agent_id'], req['profile'], listener=listener, paperclip=marker,
                                       native_admission=check_dispatch)
                    if started['state'] != 'starting':
                        raise SessionError('Native Exec Server launch was not confirmed')
                phase = 'exec_deadline'
                listener.settimeout(admission_time_left(self._deadline))
                phase = 'exec_accept'
                try:
                    stream, _ = listener.accept()
                except TimeoutError:
                    phase = 'exec_accept_timeout'
                    raise
                phase = 'exec_registry'
                with stream, ExitStack() as channels:
                    listener.close()
                    # A second checkout can still be launching its services. Keep
                    # the original admission deadline and recheck Stop and lease.
                    with native_registry_lock(self._deadline, check=self._require_pending, owner_lock=self._lock,
                                              wait_seconds=admission_time_left(self._deadline)):
                        phase = 'exec_validation'
                        require_current_installation()
                        require_open(self._admission_revision)
                        current = lookup(Journal(SESSION_STATE, recover=False), self._ending['session_id'])
                        state, invocation = current.observe()
                        cap = read(current.request()['project_id'])
                        if ((current.entry['nonce'], current.entry['binding']) != self._grant_binding
                                or current.entry['state'] not in {'starting', 'running'}
                                or current.request()['profile'] != self._assignment.profile
                                or paperclip_run(current) != marker or not permitted(current)
                                or native_lease_socket(marker) is None
                                or current.entry.get('paperclip_binding') != marker['paperclip_binding']
                                or cap['profile'] != self._assignment.profile
                                or not allows(cap, self._assignment.profile,
                                              binding=marker['paperclip_binding'], revision=self._cap_revision,
                                              service=worker_service(current.entry, marker['mode']))
                                or state != 'active' or invocation is None or invocation != current.entry['invocation']):
                            raise SessionError('Unexpected native Exec Server invocation')
                        phase = 'exec_peer_cgroup'
                        if peer_cgroup(stream) != ['0::' + current.cgroup]:
                            raise SessionError('Unexpected native Exec Server invocation')
                        phase = 'exec_validation'
                        require_worker_window(marker)
                        admission_time_left(self._deadline)
                        stream.setblocking(True)
                        # Pair creation and publication order with Stop. No
                        # socket wait or Core call occurs under either lock.
                        app, owner = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
                        channels.enter_context(app)
                        channels.enter_context(owner)
                        self._native_stream = stream
                        self._native_app = app
                        self._native_session = current
                    try:
                        with app_stream(stream, owner):
                            with self._lock:
                                if self._stopped:
                                    raise SessionError('Native Exec Server reservation was stopped')
                            # The caller owns diagnostics for errors after handoff.
                            phase = None
                            yield app
                    finally:
                        with self._lock:
                            close_stream(stream)
                            self._native_stream = None
                            self._native_app = None
            except ERRORS:
                if phase is not None and observe_pre_spawn is not None:
                    observe_pre_spawn(phase)
                raise
            finally:
                if committed:
                    receipt = self.stop()
                    if receipt.get('settlement') != 'confirmed' or receipt.get('run_id') != marker['run_id']:
                        raise SessionError('Native Exec Server cleanup was not confirmed')

    def _native_record(self):
        return SESSION_STATE / ('session-' + self._ending['session_id'])

    def _native_state(self):
        record = self._native_record()
        if read_paperclip_marker(record) != self._native_marker:
            raise SessionError('Native Runner invocation changed')
        return native_host_state(record, self._native_marker)

    def _require_native_channel(self, states, message):
        from paperclip_maintenance import require_open
        from paperclip_project_cap import allows, read

        require_current_installation()
        require_open(self._admission_revision)
        profile = self._assignment.profile
        cap = read(self._native_session.request()['project_id'])
        if (cap['profile'] != profile or not allows(cap, profile, revision=self._cap_revision,
                                                     binding=self._native_marker['paperclip_binding'])
                or self._native_state() not in states or native_lease_socket(self._native_marker) is None
                or not permitted(self._native_session)):
            raise SessionError(message)

    def launch_native_runner(self, app, spawn, *, observe_pre_spawn=None):
        """Create one native Runner process, ordered with controller Stop."""
        from paperclip_pc01 import Refused, admission_time_left, require_worker_window, worker_runtime_ms

        message = 'Native Runner launch is no longer available'

        def check_launch():
            if self._stopped or self._runner_launched or app is not self._native_app or app.fileno() < 0:
                raise SessionError(message)

        phase = 'launch_gate'
        try:
            self._require_owner()
            check_launch()
            phase = 'launch_deadline'
            admission_time_left(self._deadline)
            phase = 'launch_registry'
            with native_registry_lock(self._deadline, check=check_launch, owner_lock=self._lock):
                phase = 'launch_gate'
                self._require_native_channel(('ready',), message)
                phase = 'launch_deadline'
                require_worker_window(self._native_marker)
                admission_time_left(self._deadline)
                # Keep process creation in the same critical section as the
                # durable claim. Runner readiness and cleanup run after unlocking.
                phase = 'launch_checkpoint'
                save_native_host_state(self._native_record(), self._native_marker, 'launching')
                phase = 'launch_deadline'
                try:
                    admission_time_left(self._deadline)
                    runtime_ms = worker_runtime_ms(self._native_marker)
                except Refused:
                    # The exact Stop can clear the durable fence: this owner
                    # knows the spawn callback was never entered.
                    self._native_host_reaped = True
                    raise
                phase = None
                process = spawn(runtime_ms)
                self._runner_launched = True
                return process
        except ERRORS as error:
            if phase == 'launch_registry':
                if isinstance(error, BlockingIOError):
                    phase = 'launch_registry_busy'
                elif self._stopped:
                    phase = 'launch_gate'
                elif time.monotonic() >= self._deadline:
                    phase = 'launch_deadline'
            if phase is not None and observe_pre_spawn is not None:
                observe_pre_spawn(phase)
            raise

    def send_native_app_descriptor(self, app, peer, *, verify_peer=None, relay_closed=None, relay_deadline=None):
        """Release the stream once to the same verified relay, ordered with Stop."""
        from paperclip_native_exec import RELAY_RECEIVE_SECONDS
        from paperclip_pc01 import admission_time_left, require_worker_window

        message = 'Native Exec Server stream is unavailable'
        claim = object()

        def check_relay():
            if (self._stopped or (relay_closed is not None and relay_closed.is_set())
                    or not self._runner_launched or self._native_app_sent
                    or self._native_app_claim not in (None, claim)
                    or app is not self._native_app or app.fileno() < 0):
                raise SessionError(message)

        self._require_owner()
        check_relay()
        # Lazy relay has an independent transport deadline, even when the
        # job itself has no lifetime cap.
        marker = self._native_marker
        remaining = require_worker_window(marker)
        now = time.monotonic()
        deadline = relay_deadline if relay_deadline is not None else now + RELAY_RECEIVE_SECONDS
        if remaining is not None:
            deadline = min(deadline, now + remaining / 1e9)
        while True:
            with native_registry_lock(deadline, check=check_relay, owner_lock=self._lock):
                if verify_peer is not None:
                    verify_peer()
                self._require_native_channel(('launching', 'authenticated'), message)
                if (not isinstance(peer, socket.socket) or peer.family != socket.AF_UNIX
                        or peer.type != socket.SOCK_STREAM):
                    raise SessionError(message)
                # Exclusively reserve this handoff across an unlocked wait.
                self._native_app_claim = claim
                peer.setblocking(False)
                check_relay()
                require_worker_window(marker)
                admission_time_left(deadline)
                try:
                    count = socket.send_fds(peer, [b'S'], [app.fileno()])
                except BlockingIOError as error:
                    # Linux AF_UNIX sendmsg returns EAGAIN only before
                    # queuing this single byte and its SCM_RIGHTS. Do not
                    # repeat any other error or unconfirmed send.
                    if error.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                        raise
                else:
                    if count != 1:
                        raise SessionError('Native Exec Server stream handoff was not confirmed')
                    self._native_app_sent = True
                    return

            writable = select.poll()
            writable.register(peer, select.POLLOUT | select.POLLRDHUP)
            while True:
                check_relay()
                if self.native_stop_requested():
                    raise SessionError(message)
                milliseconds = min(25, math.ceil(admission_time_left(deadline) * 1000))
                events = writable.poll(milliseconds)
                if events:
                    _, flags = events[0]
                    if flags & (select.POLLERR | select.POLLHUP | select.POLLNVAL | select.POLLRDHUP):
                        raise SessionError(message)
                    if flags & select.POLLOUT:
                        break

    def confirm_native_welcome(self):
        # The owner has checked the exact Runner identity and secure PRP
        # welcome. Serialize publication with Stop, without delaying its fence.
        self._require_owner()
        with self._lock:
            if self._stopped or not self._runner_launched:
                return False
            try:
                with registry_lock(blocking=False):
                    if self.native_stop_requested():
                        return False
                    save_native_host_state(self._native_record(), self._native_marker, 'authenticated')
                    return True
            except BlockingIOError:
                return False

    def native_stop_requested(self):
        from paperclip_pc01 import require_worker_window

        self._require_owner()
        try:
            if self._native_marker is None:
                return True
            require_worker_window(self._native_marker)
            return (self._native_state() not in ('launching', 'authenticated')
                    or native_lease_socket(self._native_marker) is None
                    or not permitted(self._native_session))
        except ERRORS:
            return True

    def native_host_drained(self):
        self._require_owner()
        with self._lock:
            if not self._runner_launched:
                raise SessionError('Unexpected native Runner drain')
            # Only this live owner can retry persistence of its verified reap.
            self._native_host_reaped = True
            with registry_lock():
                record_native_host_drain(self._native_record(), self._native_marker)

    def _fence(self):
        from paperclip_native_exec import close_stream

        self._stopped = True
        if self._native_stream is not None:
            close_stream(self._native_stream)
        if self._native_app is not None:
            self._native_app.close()

    def fence(self):
        self._require_owner()
        with self._lock:
            self._fence()

    def stop(self):
        from paperclip_pc01 import prepare_settlement, record_settlement

        self._require_owner()
        run_id = self._assignment.run_id
        with self._lock:
            # Keep the in-process fence even if durable settlement fails.
            self._fence()
            if self._handed_off:
                if self._native_marker is not None:
                    return stop_paperclip_run(self._ending['session_id'], run_id, expected_marker=self._native_marker,
                                              native_host_reaped=self._native_host_reaped)
                return stop_paperclip_run(self._ending['session_id'], run_id)
            with registry_lock(blocking=False):
                require_current_installation()
                prepare_settlement(run_id, self._ending, 'stopped')
                return record_settlement(run_id, self._ending)


def worker_service(entry, mode):
    from paperclip_native_exec import MODE as NATIVE_EXEC
    from paperclip_pc01 import SERVICE_WORKLOADS, QWEN_MODE

    if mode in (NATIVE_EXEC, QWEN_MODE):
        services = (entry.get('binding') or {}).get('services')
        if services:
            return tuple(services) if len(services) > 1 else services[0]
    return SERVICE_WORKLOADS.get(mode)


def paperclip_cap_stop_reason(session, invocation):
    if 'cap_revision' not in invocation:
        return None  # Older markers remain available for lifecycle recovery.
    from paperclip_project_cap import allows_running

    request = session.request()
    try:
        binding = invocation.get('paperclip_binding')
        if binding != session.entry.get('paperclip_binding') or not allows_running(
                request['project_id'], request['profile'], binding, service=worker_service(session.entry, invocation['mode']),
                require_policy=session.entry.get('stop_reason') == 'controller-restarted'):
            return 'revoked'
        return None
    except ERRORS:
        return 'readiness-lost'


def settle_paperclip(journal, session, run_id, output_fd=None, *, outcome='stopped', proof=None):
    """Stop this invocation only and preserve the authorized grant after verified cleanup."""
    from paperclip_pc01 import prepare_settlement, read_settlement, settlement_entry

    invocation = paperclip_run(session)
    if invocation is None or invocation['run_id'] != run_id:
        if output_fd is None:
            settled = read_settlement(run_id, session.session_id)
            if settled is not None:
                return settled
        raise SessionError('Paperclip invocation is no longer active')
    if not fence_native_host(session, invocation):
        from paperclip_pc01 import QWEN_MODE
        if invocation['mode'] == QWEN_MODE:
            drain_known(session)
            raise SessionError('Local inference drain is unconfirmed')
        raise SessionError('Native Runner host drain is unconfirmed')
    state = session.entry['state']
    if state in TERMINAL:
        drain_boot_receipts(sid=session.session_id, journal=journal)
        return publish_paperclip_settlement(session, invocation)
    cap_reason = paperclip_cap_stop_reason(session, invocation)
    if cap_reason is not None:
        ended = stop(journal, session, cap_reason)
        return read_settlement(run_id, session.session_id) or ended
    if state == 'authorized':
        prepared = settlement_entry(run_id, session.session_id)
        if session.observe()[0] != 'absent' or os.path.lexists(session.output):
            if prepared is not None:
                raise SessionError('Unexpected resources after Paperclip grant restoration')
            ended = stop(journal, session, 'proof-incomplete')
            return read_settlement(run_id, session.session_id) or ended
        if prepared is None:
            # The bridge may have staged its marker and exited before the
            # controller saved or started a worker.
            wait_for_cleanup(session, session.entry['identity'])
            prepare_settlement(run_id, result(session.entry), outcome, proof=proof)
        remove_channel(session)
        sync_directory(session.record)
        return publish_paperclip_settlement(session, invocation)
    if state in {'stopping', 'recovery_required'}:
        ended = stop(journal, session, 'proof-incomplete')
        return read_settlement(run_id, session.session_id) or ended
    if state not in {'starting', 'running'}:
        raise SessionError('Paperclip invocation cannot be settled')
    if output_fd is not None:
        try:
            output = session.output.lstat()
        except FileNotFoundError:
            if settlement_entry(run_id, session.session_id) is None:
                raise SessionError('Paperclip invocation output is missing') from None
        else:
            if not os.path.samestat(os.fstat(output_fd), output):
                raise SessionError('Paperclip invocation output has changed')
    ended = return_to_grant(journal, session, paperclip=invocation, outcome=outcome, proof=proof)
    if ended['state'] in TERMINAL and ended.get('settlement') != 'confirmed':
        return read_settlement(run_id, session.session_id) or ended
    return ended


def stop(journal, session, reason='stopped'):
    sid, entry = session.session_id, session.entry
    agent = session.request()['profile'] in AGENT_PROFILES
    if entry['state'] in TERMINAL:
        if agent:
            drain_boot_receipts(sid=sid, journal=journal)
            pilot = paperclip_run(session)
            if pilot is not None and finish_confirmed_native_stop(session, pilot) is None:
                publish_paperclip_settlement(session, pilot)
        return result(entry)
    from paperclip_pc01 import AGENT as PAPERCLIP_AGENT

    paperclip = agent and session.request()['agent_id'] == PAPERCLIP_AGENT
    native_drained = True
    fence_error = None
    if paperclip:
        try:
            native_drained = fence_native_host(session, paperclip_run(session))
        except ERRORS as exc:
            # A failure in the durable host fence still requires withdrawing
            # the permit. The owner also checks that exact permit before launch.
            native_drained = False
            fence_error = exc
    stopping = {**entry, 'state': 'stopping', 'reason': None}
    if paperclip:
        # The worker may be interrupted again before physical drain can
        # produce its settlement intent. Retain the requested disposition
        # alongside any later cleanup diagnostic.
        if reason != 'revoked':
            reason = entry.get('stop_reason', reason)
        stopping['stop_reason'] = reason
    withdrawn = None
    withdrawal_failed = False
    if agent:
        req = session.request()
        permit = permit_path(req['project_id'], req['agent_id'])
        try:
            withdrawn = withdraw(permit, entry, revoked=True) if paperclip and reason == 'revoked' else withdraw(permit, entry)
        except ERRORS:
            # The durable stopping checkpoint independently bars dispatch when
            # /run is unavailable. Still drain on failure of either store.
            withdrawal_failed = True
    try:
        session.entry = entry = journal.save(sid, stopping)
    except ERRORS:
        # A failed journal checkpoint cannot keep a verified service alive.
        drain_and_confirm(session)
        if withdrawn is not None:
            wait_response_reader(withdrawn)
        raise
    if not native_drained:
        from paperclip_pc01 import QWEN_MODE
        if (paperclip_run(session) or {}).get('mode') == QWEN_MODE:
            drain_known(session)
            raise SessionError('Local inference drain is unconfirmed') from fence_error
        # Persist grant withdrawal before reporting owner loss. Do not
        # equate absence of processes with a credential copyback or receipt.
        if fence_error is None and native_host_state(session.record, paperclip_run(session)) == 'owner-lost':
            return result(journal.save(sid, {**entry, 'state': 'recovery_required', 'reason': 'cleanup-unconfirmed'}))
        # A live owner drains outside this registry lock; a retry can confirm.
        raise SessionError('Native Runner host drain is unconfirmed') from fence_error
    uncertain = 'unit-unconfirmed'
    settling_paperclip = False
    try:
        drain_known(session)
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
        if agent:
            # A previous attempt may already have moved the permit. Its
            # reader is still pinned to that inode until cleanup is proved.
            retained = retained_reader_receipt(permit, entry)
            if retained is not None:
                wait_response_reader(retained)
                if paperclip and retained.name.startswith(sid + REVOKED_RECEIPT_TAG):
                    reason = 'revoked'
            elif withdrawal_failed or withdrawn is not None:
                raise SessionError('Missing withdrawal evidence')
            elif entry['binding'] is not None:
                # The durable grant can have admitted readers in any state.
                # Without its receipt, only a different kernel boot plus
                # confirmed resource and credential cleanup proves cessation.
                if (current_boot_id() == entry['binding']['boot'] or
                        {session.unit, BROWSER_PREFIX + sid + '.service'} & resource_units()):
                    raise SessionError('Prior reader cleanup unconfirmed')
        uncertain = 'output-unconfirmed'
        pilot = paperclip_run(session)
        if pilot is not None:
            from paperclip_pc01 import check_settlement_request, prepare_settlement, settlement_entry

            settling_paperclip = True
            prepared = settlement_entry(pilot['run_id'], sid)
            if prepared is not None:
                check_settlement_request(prepared, session.request())
                if prepared['state'] in TERMINAL and reason != 'revoked':
                    reason = prepared['reason']
        ending = {**entry, 'binding': None, 'invocation': None, 'identity': identity, 'reason': reason,
                  'state': 'finished' if reason in {'proof-passed', 'stopped', 'revoked'} else 'failed'}
        ending.pop('stop_reason', None)
        if pilot is not None:
            prepare_settlement(pilot['run_id'], result(ending), 'revoked' if reason == 'revoked' else 'stopped')
        if os.path.lexists(session.output):
            private_directory(session.record)
            with os.fdopen(private_file(session.output, 65536), 'rb') as output:
                if os.path.lexists(session.record / 'terminal.sock'):
                    # The worker switches all project output to its user channel.
                    # Surface only launcher errors before readiness for diagnosis.
                    first = output.readline(512)
                    if first.startswith(b'bwrap:') and first.rstrip().isascii():
                        import syslog
                        syslog.syslog(syslog.LOG_ERR, 'Programmer setup: ' + ascii(first.rstrip()))
            session.output.unlink()
            sync_directory(session.record)
        remove_channel(session)
        if pilot is not None:
            sync_directory(session.record)
        terminal = journal.save(sid, ending)
    except CleanupPending as exc:
        uncertain = exc.args[0]
    except ERRORS:
        if settling_paperclip:
            # The verified worker was already drained. Keep the exact
            # marker and stopping checkpoint for a retry when I/O recovers.
            raise
    else:
        if agent and retained is not None and retained.suffix == '.withdrawn':
            forget_withdrawal(entry, retained)
        if pilot is not None:
            session.entry = terminal
            publish_paperclip_settlement(session, pilot)
        return result(terminal)
    return result(journal.save(sid, {**entry, 'state': 'recovery_required', 'reason': uncertain}))


def return_to_grant(journal, session, *, paperclip=None, outcome='stopped', proof=None):
    entry = session.entry
    settling_paperclip = False
    stop_reason = 'proof-incomplete'
    try:
        drain_and_confirm(session)
        deadline = time.monotonic() + 3
        while session.observe()[0] != 'absent':
            if time.monotonic() >= deadline:
                raise SessionError('Previous executor unit still awaits collection')
            time.sleep(.05)
        verified_binding(session, expected_binding=entry['binding'])
        with permit_lock():
            if not permitted(session):
                if paperclip is not None:
                    stop_reason = 'revoked'
                raise SessionError('Agent permission was withdrawn')
            ending = {**entry, 'state': 'authorized', 'invocation': None}
            if paperclip is not None:
                from paperclip_pc01 import prepare_settlement, settlement_entry

                settling_paperclip = True
                existing = settlement_entry(paperclip['run_id'], session.session_id)
                if existing is None or os.path.lexists(session.output):
                    os.close(private_file(session.output, 65536))
                prepare_settlement(paperclip['run_id'], result(ending), outcome, proof=proof)
                session.output.unlink(missing_ok=True)
            else:
                os.close(private_file(session.output, 65536))
                session.output.unlink()
            remove_channel(session)
            if paperclip is not None:
                sync_directory(session.record)
            session.entry = journal.save(session.session_id, ending)
    except ERRORS:
        if settling_paperclip:
            # This invocation stays fenced by its marker. Retry preparation
            # or the grant checkpoint while the exact evidence still exists.
            raise
        return stop(journal, session, stop_reason)
    if paperclip is not None:
        return publish_paperclip_settlement(session, paperclip)
    return result(session.entry)


def complete_channel(journal, session, output_fd, completed):
    # Retain the old inode across the command so its finalizer cannot drain a
    # later run, even if periodic reconciliation already collected this one.
    try:
        output = session.output.lstat()
    except FileNotFoundError:
        return result(session.entry)
    if (session.entry['state'] not in {'starting', 'running'} or
            not os.path.samestat(os.fstat(output_fd), output)):
        return result(session.entry)
    try:
        clean = completed and session.entry['invocation'] is not None and session.proof() == 'passed'
    except ERRORS:
        clean = False
    if clean:
        return return_to_grant(journal, session)
    return stop(journal, session, 'proof-incomplete')


def reconcile_lost_native_owner(journal, session, pilot):
    if 'native_owner_unit' not in pilot:
        return None
    from paperclip_native_lifetime import lifetime_owner_stopped

    if not lifetime_owner_stopped(pilot['native_owner_unit'], pilot['native_owner_invocation']):
        return None
    if native_host_state(session.record, pilot) != 'drained':
        # Durable distinction from normal Stop: after a crash only protected
        # recovery can assess the retained native task and staged credential.
        save_native_host_state(session.record, pilot, 'owner-lost')
    return stop(journal, session, 'proof-incomplete')


def refresh(journal, session):
    from paperclip_pc01 import worker_expired
    entry = session.entry
    pilot = paperclip_run(session)
    if entry['state'] in TERMINAL | {'recovery_required'}:
        if pilot is not None and entry['state'] in TERMINAL:
            if finish_confirmed_native_stop(session, pilot) is None:
                settle_paperclip(journal, session, pilot['run_id'])
        return result(entry)
    if (pilot is not None and 'native_owner_unit' in pilot
            and (entry['state'] == 'stopping' or worker_expired(pilot))):
        # Reconcile a stopped executor and its exact lost owner before retrying
        # Stop or interpreting expiry as a normally drained native execution.
        try:
            state, _ = session.observe()
        except ERRORS:
            state = None
        if state in STOPPED:
            interrupted = reconcile_lost_native_owner(journal, session, pilot)
            if interrupted is not None:
                return interrupted
    if entry['state'] in {'authorized', 'starting', 'running'} and session.request()['profile'] in AGENT_PROFILES:
        try:
            allowed = permitted(session)
        except ERRORS:
            allowed = False
        if not allowed:
            return stop(journal, session, 'revoked')
    if pilot is not None:
        from paperclip_pc01 import settlement_entry

        cap_reason = paperclip_cap_stop_reason(session, pilot)
        if cap_reason is not None:
            return stop(journal, session, cap_reason)
        if settlement_entry(pilot['run_id'], session.session_id) is not None:
            return settle_paperclip(journal, session, pilot['run_id'])
    if entry['state'] == 'authorized':
        try:
            verified_binding(session, identity_slot='s', expected_binding=entry['binding'], live=True)
        except ERRORS as exc:
            # A suspended host can outlast the systemd-run listener probe.
            # Fence this permit immediately. Only an idle project with its
            # original receipt can later pass all restart checks afresh.
            if (isinstance(exc, EndpointProbeTimeout) and pilot is None
                    and session.request()['project_id'] and entry.get('paperclip_binding')):
                print('Idle project endpoint probe timed out, withdrawing permit', file=sys.stderr)
                return checkpoint_restart(journal, session, idle_probe_timeout=True)
            return stop(journal, session, 'binding-changed')
        # A bridge can disappear after marking the invocation and before enqueue.
        if pilot is not None:
            if worker_expired(pilot):
                return settle_paperclip(journal, session, pilot['run_id'], outcome='timed-out')
            interrupted = reconcile_lost_native_owner(journal, session, pilot)
            if interrupted is not None:
                return interrupted
        return result(entry)
    if entry['state'] in {'reserved', 'stopping'}:
        return stop(journal, session, 'start-failed')
    if pilot is not None and worker_expired(pilot):
        # The kernel and worker enforce expiry independently. Reconciliation
        # can collect an orphan while preserving a proof completed in time.
        from paperclip_pc01 import read_operation

        try:
            proof = read_operation(session, pilot)
        except ERRORS:
            proof = None
        return settle_paperclip(journal, session, pilot['run_id'],
                                outcome='passed' if proof else 'timed-out', proof=proof)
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
        if pilot is not None:
            # Normal completion still belongs to the live exact owner. On
            # crash an empty owner cgroup is only grounds to stop/revoke, not
            # proof of credential writeback or an accepted task receipt.
            interrupted = reconcile_lost_native_owner(journal, session, pilot)
            return result(entry) if interrupted is None else interrupted
        try:
            passed = entry['invocation'] is not None and session.proof() == 'passed'
        except ERRORS:
            passed = False
        if (passed and session.request()['profile'] in AGENT_PROFILES and
                os.path.lexists(session.record / 'terminal.sock')):
            return return_to_grant(journal, session)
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
    entry = journal.record_for(sid)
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
    drain_boot_receipts(project=project_id, agent=agent_id, journal=journal)
    require_tracked_resources(journal, project_id=project_id)
    from paperclip_pc01 import AGENT as PAPERCLIP_AGENT
    if agent_id == PAPERCLIP_AGENT and project_id is not None:
        # Also covers 'grant none' while hosting is still recovering and no
        # technical permission exists. Never infer consent from a cap alone.
        from paperclip_project_cap import forget_activation
        forget_activation(project_id)
    return {'agent_id': agent_id, 'project_id': project_id, 'profile': 'none', 'state': 'revoked'}


def start(journal, project_id, generation, agent_id, *, profile=PROFILE, services=None, activation=None):
    identifier(project_id)
    identifier(generation)
    if not isinstance(agent_id, str) or not AGENT.fullmatch(agent_id):
        raise SessionError('Invalid logical agent ID')
    if profile not in (PROFILE, *DIRECT_PROFILES):
        raise SessionError('Unsupported registered executor profile')
    policy = grant_services(profile, services) if services is not None else None
    agent = profile in AGENT_PROFILES
    from paperclip_pc01 import MANAGED_GRANT_AGENTS

    paperclip_binding = None
    if agent_id in MANAGED_GRANT_AGENTS:
        from paperclip_project_cap import live_binding

        if not agent or not (paperclip_binding := live_binding(project_id)):
            raise SessionError('Managed Paperclip grants require an approved project mapping')
    with recover_on_storage_error(project=project_id, agent=agent_id) if agent else nullcontext():
        previous = journal.generation(generation)
    if previous is not None:
        request = previous['request']
        if (request['project_id'], request['agent_id'], request['profile']) != (project_id, agent_id, profile):
            raise SessionError('Proof generation already belongs to another request')
        if previous.get('paperclip_binding') != paperclip_binding:
            raise SessionError('Proof generation belongs to a different Paperclip grant binding')
        if previous['binding'] is not None and grant_services(profile, previous['binding'].get('services')) != grant_services(profile, policy):
            raise SessionError('Proof generation already belongs to another service policy')
        return refresh(journal, DurableSession(journal.base, request['session_id'], previous))
    if agent:
        with ExitStack() as locks:
            # The updater also needs the registry before swapping. Its shared
            # maintenance lock is nonblocking, so a fresh grant cannot deadlock.
            with recover_on_storage_error(project=project_id, agent=agent_id):
                locks.enter_context(update_read_lock())
            # Restart has no prior permit to replace. Preserve its settled
            # evidence through transient preflight failures, then consume
            # it exactly once before publishing a new permission.
            restoring = activation is not None and activation[1] is not None
            with permit_lock() if restoring else replacement(journal, project_id, agent_id):
                return issue(journal, project_id, generation, agent_id, profile, services=policy,
                             paperclip_binding=paperclip_binding, activation=activation)
    return issue(journal, project_id, generation, agent_id, profile)


def issue(journal, project_id, generation, agent_id, profile, *, services=None, paperclip_binding=None,
          activation=None):
    agent = profile in AGENT_PROFILES
    if journal.ambiguous_dirs:
        raise SessionError('Untracked executor resources require administrator recovery')
    active = [e for e in journal.records.values() if e['state'] not in TERMINAL]
    if (len(active) >= MAX_LIVE or not agent and
            sum(e['request']['profile'] not in AGENT_PROFILES for e in active) >= MAX_PROOFS):
        raise SessionError('Executor has reached its active session limit')
    if project_id is None:
        from paperclip_pc01 import AGENT as PAPERCLIP_AGENT
        if agent_id != PAPERCLIP_AGENT or profile != 'read-only' or not paperclip_binding or services is not None:
            raise SessionError('Invalid native conversation reservation')
        registration = None
    else:
        registration = current_registration(project_id)
    if registration is not None and registration.database_owner is not None and (not agent or not paperclip_binding):
        raise SessionError('Isolated MariaDB checkout requires a managed grant')
    native_workspace = False
    if services and paperclip_binding:
        from paperclip_pc01 import load_policy
        from paperclip_project_cap import native_workspace_policy
        native_workspace = 'dependencies' in services or native_workspace_policy(load_policy())
    if services and ('mariadb' in services or native_workspace):
        from paperclip_project_cap import allows, native_services, read
        cap = read(project_id)
        if (('mariadb' in services and registration.database_owner is None)
                or services != native_services(cap)
                or not allows(cap, profile, binding=paperclip_binding, service=tuple(services))):
            raise SessionError('Native services require explicit project consent')
    if not agent and not FIXTURE.fullmatch(registration.path.name):
        raise SessionError('Expected an explicitly named disposable Laravel registration')
    if installed_core().managed_services.action_pending():
        raise SessionError('A managed service operation is pending')
    require_backend()
    audit_reservations(journal, agent=agent)
    journal.make_room()
    number = journal.allocate_number() if agent else None
    sid = secrets.token_hex(16)
    if journal.record_for(sid) is not None:
        raise SessionError('Session ID collision')
    if activation is not None and activation[1] is not None:
        from paperclip_project_cap import forget_activation, verify_restart
        verify_restart(project_id, activation[1], activation[0], journal)
    request = {'schema': 1, 'session_id': sid, 'project_id': project_id,
               'generation': generation, 'agent_id': agent_id, 'profile': profile}
    entry = {'request': request, 'nonce': secrets.token_hex(16), 'state': 'reserved', 'binding': None,
             'invocation': None, 'identity': None, 'reason': None}
    if paperclip_binding is not None:
        entry['paperclip_binding'] = paperclip_binding
    entry = journal.save(sid, entry)
    session = DurableSession(journal.base, sid, entry)
    try:
        if session.observe()[0] != 'absent' or os.path.lexists(RUNTIME / session.runtime_directory):
            raise SessionError('Executor unit or runtime already exists')
        session.record.mkdir(mode=0o700)
        sync_directory(journal.base)
        account = provision_registered_session(session.record, sid, number=number)
        identity = [account['uid'], account['gid']]
        if credentials_in_use(*identity):
            raise SessionError('Allocated credentials already in use')
        binding, _, _ = verified_binding(session, enroll=True, identity_slot='s')
        if agent:
            if services is not None:
                binding['services'] = services
            if activation is not None:
                from paperclip_project_cap import activation_receipt, checkout_stamp, read, save_activation
                approved, restart = activation
                stamp = checkout_stamp(registration, binding)
                if restart is not None:
                    if stamp != restart['checkout']:
                        forget_activation(project_id)
                        raise SessionError('Paperclip checkout changed during activation')
                    # The reservation is still unpublished. A transient policy
                    # failure must drain it without losing the previous decision.
                    current = read(project_id, require_policy=True)
                    forget_activation(project_id)
                else:
                    current = read(project_id)
                if (approved != current or approved['binding'] != paperclip_binding
                        or approved['profile'] != profile or approved.get('services', []) != binding.get('services', [])):
                    raise SessionError('Paperclip approval changed during activation')
            session.entry = journal.save(sid, {**entry, 'identity': identity,
                                               'binding': binding, 'state': 'authorized'})
            publish_permit(session.entry)
            if activation is not None:
                save_activation(project_id, activation_receipt('active', session.entry, approved, stamp))
            return result(session.entry)
    except ERRORS:
        return stop(journal, session, 'start-failed')
    return enqueue(journal, session, identity, binding)


def writer_conflict(journal, session, binding, paperclip):
    writers = {CHECKOUT_RW, 'developer'}
    if session.request()['profile'] not in writers:
        return None
    # These checked records share the registry lock through enqueue. Match
    # the pinned root as well as the registration to handle aliases safely.
    for sid, entry in journal.records.items():
        if (sid == session.session_id or entry['state'] not in {'starting', 'running', 'stopping', 'recovery_required'}
                or entry['request']['profile'] not in writers):
            continue
        other = entry['binding']
        same_checkout = (entry['request']['project_id'] == session.request()['project_id']
                         or other is not None and other['source'][0][:2] == binding['source'][0][:2])
        if not same_checkout:
            continue
        marker = None if paperclip else paperclip_run(DurableSession(journal.base, sid, entry))
        if paperclip or marker is not None:
            return sid, marker['run_id'] if marker is not None else None
    return None


def audit_writer_conflict(base, session, paperclip, conflict):
    # Called at the actual refusal under the registry lock. Keep only the last
    # 32 decisions in root-private state and leave the refusal in force on I/O errors.
    path = base / 'paperclip-writer-conflicts.json'
    try:
        holder, holder_run = conflict
        event = {
            'reason': 'writer-conflict',
            'request_session': session.session_id,
            'request_generation': session.request()['generation'],
            'request_run': paperclip['run_id'] if paperclip is not None else None,
            'holder_session': holder,
            'holder_run': holder_run,
        }
        private_directory(base)
        try:
            with os.fdopen(private_file(path, 16 * 1024), 'rb') as stream:
                events = json.load(stream)
        except FileNotFoundError:
            events = []
        if isinstance(events, list):
            replace_private(path, encoded([*events[-31:], event]), scratch='.paperclip-writer-conflicts.tmp')
    except ERRORS:
        pass


def enqueue(journal, session, identity, binding, *, listener=None, paperclip=None, native_admission=None):
    conflict = writer_conflict(journal, session, binding, paperclip is not None)
    if conflict is not None:
        audit_writer_conflict(journal.base, session, paperclip, conflict)
        if session.entry['state'] == 'reserved':
            return stop(journal, session, 'start-failed')
        raise SessionError('A developer worker already occupies the pilot checkout')
    if listener is not None and paperclip is None:
        # Preserve existing terminal preparation and its refusal semantics.
        endpoint = session.record / 'terminal.sock'
        listener.bind(str(endpoint))
        endpoint.chmod(0o666)
        listener.listen(1)
    try:
        if paperclip is not None:
            endpoint = session.record / 'paperclip-lease.sock'
            native = paperclip.get('native_host_fence') is True
            if native:
                # Persist the exact marker first so a partial setup still has
                # an owner and can be cleaned up without scanning /run.
                replace_private(session.record / 'paperclip-pc01.json', encoded(paperclip))
                endpoint = native_lease_path(paperclip)
                endpoint.parent.mkdir(mode=0o700, exist_ok=True)
                private_directory(endpoint.parent)
            listener.bind(str(endpoint))
            # The private reservation protects the host name. The trusted
            # pilot launcher attaches before dropping credentials.
            endpoint.chmod(0o600)
            listener.listen(1)
            if not native:
                replace_private(session.record / 'paperclip-pc01.json', encoded(paperclip))
        fd = os.open(session.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        os.close(fd)
        sync_directory(session.record)
        session.entry = journal.save(session.session_id, {**session.entry, 'identity': identity,
                                                          'binding': binding, 'state': 'starting'})
        # Type=exec acknowledges Python's exec, before it needs the registry
        # lock. Only the verified payload can publish readiness afterwards.
        if native_admission is not None:
            native_admission()
        if session.enqueue().returncode:
            raise SessionError('Executor launch rejected by systemd')
        return result(session.entry)
    except ERRORS:
        return stop(journal, session, 'start-failed')


def dispatch(journal, sid, project_id, generation, agent_id, profile, *, listener=None,
             read_tools=False, paperclip=None, native_admission=None):
    from paperclip_pc01 import MANAGED_GRANT_AGENTS

    if agent_id in MANAGED_GRANT_AGENTS and paperclip is None:
        raise SessionError('Managed Paperclip grants require authenticated Paperclip dispatch')
    session = lookup(journal, sid)
    request = session.request()
    if (profile not in AGENT_PROFILES or
            (profile, project_id, generation, agent_id) !=
            tuple(request[k] for k in ('profile', 'project_id', 'generation', 'agent_id'))):
        raise SessionError('No matching agent grant')
    if session.entry['state'] != 'authorized' or not permitted(session) or paperclip_run(session) is not None:
        raise SessionError('Agent grant is no longer available')
    if paperclip is not None:
        from paperclip_project_cap import allows, read
        from paperclip_pc01 import QWEN_MODE

        cap_revision = identifier(paperclip.get('cap_revision'))
        binding = paperclip.get('paperclip_binding')
        service = worker_service(session.entry, paperclip.get('mode'))
        if (agent_id not in MANAGED_GRANT_AGENTS or binding != session.entry.get('paperclip_binding')
                or (project_id is None) != bool(paperclip.get('native_chat'))
                or project_id is None and (not paperclip.get('native_agent_id') or profile != 'read-only'
                                           or native_admission is None and paperclip.get('mode') != QWEN_MODE)
                or service is not None and session.entry['binding'].get('services') != (
                    list(service) if isinstance(service, tuple) else [service])
                or not allows(read(project_id), profile, revision=cap_revision, binding=binding, service=service)):
            raise SessionError('Paperclip project cap does not permit this dispatch')
    if session.observe()[0] != 'absent':
        raise SessionError('Previous executor unit still awaits collection')
    try:
        if installed_core().managed_services.action_pending():
            raise SessionError('A managed service operation is pending')
        verified_binding(session, expected_binding=session.entry['binding'])
    except ERRORS:
        return stop(journal, session, 'binding-changed')
    with permit_lock():
        permit = permit_path(project_id, agent_id)
        with os.fdopen(private_file(permit, MAX_JOURNAL), 'rb') as current:
            try:
                fcntl.flock(current, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SessionError('Agent response is already active') from None
            if not permitted(session):
                raise SessionError('Agent permission was withdrawn')
            if native_admission is not None:
                native_admission()
            # Discard the previous invocation only after the manager confirms
            # the old unit is absent. Emergency recovery can identify a new
            # unit before its launcher publishes its fresh invocation.
            publish_permit(session.entry)
    if paperclip is not None:
        if listener is None or read_tools:
            raise SessionError('Paperclip launch requires its private lease')
    elif listener is not None and profile != ('read-only' if read_tools else 'developer'):
        raise SessionError('Terminal requires a developer grant')
    if native_admission is not None:
        native_admission(commit=True)
        return enqueue(journal, session, session.entry['identity'], session.entry['binding'],
                       listener=listener, paperclip=paperclip, native_admission=native_admission)
    return enqueue(journal, session, session.entry['identity'], session.entry['binding'],
                   listener=listener, paperclip=paperclip)


def launch(journal, session, nonce, resources):
    require_backend()
    entry = session.entry
    if (entry['state'] != 'starting' or entry['invocation'] is not None
            or nonce != entry['nonce']):
        raise SessionError('Executor launch is not reserved')
    from paperclip_pc01 import MANAGED_GRANT_AGENTS

    invocation_marker = paperclip_run(session)
    if session.request()['agent_id'] in MANAGED_GRANT_AGENTS and (
            invocation_marker is None or paperclip_cap_stop_reason(session, invocation_marker) is not None
            or not entry.get('paperclip_binding')):
        raise SessionError('Managed Paperclip grants require a current authenticated reservation')
    if session.request()['profile'] in AGENT_PROFILES and not permitted(session):
        raise SessionError('Agent permission was withdrawn')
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
    if session.request()['profile'] in AGENT_PROFILES:
        with permit_lock():
            if not permitted(session):
                raise SessionError('Agent permission was withdrawn')
            publish_permit(session.entry)
    if invocation_marker and 'native_fresh' in invocation_marker:
        from project_registered_executor import checkout_binding

        # Observe the hosting lifecycle under the same registry lock as
        # refresh(). Concurrent probes contend for a nonblocking lifecycle
        # lock and would otherwise look like a lost project binding.
        with checkout_binding(session, entry['binding']) as (root, _, mapping):
            source = os.dup(root)
            resources.callback(os.close, source)

        # Only the pinned descriptor crosses the lock boundary. Stop can
        # still drain the tracked worker throughout the potentially long copy.
        def prepare_retry():
            from paperclip_fresh_workspace import fresh_checkout

            fd = resources.enter_context(fresh_checkout(source, mapping, session.request(), invocation_marker))
            with registry_lock():
                require_current_installation()
                current = lookup(Journal(), session.session_id)
                if (current.entry['state'] not in ('starting', 'running')
                        or current.entry['nonce'] != nonce or current.entry['invocation'] != invocation
                        or current.entry['binding'] != entry['binding'] or current.request() != session.request()
                        or current.observe() != ('active', invocation) or not permitted(current)
                        or paperclip_run(current) != invocation_marker
                        or paperclip_cap_stop_reason(current, invocation_marker) is not None):
                    raise SessionError('Retry grant changed during preparation')
                start = launch_registered_locked(current, binding=entry['binding'], hold_seconds=20,
                                                 paperclip=invocation_marker, resources=resources, fresh_fd=fd)
            start()
        return prepare_retry
    try:
        return launch_registered_locked(session, binding=entry['binding'], hold_seconds=20,
                                        paperclip=invocation_marker, resources=resources)
    except ERRORS as exc:
        from paperclip_pc01 import SERVICE_WORKLOADS

        service = SERVICE_WORKLOADS.get(invocation_marker['mode']) if invocation_marker is not None else None
        if service is not None:
            import traceback

            frame = traceback.extract_tb(exc.__traceback__)[-1]
            print(f'Paperclip {service} launch failed: {type(exc).__name__} '
                  f'{Path(frame.filename).name}:{frame.lineno}', flush=True)
        if os.path.lexists(session.record / 'terminal.sock'):
            import syslog
            import traceback
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            syslog.syslog(syslog.LOG_ERR, f'Programmer setup failed at {frame.name}:{frame.lineno} '
                          f'({type(exc).__name__}, errno={getattr(exc, "errno", None)})')
        raise


def inventory_timeout(deadline):
    if deadline is None:
        return 5
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SessionError('Executor inventory timed out')
    return min(5, remaining)


def resource_units(*, deadline=None):
    units = run([SYSTEMCTL, 'list-units', '--all', '--no-legend', '--no-pager',
                 '--plain', '--full', UNIT_PREFIX + '*.service', BROWSER_PREFIX + '*.service'],
                timeout=inventory_timeout(deadline))
    if units.returncode:
        raise SessionError('Cannot inventory executor units')
    names = {line.split()[0] for line in units.stdout.splitlines() if line.strip()}
    for kind, directory in (('runtime', RUNTIME), ('cgroup', CGROUP / 'system.slice')):
        for path in directory.iterdir():
            if path.name.startswith(UNIT_PREFIX) or kind == 'cgroup' and path.name.startswith(BROWSER_PREFIX):
                names.add(path.name if kind == 'cgroup' else path.name + '.service')
    with Path('/proc/self/mountinfo').open() as stream:
        for line in stream:
            parts = Path(line.split()[4]).parts
            if len(parts) >= 3 and parts[1] == 'run' and parts[2].startswith(UNIT_PREFIX):
                names.add(parts[2] + '.service')
    return names


def require_tracked_resources(journal, *, project_id=None, deadline=None):
    if getattr(journal, 'ambiguous_dirs', False) is True:
        raise SessionError('Untracked executor resources require administrator recovery')
    for path in boot_receipts():
        evidence = read_permit(path)
        if evidence is None:
            continue
        record = journal.record_for(evidence['request']['session_id'])
        if (record is None or any(record[k] != evidence[k] for k in ('request', 'nonce', 'identity'))
                or path.suffix == '.permit' and record['state'] in TERMINAL):
            raise SessionError('Untracked executor permissions require administrator recovery')
    resources = resource_units() if deadline is None else resource_units(deadline=deadline)
    for unit in resources:
        prefix = BROWSER_PREFIX if unit.startswith(BROWSER_PREFIX) else UNIT_PREFIX
        match = re.fullmatch(re.escape(prefix) + r'([0-9a-f]{32})\.service', unit)
        sid = match[1] if match else None
        entry = journal.records.get(sid)
        if entry is None and sid and getattr(journal, 'indexed', False) is True:
            entry = journal.archived('sid', sid)
        if entry is None or prefix == BROWSER_PREFIX and entry['request']['profile'] != 'developer':
            raise SessionError('Untracked executor resources require administrator recovery')
        if (entry['state'] in TERMINAL
                and (project_id is None or entry['request']['project_id'] == project_id)):
            # A collected unit can still briefly have an inactive manager
            # record. Check its resources, without stopping any terminal unit.
            session = DurableSession(journal.base, sid, entry)
            if deadline is None:
                confirm_cleanup(session)
            else:
                confirm_cleanup(session, deadline=deadline)
    return resources


def restart_candidate(session):
    """Observe the original authorization before Stop clears the launch evidence."""
    from paperclip_pc01 import AGENT as PAPERCLIP_AGENT, QWEN_MODE
    from paperclip_native_exec import MODE as NATIVE_EXEC
    import paperclip_project_cap as caps

    entry, request = session.entry, session.request()
    project = request['project_id']
    if (entry['state'] not in ('authorized', 'starting', 'running') or not project
            or request['agent_id'] != PAPERCLIP_AGENT or not entry.get('paperclip_binding')):
        return None
    receipt = caps.restart_record(project)
    if receipt is None or receipt['phase'] != 'active':
        return None
    cap = caps.checkpoint_cap(project, entry['paperclip_binding'])
    authorized = {**entry, 'state': 'authorized', 'invocation': None}
    if (cap['draining'] or cap['profile'] != request['profile'] or cap['binding'] != entry['paperclip_binding']
            or receipt != caps.activation_receipt('active', authorized, cap, receipt['checkout'])):
        return None
    marker = paperclip_run(session)
    if entry['state'] == 'authorized':
        if (entry['invocation'] is not None or marker is not None or session.observe()[0] != 'absent'
                or os.path.lexists(RUNTIME / session.runtime_directory)
                or {p.name for p in session.record.iterdir()} != {'identity-s.json'}):
            return None
    elif (not marker or marker['mode'] not in (NATIVE_EXEC, QWEN_MODE)
          or marker['mode'] == NATIVE_EXEC and not marker.get('native_host_fence')
          or marker['cap_revision'] != cap['revision'] or marker['paperclip_binding'] != cap['binding']):
        return None
    # A missing permit on the same boot may be an emergency withdrawal.
    # Across kernel boots no positive runtime evidence may survive.
    same_boot = entry['binding']['boot'] == current_boot_id()
    permit = read_permit(permit_path(project, PAPERCLIP_AGENT))
    if (same_boot and not permitted(session)) or (not same_boot and permit is not None):
        return None
    return cap, receipt


def checkpoint_restart(journal, session, *, idle_probe_timeout=False):
    import paperclip_project_cap as caps

    if idle_probe_timeout and session.entry['state'] != 'authorized':
        return stop(journal, session, 'binding-changed')
    reason = 'readiness-lost' if idle_probe_timeout else 'controller-restarted'
    try:
        candidate = restart_candidate(session)
        if candidate is not None and session.entry['state'] != 'authorized':
            # Stop can finish on a later pass, including after another boot.
            # Bind the expected terminal record and run before withdrawing.
            cap, previous = candidate
            project = session.request()['project_id']
            terminal = {**session.entry, 'state': 'failed', 'reason': 'controller-restarted',
                        'binding': None, 'invocation': None}
            pending = caps.settling_receipt(terminal, cap, previous['checkout'], paperclip_run(session)['run_id'])
            with permit_lock():
                if previous == caps.restart_record(project):
                    caps.save_activation(project, pending)
            candidate = None
    except ERRORS:
        # A bad optional receipt must never prevent the mandatory Stop.
        candidate = None
    ended = stop(journal, session, reason)
    if candidate is not None and ended['state'] == 'failed' and ended['reason'] == reason:
        cap, previous = candidate
        project = session.request()['project_id']
        terminal = journal.records[session.session_id]
        if (terminal['state'] == 'failed' and terminal['reason'] == reason
                and previous == caps.restart_record(project)
                and cap == caps.checkpoint_cap(project, terminal['paperclip_binding'])):
            caps.save_activation(project, caps.activation_receipt('settled', terminal, cap, previous['checkout']))
    return ended


def reconcile(*, restart=False, project_id=None, revoke=False):
    """Called with the registry lock, before any conflicting hosting change."""
    with recover_on_storage_error(project=project_id):
        journal = Journal()
    blocked = []
    for sid, entry in journal.records.items():
        if project_id is not None and entry['request']['project_id'] != project_id:
            continue
        session = DurableSession(journal.base, sid, entry)
        try:
            if entry['state'] in TERMINAL and paperclip_run(session) is None:
                continue
            if restart:
                observed = checkpoint_restart(journal, session)
            elif revoke:
                observed = stop(journal, session, 'revoked')
            else:
                observed = refresh(journal, session)
        except ERRORS:
            blocked.append(sid)
            continue
        if observed['state'] == 'recovery_required':
            blocked.append(sid)
    if restart or revoke:
        drain_boot_receipts(project=project_id, journal=journal)
        require_tracked_resources(journal, project_id=project_id)
    if blocked:
        raise SessionError('Executor cleanup requires administrator recovery: ' + ', '.join(blocked))


def assert_idle():
    journal = Journal()
    if any(entry['state'] not in TERMINAL for entry in journal.records.values()):
        raise SessionError('Executor update refused: stop or recover all sessions before swapping code')
    if any(paperclip_run(DurableSession(journal.base, sid, entry)) is not None
           for sid, entry in journal.records.items()):
        raise SessionError('Executor update refused: pending Paperclip settlement')
    if require_tracked_resources(journal):
        raise SessionError('Executor update refused: transient units or runtime directories remain')
    if boot_receipts():
        raise SessionError('Executor update refused: boot-local permissions require reconciliation')
    audit_reservations(journal, idle=True)


@contextmanager
def update_read_lock():
    protected_parents(MAINTENANCE_LOCK)
    fd = os.open(MAINTENANCE_LOCK, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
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
            raise CoreUpdateBusy('Executor start refused during a DevStack update') from None
        yield
    finally:
        os.close(fd)


def require_current_installation():
    if __name__ == '__main__' and check_installation(staged=STAGED_CHECK) != INSTALLATION:
        raise SessionError('Installed session controller changed, retry the operation')


@contextmanager
def permit_lock(*, blocking=True):
    PERMITS.mkdir(mode=0o700, exist_ok=True)
    private_directory(PERMITS)
    fd = os.open(PERMITS / 'lock', os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def recovery_registry_lock(*, blocking=True, **scope):
    with ExitStack() as locks:
        with recover_on_storage_error(skip_busy=not blocking, **scope):
            locks.enter_context(registry_lock(blocking=blocking))
        yield


@contextmanager
def administrative_journal(**scope):
    with recovery_registry_lock(**scope):
        require_current_installation()
        with recover_on_storage_error(**scope):
            journal = Journal()
        yield journal


@contextmanager
def replacement(journal, project, agent):
    # Serialize fresh issuance with emergency withdrawals, even when the latter
    # cannot acquire the durable registry lock. Replays never enter this path.
    with ExitStack() as locks:
        try:
            locks.enter_context(permit_lock())
        except ERRORS:
            revoke_agent(journal, project, agent)
            raise
        yield revoke_agent(journal, project, agent)


def activate_paperclip_grant(project, revision, admission_revision, profile, *, restart=None):
    """Issue only the normal, idle boot-local native permit for the saved cap."""
    from paperclip_maintenance import read as admission
    from paperclip_native_owner import CONFIG as NATIVE_CONFIG
    from paperclip_pc01 import AGENT as PAPERCLIP_AGENT, REGISTRY_WAIT_SECONDS, load_policy
    from project_isolation_preflight import protected_control
    from paperclip_project_cap import (NATIVE_SELECTIONS, StaleRevision, allows, native_services, project_binding,
                                       read, require_database, require_dependencies, require_project)

    project, revision, admission_revision = map(identifier, (project, revision, admission_revision))
    if profile not in AGENT_PROFILES:
        raise ValueError('Native Paperclip grant requires a project access profile')

    # The same locks serialize mapping, cap, installation, and native
    # admission. Preflight cannot issue or change a running worker.
    with native_registry_lock(time.monotonic() + REGISTRY_WAIT_SECONDS, update=True):
        require_current_installation()
        fence = admission()
        cap = read(project, require_policy=True) if restart is not None else read(project)
        if restart is not None and fence['revision'] != admission_revision:
            raise SessionError('Paperclip admissions changed during restart')
        if fence['revision'] != admission_revision or cap['revision'] != revision:
            raise StaleRevision('Paperclip grant authority changed')
        if fence['mode'] != 'open':
            raise SessionError('Paperclip admissions are closed')
        # Verify enrollment exists without hashing the Runner binary under
        # the project registry lock. Native launch still verifies that digest.
        protected_parents(NATIVE_CONFIG)
        protected_control(NATIVE_CONFIG, directory=False)
        policy = load_policy()
        binding = project_binding(project, policy)
        if 'codex_subscription' in policy or cap['profile'] != profile or not allows(cap, profile, binding=binding):
            raise SessionError('Paperclip grant requires the matching current native project cap')
        require_project(project, binding, allow_previous=False)
        services = native_services(cap)
        if set(services) - {'mariadb'}:
            with require_dependencies(project, binding, services):
                pass
        if 'mariadb' in services:
            require_database(project, binding)
        journal = Journal()
        candidates = [
            (sid, entry) for sid, entry in journal.records.items()
            if entry['state'] not in TERMINAL and
            (entry['request']['agent_id'], entry['request']['project_id']) == (PAPERCLIP_AGENT, project)
        ]
        permit = read_permit(permit_path(project, PAPERCLIP_AGENT))
        enrollment = {}
        if 'native_environment_id' in policy:
            enrollment['activation'] = (cap, None)
        if restart is not None:
            from paperclip_maintenance import require_open
            from paperclip_project_cap import checkout_stamp, verify_restart

            require_open(admission_revision)
            if candidates or permit is not None or not enrollment:
                raise SessionError('Paperclip restart cannot replace an existing permission')
            verify_restart(project, restart, cap, journal)
            if checkout_stamp(current_registration(project)) != restart['checkout']:
                from paperclip_project_cap import forget_activation
                forget_activation(project)
                raise SessionError('Paperclip checkout changed since activation')
            enrollment['activation'] = (cap, restart)
        matching = False
        if candidates or permit is not None:
            if len(candidates) != 1 or permit is None:
                raise SessionError('Paperclip grant recovery is required')
            sid, entry = candidates[0]
            current = DurableSession(journal.base, sid, entry)
            if (entry['state'] != 'authorized' or not permitted(current) or paperclip_run(current) is not None
                    or current.observe()[0] != 'absent' or os.path.lexists(RUNTIME / current.runtime_directory)
                    or os.path.lexists(current.output) or os.path.lexists(current.record / 'paperclip-lease.sock')):
                raise SessionError('Paperclip already has work or recovery in this project')
            verified_binding(current, identity_slot='s', expected_binding=entry['binding'])
            old_profile = entry['request']['profile']
            old_services = entry['binding'].get('services', [] if old_profile == 'read-only' else None)
            if old_services not in NATIVE_SELECTIONS or entry.get('paperclip_binding') != binding:
                raise SessionError('Withdraw the previous Paperclip grant before activating native access')
            matching = old_profile == profile and old_services == services

        if not matching:
            granted = start(journal, project, secrets.token_hex(16), PAPERCLIP_AGENT, profile=profile,
                            services=services if profile == 'developer' else None, **enrollment)
            if granted['state'] != 'authorized' or not permitted(lookup(journal, granted['session_id'])):
                raise SessionError('Paperclip grant could not be confirmed')
        elif enrollment:
            from paperclip_project_cap import activation_receipt, checkout_stamp, save_activation
            with permit_lock():
                if not permitted(current):
                    raise SessionError('Paperclip grant was withdrawn')
                stamp = checkout_stamp(current_registration(project), entry['binding'])
                save_activation(project, activation_receipt('active', entry, cap, stamp))
        return {'state': 'confirmed', 'project_id': project, 'cap': {'profile': profile, 'revision': revision},
                'drain': 'not_required', 'grant': 'authorized'}


def main(argv):
    match argv:
        case ['check-update-locked'] | ['check-staged-update-locked']:
            # The installed updater owns the project operations flock.
            require_current_installation()
            assert_idle()
            return None
        case ['grant', 'none', project, agent]:
            permit_path(project, agent)
            with administrative_journal(project=project, agent=agent) as journal:
                with replacement(journal, project, agent) as receipt:
                    return receipt
        case ['grant', ('read-only' | 'developer') as profile, project, generation, agent, *selection]:
            identifier(generation)
            permit_path(project, agent)
            services = None
            if selection:
                if profile != 'developer' or len(selection) != 2 or selection[0] != '--services':
                    raise SessionError('Expected Developer --services with a comma-separated selection')
                services = selection[1].split(',') if selection[1] else []
            with administrative_journal(project=project, agent=agent) as journal:
                return start(journal, project, generation, agent, profile=profile, services=services)
        case ['start', '--agent', profile, project, generation, agent, sid, '--', *command] if command:
            from project_workspace import terminal_client
            if len(json.dumps(command).encode()) > 65536:
                raise SessionError('Terminal arguments exceed 64 KiB')
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                with update_read_lock(), registry_lock():
                    require_current_installation()
                    journal = Journal()
                    started = dispatch(journal, sid, project, generation, agent, profile, listener=listener)
                    if started['state'] != 'starting':
                        raise SessionError('Terminal refused: ' + str(started['reason']))
                    session = lookup(journal, sid)
                    identity = session.entry['identity']
                    output_fd = private_file(session.output, 65536)
                completed = False
                try:
                    deadline = time.monotonic() + 90
                    endpoint = SESSION_STATE / ('session-' + sid) / 'terminal.sock'
                    while not select.select([listener], [], [], 1)[0]:
                        if not endpoint.exists() or time.monotonic() >= deadline:
                            raise SessionError('Programmer failed before terminal attachment')
                    code = terminal_client(listener, command, identity)
                    completed = True
                except (EOFError, ConnectionError):
                    raise SessionError('Programmer terminal disconnected') from None
                finally:
                    try:
                        with administrative_journal(sid=sid) as journal:
                            ended = complete_channel(journal, lookup(journal, sid), output_fd, completed)
                            if ended['state'] == 'recovery_required':
                                raise SessionError('Terminal cleanup requires recovery')
                    finally:
                        os.close(output_fd)
                raise SystemExit(code)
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
            identifier(sid)
            with administrative_journal(sid=sid) as journal:
                with recover_on_storage_error(sid=sid):
                    session = lookup(journal, sid)
                return stop(journal, session) if action == 'stop' else refresh(journal, session)
        case ['stop-paperclip', sid, run_id]:
            return stop_paperclip_run(sid, run_id)
        case ['paperclip-maintenance', action, revision]:
            from paperclip_maintenance import StaleRevision, change

            try:
                return change(action, revision, verified_installation=require_current_installation)
            except StaleRevision as exc:
                print('DevStack executor: ' + str(exc), file=sys.stderr)
                raise SystemExit(PAPERCLIP_CAP_STALE_EXIT) from None
        case ['restore-paperclip-project-grant', project, expected]:
            import paperclip_projects as projects
            from paperclip_project_cap import StaleRevision

            try:
                cap, gate, receipt = projects.verify_restart_target(identifier(project), expected)
                return activate_paperclip_grant(project, cap['revision'], gate, cap['profile'], restart=receipt)
            except StaleRevision:
                raise SystemExit(PAPERCLIP_CAP_STALE_EXIT) from None
            except projects.Failure as exc:
                if exc.state in ('stale', 'missing', 'disabled'):
                    raise SystemExit(PAPERCLIP_CAP_STALE_EXIT) from None
                raise SessionError('Paperclip restart confirmation unavailable') from None
            except projects.ERRORS:
                raise SessionError('Paperclip restart confirmation unavailable') from None
        case ['activate-paperclip-project-grant', project, revision, admission_revision, profile]:
            from paperclip_project_cap import StaleRevision

            try:
                return activate_paperclip_grant(project, revision, admission_revision, profile)
            except StaleRevision as exc:
                print('DevStack executor: ' + str(exc), file=sys.stderr)
                raise SystemExit(PAPERCLIP_CAP_STALE_EXIT) from None
        case ['set-paperclip-project-cap', project, revision, profile, *selection]:
            from paperclip_project_cap import StaleRevision, set_cap

            services = None
            if selection:
                if len(selection) != 2 or selection[0] != '--services':
                    raise SessionError('Expected --services with the approved comma-separated selection')
                services = selection[1].split(',') if selection[1] else []
            with update_read_lock(), registry_lock():
                require_current_installation()
                try:
                    receipt = set_cap(project, revision, profile, services=services)
                    if services is not None:
                        receipt['cap']['services'] = services
                    return receipt
                except StaleRevision as exc:
                    print('DevStack executor: ' + str(exc), file=sys.stderr)
                    raise SystemExit(PAPERCLIP_CAP_STALE_EXIT) from None
        case ['launch', sid, nonce]:
            close_inherited_fds()
            with ExitStack() as resources:
                with registry_lock():
                    require_current_installation()
                    journal = Journal()
                    prepared = launch(journal, lookup(journal, sid), nonce, resources)
                # The grant recheck needs this same registry lock before it
                # sends the lease release byte. The new workload must wait here.
                if prepared is not None:
                    prepared()
        case _:
            raise SessionError('Expected a supported controller command with exact arguments')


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
