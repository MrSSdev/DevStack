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
`issue_id`, `account_sha256` (SHA-256 of the intended account email, trimmed and
lowercased), and `egress: "owner-verified-private-connect"`. Map only that
disposable project and set the cap and grant to read-only. The protected replay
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
Plus/Pro subscription, including Pro tier variants. Unknown plans, workspace
routing, API-key mode, missing accounts and account mismatches fail closed.
Stock `account/rateLimits/read` must explicitly allow included usage and
report no available or unlimited paid credits. Ambiguous credit responses
keep the pilot closed.

## Before owner sign-in or live assignment

Reuse an existing operator-approved, default-deny CONNECT forwarder. The
session-scoped loopback endpoint uses stock systemd socket-proxyd to reach its
fixed Unix ingress at `/run/devstack-pc01-connect/forwarder.sock`. The ingress
must have root-controlled parents, a root-owned listener and socket mode
0660 for the dedicated `devstack-pc01-codex-relay` group. A root-owned systemd
socket can activate a forwarder under its own identity. The broker and
launcher check the ingress and peer. The session has no uplink, with its relay
and App Server on private loopback and the project executor in a separate
restricted namespace. The operator controls the forwarder's destination
policy. The presence of the socket alone cannot verify that policy.

Before signing in on the actual ASUS, verify that this existing forwarding
path permits only the reviewed `auth.openai.com:443` and `chatgpt.com:443`
destinations, verifies ordinary TLS and supports HTTPS and WSS. Verify default
denial of API-key endpoints, arbitrary destinations, direct IPv4/IPv6, and
Windows/WSL/LAN/VPN addresses and resolvers, including after network changes.
Confirm loss or withdrawal of policy fails closed, and exact Stop/revoke
drains the relay and any active forwarding connections. If the forwarder or
any of these guarantees is unavailable, leave the pilot disabled. No new
network policy or forwarder is provisioned by this change.

Only then use the owner-operated dedicated native login described in the
[WSL pilot boundary](PAPERCLIP-CODEX-WSL-PILOT.md). Confirm the account in that
context before authorizing one issue. Verify the account has no purchased
credit balance or automatic recharge. The quota read is a precondition and
cannot lock billing state for the duration of a request. This patch's synthetic tests do not
establish live ChatGPT auth, WSL network readiness or live latency under the
existing PC-01 lease.
