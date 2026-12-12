# Stock Codex offline account preflight

Issue [#100](https://github.com/MrSSdev/DevStack/issues/100) has an explicit CI
preflight for the Linux x64 build of stock Codex App Server 0.170.0. It uses
the bounded stdio exchange verified in [#149](https://github.com/MrSSdev/DevStack/pull/149)
and the existing executor socket filter. The job is disabled for ordinary
branches. The same-repository `codex/100-offline-account-boundary` draft to
`main` opts into this fixture on a GitHub-hosted Ubuntu runner. Core and Tools
do not install or activate it.

The runner checks the release commit, archive integrity and binary SHA-256
before execution. The package fetch is from the official release registry as
CI setup. Codex and both namespace probes run offline. The fixture passes
only when all of the following hold.

- The non-root App Server and worker use different dedicated UIDs and GIDs.
  The App Server starts with a fresh mode-0700 `CODEX_HOME` containing only
  the immutable fixture configuration. Both processes receive exact
  environment allowlists despite synthetic caller values.
- Both sandboxes have their own network namespace and deny IPv4 and IPv6
  socket creation. There are no provider listeners or credentials.
- Stock App Server receives only `initialize`, `initialized` and
  `account/read` with `refreshToken: false`. It returns no account, requires
  authentication, exits cleanly and leaves no `auth.json`.
- After clean exit, the fixture adds a mode-0600 synthetic marker to the same
  private directory. The other UID is denied by filesystem permissions, and
  the sandboxed worker has neither a mount of the directory nor a credential
  environment. The probes only attempt to open the marker.

The next gate is a separately approved owner-only sign-in design and a
disposable acceptance test for narrowly authorized provider traffic and
credential isolation. This preflight authorizes no account changes, provider
access, model request, task dispatch or update to the installed system.
