# Direct registered checkout access (E2.1c)

The installed Linux session controller can give its fixed test worker a direct
view of one disposable Laravel/SQLite checkout at `/workspace`. In RO mode
the kernel rejects modifications. In RW mode the developer sees the worker's
file creation, edits and deletions on the original inodes. The ID map gives the
session its own UID/GID inside the executor and keeps physical file ownership
with the developer. Both the source mount and its Bubblewrap bind use the
selected access mode. Both modes retain `nosuid,nodev,noexec`.

## Administrative entry point

Use a disposable registered project whose slug starts with `executor-accept-`,
with its installer job complete and its isolated HTTPS pair running. The
installed controller accepts a project ID, a unique generation, a logical
agent label and one of two modes. The label only correlates test receipts.

```sh
sudo /usr/bin/python3 -I -S /opt/devstack/daemon/project_executor_sessions.py \
    start --disposable-checkout ro "$project_id" "$generation" checkout-fixture
sudo /usr/bin/python3 -I -S /opt/devstack/daemon/project_executor_sessions.py status "$session_id"
sudo /usr/bin/python3 -I -S /opt/devstack/daemon/project_executor_sessions.py stop "$session_id"
```

`rw` selects the write profile. The hosted acceptance harness prepares the
disposable fixture files before either start. The worker reads the real
`composer.json` and its own project's ID fixture. It runs a fixed set of file
operations on generation-specific names and returns only readiness and a
completion marker. The controller accepts no caller-supplied path, shell
command, environment or code. The separate [E2.2 grant entry point](PROJECT-EXECUTOR-E2.2.md) uses
its own authorization and workload. Public RPC, Tools, browser and network access have no new entry points.
The existing `start --disposable` command retains its detached marker proof.

## Root identity and access boundaries

1. During PHP and HTTP service setup, the pilot records the source device and
   inode from the FD it actually mapped, the registration ID and that service's
   systemd invocation ID. Each receipt lives in its root-protected runtime
   configuration directory. A runtime started on older code must be restarted
   for a checkout test to obtain current receipts.
2. The controller resolves the unique registration under the operations lock.
   It checks the installed routing configuration, active isolated PHP/HTTP
   pair, developer and session identities. It opens each component of the
   canonical home path without following links and checks the mount boundary.
   Both hosting receipts must match the selected root and current invocations.
   A missing receipt, replacement checkout or inconsistent registration
   blocks even a fresh session.
3. At launch the metadata scan allows up to 65,536 entries including the
   root and up to 64 levels of traversal. It rejects foreign owners, special
   nodes, excessive trees and mount crossings. A regular file with multiple names
   is accepted only when the scan accounts for its entire link count inside
   the selected checkout. This permits package-manager links within the tree.
   Framework symlinks remain entries in the checkout. The scan never follows
   them. The nonrecursive ID-mapped view is made from the held directory FD.
   A second canonical lookup must match while those descriptors are still open.
   After setup the worker receives the mapped workspace and the executor's
   existing private namespaces, temporary home, output and system tools.
4. Only root identity, ownership and mode enter the checkout fingerprint.
   Normal child creation and edits can change timestamps and directory link
   counts while a session is running. Revalidation compares the current
   registration and both hosting invocations with the reserved binding.
   A renamed checkout cannot redirect an existing mount. Status reconciliation
   stops a session on drift. Managed hosting changes revoke it under the
   operations lock before changing the registered boundary.

The view includes project-local data such as `.env`, dependencies and any
repository metadata present. This test is for disposable projects without
credentials, with a trusted developer and host administrator. External host
writers must not introduce aliases to outside inodes, special entries or new
mounts during the test. A launch-time metadata check cannot serialize those
writers. The fixed worker never imports project modules, executes project
hooks or reads host credentials. General agent command execution needs its
own access policy and review.

## Verification and lifecycle

The Ubuntu 26.04/systemd backport workflow runs the installed acceptance in
`tests/project-activation-smoke.py`. It creates two actual Laravel projects
through the normal DevStack installer. It checks the manifest, access mode,
host and adjacent precreated files, developer-visible changes and ownership,
live update refusal, independent stop, natural completion, mount cleanup and
root replacement. It checks both projects' HTTPS health, registry, vhost,
certificate, ACLs and Laravel configuration before and after. The existing
installed update/rollback check then compares the terminal session journal.

Both profiles share the installed session journal, account retirement, limits,
restart reconciliation and updater interlock. Generation replay includes the
profile, so an RO receipt cannot be reused as RW. Older marker-proof records
remain readable. A reader which does not recognize a new profile refuses the
journal. Keep the protected journal and retained identities together when
following the supported rollback and re-upgrade procedure.

Hosted runs provide Linux evidence. Physical ASUS/WSL2 acceptance is tracked
separately in [issue #61](https://github.com/MrSSdev/DevStack/issues/61).
