# Registered executor source proof (E2.1b.1)

The administrator can verify a single read-only file from a normally
registered, disposable Laravel project. The supported registration has a
ready Laravel installer job with managed SQLite settings, the standard
`public` webroot and active isolated HTTPS. The test selects the
registration by its exact 128-bit ID. A protected test session names the
project, logical agent, profile and one fresh source generation. The test
accepts only the fixed proof payload. Production `agent_access` stays false.

## Registration and preparation

1. Read the protected DevStack registry and server config under the existing
   project operations lock. The JSON reader opens each parent and the file
   by descriptor, rejecting unprotected parents, symlinks, aliased control
   files and duplicate keys. Resolve one current ID using the existing
   registry validation. Check the canonical path and developer UID/GID.
2. Check the generated vhost and its enabled link, the absence of the
   legacy pool and socket, active HTTPS ingress, and the existing PHP/HTTP
   pair's ownership and listener status. Record the runtime identity and
   both systemd invocation IDs. The SQLite check is based on the managed
   installer settings. The launcher does not inspect `.env` to infer a
   manually changed database connection.
3. Open the checkout root, generation directory and marker with
   descriptor-relative, no-follow lookups. Check the mount boundary, file
   type, owner, UID/GID, hardlink count, permissions and extended
   permissions of the selected entries. Check for nested mounts. The
   existing webserver ACL on the checkout root is allowed because that
   directory is never published. A child with the developer's UID/GID and
   no supplementary groups compares just the bounded marker to the one
   exact byte string derived from the generation. Root checks metadata
   and never reads project file contents.
4. Save a protected binding with the request, boot ID, developer and
   executor identities, hosting evidence, path and source fingerprints.
   At ExecStart, confirm the binding and stage those known bytes in a
   new, developer-owned view behind a root-only directory. Mount the
   staged inode by FD with the shared nonrecursive, read-only IDMAP
   primitive, retaining nosuid, nodev and noexec. Before dropping
   credentials and executing Bubblewrap, check the binding again. Close
   the project operations lock on exec. The sandbox receives only the
   detached view and the seccomp FD.

Take the project operations lock before the existing runtime lifecycle
lock. The runtime status check releases the latter immediately. The
operations lock covers the short preparation or launch decision and
releases before the payload. No second lock serializes project writers.
Bubblewrap uses the same namespaces, syscall policy, private HOME and
temporary files, and final FD closing as E2.1a.

## Source policy and races

The developer keeps normal access to the checkout. The controller treats
the files as untrusted, including developer edits concurrent with
verification. Only the generation directory and exact marker are eligible.
A special node, hardlink, symlink, different owner, ACL, capability or
mount on the selected path blocks the proof. The files elsewhere in the
checkout are outside the projection. This includes SQLite data,
`public/storage`, `.agents/skills`, package and vendor links, `.git`,
worktree links, hooks, auth configuration, `.env`, private keys and
tokens. Those entries are left in place and no contents or targets are
read. A Git discovery command inside the view must fail.

The host names are resolved again with the original descriptors still
open. Device, inode and mount ID distinguish names from the actual objects
within the decision. A checkout or marker replacement, an in-place
change, or a different runtime invocation invalidates the binding.
Fingerprints are short-lived evidence for this comparison. They do not
provide durable user identity or authority. Linux boot IDs and systemd
invocation IDs block replay across reboots and runtime restarts. A
recreated registration has a new DevStack ID even if it keeps the
checkout, slug and domain. The controller does not automatically rebind
an old session.

The copy contains the controller's known bytes. A pathname change after
the final check can affect the developer's checkout, while the view
retains the previously verified contents for the entire session. No
host inode from the checkout is mounted in the executor. That also
bounds a race involving an alias created during verification. Changes to
the developer's checkout do not appear in the sandbox, and the sandbox
cannot edit, create or rename files in the view. There is no write-back.
The developer has the same physical ownership and tools as before.
PHP/HTTP continue using their existing mounts and settings.

The hosting check binds the current verified route and runtime
incarnations. It does not attest every file in the running application's
checkout or equate its mounts with a general enrolment policy for agent
source. That would need a reviewed broader source policy. E2.1b.2 still
needs a durable session controller, pre-start rechecks, revocation across
stop/delete/restart, safe identity retirement and recovery. E2.2 owns
authorization of agents and real data. Wider reads, writable checkout,
dependency and instruction exposure, and Playwright require separate
evidence and policy.

## Hosted acceptance

The Bubblewrap backport workflow builds and verifies Bubblewrap 0.13.1
on an Ubuntu 26.04 hosted runner. The normal DevStack API creates both
projects. It uses the official Laravel/Livewire installer for the
isolated project and an empty project for the neighbour. The real
systemd launch checks the executor UID/GID, IDMAP and view flags, Git
absence, the absence of host paths, and the exact view. The developer
atomically replaces the marker while it is mounted. The proof retains
its approved contents and a second systemd launch refuses the stale
binding. Other checks exercise checkout replacement, a real nested
mount, selected links, a FIFO, an unexpected ACL, unknown marker bytes
and the old ID after managed delete/re-create. The existing
Laravel, HTTPS, Mailpit, SQLite, browser and update/rollback regression
checks remain part of the workflow.

## Acceptance on the existing Ubuntu 26.04 WSL2 workstation

Use the reviewed checkout and the existing DevStack installation with
the approved Bubblewrap package, systemd and ext4. Run the existing
`bash tests/project-sandbox-probe.sh` first. Keep other configuration and
project operations quiet during the guard's comparison. The proof
installs no packages and needs no imported data or credentials.

1. Through the normal DevStack UI, create a **new disposable** Laravel
   project named with a unique `executor-accept-` slug. Choose SQLite,
   `public` and HTTPS, and wait for the installer to finish. Leave any
   existing project and optional mail settings alone. Only for this new
   project, the administrator activates isolation with the existing
   command. Save the returned `project_id`. The approval and explicit
   action to create and activate the registration belong to the test
   administrator.

   ```bash
   slug=executor-accept-local
   sudo /usr/bin/python3 -I /opt/devstack/daemon/project_pilot.py activate "$slug"
   ```

2. In the ordinary developer shell, create a fresh, synthetic marker in
   that same new checkout. Start the test from the reviewed DevStack
   **source checkout**, with the exact ID printed in step 1.

   ```bash
   generation="$(/usr/bin/python3 -I -c 'import secrets; print(secrets.token_hex(16))')"
   marker="$HOME/projects/$slug/devstack-executor-proof-$generation"
   (umask 077; mkdir -- "$marker" && printf 'DevStack executor proof %s\n' "$generation" >"$marker/source.txt")
   project_id=REPLACE_WITH_ID_FROM_ACTIVATE
   sudo /usr/bin/python3 -I tests/project-executor-registered-smoke.py --local "$project_id" "$generation"
   ```

3. Require exit code zero and all PASS lines for the read-only executor,
   cleanup, and the before/after workstation guard. That guard compares
   DevStack registrations, runtime sockets and invocations, protected
   configuration, service state and OS accounts during the trial. Verify
   the normal application still responds over trusted HTTPS. Verify a
   Livewire action and the ordinary developer SQLite workflow on the
   preserved project and use its existing mail workflow if enabled.
   Hosted evidence is separate from this WSL2 result.

4. In the original developer shell, remove the exact marker and its
   empty directory. Delete only the disposable registration through the
   normal DevStack UI. Managed delete stops its PHP/HTTP pair and
   preserves source. Confirm its exact units and runtime directories are
   absent. If you also want to remove the disposable source tree,
   confirm that the slug and directory refer to the project created in
   step 1 before removing it as the developer. Retain any existing
   DevStack pilot identity journal according to the runtime lifecycle:
   normal managed delete retains that identity to avoid reusing UID/GID.

   ```bash
   rm -- "$marker/source.txt"
   rmdir -- "$marker"
   systemctl list-units --all "devstack-pilot-$project_id-*.service"
   test ! -e "/run/devstack-pilot-$project_id-php"
   test ! -e "/run/devstack-pilot-$project_id-http"
   ```

On interruption the executor has a bounded lifetime. If cleanup cannot
be verified, preserve the exact reported root-only fixture for review.
