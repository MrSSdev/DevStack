# Paperclip project cap

Each mapped registration has one saved maximum. The default is `none`.
Use the [project card](PAPERCLIP-ADMIN.md#share-or-change-one-project)
to approve `read-only` or `developer` and the complete service selection.
Only Developer can include public dependencies, browser tests, private mail
or the project's isolated MariaDB socket. One confirmation requests the
binding, saved limit and permit. A saved limit alone never authorizes work.

[Native Codex](../integrations/paperclip/README.md#native-organization-access)
and [Qwen Process](LOCAL-AI.md#paperclip-process-adapter) share the same
project permit. The [binding](../daemon/paperclip_project_cap.py) includes
the protected TLS endpoint, organization, enrolled environment, both
project IDs and a mapping revision. Replacing the pair invalidates the old
limit and permit. The replacement starts at `none` and requires fresh
approval. An unrelated pair keeps its revision.

The single remote `agent_id` belongs to the [legacy pilot](PAPERCLIP-PC01.md).
The reserved controller identity `paperclip-pc01` identifies the integration.
It does not select a team member or a model. Each execution still requires
an authenticated Paperclip assignment and checks of `cap_revision` and
`paperclip_binding` at release. The generic executor refuses reserved IDs.

## Restart checks

The [restart decision](PAPERCLIP-ADMIN.md#after-a-wsl-restart) applies to
the shared project permit. Projectless Chat, generic executor grants and
the fixed pilot are outside this path.

1. A successful project activation records a protected receipt tied to the
   journal entry, exact cap and checkout identity. Explicit confirmation
   of an identical idle grant can record the receipt without replacing the
   permit. A missing or invalid receipt cannot authorize restoration.
2. At Core startup an idle grant requires matching evidence and no
   remaining worker. For a starting or running Native or Qwen session,
   Core compares the original authorization, marker, binding and cap revision.
   It records the run ID and expected terminal record in the same protected
   receipt before Stop. This pending state cannot issue a permit. A same-boot restart
   requires its original positive permission. A cold boot requires the old
   permission to be absent. The old generation remains terminal with
   `controller-restarted`. For an interrupted run the exact ledger entry must
   confirm `stopped` for that run, session and generation, with the invocation
   marker cleared. An uncertain owner or incomplete drain blocks restoration.
3. Core checks that the enrolled operator can still see the exact
   organization and project through the Paperclip catalogue. It never
   creates a project or changes a mapping here. The controller rechecks
   local admission, the current binding and cap revision, the registered
   checkout, hosting and all selected services. Temporary unavailability
   can defer one project's check without extending another project's scope.
   Core scans for missed receipts again at intervals of at least 15 seconds
   after reconciliation. It preserves delayed checks and skips an explicitly
   rejected digest for the life of the daemon. A missing policy file during
   startup never authorizes issuance and does not by itself withdraw consent.
4. The controller verifies the settled receipt again under its normal
   activation locks. An outstanding permit, an unfinished session or
   uncertain cleanup blocks replacement. A successful check creates one
   fresh, idle generation. Repeating the check with the old receipt cannot
   replace it or duplicate it.

Normal edits to files inside the checkout are allowed. A matching slug
or path alone is insufficient. Core compares the directory's filesystem
identity, inode, birth time, permissions and owners together with the
registered path, runtime identities, route and database ownership. The
receipt carries no authority to transfer access to another registration.
Revocation, remapping or a different cap revision invalidates the old
decision even if the same display names and profile later return.

### Hosting recovery

The same checks protect an idle permit when the registered PHP or HTTP
listener probe exceeds its `systemd-run` deadline. The controller withdraws
the permit immediately. Only an authorized generation without a run marker
or remaining worker can produce a settled `readiness-lost` receipt for this
timeout. Its digest covers the old terminal record and the original
decision. A generic timeout, an identity mismatch, a stale `active`
receipt or an interrupted probe during execution cannot use this path.

For a running site with a verified new MariaDB invocation on the same
boot, Core uses project-scoped restart reconciliation before rebinding
PHP. If an interrupted run is still settling, the normal reconciliation
loop can finish its drain before the first hosting restart attempt.
Issuance of a permit with MariaDB selected also requires the live PHP
socket to match the verified server socket. A socket change alone in
the same MariaDB invocation does not qualify as a service restart.
The [controller tests](../tests/test_paperclip_restart.py) cover the
timeout, delayed Native cleanup, changed checkout and revocation.

## Controller interface

The installed root controller accepts `set-paperclip-project-cap PROJECT
EXPECTED_REVISION PROFILE` with an optional `--services` selection for
Developer. Profiles are `none`, `read-only` and `developer`.
It returns `state`, `project_id`, `cap` with `profile` and `revision`, and
`drain` as `confirmed` or `not_required` on success. Revisions are opaque,
including for an absent cap. Read the revision for the current binding before
changing it. Each actual change generates a fresh revision.
The command uses the existing maintenance and registry locks. It performs
no grant issuance and creates no endpoint.

The [controller read path](https://github.com/MrSSdev/DevStack/pull/143)
(successor to [#115](https://github.com/MrSSdev/DevStack/pull/115))
calls `paperclip_project_cap.read(project_id)` under
the registry lock. The result has `profile`, `revision`, `binding` and
`draining`, with `services` when selected. The project card reads the
saved profile and services separately from the grant status through
`GET /api/paperclip/admin/projects`. The protected binding stays in Core.
Use `allows(cap, grant_profile, revision=marker['cap_revision'],
binding=marker['paperclip_binding'])` for the exact invocation and require
that the protected grant's binding matches the marker. The caller still
needs authenticated worker evidence, the current adapter mapping, the bound
grant, and the live project session. Recheck the cap and exact
live evidence before publishing a confirmed effective profile. A saved
cap alone supplies only the configured maximum. While `draining` is true,
the project remains closed to new dispatch and worker release, and the panel
should report `recovery_required`, with only an exact retry of the pending
change available. A malformed record gives no confirmed profile or writable
capability.

## Interruption and drain

The controller durably records the exact intent before withdrawing grants or
draining workers. It revokes eligible managed grants above the reduced cap
on that project through the existing cleanup and receipt paths. It confirms
the cap change only after they are withdrawn and verified drained. A held
request cannot release under its old revision, even if the profile later
returns to its old value. Already released operations are subject to worker
drain and their existing deadline. An operation already inside the kernel
can finish before termination.

The pending intent fences admission if the controller is interrupted or a
cap write or cleanup fails. Periodic reconciliation stops marked workers
above the pending reduced cap or bound to a missing or replaced mapping.
Retrying the same requested change with its original revision resumes
verification. If the protected mapping disappears during a pending reduction,
the current read revision can authorize an explicit narrowing to `none`.
An incomplete or corrupt intent keeps admission closed until trusted local
storage recovery. If the intent cannot be created, the command fails before
making any change.

The controller synchronizes the committed cap record before removing the
pending fence. If only synchronization of fence removal fails, the cap
decision is already durable and the command confirms it. If a filesystem
restart restores the pending fence, the exact same request can confirm the
matching decision and clear the fence again. Paperclip cancellation is
separate from verified DevStack drain.
