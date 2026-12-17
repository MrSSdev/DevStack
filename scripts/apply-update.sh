#!/usr/bin/env bash
# Root-only second stage for scripts/update.sh and installed baseline rollback.
# Stages files, backs up the previous code, verifies syntax, swaps directories,
# checks live services and automatically restores the old code on failure.
# Preserves project/state data. The known legacy helper unit is independently
# corrected so a rollback cannot read cached code or start an optional database.
set -Eeuo pipefail
umask 077

baseline_id=''
expected_sha=''
notice_timer_was_active=0
if [[ "$EUID" -ne 0 ]]; then
  echo 'Use sudo through scripts/update.sh or the installed rollback entry point.' >&2
  exit 2
fi
if [[ "${1:-}" == --notification-timer-paused ]]; then
  notice_timer_was_active=1
  shift
fi
if [[ "$#" -eq 2 && "$1" == --rollback-baseline ]]; then
  if [[ "$notice_timer_was_active" -ne 0 || "${BASH_SOURCE[0]}" != /opt/devstack/scripts/apply-update.sh ||
        ! "$2" =~ ^update-[A-Za-z0-9]{8}$ ]]; then
    echo 'Use the installed rollback entry point with a protected update backup ID.' >&2
    exit 2
  fi
  baseline_id="$2"
  baseline_tool=/opt/devstack/scripts/devstack-baseline.py
elif [[ ( "$#" -eq 0 || ( "$#" -eq 2 && "$1" == --expected-sha && "$2" =~ ^[0-9a-f]{40}$ ) ) &&
        -v SUDO_USER && "$SUDO_USER" != root ]]; then
  expected_sha="${2:-}"
  dev_user="$SUDO_USER"
  if [[ ! "$dev_user" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
    echo 'Unexpected Ubuntu developer username.' >&2
    exit 2
  fi
  dev_home="$(getent passwd "$dev_user" | cut -d: -f6)"
  src="$dev_home/projects/devstack-source"
  if [[ "$dev_home" != "/home/$dev_user" || "$(pwd -P)" != "$src" || -L "$src" ]]; then
    echo 'Root update helper must run from the canonical Ubuntu developer checkout.' >&2
    exit 2
  fi
  baseline_tool="$src/scripts/devstack-baseline.py"
else
  echo 'Use bash scripts/update.sh or the installed --rollback-baseline BACKUP_ID command.' >&2
  exit 2
fi

if [[ ! -f /etc/devstack/server.json || ! -d /opt/devstack || -L /opt/devstack ||
      ! -f /opt/devstack/daemon/devstackd.py || ! -f /opt/devstack/public/index.php ]]; then
  echo 'Existing DevStack installation is missing or unsafe; refusing update.' >&2
  exit 2
fi

if [[ -z "$baseline_id" ]]; then
  python3 - "$dev_user" "$dev_home" <<'PY'
import json
import pathlib
import sys
cfg = json.loads(pathlib.Path('/etc/devstack/server.json').read_text())
if cfg.get('dev_user') != sys.argv[1] or cfg.get('projects_dir') != sys.argv[2] + '/projects':
    sys.exit('DevStack configured owner/project root does not match the updating user.')
PY
  # The calling bash may still be running the previous update.sh after git
  # pull. Enforce the prerequisite again at the actual deployment entry point.
  # Run the fixed read-only check as the configured developer, not Linux root.
  hosts_opt_in=disabled
  if [[ -e /etc/devstack/windows-local-notifications || -L /etc/devstack/windows-local-notifications ]]; then
    hosts_opt_in=enabled
  fi
  /usr/sbin/runuser -u "$dev_user" -- /usr/bin/python3 -I -S -B \
    "$src/scripts/check-windows-hosts-cutover.py" "$hosts_opt_in"
fi

# Keep new session starts out of staging, swap, service checks and rollback.
# Readers take this lock before the existing project operations lock.
for directory in /var /var/lib /var/lib/devstack; do
  if [[ ! -d "$directory" || -L "$directory" || "$(stat -c '%u' -- "$directory")" != 0 ||
        $(( 8#$(stat -c '%a' -- "$directory") & 022 )) -ne 0 ]]; then
    echo 'Unsafe protected state directory; refusing update.' >&2
    exit 1
  fi
done
executor_lock=/var/lib/devstack/executor-update.lock
project_lock=/var/lib/devstack/project-operations.lock
for lock in "$executor_lock" "$project_lock"; do
  if [[ -L "$lock" || ( -e "$lock" && ( ! -f "$lock" ||
         "$(stat -c '%a %u %g %h %s' -- "$lock")" != '600 0 0 1 0' ) ) ]]; then
    echo 'Unsafe DevStack update lock.' >&2
    exit 1
  fi
done
exec {executor_lock_fd}<>"$executor_lock"
exec {project_lock_fd}<>"$project_lock"
if ! flock -n -x "$executor_lock_fd"; then
  echo 'Another DevStack update or executor start is in progress.' >&2
  exit 1
fi

controller=/opt/devstack/daemon/project_executor_sessions.py
helper_command='/usr/bin/python3 -B -X pycache_prefix=/dev/null /opt/devstack/daemon/devstackd.py'

protected_code_file() {
  local file="$1" path
  for path in /opt /opt/devstack "$(dirname -- "$file")"; do
    [[ -d "$path" && ! -L "$path" && "$(stat -c '%u' -- "$path")" == 0 &&
       $(( 8#$(stat -c '%a' -- "$path") & 022 )) -eq 0 ]] || return 1
  done
  [[ -f "$file" && ! -L "$file" && "$(stat -c '%u %h' -- "$file")" == '0 1' &&
     $(( 8#$(stat -c '%a' -- "$file") & 022 )) -eq 0 ]]
}

check_executor_idle() {
  if [[ -e "$controller" || -L "$controller" ]]; then
    protected_code_file "$controller" || return 1
    /usr/bin/python3 -I -S -B -X pycache_prefix=/dev/null "$controller" check-update-locked
  else
    # Stage-only mode validates the original journal in place. If there is
    # a journal, an installation without the controller must be exact #57.
    if [[ -e /var/lib/devstack/executor-sessions || -L /var/lib/devstack/executor-sessions ]]; then
      /usr/bin/python3 -I -S "$stage_dir/scripts/devstack-baseline.py" verify-installed || return 1
    fi
    /usr/bin/python3 -I -S -B -X pycache_prefix=/dev/null \
      "$stage_dir/daemon/project_executor_sessions.py" check-staged-update-locked
  fi
}

guard_idle() {
  if ! check_executor_idle; then
    echo 'Code swap refused because executor session state could not be confirmed idle.' >&2
    return 1
  fi
}

check_helper_launch() {
  local effective prefix
  prefix="{ path=/usr/bin/python3 ; argv[]=$helper_command ; ignore_errors=no ; "
  effective="$(systemctl show -p ExecStart --value devstackd.service)" || return 1
  if [[ "$effective" != "$prefix"* || ! "${effective#"$prefix"}" =~ ^[^{}]+\ \}$ ]]; then
    echo 'DevStack helper launch differs from the cache-free command; review local systemd overrides.' >&2
    return 1
  fi
}

restart_helper() {
  local dependencies
  check_helper_launch || return 1
  # The effective graph includes local drop-ins and dependency symlinks.
  # Check it after each daemon-reload, including rollback.
  dependencies="$(systemctl show --value -p Wants -p Requires -p Requisite -p BindsTo -p Upholds devstackd.service)" ||
    return 1
  if grep -Eq '(^|[[:space:]])(mariadb|mysql|mysqld|redis|redis-server)(@[^[:space:]]*)?\.service([[:space:]]|$)' <<< "$dependencies"; then
    echo 'DevStack helper still depends on an optional project service; review local systemd overrides.' >&2
    return 1
  fi
  systemctl restart devstackd
}

# The owner socket is BindsTo=devstackd.service, so the code swap stops it.
# Restore only an already active optional listener; never install/enable it or
# start the Paperclip app, an agent, or a Runner from the Core updater.
restore_native_socket() {
  if [[ "$native_socket_was_active" -eq 1 ]]; then
    protected_code_file /opt/devstack/daemon/paperclip_native_owner.py &&
      systemctl start devstack-paperclip-native.socket &&
      systemctl is-active --quiet devstack-paperclip-native.socket
  fi
}

if [[ -n "$baseline_id" ]]; then
  protected_code_file "$controller"
  protected_code_file "$baseline_tool"
  /usr/bin/python3 -I -S "$baseline_tool" verify "$baseline_id"
fi
flock -x "$project_lock_fd"
/usr/bin/python3 -I -S "$baseline_tool" validate-update-source
if [[ -e "$controller" || -L "$controller" ]]; then
  guard_idle
fi
flock -u "$project_lock_fd"

if [[ ! -d /var/backups || -L /var/backups || -L /var/backups/devstack ]]; then
  echo 'Unsafe backup directory symlink.' >&2
  exit 1
fi
install -d -m 0700 -o root -g root /var/backups/devstack
backup_dir="$(mktemp -d /var/backups/devstack/update-XXXXXXXX)"
backup_identity="$(stat -c '%d:%i' -- "$backup_dir")"
stage_dir="$(mktemp -d /opt/.devstack-stage.XXXXXXXX)"
prior_dir="$stage_dir.previous"
clean_prior_dir="$stage_dir.previous-clean"
old_moved=0
payload_before_rename=''
staged_payload_before_rename=''
rollback_unit_digest=''
next_unit_digest=''
helper_stopped=0
notice_units_created=0
core_unit_changed=0
unit_tmp=''
notice_payload_before_update=''
native_socket_was_active=0
if systemctl is-active --quiet devstack-notifications.timer; then notice_timer_was_active=1; fi
if systemctl is-active --quiet devstack-paperclip-native.socket; then native_socket_was_active=1; fi
browser_inventory=/var/lib/devstack/panel-domains.json
browser_backup="$backup_dir/panel-domains.before.json"
browser_migration_receipt="$backup_dir/browser-local.pending"
browser_disarm_started=0
browser_publication_release=''

# The upgrade holds the existing exclusive executor maintenance lock; v2
# Hosts and normal Tools refresh defer until a whole release is accepted.
browser_step() {
  /usr/bin/python3 -I -B -X pycache_prefix=/dev/null - "$1" "$2" "$browser_inventory" "$browser_backup" "${3:-}" <<'PYTHON'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / 'daemon'))
operation, path, backup, attempt = sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5]
if operation == 'notify':
    from devstackd import request_windows_hosts_sync

    warning = request_windows_hosts_sync()
    if warning:
        print(warning.strip(), file=sys.stderr)
    sys.exit(0)
if operation in ('private-site', 'legacy-site', 'restore-site'):
    from panel_routing import update_manager_site
    import subprocess

    site_backup = backup.with_name('devstack-manager.before.conf')
    if update_manager_site(operation, site_backup) or operation == 'restore-site':
        subprocess.run(['/usr/sbin/nginx', '-t'], check=True, timeout=15)
        subprocess.run(['/usr/bin/systemctl', 'reload', 'nginx'], check=True, timeout=15)
    sys.exit(0)

# Capture/restore can use the prior installed Core; load new symbols only
# on candidate-only operations.
from devstackd import sync_parent, write_json_atomic
from panel_domains import (browser_commit_lock, capture_browser_update, publish,
                           read_inventory_record, restore_browser_update)
from project_pilot import registry_lock

def commit_lock():
    return browser_commit_lock(lambda: registry_lock(blocking=False))

if operation == 'capture':
    capture_browser_update(path, backup, write_json_atomic)
elif operation == 'candidate-release':
    from panel_domains import protected_release, publication_identity

    print(publication_identity(protected_release()))
elif operation == 'publish':
    verified, message = publish(path, write_json_atomic, commit_lock, core_attempts=4, expected_attempt=attempt)
    if not verified:
        sys.exit(message)
    print(message)
elif operation == 'restore':
    restore_browser_update(path, backup, write_json_atomic, commit_lock)
elif operation == 'discard-candidate':
    from panel_domains import discard_browser_update

    discard_browser_update(path, attempt, commit_lock, sync_parent)
elif operation == 'withdraw':
    record = read_inventory_record(backup)
    if record is None:
        sys.exit('Missing the verified prior browser inventory.')
    with commit_lock():
        path.unlink(missing_ok=True)
        sync_parent(path)
else:
    sys.exit('Unknown browser update phase.')
PYTHON
}

payload_identity() {
  local path="$1"
  [[ -d "$path" && ! -L "$path" ]] && stat -c '%d:%i:%u:%g:%a' -- "$path"
}

# Invoked only by the committed forward path, still under executor_lock_fd.
# One protected pointer, never a search for update-* or the newest mtime.
retention_source_verified() {
  [[ -n "$staged_payload_before_rename" &&
     "$(payload_identity /opt/devstack)" == "$staged_payload_before_rename" ]] &&
    protected_code_file /opt/devstack/scripts/devstack-baseline.py &&
    protected_code_file /opt/devstack/scripts/core-release.py
}

retain_core_backup() {
  /usr/bin/python3 -I -B -S - "${backup_dir##*/}" "$backup_identity" "$stage_dir" \
    "$payload_before_rename" "$source_snapshot" "$backup_config" <<'PYTHON'
import hashlib, os, re, runpy, shutil, sys, tempfile
from pathlib import Path

scripts = Path('/opt/devstack/scripts')
baseline = runpy.run_path(str(scripts / 'devstack-baseline.py'))
release = runpy.run_path(str(scripts / 'core-release.py'))
protected = baseline['protected']
reject_mounts = baseline['reject_mounts']
backups = baseline['BACKUPS']
marker = backups / '.automatic-core-v1'
executables = {'paperclip-native/paperclip-runnerd', 'paperclip-native/recover-owner'}
units = {'devstackd.service.before', 'devstackd.service.next', 'devstackd.service.rollback',
         'devstackd.pre-watchdog.service'}
browser = {'panel-domains.before.json', 'devstack-manager.before.conf'}


def require(ok):
    if not ok:
        sys.exit('Unconfirmed automatic Core backup; review the protected snapshots.')


def receipt(base, source=None, config=None):
    reject_mounts(base)
    tree = base / 'installed'
    files, entries = baseline['protected_tree'](tree, executables=executables)
    code = baseline['fingerprint'](entries)
    if source is not None:
        require(code == source)
    # Pinned cached predecessors have already passed their own exact inventory.
    if source is not None and snapshot is None:
        _, record = baseline['read_release_record'](tree)
        require(record['source'] == 'git')
        required = release['files'](release['inventory'](tree / 'public'))
        # Match the inventory shipped by the predecessor, never a subset
        # inferred from missing files. Keep the full source fingerprint above.
        if record['revision'] == '485b0bf9c53c415bf2eda859e2dd6f8db52f49ce':
            require(hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest()
                    == 'dde93f08b814f1c0c32e398a58f8f711fda8a6de8281e5a16a31aed7d52e83fa')
            for name in ('daemon/project_removal.py', 'scripts/project_db.py', 'scripts/cleanup-failed-db.py'):
                del required[name]
            del required['daemon/paperclip_agent_setup.py']
            del required['daemon/paperclip_panel.py']
            del required['daemon/llama_launchers.py']
            del required['daemon/paperclip_fresh_workspace.py']
        elif record['revision'] in {
            '5fd4a0035dfb2ea766bce55d51d9a416e7a8849e',
            '9b0953535d5a2051b37b89a74fcc89c58884ef50',
            '913bc7eb1335eaab452302b7e03467a7416a7198',
            '6c7b4f1b143db3dc8b479172cb6da40cf27cb234',
            'fb2f4539399b6d1fcbe3601ac019976f8a9615de',
        }:
            require(hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest()
                    == '73f2eccaf8e289bd79faaa2982401474b887ae6d9e900aa88c998bda22d3f389')
            del required['daemon/paperclip_agent_setup.py']
            del required['daemon/paperclip_panel.py']
            del required['daemon/llama_launchers.py']
            del required['daemon/paperclip_fresh_workspace.py']
        elif record['revision'] in {
            '917b550af8d9e8237d383bb9cfeab919d1648711',
            '0e346785b888603233e81da13ab63b89fda75a02',
            '76011e9cef7987958d51ba66ad2e72803a4e20ef',
            '7facae3b19594caae2e9810787047b6e8e4715be',
        }:
            require(hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest()
                    == '62e7bf11b1a41335e032d470ca8822f07a1f87a76f2f5998aa29ec35e385a755')
            del required['daemon/paperclip_panel.py']
            del required['daemon/llama_launchers.py']
            del required['daemon/paperclip_fresh_workspace.py']
        elif record['revision'] == '1977473c1fd6bd9eab1b5001f98fa12bdad6295a':
            require(hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest()
                    == 'd9a445f819e8230c5b6181853b65b3716de09bf2bef3c763ce49932c698bb29c')
            del required['daemon/llama_launchers.py']
            del required['daemon/paperclip_fresh_workspace.py']
        elif record['revision'] in {
            'b395054c46f1056ab519727bba99bc6b5d5d262a',
            'e04fd13bc86729b64f1778d9033216cfb7824edb',
            'a5b610d06291c6e864f29e015370b8335a2467bd',
        }:
            require(hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest()
                    == '0309af3457ff5c5c89314639a38209cf9411d0e4ed81872cbc1303c64a2eb0ae')
            del required['daemon/paperclip_fresh_workspace.py']
        # The provider's UI varies by build. The source fingerprint above binds its exact bytes.
        optional = files.keys() & (baseline['CORE_702_OPTIONAL'].keys() | {'paperclip-native/dist/ui/index.js'})
        require(files.keys() == required.keys() | optional | {'core-release.json'})
        dirs = {str(d) + '/' for name in files for d in Path(name).parents if d != Path('.')}
        require(all(not name.endswith('/') or name in dirs or name == 'backend/' for name, _ in entries))

    names = {p.name for p in base.iterdir()} - {'installed'}
    require(names <= units | browser and (not names & units or units <= names))
    details = []
    for name in sorted(names):
        path = base / name
        info = protected(path, directory=False, mode=0o644 if name == 'devstackd.service.before' else 0o600)
        require(0 < info.st_size <= 1024 * 1024)
        details.append(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + name)
    if config is not None:
        require(details == sorted(config.splitlines()))
    stamp = baseline['cache_stamp']
    identity = [stamp(base.lstat()), stamp(tree.lstat())]
    identity.extend(stamp((base / name).lstat()) for name in sorted(names))
    identity.extend(stamp((tree / name).lstat()) for name, _ in sorted(entries))
    digest = hashlib.sha256(repr((identity, code, details)).encode()).hexdigest()
    return f'{base.name} {digest}\n'


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def journal():
    reject_mounts(backups)
    try:
        info = protected(marker, directory=False, mode=0o600)
    except FileNotFoundError:
        return ''
    require(0 < info.st_size <= 256)
    return marker.read_bytes().decode('ascii')


def recorded(line, *, allow_absent=False):
    require(re.fullmatch(r'update-[A-Za-z0-9]{8} [0-9a-f]{64}\n', line))
    name = line.partition(' ')[0]
    if allow_absent:
        try:
            (backups / name).lstat()
        except FileNotFoundError:
            return None
    base = baseline['backup_path'](name)
    require(receipt(base) == line)
    return base


def intent(keep, retire):
    pair = keep + retire
    return 'retire ' + hashlib.sha256(pair.encode('ascii')).hexdigest() + '\n' + pair


def publish(expected, updated, keep, retire=None, *, removed=False):
    with tempfile.NamedTemporaryFile(dir=backups, delete=False) as pending:
        try:
            pending.write(updated.encode('ascii'))
            pending.flush()
            os.fsync(pending.fileno())
            require(journal() == expected)
            recorded(keep)
            if removed:
                require(recorded(retire, allow_absent=True) is None)
            elif retire:
                recorded(retire)
            os.replace(pending.name, marker)
            sync(backups)
        finally:
            Path(pending.name).unlink(missing_ok=True)


def finish(keep, retire):
    # Both receipts stay durable until absence has been confirmed. A partial
    # tree is no longer the recorded tree and must be inspected by an operator.
    pair = intent(keep, retire)
    require(journal() == pair and keep.partition(' ')[0] != retire.partition(' ')[0])
    recorded(keep)
    previous = recorded(retire, allow_absent=True)
    if previous is not None:
        require(previous != current and shutil.rmtree.avoids_symlink_attacks)
        sync(backups)
        shutil.rmtree(previous)
    sync(backups)
    publish(pair, keep, keep, retire, removed=True)


identifier, identity, stage, original, token, config = sys.argv[1:]
reject_mounts(backups)
current = baseline['backup_path'](identifier)
require(identity == '%d:%d' % (current.stat().st_dev, current.stat().st_ino))
prior = Path(str(baseline['updater_stage'](stage)) + '.previous')
info = protected(prior, directory=True, mode=0o755)
require(original == f'{info.st_dev}:{info.st_ino}:0:0:755')
reject_mounts(prior)
clean = prior.with_name(prior.name + '-clean')
if token.startswith('legacy-'):
    reject_mounts(clean)
    require(baseline['protected_tree'](clean)[0] == baseline['protected_tree'](current / 'installed')[0])
else:
    require(not os.path.lexists(clean))
if not os.path.lexists(prior / 'core-release.json'):
    # Historical layouts including the explicitly supported #57 stay outside rotation.
    require(not os.path.lexists(prior / 'scripts/core-release.py'))
    if os.path.lexists(current / baseline['SEAL']):
        baseline['verify_backup'](current, current / 'installed')
    print('[update] Preserving unversioned Core history outside automatic retention.')
    sys.exit(0)
snapshot = baseline['legacy_snapshot'](prior)
require(token == (snapshot[3] if snapshot else 'clean'))
source = snapshot[2] if snapshot else baseline['fingerprint'](
    baseline['protected_tree'](prior, executables=executables)[1])
new = receipt(current, source, config)
# Make the fresh snapshot durable before completing any pending retirement.
for directory, _, names in os.walk(current, topdown=False, onerror=baseline['walk_error']):
    for name in names:
        sync(Path(directory) / name)
    sync(directory)
require(receipt(current, source, config) == new)
old = journal()
if old.startswith('retire '):
    lines = old.splitlines(keepends=True)
    require(len(lines) == 3)
    _, keep, retire = lines
    finish(keep, retire)
    old = keep
if not old:
    publish('', new, new)
elif old != new:
    require(recorded(old) != current)
    publish(old, intent(new, old), new, old)
    finish(new, old)
PYTHON
}

rollback() {
  local status="$1" code_restored=0 hosts_ready=1 helper_unit_restored=1 browser_restored=0 browser_tools
  local before_swap=0 moved_to_prior=0
  trap - ERR INT TERM
  set +e
  # The first rename can fail while this descriptor still owns the project
  # lock, before a prior directory exists. Reacquire only around a real
  # directory restore; keep the outer executor lock until acceptance.
  flock -u "$project_lock_fd"
  if [[ -n "$unit_tmp" ]]; then rm -f -- "$unit_tmp"; fi
  # old_moved is armed before mv so a signal cannot hide a completed rename.
  # The directory identities distinguish that case from a failed first mv.
  if [[ "$old_moved" -eq 1 && -n "$payload_before_rename" &&
        "$(payload_identity "$prior_dir")" == "$payload_before_rename" ]] &&
     { [[ ! -e /opt/devstack && ! -L /opt/devstack ]] ||
       [[ -n "$staged_payload_before_rename" &&
          "$(payload_identity /opt/devstack)" == "$staged_payload_before_rename" ]]; }; then
    moved_to_prior=1
  elif [[ ! -e "$prior_dir" && ! -L "$prior_dir" ]] &&
       { [[ "$old_moved" -eq 0 ]] ||
         { [[ -n "$payload_before_rename" && "$(payload_identity /opt/devstack)" == "$payload_before_rename" ]] &&
           /usr/bin/python3 -I -S "$baseline_tool" verify-update-source "$source_snapshot"; }; }; then
    before_swap=1
  else
    echo 'CRITICAL: previous Core directory identity is unconfirmed; inspect the protected backup.' >&2
    # Browser rollback and the notification worker can load code from these paths.
    echo 'Browser recovery and notification timer restart deferred; retaining update evidence.' >&2
    flock -u "$executor_lock_fd"
    echo "Previous-code backup: $backup_dir/installed" >&2
    exit "$status"
  fi
  if [[ "${source_snapshot:-}" == a231-source-* && ( "$moved_to_prior" -eq 1 || "$helper_stopped" -eq 1 ) ]]; then
    local cache_scope=installed
    if [[ "$moved_to_prior" -eq 1 ]]; then cache_scope=previous; fi
    # Keep the witnessed release inode, but never start the old native owner
    # or the recovery launcher against its previous bytecode.
    if { [[ "$cache_scope" == previous ]] ||
         { [[ "$(systemctl show -p ActiveState --value devstackd.service)" == inactive &&
              "$(systemctl show -p MainPID --value devstackd.service)" == 0 &&
              "$(systemctl show -p ControlPID --value devstackd.service)" == 0 ]] &&
           { [[ "$native_socket_was_active" -eq 0 ]] ||
             [[ "$(systemctl show -p ActiveState --value devstack-paperclip-native.socket)" == inactive ]]; }; }; } &&
       flock -x "$project_lock_fd" &&
       source_snapshot="$(/usr/bin/python3 -I -S "$baseline_tool" prepare-a231-rollback \
           "$stage_dir" "$cache_scope" "$source_snapshot")"; then
      flock -u "$project_lock_fd"
    else
      echo 'CRITICAL: cache-free previous Core could not be verified; inspect the protected backup.' >&2
      flock -u "$project_lock_fd"
      flock -u "$executor_lock_fd"
      echo "Previous-code backup: $backup_dir/installed" >&2
      exit "$status"
    fi
  fi
  if [[ "$core_unit_changed" -eq 1 ]]; then
    # The old daemon does not report watchdog progress. Restore the prior
    # configuration before starting it, but retain the cache-free entrypoint.
    if [[ "$moved_to_prior" -ne 1 ]] || ! restore_helper_unit; then
      echo 'CRITICAL: previous helper unit restoration failed; inspect the protected backup.' >&2
      hosts_ready=0
      helper_unit_restored=0
    fi
  fi
  if [[ "$notice_units_created" -eq 1 ]]; then
    systemctl disable --now devstack-notifications.timer
    systemctl stop devstack-notifications.service
    rm -f -- /etc/systemd/system/devstack-notifications.service /etc/systemd/system/devstack-notifications.timer
    systemctl daemon-reload
  fi
  if [[ -n "${browser_publication_release:-}" ]]; then
    # Publication may have committed even without newly prepared artifacts.
    # Withdraw only this generation while its code and the outer lock are live.
    if ! browser_step /opt/devstack discard-candidate "$browser_publication_release"; then
      hosts_ready=0
      echo 'Could not discard the candidate browser receipt before restoring Core.' >&2
    fi
  fi
  if [[ -n "${browser_migration_receipt:-}" &&
        ( -e "$browser_migration_receipt" || -L "$browser_migration_receipt" ) ]]; then
    # Undo only artifacts prepared by this updater, including an exact
    # template upgrade. A reused site has no preparation receipt.
    if ! /bin/bash /opt/devstack/scripts/install-browser-local.sh --rollback-update "$backup_dir"; then
      hosts_ready=0
      echo 'Could not clean up the prepared browser vhost; inspect the protected backup.' >&2
    fi
  fi
  if [[ -f "$backup_dir/devstack-manager.before.conf" ]]; then
    local site_tools=/opt/devstack
    if [[ ! -f "$site_tools/daemon/panel_routing.py" ]]; then site_tools="$prior_dir"; fi
    if ! browser_step "$site_tools" restore-site; then
      hosts_ready=0
      echo 'Could not restore the previous protected local route; inspect the retained backup.' >&2
    fi
  fi
  if [[ "$moved_to_prior" -eq 1 ]]; then
    echo 'UPDATE FAILED — restoring previous installed application...' >&2
    # A starting Python helper can recreate the old directory while
    # writing its import cache if it runs between the two renames.
    helper_stopped=1
    systemctl stop devstackd
    flock -x "$project_lock_fd"
    # The exclusive executor guard has remained held since the verified
    # idle pre-swap check. An unhealthy new controller need not execute
    # before we restore the previous code.
    local restore_dir="$prior_dir"
    if [[ -d "$clean_prior_dir" ]]; then restore_dir="$clean_prior_dir"; fi
    if [[ ! -e /opt/devstack ]] || mv -T -- /opt/devstack "$stage_dir.failed"; then
      if mv -T -- "$restore_dir" /opt/devstack; then
        code_restored=1
        helper_stopped=1
        if [[ "$restore_dir" == "$clean_prior_dir" ]]; then rm -rf -- "$prior_dir"; fi
      fi
    fi
    flock -u "$project_lock_fd"
    if [[ -d "$prior_dir" ]]; then
      echo 'CRITICAL: automatic rollback failed; restore from protected backup!' >&2
    fi
    if [[ "$code_restored" -ne 1 ]]; then
      hosts_ready=0
      helper_unit_restored=0
    fi
  fi
  if [[ "$helper_stopped" -eq 1 && "$core_unit_changed" -eq 0 &&
        ( "$before_swap" -eq 1 || "$code_restored" -eq 1 ) && -n "$next_unit_digest" ]]; then
    # Normalize only the exact old unit that we already verified and staged.
    if helper_unit_is_protected &&
       cmp -s "$unit_path" "$backup_dir/devstackd.service.before" &&
       [[ -f "$backup_dir/devstackd.service.next" && ! -L "$backup_dir/devstackd.service.next" &&
          "$(sha256sum < "$backup_dir/devstackd.service.next")" == "$next_unit_digest" ]] &&
       [[ "$(systemctl show -p ActiveState --value devstackd.service)" == inactive &&
          "$(systemctl show -p MainPID --value devstackd.service)" == 0 &&
          "$(systemctl show -p ControlPID --value devstackd.service)" == 0 ]] &&
       restore_helper_unit; then
      if [[ "$before_swap" -eq 1 ]]; then
        echo 'Restored the verified previous helper unit after a pre-swap abort.' >&2
      fi
    else
      echo 'CRITICAL: previous helper unit restoration failed; inspect the protected backup.' >&2
      hosts_ready=0
      helper_unit_restored=0
    fi
  fi
  if [[ "$helper_stopped" -eq 1 ]]; then
    if [[ "$helper_unit_restored" -ne 1 ]] || ! restart_helper || ! systemctl reload php8.5-fpm; then
      hosts_ready=0
      echo 'CRITICAL: previous-code service restart failed; inspect the protected backup.' >&2
    elif ! restore_native_socket; then
      echo 'The previously active native Paperclip socket could not be restored after rollback.' >&2
    fi
  fi
  if [[ "$browser_disarm_started" -eq 1 ]]; then
    browser_tools=/opt/devstack
    if [[ -z "$baseline_id" && -d "$stage_dir.failed" ]]; then
      browser_tools="$stage_dir.failed"
    elif [[ -z "$baseline_id" && -d "$stage_dir" ]]; then
      browser_tools="$stage_dir"
    fi
    # The exact prior receipt must match the installed file and a live HTTPS
    # witness even if the first application rename failed before moving Core.
    if [[ "$hosts_ready" -eq 1 ]] && browser_step "$browser_tools" restore; then
      browser_restored=1
    else
      hosts_ready=0
      browser_step "$browser_tools" withdraw || echo 'Review the prior browser inventory before running Hosts Sync.' >&2
      echo 'Previous browser HTTPS is unconfirmed; Windows Hosts Sync was not requested.' >&2
    fi
  fi
  if [[ "$notice_timer_was_active" -eq 1 ]]; then
    if { [[ "$code_restored" -eq 1 ]] ||
         { [[ "$before_swap" -eq 1 && -n "$notice_payload_before_update" && -n "${source_snapshot:-}" &&
              "$(payload_identity /opt/devstack)" == "$notice_payload_before_update" ]] &&
           /usr/bin/python3 -I -S "$baseline_tool" verify-update-source "$source_snapshot"; }; } &&
       protected_code_file /opt/devstack/scripts/notifications-worker.php; then
      systemctl start devstack-notifications.timer
    else
      echo 'Notification timer restart deferred; the previous payload was not verified.' >&2
    fi
  fi
  if [[ "$hosts_ready" -eq 1 && ( "$before_swap" -eq 1 || "$code_restored" -eq 1 ) ]]; then
    if [[ -d "$stage_dir" ]]; then rm -rf -- "$stage_dir"; fi
    if [[ -d "$stage_dir.failed" ]]; then rm -rf -- "$stage_dir.failed"; fi
    if [[ "$before_swap" -eq 1 && "${source_snapshot:-}" == legacy-* && -d "$clean_prior_dir" ]]; then
      rm -rf -- "$clean_prior_dir"
    fi
  else
    echo 'Rollback incomplete; retaining temporary Core directories for review.' >&2
  fi
  flock -u "$executor_lock_fd"
  if [[ "$hosts_ready" -eq 1 && ( "$code_restored" -eq 1 || "$browser_restored" -eq 1 ) ]]; then
    browser_step /opt/devstack notify || echo 'Could not request the existing Windows Hosts task after rollback.' >&2
  fi
  echo "Previous-code backup: $backup_dir/installed" >&2
  exit "$status"
}
trap 'rollback "$?"' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo '[update] Backing up existing installed code (root-only)...'
flock -x "$project_lock_fd"
if [[ "$notice_timer_was_active" -eq 1 ]]; then
  notice_payload_before_update="$(payload_identity /opt/devstack)"
fi
source_snapshot="$(/usr/bin/python3 -I -S "$baseline_tool" capture-update "${backup_dir##*/}")"
flock -u "$project_lock_fd"
if [[ "$source_snapshot" == legacy-* ]]; then
  echo '[update] Recorded legacy Python cache and prepared a source-only backup.'
  cp -a -- "$backup_dir/installed" "$clean_prior_dir"
elif [[ "$source_snapshot" == reviewed-source-* || "$source_snapshot" == a231-source-* ]]; then
  # Retain the original directory for rollback so the existing browser
  # receipt still matches the same release inode. The helper is cache-free.
  echo '[update] Verified reviewed predecessor and prepared a protected source backup.'
fi

if [[ -n "$baseline_id" ]]; then
  echo '[update] Staging the sealed #57 baseline...'
  cp -a -- "/var/backups/devstack/$baseline_id/installed/." "$stage_dir/"
  /usr/bin/python3 -I -S "$baseline_tool" verify-stage "$baseline_id" "$stage_dir"
else
  if /usr/bin/python3 -I -S "$baseline_tool" seal "${backup_dir##*/}"; then
    echo "Supported #57 rollback backup: ${backup_dir##*/}"
  else
    status="$?"
    [[ "$status" -eq 3 ]]
  fi
  echo '[update] Staging updated application without changing live files...'
  cp -a "$backup_dir/installed/." "$stage_dir/"
  # Retire only the old installed Web Push code; previous-code backup is kept.
  rm -f -- "$stage_dir/push-helper.php" "$stage_dir/scripts/notification-push.py"
  stage_args=(stage "$stage_dir")
  if [[ -n "$expected_sha" ]]; then stage_args+=("$expected_sha"); fi
  /usr/bin/python3 -I -S "$src/scripts/core-release.py" "${stage_args[@]}"
  # These executables are outside the Core inventory. Preserve only the
  # reviewed recovery launcher already installed and copied byte-for-byte.
  kept_executables=()
  for name in paperclip-runnerd recover-owner; do
    previous="/opt/devstack/paperclip-native/$name"
    staged="$stage_dir/paperclip-native/$name"
    if protected_code_file "$previous" &&
        [[ "$(stat -c '%a %g' -- "$previous")" == '755 0' ]] &&
        [[ ! -L "${staged%/*}" && ! -L "$staged" && -f "$staged" ]] &&
        [[ "$(stat -c '%h' -- "$staged")" == 1 ]] &&
        cmp -s -- "$previous" "$staged"; then
      if [[ "$name" == recover-owner ]]; then
        launcher_hash="$(sha256sum < "$previous")"
        # Preserve #236, #245 and #246 on forward updates only. Historical
        # source and rollback inventories keep their original pins.
        case "${launcher_hash%% *}" in
          70493793a2575b4a4fd8472f5ef7596a9a13918b1afb01a450b67e5defc2e9f4|\
          8fa8c9908b3376b796e934b7e0514fff2c1616434e23c6e179cf762d1773defa|\
          e0c47b43cfca99ff2b4ad5134fa4e758148faac6a8c4d73197cd07dc49a1803c) ;;
          *) continue ;;
        esac
      fi
      kept_executables+=("$staged")
    fi
  done
  chown -R root:root "$stage_dir"
  find "$stage_dir" -type d -exec chmod 0755 {} +
  find "$stage_dir" -type f -exec chmod 0644 {} +
  if (( ${#kept_executables[@]} )); then chmod 0755 -- "${kept_executables[@]}"; fi
fi

# Check even a legacy installation using the protected staged verifier
# before changing live configuration or stopping any services.
flock -x "$project_lock_fd"
guard_idle
flock -u "$project_lock_fd"

echo '[update] Validating staged code and active web server configuration...'
php -l "$stage_dir/public/index.php"
php -l "$stage_dir/security.php"
php -l "$stage_dir/mail-preview.php"
php -l "$stage_dir/notifications.php"
if [[ -z "$baseline_id" ]]; then
  php -l "$stage_dir/versions.php"
  php -l "$stage_dir/paperclip-admin.php"
fi
php -l "$stage_dir/scripts/notifications-worker.php"
php -r 'exit(extension_loaded("pdo_sqlite") && extension_loaded("mbstring") ? 0 : 1);'
php -l "$stage_dir/scripts/set-password.php"
php -l "$stage_dir/scripts/configure-auth.php"
python3 - "$stage_dir" "$baseline_id" <<'PY'
import pathlib
import sys
root = pathlib.Path(sys.argv[1])
files = ('daemon/devstackd.py', 'daemon/extension_manifest.py', 'daemon/extension_instructions.py', 'daemon/extension_instruction_worker.py', 'daemon/wsl_ca.py', 'daemon/project_frameworks.py', 'daemon/project_isolation_preflight.py', 'daemon/project_pilot.py', 'daemon/project_runtime_identity.py', 'daemon/project_idmap.py', 'daemon/project_mounts.py', 'daemon/project_access.py', 'daemon/project_data_views.py', 'daemon/project_runtime.py', 'daemon/project_http.py', 'daemon/project_lifecycle.py', 'daemon/managed_services.py', 'framework-installers/common.py', 'framework-installers/registry.py', 'framework-installers/runner.py', 'framework-installers/laravel/adapter.py', 'scripts/list-domains.py', 'scripts/watch-domains.py')
if not sys.argv[2]:
    files += ('scripts/project_db.py', 'scripts/cleanup-failed-db.py', 'daemon/project_removal.py', 'daemon/github_access.py', 'daemon/github_connection.py', 'daemon/github_installation.py',
              'daemon/github_projects.py', 'daemon/github_transport.py', 'daemon/github_relay.py', 'daemon/github_channel.py')
    files += ('daemon/project_local_git.py', 'daemon/windows_widgets_version.py', 'daemon/panel_domains.py', 'daemon/panel_routing.py', 'scripts/core-release.py')
    files += ('daemon/project_executor.py', 'daemon/project_registered_executor.py',
              'daemon/project_executor_sessions.py', 'daemon/paperclip_pc01.py', 'daemon/paperclip_admin.py', 'daemon/paperclip_projects.py', 'daemon/paperclip_agent_setup.py', 'daemon/paperclip_panel.py', 'daemon/llama_launchers.py', 'daemon/paperclip_qwen.py',
              'daemon/paperclip_project_cap.py', 'daemon/paperclip_maintenance.py', 'daemon/paperclip_codex_fixture.py', 'daemon/paperclip_native_exec.py', 'daemon/paperclip_native_owner.py', 'daemon/paperclip_native_lifetime.py', 'daemon/paperclip_native_postdrain.py', 'daemon/paperclip_fresh_workspace.py',
              'scripts/devstack-baseline.py')
for rel in files:
    path = root / rel
    compile(path.read_bytes(), str(path), 'exec')
print('Staged Python syntax OK')
PY
nginx -t
php-fpm8.5 -t

# Only replace an exact previously shipped unit. Stage its watchdog and code
# together, so rollback never starts an old daemon under a new watchdog.
unit_path=/etc/systemd/system/devstackd.service
watchdog_unit="$stage_dir/scripts/devstackd.service"
new_unit="$watchdog_unit"
if [[ -n "$baseline_id" ]]; then
  # The sealed #57 tree keeps its original unit file for exact verification.
  # Authenticate the current unit template before using it as a reference.
  watchdog_unit=/opt/devstack/scripts/devstackd.service
  protected_code_file "$watchdog_unit"
  case "$(sha256sum < "$watchdog_unit")" in
    'd31d641587958d6f455e7d67c8ecb674f6f8bd5639dab3c70727ae48834760d9  -'|\
    'd2fe2f4dacd4e481525883df522e9206e4061da5ac966ab481247391fb94a0ab  -') ;;
    *) echo 'Unknown installed DevStack helper template; refusing baseline rollback.' >&2; false ;;
  esac
  new_unit="$backup_dir/devstackd.baseline.service"
  sed -e '/^NotifyAccess=main$/d' -e '/^WatchdogSec=180s$/d' -e '/^WatchdogSignal=SIGKILL$/d' \
    "$watchdog_unit" > "$new_unit"
fi
grep -Fxq "ExecStart=$helper_command" "$new_unit"
helper_unit_is_protected() {
  [[ -f "$unit_path" && ! -L "$unit_path" &&
     "$(stat -c '%u:%g:%a:%h' -- "$unit_path")" == 0:0:644:1 &&
     "$(systemctl show -p FragmentPath --value devstackd.service)" == "$unit_path" ]]
}
if ! helper_unit_is_protected; then
  echo 'Unexpected DevStack helper unit location or protection; refusing update.' >&2
  false
fi
helper_unit_changed() {
  local source="$1"
  unit_tmp="$(mktemp /etc/systemd/system/.devstackd-XXXXXXXX)" || return 1
  install -m 0644 -o root -g root "$source" "$unit_tmp" && mv -T -- "$unit_tmp" "$unit_path" || return 1
  unit_tmp=''
  systemctl daemon-reload
}

restore_helper_unit() {
  local source="$backup_dir/devstackd.service.rollback"
  [[ -f "$source" && ! -L "$source" && "$(stat -c '%u:%g:%a:%h' -- "$source")" == 0:0:600:1 ]] &&
    [[ -n "$rollback_unit_digest" && "$(sha256sum < "$source")" == "$rollback_unit_digest" ]] &&
    helper_unit_changed "$source"
}

# Bind only the optional files produced by this invocation, before the health check.
backup_config=''
remember_config() {
  local name digest
  for name in "$@"; do
    protected_code_file "$backup_dir/$name" &&
      digest="$(sha256sum < "$backup_dir/$name")" || { backup_config=invalid; return 0; }
    backup_config+="${digest%% *}  $name"$'\n'
  done
}
if ! cmp -s "$unit_path" "$new_unit"; then
  previous_unit=/opt/devstack/scripts/devstackd.service
  if ! protected_code_file "$previous_unit"; then
    echo 'Missing or unprotected previous DevStack helper template; refusing update.' >&2
    false
  fi
  old_launch='s|^ExecStart=.*|ExecStart=/usr/bin/python3 /opt/devstack/daemon/devstackd.py|'
  prior_unit="$backup_dir/devstackd.pre-watchdog.service"
  sed -e '/^NotifyAccess=main$/d' -e '/^WatchdogSec=180s$/d' -e '/^WatchdogSignal=SIGKILL$/d' \
    "$new_unit" > "$prior_unit"
  rollback_unit="$backup_dir/devstackd.service.rollback"
  if cmp -s "$unit_path" <(sed -e "$old_launch" "$prior_unit") ||
     cmp -s "$unit_path" <(sed -e "$old_launch" \
       -e '/^After=local-fs.target nginx.service php8.5-fpm.service$/s/$/ mariadb.service/' \
       -e '/^Wants=nginx.service php8.5-fpm.service$/s/$/ mariadb.service/' "$prior_unit"); then
    # The known legacy unit may pull in MariaDB. Derive a safe restart from
    # the previous payload so its watchdog still matches the previous daemon.
    sed -e "s|^ExecStart=.*|ExecStart=$helper_command|" \
      -e '/^After=local-fs.target nginx.service php8.5-fpm.service mariadb.service$/s/ mariadb.service$//' \
      -e '/^Wants=nginx.service php8.5-fpm.service mariadb.service$/s/ mariadb.service$//' \
      "$previous_unit" > "$rollback_unit"
    if ! cmp -s "$rollback_unit" "$prior_unit" && ! cmp -s "$rollback_unit" "$watchdog_unit"; then
      echo 'Unexpected previous DevStack helper unit in the installed payload; refusing update.' >&2
      false
    fi
  elif { cmp -s "$unit_path" "$prior_unit" || cmp -s "$unit_path" "$watchdog_unit"; } &&
       cmp -s "$unit_path" <(sed "s|^ExecStart=.*|ExecStart=$helper_command|" "$previous_unit"); then
    install -m 0600 -o root -g root "$unit_path" "$rollback_unit"
  else
    echo 'DevStack helper unit has custom changes; review them before upgrading.' >&2
    false
  fi
  cp -a -- "$unit_path" "$backup_dir/devstackd.service.before"
  rollback_unit_digest="$(sha256sum < "$rollback_unit")"
  # Retain this copy across the payload rename.
  install -m 0600 -o root -g root "$new_unit" "$backup_dir/devstackd.service.next"
  next_unit_digest="$(sha256sum < "$backup_dir/devstackd.service.next")"
  remember_config devstackd.pre-watchdog.service devstackd.service.before devstackd.service.next devstackd.service.rollback
fi
# Capture an already verified browser for rollback and re-witness it rather
# than rebuilding its certificates. The legacy migration happens last.
if [[ -e "$browser_inventory" || -L "$browser_inventory" ]]; then
  browser_tools="$stage_dir"
  if [[ -n "$baseline_id" ]]; then browser_tools=/opt/devstack; fi
  browser_step "$browser_tools" capture
fi

if [[ -f "$browser_backup" ]]; then
  remember_config panel-domains.before.json
  browser_disarm_started=1
  browser_step "$browser_tools" withdraw
fi

# The explicitly selected historical baseline has its own legacy dashboard.
# This is not a browser fallback for the currently installed release.
if [[ -n "$baseline_id" && -f /opt/devstack/daemon/panel_routing.py ]]; then
  browser_step /opt/devstack legacy-site
fi

echo '[update] Swapping installed code and restarting the helper...'
# Keep the previous application in /opt for same-filesystem atomic renames.
if [[ "$notice_timer_was_active" -eq 1 ]]; then systemctl stop devstack-notifications.timer; fi
systemctl stop devstack-notifications.service 2>/dev/null || true

# Earlier installations can have a root-owned web state directory. The
# unprivileged collector must be able to create/open its SQLite journal.
# Repair only this fixed, private directory, never recursively chown its
# contents or follow a symlink. Existing sessions, journals and keys stay put.
if [[ -L /var/lib/devstack-web || ( -e /var/lib/devstack-web && ! -d /var/lib/devstack-web ) ]]; then
  echo 'Unsafe DevStack web state directory; refusing update.' >&2
  false
fi
install -d -m 0700 -o devstackweb -g devstackweb /var/lib/devstack-web
# Create a missing session directory as the web account, not as root.
runuser -u devstackweb -- mkdir -p -m 0700 /var/lib/devstack-web/sessions

helper_stopped=1
systemctl stop devstackd
flock -x "$project_lock_fd"
if ! guard_idle; then
  flock -u "$project_lock_fd"
  false
fi
if ! /usr/bin/python3 -I -S "$baseline_tool" verify-update-source "$source_snapshot"; then
  flock -u "$project_lock_fd"
  false
fi
if [[ -z "$baseline_id" ]] && ! /usr/bin/python3 -I -S "$baseline_tool" check-clean "$stage_dir"; then
  flock -u "$project_lock_fd"
  false
fi
[[ ! -e "$prior_dir" && ! -L "$prior_dir" ]]
payload_before_rename="$(payload_identity /opt/devstack)"
staged_payload_before_rename="$(payload_identity "$stage_dir")"
[[ -n "$payload_before_rename" && -n "$staged_payload_before_rename" ]]
old_moved=1
mv -T -- /opt/devstack "$prior_dir"
mv -T -- "$stage_dir" /opt/devstack
flock -u "$project_lock_fd"
if [[ -f "$backup_dir/devstackd.service.next" ]]; then
  cmp -s "$unit_path" "$backup_dir/devstackd.service.before"
  core_unit_changed=1
  helper_unit_changed "$backup_dir/devstackd.service.next"
else
  systemctl daemon-reload
fi
restart_helper
# The historical Core-only baseline does not provide the native owner.
if [[ -z "$baseline_id" ]] && ! restore_native_socket; then
  echo 'The previously active native Paperclip socket could not be restored after update.' >&2
  false
fi
helper_stopped=0
systemctl reload php8.5-fpm

for service in devstackd nginx php8.5-fpm; do
  if ! systemctl is-active --quiet "$service"; then
    echo "Required DevStack service is inactive: $service" >&2
    false
  fi
done

# Install the optional notification collector's fixed units once. Never
# overwrite unknown administrator-owned unit definitions on a code update.
if [[ ! -e /etc/systemd/system/devstack-notifications.service && ! -e /etc/systemd/system/devstack-notifications.timer ]]; then
  notice_units_created=1
  install -m 0644 -o root -g root /opt/devstack/scripts/devstack-notifications.{service,timer} /etc/systemd/system/
  systemctl daemon-reload
else
  for item in devstack-notifications.service devstack-notifications.timer; do
    cmp -s "/opt/devstack/scripts/$item" "/etc/systemd/system/$item" || { echo "Notification unit differs: $item" >&2; false; }
  done
fi
# A live timer alone is not proof that its one-shot worker can open SQLite.
# Run the actual restricted systemd service before accepting the update.
systemctl start devstack-notifications.service
[[ "$(systemctl show -p Result --value devstack-notifications.service)" == success ]]
[[ "$(systemctl show -p ExecMainStatus --value devstack-notifications.service)" == 0 ]]
systemctl enable --now devstack-notifications.timer
systemctl is-active --quiet devstack-notifications.timer
if [[ -z "$baseline_id" ]]; then
  /usr/bin/python3 -I -S "$baseline_tool" check-clean /opt/devstack
fi

# Commit the browser witness only after all regular service/cleanliness
# checks. A legacy installation uses the same protected preparer as a fresh
# one. The explicitly selected old baseline does not provide this browser.
if [[ -z "$baseline_id" ]]; then
  browser_step /opt/devstack private-site
  if [[ -f "$backup_dir/devstack-manager.before.conf" ]]; then remember_config devstack-manager.before.conf; fi
  # Even a previously published site must carry the private callback route.
  /bin/bash /opt/devstack/scripts/install-browser-local.sh --prepare-update "$backup_dir"
  browser_publication_release="$(browser_step /opt/devstack candidate-release)"
  browser_step /opt/devstack publish "$browser_publication_release"
fi

echo '[update] Checking the live HTTPS dashboard...'
dashboard_healthy() {
  [[ -S /run/devstack/control.sock ]] || return 1
  if [[ -z "$baseline_id" ]]; then
    /usr/bin/python3 -I -S /opt/devstack/scripts/core-release.py check-dashboard /opt/devstack
  else
    curl -kfsS --noproxy '*' --max-time 8 --resolve devstack.test:443:127.0.0.1 \
      https://devstack.test/ | grep -Fq '<div id="root"></div>'
  fi
}
healthy=0
for attempt in 1 2 3 4 5; do
  if dashboard_healthy; then
    healthy=1
    break
  fi
  sleep 1
done
if [[ "$healthy" -ne 1 ]]; then
  echo 'Dashboard health check failed after deployment.' >&2
  false
fi

# The release/services and browser decision are now committed. Cleaning old
# temporary code is not an activation failure after the receipt is closed.
trap - ERR INT TERM
old_moved=0
retirement_status=clean
if [[ -z "$baseline_id" ]] && ! retention_source_verified; then
  echo 'The new Core is active but its identity is unconfirmed; deferring cleanup and Windows handoff.' >&2
  flock -u "$executor_lock_fd"
  exit 1
fi
if ! rm -f -- "$browser_migration_receipt"; then
  retirement_status=blocked
  echo 'The new Core is active; could not retire its protected browser preparation record.' >&2
fi
if [[ "$retirement_status" == clean && -z "$baseline_id" ]] && ! retain_core_backup; then
  retirement_status=warning
  echo "WARNING: The new Core is active; backup retention incomplete. Review /var/backups/devstack/.automatic-core-v1, $backup_dir and the previous Core directory." >&2
fi
if [[ "$retirement_status" == clean ]] && ! rm -rf -- "$prior_dir" "$clean_prior_dir"; then
  retirement_status=warning
  echo 'WARNING: The new Core is active; review the retained temporary Core directories.' >&2
fi
flock -u "$executor_lock_fd"
browser_step /opt/devstack notify || echo 'Could not request the existing Windows Hosts task after update.' >&2
# Exit status gates Windows handoff, including from an older update.sh.
# A browser receipt failure still blocks it. Maintenance warnings do not.
if [[ "$retirement_status" == blocked ]]; then exit 1; fi
if [[ "$retirement_status" == warning ]]; then exit 0; fi
if [[ -n "$baseline_id" ]]; then
  echo 'DevStack rollback to the verified #57 baseline successful.'
else
  echo 'DevStack update successful.'
fi
echo "Previous-code backup kept at: $backup_dir/installed"
echo 'Persistent state, project code, MariaDB/Redis service state and mkcert CA were preserved.'
if [[ "$core_unit_changed" -eq 1 ]]; then
  echo "Previous helper unit kept at: $backup_dir/devstackd.service.before"
fi
