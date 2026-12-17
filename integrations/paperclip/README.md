# Native Paperclip Runner readiness

Reconstruct the Paperclip source in a new directory with
`bash integrations/paperclip/prepare-native-source.sh <new-directory>`.
The script checks the upstream commit, overlay SHA-256, and resulting Git tree.
The overlay includes the native SDK task adapter and its projectless readiness
path. It uses the managed Codex subscription already selected by Paperclip.
The one-shot App Server disables the implicit ChatGPT Apps MCP client with
`--disable apps`. MCP startup notifications still fail the check.

The lifecycle check confirms Runner communication, the model configured in the
App Server, and complete resource release for the same operation. The first
authorized project task verifies actual model execution. An incomplete cleanup
keeps the agent in verification. Retry can settle the same stopped operation
without launching another Runner.

For a failed check, the protected settlement record can retain a fixed
`failure.phase` (`start`, `initialize`, `thread_start`, `shutdown`, or
`receipt`) and `failure.appServerShutdown` (`confirmed`, `unconfirmed`, or
`unknown`). The phase is the first observed failure. The optional fixed
`failure.detail` distinguishes shutdown read/drain, rejected frame class,
process wait/reap/exit, and elapsed deadline. It also distinguishes a Runner
signal and the owner's output deadline from an unexplained missing receipt.
The record's state separately tracks owner cleanup. Only the existing valid
success receipt and completed settlement can qualify the agent.

The **Paperclip native Runner readiness** workflow exercises the panel Retry
route against a synthetic App Server and disposable cgroups. It also checks the
existing task authorization path.

For the staged bundle smoke, keep project task admission closed and use the
panel's Retry action through the installed Core, provider, and protected owner.
Check the installed artifacts against the staged bundle digests before running
the check. The same operation must report the configured model and confirmed
release, with no project lease or project worker. Use this readiness check as
the smoke for that bundle after its version change.

## Maintenance startup

Build both the target and the return package with `--canonical-browser
--maintenance-startup`. For the target include `--owner-recovery`. For the
return build use the previous native overlay and pin as shown in
`tests/fixtures/paperclip-pc01/maintenance-startup-ci.sh`. Verify each package
against its own protected manifest, including the entrypoint, worker and Runner.
Stop before switching if either package lacks the hook or its verified manifest.

Keep DevStack admission closed and the operator drain quiescent before stopping
Paperclip. Set `DEVSTACK_PAPERCLIP_START_IDLE=1` in the protected service
environment for every maintenance start, including a return. Each process
establishes a fresh idle drain before listening or dispatching work. Require
health status `ok`, an active drain and zero running work. Idle drain does not
authorize operator qualification. Leave the variable absent for normal starts
only after maintenance has been cleared separately.

## Ordinary task timing

Paperclip controls the native turn timeout (`timeoutSec=0` means no turn
timer). For an ordinary acquisition without an explicit expiry, DevStack does
not add a whole-task deadline: its native executor uses systemd
`RuntimeMaxSec=infinity` and passes `--max-runtime-ms 0` to the pinned
Runner. An explicit lease expiry or a positive SDK runtime/lifetime remains
finite and is checked against the same monotonic bound without resetting it.

Deployed native tasks require the protected systemd owner instance with a main-loop
watchdog and control-group kill, and the executor is bound to that exact owner
invocation. Startup authorization, the initial authenticated PRP handshake,
the relay, authenticated connection lease/renewal, disconnect and cleanup all
retain separate bounds. Owner loss fences access immediately; an unsettled task
or a staged credential after a crash requires protected recovery and does not
become a successful receipt. Stop/revocation, resource limits, and sandbox
isolation are unchanged. The ordinary Developer terminal, synthetic pilots and
projectless readiness keep their existing finite limits.

The optional systemd template is deployed by the documented native integration
installation procedure, not overwritten by an ordinary Core update. Enroll the
matching protected owner template before using the nullable lease contract.
Do not start a task if the protected systemd witness cannot be verified.

## Interrupted owner and credential copyback

A replacement owner can settle a prior allocation only for the exact saved
Core task and lease. The protected pre-dispatch record proves a never-staged
task. For a dispatched task, protected Stop verifies the exact task, lease,
owner termination, access withdrawal and executor cleanup. It can use the
existing `reaped` checkpoint or repeat the pinned lineage check for a saved
Runner PID, start time and state directory. The native overlay keeps the
writer marker and journals until task retirement. The older CLI rejects this
mode. Upgrade the Runner and controller together after draining existing work.

Missing evidence, including a `launching` record with no confirmed writer,
keeps recovery blocked. Stop never resumes the task or reads credentials.

The replacement owner requires the matching confirmed settlement receipt
before offering the private snapshot. Only the normal Paperclip credential
copyback reads that unchanged snapshot. An authenticated Complete authorizes its
deletion, and that authorization is recorded before removing the directory
so a lost response can be retried without re-running the task.

A disappeared process, missing lineage receipt, missing /run state after a
host restart or changed snapshot does not constitute a clean drain or a
credential copyback. Those cases remain blocked for protected recovery.
The settlement records contain identity bindings and hashes, not credential
contents; the original private credential file stays inaccessible to the
project executor.

## After an ordinary Core update

Core restores the already-active optional native listener after restarting
`devstackd`; an inactive or absent listener stays inactive. The native worker
can receive a fresh socket through the existing trusted Core IPC without a
plugin restart. Only the transport is retried. The worker refuses stale
allocations and never resends interrupted operations. Project task admission
and grants are untouched. A protected readiness probe, not the mere presence
of the listener, is the check that the replacement channel works. A bound on
automatic attempts avoids reconnect churn; a later projectless readiness
probe can request the trusted channel again. This does not requalify a new
provider or Runner artifact; the existing credential-bearing qualification
checks stay separate.


## Cold start of the optional socket

An enrolled installation can add the native SDK socket to
`multi-user.target`. The socket waits for `devstackd.service`, so it must
not also use systemd's implicit ordering before `sockets.target`.
The unit retains the initialization and shutdown edges explicitly. This
does not enable the socket, start a Runner, or change its permissions.

For an existing deployment, verify the installed socket unit points to
the matching versioned fragment. If the deployment copied the unit
rather than linking it, refresh that protected copy through the existing
installation procedure. Reload systemd after the fragment changes and
verify the boot graph before relying on cold startup. The Core update's
optional listener restoration does not replace an installed copy.

## Native setup before the first organization

An operator can provision the protected policy using the installed
`native_environment_id`, the existing API port and certificate pin, and
the following fields. This is a fragment of the policy.

```json
{
  "company_id": null,
  "late_write_issue_ids": [],
  "projects": {},
  "project_companies": {},
  "project_revisions": {}
}
```

Only Native accepts this form. Every project must have an explicit
organization UUID and revision under the same Paperclip project ID.
No placeholder UUID or default organization is needed. The owner account
and approved board connection must already be in place.

1. In DevStack open **Rozszerzenia → Paperclip → Organizacje**. Select
   an existing organization or create one with **Dodaj organizację**.
2. Before the first project, optionally [connect the organization](../../docs/PAPERCLIP-ADMIN.md#connect-an-organization-before-the-first-project)
   in the Paperclip tab. For project work, select the organization in DevStack Tools, create or
   choose a Paperclip project and confirm the project access and services.
   The catalogue alone grants no access. DevStack checks the organization
   and project through the board API before recording the mapping.
3. For Codex, [connect a personal or shared subscription](../../docs/PAPERCLIP-ADMIN.md#openai-subscription-for-the-first-agent).
   The onboarding wizard cannot sign in through the Native driver. Keep
   Native for execution and use **Agenci → Dodaj agenta**. The pinned agent
   setup test can fail before hire because it requests a task lease without
   a run. Keep the existing draft. Sign-in alone does not establish readiness.

Under this policy, manual enrollment or a confirmed mapping allows Native
qualification and empty-workspace Chat. Project work requires an exact
mapping and an active project grant. Removing the last mapping requires
confirmed local cleanup. Manual enrollment survives project removal.
Core stores manual choices in the optional sorted `native_companies` UUID
list in the same protected policy. The 4096-byte policy limit still applies.
Before downgrading to a Core that predates this field, remove manual
enrollments through the panel. Older validators reject the extra field.

## Native organization access

Policies with a default organization pair its `company_id` with `native_environment_id`
(the existing Paperclip environment UUID) for a team. The old `agent_id`
enrollment remains restricted to its original pilot. The two forms are mutually
exclusive. Drain and withdraw the old grant before enrollment changes. Reconfirm
the mapping, project profile and services once for the organization. The binding
changes, so the former permit cannot silently transfer to a team.

Paperclip assigns agents and controls their roles, planning mode, conversations,
task dependencies and queue. DevStack verifies the current assignment and lease,
applies the same project grant and checks the actual agent again during recovery.
No role table or per-agent grants are required. For a native completion
review, leave the original worker assigned. Paperclip checks the pending
request, its intended reviewer, the current status version and the run
holding the execution lock at dispatch. A human-only request stays with
the owner.

An active Agent Chat uses an empty read-only workspace. The owner allocates
an isolated numeric identity in the existing executor journal on first use.
No project mapping or project permit is selected, even when several exist.
The executor receives no project files, services or Tools. A fresh lease can
continue the conversation through Paperclip's history. A persisted workspace
must still be empty and belong to that same conversation, agent, provider
and environment. A missing in-memory session after a worker restart requires
a durable cleanup receipt and confirmed termination before resuming with
history. Unknown cleanup remains blocked.

After successful per-turn cleanup, the next Chat message can open a new
provider session. Paperclip supplies the available conversation history.
An informational message means that history was available at startup.
Check the reply in the same thread to verify the result. A continuity
warning still warrants inspection when the prior state or handoff could
not be confirmed.

Paperclip's queue defaults to one active run. To enable two, first drain
Paperclip and close local admission. Install the matching Worker, Core,
systemd socket and instance template, and reload the loopback Nginx route.
Reserve loopback ports 43127 and 43128. Set `second_runner_user` in the
protected native JSON to a dedicated non-login system user with its own
group, no supplemental groups and no project rights. Set
`PAPERCLIP_DEVSTACK_NATIVE_SLOTS=2` in the Paperclip Core service alongside
`PAPERCLIP_DEVSTACK_NATIVE_OWNER=1`. Apply the two settings together.
Check both owner instances and run Test provider before reopening admission.
To return to one slot, drain both owners and remove both new settings together.

Two tasks can run at once on different projects. Another task on the same
checkout waits for cleanup. A projectless conversation runs alone. Each
owner retains its own process group, private state and stop receipt.
Each waiting company receives its own dispatch notification. Issue-based notifications stay within one company. Completion wakes
queued work for other agents even when the delegated issue differs from the
original Chat. There is no separate DevStack queue. A regular task still
needs its exact mapped project. Local emergency Stop drains the current run
and retires the idle Chat identity before confirming that admission is closed.

For this release, rebuild the Paperclip bundle with the matching native and
owner-recovery overlays, canonical browser and maintenance startup. Keep the
preceding server, worker and Runner together for rollback. Drain all sessions
and close local admissions before changing bundles. Restore the matching
protected policy with its previous bundle, leaving grants withdrawn.

### Returning to Core 2c40edc after Chat

The previous owner cannot parse a projectless retirement record. Its systemd
runtime directory survives service restarts. Before switching versions, check
the closed admission fence, idle Paperclip drain, zero running work and no
active owner, executor or outstanding writeback. If the last retirement in
`/run/devstack-paperclip-native/post-drain-retirement.json` is for Chat,
verify phase `retired`, the matching confirmed settlement in the durable
ledger and absence of the private task directory. Stop the return on any
missing proof, unfinished retirement or remaining task. Never remove a
witness to clear a pending operation.

For that case, keep automatic dispatch disabled and schedule an approved
clean restart of the WSL distribution before starting the previous owner.
Stop other workloads cleanly first. Verify a fresh volatile `/run`, absence
of the previous runtime record, the archived session, closed admission and
the previous package manifests. Start the return in idle maintenance mode
and verify health, zero running work and readiness before reopening.
A daemon restart alone preserves the incompatible record.
