#!/usr/bin/env bash
set -Eeuo pipefail
source /etc/os-release
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 ]]
[[ $ID == ubuntu && $VERSION_ID == 26.04 && $(ps -p 1 -o comm=) == systemd ]]
[[ $# == 1 ]]
[[ $(uname -r | tr '[:upper:]' '[:lower:]') != *microsoft* ]]
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
case "$1" in
  fresh|upgrade-rollback)
    test "$CORE_TARGET" = "$GITHUB_SHA"
    test "$CORE_PREVIOUS" = a4c7cc737746ea81fdc21e03b7de56d0f471bfd3
    ;;
  current-rollback)
    test "${GITHUB_EVENT_NAME:-}" = pull_request
    test "${GITHUB_REF:-}" = refs/pull/242/merge
    test "$CORE_TARGET" = c2b249b855d8fd3dcb45b8196c326e8de19f028b
    test "$CORE_PREVIOUS" = 702005bf1b4afca44397b1a50339b3b41b5c542c
    git merge-base --is-ancestor "$CORE_TARGET" "$GITHUB_SHA"
    ;;
  *) exit 2 ;;
esac
git merge-base --is-ancestor "$CORE_PREVIOUS" "$CORE_TARGET"

checkout="$HOME/projects/devstack-source"
fixture="$GITHUB_WORKSPACE/tests/final-cloud-installed.py"
evidence="$RUNNER_TEMP/core-evidence"
initial="$CORE_TARGET"
if [[ $1 != fresh ]]; then initial="$CORE_PREVIOUS"; fi
test ! -e /opt/devstack
sudo test ! -e /etc/devstack
test ! -L /opt && test "$(stat -c %u /opt)" = 0
sudo chmod go-w /opt

# The normal updater requires this checkout location and local branch name.
# The VM's only upstream for it is a local repository pinned to CORE_TARGET.
git branch final-acceptance-upstream "$CORE_TARGET"
git branch final-acceptance-unrelated "$CORE_PREVIOUS"
mkdir -p "$HOME/projects"
git clone --no-local --single-branch --branch final-acceptance-upstream "$GITHUB_WORKSPACE" "$checkout"
cd "$checkout"
git switch -c main "$initial"
git branch --set-upstream-to=origin/final-acceptance-upstream
test "$(git rev-parse HEAD)" = "$initial"
test -z "$(git status --porcelain)"
bash scripts/build-frontend.sh
printf '2\nDISABLE\n' | sudo bash scripts/install.sh

ca=/usr/local/share/ca-certificates/devstack-activation.crt
sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem "$ca"
sudo update-ca-certificates
printf '127.0.0.1 core-baseline.test\n' | sudo tee -a /etc/hosts
if [[ $1 != fresh ]]; then
  printf '127.0.0.1 devstack.test\n' | sudo tee -a /etc/hosts
fi
if [[ $1 == current-rollback ]]; then
  printf '127.0.0.1 devstack.local\n' | sudo tee -a /etc/hosts
fi
# Disposable Linux DNS fixture only. It cannot certify WSL/Windows resolution.
if [[ $1 == fresh ]]; then
  printf '127.0.0.1 devstack.local\n' | sudo tee -a /etc/hosts
  sudo /usr/bin/python3 -I -B /opt/devstack/daemon/devstackd.py --refresh-panel-domains
  sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 \
    | diff -u <(printf 'devstack.local\n') -
  set +e
  legacy_list="$(sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py)"
  legacy_status="$?"
  set -e
  test "$legacy_status" -eq 75 && test -z "$legacy_list"
  /usr/bin/python3 -I -B -c "import sys; sys.path.insert(0, '/opt/devstack/daemon'); from paperclip_native_exec import require_local_prp_name; require_local_prp_name()"
fi
mkdir -p "$HOME/.pki/nssdb"
if [[ ! -f $HOME/.pki/nssdb/cert9.db ]]; then certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"; fi
certutil -A -d "sql:$HOME/.pki/nssdb" -n DevStack-acceptance -t 'C,,' -i "$ca"
sudo apt-get install -y python3-venv
python3 -m venv "$RUNNER_TEMP/acceptance-venv"
py="$RUNNER_TEMP/acceptance-venv/bin/python"
"$py" -m pip install playwright==1.60.0
export NODE_EXTRA_CA_CERTS="$ca"
cd "$RUNNER_TEMP"

if [[ $1 == fresh ]]; then
  "$py" "$fixture" installed fresh "$CORE_TARGET"

  # Both extra revisions are disposable-only. Preserve the stock production
  # workflow and drive its normal updater; the negative revision withholds
  # only the canonical release witness, not private TLS or system health.
  inventory=/var/lib/devstack/panel-domains.json
  before="$(sudo sha256sum "$inventory")"
  root_ca_before="$(sudo sha256sum /var/lib/devstack/ca/rootCA.pem)"
  browser_cert_before="$(sudo sha256sum /etc/devstack/certs/devstack.local.pem)"
  treatment="$RUNNER_TEMP/browser-no-witness"
  git -C "$GITHUB_WORKSPACE" worktree add --detach "$treatment" "$CORE_TARGET"
  python3 - "$treatment/backend/public/index.php" <<'PYTHON'
from pathlib import Path
import sys
path = Path(sys.argv[1])
code = path.read_text(encoding='utf-8')
line = "header('X-DevStack-Core: ' . hash('sha256', $core));"
assert code.count(line) == 1
path.write_text(code.replace(line, "if (devstack_panel_origin() !== 'https://devstack.local') { " + line + " }"),
                encoding='utf-8')
PYTHON
  git -C "$treatment" -c user.name='Core acceptance' -c user.email='fixture@example.invalid' \
    commit -qam 'Disposable missing browser witness fixture'
  negative="$(git -C "$treatment" rev-parse HEAD)"
  upstream=refs/heads/final-acceptance-upstream
  git -C "$GITHUB_WORKSPACE" update-ref "$upstream" "$negative" "$CORE_TARGET"
  if (cd "$checkout" && bash scripts/update.sh --expected-sha "$negative") > "$RUNNER_TEMP/browser-update-failure.log" 2>&1; then
    echo 'Update unexpectedly accepted the missing .local witness.' >&2
    exit 1
  fi
  grep -F 'Panel devstack.local nie został potwierdzony' "$RUNNER_TEMP/browser-update-failure.log"
  grep -F 'restoring previous installed application' "$RUNNER_TEMP/browser-update-failure.log"
  cmp <(printf '%s\n' "$before") <(sudo sha256sum "$inventory")
  test "$(jq -r '.revision' /opt/devstack/core-release.json)" = "$CORE_TARGET"
  sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 \
    | diff -u <(printf 'devstack.local\n') -

  valid="$(git -C "$GITHUB_WORKSPACE" -c user.name='Core acceptance' -c user.email='fixture@example.invalid' \
    commit-tree "$CORE_TARGET^{tree}" -p "$negative" -m 'Disposable exact browser re-witness update')"
  git -C "$GITHUB_WORKSPACE" update-ref "$upstream" "$valid" "$negative"
  (cd "$checkout" && bash scripts/update.sh --expected-sha "$valid")
  test "$(sudo jq -r '.coreReleaseSha256' "$inventory")" = "$(sha256sum /opt/devstack/core-release.json | cut -d' ' -f1)"
  cmp <(printf '%s\n' "$root_ca_before") <(sudo sha256sum /var/lib/devstack/ca/rootCA.pem)
  cmp <(printf '%s\n' "$browser_cert_before") <(sudo sha256sum /etc/devstack/certs/devstack.local.pem)
  sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 \
    | diff -u <(printf 'devstack.local\n') -
  CORE_TARGET="$valid" "$py" "$fixture" installed fresh-updated "$valid"
  exit 0
fi

if [[ $1 == upgrade-rollback ]]; then
  # Use the accepted E0 inventory for the install that predates Core records.
  mkdir -p legacy-layout/scripts
  git -C "$checkout" show 3db6b7a37cff4b7a8f4862e77b38e048a47b71f8:scripts/core-release.py > legacy-layout/scripts/core-release.py
fi
"$py" "$fixture" installed previous "$CORE_PREVIOUS"
"$py" "$fixture" seed
"$py" "$fixture" state before
cd "$checkout"
test "$(git rev-parse HEAD)" = "$CORE_PREVIOUS"
test "$(git rev-parse '@{upstream}')" = "$CORE_TARGET"
test -z "$(git status --porcelain)"

test "$(git remote get-url origin)" = "$GITHUB_WORKSPACE"
advance_checkout() {
  local status fixture_ref=refs/worktree/devstack-pin/acceptance-fixture
  status="$(git status --porcelain)"
  test -z "$status"
  test "$(git rev-parse HEAD)" = "$CORE_PREVIOUS"
  test "$(git remote get-url origin)" = "$GITHUB_WORKSPACE"
  git update-ref --no-deref "$fixture_ref" "$CORE_PREVIOUS" ''
  git fetch --no-tags --no-write-fetch-head --refmap= origin "refs/heads/final-acceptance-upstream:$fixture_ref"
  test "$(git rev-parse --verify "$fixture_ref^{commit}")" = "$CORE_TARGET"
  git update-ref --no-deref -d "$fixture_ref" "$CORE_TARGET"
  git merge --ff-only "$CORE_TARGET"
  test "$(git rev-parse HEAD)" = "$CORE_TARGET"
  status="$(git status --porcelain)"
  test -z "$status"
}

if [[ $1 == upgrade-rollback ]]; then
  # Advance only the legacy checkout, whose updater has no SHA option.
  if bash scripts/update.sh --expected-sha "$CORE_TARGET" > "$RUNNER_TEMP/legacy-update.log" 2>&1; then
    echo 'The legacy updater unexpectedly accepted the SHA option.' >&2
    exit 1
  fi
  grep -F 'Usage: bash scripts/update.sh [--windows-local-notifications]' "$RUNNER_TEMP/legacy-update.log"
  advance_checkout
fi
checkout_before_mismatch="$(git rev-parse HEAD)"

sibling_ref=refs/worktree/devstack-pin/unrelated-fixture
git update-ref "$sibling_ref" "$CORE_PREVIOUS" ''
check_pin_cleanup() {
  test "$(git for-each-ref --format='%(refname) %(objectname)' refs/worktree/devstack-pin/)" = "$sibling_ref $CORE_PREVIOUS"
  test -z "$(find "$(git rev-parse --absolute-git-dir)" -maxdepth 1 -name 'devstack-pin.*' -print -quit)"
}

# Pause the updater's Git call after its fetch while another ordinary fetch
# in this checkout records a different, benign commit in FETCH_HEAD.
if (
  git() {
    command git "$@" || return
    if [[ "$1" == fetch ]]; then
      command git fetch --no-tags origin refs/heads/final-acceptance-unrelated >&2 &
      wait "$!" || return
      test "$(command git rev-parse --verify 'FETCH_HEAD^{commit}')" = "$CORE_PREVIOUS"
    fi
  }
  export -f git
  bash scripts/update.sh --expected-sha "$CORE_PREVIOUS"
) > "$RUNNER_TEMP/update-mismatch.log" 2>&1; then
  echo 'The updater unexpectedly accepted the wrong SHA.' >&2
  exit 1
fi
grep -F "Expected Core SHA $CORE_PREVIOUS, but the fetched upstream is $CORE_TARGET; no deployment attempted." \
  "$RUNNER_TEMP/update-mismatch.log" | tee "$evidence/update-mismatch.txt"
test "$(git rev-parse --verify 'FETCH_HEAD^{commit}')" = "$CORE_PREVIOUS"
check_pin_cleanup
test "$(git rev-parse HEAD)" = "$checkout_before_mismatch"
cd "$RUNNER_TEMP"
"$py" "$fixture" backups 0
"$py" "$fixture" installed mismatch "$CORE_PREVIOUS"
"$py" "$fixture" state mismatch
cmp "$evidence/state-before.json" "$evidence/state-mismatch.json"
cd "$checkout"
cache_evidence=()
fixture_cache=/opt/devstack/daemon/__pycache__
if [[ $1 == current-rollback ]]; then
  # The transaction must use the candidate updater from its first command.
  prior_release="$(sha256sum /opt/devstack/core-release.json)"
  advance_checkout
  test "$(sha256sum /opt/devstack/core-release.json)" = "$prior_release"
  check_pin_cleanup
  # The exact prior build is rebuilt from its public source. No native
  # optional artifacts or cached bytecode are copied from any deployment.
  test ! -e /opt/devstack/paperclip-native
  /usr/bin/python3 -I -S -B scripts/devstack-baseline.py validate-update-source
  sudo /usr/bin/python3 -I -S -B - <<'PYTHON'
from pathlib import Path
import py_compile

daemon = Path('/opt/devstack/daemon')
cache = daemon / '__pycache__'
cache.mkdir(mode=0o755)
for name in (
    'paperclip_maintenance', 'paperclip_pc01', 'project_access', 'project_data_views',
    'project_executor', 'project_executor_sessions', 'project_http', 'project_idmap',
    'project_isolation_preflight', 'project_lifecycle', 'project_mounts', 'project_pilot',
    'project_runtime', 'project_runtime_identity',
):
    output = Path(py_compile.compile(str(daemon / (name + '.py')), doraise=True))
    assert output.parent == cache
    output.chmod(0o644)
PYTHON
  test "$(find "$fixture_cache" -maxdepth 1 -type f -name '*.pyc' | wc -l)" = 14
  cache_before="$(sha256sum "$fixture_cache"/*.pyc)"
  prior_identity="$(stat -c '%d:%i' /opt/devstack /opt/devstack/core-release.json)"
  /usr/bin/python3 -I -S -B scripts/devstack-baseline.py validate-update-source
  printf '%s\n' 'PASS: rebuilt exact public Core, with 14 protected synthetic cache files and no optional native assets' \
    | tee "$evidence/cached-previous.txt"
  cache_evidence=(fixture-cache)
fi

systemd_units=/etc/systemd/system
core_unit="$systemd_units/devstackd.service"
unit="$systemd_units/devstack-notifications.service"

protected_unit() {
  local path="$1"
  test -f "$path" && test ! -L "$path" && test "$(sudo stat -c '%u:%g:%a:%h' "$path")" = 0:0:644:1
}

watchdog_witness() {
  local phase="$1" installed_revision="$2" name path
  for name in devstackd.service devstack-notifications.service devstack-notifications.timer; do
    path="$systemd_units/$name"
    protected_unit "$path"
    test "$(systemctl show -p FragmentPath --value "$name")" = "$path"
    git -C "$checkout" show "$installed_revision:scripts/$name" | sudo cmp "$path" -
  done
  test -z "$(systemctl show -p DropInPaths --value devstackd.service)"
  test "$(systemctl show -p NeedDaemonReload --value devstackd.service)" = no
  systemctl is-active --quiet devstackd.service
  systemctl show -p NotifyAccess -p WatchdogUSec -p WatchdogSignal devstackd.service |
    LC_ALL=C sort > "$evidence/watchdog-$phase.txt"
  for name in NotifyAccess WatchdogUSec WatchdogSignal; do
    test "$(grep -c "^$name=." "$evidence/watchdog-$phase.txt")" = 1
  done
  sudo sha256sum "$core_unit" "$unit" "$systemd_units/devstack-notifications.timer" \
    > "$evidence/protected-units-$phase.txt"
}

watchdog_witness before "$CORE_PREVIOUS"
grep -Fxq 'WatchdogUSec=0' "$evidence/watchdog-before.txt"
inventory=/var/lib/devstack/panel-domains.json
if [[ $1 == current-rollback ]]; then
  sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 \
    | grep -Fx 'devstack.local'
  browser_before="$(sudo sha256sum "$inventory" /etc/devstack/certs/devstack.local.pem)"
fi
cp "$unit" "$RUNNER_TEMP/notification-unit"
restore_unit() {
  sudo install -m 0644 "$RUNNER_TEMP/notification-unit" "$unit"
  sudo systemctl daemon-reload
}
trap restore_unit EXIT
printf '\n# Disposable rollback acceptance fixture\n' | sudo tee -a "$unit" >/dev/null
update_failure_log="$RUNNER_TEMP/update-failure.log"
if bash scripts/update.sh --expected-sha "$CORE_TARGET" > "$update_failure_log" 2>&1; then
  echo 'The owned post-swap unit mismatch did not cause rollback.' >&2
  exit 1
else
  update_failure_status=$?
fi
# Retain fixed classifications even if the updater refused before the intended
# trigger. Never echo log lines or upload the raw log.
python3 -I -S -B - "$update_failure_log" "$update_failure_status" <<'PYTHON' | tee "$evidence/update-failure-stage.txt"
from pathlib import Path
import sys

stages = {
    '[1/5] Verify source code...': 'verify_source',
    '[2/5] Running Python and PHP unit tests and security scan...': 'unit_tests',
    '[3/5] Checking syntax...': 'syntax',
    '[4/5] Building frontend as non-root...': 'frontend',
    '[update] Backing up existing installed code (root-only)...': 'protected_backup',
    '[update] Verified reviewed predecessor and prepared a protected source backup.': 'reviewed_source_backup',
    '[update] Staging updated application without changing live files...': 'stage_payload',
    '[update] Validating staged code and active web server configuration...': 'validate_stage',
    '[update] Swapping installed code and restarting the helper...': 'swap_attempt',
    'UPDATE FAILED — restoring previous installed application...': 'restore_previous',
    '[update] Checking the live HTTPS dashboard...': 'https_acceptance',
}
refusals = {
    'Code swap refused because executor session state could not be confirmed idle.': 'executor_idle',
    'Installed Python cache changed after the protected backup': 'source_changed',
    'Unexpected DevStack helper unit location or protection; refusing update.': 'helper_protection',
    'Missing or unprotected previous DevStack helper template; refusing update.': 'previous_helper_template',
    'DevStack helper unit has custom changes; review them before upgrading.': 'helper_fragment',
    'DevStack helper launch differs from the cache-free command; review local systemd overrides.': 'helper_launch',
    'DevStack helper still depends on an optional project service; review local systemd overrides.': 'helper_dependencies',
    'Notification unit differs: devstack-notifications.service': 'notification_fragment',
    'CRITICAL: previous Core directory identity is unconfirmed; inspect the protected backup.': 'rollback_identity',
}
seen = []
first_refusal = 'unclassified'
for line in Path(sys.argv[1]).read_text(errors='replace').splitlines():
    stage = stages.get(line)
    if stage and stage not in seen:
        seen.append(stage)
    if first_refusal == 'unclassified':
        if seen[-1:] == ['unit_tests'] and line.startswith(('FAIL: ', 'ERROR: ', 'FAILED (failures=', 'FAILED (errors=')):
            first_refusal = 'python_unittest'
        elif line.startswith('Expected Core SHA ') and line.endswith('; no deployment attempted.'):
            first_refusal = 'pin_mismatch'
        else:
            first_refusal = refusals.get(line, first_refusal)

print('update_exit=' + str(int(sys.argv[2])))
print('stages=' + (','.join(seen) or 'none'))
print('first_refusal=' + first_refusal)
PYTHON
check_pin_cleanup
test "$(git rev-parse HEAD)" = "$CORE_TARGET"
for marker in 'Notification unit differs: devstack-notifications.service' 'restoring previous installed application'; do
  grep -Fq "$marker" "$update_failure_log"
  printf '%s\n' "$marker" | tee -a "$evidence/rollback-trigger.txt"
done
if [[ $1 == current-rollback ]]; then
  grep -Fxq '[update] Verified reviewed predecessor and prepared a protected source backup.' "$update_failure_log"
  test "$(sha256sum "$fixture_cache"/*.pyc)" = "$cache_before"
  test "$(stat -c '%d:%i' /opt/devstack /opt/devstack/core-release.json)" = "$prior_identity"
  printf '%s\n' 'PASS: rollback preserved the installed Core and release-record identities and cached bytes' \
    | tee "$evidence/cached-rollback.txt"
fi
restore_unit
trap - EXIT

cd "$RUNNER_TEMP"
"$py" "$fixture" backups 1 "${cache_evidence[@]}"
"$py" "$fixture" installed restored "$CORE_PREVIOUS" "${cache_evidence[@]}"
"$py" "$fixture" state restored
cmp "$evidence/state-before.json" "$evidence/state-restored.json"
watchdog_witness restored "$CORE_PREVIOUS"
cmp "$evidence/protected-units-before.txt" "$evidence/protected-units-restored.txt"
cmp "$evidence/watchdog-before.txt" "$evidence/watchdog-restored.txt"
if [[ $1 == upgrade-rollback ]]; then
  # The historical predecessor did not have a browser vhost or receipt.
  sudo test ! -e "$inventory"
  sudo test ! -e /etc/nginx/sites-enabled/devstack-browser-local.conf
else
  sudo test -L /etc/nginx/sites-enabled/devstack-browser-local.conf
  test "$(sudo sha256sum "$inventory" /etc/devstack/certs/devstack.local.pem)" = "$browser_before"
  sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 \
    | grep -Fx 'devstack.local'
fi
legacy_ca="$(sudo sha256sum /var/lib/devstack/ca/rootCA.pem)"
legacy_leaf="$(sudo sha256sum /etc/devstack/certs/devstack.pem)"
(cd "$checkout" && bash scripts/update.sh --expected-sha "$CORE_TARGET" && check_pin_cleanup)
"$py" "$fixture" backups 2 "${cache_evidence[@]}"
if [[ $1 == current-rollback ]]; then
  test ! -e "$fixture_cache" && test ! -L "$fixture_cache"
fi
# Disposable Linux DNS only; production Windows entries come from Hosts Event Sync.
if [[ $1 == upgrade-rollback ]]; then
  printf '127.0.0.1 devstack.local\n' | sudo tee -a /etc/hosts
fi
"$py" "$fixture" installed upgraded "$CORE_TARGET"
watchdog_witness upgraded "$CORE_TARGET"
grep -Fxq 'NotifyAccess=main' "$evidence/watchdog-upgraded.txt"
grep -Exq 'WatchdogUSec=(3min|180s)' "$evidence/watchdog-upgraded.txt"
grep -Exq 'WatchdogSignal=(9|KILL|SIGKILL)' "$evidence/watchdog-upgraded.txt"
sudo test -L /etc/nginx/sites-enabled/devstack-browser-local.conf
sudo /usr/bin/python3 -I -B /opt/devstack/scripts/list-domains.py --panel-domains-v2 > "$evidence/legacy-migrated-domains.txt"
grep -Fx 'devstack.local' "$evidence/legacy-migrated-domains.txt"
! grep -Fxq 'devstack.test' "$evidence/legacy-migrated-domains.txt"
grep -Fx 'core-baseline.test' "$evidence/legacy-migrated-domains.txt"
! grep -Fxq 'paperclip.local' "$evidence/legacy-migrated-domains.txt"
cmp <(printf '%s\n' "$legacy_ca") <(sudo sha256sum /var/lib/devstack/ca/rootCA.pem)
cmp <(printf '%s\n' "$legacy_leaf") <(sudo sha256sum /etc/devstack/certs/devstack.pem)
/usr/bin/python3 -I -B -c "import sys; sys.path.insert(0, '/opt/devstack/daemon'); from paperclip_native_exec import require_local_prp_name; require_local_prp_name()"

"$py" "$fixture" state upgraded
cmp "$evidence/state-before.json" "$evidence/state-upgraded.json"
echo "PASS: SHA mismatch left $CORE_PREVIOUS installed, rollback restored it, and pinned retry installed $CORE_TARGET with preserved state" |
  tee "$evidence/upgrade-result.txt"
if [[ $1 == current-rollback ]]; then exit 0; fi

# Exercise the ordinary updater with PC-01 already installed. The later
# source commit and upstream ref exist only in this disposable runner.
if [[ -f /opt/devstack/scripts/devstack-paperclip-instance.service ]]; then
  later="$(git -C "$GITHUB_WORKSPACE" -c user.name='Core acceptance' -c user.email='fixture@example.invalid' \
    commit-tree "$CORE_TARGET^{tree}" -p "$CORE_TARGET" -m 'Fixture later Core revision')"
  git -C "$GITHUB_WORKSPACE" update-ref refs/heads/final-acceptance-upstream "$later" "$CORE_TARGET"
  # The first update above must not activate a socket that was absent.
  native_socket=devstack-paperclip-native.socket
  native_unit=/etc/systemd/system
  ! systemctl is-active --quiet "$native_socket"
  test ! -S /run/devstack-paperclip-native.sock
  if ! getent group devstack-paperclip >/dev/null; then sudo groupadd --system devstack-paperclip; fi
  sudo install -m 0644 "/opt/devstack/scripts/$native_socket" "$native_unit/$native_socket"
  sudo install -m 0644 /opt/devstack/scripts/devstack-paperclip-native-instance.service \
    "$native_unit/devstack-paperclip-native@.service"
  sudo systemctl daemon-reload
  sudo systemctl start "$native_socket"
  test "$(systemctl is-enabled "$native_socket")" = static
  before_socket="$(systemctl show -p ActiveEnterTimestampMonotonic --value "$native_socket")"
  [[ "$before_socket" =~ ^[1-9][0-9]*$ ]]
  (cd "$checkout" && bash scripts/update.sh --expected-sha "$later" && check_pin_cleanup) |
    tee "$evidence/pc01-later-update.log"
  systemctl is-active --quiet "$native_socket"
  test -S /run/devstack-paperclip-native.sock
  test "$(systemctl is-enabled "$native_socket")" = static
  protected_unit "$native_unit/$native_socket"
  protected_unit "$native_unit/devstack-paperclip-native@.service"
  sudo cmp "$native_unit/$native_socket" /opt/devstack/scripts/devstack-paperclip-native.socket
  sudo cmp "$native_unit/devstack-paperclip-native@.service" /opt/devstack/scripts/devstack-paperclip-native-instance.service
  after_socket="$(systemctl show -p ActiveEnterTimestampMonotonic --value "$native_socket")"
  [[ "$after_socket" =~ ^[1-9][0-9]*$ ]]
  (( after_socket > before_socket ))
  native_owners=$(systemctl list-units 'devstack-paperclip-native@*.service' --state=running --no-legend --plain)
  test -z "$native_owners"
  # Both next-release browser HTTPS and the same optional native socket are
  # healthy at this point; do not launch a Runner just to prove browser TLS.
  response="$(curl -fsS -D - -o /dev/null --noproxy '*' --cacert "$ca" --resolve devstack.local:443:127.0.0.1 https://devstack.local/)"
  release_witness="$(sha256sum /opt/devstack/core-release.json | cut -d' ' -f1)"
  grep -Fxi "X-DevStack-Core: $release_witness" <<< "${response//$'\r'/}"
  sudo systemctl stop "$native_socket"
  sudo rm -- "$native_unit/$native_socket" "$native_unit/devstack-paperclip-native@.service"
  sudo systemctl daemon-reload
  printf '%s\n' 'PASS: Core update restored only the previously active native socket; no owner or Runner was launched' |
    tee "$evidence/paperclip-native-socket-update.txt"
  previous_backup="$(sed -nE 's|^Previous-code backup kept at: /var/backups/devstack/(update-[A-Za-z0-9]{8})/installed$|\1|p' \
    "$evidence/pc01-later-update.log")"
  CORE_TARGET="$later" "$py" "$fixture" installed later "$later"
  "$py" "$fixture" state later
  cmp "$evidence/state-upgraded.json" "$evidence/state-later.json"
  "$py" "$fixture" pc01-backup "$previous_backup"
fi
