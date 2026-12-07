# One stock Codex subscription turn in PC-01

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
`issue_id` and `account_sha256`.
The hash covers the UTF-8 bytes of a compact JSON array, without a final
newline, with the enrolled email (trimmed and lowercased), native `userId`, and
`workspaceRouting.chatgptAccountId`, in that order. Use the exact native IDs
and unescaped Unicode. An email-only hash cannot authorize this pilot.
Map only the disposable project and set the cap and grant to read-only. The protected replay
ledger consumes the issue before worker dispatch, even if the run subsequently
fails. Do not retry an uncertain run or remove its claim. A confirmed completion
uses the existing single done-and-receipt transaction. The synthetic expected
stdout and the stock turn status are checked before settlement.

Use the verified stock Codex 0.170.0 binary and the dedicated
`devstack-pc01-codex` identity. The mode-0700 Linux home
`/var/lib/devstack-pc01-codex/home` is mounted only in App Server. Root provides
the immutable configuration, which uses the built-in provider and ChatGPT
login method. The app starts with a clean environment. The account gate uses
`account/read` with disabled refresh and accepts only the enrolled personal
Plus/Pro subscription, including Pro tier variants. Stock Codex can return a
routing object even for a personal account. Require the exact enrolled
identity, the HTTPS origin `https://chatgpt.com`, and `NO_CONSTRAINT`. A
workspace display name is optional display data. Pending or absent routing
cannot establish the exact account. Business, Team, Enterprise and other
workspace plans are outside this pilot. They require a separate approved
workspace-specific account, routing and billing policy.

Stock `account/rateLimits/read` must report the same `accountId`, explicitly
allow included usage and report no available or unlimited paid credits.
Stock Codex only exposes `ordinaryUsageAllowed` when the backend account and
user match its active authentication. The broker then rechecks the native
identity and route before starting a thread. Ambiguous identity, quota or
credit responses keep the pilot closed.

## Network and tool boundary

The trusted stock App Server uses the ordinary WSL network, including LAN
reachability. It gets the host resolver and TLS trust read-only and listens
only on private stdio. Its environment starts empty and its persistent
`CODEX_HOME/.env` is shadowed by a read-only empty file. The root-generated
configuration disables MCP, hooks and alternate execution, and selects one
stdio environment with no local fallback. The Exec Server stays in the
existing read-only checkout sandbox, with its own network namespace, socket
filter and no App Server home or auth mounts. Stop and revoke still drain
the exact session cgroup.

## Owner handoff after CI and review

Keep the issue unassigned. After separate approval to deploy the reviewed
revision, prepare the pinned binary and the dedicated `devstack-pc01-codex`
user with an empty mode-0700 Linux `CODEX_HOME` at
`/var/lib/devstack-pc01-codex/home`. In an owner-operated terminal, run the
[stock native sign-in flow](PAPERCLIP-CODEX-WSL-PILOT.md#owner-acceptance)
as that non-root user with the dedicated home, `umask 077`, a clean
environment, the built-in provider, ChatGPT-only login and file credential
storage. Keep logs and SQLite in private disposable scratch. Use the private
loopback callback or native device auth if the account allows it. Complete
sign-in yourself and close that login process before authorizing a run.
The application home accepts only the stock private auth files and empty
configuration mount placeholders.

In the same context confirm `codex login status`, then verify the native
account fingerprint and included-usage response without logging identifiers
or credentials. Check that purchased credits and automatic recharge are
unavailable. The quota read cannot lock billing state for the duration of a
request. Authorize only the single disposable read-only issue once those
checks pass. No trusted login or live run has been verified by the synthetic
tests.
