#!/usr/bin/env bash
set -Eeuo pipefail
[[ $# == 1 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]
[[ $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' ]]
profile=${DEVSTACK_INSTALLED_NATIVE_PROFILE:-developer}
[[ $profile == developer || $profile == read-only ]]
source_root=$(git rev-parse --show-toplevel)
paperclip=$(realpath "$1")
root=/run/devstack-native-runner-ci
account=devstack-native-runner-ci
slug=executor-accept-paperclip-a
testfile=src/live/devstack-installed-native-runner.test.ts
revision=$(git rev-parse HEAD)

paperclip_base=89c6e38ad182962d6deb99f58580b822131316f2
paperclip_tree=${DEVSTACK_VERIFIED_PAPERCLIP_TREE:?verified Paperclip tree is required}
[[ $paperclip_tree =~ ^[0-9a-f]{40}$ ]]
[[ $(git -C "$paperclip" rev-parse HEAD) == "$paperclip_base" ]]
[[ $(git -C "$paperclip" rev-parse v2026.1207.0) == "$paperclip_base" ]]
[[ $(git -C "$paperclip" write-tree) == "$paperclip_tree" ]]
git -C "$paperclip" diff --quiet --exit-code
[[ -z $(git -C "$paperclip" ls-files --others --exclude-standard) ]]
[[ $(jq -er '.revision' /opt/devstack/core-release.json) == "$revision" ]]
for module in project_executor_sessions paperclip_native_exec paperclip_pc01 project_registered_executor; do
  cmp "$source_root/daemon/$module.py" "/opt/devstack/daemon/$module.py"
done
[[ $(sha256sum /opt/devstack-pc01-codex/codex | cut -d' ' -f1) == 880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971 ]]
python3 "$source_root/tests/native-runner-installed/no-local-fallback.py" /opt/devstack-pc01-codex/codex
[[ ! -e $root && ! -e /etc/devstack/paperclip-pc01.json && ! -e $HOME/projects/$slug ]]
! getent passwd "$account"

# Match project-activation-ci.sh prerequisites for the disposable HTTPS panel.
activation_ca=/usr/local/share/ca-certificates/devstack-activation.crt
sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem "$activation_ca"
printf '127.0.0.1 devstack.test %s.test\n' "$slug" | sudo tee -a /etc/hosts >/dev/null
panel_rc=0
panel_status=$(curl --silent --noproxy '*' --cacert "$activation_ca" --max-time 12 \
  --output /dev/null --write-out '%{http_code}' https://devstack.test/api/session) || panel_rc=$?
printf 'panel_preflight curl_exit=%s http_status=%s\n' "$panel_rc" "${panel_status:-000}"
[[ $panel_rc == 0 && $panel_status == 200 ]]

# Existing installation runner provisions Node and the signed distro Bubblewrap
# backport. Use dependencies from the pinned upstream lockfile.
(
  cd "$paperclip"
  corepack pnpm --filter '@paperclipai/paperclip-runner...' install --frozen-lockfile --ignore-scripts
  rustup toolchain install 1.97.1 --profile minimal
  CARGO_PROFILE_DEV_DEBUG=0 cargo +1.97.1 build --locked \
    --manifest-path packages/paperclip-runner/runner/Cargo.toml -p paperclip-runner-core --bin paperclip-runnerd
)
binary="$paperclip/packages/paperclip-runner/runner/target/debug/paperclip-runnerd"
digest="sha256:$(sha256sum "$binary" | cut -d' ' -f1)"
sudo mkdir -m 0755 -- "$root"
project_creation_attempted=false
created_account=false
created_workspace=false
cleanup() {
  local status=$?
  trap - EXIT
  if [[ $project_creation_attempted == true ]]; then
    python3 - "$source_root/tests/project-activation-smoke.py" "$slug" <<'PY' || status=1
import runpy
import sys
support = runpy.run_path(sys.argv[1])
slug = sys.argv[2]
if slug in support['registry']():
    support['delete'](slug)
PY
  fi
  sudo rm -rf -- "$root" || status=1
  if [[ $created_account == true ]]; then sudo userdel "$account" || status=1; fi
  if [[ $created_workspace == true ]]; then sudo rmdir /workspace || status=1; fi
  exit "$status"
}
trap cleanup EXIT

if [[ ! -e /workspace ]]; then
  sudo mkdir -m 0755 /workspace
  created_workspace=true
fi
[[ -d /workspace && ! -L /workspace && $(stat -c '%u %a' /workspace) == '0 755' && -z $(ls -A /workspace) ]]
sudo useradd --system --user-group --no-create-home --home-dir "$root/private" --shell /usr/sbin/nologin "$account"
created_account=true
sudo install -d -o "$account" -g "$account" -m 0700 "$root/private" "$root/private/codex" "$root/private/runner"
sudo install -o root -g root -m 0755 "$binary" "$root/paperclip-runnerd"
sudo install -o root -g root -m 0644 "$source_root/tests/native-runner-installed/owner.py" "$root/owner.py"
python3 - "$source_root/tests/project-activation-smoke.py" "$slug" <<'PY'
import runpy
import sys
support = runpy.run_path(sys.argv[1])
assert sys.argv[2] not in support['registry'](), 'Disposable project name is already registered'
support['wait_manager']()
PY
project_creation_attempted=true
project=$(python3 - "$source_root/tests/project-activation-smoke.py" "$slug" <<'PY'
import runpy
import sys
from pathlib import Path
support = runpy.run_path(sys.argv[1])
slug = sys.argv[2]
support['create'](slug, laravel=True, starter_kit='none', local_mail=False)
project = support['wait_installer'](slug)
assert support['pilot']('activate', slug)['project_id'] == project
checkout = support['PROJECTS'] / slug
(checkout / 'native-stdio.txt').write_text('before\n')
checkout.chmod(0o700)
print(project)
PY
)
jq -n --arg revision "$revision" --arg project "$project" --arg digest "$digest" --argjson developer_uid "$UID" \
  --arg profile "$profile" '{revision:$revision,project:$project,digest:$digest,developer_uid:$developer_uid,profile:$profile}' \
  | sudo install -o root -g root -m 0600 /dev/stdin "$root/installed.json"
(
  cd "$paperclip/packages/paperclip-runner"
  corepack pnpm --filter @paperclipai/paperclip-eval-kernel build
  DEVSTACK_INSTALLED_NATIVE_CI=1 DEVSTACK_INSTALLED_NATIVE_PROFILE="$profile" corepack pnpm exec vitest run "$testfile"
)
