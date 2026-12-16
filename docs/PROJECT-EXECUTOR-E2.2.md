# Agent checkout grants (E2.2)

This procedure describes the generic controller for one logical executor
identity and one registered Laravel/SQLite checkout. In the [Paperclip
workflow](PAPERCLIP-ADMIN.md#share-or-change-one-project), `paperclip-pc01`
is a reserved integration identity. Never repeat the commands below for
each Paperclip agent or model. Approve access once in the project card.
The installed root controller is the trusted caller boundary. A model, an
agent label, a session receipt and project instructions have no authority
to issue or change a grant.
For a Developer grant, the
installed CLI also supports an interactive shell or command. See
[Running a Programmer terminal](PROJECT-ISOLATION-AI.md#running-a-programmer-terminal).

## Installed commands

Use the existing registration ID of a ready installer-managed Laravel project
with its standard isolated HTTPS pair running. Choose a fresh 32-character
lowercase hexadecimal request generation. Both the request generation and the
independently observed checkout identity participate in authorization.

```sh
ctl=/opt/devstack/daemon/project_executor_sessions.py
sudo /usr/bin/python3 -I -S "$ctl" grant read-only "$project" "$generation" "$agent"
# Use the session_id from the authorized receipt.
sudo /usr/bin/python3 -I -S "$ctl" start --agent read-only "$project" "$generation" "$agent" "$session"
sudo /usr/bin/python3 -I -S "$ctl" status "$session"
sudo /usr/bin/python3 -I -S "$ctl" stop "$session"
sudo /usr/bin/python3 -I -S "$ctl" grant none "$project" "$agent"
sudo /usr/bin/python3 -I -S "$ctl" retire "$session"
```

* **None** is the default. Setting it drains the grant and any worker for
  that agent/project pair. An unknown session or mismatched tuple is refused.
* **Read-only** reads the checkout through a kernel-enforced RO ID-mapped
  mount and RO Bubblewrap bind. The installed workload reads the Laravel
  manifest and checks the kernel's denial of a file creation.
* **Developer** uses the RW view of the same root. The bounded workload
  reads the manifest and creates one mode-0600 file named
  `.devstack-agent-<generation>`, containing the project ID and generation.
  It uses exclusive creation. The developer owns the physical inode. The
  operator can remove this file as the developer after inspecting it.

Grant issuance alone starts no process. Use a fresh generation to replace a
grant or change its profile or service selection. Developer grants accept
`--services dependencies,browser,private_mail` after the agent ID. Omit the
option for the default policy, or pass an empty string to disable all three.
The binding and boot-local permission carry the selection. Public package
downloads use the existing anonymous relay. Managed Chromium and private
Mailpit are available only when installed, and mail also requires the project
setting. No optional services are available in Read-only. The controller first drains the prior session for
that tuple under the project operations lock. If cleanup or the replacement
fails, fresh dispatch stays closed. Repeating issuance with an already used
generation looks up the receipt under the registry lock before changing any
permission. A matching replay returns its current or terminal receipt. A tuple
conflict refuses the request. Both preserve a later grant in the same scope.
A terminal receipt cannot dispatch. Other generic controller identities and
projects have independent grants. The administrator-only disposable checkout and
detached marker commands keep their original workload and scope.

A Developer terminal command and an AI tool batch each launch a bounded
worker. Once it has completed and the controller verifies resource cleanup,
checkout continuity and the original positive permission, the registered
session returns to `authorized` for the next command. Interrupted or
unconfirmed workers fail closed. Exact-session stop terminates that session.
Revocation targets whichever grant belongs to the specified agent and project.

## Checkout continuity

The root-protected journal records the agent, project ID, request generation,
session ID, profile and verified binding. The binding includes boot ID,
controller incarnation, both hosting service invocations, canonical checkout
path, device/inode, mode, owners, routing and the session UID/GID. Both
hosting receipts must name the same live root. Grant issuance, dispatch and
the systemd launch each resolve the registration. Immediately before
credential drop, the launcher compares a fresh lookup with the directory FD
it actually mapped. Mutable checkout contents can change normally.

Status and the existing periodic reconciler revalidate authorized and live
grants. A lost binding stops that session. The referenced inode stays pinned
between checks. A pathname replacement cannot redirect the mount. Managed
hosting changes drain affected sessions before changing the route or runtime.
Daemon restart drains all outstanding grants, including ones awaiting
dispatch. Generic grants require explicit reauthorization with a fresh
generation and the currently validated registration. For an eligible idle
Paperclip project, [restart checks](PAPERCLIP-PROJECT-CAP.md#restart-checks)
can authorize a new generation automatically. The old session stays
terminal. The fixed worker has a bounded
systemd lifetime and the same private namespaces and syscall restrictions as
the administrator checkout proof.

## Direct checkout and trusted writers

The direct view includes the whole approved checkout, including project-local
credentials, repository metadata, dependencies and SQLite data when present.
Grant it only when the agent may see that entire project. Application code
changed by a developer could later run under the hosting runtime. The fixed
executor workload does not execute project code or forward project output.

The host administrator, developer, other host processes with write access,
and any application writers outside this sandbox must maintain the project
boundary throughout the grant. The metadata walk rejects foreign ownership,
mount crossings, special nodes and regular files with links it cannot account
for inside the checkout. The held FD and private nonrecursive mount protect
the selected root. A pre-launch walk cannot prevent another host writer from
moving a file across that boundary, adding a hard link to an external inode
or leaving an open writable descriptor. Quiesce such writers or withhold the
grant when their behavior is unknown. Windows and UNC writers are part of
this trust decision. An administrator revocation ends executor access and
preserves earlier writes to the real checkout.

## Retirement, recovery and updates

At most eight unfinished leases share the host budget, including pending and
recovery-required sessions. Each fixed worker has a 256 MiB systemd memory limit. A Programmer terminal
has a 3 GiB limit. Its optional browser service has a separate 1 GiB limit. At most four
sessions may be legacy administrator proofs.
The 64-entry working journal rotates confirmed terminal receipts into a
root-private SQLite catalog. Indexed session and generation lookups preserve
both historical status and replay protection. Retirement commits the receipt
before atomically replacing the JSON checkpoint. Opening the controller
verifies the catalog tip. A single prepared row ahead of the checkpoint can
be discarded only when the working journal still holds the exact terminal
receipt. Missing or stale catalogs block operations. Old schema 1 and linked
schema 2 journals remain readable. The first numeric reservation or retirement
converts them under the registry lock. The retained evidence directories sit
outside the bounded working directory. Old linked history is checked in full
during conversion. Conversion prepares the new catalog before publishing the
working checkpoint. Reopening finishes an interrupted publication. A legacy
checkpoint beside an already published catalog requires administrator recovery.

### Revocation during a storage fault

Agent dispatch, the systemd launcher and live reconciliation all require the
matching root-private positive permission in `/run/devstack-agent-permits`.
Only the controller's grant issuance creates it. A controller invocation that claims a
worker can update an existing permission with its verified InvocationID.
Downgrade and no-access first withdraw the permission on the boot filesystem
and drain the exact transient unit. The controller checks the unit's command,
nonce, cgroup, invocation evidence and runtime ownership before stopping it.
Independent scopes keep their own permissions. Restart and managed project
revocation drain all verifiable workers in scope before reporting unknown
resources or refusing the hosting change. Foreign units remain with their owner.

On a journal or registry read failure, the controller uses the same
boot-local receipts to identify the scope it can withdraw. Stop by session ID
matches that exact ID, including when a successor uses the same project and
agent. A managed project operation matches only its project. Periodic daemon
reconciliation and startup recovery cover all projects. Ordinary contention
on the periodic registry lock skips that observation. An exact-generation
replay requires readable durable history. During an outage, a grant request
can withdraw the specified agent/project permission and returns an error.

An absent state directory alongside any boot-local receipt, including a
pending withdrawal, blocks grants, hosting changes and updates. The controller
keeps the receipt until restored durable state confirms the matching terminal
session. The manager verifies each independently identified worker before
draining it. Administrators must restore the original durable history and
identity cursor before resuming issuance.

If persistent storage is read-only or the journal cannot be read, the command
reports failure to confirm the durable transition. The boot-local withdrawal
continues to deny dispatch after storage recovers. Reconciliation completes
cleanup and records the terminal state. A fresh generation and explicit grant
are required. Reboot discards every boot-local permission. A failed durable
stopping checkpoint still triggers a verified drain. If both stores or PID 1
are inaccessible, the controller cannot confirm revocation. Keep the service
offline until a reboot clears live capabilities and the journal can be
reconciled. Treat timeouts and ambiguous units as unconfirmed cleanup.

### Identity capacity

Agent workers use numeric UID/GID pairs in the exclusive interval
1,500,000,000 through 1,501,048,575. An OS login or group entry is unnecessary.
The durable cursor is advanced before allocation and never rolled back or
wrapped. An interrupted allocation may burn a number. The range provides
1,048,576 lifetime grants. Remaining headroom equals `1501048576 - next_id`
in the schema 3 journal. Exhaustion refuses issuance. Active concurrency
remains bounded separately.

Use only a local Ubuntu host on which the administrator reserves this clean
range exclusively for DevStack. Validation covers passwd/group users and
primary groups, ordinary and system account ranges, configured subordinate
allocation bounds and delegated subuid/subgid intervals. Explicit credentials
are checked again at use. Unsupported external account or subid allocators
refuse authorization. First-use provenance still belongs to the administrator. Probing
offline disks and imported ACLs cannot establish that a number was historically
unused. Keep this range reserved when restoring storage or changing host
identity configuration.

Terminal cleanup checks the expected unit, cgroup, runtime directory, visible
mounts and per-thread credentials. A retired number stays unavailable even if
a host file or ACL retains it. Legacy named accounts retain their locked
non-login identities. Grant and update checks batch legacy NSS and local
password-lock checks, verify bounded working allocation files, and use the
dedicated cursor for historical numeric reservations. The update guard takes
one process credential snapshot. Immutable evidence and catalog disk usage
grow with lifetime grants. Preserve a consistent backup of the whole
protected state directory with the host account database. The sealed baseline
rollback and re-upgrade preserve them. Restoring part of state, editing the
catalog, or restoring an older identity cursor independently of host storage
is unsupported.

The installed Ubuntu 26.04 acceptance uses read-only and unreadable journal
fixtures, an unavailable registry lock, a temporarily absent state directory,
a foreign transient service and two registered projects. Its aged-state case
adds 8,192 synthetic terminal numeric receipts and retained evidence directories
to the disposable installation. It runs the installed grant and update check
with one working slot free before and after seeding. It prints elapsed
times, process inventories, NSS
enumerations, shadow queries and indexed database operations. The test asserts
equal operation counts and bounded scans. Real worker and process cleanup,
ACL, mount, rollback and replay checks run separately on the same host.
