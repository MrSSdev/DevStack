# Native Codex and PC-01 admission

This draft exercises an unmodified Paperclip native Runner (`1ffe1fecb0d2dab06987d89069fe502842f75d9b`, Codex CLI `0.170.0`) against the request boundary in DevStack `81437901a0485bd0415718531f52ce6efad03f6a`. It starts a single turn in an initially empty directory against a deterministic loopback Responses endpoint. The fixture supplies three dynamic tool definitions and attempts a read, an edit, a test and an out-of-project read. It requires a refusal for every call and checks the disposable checkout file for changes. The endpoint must receive no Authorization header, private path or inert private-home bytes. The CI wrapper hides pre-existing service sockets, clears supplementary groups and starts a loopback-only namespace. The job verifies the live Runner executable against the build digest.

The dynamic tool handler calls the pinned Python `serve` function over a real anonymous Unix socket pair, using a fixture policy and a deliberately invalid authentication-shaped string. The fixture reuses the same synthetic run ID at both ends and gives the admission process an environment containing only `LANG`. The test asserts that the service's request parser would refuse native identity and that a typed project operation is rejected as an extra field. A test double supplies the Paperclip API rows for separate adapter/run checks. The outside-path check calls the existing `ai_project_tools.validate` function directly. The job checks Runner retirement within 15 seconds after the turn finishes. The fixture exercises the boundary before dispatch. It has no installed DevStack unit, registered sandbox worker or real credential. The separate filesystem canary in #104 covers Codex sandbox denials. No successful project action, project-tool credential isolation or installed-worker cancellation can be inferred from this job.

## Controller seam for installed acceptance

- Add one server-owned native assigned-tool ingress parallel to the PC-01 Process probe. Verify the exact company, agent, issue, active native run and mapped project against a trusted Paperclip authority. Bind the request to the current DevStack grant and generation on the server. Keep the existing legacy admission and settlement protocol for Process probes.
- Dispatch only `project_read`, `project_write` and `project_test` for the pilot. Reuse `ai_project_tools` and the mapped checkout under the project executor's `read` or `write-cli` sandbox, with its fresh network namespace and clean environment. Add a bounded typed request channel beside the existing private lease, with the input separated from liveness and cancellation. Forward only the allowed tool name and args. Exclude provider credentials, bearer tokens, host paths, service grants and generic command strings from the sandbox channel.
- Retain the common writer exclusion, grant revalidation, checkout and mapping checks, bounded stop and confirmed cgroup teardown. Use exact run and invocation identity for cancellation. The run-scoped protocol needs call IDs so a later call in the same run can coexist with duplicate rejection and single-writer admission.
- On installed CI, require successful read, edit and test under the disposable developer grant. Verify read-only edit denial, path/sibling/home denial, absence of a synthetic provider-home and environment canary from project tools, cancellation of a blocked test child, and confirmed cgroup drain. Repeat stale authority and revoke-before-delivery tests before considering any owner-operated Subscription login.

## Native authority check

The authority variant adds the stock Paperclip PRP WebSocket route, an ephemeral Postgres instance and the stock `PaperclipRunnerToolAuthority`. It uses a recording gateway with no route to the checkout. The fake provider sees only fixture tool definitions and sanitized receipts. The proof checks three distinct boundaries.

- A WebSocket connection to the correct run URL can upgrade before authentication. The PRP control plane requires a credential challenge and a current lease before accepting events. An unauthenticated event is disconnected before tool dispatch.
- The Rust Runner binds tool calls to the active provider thread and turn and validates the advertised operation schema. An additional model-supplied `projectId` or `runId` is rejected before it reaches the server callback. The Paperclip authority reads the trusted company, agent, native run and active issue, checks current issue ownership, and can read the live issue project from that same server context. A stale Paperclip run is refused before the assigned gateway.
- The stock assigned MCP call forwards `gatewayPublicId`, `sessionToken`, `tool` and `parameters`. The recording gateway checks that projection separately from a real named gateway, which reconstructs the run, issue and project from its server-held heartbeat-run bearer and stored state. When the issue moves within its company, the real gateway rejects the mismatch with the project recorded in the run snapshot. A caller holding the correct bearer can authenticate to the named gateway directly. The gateway protocol does not attest that a request came from the live Runner callback.

The stock plugin connector receives company, agent, run and project from the gateway. Its callback omits issue, native provider, admitted Runner call ID and exact-call cancellation. The proposed upstream extension in [#109's contract](https://github.com/MrSSdev/DevStack/blob/5ae95f1dc1f7bcb905fa897dbf6872fc8dbfd709/docs/PAPERCLIP-ASSIGNED-PILOT.md) preserves these fields in a private controller channel, with lease loss and cancellation fenced to the same call. DevStack resolves the local project, grant, generation and capabilities from its own records and checks them again before delivery. The model supplies only the operation and typed arguments. The fixture checks stock authority and leaves production dispatch to separate review.

## Temporary callback experiment

The separate callback step copies the pinned source into a disposable checkout. Two small overlay insertions carry the admitted PRP semantic call in host-local async context and intercept only the dedicated synthetic connector after the stock gateway and connection-grant checks. The tool is installed for one fixture agent and permits the fixed marker write. The step records the overlay digest and verifies the stock checkout still has clean tracked files. The provider sees an empty workspace, the fixed tool schema and its result. Controller and gateway authentication material stay outside that workspace and the worker environment.

This experiment gives the callback a disposable process broker and a fixed marker worker. It fences a held worker by closing its private lease, checks that the exact child has exited, and then allows the real Runner stop acknowledgement. A second scenario severs the authenticated PRP connection and closes the lease without waiting for a Runner acknowledgement. Fresh broker processes demonstrate a durable completed receipt and an ambiguous write that is fenced after restart. The PRP disconnection scenario tests connection loss, rather than waiting for the stock lease expiry timer. The broker does not stand in for an installed DevStack project worker, protected grant, or cgroup cleanup. Production native project dispatch remains disabled.

## Installed read-only, revoke and lifecycle follow-up

The follow-up starts at exact #114 `11992063b193e809a7c19e610edd9a0516acae9b`. It exercises the existing read-only tool worker with a real read and an attempted edit. Its revocation scenario records the populated cgroup for an attached write worker, invokes the installed `grant none` command before delivery, and checks that the original grant, output and cgroup are gone and that the marker remains unchanged. Its lifecycle scenario uses Paperclip's real `turn/interrupt` entry with a test-only exact-run/turn fence to drain the already-running cgroup before the Runner acknowledges Stop.

The lifecycle test installs one generated PHPUnit test in the disposable checkout, uses the existing `project_test` operation with a fixed filter, and checks the output marker written by that test. #114's original smoke test was a fixed marker assertion. A fresh isolated root broker process can reconstruct the terminal receipt from the private ledger in this follow-up. Paperclip controller restart, ambiguous installed writes and automatic production cancellation remain outside this fixture.

## Installed DevStack fixture draft

The separate `codex/100-native-installed-worker` job installs DevStack at
`5ae95f1dc1f7bcb905fa897dbf6872fc8dbfd709` and runs the temporary callback
against one registered Laravel fixture on GitHub-hosted Ubuntu 26.04. It uses
the existing systemd executor and protected Developer grant with empty
services. The prepared work is a fixed marker read, fixed edit, fixed test,
and a held synthetic test. The deterministic loopback provider sees only
tool schemas and coarse results.

The root test broker starts the isolated callback fixture with one inherited
socket. It has no listening address or installed configuration. A broker
supplied binding sets the company, agent, project, issue and run. The patched
callback uses the native turn and call IDs after the existing Paperclip
authority and assignment checks. Before worker release, it rechecks the
active Runner connection and issue, and the broker rechecks the exact
protected session, grant generation, worker UID and systemd invocation.

Stop or disconnect fences the active call through the test socket. The
broker closes the worker channel and requires the matching installed
cgroup and output record to be gone before acknowledging cancellation.
The test compares the real checkout marker after the calls and repeats the
write delivery to check that the durable receipt prevents a second worker.
Only the disposable fixture uses this broker.
