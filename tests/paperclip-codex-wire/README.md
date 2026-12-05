# Paperclip Codex assigned-tool wire fixture

[DevStack #100](https://github.com/MrSSdev/DevStack/issues/100) tracks this proof.
The fixture builds the real native Runner daemon from Paperclip v2026.1202.0
(`1ffe1fecb0d2dab06987d89069fe502842f75d9b`). A deterministic Node app-server
speaks JSON-RPC over stdio. The Runner advertises an assigned read and carries
its request over the native Runner protocol to Paperclip's server-side tool
authority. A synthetic gateway reads a local fixture file outside the
provider's empty workspace. The test confirms exactly one gateway call,
schema rejection before server dispatch, and denial before the gateway after
the issue loses its execution binding.

The mock checks that neither the checkout path nor the static gateway fixture
value is passed over the provider wire or in the provider environment. The
trusted app-server reads an inert file in its generated provider home. The
standalone CI job runs the test as the ordinary runner user in a fresh Linux
network namespace with loopback as its only interface and no default routes.
The mock uses stdio and the Runner control plane and fixture PostgreSQL use
loopback. Package installation and compilation happen before entering the
namespace.

This is a wire proof with synthetic data. Kernel enforcement of the Codex
shell's filesystem policy, the DevStack controller integration, the official
subscription login, and ASUS acceptance require separate evidence. In the
Cloud executor, the pinned Codex CLI's sandbox smoke stopped on its
owner-only app-server socket directory check. Independent Bubblewrap and
`unshare` smoke tests also failed to write the UID map on the executor's
read-only procfs. A real-Codex canary requires an Ubuntu runner that can
launch the actual sandbox, a local deterministic inference endpoint and two
synthetic files. The trusted provider must see its home canary, the shell
must be denied both the home and checkout canaries, and the assigned read
must still succeed. Keep the wire check independent of that gate.

## Reproduce

Use a disposable Paperclip checkout, Node 24.22.3, pnpm 9.15.4 through Corepack,
and Rust 1.97.0. From the Paperclip checkout, build the pinned dependencies
and daemon.

```sh
git switch --detach 1ffe1fecb0d2dab06987d89069fe502842f75d9b
corepack pnpm --filter paperclip --filter @paperclipai/paperclip-runner... --filter @paperclipai/server... install --ignore-scripts --frozen-lockfile
node scripts/ensure-plugin-build-deps.mjs
CARGO_PROFILE_DEV_DEBUG=0 cargo +1.97.0 build --locked --manifest-path packages/paperclip-runner/runner/Cargo.toml -p paperclip-runner-core --bin paperclip-runnerd
```

From the DevStack checkout, run the fixture.

```sh
bash tests/paperclip-codex-wire/run.sh /path/to/disposable-paperclip-checkout
```

The script copies the test into the disposable checkout for the duration of
Vitest and removes it on exit. It starts Vitest with a clean environment and an
empty credential home. The local command exercises the wire. For the separate
network assertion, use the namespace invocation in the CI workflow.

An empty provider workspace has no project terminal, Git metadata, or package
manifest. The fixed read proves one operation over the wire. Repository
exploration, local Git, builds and test debugging still require a separately
qualified DevStack Programmer path.
