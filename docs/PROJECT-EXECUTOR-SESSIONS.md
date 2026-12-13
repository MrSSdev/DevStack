# Registered executor session lifecycle (E2.1b.2)

The installed controller runs one fixed `registered-read-proof` on an
administrator-selected disposable Laravel/SQLite project with active isolated
HTTPS. The project must have been registered through DevStack and its slug
must begin with `executor-accept-`. The administrator supplies `--disposable`
and a fresh, developer-created proof generation. The worker receives the
constant marker bytes described in [E2.1b.1](PROJECT-EXECUTOR-E2.1B.md), with
a fresh backing inode. The logical agent label is for correlation. Agent
access remains disabled and the web/control socket exposes no session API.

## Transactions and ownership

```text
reserved -> starting -> running -> stopping -> finished | failed
    |           |          |            |
    +-----------+----------+------------+--> recovery_required
                                               |
                                               +--> explicit stop / startup recovery
```

The root-only journal `/var/lib/devstack/executor-sessions/journal.json`
uses schema 1, atomic replacement and file/directory fsync. The registration
ID, generation, profile, logical label and server-generated session ID serve
different roles. A generation correlates repeat requests. The same project
and label receive the same existing receipt, and other combinations are
refused. Terminal records keep the correlation and retired numeric identity,
while dropping the source path, fingerprints and systemd invocation. At most
four unfinished sessions and 64 total reservations are allowed on the
disposable profile. An unrecognized schema, malformed record, or orphaned
session directory requires administrator recovery.

Lock order is update guard, project operations lock, then the existing
PHP/HTTP lifecycle lock when validating a pair. The journal itself uses the
project operations lock, shared with the daemon, pilot and updater. A durable
reservation precedes account creation. A checked source binding and launch
intent precede `systemd-run`. The type=exec acknowledgment covers the fixed
Python entry point. The worker takes the operations lock after exec, claims
its one systemd invocation in the journal and rechecks its source. The
close-on-exec flock releases before Bubblewrap runs. The daemon and controller
report `running` only after the fixed sandbox proof emits the expected
readiness with the correct UID/GID and the matching unit is active.

The transient unit uses a random session ID and journal nonce, an exact
ExecStart, the expected system.slice cgroup and RuntimeDirectory, one
InvocationID, and the existing systemd/Bubblewrap boundary. The launcher
checks the root-owned import chain before import using `python3 -I -S` and
rechecks the installation under the applicable lock before using it.
Service output goes to a protected, size-limited file. The administrative
receipt contains identifiers, state and a fixed reason. It carries no output
or source path. On cleanup, the controller verifies unit state, empty
cgroup, absence of the runtime directory and host mounts, and no visible
UID or GID references in processes before removing the proof output.
Ambiguous units or resources are left for administrator recovery.

Each session provisions a locked non-login identity with a private primary
group and no supplemental groups. Its account and allocation record are
retained even after successful cleanup. This is deliberate: absence of a
worker or a mount under `/run` cannot prove absence of all persistent numeric
references. The controller refuses new allocation if an earlier recorded
identity has drifted. An interrupted account allocation with a pending
record remains blocked. There is no automatic account removal, recycling,
journal reset or expiration. At the journal limit, further proofs require a
reviewed retirement procedure that accounts for every numeric reference.
Hosted CI can discard the disposable machine and its allocation records.

## Revocation, recovery and code swaps

Project delete, isolated deactivation, isolated runtime stop/restart and
hosting configuration changes revoke affected sessions under the same lock
before modifying the hosting boundary. Managed Nginx stop/restart revokes
sessions before scheduling the service action. A failed quarantine or
cleanup prevents the conflicting change. A failed hosting transaction may
restore its previous route and PHP/HTTP runtime, with its proof sessions
revoked. Display preferences and instruction operations follow their
existing contracts.

Daemon startup reconciles unfinished proofs separately from PHP/HTTP
recovery. Before repairing a project's vhost, retiring a legacy pool
or changing its runtime, recovery checks the journal and confirms revocation
under the registry lock. A blocked project keeps its hosting and intent.
Other projects with confirmed state can recover independently, and healthy
runtimes and the manager remain available. A corrupt journal or executor
resources with no journal owner block the hosting mutations until an
administrator resolves them. The controller leaves ownership of foreign
units with the administrator.

A WSL reboot, missing
unit, or changed runtime invocation never triggers a replay. A periodic
status check revalidates the hosting, checkout identity and selected proof
metadata. The detached worker keeps its verified bytes. Unrelated entries
in the developer checkout can change during a proof. Fresh administrator
intent, a current registration, and a fresh
generation are required for any new proof. Inspect a failed receipt with
the installed status command. An administrator may retry `stop ID` after
resolving the documented reason in the protected state. A foreign unit stays
outside controller ownership.

Installation copies the controller and its modules to `/opt/devstack/daemon`
as root-owned files. A regular update does not enroll or start any sessions.
The current updater takes an exclusive start guard, checks the journal and
looks for remaining transient units or runtime directories before the swap.
A refusal leaves the installed code and journal in place. The same guard
covers health checking and automatic rollback, while the old PHP/HTTP
runtime can recover through the existing path. Application backups under
`/var/backups/devstack` contain code. Back up protected session state
separately while idle, and keep it consistent with the host account database.

### Automatic Core code backup retention

After the dashboard check commits a forward update, the updater keeps the
executor lock and verifies the new code snapshot against the actual previous
payload and any configuration files saved during this update. The private
`/var/backups/devstack/.automatic-core-v1` journal records one `update-XXXXXXXX`
name and a SHA-256 digest binding the directory and file identities, modes
and contents. The first update with this policy adopts no existing directories.

Before retiring the exact recorded predecessor, the updater durably records
both receipts and their combined checksum. After an interruption the next
forward rotation verifies the retained snapshot again, then accepts confirmed
absence or retries removal of the intact predecessor. A partial or changed
tree keeps both entries pending for operator review. No directory search
or automatic repair is performed.

Keep manual backups separate from the recorded directory. Failed attempts,
unmarked copies, historical unversioned releases and sealed #57 backups
remain outside rotation. A post-commit maintenance warning on stderr leaves
Core active and allows the existing opt-in Windows handoff. Exit zero confirms
deployment only. Inspect the retained paths on a warning. A failed browser
receipt removal or unconfirmed active release still blocks the handoff.
This policy does not provide a general downgrade command or restore user data.

### Return to the reviewed #57 installation

The first successful update from `42d48173b4e4e89359b05f18a587e7d115c087b8`
prints a supported backup ID such as `update-AbCd1234`. The updater checks
the tracked installed files against the pinned version and seals the whole
protected tree, including generated frontend assets. Installations with
different deployed files do not produce a supported #57 backup.

Run the installed command with that ID while the session-aware version is
still installed. Finish or resolve all outstanding sessions first.

```bash
sudo /usr/bin/bash /opt/devstack/scripts/apply-update.sh --rollback-baseline update-AbCd1234
```

The updater holds the exclusive start guard through idle checks, verification
of the backup and its staged copy, replacement of the entire code tree and
the live health checks. A failure during deployment restores the previous
tree under the same guard. Active, uncertain or untracked executor resources
cause a refusal. The registry, certificates, project files and
`/var/lib/devstack/executor-sessions` stay in place with their existing owners.
Keep the UID/GID reservations and the backup seal.

To re-upgrade, use `bash scripts/update.sh` from the reviewed checkout. The
new updater recognizes the installed #57 code and uses the protected staged
checker to validate the existing journal, retired accounts and executor
inventory before swapping. Terminal sessions keep their original receipts.
A missing or incompatible backup, failed health check, or inconsistent
session state requires review before any further code swap.

### Python caches in older installations

The daemon and pilot used to disable writes after Python had entered the
script. Their local imports could still read existing cache. A caller that
loaded an installed module through an import or a dynamic loader could also
write its cache before the module had a chance to disable writes. The
framework runner imports `common`, the registry and its adapter. Its normal
developer UID has no write access to the installed tree. The metadata, CA,
instruction and preflight workers only import the standard library. The
Linux widget bridge normally runs with a read-only systemd view of `/opt`.
The observed files identify the cached modules. They do not identify which
past command wrote them. Checkout tests and `py_compile` operate in the
developer checkout, separate from `/opt/devstack`.

The installed import entry points disable writes and use `/dev/null` as
the cache prefix, so Python resolves a cache to a path it cannot use.
Dynamic imports have the same protection. The updater sets both options
explicitly when invoking an older installed controller. `-B` by itself
allows cache reads, and isolated mode `-I` ignores `PYTHON*` environment
variables. The Linux widget bridge compiles the checked source directly.
The systemd helper starts Python with `-B -X pycache_prefix=/dev/null`,
including when it starts the original daemon after an aborted update.
Developer tool settings keep their usual behavior.

The updater recognizes legacy cache only beside the exact deployed #57
or #58 code. The permitted cache directories are `daemon/__pycache__`,
`framework-installers/__pycache__` and
`framework-installers/laravel/__pycache__`. Each child must be an allowlisted
module's regular CPython cache for the updater's Python version. The
corresponding deployed source must be present in the pinned code digest.
Both roots and files require root ownership, safe modes and ordinary
filesystem entries. Links, mount aliases, unfamiliar entries, damaged
headers, modified code or a changed inventory cause a refusal. Cache
headers are used to recognize the file format. Cache bodies are never
loaded as code during deployment.

With the exclusive start guard and registry lock, the updater captures a
source-only backup and checks the live inventory again. It checks the same
inventory just before the swap, after stopping the helper. It leaves the
live tree untouched until the normal swap. Before it stops the helper, the
updater migrates the recognized systemd unit and verifies the effective
start command. If the swap is refused after the stop, it restarts the
helper from source in the original tree. If deployment fails after the
swap, it restores the validated source-only predecessor. The cache-free
unit stays in effect in both cases. The previous unit is stored in the
protected backup. New and existing seals cover every entry in the backup
tree, including previously sealed empty directories. A supported #57
rollback may produce legacy caches again, which go through the same checks
during re-upgrade.

### Local verification of the cache fix

After review and merge, use the normal update procedure on the existing
Ubuntu 26.04 WSL2. If the updater refuses an unfamiliar cache or backup,
keep the live tree and existing backups in place. Save the diagnostic and
inspect the reported path's metadata before retrying. On the updated
installation, check the installed tree and verify the existing #57 seal
using its actual backup ID.

```bash
verifier=/opt/devstack/scripts/devstack-baseline.py
sudo /usr/bin/python3 -I -S "$verifier" check-clean /opt/devstack
sudo /usr/bin/python3 -I -S "$verifier" verify update-AbCd1234
```

Repeat the cleanliness check after the official Laravel installer, metadata
display, helper restart and the existing Laravel/Livewire/Flux/Vite/SQLite/
HTTPS/Mail regression. Use the certificate already trusted on this
workstation. The rollback and re-upgrade test runs on a disposable CI runner.

## Local acceptance on the existing Ubuntu 26.04 WSL2

Use a reviewed, merged commit and the normal update procedure. Apply no APT,
WSL, Windows, global ACL, or model configuration changes. Before updating,
verify an idle controller and retain the normal rollback backup. Do not
restart WSL for this proof. A maintainer can perform a separate reboot
equivalence check after saving work, then use the same status commands.

1. Follow the [E2.1b.1 workstation procedure](PROJECT-EXECUTOR-E2.1B.md#acceptance-on-the-existing-ubuntu-2604-wsl2-workstation)
   to confirm the reviewed Bubblewrap package and run its read-only probe.
   Record the existing registration and isolated HTTPS baseline. Through
   the existing panel, create two new Laravel/SQLite HTTPS projects with
   unused `executor-accept-` slugs and activate isolated HTTPS for both.
   Record their protected project IDs using the same procedure.
2. As the normal configured developer, create all three fresh markers
   before starting any session. Use two distinct generations in project A
   and one in B. Set the project variables to the new fixture directories
   and project IDs. The root proof compares only the constant bytes.

   ```bash
   prepare_marker() (
     umask 077
     dir="$1/devstack-executor-proof-$2"
     mkdir -m 0700 -- "$dir" &&
       printf 'DevStack executor proof %s\n' "$2" > "$dir/source.txt"
   )
   A_GEN_1="$(openssl rand -hex 16)"
   A_GEN_2="$(openssl rand -hex 16)"
   B_GEN="$(openssl rand -hex 16)"
   prepare_marker "$A_PATH" "$A_GEN_1" &&
     prepare_marker "$A_PATH" "$A_GEN_2" &&
     prepare_marker "$B_PATH" "$B_GEN"
   ```

3. Run from the reviewed checkout.

   ```bash
   sudo /usr/bin/python3 -I tests/project-executor-sessions-smoke.py --local \
     "$A_ID" "$A_GEN_1" "$A_GEN_2" "$B_ID" "$B_GEN"
   ```

   The guard compares existing registrations, control metadata, service
   invocations, runtime sockets and accounts. It checks three simultaneous
   proofs, stops one and verifies that the other two remain active. Cleanup
   leaves exactly the verified root-protected identity tombstones from
   this run. For an interrupted test, use the script's stop handling first.
   With a known session ID, use the installed controller directly.

   ```bash
   controller=/opt/devstack/daemon/project_executor_sessions.py
   sudo /usr/bin/python3 -I -S "$controller" status "$SESSION_ID"
   sudo /usr/bin/python3 -I -S "$controller" stop "$SESSION_ID"
   ```

4. After cleanup passes, remove just the three markers as their developer
   with `rm -- "$marker/source.txt"` and `rmdir -- "$marker"` for each exact
   marker directory. Deactivate and delete the two fixture registrations
   using normal DevStack operations and retain their files if cleanup is
   unconfirmed. Compare the original registrations, services and sockets.
   Run the maintainer's normal Playwright Laravel/Livewire/Flux/Vite/SQLite/
   HTTPS/Mail regression on the existing integration project with its
   original certificate. Allow any status, isolation, or regression failure
   to block advancement. Use the guarded rollback if installed-code health
   fails after a swap. Preserve journal, retired accounts and project data.
   The predecessor rollback acceptance runs on a disposable CI runner.

For hosted verification, the Bubblewrap backport workflow runs the existing
synthetic E2.1a RO/RW acceptance and #55 tests, and adds a separate real
registration lifecycle test during the installed DevStack activation suite.

## Internal E2.2 contract

The installed [E2.2 controller](PROJECT-EXECUTOR-E2.2.md) implements the
one-session grant, retirement and update contract for registered checkouts.
The original design requirements follow.

A future broker must resolve the current project ID and generation with the
protected registry, check its own authorization for the logical agent,
profile and each operation, and issue only a fresh allowed session under
the existing transaction order. A receipt correlates operations. Authorization is checked independently. Pending, stale, terminal and recovery-required
receipts cannot launch or unlock data. Revocation must drain verified
workers and wait for confirmed cleanup before delegating any new access.
E2.1b.2 establishes that lifecycle for the synthetic marker. Practical
agent work still requires a separately reviewed source boundary covering
allowed files, secrets, symlinks and hardlinks, Git and dependencies, edits
from the developer, and any controlled publication of writes. Linux
namespace evidence applies to the Linux worker. Windows/UNC processes
require their own boundary.
