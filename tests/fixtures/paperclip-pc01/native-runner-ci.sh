#!/usr/bin/env bash
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID -ne 0 ]]
[[ ${PC01_WORKLOAD_CODEX:-} == 1 && ${PC01_CODEX_PRIVATE_STATE:-} == 1 && $INSTALL_MODE == fresh ]]
[[ $# == 2 && $(node --version) == v24.21.0 ]]

work=$1
revision=$2
fixtures=$PWD/tests/fixtures/paperclip-pc01
upstream=$work/native-paperclip
paperclip_sha=1ffe1fecb0d2dab06987d89069fe502842f75d9b
devstack_sha=f5f07c8d9b5eea0b1e3fcd4a272555cfe4844b55
fixture_root=/run/devstack-native-runner-ci
[[ $(git rev-parse HEAD) == "$revision" ]]
[[ $(git rev-parse "${devstack_sha}^{tree}") == 8e0c1cbe0565aa5bc9b6917e38d76803e53afb8d ]]

(
  cd "$fixtures"
  sha256sum --strict -c <<'HASHES'
c596c92c2d64eb19d06e5db603fa38f167f3d409077b3aed5245d4a47efc340b  native-runner-paperclip.patch
bacd6fc0a08bdcc2f27f2094d9f521f052c4280768dc76d057166c43d4a4ef0f  native-runner-systemd.patch
26326b069ebf8afcc9ec9c5e8023eb707c124f890c0a2b6be827da3c3f3b6eb5  native-runner-activation.patch
067d469cc03e9f1a76d81d724e08417cb66d541f7f480b1a8e8aa60d2662064b  native-runner-activation.mts
0e2b582448557caec6b8dad9692b3ada1199f63807ff799624d01607ba748cd5  native-runner-activation.test.mts
HASHES
)
git init -q "$upstream"
git -C "$upstream" fetch --quiet --depth 1 https://github.com/paperclipai/paperclip.git "$paperclip_sha"
git -C "$upstream" -c advice.detachedHead=false checkout --quiet --detach FETCH_HEAD
[[ $(git -C "$upstream" rev-parse HEAD) == "$paperclip_sha" ]]
mock=server/src/__tests__/helpers/devstack-registry-handoff.py
git -C "$upstream" apply --index --exclude="$mock" "$fixtures/native-runner-paperclip.patch"
git -C "$upstream" apply --index "$fixtures/native-runner-systemd.patch"
git -C "$upstream" apply --index "$fixtures/native-runner-activation.patch"
install -m 0644 "$fixtures/native-runner-activation.mts" "$upstream/server/src/__tests__/helpers/"
node --test "$fixtures/native-runner-activation.test.mts"
[[ ! -e $upstream/$mock ]]
git -C "$upstream" diff --cached --check
(
  cd "$upstream"
  [[ $(corepack pnpm --version) == 9.15.4 ]]
  corepack pnpm --filter paperclip --filter '@paperclipai/server...' --filter '@paperclipai/paperclip-runner...' \
    install --frozen-lockfile --ignore-scripts
  postgres=(node_modules/.pnpm/@embedded-postgres+linux-x64@*/node_modules/@embedded-postgres/linux-x64)
  [[ ${#postgres[@]} == 1 && -f ${postgres[0]}/scripts/hydrate-symlinks.js ]]
  (cd "${postgres[0]}" && node scripts/hydrate-symlinks.js)
  node scripts/ensure-plugin-build-deps.mjs
  rustup toolchain install 1.97.1 --profile minimal
  CARGO_PROFILE_DEV_DEBUG=0 cargo +1.97.1 build --locked \
    --manifest-path packages/paperclip-runner/runner/Cargo.toml -p paperclip-runner-core \
    --bin paperclip-runnerd --bin fake-codex-app-server
)

sudo mkdir -m 0755 -- "$fixture_root"
trap 'sudo /usr/bin/python3 -I -S -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$fixture_root"' EXIT
sudo install -d -o root -g root -m 0755 "$fixture_root/daemon" "$fixture_root/tests/fixtures/paperclip-pc01"
for module in paperclip_pc01.py project_executor_sessions.py paperclip_codex_fixture.py; do
  git show "$devstack_sha:daemon/$module" | cmp - "/opt/devstack/daemon/$module"
  sudo install -o root -g root -m 0644 "/opt/devstack/daemon/$module" "$fixture_root/daemon/$module"
done
git show "$devstack_sha:tests/test_paperclip_pc01.py" |
  sudo install -o root -g root -m 0644 /dev/stdin "$fixture_root/tests/test_paperclip_pc01.py"
printf '%s\n' "$devstack_sha" | sudo install -o root -g root -m 0644 /dev/stdin "$fixture_root/fixture-revision"
sudo install -o root -g root -m 0644 tests/project-activation-smoke.py "$fixture_root/tests/"
sudo install -o root -g root -m 0644 "$fixtures/installed-smoke.py" "$fixtures/native-runner-worker.py" \
  "$fixture_root/tests/fixtures/paperclip-pc01/"

PAPERCLIP_DEVSTACK_FIXTURE_ROOT="$fixture_root" /usr/bin/python3 -I -S -B "$fixtures/installed-smoke.py" \
  "$work" "$(command -v node)"
