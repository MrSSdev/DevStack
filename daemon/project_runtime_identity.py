"""Runtime account allocation and verification for disposable CI fixtures.

The registration identifier is independent of model, agent, slug and UID.
The protected record is an allocation journal, not a permission grant.
No production enrollment, account adoption, automatic removal or UID
recycling is implemented here.
"""
from __future__ import annotations

import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tempfile

PROJECT_ID = re.compile(r'[0-9a-f]{32}\Z')
BASE = re.compile(r'devstack-runtime-probe-[a-zA-Z0-9_]{8}\Z')
EXECUTOR_FIXTURE = re.compile(r'devstack-executor-probe-[a-zA-Z0-9_]{8}\Z')
EXECUTOR_SLOTS = {'d': 'developer-', 'e': 'session-'}
SESSION_STATE = Path('/var/lib/devstack/executor-sessions')
USER = re.compile(r'dsrt-([ab])-[a-f0-9]{24}\Z')
HOME = '/nonexistent'
SHELL = '/usr/sbin/nologin'
# An exclusive host reservation. Never wrap or return issued numbers.
AGENT_FIRST = 1_500_000_000
AGENT_END = AGENT_FIRST + 1_048_576
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'}


class IdentityError(RuntimeError):
    pass


def account_name(slot, project_id):
    if slot not in ('a', 'b', 'p', 'd', 'e', 's') or not isinstance(project_id, str) or not PROJECT_ID.fullmatch(project_id):
        raise IdentityError('Invalid registration identity')
    # 31 bytes, within Linux's login-name limit. The record and account
    # comment retain the full ID. Never adopt a truncated-name collision.
    return 'dsrt-' + slot + '-' + project_id[:24]


def comment(project_id, slot='a'):
    if slot == 's':
        return 'DevStack registered proof session ' + project_id
    if slot in EXECUTOR_SLOTS:
        return 'DevStack executor fixture ' + EXECUTOR_SLOTS[slot] + project_id
    return ('DevStack pilot ' if slot == 'p' else 'DevStack fixture ') + project_id


def validate_record(value, slot):
    if (not isinstance(value, dict) or type(value.get('schema')) is not int
            or value['schema'] != 1 or value.get('slot') != slot):
        raise IdentityError('Invalid runtime identity record')
    project_id = value.get('project_id')
    if value.get('account') != account_name(slot, project_id):
        raise IdentityError('Runtime registration mismatch')
    keys = {'schema', 'slot', 'project_id', 'account', 'state'}
    if value.get('state') == 'ready':
        keys.update(('uid', 'gid'))
        for field in ('uid', 'gid'):
            if type(value.get(field)) is not int or not 0 < value[field] < 2**32 - 1:
                raise IdentityError('Invalid numeric runtime identity')
    elif value.get('state') != 'pending':
        raise IdentityError('Invalid allocation state')
    if value.get('allocation') == 'numeric':
        keys.add('allocation')
        if (slot != 's' or value.get('state') != 'ready' or value['uid'] != value['gid']
                or not AGENT_FIRST <= value['uid'] < AGENT_END):
            raise IdentityError('Invalid dedicated agent identity')
    if set(value) != keys:
        raise IdentityError('Unexpected allocation fields')
    return value


def record_path(base, slot):
    if slot == 'p':
        if (os.geteuid() != 0 or base.parent != Path('/var/lib/devstack')
                or not base.name.startswith('pilot-')
                or not PROJECT_ID.fullmatch(base.name[6:])):
            raise IdentityError('Expected protected registered pilot journal')
    elif slot == 's':
        if (os.geteuid() != 0 or base.parent != SESSION_STATE
                or not re.fullmatch(r'session-[0-9a-f]{32}', base.name)):
            raise IdentityError('Expected protected registered session journal')
    elif slot in EXECUTOR_SLOTS:
        prefix = EXECUTOR_SLOTS[slot]
        if (os.geteuid() != 0 or base.parent.parent != Path('/var/lib')
                or not EXECUTOR_FIXTURE.fullmatch(base.parent.name)
                or not base.name.startswith(prefix)
                or not PROJECT_ID.fullmatch(base.name[len(prefix):])):
            raise IdentityError('Expected protected executor fixture journal')
    elif (slot not in ('a', 'b') or base.parent != Path('/var/lib')
          or not BASE.fullmatch(base.name)):
        raise IdentityError('Expected protected disposable fixture')
    for path in (*reversed(base.parents), base):
        s = path.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise IdentityError('Unprotected allocation directory')
    return base / ('identity-' + slot + '.json')


def read_record(base, slot):
    path = record_path(base, slot)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        s = os.fstat(stream.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_nlink != 1
                or stat.S_IMODE(s.st_mode) != 0o644 or s.st_size > 2048):
            raise IdentityError('Unprotected identity record')
        raw = stream.read(2049)
    if len(raw) > 2048:
        raise IdentityError('Oversized identity record')
    try:
        record = validate_record(json.loads(raw), slot)
        if slot == 'p' and base.name != 'pilot-' + record['project_id']:
            raise IdentityError('Pilot journal registration mismatch')
        if slot == 's' and base.name != 'session-' + record['project_id']:
            raise IdentityError('Registered session identity mismatch')
        if slot in EXECUTOR_SLOTS and base.name != EXECUTOR_SLOTS[slot] + record['project_id']:
            raise IdentityError('Executor fixture journal identity mismatch')
        return record
    except (ValueError, RecursionError):
        raise IdentityError('Unreadable identity record') from None


def slot_has_alias(record, group):
    if record['slot'] != 's':
        return False
    name, uid, gid = (record[k] for k in ('account', 'uid', 'gid'))
    return (bool(group.gr_mem)
            or any(user.pw_name != name and (user.pw_uid == uid or user.pw_gid == gid)
                   for user in pwd.getpwall())
            or any(entry.gr_name != name and entry.gr_gid == gid for entry in grp.getgrall()))


def verify_account(record, *, password_lock=False):
    if record.get('state') != 'ready':
        raise IdentityError('Allocation is incomplete; administrator review required')
    name, uid, gid = (record[k] for k in ('account', 'uid', 'gid'))
    try:
        account = pwd.getpwnam(name)
        group = grp.getgrnam(name)
        if (account.pw_uid != uid or account.pw_gid != gid
                or account.pw_dir != HOME or account.pw_shell != SHELL
                or account.pw_gecos != comment(record['project_id'], record['slot'])
                or pwd.getpwuid(uid).pw_name != name
                or group.gr_gid != gid or grp.getgrgid(gid).gr_name != name
                or set(os.getgrouplist(name, gid)) != {gid}
                or slot_has_alias(record, group)):
            raise IdentityError('Runtime account or group changed')
    except KeyError:
        raise IdentityError('Bound runtime account or group missing') from None
    if password_lock:
        # Never log or persist the shadow field. A locked password is an
        # additional account invariant, not the sandbox itself.
        result = subprocess.run(['/usr/bin/getent', 'shadow', name],
                                env=ENV, capture_output=True, text=True,
                                timeout=5, check=False)
        lines = result.stdout.splitlines()
        fields = lines[0].split(':') if len(lines) == 1 else []
        if (result.returncode != 0 or len(fields) != 9 or fields[0] != name
                or not fields[1].startswith(('!', '*'))):
            raise IdentityError('Runtime password is not confirmed locked')
    return account


def verify_binding(base, slot, expected_user=None, *, current=False):
    record = read_record(base, slot)
    if expected_user is not None and record['account'] != expected_user:
        raise IdentityError('Unexpected project runtime account')
    if record.get('allocation') == 'numeric':
        check_agent_range()
        if current or exists(pwd.getpwuid, record['uid']) or exists(grp.getgrgid, record['gid']):
            raise IdentityError('Dedicated agent credential collision')
        return record
    account = verify_account(record, password_lock=os.geteuid() == 0)
    if current and (os.geteuid() != account.pw_uid or os.getegid() != account.pw_gid
                    or set(os.getgroups()) - {account.pw_gid}):
        raise IdentityError('Unexpected execution credentials')
    return record


def write_record(fd, record):
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        os.fchmod(stream.fileno(), 0o644)
        json.dump(record, stream, sort_keys=True)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def sync_directory(base):
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exists(lookup, name):
    try:
        lookup(name)
    except KeyError:
        return False
    return True


def provision_fixture(base, slot, project_id):
    """Allocate once on the disposable runner. Leave incomplete journals blocked.

    A crash or account collision must not cause adoption of an existing
    principal. Production recovery and retirement need their own transaction.
    """
    if (os.geteuid() != 0 or os.getenv('GITHUB_ACTIONS') != 'true'
            or os.getenv('DEVSTACK_RUNTIME_CI') != '1'):
        raise IdentityError('Disposable CI administrator required')
    if slot not in ('a', 'b'):
        raise IdentityError('Fixture allocation requires a fixture slot')
    return _provision(base, slot, project_id)


def provision_pilot(base, project_id):
    # Caller is the installed administrator-only pilot controller, after
    # checking the protected project registry. No fixture flags accepted.
    if (os.geteuid() != 0 or not isinstance(project_id, str)
            or not PROJECT_ID.fullmatch(project_id)
            or base != Path('/var/lib/devstack') / ('pilot-' + project_id)):
        raise IdentityError('Expected authorized pilot registration')
    return _provision(base, 'p', project_id)


def provision_executor_fixture(base, slot, identifier):
    if slot not in EXECUTOR_SLOTS or base.name != EXECUTOR_SLOTS[slot] + identifier:
        raise IdentityError('Expected matching disposable executor identity')
    return _provision(base, slot, identifier)


def provision_registered_session(base, session_id, *, number=None):
    if base.name != 'session-' + session_id:
        raise IdentityError('Expected a matching registered session')
    if number is not None:
        ready = {'schema': 1, 'state': 'ready', 'slot': 's', 'project_id': session_id,
                 'account': account_name('s', session_id), 'allocation': 'numeric',
                 'uid': number, 'gid': number}
        validate_record(ready, 's')
        path = record_path(base, 's')
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        write_record(fd, ready)
        sync_directory(base)
        return verify_binding(base, 's')
    for phase in ('useradd-pre.d', 'useradd-post.d'):
        directory = Path('/etc/shadow-maint') / phase
        if os.path.lexists(directory):
            for path in (*reversed(directory.parents), directory):
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                    raise IdentityError('Unprotected account-management directory')
            if any(directory.iterdir()):
                raise IdentityError('Custom account-creation hooks require administrator review')
    return _provision(base, 's', session_id)


def check_agent_range(users=None, groups=None):
    # The deployment supports the Ubuntu local account/subid allocator. A
    # remote subid authority cannot be verified from these two local files.
    for line in Path('/etc/nsswitch.conf').read_text().splitlines():
        key, _, sources = line.partition('#')[0].partition(':')
        if key.strip() in ('passwd', 'group') and set(sources.split()) - {'files', 'systemd'}:
            raise IdentityError('External account allocator requires review')
        if key.strip() == 'subid' and sources.split() != ['files']:
            raise IdentityError('External subordinate ID allocator requires review')
    def overlaps(start, end):
        return start < AGENT_END and end >= AGENT_FIRST
    for filename in ('/etc/subuid', '/etc/subgid'):
        path = Path(filename)
        if path.exists():
            for line in path.read_text().splitlines():
                if not line.strip() or line.lstrip().startswith('#'):
                    continue
                _, start, count = line.split(':')
                if int(start) < 0 or int(count) < 1 or overlaps(int(start), int(start) + int(count) - 1):
                    raise IdentityError('Dedicated range overlaps subordinate IDs')
    limits = {}
    for line in Path('/etc/login.defs').read_text().splitlines():
        fields = line.partition('#')[0].split()
        if fields and fields[0] in ('UID_MIN', 'UID_MAX', 'GID_MIN', 'GID_MAX', 'SYS_UID_MAX', 'SYS_GID_MAX',
                                    'SUB_UID_MIN', 'SUB_UID_MAX', 'SUB_GID_MIN', 'SUB_GID_MAX'):
            if len(fields) != 2 or not fields[1].isascii() or not fields[1].isdecimal():
                raise IdentityError('Invalid configured account range')
            limits[fields[0]] = int(fields[1])
    for kind in ('UID', 'GID'):
        lo, hi = limits.get(kind + '_MIN', 1000), limits.get(kind + '_MAX', 60000)
        sub_lo, sub_hi = limits.get('SUB_' + kind + '_MIN', 100000), limits.get('SUB_' + kind + '_MAX', 600100000)
        if (not 0 < lo <= hi or not 0 < sub_lo <= sub_hi or overlaps(lo, hi) or overlaps(sub_lo, sub_hi)
                or overlaps(1, limits.get('SYS_' + kind + '_MAX', lo - 1))):
            raise IdentityError('Dedicated range overlaps host allocation')
    users = pwd.getpwall() if users is None else users
    groups = grp.getgrall() if groups is None else groups
    if (any(AGENT_FIRST <= n < AGENT_END for u in users for n in (u.pw_uid, u.pw_gid))
            or any(AGENT_FIRST <= g.gr_gid < AGENT_END for g in groups)):
        raise IdentityError('Host account collides with the dedicated agent range')


def _provision(base, slot, project_id):
    path = record_path(base, slot)
    name = account_name(slot, project_id)
    if exists(pwd.getpwnam, name) or exists(grp.getgrnam, name):
        raise IdentityError('Runtime name already allocated')
    pending = {'schema': 1, 'slot': slot, 'project_id': project_id,
               'account': name, 'state': 'pending'}
    # Reserve the slot before useradd. O_EXCL also refuses dangling symlinks.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o600)
    write_record(fd, pending)
    sync_directory(base)
    fixture_options = ['--no-log-init'] if slot in (*EXECUTOR_SLOTS, 's') else []
    result = subprocess.run(['/usr/sbin/useradd', '--system', '--user-group', *fixture_options,
                             '--no-create-home', '--home-dir', HOME,
                             '--shell', SHELL, '--comment', comment(project_id, slot),
                             '--', name], env=ENV, capture_output=True,
                            text=True, timeout=15, check=False)
    if result.returncode:
        raise IdentityError('Runtime allocation failed; journal retained')
    account = pwd.getpwnam(name)
    ready = {**pending, 'state': 'ready', 'uid': account.pw_uid, 'gid': account.pw_gid}
    validate_record(ready, slot)
    verify_account(ready, password_lock=True)
    if read_record(base, slot) != pending:
        raise IdentityError('Allocation journal changed')
    fd, temporary = tempfile.mkstemp(prefix='.identity-', dir=base)
    try:
        write_record(fd, ready)
        os.replace(temporary, path)
        sync_directory(base)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return verify_binding(base, slot)
