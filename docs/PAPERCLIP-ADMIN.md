# Paperclip administrator API

Tools 0.5.0 provides a [first installation on a fresh Core](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation).
Sign in at https://paperclip.local with the local owner and create an
organization there. An empty organization catalogue is expected before this
step. Use the existing owner recovery action under **Ustawienia → Dostęp** in
DevStack to change the Paperclip password. Keep the two panel passwords separate.

The loopback DevStack panel uses its existing password-bound administrator session for these operations. Stop also requires the exact panel origin and a valid session CSRF token. The private worker socket and Process authentication remain independent of the panel.

## OpenAI subscription for the first agent

Open **Rozszerzenia → Paperclip → Połączenia z modelami w Paperclip**.
Select the organization by name and prefix. **Dostawcy modeli w Paperclip**
links to that organization's provider catalog. A listing does not establish
support for running the model on DevStack Native. Both shortcuts open the
Paperclip interface. Neither authorizes a connection nor changes an agent.

The pinned onboarding wizard inherits the instance execution environment.
DevStack Native does not host browser sign-in. If the CEO step says
“This environment does not support browser sign-in”, the organization
and a draft agent may already exist. Leave the wizard before signing in.
Avoid creating a second organization or a duplicate CEO.

1. Select the intended organization in Paperclip. Open **Plugins → OpenAI →
   Connect** and choose **Change → Just me**, or use the personal subscription
   link **Połącz osobistą subskrypcję OpenAI** in DevStack.
   Verify the organization in the new tab.
   **Just me** refers to the human user. The default allows all agents of
   that organization to use the connection. To limit this, use **Change →
   Just agents I pick** and check the selection before signing in.
2. Keep **Subscription**. Use **Local** only as the sign-in environment if
   prompted. Complete the device flow on the official provider page, then
   click **Connect** in Paperclip. For **Your default**, check the personal
   OpenAI default. A company-shared subscription can be selected directly.
   Never send a device code to another person or to DevStack.
3. Keep **DevStack Native** as the execution environment. Native agent
   qualification requires an enrolled organization. Use the organization
   control below before the first project.
   Connecting an account does not qualify an agent.

The pinned CEO wizard and **Agents → Finish setup** can both fail the
environment test even with a saved subscription. They request an execution
lease without an issue or run. The Native task driver requires both.
Keep the draft. Do not select Local for execution or change the instance
default to work around the test.

## Finish an existing agent draft

1. In Paperclip save the intended name, role and Codex model. Keep the
   existing draft and close its editors. In DevStack check that the
   organization is connected under **Organizacje DevStack Native**.
2. Open **Rozszerzenia → Paperclip → Dokończ konfigurację agenta**.
   Pick the organization and your draft. Check the model, role and OpenAI
   subscription. Paperclip handles sign-in and stores the credentials.
   An existing binding stays fixed. **Your default** retains Paperclip's
   dynamic selection for the responsible user. With no binding, choose
   an available subscription and check its owner type before confirming.
3. Use **Sprawdź i potwierdź**. Confirmation submits one hire. Paperclip
   may install the selected connection for that agent and initialize the
   user's first primary agent. It decides internal permissions and whether
   a separate hiring approval is necessary. Complete that approval in
   Paperclip. The action creates no project, project grant or task.
4. **Sprawdź stan** reads the existing agent. Preparation, verification,
   pending approval, failure and readiness are separate results. A ready
   lifecycle confirms qualification. Only a real authorized run establishes
   model execution. Use **Otwórz agenta w Paperclip** for further management.

The local administrator endpoint `POST /api/paperclip/admin/agent-setup`
uses the existing board enrollment. Only `finish` writes to Paperclip.
The server reads the owner draft, organization policy, Native environment
and visible connected subscriptions again before sending
`POST /api/companies/:companyId/agent-hires` with that draft's
`setupAgentId`. The pinned API serializes hires for that ID, but has no
atomic revision check for concurrent edits. Leave all draft editors closed
until the result is known. A changed preview requires a fresh confirmation.

Only a saved Codex Runner configuration with scheduled heartbeat disabled
is eligible. An inherited instance default must resolve to the enrolled
Native environment. Explicit Local, name-only drafts, custom launch
settings, unsupported credentials and ambiguous choices stay in Paperclip.
No automatic approval, retry, credential copy or model fallback occurs.

After an uncertain reply the panel makes up to three status reads. Check
the same agent and approvals in Paperclip before retrying. Reopen the
selection only for a remaining draft. Never create a replacement agent.
If the agent is pending but its request is missing, verify the original ID
and configuration before operator recovery. The pinned hire route can
reconcile the missing request for that ID. DevStack does not resubmit it.

## Read and exact Stop

Open **Rozszerzenia → Paperclip** for the execution connection, observed
channel count, local block, active runs and history. Unknown capacity is
shown as a dash. Use the individual project for access decisions.

**Aktywne wykonania / kanały** showing **0 / 2** means Core confirmed
zero active local Paperclip executions and recently observed both native
Runner channels. The numerator counts entries in the active list, including
any Qwen Process session. The denominator counts native channels only.
Check the separate llama.cpp inference slot in **Qwen**. The counter says
nothing about queued tasks, model readiness or a project's access. Native
tasks on the same checkout wait for cleanup even with two channels.

All organizations share a [fixed capacity of one or two native channels](../integrations/paperclip/README.md).
Adding a company or an agent leaves capacity unchanged. A projectless Chat
runs alone. Changing capacity is a maintenance operation. Drain work, close
local admission and follow the paired Runner and Paperclip configuration
steps in the integration guide. Check both owners and **Test provider**
before reopening a two-channel installation.

### A task started without a project

Select a shared project in Paperclip **before** assigning an ordinary task.
Changing the task later cannot authorize the already prepared attempt. After
the attempt ends, check the task history for any recovery attempt. If no
work started and the task is blocked, select **New Task**, choose the
shared project and then assign the agent. **Chat** can use its existing
empty workspace without a project. Hiding a task neither stops it nor
deletes its history.

Paperclip can request a fresh workspace during recovery or **Retry**.
The pinned provider cannot supply one ([#276](https://github.com/MrSSdev/DevStack/issues/276)).
In the acceptance run, Paperclip tried recovery once, returned
`workspace_validation_failed` and retained the blocked task.
The agent showed `error` for the failed attempt. Its lifecycle remained
`ready` and it was eligible for new work. Check live runs and leases
separately before assuming that resources are free.

In the pinned SDK a refused submission can repeatedly request status before
the Native owner receives any start request. After at least one second of
repeated polling for a projectless preparation, the same owner validates its
protected, unchanged, empty prelaunch record and exact lease. Only if no
start request, generation, reservation, staging or worker exists can it
stop the preparation and confirm both stop flags. Paperclip still owns
settlement and the queue. A late start on that allocation is refused.
There is no timer on an active task. A missing proof keeps recovery blocked.
The connected owner may retain the empty preparation until a subsequent
acquisition or **Test provider** retires it. A successful provider check
requires the owner to confirm that the allocation can be cleaned.

The status protocol carries no custom error text. DevStack sends guidance
through its existing notifications. Clicking the Windows event opens the
Paperclip tab after authentication. Only an opaque ID and timestamp are
collected, separately for both channels. A failed notification cannot block
cleanup. The same symptom can follow a failed Chat submission, so the advice
is conditional. On a Paperclip upgrade verify the order of preparation,
start authorization and status calls for both Chat and a refused task.

`GET /api/paperclip/admin/state` reports `blocked` with reason `disabled` when the protected policy is absent and the controller confirms an empty run inventory. Idle and uncertain observations report `unknown`. A verified observation requires the live worker's readiness, systemd invocation, boot-local permit, cgroup and deadline. The controller must also confirm that the protected grant and worker marker match the current integration and project binding and that the marker's cap revision still allows the grant profile. Legacy markers can still identify exact Stop targets.

Only a confirmed inventory can contain active entries. An idle grant is absent from `active.runs`. A current entry carries the exact project, session, run and applicable Stop capability. Each eligible mapped registration shows its saved limit and opaque revision. Before publishing an effective profile, the panel rechecks the enrolled checkout binding with the controller's bounded verifier and resamples the exact worker under the final registry lock. A failed final proof leaves effective access unknown. The default cap is `none` and admission also requires a separate compatible grant. Model availability stays unknown in this view. In Paperclip, use **Environments → Test provider** for a manual environment check and the agent configuration for model readiness.

While the local gate is open and the confirmed run list is empty, the panel can display a recent channel observation. It means the native owner observed its authenticated Core peer within 30 seconds before the snapshot. A silent Worker can still have an open channel. If the signal expires, check the native environment in Paperclip before retrying work. The panel neither probes the model nor resumes the queue.

`POST /api/paperclip/admin/stop` accepts only `project_id`, `session_id`, and `run_id`. The installed controller checks the exact target again before settling. A confirmed response carries the original tuple and the protected receipt's actual outcome. The response may also contain the panel's standard `notification_id`. An exact historical receipt can confirm an earlier outcome while a successor on the same session is active. HTTP `409` reports a stale tuple and `503` reports unavailable or unconfirmed settlement. A confirmed Stop preserves any existing grant that the controller kept authorized.

## Connect an organization before the first project

Save the organization in Paperclip. Open **Rozszerzenia → Paperclip →
Organizacje DevStack Native** in DevStack. Match the name and prefix, click
**Podłącz** and confirm. Refresh the list after an uncertain result. Test
the provider in Paperclip. Enrollment allows Native qualification and Chat
in the empty workspace. It does not sign in, activate an agent, change the
CEO wizard, create a task or grant access to any project.

**Odłącz** withdraws manual enrollment and preserves the organization and
its agents in Paperclip. First unlink any mapped projects in their project
cards. A manual selection persists after the last project is unlinked.
An organization enrolled through projects alone loses access after the
last unlink. The installation default, if configured, is fixed.

Core checks the owner's access and the active Native environment before
attaching. Changes require idle execution and a settled Runner. An idle
Chat permit is retired after verifying settlement. Active work blocks
the change. A local block prevents new attachments. If the Board cannot
be reached, only locally known entries can be shown and a manual
enrollment can still be removed. Verify the intended entry before removal.

## Start a conversation

Use Agent Chat in Paperclip with the enrolled organization and environment.
On a [fresh Native installation](../integrations/paperclip/README.md#native-setup-before-the-first-organization)
with `company_id: null`, connect the organization manually or link a
project in DevStack Tools. On installations with a default `company_id`,
the default organization can use Chat with zero mappings.

The empty read-only Chat workspace has no checkout, browser, mail or
database. Delegate a task to a mapped Paperclip project with an active
grant to work on its files. Adding agents in Paperclip requires no change
to the project grant.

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

The Paperclip panel shows the local conversation executor separately from project
access. For Chat only, the status, history and Stop target include an explicit
`project_id: null` and the exact session and run IDs. A missing field is invalid.
The native session becomes visible as running after the owner confirms the
Runner's authenticated connection and the controller checks the live unit,
lease and permission. A local settlement says nothing about task success.

## Share or change one project

Install the matching Core before Tools 0.4.1. Tools 0.4.0 also supports
Paperclip sharing. The [GitHub badge](EXTENSIONS.md#project-cards) in 0.4.1
has separate repository assignments. Select **Udostępnij w Paperclip**
in a new Laravel project or **Paperclip** in its DevStack Tools card.
Enable HTTPS and choose SQLite or MariaDB. Both require isolated PHP for sharing.
The first connection requires the Paperclip owner to approve the official
CLI challenge in Paperclip and confirm the connection in DevStack. The
server verifies the enrolled owner with `/api/cli-auth/me`. Only the one-use
approval link goes to the browser. The board key stays in a root-only file
(`/etc/devstack/paperclip-board.json`, mode 0600). Revoke the integration key
in Paperclip to disconnect it. Never copy it into a project or a report.

Sharing is off by default. Choose an organization by name. **Utwórz nowy
projekt** uses the DevStack project name. For **Powiąż istniejący projekt**,
select the exact project from that organization. No UUID entry is needed.
Choose **Tylko odczyt** or **Odczyt i zapis**, select available services
with write access and confirm once. This never starts a task or model.
Paperclip owns agent assignment, roles, instructions and model choice.
Native Codex and [Qwen Process](LOCAL-AI.md) use the same project access.
A QA role alone cannot reduce a shared Developer grant to Read-only.

`GET /api/paperclip/admin/projects` returns the accessible directory, with
optional `company` and local `slug`. The backend uses the witnessed private
HTTPS ingress and the official company/project API. It validates every
selection again before applying it. `POST` supports `connect`, `confirm`,
`share`, `revoke` and `unlink`. The ordinary installer accepts an optional
`paperclip` choice. The choice is kept out of the framework process.
Only a successful registration with a ready isolated route can proceed.
The board creates with an idempotency key scoped to company and immutable
local registration. Retries reuse that receipt. The API never matches names
to existing projects or deletes remote records.

A failed share leaves the new local project available. Reopen its card,
refresh the catalogue, review the saved state and confirm the missing step.
An interrupted installer never replays access on boot. A mapping change
requires a confirmed project drain. An unrelated native project retains
its binding revision. A retained Chat session can block a mapping change
even when the active run count is zero. Its binding includes the entire
policy. Wait for other work to finish, then use **Zablokuj i zatrzymaj sesje**
in **Paperclip** and wait for confirmed cleanup before retrying the change.
This stops sessions globally and requires an explicit operator action.
If the local block is active, only the operator can reopen it. The original
low-level mapping and cap routes remain for controlled administration and
the regression fixtures. They keep their existing admission rules.

**Cofnij dostęp** keeps the link. **Usuń powiązanie** withdraws access and
removes the local mapping. Both can run when the remote board is offline.
If Tools disappears, Core still offers both actions in the project details. A new
target starts with an empty service selection and requires explicit approval.
A saved cap and a boot-local permit remain separate controller records.
Stop never rolls back writes already committed by an application or database.

### After a WSL restart

Under [#231](https://github.com/MrSSdev/DevStack/issues/231), restarting WSL
or Core can restore project access that was authorized before the restart.
If a Native or Qwen run was interrupted, Core waits for confirmed cleanup
and a matching record that the run stopped. Missing evidence keeps the
project unavailable. Core checks again when local configuration or the
catalogue becomes available. It issues a fresh permit only after
[verifying the activation receipt, project and services](PAPERCLIP-PROJECT-CAP.md#restart-checks).
Restarting Paperclip alone leaves a valid permit in place. These checks
never resume an interrupted task, start an agent or model, or change the
Paperclip queue. Paperclip still controls dispatch.

When MariaDB restarts, Core checks the server identity and the socket
mounted by the project's PHP process. A verified replacement of the
service can require a new PHP/HTTP pair and a new permit. Wait for the
website and the project grant to recover before assigning more work.
Core leaves a deliberately stopped database or site stopped.

An idle project can also lose its current permit if the private PHP or
HTTP listener check times out. Core withdraws that permit and uses the
same checks before issuing a new one. An old `binding-changed` record
cannot establish that a timeout occurred. Verify the registration and
the saved scope before explicitly sharing such a project again.

On a workstation already enrolled for Native with the socket enabled at
boot, the operator also links it to Core once with
`sudo systemctl add-wants devstackd.service devstack-paperclip-native.socket`.
This brings the existing listener back after a warm Core restart. Keep
its late ordering after Core. Skip this step on installations without
Native. No additional listener or worker is needed.

Open **DevStack Tools → Paperclip** in the project. The saved limit and
services can remain visible throughout recovery.

| Project status | What to do |
| --- | --- |
| **Aktywny przydział** | The current permit matches the saved selection. Use Paperclip for a fresh assignment. Check the execution monitor for running sessions. |
| **Brak przydziału** | If a limit is saved, allow the project, selected services and Paperclip catalogue to become available. Core can check again. |
| **Przydział niepotwierdzony** or a pending change | Refresh the card and resolve any reported conflict or incomplete cleanup before submitting work. A different checkout or mapping requires a new access decision. |
| **Lokalna blokada** | The block remains in force. Only the operator can lift it. Pending checks may then continue. |

**Older grants.** Core never infers consent from a saved limit alone.
If the earlier version recorded no activation receipt, review the target
and saved scope under **Ustaw dostęp i usługi**. Choose **Zapisz i udostępnij**
once if access is still wanted. Reconfirming an identical idle grant
records the evidence without creating a second permit.

**Stop** targets one run. A confirmed Stop can leave an idle grant eligible
for restoration. Use **Cofnij dostęp** to withdraw access for the project,
including during recovery. The link stays in place. No later startup check
can reissue that revoked grant.

**Historical evidence.** The [ASUS cold start on Core `4c4e97d`](https://github.com/MrSSdev/DevStack/issues/198#issuecomment-7768076117)
preserved the binding, Developer limit and four selected services. The
[permit was inactive](https://github.com/MrSSdev/DevStack/issues/231#issuecomment-7768138946).
The [separately approved manual activation](https://github.com/MrSSdev/DevStack/issues/231#issuecomment-7768739294)
on that version establishes the baseline.

**Physical acceptance for #231.** The [ASUS test on Core bdc1d46](https://github.com/MrSSdev/DevStack/issues/231#issuecomment-7770699820)
covered an idle grant, cold WSL startup and a new assignment. The
[controller fixtures](../tests/test_paperclip_restart.py) also exercise delayed
Native and Qwen cleanup and temporary policy loss. These fixtures
and the [simulated card refresh](../frontend/tests/paperclip-panel-contract-browser.py)
cover separate parts of the workflow. On the workstation, compare the old
and new generations, target, profile and services before assigning any work.
Verify unchanged task history, denial of the previous permit and a successful
fresh run. Check that repeated verification creates no additional permit
and that a revoked project stays without access.

## Native Laravel with isolated MariaDB

Use a disposable test project approved for full checkout access, including
its project `.env` even in Read-only. Keep unrelated secrets out of the
checkout. Never send the file or its contents to Runner, a prompt or a log.
Laravel reads its existing project configuration inside the executor. The
controller passes only the pinned Unix socket and PHP module mounts. Host
TCP projects, Read-only and Developer without consent get no database mount.

1. With MariaDB running, choose Laravel, enable HTTPS and select **MariaDB**
   in the creation form. Core requires [isolated PHP and a project database
   login](PROJECT-DATABASES.md) even before sharing. Verify the .test site
   and bind the project as above.
2. Select **Odczyt i zapis** and **MariaDB projektu**, then confirm once. A previous grant cannot gain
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
Include **Publiczne zależności** in the project access selection.
This can be combined with isolated MariaDB. The existing Programmer workspace
provides package retrieval, certificate trust and the project Vite origin.
Package access by itself grants neither browser nor mail. An unavailable Tools release
blocks activation and launch with packages. The controller can still withdraw
a service. In the Core fallback view use **Cofnij dostęp** to revoke the
whole project's access. Use the Tools card to edit individual services.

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

Remove package consent during a watch and confirm the remaining selection.
Verify that the execution ends, MariaDB consent remains saved and the
replacement grant omits package access. Check the actual permit before use.
A successful asset build alone does not demonstrate browser HMR.

## Browser and private mail for the native Developer

On a normal mapped project enable the browser and the private test inbox
in the same access decision. A missing Tools publication,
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
Removing the local block does not resume a paused Paperclip instance queue.
Use Paperclip's existing administration for that queue. The proposed extra
control in [#287](https://github.com/MrSSdev/DevStack/pull/287) was declined.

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

## Unconfirmed Qwen hires

Only the local administrator can submit the [Qwen action](LOCAL-AI.md#add-qwen-to-an-organization).
Core rechecks the company revision, owner membership, active Local environment
and Process listener before calling `POST /api/companies/{companyId}/agent-hires`.
An accepted hire can still be preparing. Any required approval stays in
Paperclip. The dialog never changes the organization or activates a grant.

The pinned API has no idempotency key for a hire. On an uncertain reply,
Core keeps a zero-byte `paperclip-qwen-<digest>.pending` in
`/var/lib/devstack`. Another explicit attempt first checks the company's
agents and any related pending approval. A match resolves that marker
without another hire. There is no background retry. Avoid simultaneous
manual hires in Paperclip.

If the agent never appears or an approval was rejected after a lost reply,
keep the marker while the result is uncertain. During a maintenance window
with submissions stopped, an administrator must verify the exact company
and the final disposition in Paperclip's activity, approvals and agent
catalogue. Only after confirming that no hire remains or can still complete
may they archive that one marker outside the registry, matching its name
to `paperclip_projects.digest(company_id)`. Preserve the evidence. A new
hire requires another explicit confirmation in DevStack.
