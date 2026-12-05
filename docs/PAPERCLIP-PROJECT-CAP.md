# Paperclip project cap

Each registered checkout in the protected Paperclip mapping has one cap.
`none` is the default. `read-only` and `developer` bound the corresponding
existing grants. A Developer grant above a Read-only cap is refused. The
operator can issue a Read-only grant through the existing controller when
read access is needed. Ordinary executor sessions keep their normal paths.

This change covers the installed model-free Process adapter. The cap is also
the shared boundary for another reviewed managed adapter. That adapter must
add its reserved controller grant identity to `MANAGED_GRANT_AGENTS`, reuse
the protected run marker with `cap_revision`, and recheck the exact cap and
its admitted revision under the registry lock immediately before its own
worker release. The controller's `require_project` check must recognize
that adapter's protected project mapping before permitting a cap increase
for a project mapped solely to it. Every adapter still authenticates its
own Paperclip identity, run and project mapping. Native Codex remains
disabled in production.

## Controller interface

The installed root controller accepts `set-paperclip-project-cap PROJECT
EXPECTED_REVISION PROFILE`. It accepts `none`, `read-only`, or `developer`.
It returns `state`, `project_id`, `cap` with `profile` and `revision`, and
`drain` as `confirmed` or `not_required` on success. An absent cap uses a
32-zero revision. Each actual change generates a fresh opaque revision.
The command uses the existing maintenance and registry locks. It performs
no grant issuance and creates no endpoint.

The #115 read path can call `paperclip_project_cap.read(project_id)` under
the registry lock. The result has `profile`, `revision` and `draining`.
`allows(cap, grant_profile, revision=marker['cap_revision'])` checks the cap
and revision for an exact invocation. The caller still needs the existing
authenticated worker evidence, current adapter mapping, bound
grant and live project session. The caller must recheck the cap and exact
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
above the pending reduced cap. Retrying the same requested change with its
original revision resumes verification. An incomplete or corrupt intent
keeps admission closed until trusted local storage recovery. If the intent
file cannot be created at all, the existing stored cap stays in effect and
the command fails before reporting any change. This requires no inference
about file cleanup, and Paperclip cancellation is separate from verified
DevStack drain.
