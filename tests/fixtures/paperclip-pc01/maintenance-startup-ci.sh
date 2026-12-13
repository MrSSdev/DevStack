#!/usr/bin/env bash
# Run after the browser fixture has populated the pinned pnpm store.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 && $(git rev-parse HEAD) == "$TOPIC_SHA" ]]
work=$(mktemp -d "$RUNNER_TEMP/maintenance.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
source_dir=integrations/paperclip
prior=702005bf1b4afca44397b1a50339b3b41b5c542c
mkdir "$work/return-source" "$work/etc"
git fetch --no-tags --no-write-fetch-head --depth=1 https://github.com/MrSSdev/DevStack.git "$prior"
git archive "$prior" "$source_dir"/native-readiness.{pin,patch} | tar x -C "$work/return-source" --strip-components=2
cp "$source_dir"/{canonical-browser.pin,canonical-browser.patch,maintenance-startup.patch,prepare-native-source.sh} "$work/return-source/"
bash "$source_dir/prepare-native-source.sh" "$work/candidate" --owner-recovery --canonical-browser --maintenance-startup
bash "$work/return-source/prepare-native-source.sh" "$work/prior" --canonical-browser --maintenance-startup

for dir in "$work/candidate" "$work/prior"; do
  (
    cd "$dir"
    pnpm install --offline --frozen-lockfile --ignore-scripts
    for hydrate in node_modules/.pnpm/@embedded-postgres+linux-x64@*/node_modules/@embedded-postgres/linux-x64/scripts/hydrate-symlinks.js; do
      (cd "$(dirname "$hydrate")/.." && node scripts/hydrate-symlinks.js)
    done
    # Complete native library aliases before the checkout becomes read-only.
    (cd server && node --import tsx --input-type=module -e '
      import { prepareEmbeddedPostgresNativeRuntime } from "../packages/db/src/embedded-postgres-native.ts";
      await prepareEmbeddedPostgresNativeRuntime();
    ')
    node scripts/ensure-plugin-build-deps.mjs
    pnpm --filter @paperclipai/paperclip-runner build:typescript
    git diff --exit-code --quiet
  )
done
cp tests/fixtures/paperclip-pc01/maintenance-startup.mjs "$work/candidate/server/"
printf 'fixture:x:%s:%s::/home/fixture:/bin/bash\n' "$(id -u)" "$(id -g)" > "$work/etc/passwd"
printf 'fixture:x:%s:\n' "$(id -g)" > "$work/etc/group"
printf '127.0.0.1 localhost\n' > "$work/etc/hosts"
printf 'hosts: files\npasswd: files\ngroup: files\n' > "$work/etc/nsswitch.conf"
for mode in control held; do
  env -i PATH=/usr/bin:/bin bwrap --die-with-parent --new-session --unshare-net --unshare-pid --unshare-ipc \
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
    --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run --dir /home/fixture --ro-bind "$work/etc" /etc \
    --ro-bind "$(command -v node)" /runtime/node --ro-bind "$work/candidate" /candidate --ro-bind "$work/prior" /prior \
    --clearenv --setenv LANG C.UTF-8 --setenv PATH /runtime:/usr/bin:/bin --setenv HOME /home/fixture \
    --chdir /candidate/server /runtime/node --import tsx maintenance-startup.mjs "$mode"
done
