# Local Codex pilot readiness

Use this alongside the [owner acceptance guide](PAPERCLIP-CODEX-WSL-PILOT.md).
The [configuration templates](examples/paperclip-codex-wsl/) and offline
preflight can be prepared while Paperclip admission is closed. The preflight
checks the expected local context. The owner separately verifies the native
account and approved egress before an authorized turn.

## Prepare offline

1. Use the single `devstack-pc01-codex` App Server UID/GID and the pinned Codex
   0.170.0 binary at `/opt/devstack-pc01-codex/codex`. Keep the executable and
   its parent directories root-protected. Mount a bounded persistent ext4 store
   at `/state/home` for that identity with `0700`, `nosuid`, `nodev`, and
   `noexec`. Use a separate ephemeral `/state/tmp` for scratch, SQLite, and logs.
2. Bind the root-owned `config.toml` read-only at `/state/home/config.toml`.
   Install the private copy of `pilot.toml` at
   `/etc/devstack/paperclip-codex-wsl.toml` as `root:devstack-pc01-codex` with
   mode `0640` and root-controlled parents. Fill the proxy address, the storage
   bound in bytes, and the expected ChatGPT user identity. Fill the workspace
   table only when one is selected. The initial pilot admits the stock
   `https://chatgpt.com` workspace origin. An alternate origin needs explicit
   review before use. Keep real identifiers out of tickets, repository commits,
   and logs.
3. Supply an existing operator-controlled HTTP CONNECT tunnel at the fixed
   `http://127.0.0.1:<port>` endpoint within the dedicated context, with only
   `auth.openai.com:443` and `chatgpt.com:443` approved. Keep the context
   loopback-only alongside that local ingress, and separately confirm the
   checkout executor cannot reach the ingress or private store. Require public
   origin TLS validation and explicit denial of unapproved names at the
   operator forwarder. The origin traffic inside CONNECT stays encrypted.
   This draft supplies neither a WSL relay nor a transport installation.
4. From the fixed operator launcher in that context, clear inherited environment
   variables. Set `PATH=/usr/bin:/bin`, `HOME=/state/home`, `CODEX_HOME=/state/home`,
   `TMPDIR=/state/tmp`, and `HTTPS_PROXY` to the manifest value. Run the trusted
   copy of `scripts/paperclip-codex-wsl-preflight.py` with `/usr/bin/python3 -I`
   under the dedicated UID/GID. A pass only establishes local preconditions.
   The script opens no socket, launches no worker, and reads no credentials.

## Owner acceptance

Verify the operator's exact host allowlist and teardown. Use the native login,
fresh-launch account and workspace verification, and logout sequence in the
[owner acceptance guide](PAPERCLIP-CODEX-WSL-PILOT.md#owner-acceptance). The
subscription-only config and proxy rules exclude API-key fallback. Enable one
agent and one disposable project only after confirming the account, selected
workspace when applicable, and the approved route. Keep the pilot disabled if
the route or account differs from the protected manifest. Sign-in and provider
checks are owner-operated and take place outside CI.

## Standard forwarder candidate

Squid provides an explicit `CONNECT` ACL, destination-name and port ACLs, and
a terminal `http_access deny all`. Use an already approved operator service if
one is available. Confirm it serves only the dedicated private ingress, with
exact approved hosts and ports and unmodified TLS. The synthetic CI case uses
disposable Squid, local fake HTTPS and WSS responses, and a single disallowed
synthetic name. It is a stock transport compatibility check. WSL still needs
an operator-owned loopback ingress, isolation from the checkout, and lifecycle
binding for the exact assigned App Server session. [Squid access rules](https://www.squid-cache.org/Doc/config/http_access/)
· [Squid ACL reference](https://www.squid-cache.org/Doc/config/acl/).
