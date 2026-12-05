# Paperclip controller binding for the disposable pilot

DevStack's internal `authorized_agent_session(journal, *, project_id: str,
agent_id: str) -> DurableSession | None` returns an authorized grant whose
protected permit agrees with the controller journal. Use `session.request()`
for `session_id`, `generation` and `profile`. The caller supplies the local
registration and logical agent from its own approved mapping. It holds the
registry lock across lookup and `dispatch`, with the existing maintenance
lock ordering. At dispatch, supply the exact session, project, generation,
logical agent and profile. Dispatch verifies the protected permit and
registration again and applies the existing worker admission checks. If
authorization changed during earlier work, discard the staged operation.

## Native Codex adapter contract

The model sends one of these typed calls. The initial pilot uses one
disposable fixture, one editable marker and one fixed test.

```ts
type FixtureTool =
  | { name: 'project_read'; args: { path: 'fixture.txt' } }
  | { name: 'project_write'; args: { path: 'fixture.txt'; content: 'after' } }
  | { name: 'project_test'; args: { filter: 'Smoke' } };

type NativeCodexCallContext = {
  companyId: string;
  agentId: string;
  runId: string;
  issueId: string;
  projectId: string;
  callId: string;
};
```

The trusted Paperclip server supplies `NativeCodexCallContext` separately
from tool arguments, after proving the run is active, native, uses Codex and
owns the issue. `callId` comes from the accepted Runner call and stays stable
for delivery of that call. DevStack uses a distinct operator-approved Codex
identity and connection, and keys invocations by run and call. It resolves
the current local grant from the mapping. The adapter must allow rechecking
live ownership before worker release and result delivery. Losing the call
must fence its exact worker. A result requires confirmed DevStack drain.
The sandbox receives only the validated operation, with its existing clean
environment and isolated network, checkout and session credentials.

## What the Paperclip pin exposes

At `1ffe1fecb0d2dab06987d89069fe502842f75d9b`, Paperclip's native tool
authority joins the running native run to the issue's current owner. It
passes the tool to the assigned gateway, which reauthorizes with the named
gateway's heartbeat-run bearer and resolves the stored project and issue.
[Native call and ownership check](https://github.com/paperclipai/paperclip/blob/1ffe1fecb0d2dab06987d89069fe502842f75d9b/server/src/services/native-runtime/paperclip-runner-tool-authority.ts#L783-L789),
[run token creation](https://github.com/paperclipai/paperclip/blob/1ffe1fecb0d2dab06987d89069fe502842f75d9b/server/src/services/heartbeat/run-preparation.ts#L1200-L1230),
[assigned gateway call](https://github.com/paperclipai/paperclip/blob/1ffe1fecb0d2dab06987d89069fe502842f75d9b/server/src/services/native-runtime/assigned-mcp-tools.ts#L447-L456).

The plugin connector receives company, agent, run and project from this
gateway. Its context omits issue, native provider, Runner call ID and
call cancellation. The remote MCP transport can add authenticated issue
metadata with a per-connection managed credential, but does not include the
native provider or Runner call ID. Its generated correlation ID identifies
that outbound request. The connector callback and HTTP metadata therefore
cannot prove all parts of the native contract. The narrow handoff belongs
inside the server's authenticated assigned-tool path, before those fields
are lost. The controller branch has no native endpoint until that handoff
can be exercised with the pinned server.
[Plugin callback context](https://github.com/paperclipai/paperclip/blob/1ffe1fecb0d2dab06987d89069fe502842f75d9b/server/src/services/tool-gateway.ts#L5093-L5156),
[remote metadata](https://github.com/paperclipai/paperclip/blob/1ffe1fecb0d2dab06987d89069fe502842f75d9b/server/src/services/tool-gateway.ts#L4118-L4139).

## Separate Qwen Process contract

Configure a distinct stock Process agent with command `/usr/bin/python3`
and args `["-I", "-S", "/opt/devstack/daemon/paperclip_pc01.py", "qwen"]`.
Use the existing private PC-01 socket and a root-owned `0600`
`/etc/devstack/paperclip-qwen-pilot.json`. Its exact fields are `api_port`,
`api_cert_sha256`, `company_id`, `agent_id`, `projects` and `fixture_port`.
The API fields take the same values as the pinned PC-01 policy. `agent_id`
is the separate Paperclip Qwen agent UUID and `projects` maps Paperclip UUIDs
to the disposable DevStack registration IDs. `fixture_port` selects the
synthetic provider on `127.0.0.1` with the fixed model `fixture-text-model`.
An absent policy disables Qwen. For a verified run with no matching grant,
the broker records one denial in the protected replay ledger before trying
to post the comment. This requires zero workers and inference requests. A
duplicate delivery cannot post again. A later grant needs a fresh run UUID.

Grant the local agent `paperclip-qwen-pilot` read-only or Developer access to
the mapped fixture. Use `--services ''` for Developer. The broker verifies
the active legacy Process run and binds it to the initial session and
generation. The sandbox waits on a private lease until the broker rechecks
the current grant and Paperclip issue owner. The broker releases one fixed
opcode for reading `qwen-fixture-note.txt` or writing the fixture's fixed
edit text under a Developer grant. The provider receives a fixed prompt and
allowed tool definitions. The sandbox receives no provider credential, URL,
task prompt or candidate-supplied command or filename.

The broker rechecks the boot-time deadline after the final permit read and
before sending the opcode. The sandbox checks the same deadline before file
I/O and again immediately before atomic replacement. The deadline governs
when operations can start. A kernel operation already started within the
window can finish after expiry, and a late completion cannot yield a passing
receipt.

Forced termination between scratch creation and replacement can leave one
`.ai-edit-*` file in the authorized checkout. Confirmed Stop covers worker,
cgroup and mount cleanup. A worker that is killed before it can run its
cleanup leaves a pathname in a developer-writable directory. Linux deletion
resolves that name again, so a controller check of the old inode cannot prove
that a subsequent unlink will remove the same file. An unnamed temporary
file can avoid a residue during staging, but replacing the existing marker
still requires publishing a name before the rename. There is no host-side
scratch deletion in the pilot. [Linux unlink](https://man7.org/linux/man-pages/man2/unlink.2.html),
[temporary file publication](https://man7.org/linux/man-pages/man2/open.2.html),
[atomic replacement](https://man7.org/linux/man-pages/man2/rename.2.html).

The task comment starts with `DevStack synthetic Qwen | <outcome> | run <UUID>`.
When a session was reserved, it appends
` | session <ID> | generation <ID> | <profile> | qwen`. A passing comment
then appends ` | project_read` or ` | project_write`. Stop using the existing
`stop-paperclip <session_id> <run_id>` and require `settlement: confirmed`.
Revoke using `grant none <project_id> paperclip-qwen-pilot`. Paperclip's
wrapper status and the controller cleanup receipt are separate observations.

## Acceptance evidence

- Native Codex on disposable installed Ubuntu must read `fixture.txt`, save
  `after`, and pass the fixed test on a Developer grant. Check the actual
  receipt and filesystem. Negative cases cover absent, wrong and stale
  authority, duplicate call IDs, RO edit, out-of-project arguments, revoke
  before delivery, cancellation of a running test, and confirmed worker and
  cgroup drain. Check provider-home and environment canaries from the tool.
- Qwen's separate installed test uses the pinned Process adapter and a
  deterministic loopback provider. Check that a grant change between
  proposal and dispatch prevents execution, that a native identity is
  refused, and that the exact Process run settles after verified cleanup.
- The current [#107 CI run](https://github.com/MrSSdev/DevStack/actions/runs/47560720988)
  reached the stock PC-01 boundary and observed refusals. It ran no
  installed project worker.
