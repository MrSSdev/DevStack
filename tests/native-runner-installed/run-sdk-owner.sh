#!/usr/bin/env bash
# Run on a fresh installed #166 job, after provisioning Codex and Bubblewrap.
set -Eeuo pipefail
umask 022

fail() { printf 'native SDK owner preflight: %s\n' "$*" >&2; exit 1; }
preflight_only=false
if [[ ${1:-} == --preflight ]]; then preflight_only=true; shift; fi
[[ $# == 2 ]] || fail 'usage: run-sdk-owner.sh [--preflight] PAPERCLIP_CHECKOUT SMOKE_TS'
[[ $(ps -p 1 -o comm=) == systemd ]] || fail 'requires systemd as PID 1'
[[ $(. /etc/os-release; printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]] || fail 'requires Ubuntu 26.04'
[[ $EUID != 0 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || fail 'requires the disposable hosted job account'
[[ $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' ]] || fail 'requires the #166 Bubblewrap backport'
source_root=$(git rev-parse --show-toplevel)
paperclip=$(realpath "$1")
smoke=$(realpath "$2")
sdk_mode=${SDK_OWNER_SMOKE_MODE:-developer}
case "$sdk_mode" in
  developer)
    devstack_tree=bed2e280a2dd5daf7bff57aac3a4af40b5fc59a0
    paperclip_tree=2e3829cb1d6f4dc8400d7918282534794bc2fafe
    ;;
  read-only)
    devstack_revision=a8f9e8aec6a885bd6bc59e9379cded8d33c92ead
    devstack_tree=fbb1f0da2fb611f2149188978c6d30a3ea8bfbe6
    : "${PC01_EVIDENCE_DIR:?verified evidence directory is required}"
    [[ -d $PC01_EVIDENCE_DIR && ! -L $PC01_EVIDENCE_DIR && -O $PC01_EVIDENCE_DIR ]] ||
      fail 'unexpected diagnostic evidence directory'
    paperclip_tree=8dfd83c4568442a2e6e9961c35c28867a8949945
    ;;
  *) fail 'expected developer or read-only fixture mode' ;;
esac
installed=/opt/devstack
bundle=$installed/paperclip-native
unit=devstack-sdk-owner-smoke.service
runtime=/run/devstack-paperclip-native
testfile=server/src/__tests__/devstack-native-installed-smoke.ts
slug=executor-accept-paperclip-a
core=devstack-sdk-owner-ci
runner=devstack-sdk-runner-ci
group=devstack-paperclip
owner_config=/etc/devstack/paperclip-native.json
policy=/etc/devstack/paperclip-pc01.json
vhost=/etc/nginx/sites-available/devstack-manager.conf
ca=/var/lib/devstack/ca/rootCA.pem
pg_port=55438
host_line='127.0.0.1 devstack.test # devstack-sdk-owner-ci'

assert_hash() { [[ $(sha256sum "$1" | cut -d' ' -f1) == "$2" ]] || fail "digest mismatch for $1"; }
[[ $(git -C "$source_root" write-tree) == "$devstack_tree" ]] || fail 'unexpected DevStack product tree'
if [[ $sdk_mode == read-only ]]; then
  [[ $(git -C "$source_root" rev-parse HEAD) == "$devstack_revision" &&
     $(git -C "$source_root" rev-parse 'HEAD^{tree}') == "$devstack_tree" &&
     $(git -C "$source_root" rev-parse 'HEAD^') == 3b7ae5c1357f582e9f468db830a254b102452ea6 ]] ||
    fail 'unexpected diagnostic RO revision or production parent'
  [[ $(jq -er '.revision' "$installed/core-release.json") == "$devstack_revision" ]] ||
    fail 'installed Core revision differs from RO candidate'
fi
[[ $(git -C "$paperclip" rev-parse HEAD) == 89c6e38ad182962d6deb99f58580b822131316f2 &&
   $(git -C "$paperclip" write-tree) == "$paperclip_tree" ]] || fail 'unexpected Paperclip base or tree'
git -C "$paperclip" diff --quiet || fail 'unstaged Paperclip changes'
git -C "$source_root" diff --quiet || fail 'unstaged DevStack changes'
[[ -z $(git -C "$paperclip" ls-files --others --exclude-standard) ]] || fail 'unexpected Paperclip source files'
assert_hash "$smoke" 1d1d8de092ead6635d035a9c698918bf8d96f986ab660d3343678c7ca43e4df6
assert_hash /opt/devstack-pc01-codex/codex 880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971
for rel in daemon/{paperclip_native_owner,paperclip_native_exec,project_executor_sessions,paperclip_pc01,paperclip_project_cap,project_registered_executor,project_executor}.py \
  scripts/apply-update.sh scripts/devstack-paperclip-native{.socket,-instance.service,-nginx.conf}; do
  cmp "$source_root/$rel" "$installed/$rel" || fail "installed $rel differs from candidate"
done
for path in "$bundle" "$runtime" "$owner_config" "$policy" /run/devstack-paperclip-native.sock \
  "$HOME/projects/$slug" "$paperclip/$testfile"; do
  [[ ! -e $path && ! -L $path ]] || fail "occupied fixture path $path"
done
list_units() { systemctl list-units --all --no-legend --no-pager --plain --full "$@"; }
assert_free_units() {
  local loaded defined candidate pattern
  loaded=$(list_units) || fail 'systemd list-units failed'
  defined=$(systemctl list-unit-files --no-legend --no-pager --full) || fail 'systemd list-unit-files failed'
  # An empty filtered list can return 1, so enumerate first and match names here.
  while read -r candidate _; do
    [[ -n $candidate ]] || continue
    for pattern in "$@"; do
      [[ $candidate != $pattern ]] || fail 'a matching systemd unit already exists'
    done
  done <<<"$loaded"$'\n'"$defined"
}
assert_free_units "$unit" 'devstack-paperclip-native*.socket' 'devstack-paperclip-native*@*.service'
for account in "$core" "$runner"; do ! getent passwd "$account" || fail "fixture account $account already exists"; done
[[ -d /opt && ! -L /opt && $(stat -c '%u' -- /opt) == 0 ]] || fail 'unprotected /opt ancestor'
opt_mode=$(stat -c '%a' -- /opt)
(( (8#$opt_mode & 8#022) == 0 )) || fail 'use the existing hosted fixture /opt preparation'
sudo -n test -r "$ca" || fail 'DevStack root CA unavailable'
for service in devstackd nginx; do systemctl is-active --quiet "$service" || fail "requires $service"; done
[[ $(grep -Fc '    listen 127.0.0.1:443 ssl;' "$vhost") == 1 ]] || fail 'unexpected DevStack TLS vhost'
! grep -Fq 'devstack-paperclip-native-nginx.conf' "$vhost" || fail 'PRP already configured'
[[ -z $(ss -Hlt "sport = :43127 or sport = :$pg_port") ]] || fail 'fixture port occupied'
[[ ! -e /workspace || ( ! -L /workspace && $(stat -c '%u %a' /workspace) == '0 755' && -z $(ls -A /workspace) ) ]] ||
  fail 'requires an empty protected host /workspace'
node_bin=$(command -v node) || fail 'requires Node 24 from #166'
[[ $("$node_bin" -p 'process.versions.node.split(".")[0]') == 24 ]] || fail 'requires Node 24'
[[ $(pnpm --version) == 9.15.4 ]] || fail 'requires pinned pnpm from the #166 setup'
rustup run 1.97.1 cargo --version >/dev/null || fail 'requires the #166 Rust toolchain'
pg_bin=$(pg_config --bindir) || fail 'provision PostgreSQL server binaries in the hosted job'
[[ -x $pg_bin/initdb && -x $pg_bin/pg_ctl ]] || fail 'missing PostgreSQL server binaries'
printf 'PASS native SDK owner preflight\n'
if $preflight_only; then exit 0; fi

stage=$(mktemp -d /tmp/devstack-sdk-owner-ci.XXXXXXXX)
chmod 0711 "$stage"
session=devstack-paperclip-native
if [[ $sdk_mode == developer ]]; then session="devstack-paperclip-native-ci-${stage##*.}"; fi
socket=$session.socket
template=$session@.service
smoke_description="DevStack SDK $sdk_mode smoke ${stage##*.}"
workspace_created=false
project_requested=false
project=
core_created=false
runner_created=false
group_created=false
bundle_created=false
socket_installed=false
template_installed=false
smoke_requested=false
pg_started=false
policy_installed=false
config_installed=false
vhost_edited=false
hosts_edited=false
smoke_copied=false
project_fixture() {
  python3 - "$source_root/tests/project-activation-smoke.py" "$slug" "$1" <<'PY'
import runpy
import sys
support = runpy.run_path(sys.argv[1])
slug, operation = sys.argv[2:]
if operation == 'check':
    assert slug not in support['registry'](), 'fixture project already registered'
elif operation == 'create':
    support['wait_manager']()
    support['create'](slug, laravel=True, starter_kit='none', local_mail=False)
    project = support['wait_installer'](slug)
    assert support['registry']()[slug]['project_id'] == project
    assert support['pilot']('activate', slug)['project_id'] == project
    (support['PROJECTS'] / slug).chmod(0o700)
    print(project)
elif slug in support['registry']():
    support['delete'](slug)
PY
}
controller() { sudo -n /usr/bin/python3 -I -S "$installed/daemon/project_executor_sessions.py" "$@"; }
stop_owned_unit() {
  local name=$1 property=$2 expected=$3 observed
  if ! observed=$(systemctl show --property="$property" --value "$name"); then
    printf 'Cannot inspect fixture unit %s\n' "$name" >&2
    return 1
  fi
  if [[ $observed != "$expected" ]]; then
    printf 'Fixture unit ownership unconfirmed for %s\n' "$name" >&2
    return 1
  fi
  sudo systemctl stop "$name"
}
cleanup_native_units() {
  local loaded name
  if $smoke_requested; then
    loaded=$(list_units "$unit") || return 1
    if [[ -n $loaded ]]; then
      read -r name _ <<<"$loaded"
      [[ $name == "$unit" ]] || return 1
      stop_owned_unit "$unit" Description "$smoke_description" || return 1
    fi
  fi
  if $socket_installed; then
    loaded=$(list_units "$socket") || return 1
    if [[ -n $loaded ]]; then
      read -r name _ <<<"$loaded"
      [[ $name == "$socket" ]] || return 1
      stop_owned_unit "$socket" FragmentPath "/etc/systemd/system/$socket" || return 1
    fi
  fi
  if $template_installed; then
    # Accept=yes derives instance names from this invocation's socket unit.
    loaded=$(list_units "$session@*.service") || return 1
    while read -r name _; do
      [[ -n $name ]] || continue
      [[ $name == "$session@"*.service ]] || return 1
      stop_owned_unit "$name" FragmentPath "/etc/systemd/system/$template" || return 1
    done <<<"$loaded"
    sudo rm -f "/etc/systemd/system/$template" || return 1
  fi
  if $socket_installed; then sudo rm -f "/etc/systemd/system/$socket" || return 1; fi
  if $template_installed || $socket_installed; then
    sudo systemctl daemon-reload || return 1
    if sudo test -d "$runtime"; then sudo rmdir "$runtime" || return 1; fi
  fi
}
cleanup_postgres() {
  local state
  if "$pg_bin/pg_ctl" -D "$stage/pg" status >/dev/null; then
    "$pg_bin/pg_ctl" -D "$stage/pg" -m fast -w stop || return 1
    if "$pg_bin/pg_ctl" -D "$stage/pg" status >/dev/null; then
      state=0
    else
      state=$?
    fi
  else
    state=$?
  fi
  # pg_ctl status returns 3 for a stopped server; anything else is unsafe to remove.
  if [[ $state != 3 ]]; then
    printf 'PostgreSQL fixture stop unconfirmed (pg_ctl status %s)\n' "$state" >&2
    return 1
  fi
}
summarize_native_owner() {
  local loaded name states entry active result status
  local instances=0 running=0 failed=0 exited_nonzero=0 unknown=0 refusals
  if ! loaded=$(list_units "$session@*.service" 2>/dev/null); then
    printf 'SDK_OWNER_SYSTEMD observation=unavailable\n'
    return
  fi
  while read -r name _; do
    [[ $name == "$session@"*.service ]] || continue
    instances=$((instances + 1))
    active= result= status=
    if ! states=$(sudo systemctl show --no-pager -p ActiveState -p Result -p ExecMainStatus -- "$name" 2>/dev/null); then
      unknown=$((unknown + 1))
      continue
    fi
    while IFS= read -r entry; do
      case "$entry" in
        ActiveState=*) active=${entry#*=} ;;
        Result=*) result=${entry#*=} ;;
        ExecMainStatus=*) status=${entry#*=} ;;
      esac
    done <<<"$states"
    if [[ $active == active || $active == activating ]]; then running=$((running + 1)); fi
    if [[ $active == failed || ( -n $result && $result != success ) ]]; then failed=$((failed + 1)); fi
    if [[ $status =~ ^[1-9][0-9]*$ ]]; then exited_nonzero=$((exited_nonzero + 1)); fi
  done <<<"$loaded"
  # Count one fixed public refusal only; the raw journal stays on this host.
  if ! refusals=$(sudo journalctl --no-pager -q --output=cat --unit="$session@*.service" 2>/dev/null |
      awk '{ if ($0 == "Protected native owner unavailable") n++ } END { print n+0 }'); then
    refusals=unavailable
  fi
  printf 'SDK_OWNER_SYSTEMD instances=%s active=%s failed=%s exited_nonzero=%s unknown=%s protected_refusals=%s\n' \
    "$instances" "$running" "$failed" "$exited_nonzero" "$unknown" "$refusals"
}
collect_native_owner_stages() {
  # Filter before retaining evidence. This also works if the exact owner unit
  # has already been collected by systemd after the Core watchdog.
  sudo journalctl --no-pager -q --output=cat --unit="$session@*.service" 2>/dev/null |
    awk '/^SDK_OWNER_NATIVE_STAGE (decision_received|decision_refused|launch_thread_started|launch_thread_failed|relay_ready|executor_enqueued|executor_connected|executor_verified|runner_spawned|runner_listener_verified|runner_identity_confirmed|runner_identity_unconfirmed|runner_exited_before_listener|relay_peer_verified|descriptor_sent|relay_handoff_failed)$/ { print }
    /^SDK_OWNER_NATIVE_STAGE pre_spawn_(bridge|auth_stage|host_claim|auth_launch|popen)_(timeout|busy|permission|already_exists|not_found|exec_format|storage|os_error|deadline|guard_refused|invalid_state|operation_error)$/ { print }
    /^SDK_OWNER_NATIVE_STAGE (probe_(ok|spawn_error|exit_nonzero|timeout)|(probe|popen)_permission_(cwd|executable|setup|stdio|unknown)_(eacces|eperm))$/ { print }'
}
record_sdk_owner_stages() {
  awk -v evidence="$PC01_EVIDENCE_DIR/sdk-owner-stages.txt" '
    { print; fflush() }
    /^SDK_OWNER_STAGE ingress_ready (begin|ok|failed ingress_watchdog)$/ ||
    /^SDK_OWNER_CORE_AUTHORIZATION (begin|allowed|refused|failed)$/ ||
    /^SDK_OWNER_TASK (submit accepted|private_endpoint received)$/ {
      print >> evidence
      fflush(evidence)
    }'
}
cleanup() {
  local status=$? keep_stage=false keep_owner=false
  trap - EXIT
  set +e
  if [[ "$status" != 0 ]] && $smoke_requested; then summarize_native_owner; fi
  if $smoke_requested && [[ $sdk_mode == read-only ]]; then
    if ! collect_native_owner_stages | tee "$PC01_EVIDENCE_DIR/native-owner-stages.txt"; then
      printf 'SDK_OWNER_NATIVE_OBSERVATION unavailable\n' >> "$PC01_EVIDENCE_DIR/native-owner-stages.txt"
      if [[ $status == 0 ]]; then status=1; fi
    elif [[ $status == 0 ]] && ! grep -Fxq 'SDK_OWNER_NATIVE_STAGE probe_ok' "$PC01_EVIDENCE_DIR/native-owner-stages.txt"; then
      printf 'SDK_OWNER_NATIVE_OBSERVATION spawn_probe_unconfirmed\n' >> "$PC01_EVIDENCE_DIR/native-owner-stages.txt"
      status=1
    elif [[ $status == 0 ]] && ! grep -Fxq 'SDK_OWNER_NATIVE_STAGE runner_identity_confirmed' "$PC01_EVIDENCE_DIR/native-owner-stages.txt"; then
      printf 'SDK_OWNER_NATIVE_OBSERVATION identity_unconfirmed\n' >> "$PC01_EVIDENCE_DIR/native-owner-stages.txt"
      status=1
    elif [[ $status == 0 ]] && ! grep -Fxq 'SDK_OWNER_NATIVE_STAGE runner_listener_verified' "$PC01_EVIDENCE_DIR/native-owner-stages.txt"; then
      printf 'SDK_OWNER_NATIVE_OBSERVATION listener_unconfirmed\n' >> "$PC01_EVIDENCE_DIR/native-owner-stages.txt"
      status=1
    fi
  fi
  if ! cleanup_native_units; then
    printf 'Native SDK fixture retained after unconfirmed teardown\n' >&2
    keep_owner=true
    keep_stage=true
    status=1
  fi
  if ! $keep_owner && [[ -n $project ]] && $policy_installed; then
    controller grant none "$project" paperclip-pc01 >/dev/null || status=1
  fi
  if $vhost_edited; then
    sudo install -m 0644 "$stage/vhost.original" "$vhost" &&
      sudo nginx -t && sudo systemctl reload nginx || status=1
  fi
  if ! $keep_owner && $project_requested; then project_fixture delete || status=1; fi
  if $hosts_edited; then
    sudo python3 - "$host_line" <<'PYHOST' || status=1
import sys
from pathlib import Path
hosts = Path('/etc/hosts')
marker = (sys.argv[1] + '\n').encode()
hosts.write_bytes(b''.join(line for line in hosts.read_bytes().splitlines(keepends=True) if line != marker))
PYHOST
  fi
  if $pg_started && ! cleanup_postgres; then
    printf 'PostgreSQL fixture retained after an unconfirmed stop\n' >&2
    keep_stage=true
    status=1
  fi
  if $smoke_copied; then rm -f "$paperclip/$testfile" || status=1; fi
  if ! $keep_owner && $config_installed; then sudo rm -f "$owner_config" || status=1; fi
  if ! $keep_owner && $policy_installed; then sudo rm -f "$policy" || status=1; fi
  if ! $keep_owner && $bundle_created; then sudo rm -rf -- "$bundle" || status=1; fi
  if ! $keep_owner && $runner_created; then sudo userdel "$runner" || status=1; fi
  if ! $keep_owner && $core_created; then sudo userdel "$core" || status=1; fi
  if ! $keep_owner && $group_created; then sudo groupdel "$group" || status=1; fi
  if ! $keep_owner && $workspace_created; then sudo rmdir /workspace || status=1; fi
  if $keep_stage; then
    printf 'Retained fixture directory: %s\n' "$stage" >&2
  else
    rm -rf -- "$stage" || status=1
  fi
  exit "$status"
}
trap cleanup EXIT

cd "$paperclip"
pnpm --filter '@paperclipai/server...' install --frozen-lockfile --ignore-scripts
pnpm --filter @paperclipai/plugin-sdk build
pnpm --dir packages/paperclip-runner run ensure:eval-build-deps
pnpm --dir packages/paperclip-runner exec tsc -p tsconfig.json
CARGO_PROFILE_DEV_DEBUG=0 cargo +1.97.1 build --locked --manifest-path packages/paperclip-runner/runner/Cargo.toml \
  -p paperclip-runner-core --bin paperclip-runnerd
binary=$(realpath "${CARGO_TARGET_DIR:-packages/paperclip-runner/runner/target}/debug/paperclip-runnerd")
runner_sha=$(sha256sum "$binary" | cut -d' ' -f1)
digest="sha256:$runner_sha"
# The provider is a standalone package outside the workspace lockfile.
plugin=$paperclip/packages/plugins/sandbox-providers/devstack-native
cp -R "$plugin/src" "$plugin/build.mjs" "$plugin/package.json" "$stage/"
npm --prefix "$stage" install --no-package-lock --ignore-scripts --no-audit --no-fund
mkdir -p "$stage/node_modules/@paperclipai"
ln -s "$paperclip/packages/plugins/sdk" "$stage/node_modules/@paperclipai/plugin-sdk"
ln -s "$paperclip/packages/paperclip-runner" "$stage/node_modules/@paperclipai/paperclip-runner"
(cd "$stage"; "$node_bin" build.mjs)

if [[ ! -e /workspace ]]; then sudo install -d -m 0755 /workspace; workspace_created=true; fi
if ! getent group "$group" >/dev/null; then sudo groupadd --system "$group"; group_created=true; fi
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$core"
core_created=true
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$runner"
runner_created=true
assert_runner() {
  [[ $(stat -c '%a %u %g %h' -- "$bundle/paperclip-runnerd") == '755 0 0 1' ]] ||
    fail 'installed Runner mode or ownership changed'
  assert_hash "$bundle/paperclip-runnerd" "$runner_sha"
}
sudo install -d -m 0755 -o root -g root "$bundle" "$bundle/dist"
bundle_created=true
sudo install -m 0755 "$binary" "$bundle/paperclip-runnerd"
sudo install -m 0644 "$stage/package.json" "$bundle/package.json"
sudo install -m 0644 "$stage/dist/"{worker.js,manifest.js} "$bundle/dist/"
assert_runner
sudo install -m 0644 "$ca" "$stage/ca.pem"

cd "$source_root"
project_fixture check
project_requested=true
project=$(project_fixture create)
company=$(cat /proc/sys/kernel/random/uuid)
agent=$(cat /proc/sys/kernel/random/uuid)
# The installed controller uses the local checkout ID; Paperclip uses its own project UUID.
paperclip_project=$(cat /proc/sys/kernel/random/uuid)
jq -n --arg c "$company" --arg a "$agent" --arg remote "$paperclip_project" --arg p "$project" \
  --arg pin "$(printf '%064d' 0)" \
  '{api_port:3443,api_cert_sha256:$pin,company_id:$c,agent_id:$a,projects:{($remote):$p},late_write_issue_ids:[]}' |
  sudo install -m 0600 /dev/stdin "$policy"
policy_installed=true
generation=$(tr -d '-' </proc/sys/kernel/random/uuid)
if [[ $sdk_mode == read-only ]]; then
  controller grant read-only "$project" "$generation" paperclip-pc01 >/dev/null
else
  controller grant developer "$project" "$generation" paperclip-pc01 --services '' >/dev/null
fi
# A fresh project normally starts at revision zero. Use its actual revision.
cap_revision=$(sudo /usr/bin/python3 -I -S - "$project" <<'PY'
import sys
sys.path.append('/opt/devstack/daemon')
from paperclip_project_cap import read
from project_executor_sessions import registry_lock
with registry_lock():
    print(read(sys.argv[1])['revision'])
PY
)
controller set-paperclip-project-cap "$project" "$cap_revision" "$sdk_mode" >/dev/null
jq -n --arg core "$core" --arg unit "$unit" --arg user "$runner" --arg binary "$bundle/paperclip-runnerd" \
  --arg digest "$digest" '{core_user:$core,core_unit:$unit,runner_user:$user,runner:$binary,digest:$digest,version:"2026.1207.0"}' |
  sudo install -m 0600 /dev/stdin "$owner_config"
config_installed=true

if ! getent hosts devstack.test >/dev/null; then
  printf '%s\n' "$host_line" | sudo tee -a /etc/hosts >/dev/null
  hosts_edited=true
fi
python3 -c 'import socket; assert {x[4][0] for x in socket.getaddrinfo("devstack.test", 443, type=socket.SOCK_STREAM)} == {"127.0.0.1"}'
cp "$vhost" "$stage/vhost.original"
sed '/^    listen 127\.0\.0\.1:443 ssl;$/a\    include /opt/devstack/scripts/devstack-paperclip-native-nginx.conf;' "$stage/vhost.original" >"$stage/vhost.fixture"
vhost_edited=true
sudo install -m 0644 "$stage/vhost.fixture" "$vhost"
sudo nginx -t
sudo systemctl reload nginx
curl --silent --show-error --fail --noproxy '*' --max-time 5 --cacert "$stage/ca.pem" \
  --resolve devstack.test:443:127.0.0.1 https://devstack.test/ >/dev/null

"$pg_bin/initdb" -D "$stage/pg" -A trust --no-locale -U sdk_smoke >/dev/null
(umask 077; touch "$stage/postgres.log")
pg_started=true
"$pg_bin/pg_ctl" -D "$stage/pg" -l "$stage/postgres.log" -o "-h 127.0.0.1 -p $pg_port -k $stage" -w start >/dev/null
"$pg_bin/createdb" -h 127.0.0.1 -p "$pg_port" -U sdk_smoke devstack_sdk_test

install -m 0644 "$smoke" "$paperclip/$testfile"
smoke_copied=true
(cd "$paperclip/server"; sudo -u "$core" "$node_bin" --import tsx -e '') ||
  fail 'fixture Core account cannot load dependencies from Paperclip checkout'
sudo -u "$core" test -r "$paperclip/$testfile" || fail 'fixture Core account cannot read Paperclip checkout'
assert_free_units "$unit" 'devstack-paperclip-native*.socket' 'devstack-paperclip-native*@*.service'
sudo install -m 0644 "$installed/scripts/devstack-paperclip-native-instance.service" "/etc/systemd/system/$template"
template_installed=true
sudo install -m 0644 "$installed/scripts/devstack-paperclip-native.socket" "/etc/systemd/system/$socket"
socket_installed=true
sudo systemctl daemon-reload
sudo systemctl start "$socket"
assert_free_units "$unit"
# ExecStartPre uses the same user, primary and supplementary groups,
# environment and working directory as the smoke's ExecStart.
[[ "$node_bin" =~ ^/[a-zA-Z0-9_./-]+$ ]] || fail 'unexpected Node path for systemd preflight'
smoke_requested=true
sudo systemd-run --unit="$unit" --description="$smoke_description" --wait --pipe --collect --uid="$core" \
  --property=Type=exec --property="SupplementaryGroups=$group" --property=RuntimeMaxSec=180 \
  --property=RuntimeDirectory=devstack-sdk-owner-smoke --property=RuntimeDirectoryMode=0700 \
  --property="ExecStartPre=$node_bin --import tsx ${testfile#server/} --owner-guard-preflight" \
  --working-directory="$paperclip/server" \
  --setenv=PAPERCLIP_HOME=/run/devstack-sdk-owner-smoke \
  --setenv=DEVSTACK_INSTALLED_SDK_OWNER_CI=1 --setenv=PAPERCLIP_DEVSTACK_NATIVE_OWNER=1 \
  --setenv="DEVSTACK_INSTALLED_SDK_OWNER_MODE=$sdk_mode" \
  --setenv="DEVSTACK_FIXTURE_RUNNER_DIGEST=$digest" \
  --setenv="NODE_EXTRA_CA_CERTS=$stage/ca.pem" \
  --setenv="PAPERCLIP_TEST_DATABASE_URL=postgresql://sdk_smoke@127.0.0.1:$pg_port/devstack_sdk_test" \
  --setenv="DEVSTACK_FIXTURE_COMPANY_ID=$company" --setenv="DEVSTACK_FIXTURE_AGENT_ID=$agent" \
  --setenv="DEVSTACK_FIXTURE_PROJECT_ID=$paperclip_project" \
  "$node_bin" --import tsx "${testfile#server/}" |
  { if [[ $sdk_mode == read-only ]]; then record_sdk_owner_stages; else cat; fi; }
if [[ $sdk_mode == read-only ]]; then
  assert_runner
  printf 'PASS exact 0755 Runner after SDK settlement\n'
fi
