"""Termination-only recovery from a native owner's confirmed drain.

The allocation owner binds the witness before dispatch and seals credential
lineage after stock Runner reap. Recovery also requires the controller's
exact settlement. The replacement caller is the existing
authenticated Core channel. No allocation, start, or new receipt can be
created here. Never infer drain from a missing process or a staged auth file.
"""
import hashlib
import hmac
import os
from pathlib import Path
import pwd
import re
import shutil
import stat

from paperclip_native_exec import ManagedCodexAuth, RunnerHost, reap_lineage, subscription_account
from paperclip_native_lifetime import (lifetime_owner_stopped, owner_invocation_id, owner_unit_name,
                                       verify_lifetime_owner)
from paperclip_pc01 import AGENT, json_object, load_policy, native_enrolled, read_settlement, uuid
from project_executor_sessions import (current_boot_id, encoded, identifier, private_file, replace_private,
                                       sync_directory, valid_boot_id)
from project_isolation_preflight import protected_parents


RECORD = 'post-drain.json'
RETIRED = 'post-drain-retirement.json'
SCOPE = frozenset(('companyId', 'environmentId', 'issueId', 'agentId', 'runId'))
SESSION = frozenset(('session_id', 'project_id', 'generation', 'profile'))
HEX = re.compile(r'[0-9a-f]{64}\Z', re.ASCII)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def account_digest(value):
    if (type(value) is not str or not value.strip() or len(value) > 1024 or '\x00' in value):
        raise ValueError('Native managed account is invalid')
    return digest(value)


def exact_scope(scope):
    if type(scope) is not dict or scope.keys() != SCOPE:
        raise ValueError('Native post-drain task scope is invalid')
    return {key: uuid(value) for key, value in scope.items()}


def valid_inode(pair):
    return type(pair) is list and len(pair) == 2 and all(type(value) is int and value > 0 for value in pair)


def valid_process(pid, started):
    return type(pid) is int and pid > 1 and type(started) is int and started > 0


def load(path):
    try:
        protected_parents(path)
        fd = private_file(path, 8192)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        row = json_object(stream.read(8192))
    fields = set(row)
    if row.get('phase') == 'running':
        writer = row.get('writer')
        if (type(writer) is not list or len(writer) != 4 or not valid_inode(writer[2:])
                or not valid_process(*writer[:2])):
            raise ValueError('Native Runner identity is invalid')
        fields.remove('writer')
    if (fields != {'schema', 'taskId', 'leaseId', 'scope', 'boot', 'owner', 'rootIdentity', 'homeIdentity', 'session',
                       'artifact', 'accountDigest', 'subscriptionDigest', 'snapshotDigest', 'phase'}
            or type(row['schema']) is not int or row['schema'] != 1
            or uuid(row['taskId']) != row['taskId'] or uuid(row['leaseId']) != row['leaseId']
            or not valid_boot_id(row['boot']) or exact_scope(row['scope']) != row['scope']
            or type(row['owner']) is not list or len(row['owner']) != 2
            or not owner_unit_name(row['owner'][0]) or not owner_invocation_id(row['owner'][1])
            or not valid_inode(row['rootIdentity'])
            or type(row['homeIdentity']) is not list or len(row['homeIdentity']) != 2
            or not all(valid_inode(pair) for pair in row['homeIdentity'])
            or type(row['session']) is not dict or row['session'].keys() != SESSION
            or row['session']['profile'] not in ('read-only', 'developer')
            or type(row['artifact']) is not list or len(row['artifact']) != 3
            or type(row['artifact'][0]) is not str or not re.fullmatch('sha256:[0-9a-f]{64}', row['artifact'][0])
            or any(type(value) is not int or value <= 0 for value in row['artifact'][1:])
            or any(type(row[key]) is not str or HEX.fullmatch(row[key]) is None
                   for key in ('accountDigest', 'subscriptionDigest'))
            or row['phase'] not in ('launching', 'running', 'lineage', 'reaped', 'drained', 'offered', 'retiring', 'retired')):
        raise ValueError('Native post-drain evidence is invalid')
    snapshot_digest = row['snapshotDigest']
    if row['phase'] in ('launching', 'running', 'lineage'):
        if snapshot_digest is not None:
            raise ValueError('Native dispatch checkpoint cannot attest a credential snapshot')
    elif type(snapshot_digest) is not str or HEX.fullmatch(snapshot_digest) is None:
        raise ValueError('Native post-drain credential digest is invalid')
    for key in SESSION - {'profile'}:
        if key == 'project_id' and row['session'][key] is None and row['session']['profile'] == 'read-only':
            continue
        identifier(row['session'][key])
    return row


def verify_root(root, expected=None, *, optional=False):
    try:
        protected_parents(root)
        info = root.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise
    actual = [info.st_dev, info.st_ino]
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_gid or stat.S_IMODE(info.st_mode) != 0o711
            or (expected is not None and actual != expected)):
        raise ValueError('Native post-drain credential directory changed')
    return actual


def home_identity(host, expected=None):
    result = []
    for path in (host.home, host.codex_home):
        info = path.lstat()  # No symlink in the old private home chain.
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                or (info.st_uid, info.st_gid) != (host.uid, host.gid)):
            raise ValueError('Native post-drain private credential home changed')
        result.append([info.st_dev, info.st_ino])
    if expected is not None and result != expected:
        raise ValueError('Native post-drain private credential home changed')
    return result


def proof(scope, binding):
    # The same immutable local session receipt already verified both native
    # lineage and isolated executor cleanup. This endpoint never writes it.
    confirmed = read_settlement(scope['runId'], binding['session_id'])
    if (confirmed is None or confirmed.get('settlement') != 'confirmed'
            or confirmed.get('run_id') != scope['runId'] or confirmed.get('agent_id') != AGENT
            or confirmed.get('outcome') not in ('stopped', 'revoked')
            or any(confirmed.get(key) != value for key, value in binding.items())):
        raise ValueError('Native exact drain receipt is unavailable')


def bound_record(runtime, *, task_id, lease_id, scope, original_owner, host, session, account_identity, subscription):
    task_id, lease_id, scope = uuid(task_id), uuid(lease_id), exact_scope(scope)
    verify_lifetime_owner(*original_owner, pid=os.getpid())
    root = runtime / ('task-' + task_id)
    identity = verify_root(root)
    if host.home != root / 'private' or host.codex_home != host.home / 'codex':
        raise ValueError('Native post-drain credential home is not bound to the task')
    return root, {'schema': 1, 'taskId': task_id, 'leaseId': lease_id, 'scope': scope, 'boot': current_boot_id(),
                  'owner': list(original_owner), 'rootIdentity': identity, 'homeIdentity': home_identity(host),
                  'session': {key: session[key] for key in SESSION}, 'artifact': [host.digest, host.uid, host.gid],
                  'accountDigest': account_digest(account_identity), 'subscriptionDigest': digest(subscription)}


def bind_dispatch(runtime, **authority):
    root, row = bound_record(runtime, **authority)
    if load(root / RECORD) is not None:
        raise ValueError('Native post-drain checkpoint already exists')
    replace_private(root / RECORD, encoded({**row, 'snapshotDigest': None, 'phase': 'launching'}))


def bind_runner(runtime, pid, started, **authority):
    root, row = bound_record(runtime, **authority)
    if (not valid_process(pid, started)
            or load(root / RECORD) != {**row, 'snapshotDigest': None, 'phase': 'launching'}):
        raise ValueError('Native dispatch checkpoint changed before Runner start')
    state = authority['host'].state.lstat()
    if not stat.S_ISDIR(state.st_mode):
        raise ValueError('Native Runner state directory changed')
    writer = [pid, started, state.st_dev, state.st_ino]
    running = {**row, 'snapshotDigest': None, 'phase': 'running', 'writer': writer}
    try:
        replace_private(root / RECORD, encoded(running))
    except OSError:
        if load(root / RECORD) != running:
            raise
        sync_directory(root)
    return writer


def seal_reaped(runtime, *, snapshot, writer=None, **authority):
    """Called by the live owner only after the pinned lineage reaper succeeds."""
    root, row = bound_record(runtime, **authority)
    expected = {**row, 'snapshotDigest': None, 'phase': 'launching'}
    if writer is not None:
        expected.update(phase='running', writer=writer)
    if load(root / RECORD) != expected:
        raise ValueError('Native dispatch checkpoint changed before reap')
    content = snapshot_content(snapshot, authority['host'], row)
    reaped = {**row, 'snapshotDigest': digest(content), 'phase': 'reaped'}
    try:
        replace_private(root / RECORD, encoded(reaped))
    except OSError:
        # Retry once under the original owner's authority. A visible rename
        # needs its directory sync, never a reconstructed snapshot.
        current = load(root / RECORD)
        if current == reaped:
            sync_directory(root)
        elif current == expected:
            verify_lifetime_owner(*authority['original_owner'], pid=os.getpid())
            replace_private(root / RECORD, encoded(reaped))
        else:
            raise


def snapshot_content(snapshot, host, row):
    content = snapshot['content']
    if (set(snapshot) != {'type', 'provider', 'content'} or snapshot['type'] != 'auth-file'
            or snapshot['provider'] != 'codex' or ManagedCodexAuth.read_staged(host) != content
            or not hmac.compare_digest(row['subscriptionDigest'], digest(subscription_account(content)))):
        raise ValueError('Native post-drain credential snapshot changed')
    home_identity(host, row['homeIdentity'])
    return content


def seal(runtime, *, receipt, snapshot, **authority):
    """Confirm the already captured lineage against the exact settlement."""
    root, row = bound_record(runtime, session=receipt, subscription=subscription_account(snapshot['content']), **authority)
    proof(row['scope'], row['session'])
    content = snapshot_content(snapshot, authority['host'], row)
    reaped = {**row, 'snapshotDigest': digest(content), 'phase': 'reaped'}
    if load(root / RECORD) != reaped:
        raise ValueError('Native post-drain checkpoint changed after reap')
    replace_private(root / RECORD, encoded({**reaped, 'phase': 'drained'}))


def staged_host(root, row, settings):
    account = pwd.getpwnam(settings['runner_user'])
    if row['artifact'] != [settings['digest'], account.pw_uid, account.pw_gid]:
        raise ValueError('Native post-drain Runner artifact or identity changed')
    home = root / 'private'
    host = RunnerHost(Path(settings['runner']), settings['digest'], account.pw_uid, account.pw_gid,
                      home, home / 'codex', home / 'runner')
    home_identity(host, row['homeIdentity'])
    return host


def repeat_reap(root, row, host):
    host.verify_installation()
    state = host.state.lstat()
    pid, started, device, inode = row['writer']
    if (state.st_dev, state.st_ino) != (device, inode):
        raise ValueError('Native Runner state directory changed')
    reap_lineage(host, pid, started, {'user': host.uid, 'group': host.gid, 'extra_groups': ()})
    if load(root / RECORD) != row:
        raise ValueError('Native Runner checkpoint changed during reap')
    row.pop('writer')
    row['phase'] = 'lineage'
    replace_private(root / RECORD, encoded(row))


def verify_controller_reap(runtime, settings, marker, request, policy):
    # The controller supplies only its own protected dispatch marker and grant.
    # No credential access here. Only the exact fenced Stop can repeat reap.
    task = uuid(marker['native_task_id'])
    root = runtime / ('task-' + task)
    row = load(root / RECORD)
    if (row is None or row['phase'] not in ('running', 'lineage', 'reaped') or row['taskId'] != task
            or row['leaseId'] != marker['native_lease_id'] or row['boot'] != current_boot_id()
            or row['owner'] != [marker['native_owner_unit'], marker['native_owner_invocation']]
            or row['scope']['runId'] != marker['run_id']
            or not native_enrolled(policy, row['scope'])
            or ('native_environment_id' in policy or 'native_agent_id' in marker)
            and row['scope']['agentId'] != marker.get('native_agent_id')
            or row['session'] != {key: request[key] for key in SESSION}
            or not lifetime_owner_stopped(*row['owner'])):
        raise ValueError('Native exact reap is unconfirmed')
    verify_root(root, row['rootIdentity'])
    host = staged_host(root, row, settings)
    if row['phase'] == 'running':
        repeat_reap(root, row, host)
    # A visible atomic rename may have preceded an interrupted directory sync.
    sync_directory(root)
    if load(root / RECORD) != row:
        raise ValueError('Native reap checkpoint changed')


def staged(root, row, settings):
    host = staged_host(root, row, settings)
    content = ManagedCodexAuth.read_staged(host)
    home_identity(host, row['homeIdentity'])
    if (not hmac.compare_digest(row['snapshotDigest'], digest(content))
            or not hmac.compare_digest(row['subscriptionDigest'], digest(subscription_account(content)))):
        raise ValueError('Native post-drain credential bytes changed')
    return {'type': 'auth-file', 'provider': 'codex', 'content': content}


def restore_termination(runtime, params, settings):
    """Only on the authenticated, idle replacement Core owner; never relaunch."""
    operation = params.get('operation')
    fields = {'operation', 'taskId', 'scope', 'leaseId'}
    if operation == 'credentials':
        fields.add('accountIdentity')
    if params.keys() != fields or operation not in ('stop', 'status', 'credentials', 'complete', 'retire'):
        raise ValueError('Native post-drain settlement requires an exact termination request')
    task_id, lease_id = uuid(params['taskId']), uuid(params['leaseId'])
    scope = exact_scope(params['scope'])
    policy = load_policy()
    if not native_enrolled(policy, scope):
        raise ValueError('Native post-drain scope is no longer enrolled')
    root = runtime / ('task-' + task_id)
    tombstone = runtime / RETIRED
    previous = load(tombstone)
    if previous is not None and previous['phase'] not in ('retiring', 'retired'):
        raise ValueError('Native post-drain retirement witness is invalid')
    if previous is not None and previous['phase'] == 'retiring' and previous['taskId'] != task_id:
        raise ValueError('Another native post-drain retirement is unconfirmed')
    row = previous if previous is not None and previous['taskId'] == task_id else load(root / RECORD)
    if (row is None or row['taskId'] != task_id or row['leaseId'] != lease_id or row['scope'] != scope
            or row['boot'] != current_boot_id() or row['artifact'][0] != settings['digest']
            or (row is not previous and row['phase'] not in ('running', 'lineage', 'reaped', 'drained', 'offered'))
            or not lifetime_owner_stopped(*row['owner'])):
        raise ValueError('Native post-drain original scope or owner is unconfirmed')
    proof(scope, row['session'])
    present = verify_root(root, row['rootIdentity'], optional=row['phase'] in ('retiring', 'retired'))
    if present and row['phase'] == 'retired':
        raise ValueError('Retired native post-drain directory reappeared')
    if row['phase'] == 'running':
        # The live owner can finish Stop after successful CLI exit even if its
        # own checkpoint write failed. The exact receipt is already verified.
        repeat_reap(root, row, staged_host(root, row, settings))
    if row['phase'] in ('retiring', 'retired') and operation not in ('complete', 'retire'):
        # The previous rename can be visible even when syncing its parent
        # failed. No status or credentials acknowledgement may rely on it.
        sync_directory(runtime)
    reply = {'phase': 'interrupted', 'taskId': task_id, 'runId': scope['runId'],
             'executionStopped': True, 'preparationStopped': True, 'retired': row['phase'] == 'retired'}
    if operation == 'credentials':
        if not hmac.compare_digest(row['accountDigest'], account_digest(params['accountIdentity'])):
            raise ValueError('Native post-drain managed account changed')
        if row['phase'] in ('retiring', 'retired'):
            return {**reply, 'credential': None}
        if row['phase'] == 'lineage':
            # Only the replacement owner, after the exact controller receipt,
            # may bind the final bytes for the same managed subscription.
            host = staged_host(root, row, settings)
            snapshot = {'type': 'auth-file', 'provider': 'codex', 'content': ManagedCodexAuth.read_staged(host)}
            row = {**row, 'phase': 'reaped', 'snapshotDigest': digest(snapshot_content(snapshot, host, row))}
            replace_private(root / RECORD, encoded(row))
        snapshot = staged(root, row, settings)
        if row['phase'] in ('reaped', 'drained'):
            replace_private(root / RECORD, encoded({**row, 'phase': 'offered'}))
        return {**reply, 'credential': snapshot}
    if operation in ('complete', 'retire'):
        retire(runtime, root, row, settings, complete=operation == 'complete', present=present)
        return {**reply, 'retired': True}
    return reply


def retire(runtime, root, row, settings, *, complete, present):
    if row['phase'] == 'retired':
        sync_directory(runtime)
        return
    tombstone = runtime / RETIRED
    if row['phase'] == 'offered' and complete:
        # Authenticated Paperclip Complete follows native credential
        # copyback. Persist the authority *before* removing its sole copy.
        staged(root, row, settings)
        row = {**row, 'phase': 'retiring'}
        replace_private(tombstone, encoded(row))
    if row['phase'] != 'retiring':
        raise ValueError('Native post-drain credential copyback is unconfirmed')
    # A previous atomic rename may have succeeded before reporting a failed
    # parent fsync. Verify the validated retirement witness is durable on
    # *every* retry before unlinking the sole private snapshot.
    sync_directory(runtime)
    if present:
        shutil.rmtree(root)
    sync_directory(runtime)
    replace_private(tombstone, encoded({**row, 'phase': 'retired'}))


def live_witness(runtime, task_id, lease_id, scope, owner, *, allow_unlaunched=False):
    # The caller is the same healthy owner still serving its live Allocation.
    task_id, lease_id, scope = uuid(task_id), uuid(lease_id), exact_scope(scope)
    root = runtime / ('task-' + task_id)
    previous = load(runtime / RETIRED)
    if previous is not None and previous['phase'] not in ('retiring', 'retired'):
        raise ValueError('Native post-drain retirement witness is invalid')
    if previous is not None and previous['phase'] == 'retiring' and previous['taskId'] != task_id:
        raise ValueError('Another native post-drain retirement is unconfirmed')
    row = previous if previous is not None and previous['taskId'] == task_id else load(root / RECORD)
    if row is None:
        return root, None, False
    allowed = ('reaped', 'drained', 'offered', 'launching') if allow_unlaunched else ('reaped', 'drained', 'offered')
    if (row['taskId'] != task_id or row['leaseId'] != lease_id or row['scope'] != scope
            or row['owner'] != list(owner) or row['boot'] != current_boot_id()
            or (row is not previous and row['phase'] not in allowed)):
        raise ValueError('The live native post-drain allocation changed')
    verify_lifetime_owner(*owner, pid=os.getpid())
    proof(scope, row['session'])
    present = verify_root(root, row['rootIdentity'], optional=row['phase'] in ('retiring', 'retired'))
    if present and row['phase'] == 'retired':
        raise ValueError('Retired native post-drain directory reappeared')
    return root, row, present


def mark_live_offered(runtime, *, task_id, lease_id, scope, owner, account_identity, snapshot):
    root, row, _ = live_witness(runtime, task_id, lease_id, scope, owner)
    if row is None:  # Existing live path without any positive recovery witness.
        return
    if (row['phase'] not in ('reaped', 'drained', 'offered')
            or not hmac.compare_digest(row['accountDigest'], account_digest(account_identity))
            or set(snapshot) != {'type', 'provider', 'content'} or snapshot['type'] != 'auth-file'
            or snapshot['provider'] != 'codex'
            or not hmac.compare_digest(row['snapshotDigest'], digest(snapshot['content']))):
        raise ValueError('The live native post-drain snapshot changed')
    if row['phase'] in ('reaped', 'drained'):
        replace_private(root / RECORD, encoded({**row, 'phase': 'offered'}))


def complete_live(runtime, *, task_id, lease_id, scope, owner, settings, unlaunched_host=None):
    root, row, present = live_witness(runtime, task_id, lease_id, scope, owner,
                                      allow_unlaunched=unlaunched_host is not None)
    if row is None:
        return False  # Existing live managed credential handling remains the authority.
    if row['phase'] == 'launching':
        host = unlaunched_host
        if (host.home != root / 'private' or host.codex_home != host.home / 'codex'
                or row['artifact'] != [host.digest, host.uid, host.gid]):
            raise ValueError('Native unlaunched credential home changed')
        home_identity(host, row['homeIdentity'])
        with ManagedCodexAuth.directory(host) as directory:
            for name in ('config.toml', 'auth.json', 'auth.json.lock'):
                try:
                    os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise ValueError('Native unlaunched credential home is not empty')
        return False  # Ordinary live cleanup can retire this unstarted allocation.
    retire(runtime, root, row, settings, complete=True, present=present)
    return True


def witness_exists(runtime, task_id):
    """Select the separate termination-only path, even if its record is corrupt."""
    task_id = uuid(task_id)
    tombstone = load(runtime / RETIRED)
    return ((tombstone is not None and tombstone['taskId'] == task_id)
            or os.path.lexists(runtime / ('task-' + task_id) / RECORD))
