#!/usr/bin/env bash
# Root-only second stage for scripts/update.sh and installed baseline rollback.
# Stages files, backs up the previous code, verifies syntax, swaps directories,
# checks live services and automatically restores the old code on failure.
# Preserves project/state data. The known legacy helper unit is independently
# corrected so a rollback cannot read cached code or start an optional database.
set -Eeuo pipefail
umask 077

baseline_id=''
if [[ "$EUID" -ne 0 ]]; then
  echo 'Use sudo through scripts/update.sh or the installed rollback entry point.' >&2
  exit 2
fi
if [[ "$#" -eq 2 && "$1" == --rollback-baseline ]]; then
  if [[ "${BASH_SOURCE[0]}" != /opt/devstack/scripts/apply-update.sh ||
        ! "$2" =~ ^update-[A-Za-z0-9]{8}$ ]]; then
    echo 'Use the installed rollback entry point with a protected update backup ID.' >&2
    exit 2
  fi
  baseline_id="$2"
  baseline_tool=/opt/devstack/scripts/devstack-baseline.py
elif [[ "$#" -eq 0 && -v SUDO_USER && "$SUDO_USER" != root ]]; then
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

  if [[ -L "$src/framework-installers" || -L "$src/framework-installers/laravel" ]]; then
    echo 'Unsafe adapter source directory.' >&2
    exit 1
  fi

  for file in backend/public/index.php backend/public/index.html backend/public/sw.js backend/public/manifest.webmanifest backend/public/pwa/icon-192.png backend/public/pwa/icon-512.png backend/public/pwa/devstack.svg backend/security.php backend/mail-preview.php backend/notifications.php \
      daemon/devstackd.py daemon/extension_manifest.py daemon/extension_instructions.py daemon/extension_instruction_worker.py daemon/wsl_ca.py daemon/project_frameworks.py daemon/project_isolation_preflight.py daemon/project_pilot.py daemon/project_executor.py daemon/project_registered_executor.py daemon/project_executor_sessions.py daemon/project_runtime_identity.py daemon/project_idmap.py daemon/project_mounts.py daemon/project_access.py daemon/project_data_views.py daemon/project_runtime.py daemon/project_http.py daemon/project_lifecycle.py daemon/managed_services.py daemon/service-catalog.json framework-installers/README.md framework-installers/laravel/README.md framework-installers/catalog.json framework-installers/common.py framework-installers/registry.py framework-installers/runner.py framework-installers/laravel/__init__.py framework-installers/laravel/adapter.py scripts/list-domains.py scripts/watch-domains.py \
      scripts/set-password.php scripts/configure-auth.php scripts/notifications-worker.php scripts/apply-update.sh scripts/devstack-baseline.py scripts/devstack-notifications.service scripts/devstack-notifications.timer scripts/devstackd.service; do
    if [[ ! -f "$src/$file" || -L "$src/$file" ]]; then
      echo "Missing or unsafe source file: $file" >&2
      exit 1
    fi
  done
  if [[ ! -d "$src/backend/public/assets" || -L "$src/backend/public/assets" ]]; then
    echo 'Frontend is not built or assets directory is unsafe.' >&2
    exit 1
  fi
  if [[ -n "$(find "$src/backend/public/assets" -type l -print -quit)" ]]; then
    echo 'Refusing symlinks inside frontend build assets.' >&2
    exit 1
  fi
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
  check_helper_launch && systemctl restart devstackd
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
stage_dir="$(mktemp -d /opt/.devstack-stage.XXXXXXXX)"
prior_dir="$stage_dir.previous"
clean_prior_dir="$stage_dir.previous-clean"
old_moved=0
helper_stopped=0
notice_units_created=0
core_unit_changed=0
unit_tmp=''
notice_timer_was_active=0
if systemctl is-active --quiet devstack-notifications.timer; then notice_timer_was_active=1; fi

rollback() {
  local status="$1"
  trap - ERR INT TERM
  set +e
  if [[ -n "$unit_tmp" ]]; then rm -f -- "$unit_tmp"; fi
  if [[ "$core_unit_changed" -eq 1 ]]; then
    echo 'The compatible cache-free helper unit is retained; the prior unit is in the protected backup.' >&2
  fi
  if [[ "$notice_units_created" -eq 1 ]]; then
    systemctl disable --now devstack-notifications.timer
    systemctl stop devstack-notifications.service
    rm -f -- /etc/systemd/system/devstack-notifications.service /etc/systemd/system/devstack-notifications.timer
    systemctl daemon-reload
  fi
  if [[ "$old_moved" -eq 1 && -d "$prior_dir" ]]; then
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
        helper_stopped=1
        if [[ "$restore_dir" == "$clean_prior_dir" ]]; then rm -rf -- "$prior_dir"; fi
      fi
    fi
    flock -u "$project_lock_fd"
    if [[ -d "$prior_dir" ]]; then
      echo 'CRITICAL: automatic rollback failed; restore from protected backup!' >&2
    fi
  fi
  if [[ "$helper_stopped" -eq 1 ]] && { ! restart_helper || ! systemctl reload php8.5-fpm; }; then
    echo 'CRITICAL: previous-code service restart failed; inspect the protected backup.' >&2
  fi
  if [[ "$notice_timer_was_active" -eq 1 ]]; then systemctl start devstack-notifications.timer; fi
  if [[ -d "$stage_dir" ]]; then rm -rf -- "$stage_dir"; fi
  if [[ -d "$stage_dir.failed" ]]; then rm -rf -- "$stage_dir.failed"; fi
  if [[ ! -d "$prior_dir" && -d "$clean_prior_dir" ]]; then rm -rf -- "$clean_prior_dir"; fi
  echo "Previous-code backup: $backup_dir/installed" >&2
  exit "$status"
}
trap 'rollback "$?"' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM

echo '[update] Backing up existing installed code (root-only)...'
flock -x "$project_lock_fd"
source_snapshot="$(/usr/bin/python3 -I -S "$baseline_tool" capture-update "${backup_dir##*/}")"
flock -u "$project_lock_fd"
if [[ "$source_snapshot" == legacy-* ]]; then
  echo '[update] Recorded legacy Python cache and prepared a source-only backup.'
  cp -a -- "$backup_dir/installed" "$clean_prior_dir"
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
  install -m 0644 -o root -g root "$src/backend/security.php" "$stage_dir/security.php"
  install -m 0644 -o root -g root "$src/backend/mail-preview.php" "$stage_dir/mail-preview.php"
  for item in notifications.php; do
    install -m 0644 -o root -g root "$src/backend/$item" "$stage_dir/$item"
  done
  install -m 0644 -o root -g root "$src/backend/public/index.php" "$stage_dir/public/index.php"
  install -m 0644 -o root -g root "$src/backend/public/index.html" "$stage_dir/public/index.html"
  install -d -m 0755 -o root -g root "$stage_dir/public/pwa"
  for item in sw.js manifest.webmanifest pwa/icon-192.png pwa/icon-512.png pwa/devstack.svg; do
    install -m 0644 -o root -g root "$src/backend/public/$item" "$stage_dir/public/$item"
  done
  install -m 0644 -o root -g root "$src/daemon/devstackd.py" "$stage_dir/daemon/devstackd.py"
  install -m 0644 -o root -g root "$src/daemon/wsl_ca.py" "$stage_dir/daemon/wsl_ca.py"
  install -m 0644 -o root -g root "$src/daemon/project_frameworks.py" "$stage_dir/daemon/project_frameworks.py"
  install -m 0644 -o root -g root "$src/daemon/extension_manifest.py" "$stage_dir/daemon/extension_manifest.py"
  install -m 0644 -o root -g root "$src/daemon/extension_instructions.py" "$stage_dir/daemon/extension_instructions.py"
  install -m 0644 -o root -g root "$src/daemon/extension_instruction_worker.py" "$stage_dir/daemon/extension_instruction_worker.py"
  install -m 0644 -o root -g root "$src/daemon/project_isolation_preflight.py" "$stage_dir/daemon/project_isolation_preflight.py"
  for item in project_pilot.py project_executor.py project_registered_executor.py project_executor_sessions.py project_runtime_identity.py project_idmap.py project_mounts.py project_access.py project_data_views.py project_runtime.py project_http.py project_lifecycle.py; do
    install -m 0644 -o root -g root "$src/daemon/$item" "$stage_dir/daemon/$item"
  done
  install -m 0644 -o root -g root "$src/daemon/managed_services.py" "$stage_dir/daemon/managed_services.py"
  install -m 0644 -o root -g root "$src/daemon/service-catalog.json" "$stage_dir/daemon/service-catalog.json"
  install -d -m 0755 -o root -g root "$stage_dir/framework-installers" "$stage_dir/framework-installers/laravel"
  for item in README.md catalog.json common.py registry.py runner.py laravel/README.md laravel/__init__.py laravel/adapter.py; do
    install -m 0644 -o root -g root "$src/framework-installers/$item" "$stage_dir/framework-installers/$item"
  done
  for item in list-domains.py watch-domains.py set-password.php configure-auth.php notifications-worker.php apply-update.sh devstack-baseline.py devstack-notifications.service devstack-notifications.timer devstackd.service; do
    install -m 0644 -o root -g root "$src/scripts/$item" "$stage_dir/scripts/$item"
  done

  # Only delete compiled assets under the unique temporary staging directory.
  if [[ -L "$stage_dir/public/assets" ]]; then
    echo 'Existing installed assets directory is a symlink; aborting.' >&2
    exit 1
  fi
  rm -rf -- "$stage_dir/public/assets"
  cp -a "$src/backend/public/assets" "$stage_dir/public/assets"
  chown -R root:root "$stage_dir"
  find "$stage_dir" -type d -exec chmod 0755 {} +
  find "$stage_dir" -type f -exec chmod 0644 {} +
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
    files += ('daemon/project_executor.py', 'daemon/project_registered_executor.py',
              'daemon/project_executor_sessions.py', 'scripts/devstack-baseline.py')
for rel in files:
    path = root / rel
    compile(path.read_bytes(), str(path), 'exec')
print('Staged Python syntax OK')
PY
nginx -t
php-fpm8.5 -t

# Only replace the exact unit previously shipped by DevStack. Do not
# overwrite administrator customizations or follow a symlink. This change
# is compatible with the old Python daemon and deliberately survives code
# rollback or an abort before the swap, so the old daemon starts from source.
unit_path=/etc/systemd/system/devstackd.service
new_unit="$stage_dir/scripts/devstackd.service"
if [[ -n "$baseline_id" ]]; then
  # A sealed #57 tree keeps its original unit file for exact verification.
  new_unit=/opt/devstack/scripts/devstackd.service
  protected_code_file "$new_unit"
fi
grep -Fxq "ExecStart=$helper_command" "$new_unit"
if [[ ! -f "$unit_path" || -L "$unit_path" ||
      "$(systemctl show -p FragmentPath --value devstackd.service)" != "$unit_path" ]]; then
  echo 'Unexpected DevStack helper unit location; refusing update.' >&2
  false
fi
if ! cmp -s "$unit_path" "$new_unit"; then
  old_launch='s|^ExecStart=.*|ExecStart=/usr/bin/python3 /opt/devstack/daemon/devstackd.py|'
  if ! cmp -s "$unit_path" <(sed -e "$old_launch" "$new_unit") &&
     ! cmp -s "$unit_path" <(sed -e "$old_launch" \
       -e '/^After=local-fs.target nginx.service php8.5-fpm.service$/s/$/ mariadb.service/' \
       -e '/^Wants=nginx.service php8.5-fpm.service$/s/$/ mariadb.service/' "$new_unit"); then
    echo 'DevStack helper unit has custom changes; review them before upgrading.' >&2
    false
  fi
  cp -a -- "$unit_path" "$backup_dir/devstackd.service.before"
  unit_tmp="$(mktemp /etc/systemd/system/.devstackd-XXXXXXXX)"
  install -m 0644 -o root -g root "$new_unit" "$unit_tmp"
  mv -T -- "$unit_tmp" "$unit_path"
  core_unit_changed=1
  unit_tmp=''
fi
systemctl daemon-reload
check_helper_launch
# Also catch a local drop-in or dependency symlink that would undo the
# correction. Inspect the effective unit before any helper restart.
dependencies="$(systemctl show --value -p Wants -p Requires -p Requisite -p BindsTo -p Upholds devstackd.service)"
if grep -Eq '(^|[[:space:]])(mariadb|mysql|mysqld|redis|redis-server)(@[^[:space:]]*)?\.service([[:space:]]|$)' <<< "$dependencies"; then
  echo 'DevStack helper still depends on an optional project service; review local systemd overrides.' >&2
  false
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
old_moved=1
mv -T -- /opt/devstack "$prior_dir"
mv -T -- "$stage_dir" /opt/devstack
flock -u "$project_lock_fd"
restart_helper
helper_stopped=0
systemctl reload php8.5-fpm

for service in devstackd nginx php8.5-fpm; do
  if ! systemctl is-active --quiet "$service"; then
    echo "Required DevStack service is inactive: $service" >&2
    false
  fi
done

echo '[update] Checking the live HTTPS dashboard...'
healthy=0
for attempt in 1 2 3 4 5; do
  if [[ -S /run/devstack/control.sock ]] && curl -kfsS --noproxy '*' --max-time 8 \
      --resolve devstack.test:443:127.0.0.1 \
      https://devstack.test/ | grep -Fq '<div id="root"></div>'; then
    healthy=1
    break
  fi
  sleep 1
done
if [[ "$healthy" -ne 1 ]]; then
  echo 'Dashboard health check failed after deployment.' >&2
  false
fi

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

# Only remove the temporary previous directory after all health checks pass.
rm -rf -- "$prior_dir" "$clean_prior_dir"
old_moved=0
trap - ERR INT TERM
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
