#!/usr/bin/env bash
set -Eeuo pipefail
source /etc/os-release
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 ]]
[[ $ID == ubuntu && $VERSION_ID == 26.04 && $(ps -p 1 -o comm=) == systemd ]]
[[ $# == 1 && ( $1 == fresh || $1 == upgrade-rollback ) ]]
test "$(git rev-parse HEAD)" = "$CORE_TARGET"
test "$CORE_TARGET" = "$GITHUB_SHA"
test "$CORE_PREVIOUS" = a4c7cc737746ea81fdc21e03b7de56d0f471bfd3
git merge-base --is-ancestor "$CORE_PREVIOUS" "$CORE_TARGET"

checkout="$HOME/projects/devstack-source"
fixture="$GITHUB_WORKSPACE/tests/final-cloud-installed.py"
evidence="$RUNNER_TEMP/core-evidence"
initial="$CORE_TARGET"
if [[ $1 == upgrade-rollback ]]; then initial="$CORE_PREVIOUS"; fi
test ! -e /opt/devstack
sudo test ! -e /etc/devstack
test ! -L /opt && test "$(stat -c %u /opt)" = 0
sudo chmod go-w /opt

# The normal updater requires this checkout location and local branch name.
# The VM's only upstream for it is a local repository pinned to this event.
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
if [[ $1 == upgrade-rollback ]]; then
  printf '127.0.0.1 devstack.test\n' | sudo tee -a /etc/hosts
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

# Use the accepted E0 inventory for the install that predates Core records.
mkdir -p legacy-layout/scripts
git -C "$checkout" show 3db6b7a37cff4b7a8f4862e77b38e048a47b71f8:scripts/core-release.py > legacy-layout/scripts/core-release.py
"$py" "$fixture" installed previous "$CORE_PREVIOUS"
"$py" "$fixture" seed
"$py" "$fixture" state before
cd "$checkout"
test "$(git rev-parse HEAD)" = "$CORE_PREVIOUS"
test "$(git rev-parse '@{upstream}')" = "$CORE_TARGET"
test -z "$(git status --porcelain)"

# The previous checkout has no SHA option. Verify the trusted fixture origin
# and advance only the checkout before running the new updater against it.
if bash scripts/update.sh --expected-sha "$CORE_TARGET" > "$RUNNER_TEMP/legacy-update.log" 2>&1; then
  echo 'The legacy updater unexpectedly accepted the SHA option.' >&2
  exit 1
fi
grep -F 'Usage: bash scripts/update.sh [--windows-local-notifications]' "$RUNNER_TEMP/legacy-update.log"
test "$(git rev-parse HEAD)" = "$CORE_PREVIOUS"
test "$(git remote get-url origin)" = "$GITHUB_WORKSPACE"
legacy_ref=refs/worktree/devstack-pin/legacy-fixture
git fetch --no-tags --no-write-fetch-head --refmap= origin "refs/heads/final-acceptance-upstream:$legacy_ref"
test "$(git rev-parse --verify "$legacy_ref^{commit}")" = "$CORE_TARGET"
git update-ref --no-deref -d "$legacy_ref" "$CORE_TARGET"
git merge --ff-only "$CORE_TARGET"
test "$(git rev-parse HEAD)" = "$CORE_TARGET"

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
test "$(git rev-parse HEAD)" = "$CORE_TARGET"
cd "$RUNNER_TEMP"
"$py" "$fixture" backups 0
"$py" "$fixture" installed mismatch "$CORE_PREVIOUS"
"$py" "$fixture" state mismatch
cmp "$evidence/state-before.json" "$evidence/state-mismatch.json"
cd "$checkout"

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
restore_unit
trap - EXIT

cd "$RUNNER_TEMP"
"$py" "$fixture" backups 1
"$py" "$fixture" installed restored "$CORE_PREVIOUS"
"$py" "$fixture" state restored
cmp "$evidence/state-before.json" "$evidence/state-restored.json"
watchdog_witness restored "$CORE_PREVIOUS"
cmp "$evidence/protected-units-before.txt" "$evidence/protected-units-restored.txt"
cmp "$evidence/watchdog-before.txt" "$evidence/watchdog-restored.txt"
# The previous, rolled-back releases never gained the browser vhost.
sudo test ! -e /var/lib/devstack/panel-domains.json
sudo test ! -e /etc/nginx/sites-enabled/devstack-browser-local.conf
legacy_ca="$(sudo sha256sum /var/lib/devstack/ca/rootCA.pem)"
legacy_leaf="$(sudo sha256sum /etc/devstack/certs/devstack.pem)"
(cd "$checkout" && bash scripts/update.sh --expected-sha "$CORE_TARGET" && check_pin_cleanup)
"$py" "$fixture" backups 2
# Disposable Linux DNS only; production Windows entries come from Hosts Event Sync.
printf '127.0.0.1 devstack.local\n' | sudo tee -a /etc/hosts
# Include an inert optional provider UI in the predecessor fingerprint for both updates.
provider=/opt/devstack/paperclip-native
test ! -e "$provider"
test ! -L "$provider"
sudo install -d -o root -g root -m 0755 "$provider" "$provider/dist" "$provider/dist/ui"
printf '%s\n' '// fixture provider UI' | sudo install -o root -g root -m 0644 /dev/stdin "$provider/dist/ui/index.js"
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

# Only this isolated VM contains the two verified a4c7 backups (failed
# attempt and legacy upgrade). Add an unmarked manual neighbour as a canary.
sudo mkdir -m 0700 /var/backups/devstack/update-Manual01
sudo install -m 0600 /opt/devstack/core-release.json /var/backups/devstack/update-Manual01/manual.json
retention_witness() {
  sudo /usr/bin/python3 -I -S -B -X pycache_prefix=/dev/null - "$@" <<'PYTHON'
import hashlib, json, runpy, sys

check = runpy.run_path('/opt/devstack/scripts/devstack-baseline.py')
store = check['BACKUPS']
check['reject_mounts'](store)
stamp = lambda path: check['cache_stamp'](path.lstat())
children = set(store.iterdir())
if len(sys.argv) > 1:
    identifier, revision = sys.argv[1:]
    base = check['backup_path'](identifier)
    marker = store / '.automatic-core-v1'
    check['protected'](marker, directory=False, mode=0o600)
    tree = base / 'installed'
    panel = base / 'panel-domains.before.json'
    assert set(base.iterdir()) == {tree, panel}
    check['protected'](panel, directory=False, mode=0o600)
    record, release = check['read_release_record'](tree)
    assert release['source'] == 'git' and release['revision'] == revision
    assert json.loads(panel.read_bytes())['coreReleaseSha256'] == hashlib.sha256(record).hexdigest()
    _, entries = check['protected_tree'](tree)
    code = check['fingerprint'](entries)
    identity = [stamp(base), stamp(tree), stamp(panel), *(stamp(tree / name) for name, _ in sorted(entries))]
    details = [hashlib.sha256(panel.read_bytes()).hexdigest() + '  ' + panel.name]
    digest = hashlib.sha256(repr((identity, code, details)).encode()).hexdigest()
    assert marker.read_bytes() == f'{identifier} {digest}\n'.encode()
    children.remove(marker)
    children.remove(base)
assert len(children) == 3 and store / 'update-Manual01' in children
history = hashlib.sha256()
for base in sorted(children):
    assert check['backup_path'](base.name) == base
    for path in [base, *sorted(base.rglob('*'))]:
        assert not path.is_symlink()
        history.update(repr((path.relative_to(store), stamp(path))).encode())
        if path.is_file():
            history.update(hashlib.sha256(path.read_bytes()).digest())
print(history.hexdigest())
PYTHON
}
history="$(retention_witness)"
[[ "$history" =~ ^[0-9a-f]{64}$ ]]
test -f /opt/devstack/scripts/devstack-paperclip-instance.service
# The first update above must not activate a socket that was absent.
native_socket=devstack-paperclip-native.socket
native_unit=/etc/systemd/system
if systemctl is-active --quiet "$native_socket"; then exit 1; fi
test ! -S /run/devstack-paperclip-native.sock
if ! getent group devstack-paperclip >/dev/null; then sudo groupadd --system devstack-paperclip; fi
sudo install -m 0644 "/opt/devstack/scripts/$native_socket" "$native_unit/$native_socket"
sudo install -m 0644 /opt/devstack/scripts/devstack-paperclip-native-instance.service \
  "$native_unit/devstack-paperclip-native@.service"
sudo systemctl daemon-reload
sudo systemctl start "$native_socket"
test "$(systemctl is-enabled "$native_socket")" = static

# Real same-tree updates from the disposable upstream. Each build record
# binds its own revision, so run the ordinary pinned updater for both.
parent="$CORE_TARGET"
for phase in later later2; do
  revision="$(git -C "$GITHUB_WORKSPACE" -c user.name='Core acceptance' -c user.email='fixture@example.invalid' \
    commit-tree "$CORE_TARGET^{tree}" -p "$parent" -m "Fixture $phase Core revision")"
  git -C "$GITHUB_WORKSPACE" update-ref refs/heads/final-acceptance-upstream "$revision" "$parent"
  before_socket="$(systemctl show -p ActiveEnterTimestampMonotonic --value "$native_socket")"
  [[ "$before_socket" =~ ^[1-9][0-9]*$ ]]
  (cd "$checkout" && bash scripts/update.sh --expected-sha "$revision" && check_pin_cleanup) |
    tee "$evidence/pc01-$phase-update.log"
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
  previous_backup="$(sed -nE 's|^Previous-code backup kept at: /var/backups/devstack/(update-[A-Za-z0-9]{8})/installed$|\1|p' \
    "$evidence/pc01-$phase-update.log")"
  [[ "$previous_backup" =~ ^update-[A-Za-z0-9]{8}$ ]]
  witness="$(retention_witness "$previous_backup" "$parent")"
  test "$witness" = "$history"
  if [[ "$phase" == later ]]; then
    first_backup="$previous_backup"
    later="$revision"
  else
    test "$previous_backup" != "$first_backup"
    sudo test ! -e "/var/backups/devstack/$first_backup"
    sudo test ! -L "/var/backups/devstack/$first_backup"
  fi
  CORE_TARGET="$revision" "$py" "$fixture" installed "$phase" "$revision"
  "$py" "$fixture" state "$phase"
  cmp "$evidence/state-upgraded.json" "$evidence/state-$phase.json"
  "$py" "$fixture" pc01-backup "$phase" "$previous_backup"
  parent="$revision"
done
printf 'PASS: %s -> %s -> %s retained only the newest automatic Core backup and preserved all three unrelated entries\n' \
  "$CORE_TARGET" "$later" "$revision" | tee "$evidence/core-retention.txt"
sudo systemctl stop "$native_socket"
sudo rm -- "$native_unit/$native_socket" "$native_unit/devstack-paperclip-native@.service"
sudo systemctl daemon-reload
printf '%s\n' 'PASS: Core update restored only the previously active native socket; no owner or Runner was launched' |
  tee "$evidence/paperclip-native-socket-update.txt"
