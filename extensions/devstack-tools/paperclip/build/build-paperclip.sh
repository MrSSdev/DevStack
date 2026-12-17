#!/usr/bin/env bash
# Unprivileged Ubuntu amd64 builder. No writes in /opt, source or host HOME.
set -Eeuo pipefail
export PATH=/usr/bin:/bin
[[ $EUID != 0 && $(uname -sm) == 'Linux x86_64' && $# == 2 ]] || {
    echo 'Usage as a dedicated build user: bash build-paperclip.sh <approved-devstack> <new-output>' >&2
    exit 2
}
here=$(dirname "$(realpath -e -- "${BASH_SOURCE[0]}")")
source_root=$(realpath -e -- "$1")
parent=$(realpath -e -- "$(dirname -- "$2")")
name=$(basename -- "$2")
out="$parent/$name"
[[ $name =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]+$ && ! -e $out && ! -L $out ]]
[[ -O $parent && -d $parent && -z $(find "$parent" -maxdepth 0 -perm /022 -print) ]] || {
    echo 'Create a private output parent directory owned by the build user.' >&2
    exit 1
}
[[ -f $source_root/integrations/paperclip/prepare-native-source.sh ]]
for cmd in bwrap rsync curl tar xz git gcc g++ make mawk sha256sum python3 openssl; do
    command -v "$cmd" >/dev/null || { echo "Missing build dependency: $cmd" >&2; exit 1; }
done
umask 077
work=$(mktemp -d "$parent/.paperclip.XXXXXXXXXX")
trap 'rm -rf --one-file-system -- "$work"' EXIT
cd "$work"
mkdir home tools stage
export HOME=$work/home
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM NODE_OPTIONS NODE_PATH
sdk=paperclip-sdk-core-2026.1207.0-d9afd1d
node=paperclip-node-7fde7b8afa19
prefix=/opt/$sdk
pg=node_modules/.pnpm/@embedded-postgres+linux-x64@18.1.0-beta.16/node_modules/@embedded-postgres/linux-x64/native
codex=node_modules/.pnpm/@openai+codex@0.170.0-linux-x64/node_modules/@openai/codex/vendor/x86_64-unknown-linux-musl/bin/codex
integration="$source_root/integrations/paperclip"
printf 'builder:x:%s:%s:Build:/build/home:/bin/bash\n' "$(id -u)" "$(id -g)" > passwd
printf 'builder:x:%s:\n' "$(id -g)" > group

fetch() {
    env -i PATH="$PATH" HOME="$HOME" curl --disable --fail --silent --show-error \
        --proto '=https' --proto-redir '=https' --location --retry 2 --connect-timeout 20 \
        --max-time 1200 --output "$2" "$1"
}
check_file() {
    printf '%s  %s\n' "$1" "$2" | sha256sum --check
}

# Preflight the same namespace required for the private /opt build. Do not
# fall back to a build in the caller's home or on the installed host paths.
bwrap --unshare-all --die-with-parent --ro-bind /usr /usr --symlink usr/lib /lib \
    --symlink usr/lib64 /lib64 -- /usr/bin/true
check_file 59dcb9a5d9c213f4a58b206c6507c536b51b185f527f645e34bab7c9ea8f9b13 "$integration/prepare-native-source.sh"
env -i HOME="$HOME" PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
    /bin/bash "$integration/prepare-native-source.sh" "$work/source" \
    --canonical-browser --owner-recovery --maintenance-startup
verify_source() {
    [[ $(git -C source rev-parse HEAD) == 89c6e38ad182962d6deb99f58580b822131316f2 ]]
    [[ $(git -C source write-tree) == d9afd1d3e0d9dbc95c83df4d2c1376ceeba59c6b ]]
    git -C source diff --quiet --
    check_file d44e2238d0db22352b3fc884c409a47cd769b83ecec2ac5288ac1bc9ddea5eb3 source/pnpm-lock.yaml
    check_file bec215166a14be6186ef60bcee63bda15596de6512323d2cb5f303d9202a4dad source/packages/paperclip-runner/runner/Cargo.lock
}
verify_source
mkdir -p "tools/home" "tools/bin" "tools/pnpm" "runtime/bin"
# Ubuntu's /usr/bin/cc, c++ and awk point into /etc/alternatives, which
# deliberately is not mounted. Resolve these three aliases in the private PATH.
ln -s /usr/bin/gcc tools/bin/cc
ln -s /usr/bin/g++ tools/bin/c++
ln -s /usr/bin/mawk tools/bin/awk
# Only stream out the one pinned executable. No archive paths are installed.
fetch https://nodejs.org/dist/v24.21.0/node-v24.21.0-linux-x64.tar.xz node.tar.xz
tar -xOJf node.tar.xz node-v24.21.0-linux-x64/bin/node > runtime/bin/node
check_file 7fde7b8afa198da66257f42ee2001d874c7355631e6d1579a5fb5ef1f246df4c runtime/bin/node
chmod 0755 runtime/bin/node
fetch https://registry.npmjs.org/pnpm/-/pnpm-9.15.4.tgz pnpm.tgz
[[ $(openssl dgst -sha512 -binary pnpm.tgz | openssl base64 -A) == 'stwg4vxys+GISEWbNzWaMgZGY+VielHkx0ssKd2OjgSRSDw6u0B4nP1Xi/Ni+2uoJhsF8Dh9dnku1uI+o7G2oA==' ]]
tar -xzf pnpm.tgz --strip-components=1 -C tools/pnpm --no-same-owner --no-same-permissions
ln -s ../pnpm/bin/pnpm.cjs tools/bin/pnpm
# Same bootstrap pin and compiler as the pinned upstream Dockerfile.
fetch https://static.rust-lang.org/rustup/archive/1.29.0/x86_64-unknown-linux-gnu/rustup-init tools/rustup-init
check_file 4acc9acc76d5079515b46346a485974457b5a79893cfb01112423c89aeb5aa10 tools/rustup-init
chmod 0755 tools/rustup-init
# No checkout credentials, desktop sockets, SSH, personal HOME or installed
# Paperclip paths are visible. Only dependency acquisition has networking.
namespace=(
    --unshare-all --die-with-parent --new-session --clearenv
    --ro-bind /usr /usr --tmpfs /usr/local --symlink usr/bin /bin
    --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --dev /dev --proc /proc --tmpfs /tmp
    --ro-bind "$work/passwd" /etc/passwd --ro-bind "$work/group" /etc/group
    --ro-bind "$work/runtime" "/opt/$node"
    --bind "$work/source" "$prefix" --bind "$work/tools" /build
    --setenv HOME /build/home --setenv USER builder --setenv LANG C.UTF-8
    --setenv PATH "/opt/$node/bin:/build/bin:/build/cargo/bin:/usr/bin:/bin"
    --setenv CARGO_HOME /build/cargo --setenv RUSTUP_HOME /build/rustup
    --setenv RUSTUP_TOOLCHAIN 1.97.1 --setenv PG_NATIVE "$pg"
    --setenv CI true --chdir "$prefix"
)
bwrap "${namespace[@]}" --share-net \
    --ro-bind /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt \
    --ro-bind /etc/resolv.conf /etc/resolv.conf --ro-bind /etc/hosts /etc/hosts \
    -- /bin/bash -euo pipefail -c '
        umask 022
        printf "int main(void){return 0;}\n" | cc -x c - -o /tmp/test-cc
        /tmp/test-cc
        [[ $(node --version) == v24.21.0 && $(pnpm --version) == 9.15.4 ]]
        /build/rustup-init -y --no-modify-path --profile minimal --default-toolchain none
        rustup toolchain install 1.97.1 --profile minimal --component rustfmt --no-self-update
        cargo fetch --locked --target x86_64-unknown-linux-gnu --manifest-path packages/paperclip-runner/runner/Cargo.toml
        pnpm install --frozen-lockfile --ignore-scripts --store-dir /build/store
    '
verify_source
bwrap "${namespace[@]}" --setenv CARGO_NET_OFFLINE true --setenv CARGO_BUILD_JOBS 2 \
    --setenv PAPERCLIP_TYPECHECK_LOW_MEMORY 1 --setenv NODE_OPTIONS --max-old-space-size=6144 \
    -- /bin/bash -euo pipefail -c '
        umask 022
        [[ $(rustc --version) == "rustc 1.97.1 "* ]]
        (cd "$PG_NATIVE/.." && node scripts/hydrate-symlinks.js)
        "$PG_NATIVE/bin/initdb" --version
        "$PG_NATIVE/bin/postgres" --version
        node scripts/ensure-plugin-build-deps.mjs
        pnpm --filter @paperclipai/paperclip-runner build
        provider=packages/plugins/sandbox-providers/devstack-native
        mkdir -p "$provider/node_modules/@paperclipai"
        ln -sr packages/plugins/sdk "$provider/node_modules/@paperclipai/plugin-sdk"
        ln -sr packages/paperclip-runner "$provider/node_modules/@paperclipai/paperclip-runner"
        (cd "$provider" && node build.mjs && node --test test/worker.test.mjs test/project-id.test.mjs test/lifecycle.test.mjs)
        PAPERCLIP_RUNNER_VENDOR_REQUIRE_CURRENT=1 pnpm --filter @paperclipai/server build
        bash scripts/prepare-server-ui-dist.sh
        (cd server && node scripts/bundle-runtime.mjs)
        node --check server/dist-runtime/index.mjs
        node --check server/dist/devstack-recover-owner.js
    '
verify_source

# Keep the loader, TypeScript workspace modules, migrations and runtime
# dependencies. A frozen pnpm layout relies on their relative symlinks.
umask 022
dest="$work/stage/opt/$sdk"
host="$work/stage/opt/devstack/paperclip-native"
mkdir -p "$dest" "$host"
(cd source && rsync -rltpR --exclude=.git --exclude=target --exclude=.cache \
    --chmod=D755,Fa+r,Fa+X,Fgo-w,Fu+w \
    package.json pnpm-lock.yaml pnpm-workspace.yaml node_modules packages skills \
    server/{dist,dist-runtime,node_modules,package.json,provider-assets,scripts/bundle-runtime.mjs,ui-dist} "$dest/")
# pnpm can hoist the two build-time workspaces into its hidden dependency
# directory. The installed server serves the prebuilt UI and has no CLI
# workspace. Omit only aliases to those exact omitted roots in the staged copy.
python3 -ISB - "$dest" <<'PY'
import os
from pathlib import Path
import sys
root = Path(sys.argv[1])
hoist = root / 'node_modules/.pnpm/node_modules'
for link in (*hoist.glob('*'), *hoist.glob('@*/*')):
    if link.is_symlink() and link.parent.resolve(strict=True) == link.parent:
        target = Path(os.path.normpath(link.parent / os.readlink(link)))
        if target in (root / 'ui', root / 'cli') and not os.path.lexists(target):
            link.unlink()
PY
install -Dm0755 runtime/bin/node "stage/opt/$node/bin/node"
install -Dm0555 "source/$codex" stage/opt/devstack-pc01-codex/codex
provider="$dest/packages/plugins/sandbox-providers/devstack-native"
cp -R "$provider/dist" "$provider/package.json" "$host/"
install -m0755 "$dest/packages/paperclip-runner/dist/bin/paperclip-runnerd" "$host/paperclip-runnerd"
install -m0755 "$integration/recover-owner" "$host/recover-owner"
cp -R "$host" "$dest/native-package"
python3 -I -S -B "$here/verify-paperclip.py" seal "$work/stage"
mv --no-clobber -T -- "$work/stage" "$out"
[[ ! -e $work/stage ]]
