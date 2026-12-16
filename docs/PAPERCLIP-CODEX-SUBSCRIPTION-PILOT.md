# One stock Codex subscription turn in PC-01

**Historical PC-01 fixture.** The fixed Process assignment and workspace
UUID below belong to this pilot. Deployed Codex uses the [native Runner](../integrations/paperclip/README.md#native-organization-access)
and [project sharing](PAPERCLIP-ADMIN.md#share-or-change-one-project).

This opt-in path uses the existing Paperclip Process wrapper, verified run and
project binding, the read-only cap and grant, the registered stdio Exec Server,
and exact settlement and Stop/revoke. The default configuration leaves it
disabled. Keep the existing model-free and offline fixture setup for their
respective tests.

Use the separately enrolled disposable `executor-accept-paperclip-a` project
and its one paused test agent, with automatic wake and heartbeat disabled.
The exact Paperclip issue selects a fixed task whose only requested operation
is reading the synthetic `pc01-codex.txt` file with content `before` and a final
newline. The issue's title and description are never submitted to the provider.
The root-owned policy accepts an optional `codex_subscription` object with
`issue_id` and `account_sha256`. For Business Pro Lite, also set
`business_prolite_workspace_id` to the single approved native workspace UUID.
The hash covers the UTF-8 bytes of a compact JSON array, without a final
newline, with the enrolled email (trimmed and lowercased), native `userId`, and
`workspaceRouting.chatgptAccountId`, in that order. Use the exact native IDs
and unescaped Unicode. An email-only hash cannot authorize this pilot.
Map only the disposable project and set the cap and grant to read-only. The protected replay
ledger consumes the issue before worker dispatch, even if the run subsequently
fails. Do not retry an uncertain run or remove its claim. A confirmed completion
uses the existing single done-and-receipt transaction. The synthetic expected
stdout and the stock turn status are checked before settlement.

The native read-only run has a single 120-second `CLOCK_BOOTTIME` work
budget from reservation, including launch, account checks and proof. Install
and reload the updated broker unit using the PC-01 operator instructions so its
outer lifetime is 155 seconds. In the dedicated subscription agent's Process
configuration use `timeoutSec: 160` with the existing `graceSec: 3`. Allow at
least 170 seconds from assignment to observe admission and settlement. Keep
exact Stop/revoke armed and close the temporary grant as soon as the attempt
ends. The model-free and offline fixture work budgets are still 25 seconds.

For failed attempts, the broker journal records the failure stage, the
available App Server and Exec Server exit statuses, and the local state of
`turn/start`. `send-started` leaves delivery uncertain. `acknowledged`
means the App Server returned a turn ID. Neither establishes provider
inference or billing. A missing diagnostic is reported as unknown.

Use the verified stock Codex 0.170.0 binary and the dedicated
`devstack-pc01-codex` identity. The mode-0700 Linux home
`/var/lib/devstack-pc01-codex/home` is mounted only in App Server. Root provides
the immutable configuration, which uses the built-in provider and ChatGPT
login method. The app starts with a clean environment. The account gate uses
`account/read` with disabled refresh and accepts only the enrolled personal
Plus/Pro subscription (including Pro tier variants) or the explicitly pinned
Business Pro Lite workspace. Business Pro Lite must report exactly
`self_serve_business_prolite`, distinct from `prolite`, `business`, and
usage-based Business. The immutable configuration sets the stock
`forced_chatgpt_workspace_id` to that one UUID. The runtime verifies the exact
enrolled identity and the same workspace ID before and after the quota
check. Both modes require the approved default native route
`https://chatgpt.com` with `NO_CONSTRAINT`. A different backend or routing
override, missing routing or account identity, and other workspace plans keep
the pilot closed. The display name has no role in approval.

Stock `account/rateLimits/read` must report the same `accountId`, explicitly
allow included usage and explicitly report no available or unlimited paid
credits. Stock Codex only exposes `ordinaryUsageAllowed` when the backend
account and user match its active authentication. A Business Pro Lite quota
snapshot that reports a conflicting plan or a balance other than zero also
blocks dispatch. Absent or null included usage or credit state blocks both
thread and turn creation. The wire schema permits null values, and the actual
responses for the owner's subscription have yet to be verified.

## Network and tool boundary

The trusted stock App Server uses the ordinary WSL network, including LAN
reachability. It gets the host resolver and TLS trust read-only and listens
only on private stdio. For WSL 2's generated `/mnt/wsl/resolv.conf`, the App
Server takes a bounded read-only snapshot at launch after verifying the
standard symlink, root-owned sticky tmpfs and root-owned regular file.
Leave automatic resolver generation enabled for WSL DNS tunneling.

The App Server starts with an empty environment and a read-only empty file
at `.env` in its ephemeral `CODEX_HOME`. Its separate persistent auth
directory is mounted only in the App Server. Fixed links in the ephemeral
home let stock file storage replace `auth.json` atomically beside its commit
lock. The root-generated configuration disables MCP, hooks and alternate
execution and selects one stdio environment with no local fallback. The Exec
Server stays in the existing read-only checkout sandbox with its own network
namespace and socket filter. Only the App Server can access its home and
auth mounts. Stop and revoke still drain the exact session cgroup.

## Owner handoff after CI and review

Keep the issue unassigned. If native sign-in already succeeded, retain that
session. For a future owner-operated sign-in, use the pinned binary as the
dedicated non-root `devstack-pc01-codex` user in an ordinary WSL terminal.
Start with a clean environment and `umask 077`. Keep `CODEX_HOME` at
`/var/lib/devstack-pc01-codex/home` (0700). Under a fresh private Linux
scratch directory created with `mktemp -d`, create a separate 0700 `HOME`
and private `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`,
`XDG_CACHE_HOME` and `TMPDIR`. Send the stock `sqlite_home` and `log_dir`
to scratch as well. Use ChatGPT-only login with file credential storage
and the exact approved `forced_chatgpt_workspace_id`.

Set `BROWSER=/usr/bin/true` in that clean environment before invoking stock
`codex login`. Codex 0.170.0 uses
[webbrowser 1.2.4](https://docs.rs/webbrowser/1.2.4/webbrowser/), which honors
`BROWSER` on Linux/WSL. Open the link printed by Codex in the owner's
Windows browser and complete the native loopback flow. Use stock device
auth only if the loopback route is unavailable and the workspace permits
it. Keep the link and codes local. Close the login process before
authorizing a run.

The persistent home accepts stock private auth files and empty configuration
mount placeholders only. It also accepts the exact empty mode-0600
`auth.json.lock` with the dedicated owner and one link. Stock Codex uses
that lock during credential commits. Preserve it together with `auth.json`
and `auth.lock`. App Server places `CODEX_HOME`, `HOME`, logs and SQLite in
its private ephemeral mount. It sets `TMPDIR` to the parent of `CODEX_HOME`
so stock 0.170.0 skips creating optional arg0 aliases.

### Existing sign-in residue (requires separate approval)

With the pilot disabled and no login, browser or App Server process running
under the dedicated UID, verify the top-level `tmp`, `.config` and `.local`
entries are still the exact observed directories. If approved, use a fresh
mode-0700 directory on the same Linux filesystem, owned by the dedicated UID,
and move only those three directories there as opaque trees, preserving their
names and permissions. Stop if any entry is a symlink, ownership or type
differs, or a destination exists. Keep the archive private: the browser
profile may contain credentials. Do not inspect, copy out, or delete its
contents. Leave the stock auth files and both locks in place.

Before live assignment, confirm `codex login status` in the dedicated
context. Use stock `account/read` with `refreshToken: false`, then
`account/rateLimits/read`, and summarize only the approved plan, identity
match, route and usage/credits statuses. The checks use no inference and
cannot lock billing state for a later request. Keep the issue unassigned if
any gate is inconclusive. Confirm auto-recharge is off separately.
