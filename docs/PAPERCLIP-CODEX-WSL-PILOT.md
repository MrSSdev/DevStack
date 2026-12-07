# Owner-operated WSL pilot boundary

The disposable composition uses Paperclip `v2026.1202.0` and stock Codex
`0.170.0`. It exercises one enrolled agent and one synthetic project, one exact
App Server and stdio executor pair per assignment, a synthetic HTTPS relay, and
a private fake-state canary. The runner uses a tmpfs across worker launches.

## Prepare while admission is disabled

1. Pin the verified Codex binary and assign one stable dedicated Linux UID/GID
   to App Server and its owner-operated login command. Use a bounded, persistent
   Linux filesystem inside WSL with a `0700` `CODEX_HOME` owned by that identity.
   Keep the config and environment files root-managed and read-only in both
   contexts. Place SQLite, logs, and scratch in ephemeral storage. Verify the
   project executor sees neither the store nor the login command, and confirm
   only the dedicated identity can update files in the store. The file store
   needs permission to create `auth.lock` and atomically replace `auth.json` in
   its parent directory. [File-store implementation](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/storage.rs#L189-L212)
   · [Atomic save](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/storage.rs#L274-L295).
2. Use the built-in `openai` provider, `forced_login_method = "chatgpt"`, and
   `cli_auth_credentials_store = "file"`. The fixed launcher must start with a
   clean environment and an explicit allowlist for runtime and approved transport
   settings. Exclude API-key and token variables, provider or issuer overrides,
   and caller-supplied CLI config options. Keep the owner’s normal project tools
   in the executor. The App Server should accept a turn only after its own
   `account/read` with `refreshToken: false` reports a ChatGPT account. A missing
   or different account keeps admission closed. [Auth-mode selection](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/manager.rs#L1616-L1637)
   · [Provider destinations](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/model-provider-info/src/lib.rs#L475-L492).
3. Verify a default-deny network boundary for App Server and the owner's
   short-lived login context, with the executor's restricted network intact.
   Pin exact approved destination names and port `443` in operator-owned policy.
   The pinned default routes start with `auth.openai.com` for sign-in, refresh,
   and logout, and `chatgpt.com` for subscription inference. Treat those names
   as the initial scope and review any workspace-specific or service-selected
   destination before allowing it. Deny `api.openai.com` for this pilot, keeping
   API fallback unavailable even when signed out. Preserve public TLS trust and
   hostname verification for HTTPS and secure WebSocket traffic. [Pinned login issuer](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/server.rs#L78-L81)
   · [Refresh and revoke defaults](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/manager.rs#L239-L243).

## Owner acceptance

1. After the host prerequisites pass, run native `codex login` in the fixed
   dedicated context with the same `CODEX_HOME` as App Server. Complete browser
   sign-in yourself. The stock callback is local to the login client. Verify
   private loopback reachability from the owner browser and close the callback
   with the login process. If private loopback is unavailable, use native
   `codex login --device-auth` only if the account or workspace allows it. [Official authentication guide](https://learn.chatgpt.com/docs/auth#login-on-headless-devices)
   · [Pinned loopback binding](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/server.rs#L637-L655).
2. In the same dedicated context, run `codex login status` and require the
   explicit ChatGPT result. Repeat after a fresh launcher start. This checks the
   login method. Before dispatch, initialize the App Server client with
   `capabilities.experimentalApi: true` and read the current `account/read`
   response with `refreshToken: false`. Confirm `account.type` is `chatgpt` and
   compare the returned `userId` or email, when available, with the intended
   account in the owner's local context. Keep admission closed if the account
   cannot be confirmed. Record only verification outcomes. Keep account
   identifiers and the raw response out of logs and artifacts.

   If a workspace is selected, require `workspaceRouting` and confirm its
   `chatgptAccountId` matches the intended workspace and its HTTPS
   `backendOrigin` matches the approved origin by scheme, host, and effective
   port. Compare `accountRoutingOverride` with any applicable workspace routing
   requirement. If routing is pending, wait for `account/updated` and reread the
   current account and requirements. Keep admission closed if verification
   fails. If no workspace is selected, `workspaceRouting: null` is expected and
   the existing destination policy still applies.

   Limit any later authorized acceptance to one ordinary task and exact
   Stop/revoke. Use normal Codex refresh to test retention. [Pinned status behavior](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/cli/src/login.rs#L488-L550)
   · [App Server account identity and routing](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server/README.md#account-identity)
   · [Pinned account protocol](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L571-L604).
3. For logout, close admission and confirm the exact active session has drained.
   Run `codex logout` in the same dedicated context, then verify explicit signed
   out status on a fresh start. Codex can clear local state when remote revoke
   fails, so record remote revocation as unconfirmed if the native flow reports a
   warning. [Pinned logout semantics](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/manager.rs#L1080-L1116).

## Signed-out App Server preparation

Use the [signed-out CLI evidence from #141](https://github.com/MrSSdev/DevStack/actions/runs/47655172779)
for the stock `codex login status` prerequisite under a disposable dedicated
identity. The separate App Server check uses the same verified release and
starts stdio in a private Linux namespace. It sends only `initialize`,
`initialized`, and `account/read` with `refreshToken: false`. Require
`account: null` and `requiresOpenaiAuth: true`, followed by clean exit and
no credential file. The fixture has no task admission or executor entry point.

Use the x64 binary extracted from the official package pinned in
[#141](https://github.com/MrSSdev/DevStack/pull/141). On a disposable Linux
checkout with unprivileged Bubblewrap and libseccomp available, run the
signed-out check:

```sh
python3 -I -S -B tests/fixtures/codex-stock-stdio/signed-out-app-server.py /path/to/verified/codex
```

The check verifies the binary SHA-256, non-root process credentials, an empty
private home with read-only ChatGPT-only config, a fixed child environment,
and kernel rejection of IPv4 and IPv6 socket creation. The home and scratch
exist only within the namespace. The check runs under the invoking non-root
Linux UID. The dedicated host UID and its separation from the existing
terminal executor still require an owner-observed installed acceptance.

## Remaining transport decision

The CI relay has one synthetic Unix target. It has no approved provider route
or WSL lifecycle. The narrow local option is an existing operator-approved
private `CONNECT` forwarder with a default-deny destination policy, reachable
only from the dedicated contexts. The pinned source resolves HTTPS and WSS
proxy settings. This is a candidate until end-to-end routing, hostname policy,
and exact teardown work in the selected WSL setup. If no such forwarder exists,
the owner must either approve provisioning that specific transport boundary or
keep the pilot disabled. No provider egress or login runs in GitHub CI. [Pinned proxy resolution](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/http-client/src/outbound_proxy.rs#L379-L395).

Obtain separate owner approval for the specific forwarding boundary before
enabling provider traffic or opening a login callback. On the actual WSL
host, verify successful outbound HTTPS and WSS only to approved origins and
default denial for Windows and WSL host addresses, LAN, VPN, and any
unapproved destination, on IPv4 and IPv6. Check DNS handling, route changes,
and removal of the forwarding lease after Stop and revoke. Keep App Server
stdio private and verify the terminal executor keeps its existing network
boundary. [Synthetic routed fixture and WSL limitations](PAPERCLIP-CODEX-ROUTED-EGRESS.md).

Treat native web search as a separate owner acceptance case. For one
ordinary query, require a native App Server web-search event and a source in
the result under the verified ChatGPT account. For live search, record that
`web_search = "live"` was accepted by the pinned client and account policy.
Keep the terminal executor's network and environment policy unchanged.
The signed-out preparation keeps web search disabled.
[Pinned Codex configuration schema](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/core/config.schema.json#L7640-L7647).
