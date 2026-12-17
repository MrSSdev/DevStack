"""Sanitized administrator operations for the installed PC-01 pilot."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from heapq import nlargest
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import time

import paperclip_pc01 as pc01
import paperclip_maintenance as admission
import project_executor_sessions as sessions
from project_isolation_preflight import REGISTRY, SLUG, protected_control, protected_parents, read_control_json
from project_registered_executor import ready_laravel_checkout
from project_pilot import registered

AUTH_MODE = Path('/etc/devstack/auth.mode')
TARGET_FIELDS = {'project_id', 'session_id', 'run_id'}
CAP_FIELDS = {'project_id', 'profile', 'previous_revision'}
CAP_PROFILES = ('none', 'read-only', 'developer')
SERVICES = ('browser', 'private_mail')
VERIFY_CHECKOUT = '''
import sys
sys.dont_write_bytecode = True
sys.pycache_prefix = '/dev/null'
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as sessions
sessions.check_installation()
from paperclip_admin import hot_records
sid, run_id, invocation = sys.argv[1:]
entry = hot_records()[sid]
worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
marker = sessions.paperclip_run(worker)
if not marker or marker['run_id'] != run_id or entry['invocation'] != invocation:
    raise SystemExit(2)
sessions.verified_binding(worker, expected_binding=entry['binding'], live=True)
'''


def require_admin_mode():
    # PHP checks the password-bound session. The private socket additionally
    # refuses these operations if the installed policy permits passwordless use.
    try:
        protected_parents(AUTH_MODE)
        protected_control(AUTH_MODE, directory=False)
        if AUTH_MODE.read_text().strip() == 'required':
            return
    except (OSError, ValueError):
        pass
    raise ValueError('Paperclip requires administrator password authentication')


# Only this separately enrolled root-owned launcher may touch the fixed
# Paperclip owner's credential. It drops to Paperclip's service identity
# before loading any application code. The enrollment is read-only on a
# private descriptor because /etc/devstack is not traversable by Paperclip.
RECOVERY_LAUNCHER = Path('/opt/devstack/paperclip-native/recover-owner')
RECOVERY_ENROLLMENT = Path('/etc/devstack/paperclip-owner-recovery.json')
# Leave the systemd-owned job and ExecStopPost independent of the client.
# The PHP recovery RPC also allows for the preceding 4-second verifier.
RECOVERY_TIMEOUT = 45
RECOVERY_PROBE_TIMEOUT = 3
RECOVERY_PROBE_SECONDS = 30
RECOVERY_REPLY_BYTES = 64
_recovery_probe = (None, False)
RECOVERY_OWNER_ID = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
RECOVERY_DOMAIN_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z')
RECOVERY_EMAIL_LOCAL = re.compile(r'[a-z0-9_+%-]+(?:\.[a-z0-9_+%-]+)*\Z')


# The PHP endpoint verifies freshness first. The privileged socket repeats
# that proof independently because being devstackweb is not such evidence.
# Reuse the installed PHP verifier and throttle implementation, against a
# root-owned timestamp file (never open the web UID's writable throttle as
# root). The candidate is read only from its private anonymous stdin.
RECOVERY_PHP = Path('/usr/bin/php8.5')
# Core staging flattens backend/security.php into the installation root.
RECOVERY_SECURITY = Path('/opt/devstack/security.php')
RECOVERY_ROOT_LIMIT = Path('/var/lib/devstack/paperclip-owner-recovery-attempts.json')
RECOVERY_VERIFIER = '''
umask(0077);
require $argv[1];
$limit = '/var/lib/devstack/paperclip-owner-recovery-attempts.json';
if (!devstack_login_limit(reserve: true, path: $limit)) exit(3);
$password = stream_get_contents(STDIN, 301);
if (!is_string($password) || strlen($password) > 300 || !devstack_password_valid($password)) exit(2);
devstack_login_limit(reset: true, path: $limit);
exit(0);
'''


def recovery_verifier_available():
    for path in (RECOVERY_PHP, RECOVERY_SECURITY):
        protected_parents(path)
        protected_control(path, directory=False)
    sessions.private_directory(RECOVERY_ROOT_LIMIT.parent)
    try:
        fd = sessions.private_file(RECOVERY_ROOT_LIMIT, 4096)
    except FileNotFoundError:
        pass
    else:
        os.close(fd)


def verify_recovery_password(password):
    recovery_verifier_available()
    result = subprocess.run([str(RECOVERY_PHP), '-n', '-r', RECOVERY_VERIFIER, '--', str(RECOVERY_SECURITY)],
                            input=password,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd='/',
                            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, timeout=4, check=False)
    return {0: 'confirmed', 2: 'fresh-auth-required', 3: 'throttled'}.get(result.returncode, 'unconfirmed')


@contextmanager
def enrolled_recovery():
    protected_parents(RECOVERY_LAUNCHER)
    info = RECOVERY_LAUNCHER.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_gid or info.st_nlink != 1
            or info.st_mode & (0o7022) or not info.st_mode & stat.S_IXUSR
            or not 0 < info.st_size <= 65536):
        raise ValueError('Paperclip owner recovery unavailable')
    protected_parents(RECOVERY_ENROLLMENT)
    fd = sessions.private_file(RECOVERY_ENROLLMENT, 4096)
    try:
        enrollment = pc01.json_object(os.read(fd, 4096))
        if (set(enrollment) != {'owner_user_id'} or not isinstance(enrollment['owner_user_id'], str)
                or RECOVERY_OWNER_ID.fullmatch(enrollment['owner_user_id']) is None):
            raise ValueError('Paperclip owner recovery unavailable')
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd
    finally:
        os.close(fd)


def helper_environment(enrollment_fd):
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8',
            'DEVSTACK_OWNER_RECOVERY_ENROLLMENT_FD': str(enrollment_fd)}


def recovery_client_stop(child):
    if child.poll() is not None:
        return
    # The installed launcher delegates changes/restoration to a systemd-owned
    # job with ExecStopPost. Terminate only this attached client, never its
    # process group or systemd unit; an ambiguous result is not a failure claim.
    try:
        child.terminate()
        child.wait(timeout=1)
    except subprocess.TimeoutExpired:
        child.kill()
    except ProcessLookupError:
        pass


def owner_recovery_available():
    # The ordinary panel refresh samples a bounded topology probe at most
    # once per short interval. New/replaced root artifacts invalidate it.
    global _recovery_probe
    try:
        recovery_verifier_available()
        with enrolled_recovery() as enrollment_fd:
            key = (int(time.monotonic() // RECOVERY_PROBE_SECONDS),) + tuple(
                (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
                for info in (RECOVERY_LAUNCHER.lstat(), os.fstat(enrollment_fd)))
            if _recovery_probe[0] == key:
                return _recovery_probe[1]
            # A separately executed probe does not inherit devstackd's Python
            # flags. Keep its imports out of the protected Core code tree.
            python = Path('/usr/bin/python3')
            protected_parents(python)
            interpreter = python.resolve(strict=True)
            protected_parents(interpreter)
            protected_control(interpreter, directory=False)
            command = [str(interpreter), '-I', '-S', '-B', '-X', 'pycache_prefix=/dev/null',
                       str(RECOVERY_LAUNCHER), '--probe']
            with subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd='/',
                                  env=helper_environment(enrollment_fd), pass_fds=(enrollment_fd,)) as child:
                try:
                    available = recovery_exchange(child, None, b'{"state":"available"}\n', RECOVERY_PROBE_TIMEOUT)
                finally:
                    recovery_client_stop(child)
            _recovery_probe = (key, available)
            return available
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def recovery_credentials(data):
    if set(data) != {'email', 'new_password'}:
        raise ValueError('Invalid Paperclip owner recovery input')
    email, password = data['email'], data['new_password']
    if not isinstance(email, str) or not 0 < len(email) <= 254 or not email.isascii() or email.count('@') != 1:
        raise ValueError('Invalid Paperclip owner recovery input')
    local, domain = email.split('@')
    labels = domain.split('.')
    if (not 1 <= len(local) <= 64 or RECOVERY_EMAIL_LOCAL.fullmatch(local) is None
            or len(labels) < 2 or not all(RECOVERY_DOMAIN_LABEL.fullmatch(label) for label in labels)):
        raise ValueError('Invalid Paperclip owner recovery input')
    if (not isinstance(password, str) or not 1 <= len(password) <= 128
            or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in password)
            or not 8 <= sum(1 + (ord(char) > 0xFFFF) for char in password) <= 128):
        raise ValueError('Invalid Paperclip owner recovery input')
    return {'email': email, 'new_password': password}


def recovery_exchange(child, payload, expected, timeout):
    # The complete bounded input fits into a single pipe write. Cap output
    # before reading it; exceptions and stdout are never relayed or logged.
    if payload is not None:
        if child.stdin.write(payload) != len(payload):
            return False
        child.stdin.close()
    deadline = time.monotonic() + timeout
    reply = b''
    while len(reply) <= RECOVERY_REPLY_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]:
            return False
        chunk = os.read(child.stdout.fileno(), RECOVERY_REPLY_BYTES + 1 - len(reply))
        if not chunk:
            return (child.wait(timeout=max(0.001, deadline - time.monotonic())) == 0
                    and reply == expected)
        reply += chunk
    return False


def recover_owner(data):
    require_admin_mode()
    if set(data) != {'devstack_password', 'email', 'new_password'} or not isinstance(data['devstack_password'], str):
        raise ValueError('Invalid Paperclip owner recovery input')
    current_password = data['devstack_password'].encode()
    if not 0 < len(current_password) <= 300:
        raise ValueError('Invalid Paperclip owner recovery input')
    credentials = recovery_credentials({key: data[key] for key in ('email', 'new_password')})
    try:
        with enrolled_recovery() as enrollment_fd:
            proof = verify_recovery_password(current_password)
            if proof != 'confirmed':
                return {'state': proof}
            require_admin_mode()
            # No shell, PATH selection, inherited caller environment, or
            # credentials in arguments. Only the installed launcher receives
            # the request via anonymous stdin.
            args = [str(RECOVERY_LAUNCHER)]
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, cwd='/',
                                  env=helper_environment(enrollment_fd),
                                  pass_fds=(enrollment_fd,)) as child:
                try:
                    if recovery_exchange(child, sessions.encoded(credentials), b'{"state":"confirmed"}\n', RECOVERY_TIMEOUT):
                        return {'state': 'confirmed'}
                finally:
                    recovery_client_stop(child)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        pass
    return {'state': 'unconfirmed'}


def hot_records():
    # Journal() can repair/retire durable records. The admin read must remain
    # observational. Only live records are retained in the hot journal.
    try:
        sessions.private_directory(sessions.SESSION_STATE)
        fd = sessions.private_file(sessions.SESSION_STATE / 'journal.json', sessions.MAX_JOURNAL)
    except FileNotFoundError:
        if any(sessions.read_permit(path) is not None for path in sessions.boot_receipts()):
            raise sessions.SessionError('Missing hot journal') from None
        return {}
    with os.fdopen(fd, 'rb') as stream:
        raw = json.load(stream)
    if (not isinstance(raw, dict) or type(raw.get('schema')) is not int or raw['schema'] not in (1, 2, 3)
            or not isinstance(raw.get('records'), dict) or len(raw['records']) > sessions.MAX_RESERVATIONS):
        raise sessions.SessionError('Invalid hot journal')
    for sid, record in raw['records'].items():
        sessions.validate_record(sid, record)
    return raw['records']


def pilot_policy():
    try:
        return pc01.load_policy()
    except FileNotFoundError:
        return None


def pilot_records():
    records = hot_records()
    markers = {}
    for sid, record in records.items():
        if record['request']['agent_id'] != pc01.AGENT:
            continue
        worker = sessions.DurableSession(sessions.SESSION_STATE, sid, record)
        marker = sessions.paperclip_run(worker)
        if marker is not None:
            markers[sid] = marker
    return records, markers


def interrupted_target(worker, marker):
    from paperclip_native_exec import MODE
    return (worker.entry['state'] == 'recovery_required' and marker.get('mode') == MODE
            and 'native_task_id' in marker and 'native_lease_id' in marker and 'native_owner_unit' in marker
            and sessions.native_host_state(worker.record, marker) == 'owner-lost')


def stopping_target(worker, marker):
    from paperclip_native_exec import MODE
    return (worker.entry['state'] in ('starting', 'running') and marker.get('mode') == MODE
            and marker.get('native_host_fence') is True and 'native_lease_id' in marker
            and sessions.native_host_state(worker.record, marker) == 'stopping'
            and sessions.native_lease_socket(marker) is None)


def live_worker(worker, marker, *, timeout=5):
    from paperclip_pc01 import worker_expired
    entry = worker.entry
    if entry['state'] not in ('starting', 'running') or entry['invocation'] is None:
        return False
    from paperclip_native_exec import MODE as native_exec
    state, invocation = worker.observe(timeout=timeout)
    if (state, invocation) != ('active', entry['invocation']) or not sessions.permitted(worker):
        return False
    worker.identity()
    events = (sessions.CGROUP / worker.cgroup.lstrip('/') / 'cgroup.events').read_text().splitlines()
    if 'populated 1' not in events or worker_expired(marker):
        return False
    if marker['mode'] == native_exec:
        # Exec Server speaks over stdio. The pilot's text proof never arrives.
        from paperclip_native_lifetime import verify_lifetime_owner
        if ('native_owner_unit' not in marker or sessions.native_lease_socket(marker) is None
                or sessions.native_host_state(worker.record, marker) != 'authenticated'):
            return False
        verify_lifetime_owner(marker['native_owner_unit'], marker['native_owner_invocation'])
        return True
    return worker.proof() == 'ready'


def cap_controller():
    try:
        import paperclip_project_cap
    except ModuleNotFoundError as exc:
        if exc.name != 'paperclip_project_cap':
            raise
        return None
    return paperclip_project_cap


def service_supported(caps, service, policy, spec, account, browser_available):
    try:
        if service in SERVICES and caps.native_workspace_policy(policy) is True:
            with caps.dependency_tools():
                if service == 'browser':
                    return browser_available
                from project_workspace import private_mail_files
                return bool(private_mail_files())
        if service == 'dependencies':
            if 'codex_subscription' in policy:
                return False
            with caps.dependency_tools():
                return True
        if service == 'mariadb':
            return spec.get('isolated_database') is True and 'codex_subscription' not in policy
        if service == 'browser':
            return browser_available and caps.fixed_browser_checkout(spec, account)
        return caps.mail_enrolled(policy, spec)
    except sessions.ERRORS:
        return None


def observe_projects(view, policy, caps, browser_available=False):
    rows, caps_by_project = [], {}
    if policy is not None:
        for remote, project in sorted(policy['projects'].items(), key=lambda pair: pair[1]):
            try:
                spec, _, account = registered(None, project_id=project)
                if not spec['isolated']:
                    continue
            except sessions.ERRORS:
                continue
            row = {'project_id': project, 'name': spec['slug'], 'cap': None,
                   'access': {'state': 'unknown'}, 'set_cap_profiles': []}
            if 'native_environment_id' in policy:
                row['paperclip_company_id'] = pc01.project_company(policy, remote)
            services = (*SERVICES, 'mariadb') if spec.get('isolated_database') is True else SERVICES
            if caps is not None and 'codex_subscription' not in policy:
                services = (*services, 'dependencies')
                if caps.native_workspace_policy(policy) is True:
                    row['native_workspace'] = True
            for service in services:
                row[service] = {'consent': 'unknown', 'effective': 'unknown', 'supported': None, 'set_consent': []}
            rows.append(row)
            if caps is None:
                continue
            try:
                binding = caps.project_binding(project, policy)
                caps.require_project(project, binding, allow_previous=False)
                saved, intent = caps.records(project)
                cap = caps.snapshot(project, saved, intent, binding)
            except sessions.ERRORS:
                continue
            caps_by_project[project] = cap
            selection = cap.get('services', [])
            row['cap'] = {'profile': cap['profile'], 'revision': cap['revision'], 'services': selection}
            recovery = set()
            if intent is None:
                row['set_cap_profiles'] = list(CAP_PROFILES)
            else:
                row['access'] = {'state': 'recovery_required'}
                after = intent['after']
                if not caps.needs_service_selection(intent, binding):
                    row['set_cap_profiles'] = [after['profile'] if after['binding'] == binding else 'none']
                elif after['binding'] == binding and after['profile'] == 'developer':
                    recovery = set(intent['before']['services']) ^ set(after['services'])
            for service in services:
                allowed = service in selection
                supported = service_supported(caps, service, policy, spec, account, browser_available)
                state = {'consent': 'on' if allowed else 'off', 'effective': 'unknown',
                         'supported': supported, 'set_consent': []}
                if cap['profile'] == 'developer':
                    compatible = (row.get('native_workspace') or not selection
                                  or (selection[0] in SERVICES) == (service in SERVICES))
                    if intent is None and (allowed or supported is True and compatible):
                        state['set_consent'] = ['off' if allowed else 'on']
                    elif recovery == {service}:
                        if service not in after['services']:
                            state['set_consent'] = ['off']
                        elif supported is True:
                            state['set_consent'] = ['on']
                row[service] = state
    view['projects'] = rows
    view['capabilities']['project_profile_write'] = any(row['set_cap_profiles'] for row in rows)
    view['capabilities']['revoke_and_drain'] = any('none' in row['set_cap_profiles'] for row in rows)
    return caps_by_project


def recheck_bound_worker(worker, marker, deadline):
    # The parent holds the registry lock. Bound the read-only checkout
    # verifier as a whole and resample this exact worker after it exits.
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        checked = sessions.run(['/usr/bin/python3', '-I', '-S', '-c', VERIFY_CHECKOUT,
                                worker.session_id, marker['run_id'], worker.entry['invocation']],
                               timeout=min(remaining, 1.7))
        remaining = deadline - time.monotonic()
        return (checked.returncode == 0 and remaining > 0
                and live_worker(worker, marker, timeout=min(remaining, 0.8)))
    except sessions.ERRORS:
        return False


def verified_profiles(active, records, markers, caps_by_project, caps, deadline):
    verified = {}
    for run in active:
        if run['state'] != 'running':
            continue
        project, sid, profile = run['project_id'], run['session_id'], run['profile']
        marker, cap = markers[sid], caps_by_project.get(project)
        if project is None and marker.get('native_chat') and caps:
            cap = caps.read(None)
        binding, revision = marker.get('paperclip_binding'), marker.get('cap_revision')
        service = sessions.worker_service(records[sid], marker['mode'])
        worker = sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid])
        cap_matches = (cap is not None and binding is not None and revision is not None
                and records[sid].get('paperclip_binding') == binding
                and caps.allows(cap, profile, revision=revision, binding=binding, service=service))
        needs_browser = service == 'browser' or isinstance(service, tuple) and 'browser' in service
        if (cap_matches and recheck_bound_worker(worker, marker, deadline)
                and (not needs_browser or browser_companion(worker, deadline))):
            from paperclip_native_exec import MODE as native_exec
            verified[sid] = profile
            if marker['mode'] == native_exec:
                run['executor'] = 'native_runner'
    return verified


def browser_companion(worker, deadline):
    from project_browser import companion_ready

    remaining = deadline - time.monotonic()
    if remaining <= 0 or 'browser' not in (worker.entry['binding'] or {}).get('services', []):
        return False
    group = sessions.CGROUP / 'system.slice' / (sessions.BROWSER_PREFIX + worker.session_id + '.service')
    try:
        return (companion_ready(worker, timeout=min(remaining, 0.8))
                and 'populated 1' in (group / 'cgroup.events').read_text().splitlines())
    except sessions.ERRORS:
        return False


def native_mail_listening(process, deadline):
    # Match both loopback listeners to the same executable in the worker
    # cgroup. Read kernel metadata only, without contacting either endpoint.
    if (process / 'ns/net').samefile('/proc/self/ns/net'):
        return False
    wanted = {f'0100007F:{port:04X}' for port in (1025, 8025)}
    listeners = {}
    with (process / 'net/tcp').open(encoding='ascii') as table:
        for fields in map(str.split, table):
            if time.monotonic() >= deadline:
                return False
            if len(fields) >= 10 and fields[3] == '0A' and fields[1] in wanted:
                listeners[fields[9]] = fields[1]
    if set(listeners.values()) != wanted:
        return False
    for fd in (process / 'fd').iterdir():
        if time.monotonic() >= deadline:
            return False
        try:
            info = fd.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISSOCK(info.st_mode):
            wanted.discard(listeners.get(str(info.st_ino)))
            if not wanted:
                return True
    return False


def mail_capture_live(worker, deadline, *, native=False):
    from project_workspace import private_mail_files

    services = (worker.entry['binding'] or {}).get('services', [])
    if time.monotonic() >= deadline or 'private_mail' not in services:
        return False
    try:
        software = private_mail_files()
        if not software:
            return False
        if not native:
            if services != ['private_mail']:
                return False
            fd = sessions.private_file(worker.output, 65536)
            with os.fdopen(fd, 'rb') as stream:
                proof = stream.read(1025).splitlines()
            if len(proof) != 2 or proof[1] != b'{"schema":"devstack-paperclip-mail-v1","message":true}':
                return False
        group = sessions.CGROUP / worker.cgroup.lstrip('/') / 'cgroup.procs'
        processes = group.read_text().splitlines()
        for pid in processes:
            if not pid.isdecimal() or time.monotonic() >= deadline:
                return False
            try:
                process = Path('/proc', pid)
                if (software[0].samefile(process / 'exe')
                        and (not native or native_mail_listening(process, deadline))):
                    return (pid in group.read_text().splitlines() and software[0].samefile(process / 'exe')
                            and time.monotonic() < deadline)
            except FileNotFoundError:
                continue
    except sessions.ERRORS:
        return False
    return False


def native_grant_status(project, profile, binding, records, markers, services):
    """Observe the permit only; this does not assert that a run can start."""
    from paperclip_native_owner import CONFIG as NATIVE_CONFIG
    from paperclip_project_cap import NATIVE_SELECTIONS

    try:
        protected_parents(NATIVE_CONFIG)
        protected_control(NATIVE_CONFIG, directory=False)
        rows = [(sid, entry) for sid, entry in records.items()
                if entry['state'] not in sessions.TERMINAL and
                (entry['request']['agent_id'], entry['request']['project_id']) == (pc01.AGENT, project)]
        permit = sessions.read_permit(sessions.permit_path(project, pc01.AGENT))
        if not rows and permit is None:
            return 'inactive'
        if len(rows) == 1 and permit is not None:
            sid, entry = rows[0]
            worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            if sid in markers:
                if (entry['state'] not in ('starting', 'running') or markers[sid].get('paperclip_binding') != binding
                        or not live_worker(worker, markers[sid], timeout=.5)):
                    return 'unknown'
            elif entry['state'] != 'authorized':
                return 'unknown'
            saved = (entry['binding'] or {})
            old_profile = entry['request']['profile']
            previous = saved.get('services', [] if old_profile == 'read-only' else None)
            if (saved.get('boot') == sessions.current_boot_id() and previous in NATIVE_SELECTIONS
                    and entry.get('paperclip_binding') == binding and sessions.permitted(worker)):
                return 'authorized' if old_profile == profile and previous == services else 'inactive'
    except sessions.ERRORS:
        return None
    return 'unknown'


def mapping_eligible(record, project, slug):
    if (not isinstance(record, dict) or record.get('project_id') != project
            or record.get('isolation_id') != project or record.get('isolation_publish_pending')):
        return False
    if 'isolated_database_owner' not in record:
        return ready_laravel_checkout(record) and not record.get('database')
    try:
        owner = sessions.installed_core()._registered_isolated_database(slug, project_id=project)
        return owner['reservation_id'] == record['isolated_database_owner']
    except sessions.ERRORS:
        return False


def mapping_revision(policy, fence):
    return sha256(sessions.encoded([policy['config_stamp'], fence['revision']])).hexdigest()


def mapping_locks(policy, caps, locals_to_check):
    # An edit cannot interleave with a partially committed cap change. Only
    # native idle authorizations for unchanged, still bound pairs may survive.
    native = caps.native_workspace_policy(policy) is True
    blocked = set()
    for local in locals_to_check:
        current, intent = caps.records(local)
        if intent is not None:
            return True, set()
        if current['profile'] != 'none':
            blocked.add(local)
    records = None
    for path in sessions.boot_receipts():
        if path.suffix != '.permit':
            continue
        entry = sessions.read_permit(path)
        if entry and entry['request']['agent_id'] == pc01.AGENT:
            local = entry['request']['project_id']
            if local not in policy['projects'].values():
                return True, set()
            # A returned grant retains the same permit inode, which may
            # describe its last start. Only the journal knows it is idle.
            if records is None:
                records, markers = pilot_records()
            sid = entry['request']['session_id']
            idle = records.get(sid)
            if (not idle or idle['state'] != 'authorized' or sid in markers
                    or not sessions.permitted(sessions.DurableSession(sessions.SESSION_STATE, sid, idle))):
                return True, set()
            blocked.add(local)
    return bool(blocked and not native), blocked


def mapping_view(policy, fence, caps):
    if not policy or 'codex_subscription' in policy or fence['mode'] != 'off':
        return None
    bindings = {local: remote for remote, local in policy['projects'].items()}
    projects = []
    for slug, record in sorted(read_control_json(REGISTRY).items()):
        if not SLUG.fullmatch(slug) or not isinstance(record, dict):
            continue
        try:
            local = sessions.identifier(record.get('project_id'))
        except ValueError:
            continue
        if local in bindings or mapping_eligible(record, local, slug):
            remote = bindings.get(local)
            row = {'project_id': local, 'name': slug, 'paperclip_project_id': remote}
            if 'native_environment_id' in policy and (remote or policy['company_id'] is not None):
                row['paperclip_company_id'] = pc01.project_company(policy, remote) if remote else policy['company_id']
            projects.append(row)
    all_blocked, blocked = mapping_locks(policy, caps, bindings)
    for row in projects:
        if row['project_id'] in blocked:
            row['needs_revoke'] = True
    return {'revision': mapping_revision(policy, fence), 'projects': projects, 'needs_revoke': all_blocked}


def owner_settled():
    from paperclip_native_owner import RUNTIME, SECONDARY, native_resources_present, native_task_resources_present

    found = set()
    for path in (RUNTIME, SECONDARY):
        protected_parents(path)
        try:
            protected_control(path, directory=True)
        except FileNotFoundError:
            continue
        found.add(path)
        busy = native_resources_present() if path == RUNTIME else native_task_resources_present(path)
        if busy:
            return False
    if not found:  # systemd has not created either runtime this boot.
        return True
    if RUNTIME not in found:
        return False
    if SECONDARY not in found:
        from paperclip_native_owner import enrolled_settings
        return 'second_runner_user' not in enrolled_settings()
    return True


def save_native_policy(policy, fence, raw, journal=None):
    """Under both locks, preserve project grants and verify the replacement."""
    payload = sessions.encoded(raw)
    if len(payload) > 4096:
        return 'blocked'
    if pilot_policy() != policy or admission.read() != fence:
        return 'stale'
    # The caller checked inventory. A finished conversation can leave an
    # idle reusable permit bound to the entire old policy stamp. Retire only
    # that idle session. Never change the admission fence or a project permit.
    if journal is not None:
        path = sessions.permit_path(None, pc01.AGENT)
        permit = sessions.read_permit(path)
        if permit is not None:
            if not owner_settled():
                return 'blocked'
            session = sessions.lookup(journal, permit['request']['session_id'])
            if (session.request()['project_id'] is not None or session.entry['state'] != 'authorized'
                    or not sessions.permitted(session) or sessions.paperclip_run(session) is not None):
                return 'blocked'
            if sessions.stop(journal, session, 'revoked')['state'] != 'finished':
                return 'unconfirmed'
            if sessions.read_permit(path) is not None:
                return 'unconfirmed'
            if pilot_policy() != policy or admission.read() != fence:
                return 'stale'
    sessions.replace_private(pc01.CONFIG, payload)
    saved = pc01.load_policy()
    if saved['config_stamp'] == policy['config_stamp'] or {
            key: value for key, value in saved.items() if key != 'config_stamp'} != raw:
        return 'unconfirmed'
    return 'confirmed'


def mapping(data, *, scoped=False):
    require_admin_mode()
    explicit = 'paperclip_company_id' in data
    if set(data) - {'paperclip_company_id'} != {'project_id', 'paperclip_project_id', 'previous_revision'}:
        raise ValueError('Paperclip mapping requires exact project and revision')
    project = sessions.identifier(data['project_id'])
    remote = data['paperclip_project_id']
    if remote is not None:
        pc01.uuid(remote)
    if explicit:
        if remote is None:
            raise ValueError('Paperclip organization requires a project')
        pc01.uuid(data['paperclip_company_id'])
    revision = data['previous_revision']
    if not isinstance(revision, str) or not pc01.SCOPE.fullmatch(revision):
        raise ValueError('Invalid Paperclip mapping revision')

    try:
        # Only the verified board workflow can request a scoped edit. Native
        # project revisions preserve sibling bindings under the registry lock.
        with sessions.update_read_lock(), admission.operation_lock(time.monotonic() + 4):
            policy, fence = pilot_policy(), admission.read()
            if (not policy or 'codex_subscription' in policy or
                    (scoped and ('native_environment_id' not in policy or fence['mode'] not in ('off', 'open'))) or
                    (not scoped and fence['mode'] != 'off')):
                return {'state': 'blocked'}
            if revision != mapping_revision(policy, fence):
                return {'state': 'stale'}
            bindings = policy['projects']
            previous = next((key for key, local in bindings.items() if local == project), None)
            # A policy without a default can only enroll an organization
            # through the verified board workflow. Withdrawal stays possible.
            if (explicit and 'native_environment_id' not in policy
                    or remote is not None and policy['company_id'] is None and not scoped
                    or remote is not None and not explicit and 'project_companies' in policy):
                return {'state': 'blocked'}
            company = data.get('paperclip_company_id', policy['company_id'])
            receipt = {'state': 'confirmed', 'project_id': project, 'paperclip_project_id': remote}
            if explicit:
                receipt['paperclip_company_id'] = company
            if remote is not None:
                if remote in bindings and bindings[remote] != project:
                    return {'state': 'duplicate'}
                spec, registered_id, _ = registered(None, project_id=project)
                record = read_control_json(REGISTRY)[spec['slug']]
                if (registered_id != project or not spec['isolated']
                        or not mapping_eligible(record, project, spec['slug'])):
                    return {'state': 'blocked'}
            elif previous is None:
                return {'state': 'stale'}
            caps = cap_controller()
            if caps is None:
                return {'state': 'blocked'}
            journal = sessions.Journal(recover=False)
            running = admission.inventory(journal)
            if scoped:
                # Projectless Chat still depends on the whole policy stamp.
                # Only a proven idle Chat permit can be retired at commit.
                current, pending = caps.records(project)
                if (not caps.native_workspace_policy(policy) or pending or current['profile'] != 'none'
                        or any(run['project_id'] in (None, project) for run in running)
                        or sessions.read_permit(sessions.permit_path(project, pc01.AGENT)) is not None):
                    return {'state': 'blocked'}
            else:
                all_blocked, blocked = mapping_locks(policy, caps, {*bindings.values(), project})
                if running or all_blocked or project in blocked:
                    return {'state': 'blocked'}

            if previous == remote and pc01.project_company(policy, remote) == company:
                # A previous rename could have succeeded before fsync failed.
                sessions.sync_directory(pc01.CONFIG.parent)
                return receipt

            changed = {key: value for key, value in bindings.items() if key != previous}
            if remote is not None:
                changed[remote] = project
            raw = {key: value for key, value in policy.items() if key != 'config_stamp'}
            raw['projects'] = changed
            if caps.native_workspace_policy(policy) is True:
                # The CAS witness is unique to this edit. For a legacy pair,
                # retaining the pre-edit stamp also preserves its original
                # binding byte for byte, without reauthorizing any grant.
                stamp = list(policy['config_stamp'])
                revisions = policy.get('project_revisions', {})
                raw['project_revisions'] = {
                    key: stamp if key == remote else revisions.get(key, stamp) for key in changed}
            if 'native_environment_id' in policy:
                companies = {key: company if key == remote else pc01.project_company(policy, key) for key in changed}
                # A local Stop may precede the owner's final Paperclip receipt.
                # Preserve the last organization binding until settlement.
                removed = set(policy.get('project_companies', {}).values()) - set(companies.values())
                if removed - {policy['company_id']} and not owner_settled():
                    return {'state': 'blocked'}
                # Without a default, the empty explicit map is part of the
                # policy as well, including after unlinking its final project.
                if policy['company_id'] is None or any(value != policy['company_id'] for value in companies.values()):
                    raw['project_companies'] = companies
                else:
                    raw.pop('project_companies', None)
            outcome = save_native_policy(policy, fence, raw, journal if scoped else None)
            if outcome != 'confirmed':
                return {'state': outcome}
            if scoped and remote:
                receipt['cap_revision'] = caps.read(project)['revision']
            return receipt
    except sessions.ERRORS:
        return {'state': 'unconfirmed'}


def recent_settlements():
    # Explicit admin read only. Never enumerate the ledger from the live poll
    # or hold the registry lock across the directory walk.
    directory = sessions.SESSION_STATE.with_name('paperclip-pc01-runs')
    try:
        directory.lstat()
    except FileNotFoundError:
        return []
    sessions.private_directory(directory)
    until = time.monotonic() + 2

    def candidates(entries):
        for item in entries:
            if time.monotonic() >= until:
                raise sessions.SessionError('History read timed out')
            if not pc01.UUID.fullmatch(item.name):
                continue  # Subscription claims and settlement scratch are not runs.
            info = item.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise sessions.SessionError('Invalid run history')
            if info.st_size:
                yield info.st_mtime_ns, pc01.uuid(item.name)

    with os.scandir(directory) as entries:
        return nlargest(20, candidates(entries))


def session_history():
    recent = recent_settlements()
    rows = []
    with sessions.registry_lock(blocking=False):
        records, markers = pilot_records()
        retained = set()
        for sid, marker in markers.items():
            entry = records[sid]
            run = marker['run_id']
            retained.add(run)
            if entry['state'] == 'recovery_required':
                request = entry['request']
                rows.append({'project_id': request['project_id'], 'session_id': sid, 'run_id': run,
                             'profile': request['profile'], 'outcome': 'recovery_required'})
    # A confirmed historical receipt is immutable. Keep all disk syncs
    # outside the registry lock so this view cannot delay a current Stop.
    for modified, run in recent:
        if run in retained:
            continue  # Active or incompletely retired, including a late Stop.
        receipt = settlement_evidence(run)
        if receipt is None or receipt['settlement'] != 'confirmed':
            raise sessions.SessionError('Session settlement unconfirmed')
        info = pc01.ledger_path(run).lstat()
        if info.st_mtime_ns != modified:
            raise sessions.SessionError('Session history changed')
        rows.append({**{key: receipt[key] for key in ('project_id', 'session_id', 'run_id', 'profile', 'outcome')},
                     'recorded_at': modified // 1_000_000})
    return {'sessions': rows}


def idle_channel_observed():
    try:
        from paperclip_native_lifetime import recent_channel
        from paperclip_native_owner import enrolled_settings
        settings = enrolled_settings()
        owners = 2 if 'second_runner_user' in settings else 1
        return owners if recent_channel(settings['core_unit'], owners=owners) else None
    except sessions.ERRORS + (ImportError, TypeError):
        return False


def snapshot(data):
    require_admin_mode()
    if data == {'view': 'history'}:
        return session_history()
    if data.get('view') == 'settlement':
        return stop_receipt(stop_target({k: v for k, v in data.items() if k != 'view'}), pending=True)
    if data:
        raise ValueError('Paperclip state does not accept parameters')
    view = {
        'integration': {'state': 'unknown'},
        'admission': {'mode': 'unknown'},
        'projects': [],
        'active': {'state': 'unknown'},
        'default_project_access': 'none',
        'executors': {'model_free': 'unknown', 'qwen': 'unknown', 'codex': 'unknown'},
        'capabilities': {'stop_exact_run': False, 'project_profile_write': False,
                         'revoke_and_drain': False, 'emergency_stop': False, 'services_write': False},
    }
    if owner_recovery_available() is True:
        view['owner_recovery_available'] = True
    try:
        caps = cap_controller()
        policy = pilot_policy()
        browser_available = bool(caps and policy and (policy.get('browser_issue_ids')
                                 or caps.native_workspace_policy(policy) is True) and caps.browser_runtime_available(policy))
        with sessions.registry_lock(blocking=False):
            if policy != pilot_policy():
                return view
            fence = admission.read()
            records, markers = pilot_records()
            mode = fence['mode']
            action = ('enable' if mode == 'off' and policy else
                      'disable' if mode == 'draining' or mode == 'open' and (policy or markers) else None)
            view['admission'] = {'mode': mode, 'revision': fence['revision'], 'action': action}
            view['capabilities']['emergency_stop'] = action == 'disable'
            observe_projects(view, policy, caps, browser_available)

        # Do not hold the admission lock while querying systemd. Recheck the
        # exact snapshot before reporting observations made outside that lock.
        resources = sessions.resource_units()
        tracked = {prefix + sid + '.service' for sid in records
                   for prefix in (sessions.UNIT_PREFIX, sessions.BROWSER_PREFIX)}
        if resources - tracked:
            return view
        if len(markers) > sessions.MAX_LIVE:
            return view
        deadline = time.monotonic() + 8
        active = []
        for sid, entry in records.items():
            request = entry['request']
            if request['agent_id'] != pc01.AGENT:
                continue
            marker = markers.get(sid)
            if marker is None:
                if (entry['state'] not in sessions.TERMINAL | {'authorized', 'reserved'}
                        or any(prefix + sid + '.service' in resources
                               for prefix in (sessions.UNIT_PREFIX, sessions.BROWSER_PREFIX))):
                    return view
                continue
            worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            if time.monotonic() >= deadline:
                return view
            if interrupted_target(worker, marker):
                state = 'recovery_required'
            elif stopping_target(worker, marker):
                state = 'stopping'
            elif live_worker(worker, marker):
                state = 'running'
            else:
                return view
            active.append({'project_id': request['project_id'], 'session_id': sid,
                           'run_id': marker['run_id'], 'state': state, 'can_stop': state != 'stopping',
                           'profile': request['profile']})

        channel = (mode == 'open' and policy and 'native_environment_id' in policy
                   and idle_channel_observed())
        with sessions.registry_lock(blocking=False):
            current_policy = pilot_policy()
            if fence != admission.read():
                view['admission'] = {'mode': 'unknown'}
                view['capabilities']['emergency_stop'] = False
                return view
            current_caps = observe_projects(view, current_policy, caps, browser_available and policy == current_policy)
            if (policy != current_policy or (records, markers) != pilot_records()
                    or any(not interrupted_target(sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid]), marker)
                           if records[sid]['state'] == 'recovery_required' else pc01.worker_expired(marker)
                           for sid, marker in markers.items())):
                return view
            for run in active:
                sid = run['session_id']
                worker = sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid])
                if stopping_target(worker, markers[sid]) != (run['state'] == 'stopping'):
                    return view
            verified = verified_profiles(active, records, markers, current_caps, caps,
                                         min(deadline, time.monotonic() + 2.5))
            if current_policy != pilot_policy():
                return view
            if caps and mode == 'off' and not active:
                try:
                    view['mapping'] = mapping_view(current_policy, fence, caps)
                except sessions.ERRORS:
                    pass
            for row in view['projects']:
                native_cap = current_caps.get(row['project_id'])
                if (fence['mode'] == 'open' and current_policy and 'codex_subscription' not in current_policy
                        and native_cap and not native_cap['draining'] and native_cap['profile'] in sessions.AGENT_PROFILES):
                    activation = native_grant_status(row['project_id'], native_cap['profile'], native_cap['binding'],
                                                     records, markers, caps.native_services(native_cap))
                    if activation is not None:
                        row['native_grant'] = activation
                runs = [run for run in active if run['project_id'] == row['project_id']]
                profiles = {run['profile'] for run in runs}
                exact = all(run['session_id'] in verified for run in runs)
                if len(profiles) == 1 and exact:
                    row['access'] = {'state': 'confirmed', 'profile': profiles.pop()}
                cap = current_caps.get(row['project_id'])
                if cap is not None and exact and not cap['draining']:
                    def using(service):
                        return any(service in (records[run['session_id']].get('binding') or {}).get('services', [])
                                   for run in runs)
                    browser = (any(markers[run['session_id']]['mode'] == pc01.BROWSER_MODE for run in runs)
                               or row.get('native_workspace') and using('browser'))
                    companion = any(sessions.BROWSER_PREFIX + run['session_id'] + '.service' in resources for run in runs)
                    if 'dependencies' in row and not runs:
                        row['dependencies']['effective'] = 'inactive'
                    if 'mariadb' in row and not runs:
                        row['mariadb']['effective'] = 'inactive'
                    if browser or not companion:
                        row['browser']['effective'] = 'active' if browser else 'inactive'
                    from paperclip_native_exec import MODE as native_exec
                    mail = [run['session_id'] for run in runs
                            if markers[run['session_id']]['mode'] == pc01.MAIL_MODE
                            or (row.get('native_workspace') and markers[run['session_id']]['mode'] in (native_exec, pc01.QWEN_MODE)
                                and 'private_mail' in (records[run['session_id']].get('binding') or {}).get('services', []))]
                    if not mail and not (row.get('native_workspace') and using('private_mail')):
                        row['private_mail']['effective'] = 'inactive'
                    elif any(mail_capture_live(sessions.DurableSession(sessions.SESSION_STATE, sid, records[sid]),
                                               deadline, native=markers[sid]['mode'] in (native_exec, pc01.QWEN_MODE)) for sid in mail):
                        row['private_mail']['effective'] = 'active'
            if active and len(verified) == len(active):
                view['integration'] = {'state': 'verified'}
                if any(markers[run['session_id']]['mode'] in ('probe', 'late-write', *pc01.SERVICE_WORKLOADS)
                       for run in active):
                    view['executors']['model_free'] = 'verified'
        if channel:
            # Informational only. Never authorize an action or infer readiness from this.
            view['integration']['channels'] = channel
            if not active:
                view['integration']['channel'] = 'recent'
        view['active'] = {'state': 'confirmed', 'runs': active}
        view['capabilities']['stop_exact_run'] = any(run['can_stop'] for run in active)
        if not active and (policy is None or mode == 'off'):
            view['integration'] = {'state': 'blocked', 'reason': 'disabled'}
            view['executors']['model_free'] = 'disabled'
    except sessions.ERRORS:
        pass
    return view


def maintenance(data):
    require_admin_mode()
    if set(data) != {'action', 'previous_revision'} or data['action'] not in ('enable', 'disable'):
        raise ValueError('Paperclip maintenance requires an action and the observed revision')
    action = data['action']
    revision = sessions.identifier(data['previous_revision'])
    unavailable = {'state': 'unconfirmed'}
    try:
        response = sessions.run(['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                                 'paperclip-maintenance', action, revision], timeout=24)
        if response.returncode == sessions.PAPERCLIP_CAP_STALE_EXIT:
            return {'state': 'stale'}
        if response.returncode or len(response.stdout) > 512:
            return unavailable
        receipt = pc01.json_object(response.stdout)
        if (set(receipt) != {'state', 'mode', 'revision'} or receipt['state'] != 'confirmed'
                or receipt['mode'] != admission.ACTIONS[action]
                or action == 'enable' and receipt['revision'] == revision):
            return unavailable
        sessions.identifier(receipt['revision'])
        return receipt
    except sessions.ERRORS:
        return unavailable


def access(data, *, bundle=False):
    require_admin_mode()
    services = data.get('services')
    explicit = 'services' in data
    activation = 'activation_revision' in data
    extra = {'services'} if explicit else {'activation_revision'} if activation else set()
    from paperclip_project_cap import SERVICE_SELECTIONS
    if (set(data) != CAP_FIELDS | extra or data['profile'] not in CAP_PROFILES
            or activation and data['profile'] not in sessions.AGENT_PROFILES
            or explicit and (data['profile'] != 'developer' or not isinstance(services, list)
                             or services not in SERVICE_SELECTIONS)):
        raise ValueError('Paperclip access requires a project, profile and previous revision')
    project = sessions.identifier(data['project_id'])
    revision = sessions.identifier(data['previous_revision'])
    activation_revision = sessions.identifier(data['activation_revision']) if activation else None
    profile = data['profile']
    unconfirmed = {'state': 'unconfirmed', 'project_id': project}
    caps = cap_controller()
    if caps is None:
        return unconfirmed
    try:
        if explicit and bundle:
            # The installed controller checks the whole ordered selection,
            # pins added services and drains withdrawn ones under its CAS lock.
            if caps.native_workspace_policy(pilot_policy() or {}) is not True:
                return unconfirmed
            before = caps.read(project).get('services', [])
        elif explicit:
            with stop_scope_lock():
                current = caps.read(project)
                if current['revision'] != revision:
                    return {'state': 'stale', 'project_id': project}
                if current['profile'] != 'developer':
                    return unconfirmed
                _, intent = caps.records(project)
                if (set(services).intersection(SERVICES) and set(services).difference(SERVICES)
                        and caps.native_workspace_policy(pilot_policy() or {}) is not True):
                    raise ValueError('Fixed services cannot be combined with native access')
                before = current.get('services', [])
                if intent is not None:
                    if (not caps.needs_service_selection(intent, current['binding'])
                            or services != intent['after']['services']):
                        return unconfirmed
                    before = intent['before']['services']
                if len(set(services) ^ set(before)) != 1:
                    return unconfirmed
                added = set(services) - set(before)
                if added:
                    policy = pilot_policy()
                    if not policy or caps.project_binding(project, policy) != current['binding']:
                        return unconfirmed
                    spec, _, account = registered(None, project_id=project)
                    service = next(iter(added))
                    browser_available = service == 'browser' and caps.browser_runtime_available(policy)
                    if service_supported(caps, service, policy, spec, account, browser_available) is not True:
                        return unconfirmed
        argv = ['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED)]
        if activation:
            argv.extend(('activate-paperclip-project-grant', project, revision,
                         activation_revision, profile))
        else:
            argv.extend(('set-paperclip-project-cap', project, revision, profile))
        if explicit:
            argv.extend(('--services', ','.join(services)))
        response = sessions.run(argv, timeout=21 if explicit else 24)
        if response.returncode == sessions.PAPERCLIP_CAP_STALE_EXIT:
            return {'state': 'stale', 'project_id': project}
        if response.returncode or len(response.stdout) > 1024:
            return unconfirmed
        result = pc01.json_object(response.stdout)
        fields = {'state', 'project_id', 'cap', 'drain'}
        if activation:
            fields.add('grant')
        if (set(result) != fields or result['state'] != 'confirmed'
                or result['project_id'] != project or result['drain'] not in ('confirmed', 'not_required')
                or activation and (result['grant'] != 'authorized' or result['drain'] != 'not_required')):
            return unconfirmed
        cap = result['cap']
        fields = {'profile', 'revision'} | ({'services'} if explicit else set())
        if (not isinstance(cap, dict) or set(cap) != fields or cap['profile'] != profile
                or activation and cap['revision'] != revision
                or explicit and (cap['services'] != services
                                 or set(before) - set(services) and result['drain'] != 'confirmed')):
            return unconfirmed
        sessions.identifier(cap['revision'])
        return result
    except sessions.ERRORS:
        return unconfirmed


@contextmanager
def stop_scope_lock():
    # A concurrent registry reader can briefly delay the scope decision. Retry
    # only the lock acquisition, before consulting or acting on any target.
    for _ in range(12):
        with ExitStack() as locks:
            try:
                locks.enter_context(sessions.registry_lock(blocking=False))
            except BlockingIOError:
                time.sleep(0.05)
            else:
                yield
                return
    raise BlockingIOError('Paperclip scope observation is busy')


def settlement_evidence(run_id):
    # Discover the stored identity from the protected run-keyed ledger,
    # then ask the controller's reader to validate the complete record.
    try:
        data = pc01.protected_bytes(pc01.ledger_path(run_id), 4096)
    except FileNotFoundError:
        return None
    if not data:
        return None
    owner = sessions.identifier(pc01.json_object(data).get('session_id'))
    entry = pc01.settlement_entry(run_id, owner)
    if entry is None:
        raise sessions.SessionError('Settlement evidence changed')
    if entry['settlement'] == 'confirmed':
        entry = pc01.read_settlement(run_id, owner)
        if entry is None:
            raise sessions.SessionError('Settlement evidence changed')
    return entry


def stop_target(data):
    if set(data) != TARGET_FIELDS:
        raise ValueError('Paperclip Stop requires the exact project, session and run')
    project = None if data['project_id'] is None else sessions.identifier(data['project_id'])
    sid = sessions.identifier(data['session_id'])
    run_id = pc01.uuid(data['run_id'])
    return {'project_id': project, 'session_id': sid, 'run_id': run_id}


def stop_receipt(target, *, pending):
    # Read only the immutable, confirmed result. A successor can already own
    # the session, so never consult its current marker or send another Stop.
    receipt = pc01.read_settlement(target['run_id'], target['session_id'])
    if receipt is not None and all(receipt[key] == value for key, value in target.items()):
        return {**target, 'settlement': 'confirmed', 'outcome': receipt['outcome']}
    reason = 'stale' if receipt is not None else 'pending' if pending else 'unavailable'
    return {**target, 'settlement': 'unconfirmed', 'outcome': None, 'reason': reason}


def stop(data):
    require_admin_mode()
    target = stop_target(data)
    project, sid, run_id = target['project_id'], target['session_id'], target['run_id']
    stale = {**target, 'settlement': 'unconfirmed', 'outcome': None, 'reason': 'stale'}
    unavailable = {**stale, 'reason': 'unavailable'}
    try:
        with stop_scope_lock():
            evidence = settlement_evidence(run_id)
            if evidence is not None and evidence['settlement'] == 'confirmed':
                if any(evidence[key] != value for key, value in target.items()):
                    return stale
                return {**target, 'settlement': 'confirmed', 'outcome': evidence['outcome']}
            if evidence is not None and any(evidence[key] != value for key, value in target.items()):
                return unavailable
            entry = hot_records().get(sid)
            if (entry is None or entry['request']['agent_id'] != pc01.AGENT
                    or entry['request']['project_id'] != project):
                return unavailable if evidence is not None else stale
            worker = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            marker = sessions.paperclip_run(worker)
            if marker is None or marker['run_id'] != run_id:
                return unavailable if evidence is not None else stale

        # Only the installed controller performs settlement. It rechecks the
        # exact run before acting, even when this session has a successor.
        try:
            sessions.run(['/usr/bin/python3', '-I', '-S', str(sessions.INSTALLED),
                          'stop-paperclip', sid, run_id], timeout=24)
        except sessions.ERRORS:
            pass
        return stop_receipt(target, pending='native_task_id' in marker)
    except sessions.ERRORS:
        return unavailable
