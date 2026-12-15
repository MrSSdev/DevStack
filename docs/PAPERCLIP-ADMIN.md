# Paperclip administrator API

The loopback DevStack panel uses its existing password-bound administrator session for these operations. Stop also requires the exact panel origin and a valid session CSRF token. The private worker socket and Process authentication remain independent of the panel.

## Read and exact Stop

For a registered, mapped project, saving the limit is separate from activating the current native permit. An administrator can confirm **Aktywuj przydział Paperclip** on the project with a saved Read-only or Developer cap and open admissions. The same password-bound session, same-origin check and CSRF header apply. The controller checks both observed revisions under its lock, uses the fixed Paperclip identity and the explicitly saved native services for that project, and will not replace any active or unsettled task. An exact idle permit is not duplicated. It is boot-local and does not start a task; each native submission still needs current authenticated Paperclip authorization. A later task can use the existing permit without another click. A reboot or checkout/controller change may require reactivation; the durable cap does not itself revive permission. If the current Core updater requires terminal sessions, withdraw the grant using the supported controls before maintenance.

`GET /api/paperclip/admin/state` reports `blocked` with reason `disabled` when the protected policy is absent and the controller confirms an empty run inventory. Idle and uncertain observations report `unknown`. A verified observation requires the live worker's readiness, systemd invocation, boot-local permit, cgroup and deadline. The controller must also confirm that the protected grant and worker marker match the current integration and project binding and that the marker's cap revision still allows the grant profile. Legacy markers can still identify exact Stop targets.

Only a confirmed inventory can contain active entries. An idle grant is absent from `active.runs`. A current entry carries the exact project, session, run and applicable Stop capability. Each eligible mapped registration shows its saved limit and opaque revision. Before publishing an effective profile, the panel rechecks the enrolled checkout binding with the controller's bounded verifier and resamples the exact worker under the final registry lock. A failed final proof leaves effective access unknown. The default cap is `none` and admission also requires a separate compatible grant. Model availability stays unknown in this view. In Paperclip, use **Environments → Test provider** for a manual environment check and the agent configuration for model readiness.

While the local gate is open and the confirmed run list is empty, the panel can display a recent channel observation. It means the native owner observed its authenticated Core peer within 30 seconds before the snapshot. A silent Worker can still have an open channel. If the signal expires, check the native environment in Paperclip before retrying work. The panel neither probes the model nor resumes the queue.

`POST /api/paperclip/admin/stop` accepts only `project_id`, `session_id`, and `run_id`. The installed controller checks the exact target again before settling. A confirmed response carries the original tuple and the protected receipt's actual outcome. The response may also contain the panel's standard `notification_id`. An exact historical receipt can confirm an earlier outcome while a successor on the same session is active. HTTP `409` reports a stale tuple and `503` reports unavailable or unconfirmed settlement. A confirmed Stop preserves any existing grant that the controller kept authorized.

## Start a conversation

Use Agent Chat in Paperclip with the enrolled organization and environment.
Chat works with zero or more mapped projects. The empty read-only workspace
has no checkout, browser, mail or database. Delegate a task to the mapped
Paperclip project to work on its files. Adding agents in Paperclip requires
no change to the project grant.

When a completion notification fails before the Runner connects, check the
latest run and the original conversation before resubmitting work. Paperclip
can deliver the result in a later turn. A transient database lock during
start or Stop retries the transaction with the same task and lease. A changed
assignment or expired start still prevents execution.

If Paperclip shows `pending_cleanup`, keep the original receipt and let
Paperclip retry cleanup. A locally stopped process alone does not confirm
the provider handoff. The current owner can confirm an empty result for
the immediately preceding task only with matching evidence that it never
staged the account. If confirmation remains unavailable, preserve the
evidence for recovery and avoid submitting further work to that environment.

The AI panel shows the local conversation executor separately from project
access. For Chat only, the status, history and Stop target include an explicit
`project_id: null` and the exact session and run IDs. A missing field is invalid.
The native session becomes visible as running after the owner confirms the
Runner's authenticated connection and the controller checks the live unit,
lease and permission. A local settlement says nothing about task success.

## Bind a project

Create a Laravel project using SQLite or isolated MariaDB and let DevStack finish publishing its
isolated HTTPS registration. In the existing Paperclip project panel, obtain
the project's UUID, not the slug displayed in its address. In DevStack → AI,
confirm **Zablokuj lokalnie i zatrzymaj sesje**, withdraw access for
the project being changed and select the local project. In a native team
enrollment check the prefilled organization UUID. For a different organization
enter its UUID. Paste the project UUID from that same organization. Save
the mapping, select **Zdejmij lokalną blokadę DevStack**, set the requested
cap, then activate the native permit. The local DevStack controls do not pause
or resume the separate Paperclip queue. Mapping alone does not grant filesystem
or tool access; native Core still verifies the actual company, project, issue,
agent and run.

Saving the first mapping for another organization also enables its empty
Chat workspace and native qualification on the enrolled environment. Verify
the organization again before activating access. A wrong project UUID
cannot authorize a task for another organization. To disconnect a secondary
organization, withdraw its grants and unlink its last project when the Runner
has finished cleanup. The original organization keeps projectless Chat.
Do this before reverting to a Core predating multi-organization mappings.
A mixed map cannot be read by that Core.

`POST /api/paperclip/admin/mapping` accepts `project_id`, `paperclip_project_id`
(UUID or null to unlink) and the opaque mapping `previous_revision`. Native
team clients also send `paperclip_company_id` on link and verify the same
UUID on the receipt. Mixed maps require it on every link. Unlink omits it.
The usual password-bound admin, same panel origin and
CSRF checks apply. The protected native map changes only with a confirmed
closed admission fence, no outstanding Paperclip work or pending cap changes,
and no permit or non-none cap for the project being edited. Other idle native
grants survive. The whole policy stamp and fence still guard concurrent edits.
On the first native edit, the protected policy records the previous file stamp
for each unchanged pair in `project_revisions`. A new pair gets the stamp of the
policy immediately before its own edit. Relinking requires a fresh decision.
Each binding includes both project IDs, company, API port, certificate pin
and the native environment UUID. Legacy enrollments retain the pilot agent UUID. Fixed pilot policies retain the original global withdrawal rule. A repeated same-value result is only confirmed after
the directory sync. The browser does not receive credentials or an
authoritative list of remote projects from this endpoint.

## Change a project cap

For native Runner tasks, a normal registered isolated project can use a cap
when its DevStack ID is explicitly paired with a Paperclip project UUID in the
existing protected policy. No particular checkout name is required and the
mapping may be empty (deny all). A new or changed binding starts at `none` and
needs a fresh cap and matching grant. The existing supported executor project
requirements still apply. Legacy PC-01 workloads and their optional services
remain restricted to the disposable fixtures.

`POST /api/paperclip/admin/access` accepts exactly `project_id`, `profile`, and `previous_revision`. It uses the same administrator login, exact origin and CSRF boundary as Stop. The installed controller makes the compare-and-set decision and confirms drain when required. Native activation uses the same endpoint with an additional `activation_revision` for the observed open admission fence, without a `services` selection. Its dedicated stale exit maps to HTTP `409`. Any unsettlement, unreadable controller response or invalid receipt maps to HTTP `503`. While a validated pending change fences admission, the panel exposes `recovery_required` and the controller's exact retry profile. A failed observation supplies no writable profiles.

Confirming an existing `none` cap rechecks withdrawal even if a managed grant was enrolled after the last revoke. The controller keeps the same revision and reports confirmed drain only after withdrawing any remaining managed grants and verifying cleanup. A project removed from the protected mapping is omitted from the panel. A root operator can use the protected cap read and exact controller command to narrow a previously enrolled project to `none` using its current revision. Malformed protected state requires local recovery before the controller can confirm that operation.

The same access POST accepts an optional `services` field for Developer. Supply the full ordered subset of `dependencies`, `browser`, `private_mail`, `mariadb`, changing only one service at a time. Only projects with `native_workspace: true` offer native browser and mail. Fixed pilot consents remain separate. An explicit successful request returns the stored selection under `cap.services`. For a fixed pilot the controller checks the configured workload, registered fixture, and supported installed browser and tools again after validating the cap revision and before storing an increase. The Tools release stays pinned through commit. Withdrawal can proceed after browser eligibility is lost. The controller enforces the same revision and drains affected browser grants and companions on withdrawal while preserving the Developer checkout ceiling.

The read reports saved `browser.consent`, observed `browser.effective`, and the exact available `browser.set_consent` actions per project. Live observation requires the exact protected browser grant, current cap and revision, registered checkout, ready workload and populated companion. During an incomplete observation it remains unknown. The fixed private Mailpit pilot uses the same revisioned project cap. Native MariaDB is separate from both pilot services. The [controller contract](PAPERCLIP-PROJECT-CAP.md) describes the protected binding, revision, and drain rules.

## Native Laravel with isolated MariaDB

Use a disposable test project approved for full checkout access, including
its project `.env` even in Read-only. Keep unrelated secrets out of the
checkout. Never send the file or its contents to Runner, a prompt or a log.
Laravel reads its existing project configuration inside the executor. The
controller passes only the pinned Unix socket and PHP module mounts. Host
TCP projects, Read-only and Developer without consent get no database mount.

1. With MariaDB running, choose Laravel, HTTPS and isolated MariaDB in the
   normal creation form. Verify the .test site and bind the project as above.
2. Save **Programista**, select **Zezwól na dostęp do MariaDB projektu**,
   save consent, then activate a fresh grant. A previous grant cannot gain
   that socket. The protected reservation and the PHP runtime's socket must
   still match at launch. No change starts MariaDB.
3. After the independent Runner readiness check, use a pending additive
   migration and a non-destructive application test on that project. Verify
   a synthetic row through the normal website. Use a separate test database
   for destructive tests. Record only outcomes and the distinct task/run
   evidence for the two submissions on the same grant.
4. Confirm Stop on the selected run and revoke MariaDB consent. Require
   confirmed drain and no remaining permit for the withdrawn service.
   Check the website again. Committed SQL persists after Stop. Verify that
   a fresh Read-only grant has no database socket.

## Public packages in a native Developer session

Use the matching Paperclip provider and a published DevStack Tools release.
Save **Zezwól na pobieranie zależności** separately, then activate the grant.
This can be combined with isolated MariaDB. The existing Programmer workspace
provides package retrieval, certificate trust and the project Vite origin.
Package access by itself grants neither browser nor mail. An unavailable Tools release
blocks activation and launch. Removing a service still works without Tools.

On a disposable project use ordinary Composer, npm and Vite commands without
manual environment exports. Verify a fresh dependency download and built assets.
The package grant does not include third-party font CDNs. For a fresh Laravel
checkout using Bunny, install `@fontsource/instrument-sans` with npm and use
the Laravel Vite plugin's `fontsource` provider instead of `bunny` for Instrument
Sans. Keep the weights and commit the project lockfile. A clean `npm ci` then
lets Vite build the same font locally without relying on the installer cache.

If a download fails, keep the first failing stage and HTTP status. A
`502 DevStack` response identifies a relay failure before the first byte
arrived. The suffix identifies the stage, such as DNS, TLS or an empty
response. `503 DevStack busy` means the session reached its connection limit.
`504 DevStack` indicates a timeout. Let Composer finish its own retries.
For `400 DevStack address rejected`, check resolution of the public package
host. Keep the existing network rules and credentials unchanged.

Withdraw only package consent during a watch. Confirm that the execution ends,
MariaDB consent remains saved and a new grant is needed to continue.
A successful asset build alone does not demonstrate browser HMR.

## Browser and private mail for the native Developer

On a normal mapped project enable the browser and the private test inbox
individually and activate the resulting grant. A missing Tools publication,
unsupported Chrome or missing Mailpit blocks the corresponding selection.
Read-only has neither service. The browser has its own profile, network and
lifetime bound to the executor. Use the existing Playwright helper at
`/run/programmer/browser.cjs` and the assigned HTTPS project origin.

For Vite HMR, keep the server on private loopback port 5173. With the
project domain in `host`, set the asset origin to `https://${host}:5174` and
`server.cors.origin` to the page origin `https://${host}`. The Laravel Vite
plugin can otherwise reuse the asset origin for CORS. The stylesheet may
load while the browser blocks the HMR client module. Use WSS on port 5174.

For a disposable Laravel project without cached configuration, start
`php -S 127.0.0.1:8000 -t public /run/programmer/laravel-router.php` inside
that execution. Only with private mail selected does this development router
default to the session SMTP listener and synchronous queue. No change to
the project's `.env` or to the PHP-FPM site is required. Use `devstack-mail`
in the same session and follow only the expected project origin in the
assigned browser. Keep link values out of the transcript and test reports.
The inbox disappears when the session ends. Confirm the session and its
browser both stop on withdrawal. Saved consents for other services persist.

### Instructions for the next task

The native owner selects Playwright and Mail references from the installed
Instruction Manager catalogue for the effective Developer grant. The
provider appends only the corresponding managed-session paths to Paperclip's
instructions. Open those paths from the executor. They resolve inside the
Tools publication mounted for this execution. Read-only and unselected
services receive no such references. This leaves project files, manual skill
links, Codex project-document policy and web search settings unchanged.

For acceptance, give a new task the application goal without tool setup in
the prompt. Check which of the selected skills it actually reads and the
result of the form and private mail flow. Repeat on the same grant for the
next application task. Keep account data and link values out of the evidence.
A prepared launch alone does not demonstrate that a model used the skills.

## Maintenance and emergency Stop

The admission field describes a local DevStack controller fence separately from
integration activity. `open` means there is no administrative fence. Paperclip
still needs the protected policy, a current grant, and permission for the
project and workload. `draining` means new reservations and releases are
fenced and cleanup is unconfirmed. `off` means the controller confirmed the
drain and retained the fence. `unknown` leaves the panel without an action.

The password-bound `POST /api/paperclip/admin/maintenance` accepts `action`
(`disable` or `enable`) and `previous_revision` through the existing panel
origin and CSRF boundary. Disable durably closes admissions and records the
exact controller-owned Paperclip runs. The controller uses existing exact
settlement and resource checks, preserves unrelated project work, and returns
`state: confirmed, mode: off` only after the drain. A partial or timed-out drain
returns HTTP 503. The fence remains and the panel can retry using the newly
observed revision. HTTP 409 indicates that the observed revision changed.

Enable is a separate confirmation after a completed drain. It opens a new
admission revision with the protected integration policy present. Accepted
connections from a prior revision cannot reserve or release work under the new
revision. Project caps and optional service consents remain in their own stores.
The controller does not change the Paperclip board or the listening socket.

### Native supervision and confirmed drain

The installed Core and native owner send systemd watchdog notifications from
actual main-loop progress. The Core watchdog is a service liveness check. It
places no total-time limit on an admitted Paperclip task. The native owner is
bound and ordered after Core, and the isolated executor is bound and ordered
after the exact owner. Losing a supervisor fences execution; only a saved
exact drain witness and the normal settlement path can confirm the result.
A temporary status-read failure is not a terminal result. Retain the binding
and use the existing exact recovery path if drain or settlement is unconfirmed.
Recovery can retire a task with protected proof that it never staged, or with
an exact saved credential witness and controller settlement for the same run.
Before dispatch the owner records the scope, lease, grant generation, boot,
systemd invocation and private directory identities. After the pinned lineage
reaper succeeds it seals the final same-account snapshot digest. With the
matching controller receipt, a replacement can report `interrupted` even if
the original owner died before the final post-drain confirmation. Native
Paperclip credential writeback still precedes Complete and Destroy.

If the supervisor dies after a protected Runner launch, use Stop on the
same run. The matching Runner overlay retains the lineage journals in the
private task directory. Stop can repeat verification against the recorded
PID, start time and directory after the original owner has stopped. The
replacement owner binds the final same-account snapshot only after the
controller confirms settlement. Missing or mismatched evidence leaves the
permit withdrawn and `recovery_required` in place. Preserve the private state.
A later Paperclip status change does not retire the protected task.
After a Core watchdog restart, restore the optional socket using the existing
native socket start procedure if it was previously enabled and remains down.
A fresh authorized assignment is required for new work.
