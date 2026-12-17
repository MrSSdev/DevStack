#!/usr/bin/env bash
# Update an existing DevStack checkout and installed application.
# Run as your normal Ubuntu account, NEVER as root.
# Does not re-run the first-install-only scripts/install.sh.
set -Eeuo pipefail
umask 077

windows_local=0
expected_sha=''
usage() {
  echo 'Usage: bash scripts/update.sh [--expected-sha FULL_SHA] [--windows-local-notifications]' >&2
  exit 2
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --windows-local-notifications)
      [[ "$windows_local" -eq 0 ]] || usage
      windows_local=1
      shift
      ;;
    --expected-sha)
      [[ -z "$expected_sha" && "${2:-}" =~ ^[0-9a-fA-F]{40}$ ]] || usage
      expected_sha="${2,,}"
      shift 2
      ;;
    *) usage ;;
  esac
done

require_expected_sha() {
  if [[ "$2" != "$expected_sha" ]]; then
    echo "Expected Core SHA $expected_sha, but $1 is $2; no deployment attempted." >&2
    exit 1
  fi
}

fetch_upstream_sha() (
  set -e
  git_dir="$(git rev-parse --absolute-git-dir)"
  pin_dir="$(mktemp -d "$git_dir/devstack-pin.XXXXXXXXXX")"
  pin_ref="refs/worktree/devstack-pin/${pin_dir##*/}"
  pin_owned=0
  pin_sha=''
  cleanup_pin() {
    local status=$? ref_sha
    if [[ "$pin_owned" -eq 1 ]] && ref_sha="$(git rev-parse --verify -q "$pin_ref")"; then
      git update-ref --no-deref -d "$pin_ref" "${pin_sha:-$ref_sha}" || status=1
    fi
    rmdir -- "$pin_dir" || status=1
    exit "$status"
  }
  trap cleanup_pin EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  # Reserve a fresh, worktree-local ref. The explicit refmap keeps the fetch
  # out of remote-tracking refs and --no-write-fetch-head leaves FETCH_HEAD alone.
  git update-ref --no-deref "$pin_ref" "$(git rev-parse --verify HEAD)" ''
  pin_owned=1
  git fetch --no-tags --no-write-fetch-head --refmap= -- "$1" "+$2:$pin_ref" >&2
  pin_sha="$(git rev-parse --verify "$pin_ref^{commit}")"
  printf '%s\n' "$pin_sha"
)

if [[ "$EUID" -eq 0 ]]; then
  echo 'Run scripts/update.sh as your normal Ubuntu developer account (without sudo).' >&2
  exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ "$root" != "$HOME/projects/devstack-source" ]]; then
  echo 'Expected checkout location: ~/projects/devstack-source' >&2
  exit 2
fi
cd "$root"

branch="$(git branch --show-current)"
if [[ "$branch" != main && "$branch" != test/windows-local-notifications && "$branch" != test/windows-component-layout && "$branch" != test/devstack-final-polish && "$branch" != test/devstack-independent-state ]]; then
  echo 'Update supports main or an explicitly verified DevStack test branch.' >&2
  exit 2
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo 'Your tracked files have uncommitted changes. Commit or stash them before updating.' >&2
  exit 2
fi
# The ordinary Ubuntu developer cannot traverse /etc/devstack (0710,
# root:devstackweb); server.json is intentionally 0600. Do NOT check it here:
# the privileged helper validates the protected config after sudo.
if [[ ! -f /opt/devstack/daemon/devstackd.py ||
      ! -f /opt/devstack/public/index.php ]]; then
  echo 'Installed application files are missing from /opt/devstack.' >&2
  echo 'The protected /etc/devstack/server.json is checked later by the root helper.' >&2
  exit 2
fi

echo '[1/5] Verify source code...'
if [[ "$branch" == main ]]; then
  if [[ -z "$expected_sha" ]]; then
    git pull --ff-only
  else
    # Fetch the same configured upstream as an ordinary update, then merge
    # only the immutable, matching commit. A missing upstream ref is fatal.
    read -r upstream_remote upstream_ref <<< "$(git for-each-ref \
      --format='%(upstream:remotename) %(upstream:remoteref)' refs/heads/main)"
    if [[ -z "$upstream_remote" || -z "$upstream_ref" ]]; then
      echo 'The main checkout has no configured upstream; no deployment attempted.' >&2
      exit 1
    fi
    upstream_sha="$(fetch_upstream_sha "$upstream_remote" "$upstream_ref")"
    require_expected_sha 'the fetched upstream' "$upstream_sha"
    git merge --ff-only "$upstream_sha"
  fi
else
  # Test exactly the checked-out, reviewed SHA. No implicit fetch or merge
  # after the user has selected and verified the experimental commit.
  git log -1 --oneline
fi
if [[ -n "$expected_sha" ]]; then
  require_expected_sha 'the checkout HEAD' "$(git rev-parse --verify HEAD)"
fi

# The protected marker is the existing opt-in, even if Windows files
# are temporarily missing. Never infer consent from a directory or PWA.
# A sudo/read/validation failure is fatal, not interpreted as "disabled".
if ! local_notification_status="$(sudo bash scripts/enable-windows-local-notifications.sh --status)"; then
  echo 'Could not verify the existing Windows notification transport; no deployment attempted.' >&2
  exit 1
fi
case "$local_notification_status" in
  enabled)
    windows_local=1
    echo '[Windows] Existing local notifications will be updated.'
    ;;
  disabled) ;;
  *)
    echo 'Unexpected local notification status; no deployment attempted.' >&2
    exit 1
    ;;
esac
if [[ "$branch" == test/windows-local-notifications && "$windows_local" -ne 1 ]]; then
  echo 'The verified test branch requires an existing opt-in or --windows-local-notifications.' >&2
  exit 2
fi

# Query the actual registered Windows action as the ordinary user, before
# building, changing Windows launchers, or retiring the working browser site.
hosts_opt_in="$local_notification_status"
if [[ "$windows_local" -eq 1 ]]; then hosts_opt_in=enabled; fi
/usr/bin/python3 -I -S -B scripts/check-windows-hosts-cutover.py "$hosts_opt_in"

# No Windows effects before the visible source check. A protected a231
# cache requires the existing root transaction to finish before Windows.
defer_windows=0
if [[ "$windows_local" -eq 1 ]]; then
  if ! source_preflight="$(/usr/bin/python3 -I -S -B "$root/scripts/devstack-baseline.py" validate-update-source)"; then
    echo 'Installed Core source preflight failed; notification timer and Windows component were not changed.' >&2
    exit 1
  fi
  if [[ "$source_preflight" == a231-core-before-windows ]]; then
    defer_windows=1
    echo '[update] Verify and update the reviewed predecessor before Windows notification changes.'
  elif [[ -n "$source_preflight" ]]; then
    printf '%s\n' "$source_preflight"
  fi
fi

echo '[2/5] Running Python and PHP unit tests and security scan...'
python3 -m unittest discover -s tests -v
php tests/php-security.php
php tests/php-versions.php
if ! php -r 'exit(class_exists(\Dom\HTMLDocument::class) ? 0 : 1);'; then
  echo 'HTML mail preview requires PHP XML/DOM. Install with: sudo apt-get install php8.5-xml' >&2
  exit 1
fi
php tests/php-mail-preview.php
if ! php -r 'exit(extension_loaded("pdo_sqlite") && extension_loaded("mbstring") ? 0 : 1);'; then
  echo 'Notification history requires PHP SQLite and mbstring. Install with: sudo apt-get install php8.5-sqlite3 php8.5-mbstring' >&2
  exit 1
fi
php tests/php-notifications.php
bash scripts/security-scan.sh

echo '[3/5] Checking syntax...'
bash -n scripts/update.sh scripts/apply-update.sh scripts/install-mailpit.sh scripts/enable-windows-local-notifications.sh
php -l backend/public/index.php
php -l backend/security.php
php -l backend/versions.php
php -l backend/mail-preview.php
php -l backend/notifications.php
php -l scripts/notifications-worker.php
php -l scripts/set-password.php
php -l scripts/configure-auth.php
python3 -m py_compile daemon/devstackd.py daemon/extension_manifest.py daemon/extension_instructions.py daemon/extension_instruction_worker.py daemon/wsl_ca.py daemon/project_frameworks.py daemon/project_local_git.py daemon/github_access.py daemon/github_connection.py daemon/github_installation.py daemon/github_projects.py daemon/github_transport.py daemon/github_relay.py daemon/github_channel.py daemon/project_isolation_preflight.py daemon/project_pilot.py daemon/project_executor.py daemon/project_registered_executor.py daemon/project_executor_sessions.py daemon/project_runtime_identity.py daemon/project_idmap.py daemon/project_mounts.py daemon/project_access.py daemon/project_data_views.py daemon/project_runtime.py daemon/project_http.py daemon/project_lifecycle.py daemon/managed_services.py daemon/project_removal.py scripts/project_db.py scripts/cleanup-failed-db.py daemon/panel_domains.py daemon/panel_routing.py scripts/list-domains.py scripts/watch-domains.py scripts/devstack-baseline.py

echo '[4/5] Building frontend as non-root...'
bash scripts/build-frontend.sh
apply_args=()
if [[ -n "$expected_sha" ]]; then
  python3 -I -S scripts/core-release.py verify-revision "$expected_sha"
  apply_args=(--expected-sha "$expected_sha")
fi

prepare_windows_notifications() {
  echo '[Windows] Preparing optional local notifications...'
  # Call Windows as the ordinary developer, never via sudo. Interop must
  # already be available in the signed-in Windows user's running WSL session.
  command -v wslpath >/dev/null || { echo 'WSL Interop required.' >&2; exit 1; }
  ps=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe
  installer="$(wslpath -w "$root/windows/install-local-notifications.ps1")"
  launcher=/mnt/c/DevStack/LocalNotifications/DevStack.Notifications.exe
  [[ -f "$ps" ]] || { echo 'Windows PowerShell 5.1 not found.' >&2; exit 1; }
  sudo -n true || sudo -v
  # Avoid swapping the launcher while the one-shot collector is using it.
  # This wrapper owns restoration only until the root updater takes over.
  timer_was_active=0
  restore_timer() {
    if [[ "$timer_was_active" -eq 1 ]]; then
      sudo systemctl start devstack-notifications.timer &&
        systemctl is-active --quiet devstack-notifications.timer
    fi
  }
  trap 'restore_timer || true' EXIT
  if systemctl is-active --quiet devstack-notifications.timer; then
    timer_was_active=1
    sudo systemctl stop devstack-notifications.timer
  fi
  for ((attempt=0; attempt<50; attempt++)); do
    active="$(systemctl show -p ActiveState --value devstack-notifications.service)"
    [[ "$active" == inactive || "$active" == failed ]] && break
    sleep 1
  done
  [[ "$active" == inactive || "$active" == failed ]] || { echo 'Notification collector is still busy; retry the update.' >&2; exit 1; }
  "$ps" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$installer"
  [[ -f "$launcher" ]] || { echo 'Windows launcher not installed at the expected location.' >&2; exit 1; }
  echo '[Windows] Installed the local notification launcher.'
}
if [[ "$windows_local" -eq 1 && "$defer_windows" -eq 0 ]]; then
  prepare_windows_notifications
fi

echo '[5/5] Applying staged update with root-controlled rollback...'
if [[ "$windows_local" -eq 1 && "$defer_windows" -eq 0 ]]; then
  if [[ "$timer_was_active" -eq 1 ]]; then
    apply_args=(--notification-timer-paused "${apply_args[@]}")
  fi
  # The child may refuse before it can verify the installed payload. No
  # status or output from a failed handoff authorizes a restart here.
  trap - EXIT
fi
if ! sudo bash scripts/apply-update.sh "${apply_args[@]}"; then
  if [[ "$windows_local" -eq 1 && "$defer_windows" -eq 0 ]]; then
    echo 'Linux deployment failed. The Windows component may be installed, but the transport marker has not been changed. Retry or uninstall as described in docs/LOCAL-WINDOWS-NOTIFICATIONS.md.' >&2
  fi
  exit 1
fi
if [[ "$windows_local" -eq 1 ]]; then
  if [[ "$defer_windows" -eq 1 ]]; then
    echo '[update] Core committed. Applying the optional Windows notification update.'
    prepare_windows_notifications
  fi
  # A separate fixed-path, root-only helper publishes the opt-in marker.
  if ! sudo bash scripts/enable-windows-local-notifications.sh; then
    echo 'Linux and Windows code installed, but switching the transport failed. Previous transport retained; retry the enable step.' >&2
    exit 1
  fi
  if ! "$ps" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$installer" -Mode CleanupLegacy; then
    echo 'Local transport enabled; legacy cleanup failed. Inspect the old LocalNotifications directory before manually removing it.' >&2
    exit 1
  fi
  if [[ "$defer_windows" -eq 1 ]]; then
    restore_timer || {
      timer_status=$?
      trap - EXIT
      echo 'Core is deployed, but the Windows notification timer needs to be restored. Check devstack-notifications.timer.' >&2
      exit "$timer_status"
    }
    trap - EXIT
  fi
  echo 'Windows local notifications enabled at C:\\DevStack\\LocalNotifications.'
fi
echo 'DevStack Core deployed. Check https://devstack.local and an existing disposable project.'
