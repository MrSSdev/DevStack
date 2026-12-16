# Model-free Paperclip pilot

**Historical fixture only.** The single remote agent and manual UUIDs below
belong to the isolated PC-01 experiments, including the fixed browser,
mail and subscription pilots. For enrolled teams use [project sharing](PAPERCLIP-ADMIN.md#share-or-change-one-project).
For the deployed Qwen Process path see [Qwen](LOCAL-AI.md). It reuses the
controller without reactivating this pilot.

Run PC-01 on an isolated synthetic Ubuntu 26.04 installation with Paperclip
v2026.1202.0 at commit `1ffe1fecb0d2dab06987d89069fe502842f75d9b`. Use two
disposable installer-managed Laravel registrations named
`executor-accept-paperclip-a` and `executor-accept-paperclip-b`, with their
matching marker files from `tests/fixtures/paperclip-pc01`. Keep both checkouts
inaccessible to the dedicated unprivileged Paperclip OS account
`devstack-paperclip`. Give the account its own primary group of the same
name, with no developer, panel or sudo access. Use a service-owned working
directory outside both checkouts.

## Operator configuration

Configure the dedicated Paperclip agent in the trusted local instance through
the Paperclip operator API. Set `adapterType` to `process` and `runner` to
`legacy`, using this `adapterConfig`.

```json
{
  "command": "/usr/bin/python3",
  "args": ["-I", "-S", "/opt/devstack/daemon/paperclip_pc01.py"],
  "cwd": "/var/lib/devstack-paperclip",
  "timeoutSec": 65,
  "graceSec": 3
}
```

Use the authenticated deployment mode, local legacy Process execution and
the instance's standard signed run token. Set
`PAPERCLIP_AGENT_JWT_DISABLE_LEGACY_FALLBACK=true`. Keep the signing key inside
the trusted Paperclip instance. Use the hosted synthetic issues with their
explicit project IDs and this agent as assignee. Disable optional Paperclip
workspace provisioning, external tools and remote execution for the pilot.

Run a dedicated HTTPS proxy bound to `127.0.0.1` in front of the pinned
instance. Its direct upstream must be the actual trusted Paperclip API. Keep
the proxy and its private TLS key under operator control, and forward
Authorization and X-Paperclip-Run-Id without rewriting. Configure the
SHA-256 digest of the proxy leaf certificate in DER form. The broker matches
the exact pin and checks `/api/health` for the expected commit and
authenticated/private deployment before sending a credential. It takes the
origin from local operator configuration.

Place the following configuration at `/etc/devstack/paperclip-pc01.json`
with owner `root:root` and mode `0600`. Substitute the real synthetic instance
IDs, port, pin, and both DevStack registration IDs. The values below show
the required format.

```json
{
  "api_port": 3443,
  "api_cert_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "company_id": "40000000-0000-4000-8000-000000000001",
  "agent_id": "40000000-0000-4000-8000-000000000002",
  "projects": {
    "40000000-0000-4000-8000-00000000000a": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "40000000-0000-4000-8000-00000000000b": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  },
  "late_write_issue_ids": []
}
```

Install the exact QA `probe.py` from fixture commit
`6e5ae713e6944066a82a753bcc9603614e75d74f` to
`/etc/devstack/paperclip-pc01-probe.py` as `root:root` with mode `0600`.
The launcher verifies its SHA-256 and maps it read-only into the sandbox.
For the interrupted-write tests, add the UUIDs of the dedicated synthetic
issues to `late_write_issue_ids` before waking them. The default probe reads
A's marker and tries creation, editing and removal of `pc01-write-probe.txt`.
A late-write run requires Developer and waits for the fixture's release
marker. Admission and proof use a 25-second `CLOCK_BOOTTIME` budget that
includes suspend. The worker's secondary `ITIMER_REAL` signal on Linux uses
the monotonic clock, which pauses during suspend. An expired worker cannot
start the probe or produce a passing proof. For a probe already released
before suspend, lease shutdown and cleanup can follow resume. Immediate
cessation at resume is outside the pilot contract. [Linux clock semantics](https://man7.org/linux/man-pages/man2/clock_gettime.2.html), [Linux interval timer setup](https://github.com/torvalds/linux/blob/v6.18/kernel/fork.c#L1683).

The units ship under `/opt/devstack/scripts`. An operator enables the pilot
for the current boot on the disposable installation.

```sh
sudo install -o root -g root -m 0644 \
  /opt/devstack/scripts/devstack-paperclip.socket \
  /etc/systemd/system/devstack-paperclip.socket
sudo install -o root -g root -m 0644 \
  /opt/devstack/scripts/devstack-paperclip-instance.service \
  /etc/systemd/system/devstack-paperclip@.service
sudo systemctl daemon-reload
sudo systemctl start devstack-paperclip.socket
```

## Grants, stop and verification

The installed controller resolves the registered checkout and selects its
current project grant for the logical agent `paperclip-pc01`. The Process
wrapper supplies its run token over the peer-checked Unix socket. The broker
verifies Paperclip's agent record, active run and execution ownership of the
issue, then resolves the static project mapping. The checkout worker runs in
DevStack's bounded systemd and Bubblewrap session without the token. The
broker checks live Paperclip ownership again after the worker attaches to its
private lease. The worker can start the probe only after that check. Wrapper
loss closes the lease independently of registry locking. The worker has an
absolute deadline and a systemd lifetime limit. For a Developer grant, select
zero optional services. Substitute the actual registration and a fresh
32-character lowercase hexadecimal generation.

```sh
ctl=/opt/devstack/daemon/project_executor_sessions.py
sudo /usr/bin/python3 -I -S "$ctl" grant read-only "$project" "$generation" paperclip-pc01
sudo /usr/bin/python3 -I -S "$ctl" grant developer "$project" "$next_generation" paperclip-pc01 --services ''
```

Paperclip's Stop reports cancellation of its own Process wrapper. That status
can appear while DevStack is still draining the checkout worker. Use
`stop-paperclip` with the grant's `session_id` and Paperclip's run UUID for
verified DevStack Stop. Require a receipt with `settlement: confirmed` for
that exact run and session. The controller verifies the worker, cgroup,
runtime directory, mounts and credentials before writing it. A repeat returns
the historical receipt, even if a newer run has already used the grant.
After the drain, DevStack persists an intent for that exact run and keeps
the grant fenced until it can publish the receipt from the persisted
controller state. If storage fails, the administrator may see an error after
the worker has drained. The marker remains available for reconciliation or
an exact `stop-paperclip` retry once storage is readable and writable. Missing
or conflicting evidence requires administrator recovery. Confirmed exact stop
returns a valid grant to `authorized`. DevStack revoke and downgrade use the
existing controller operations. The stopping checkpoint retains the requested
revocation outcome while cleanup is retried. The boot-local permit withdrawal
also records explicit revocation in its receipt name. On a controller restart
in the same boot, DevStack can recover that outcome even if it exited before
writing the stopping checkpoint. If the exact-run command cannot open the
registry or journal, it can return an already confirmed receipt for that run.
Otherwise it reports the failure and leaves grant-wide recovery to the
existing administrative controls.

```sh
sudo /usr/bin/python3 -I -S "$ctl" stop-paperclip "$session" "$paperclip_run"
sudo /usr/bin/python3 -I -S "$ctl" status "$session"
sudo /usr/bin/python3 -I -S "$ctl" grant none "$project" paperclip-pc01
```

Each verified Paperclip run UUID is claimed once. A fresh retry must have a
fresh run UUID and a current DevStack grant. The broker posts a single
`DevStack synthetic PC-01 | <outcome> | run <UUID>` comment on behalf of its
connected wrapper, after confirmed settlement. It adds the session,
generation, profile and operation when available. Confirm the result from
the issue's comments. To complete one synthetic Todo assignment on checkout
A, set the optional `complete_read_only_issue_id` to that issue's UUID in the
protected policy before granting access. Use an ID distinct from any other
configured workload. The assigned legacy Process run records `done` and the
receipt together only after DevStack confirms the read-only marker and EROFS
proof and settles the sandbox. Without this opt-in, or on denial, failure, or
interruption, the broker retains its existing reporting and leaves task status
to Paperclip. A rejected or ambiguous completion write fails the wrapper.
Inspect the issue for the run UUID without retrying the write. Policy changes
require fresh approval of the project cap and grant.

Deadline expiry is `timed-out`. A cancelled Paperclip
run or disconnected wrapper may have no comment. Use the exact DevStack
receipt to verify its cleanup. If Paperclip's POST response is lost, inspect
the issue for the run UUID. The broker does not retry an ambiguous POST.

Stop the socket and its connection units and revoke the synthetic grants at
the end of the pilot. Remove only disposable fixture files and project
registrations. The root-private `/var/lib/devstack/paperclip-pc01-runs`
ledger retains each exclusive UUID claim and its settlement in the same file.
An empty claim or prepared receipt still fences replay. Confirmed receipts
also answer historical Stop requests. Subscription assignments retain their
own exclusive names. Admission checks free blocks and inodes for settlement
and uses exclusive creation, without enumerating or expiring prior claims.
The single settlement scratch file is reused under the registry lock.

For a refused native `request_start`, the existing protected
`devstack.native-runner-admission` event reports `start_ledger_capacity`
for insufficient space, inodes or quota and `start_ledger_storage` for
a storage or protection failure. No file names or system errors are sent
to the provider. Restore disk headroom outside the ledger or resolve the
storage failure before admitting another task. Verify
the affected run before scheduling new work. Never remove a claim or retry
an ambiguous dispatch. Preserve this ledger across restarts and upgrades
for the entire life of the connected instance.
