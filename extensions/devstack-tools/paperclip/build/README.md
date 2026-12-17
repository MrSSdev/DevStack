# Paperclip runtime for a fresh Tools installation

This source builder targets Ubuntu 26.04 on x86-64 Linux, including WSL2. Run it from the approved DevStack checkout on a Linux filesystem with normal executable modes and symlinks. Do not build in a Windows-mounted directory. The private output parent must exist and belong to the unprivileged builder. The output directory must be new.

Prerequisites are Bash, Python 3.11 or later, Git, curl, OpenSSL, CA certificates, rsync, xz-utils, tar, gzip, mawk, build-essential, pkg-config, libssl-dev and a working unprivileged bubblewrap installation. Use the same supported bubblewrap package as the executor. The final SDK on the reference installation occupies about 4.8 GiB. Allow additional space for source, the private package stores, Rust compilation, and both staging copies. No system Node, pnpm or Rust installation is needed.

An example from the approved checkout, with a new private parent and a dedicated build account, follows. The caller supplies the path to this build directory in `BUILD_SCRIPTS`.

```bash
parent=$(mktemp -d "$HOME/pc-build.XXXXXXXX")
env -i PATH=/usr/bin:/bin bash "$BUILD_SCRIPTS/build-paperclip.sh" "$PWD" "$parent/output"
python3 -I -S -B "$BUILD_SCRIPTS/verify-paperclip.py" verify "$parent/output"
```

The builder uses `integrations/paperclip/prepare-native-source.sh` with the existing native, owner recovery, canonical browser and maintenance startup overlays. It checks upstream `89c6e38ad182962d6deb99f58580b822131316f2` and the resulting Git tree `0821aa54798e421ff97d5642ade28df1c0d6b42d`. The d9afd1d installation directory identifies the unchanged server ABI. The full tree above and both provider digests identify the Retry build. Updating an upstream pin or changing the approved script requires reviewing the corresponding checks and qualifying the new bundle.

Node 24.21.0 is extracted as a single file from nodejs.org and checked before first use. pnpm 9.15.4 uses the registry SHA-512. Rustup 1.29.0 uses the pinned upstream Dockerfile digest. Rust 1.97.1 follows the Runner toolchain file. The fetch phase downloads frozen dependencies without lifecycle scripts. The build namespace has no network and uses the final SDK path. The stock server bundler embeds absolute module paths, so the resulting SDK directory must retain its exact name. The protected host installation is never mounted into this namespace. If namespace creation, any build, pin or asset check fails, the builder discards only its new temporary directory.

The stock Runner build compiles the release daemon from Cargo.lock. The stock server checks the current Runner before vendoring. The UI comes from the approved Vite build. The provider is compiled and tested with the same workspace SDK as the server. The stock Codex executable is read from the already locked Linux dependency and compared to the digest enforced by DevStack. No AI account, token or state is part of the output.

## Output contract

- `PAPERCLIP-BUILD.json` contains the exact source identities, digests, file and link counts, and final paths.
- `opt/paperclip-sdk-core-2026.1207.0-d9afd1d` holds the package and the three inventories. The server entrypoint is `server/dist-runtime/index.mjs`. Its SHA-256 is `entrypoint_sha256`. Bind the entire server bundle manifest to the browser registration as required by the existing renderer.
- The owner recovery module is `server/dist/devstack-recover-owner.js`. Its SHA-256 is `recovery_sha256`. Preserve the exact relative link from `server/node_modules/tsx` to the verified loader in the same SDK.
- `opt/paperclip-node-7fde7b8afa19/bin/node` is the only Node runtime for this package.
- `opt/devstack/paperclip-native` is the separate copy of the tested SDK `native-package` with its manifest, worker, UI, Runner and protected owner recovery program.
- `opt/devstack-pc01-codex/codex` is the pinned 0.170.0 executable. The integration does not package login state.
- The `postgres` field identifies the complete native distribution inside the SDK. It includes `bin/initdb`, `bin/postgres`, `bin/pg_ctl`, hydrated relative library links, and `share/postgresql`. If a simpler path is required by systemd, retain the original SDK subtree and install a separate root-owned copy of this whole distribution with symlinks preserved. Check the copy before initialization. Never initialize over an existing PGDATA.

## Privileged handoff

The build receipt is an integrity inventory, not proof of provenance. Build from approved sources using a dedicated account without unrelated writers. Preserve the receipt digest from the controlled build job separately. After the build process and its descendants exit, copy the output contents to an empty root-only staging directory. Preserve file modes and links with `rsync -rltp --safe-links --chown=root:root --chmod=go-w`. Do not copy into a live installation, overlay the Core directory, follow links, or enable hard links. Check the receipt digest against the trusted job. Invoke the verifier from the trusted installer code, never from that staging directory.

```bash
/usr/bin/python3 -I -S -B "$BUILD_SCRIPTS/verify-paperclip.py" verify "$private_stage"
```

The verifier performs no execution of staged binaries. As root it requires root ownership of the complete staged content. It recomputes all inventories and checks the loader, UI assets, migration entry, PostgreSQL, protected commands and duplicate provider/Runner artifacts. Use the existing installer's admission, fresh-install and rollback guards before publishing any paths. This builder creates no services, users, database clusters, credentials, agent records or organizations.

## Local checks

```bash
bash -n build-paperclip.sh
python3 -I -S -B test-build.py
```

These tests replace only the file digests in their own test process and exercise a tiny synthetic package. They do not run the full build or prove a fresh install. A release must separately run the real controlled build, protected staging verification, initialization, server health, empty instance, browser, owner recovery preflight and Native acceptance checks.
