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
3. Verify an independent, fail-closed network boundary for the App Server
   and the owner's short-lived login context before handling credentials.
   The approved target is outbound public HTTPS/WSS, without a fixed OpenAI
   hostname allowlist, and without access to Windows, the WSL host, LAN or VPN.
   Verify IPv4 and IPv6, including route/policy changes and DNS/proxy handling.
   Keep the executor's network unchanged. Preserve TLS and hostname validation.
   Provider-use restrictions come from the trusted ChatGPT-only configuration,
   a clean credential environment and verified account admission, not from
   treating an OpenAI hostname list as an authentication control. Do not enable
   paid API fallback or public inbound access.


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

The CI relay is synthetic and provides no physical WSL isolation evidence.
No live route has been approved for deployment. Prove the boundary on the
target WSL setup with controlled no-credential probes before enabling provider
traffic or a login callback. Otherwise leave traffic and task admission disabled.
[Physical WSL preflight and approved scope](https://github.com/MrSSdev/AsusDevDoc/blob/paperclip-devstack-strategy/ASUS/PAPERCLIP-CODEX-WSL-PREFLIGHT-2026-12-06.md).

## Native public web search

Use the already authorized first disposable Paperclip task for the search
check. Before the turn, read the resolved on-disk configuration for the
actual task cwd with `config/read` and the search-mode restrictions with
`configRequirements/read`. Record only the relevant redacted values.
Require a completed native `webSearch` item for the same turn and a public
source in the result. The item does not identify the search mode; pinned
Codex can fall back to a different mode when policy or provider capabilities
do not allow the configured preference. To claim live freshness, compare a
specific recently changed value from an official public page cited by Codex
with a fresh independent read. If freshness is not demonstrated, report
only that native search worked, or report its failure separately. Keep the
executor's network restrictions unchanged. The signed-out probe keeps web
search disabled.
[Pinned configuration protocol](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/app-server-protocol/src/protocol/v2/config.rs#L392-L435)
· [Pinned turn search-mode resolver](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/core/src/config/mod.rs#L3193-L3237).

