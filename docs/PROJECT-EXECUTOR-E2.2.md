# Agent checkout grants (E2.2)

A host administrator can authorize one logical agent to use one registered
Laravel/SQLite checkout for one session. The installed root controller is the
trusted caller boundary. A model, an agent label, a session receipt and project
instructions have no authority to issue or change a grant. The public daemon
socket has no grant or dispatch operation. The panel, Qwen and general command
execution are outside this interface.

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
grant or change its profile. The controller first drains the prior session for
that tuple under the project operations lock. If cleanup or the replacement
fails, fresh dispatch stays closed. Repeating issuance with an already used
generation returns the original matching receipt or refuses a conflicting
tuple. A terminal receipt cannot dispatch. Other agents and projects have
independent grants. The existing administrator-only disposable checkout and
detached marker commands keep their original workload and scope.

## Checkout continuity

The root-protected journal records the agent, project ID, request generation,
session ID, profile and verified binding. The binding includes boot ID,
controller incarnation, both hosting service invocations, canonical checkout
path, device/inode, mode, owners, routing and the session account. Both
hosting receipts must name the same live root. Grant issuance, dispatch and
the systemd launch each resolve the registration. Immediately before
credential drop, the launcher compares a fresh lookup with the directory FD
it actually mapped. Mutable checkout contents can change normally.

Status and the existing periodic reconciler revalidate authorized and live
grants. A lost binding stops that session. The referenced inode stays pinned
between checks. A pathname replacement cannot redirect the mount. Managed
hosting changes drain affected sessions before changing the route or runtime.
Daemon restart drains all outstanding grants, including ones awaiting
dispatch. Reauthorization requires an explicit grant using a fresh generation
and the currently validated registration. The fixed worker has a bounded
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
recovery-required sessions. Eight fully allocated workers have a combined
systemd MemoryMax budget of 2 GiB (256 MiB per unit). At most four may be legacy administrator proofs.
The 64-entry working journal rotates confirmed terminal receipts into
root-protected, SHA-256-linked retirement records on demand. Explicit
`retire` runs the same checks. A retirement record is written and synced
before the hot journal's checkpoint changes. An interruption before the
checkpoint leaves the previous journal authoritative. Missing or changed
referenced receipts block recovery. Status and generation replay include
retired sessions.

The controller checks the expected unit, cgroup, runtime directory, visible
mounts and per-thread UID/GID/group references. It retains the locked
non-login account, private group and allocation record permanently. New agent
leases use the host's ordinary UID/GID allocation range with home creation,
login logging, mail spool and subordinate range allocation disabled. Legacy
proofs retain their system-account allocation. Every new allocation verifies
earlier recorded identities. First allocation relies on the administrator
maintaining a clean local OS allocation range. A free NSS number alone cannot
establish the history of files restored from another host or permissions left
by a deleted external account. Withhold grants on hosts where that provenance
is unknown. Account drift, a pending allocation, exhausted
OS IDs or ambiguous cleanup require administrator investigation.

Terminal cleanup cannot prove an offline disk, another mount namespace or
an arbitrary host ACL has lost all numeric references. Keeping both numbers
reserved protects old ownership and ACLs across retirement. No account is
deleted or adopted. Disk and account consumption grow with history, and
checking history costs time. Preserve and back up the whole protected state
directory together with the OS account database. The supported baseline
rollback and re-upgrade keep these files intact. An installation predating
these profiles or schema 2 cannot interpret the new journal. Swaps require
idle grants and the existing update interlock.

The installed acceptance in `tests/project-activation-smoke.py` runs in the
Ubuntu 26.04 backport workflow. It uses ordinary project files, locked
accounts, a temporary ACL and a disposable runtime mount to exercise the
grant and retirement paths. The separate session unit tests cover an
interrupted checkpoint and a missing archive.
