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
wire job records the freshly built Runner path and SHA-256 before execution.
After the native transport opens a thread, the test resolves and hashes the
live Runner's `/proc/<pid>/exe` and requires both to match the build. The mock
uses stdio. The Runner control plane and fixture PostgreSQL use loopback.

Both CI jobs use private PID, mount, and network namespaces. The only
network interface is loopback and there are no default routes. Before
starting either test, the fixture checks that private mounts at `/run`,
`/tmp`, `/var/tmp`, and `/dev/shm` hide a host-side socket probe and the
pathname sockets inventoried from the runner's original network namespace.
It refuses to proceed if an inventoried pathname socket remains visible.
The test process runs as the ordinary runner user with no supplementary
groups and no new privileges. Package installation and compilation take
place before entering these namespaces.

## Real Codex filesystem canary

The separate Ubuntu 26.04 canary starts Codex 0.170.0 from Paperclip's locked
npm dependency. It uses the pinned Runner's argument builder and thread
parameter helper to select `paperclip-runner-workspace-only` with tool
networking disabled. The real app-server must report that profile both from
`config/read` and as the active profile on `thread/start`. The fixture
records the CLI version and launch-argument digest.

A deterministic HTTP Responses fixture listens only on loopback and
rejects auth headers. It returns a single `exec_command` request followed by
a closing message. The trusted fixture first reads all three synthetic
files. Inside the actual Codex sandbox, the command must read the disposable
workspace file and fail to open the provider-home and separate checkout
files. The real app-server must report exit zero with the three expected
markers, and the loopback fixture must receive the command result.

The canary exercises the real Codex executable and the generated Paperclip
policy through app-server. The assigned-tool job separately exercises the
real Runner daemon and server-side tool authority. DevStack controller
integration, subscription sign-in, and ASUS acceptance require their own
tests.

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
empty credential home. The local command exercises the wire and checks the
live executable against the checkout binary. CI additionally requires the
digest recorded immediately after the build and uses the namespace launcher
to verify host socket isolation.

The filesystem canary requires Linux with the stock Codex sandbox working.
Use the loopback-only invocation in `.github/workflows/paperclip-codex-sandbox-canary.yml`.
The Cloud executor's mode-000 Codex socket directory failed the stock
owner-only socket check. The hosted Ubuntu run supplies separate evidence
for its own environment.

An empty provider workspace has no project terminal, Git metadata, or package
manifest. The fixed read proves one operation over the wire. Repository
exploration, local Git, builds and test debugging still require a separately
qualified DevStack Programmer path.
