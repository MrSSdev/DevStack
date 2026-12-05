#!/usr/bin/env bash
set -euo pipefail

readonly paperclip_commit=1ffe1fecb0d2dab06987d89069fe502842f75d9b
readonly node_version=v24.22.3

if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "Usage: bash tests/paperclip-codex-wire/run.sh /path/to/disposable-paperclip-checkout [build-digest-file]" >&2
  exit 2
fi

fixture_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
upstream_dir=$(cd -- "$1" && pwd -P)
[[ $(git -C "$upstream_dir" rev-parse HEAD) == "$paperclip_commit" ]]
git -C "$upstream_dir" diff --quiet HEAD --
[[ $(node --version) == "$node_version" ]]
runner="$upstream_dir/packages/paperclip-runner/runner/target/debug/paperclip-runnerd"
test -x "$runner"
printf 'Paperclip %s\nNode %s\n' "$paperclip_commit" "$node_version"
runner=$(realpath -- "$runner")
if [[ $# -eq 2 ]]; then
  read -r digest built_path < "$2"
  [[ "$built_path" == packages/paperclip-runner/runner/target/debug/paperclip-runnerd ]]
else
  [[ ${PC100_REQUIRE_LOOPBACK_NAMESPACE:-0} != 1 ]]
  digest=$(sha256sum "$runner" | cut -d' ' -f1)
fi
[[ "$digest" =~ ^[0-9a-f]{64}$ ]]
printf '%s  %s\n' "$digest" "$runner" | sha256sum --check

if [[ ${PC100_REQUIRE_LOOPBACK_NAMESPACE:-0} == 1 ]]; then
  [[ $(ip -o link show | awk -F ': ' '{print $2}') == lo ]]
  [[ -z $(ip -4 route show default) && -z $(ip -6 route show default) ]]
  ip -br address show lo
  echo 'Network namespace has only loopback and no default routes'
else
  echo 'Network namespace assertion is disabled for this local run'
fi

test_home=$(mktemp -d)
fixture_target="$upstream_dir/server/src/services/native-runtime/devstack-pc100-assigned-tool-wire.test.ts"
copied_fixture=false
cleanup() {
  if "$copied_fixture"; then rm -f -- "$fixture_target"; fi
  rmdir -- "$test_home"
}
trap cleanup EXIT

# Refuse to overwrite an existing file, even in a disposable checkout.
(set -o noclobber; cat "$fixture_dir/assigned-tool-wire.test.ts" > "$fixture_target")
copied_fixture=true

cd -- "$upstream_dir/server"
env -i PATH="$PATH" LANG=C.UTF-8 CI=true NO_COLOR=1 TMPDIR="${TMPDIR:-/tmp}" \
  PC100_RUNNER_PATH="$runner" PC100_RUNNER_SHA256="$digest" \
  CODEX_HOME="$test_home" PAPERCLIP_HOME="$test_home" PAPERCLIP_TEST_HOST_HOME="$test_home" \
  ../node_modules/.bin/vitest run --config vitest.config.ts \
  src/services/native-runtime/devstack-pc100-assigned-tool-wire.test.ts --reporter=verbose
