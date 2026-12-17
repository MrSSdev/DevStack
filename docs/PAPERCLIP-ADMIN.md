# Paperclip administrator API

Install [DevStack Tools on a fresh Core](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
and open **Rozszerzenia → Paperclip** on the password-protected panel.
Paperclip owns organizations, accounts, agents, approvals and tasks.
DevStack owns local execution, grants and isolation. Changing the selected
organization only changes what you see. The shared Tools header switches
between six tabs. The organization selector keeps its selection across
tabs in this view. **Przegląd** covers every local session. When work is
active, **Przejdź do Stop** returns to that tab without stopping anything.

| Tab | Owner workflow |
| --- | --- |
| Przegląd | **Status integracji** shows Board access, revision, API compatibility, Native and channels. **Aktywne wykonania** lists sessions with individual Stop and local blocking controls. **Otwórz Paperclip** opens the Board. |
| Organizacje | Create, select or edit a company. The menu controls Native enrollment and archiving. The project count covers local mappings. |
| Połączenia AI | Review provider, method, scope, status and visible agent references. Add a connection, renew authorization, rename or remove it. |
| Agenci | Search the roster, manage a saved draft, add an agent, review the lifecycle and inspect work status. |
| Historia | Inspect recent local receipts. Filter by project, outcome, selected organization or agent. |
| Ustawienia | Reauthorize the Board or open owner recovery in **Ustawienia → Dostęp**. Expand diagnostics for contract checks and the link to organization settings. |

## Connect the owner and create an organization

1. Sign in at [Paperclip](https://paperclip.local/) with the enrolled owner.
   Keep the two panel passwords separate. In DevStack choose **Połącz
   Paperclip**, approve the one-time Board challenge in the new tab and
   select **Sprawdź połączenie**. Repeat via **Połącz ponownie** if needed.
2. Select **Dodaj organizację**, enter a name and optional description,
   then confirm. DevStack reads the new record and selects it. No project,
   agent, grant or connection is created. For an existing organization,
   check its prefix and active owner membership before making changes.
3. Select **Podłącz do Native** and confirm the separate enrollment.
   See [enrollment and offline withdrawal](#connect-an-organization-before-the-first-project).
   Archive requires a detached organization. A shared lock excludes concurrent
   Native enrollment and project mapping during archive. It can pause agents and cancel
   work. Check active work first. Permanent organization deletion stays
   outside this panel.

## OpenAI subscription for the first agent

Choose **Połączenia AI → Dodaj połączenie**. The provider catalogue and
methods come from Paperclip. For OpenAI choose **Subskrypcja**, verify
**Organizacja** or **Osobiste** and open **Autoryzuj w Paperclip**.
Check the company, account owner and audience on that page. **Just me**
identifies the user. To restrict installations choose **Just agents I pick**.
Select **Local** for sign-in if prompted. Finish authorization with the
provider, then click **Connect** in Paperclip. Never share a device code.
DevStack refreshes on return. **Sprawdź stan** is a read-only refresh.

For a standard API key, supply the name and key in the masked field. Review
the explicit all-agents option. Paperclip validates the credential and
stores it. Other provider-specific sign-in or routing flows open Paperclip.
Reauthorization also uses the official page. Renaming and removal require
management access. Review visible assignments and dynamic defaults before
removal. DevStack checks active runs, Paperclip revokes the connection.
The provider's stored content is not explicitly purged by this action.

The pinned Native driver accepts **managed OpenAI subscriptions for Codex**.
API keys, custom routing, connection pools and other harnesses cannot be
selected for Native in this panel. Provider defaults and audience changes
remain in Paperclip. No fallback to paid inference or Local execution occurs.

## Create and manage agents

1. In **Agenci → Dodaj agenta**, check the organization and profile. Enter
   a name, role, optional title and manager. Roles come from the pinned
   request schema. Managers come from that company's roster.
2. For Codex select an active subscription and search the live Runner model
   catalogue. Reuse an eligible shared account for each agent. Add a missing
   connection in the nested dialog. Resume the form after sign-in.
3. Verify **DevStack Native**. A usable target needs the enrolled plugin,
   open local gate, matching configuration and scoped Codex Runner support.
   Local models use the existing **Process** channel and Local environment.
   Register a [launcher](LOCAL-AI.md#asus-launcher) and choose **Dodaj do
   Paperclip** to prefill the form. Confirming a hire starts no model.
4. Optionally enter Codex instructions and a monthly budget in cents. The
   pinned setup uses on-demand wakeups with the timer disabled. It exposes
   no Runner reasoning-level choices for this profile. Paperclip applies
   role skills, permissions and interaction defaults. There is no custom
   command, isolation override or project assignment in this form.
5. Review the summary and confirm once. The agent may become the first
   primary agent. If approval is required, review **Zatwierdź zatrudnienie**
   separately. Only an unambiguous owner-requested pending hire is eligible.
   Paperclip controls preparation and verification. A ready lifecycle says
   the agent qualified. A failed last run can coexist with readiness.

Use the menu on an owner's Codex agent to edit basic fields or change the
model and connection with a checked runtime update. The basic edit checks
the configuration revision. A model change can preserve **Your default**.
Approval checks the pending request against the reviewed configuration. Paperclip can recheck
readiness. Use **Ponów kwalifikację** only for a failed preparation or
verification. This sends an ordinary lifecycle retry. Forced requalification
requires operator drain, revision checks and the verified Runner digest.
A standalone runner probe cannot replace that procedure. Pause can cancel
active work. Resume may admit queued work. Deletion requires a paused or
terminated owned agent, no lifecycle error and a separate confirmation.

For a failed task see [Native Retry](#native-retry). **Hide this task**
only changes visibility in Paperclip.

## Other Paperclip adapters

In **Agenci → Dodaj agenta** select a profile from the active adapter
inventory. The panel supports held setups for Claude, Gemini, Grok, Kimi,
Cursor, OpenCode, Pi and Codex Local when available. Model lists come
from the chosen adapter. Paperclip may use its own discovery tool during
this read. A legacy setup can omit the model if discovery reports none.
For an adapter available only through Paperclip Runner, the panel requires
an explicit model and an active compatible Runner. Claude, Grok and Pi use
their ACPX profiles. OpenCode uses its own provider. A failed read needs
a refresh. Command, gateway and custom adapter configurations
stay in Paperclip. Local llama.cpp models use the Process flow.

For **Claude**, select **Subskrypcja** and an accessible personal or
shared Anthropic connection. **Dodaj połączenie** opens the same official
Paperclip authorization flow as Codex, with Anthropic as the provider.
Select **API Key** to use an eligible key explicitly. Switching adapters
clears the previous model and connection. Switching methods clears the
account. Check scope and audience for each agent. Duplicate names with
the same scope and method require renaming.

**Zapisz szkic** creates a real paused setup in Paperclip. It has no
assigned environment, interval or wake-on-demand. It can hold a connection
reference without installing credentials. The account will be checked by
Paperclip at hire. Review the saved agent via **Otwórz szkic w Paperclip**.
Check isolation, connection, title, instructions and budget before admitting
work. The pinned external wizard sends zero budget at hire. Verify the
limit again after hiring. This path does not call hire, qualify the
adapter or run it on the local host. The current Native credential
contract accepts only the managed Codex subscription profile.

## Finish an existing agent draft

Close other draft editors first. Select the organization and open
**Agenci → … → Dokończ konfigurację** on the saved draft. Verify role,
model and subscription before confirming. The existing binding takes
precedence. **Your default** retains the responsible user's dynamic
selection. Without a binding choose an available subscription. A saved
Codex Runner configuration with the timer disabled and a matching explicit
or inherited Native environment is required. A name-only draft, custom
launch settings and ambiguous connections require attention in Paperclip.

New Codex creation first submits a paused owner draft with a generated
`setupId`, reads it back and calls the same hire routine as this menu with
`setupAgentId`. There is no wizard `test-environment` request. The server
serializes hires for that ID but provides no atomic draft revision condition.
The final read reduces the risk from concurrent edits. A changed preview
requires another review.

After a timeout, lost response, panel closure or restart, refresh the
original organization. The panel rereads state up to three times after
uncertain operations. It never replays creation, hire or removal. Look for
the original agent and any pending approval before considering a new write.
For a remaining Codex draft, use its menu. When **Sprawdź zapis agenta**
shows the saved draft, use **Dokończ konfigurację** directly to retain
the instructions in memory. Copy them before **Wróć do listy** if needed.
Custom instructions are sent with the hire and may be absent from an
interrupted draft. Verify them in Paperclip.
If an approval is missing, verify the original ID and configuration before
operator recovery. See [uncertain Qwen hires](#unconfirmed-qwen-hires).

## API and update checks

The password-bound DevStack session, exact panel origin, JSON and CSRF are
required for `POST /api/paperclip/admin/panel`. The finite command list
is enforced by PHP and the daemon. Board credentials stay in the protected
client. Secret input is excluded from the notice journal. There is no
persistent local copy of the organization or agent catalogue. Existing
`/admin/projects`, `/admin/organizations` and `/admin/agent-setup` retain the
challenge, local enrollment and draft workflows under `/api/paperclip`.

| Purpose | Paperclip paths under `/api` |
| --- | --- |
| Version and owner | GET health, openapi.json, cli-auth/me and instance/settings. POST cli-auth/challenges. |
| Companies | GET companies?scope=accessible, companies/stats and companies/:companyId. POST companies, PATCH companies/:companyId, POST companies/:companyId/archive. |
| Connections | GET companies/:companyId/tools/gallery, ai-connections and ai-connections/:connectionId/active-runs within the same company. POST company ai-connections for keys. PATCH or DELETE tool-connections/:connectionId. Paperclip owns apps/connect and its local login attempts, checks and completion. |
| Configuration | GET adapters scoped to the company and environment, adapters/paperclip_runner/config-schema, company environments and adapters/:type/models. The Native Runner query uses provider=codex. |
| Roster | GET and POST companies/:companyId/agents. POST companies/:companyId/agent-hires. GET agents/:id/configuration. GET, PATCH or DELETE agents/:id. |
| Lifecycle | GET company approvals?status=pending. POST approvals/:id/approve, agents/:id/pause, resume or lifecycle/retry. No task Retry or qualify-runner call. |
| Work | GET companies/:companyId/heartbeat-runs?limit=100&summary=true. Local history retains its existing bound. Company and agent filters and elapsed times require an exact run match in those 100 results. |

Before upgrading, keep the previous verified packages, back up data and
compare the [contract map](PAPERCLIP-ADMIN-PLAN.md) against the candidate
source. Save the candidate's public OpenAPI JSON and check from the Core
source directory with the following command.

```sh
PYTHONPATH=daemon python3 -B -c 'import json,sys,paperclip_panel as p
groups, roles = p.inspect_contract(json.load(open(sys.argv[1])))
print(groups, roles)
sys.exit(set(groups) != set(p.ROUTES))' /path/to/openapi.json
```

Check route permissions, response redaction, lifecycle transitions, the
adapter inventory and provider gallery independently. Recompute signatures
only after reviewing those changes. Read checks cache the matching route and
commit for at most 60 seconds. Panel writes recheck the contract. A mismatch
blocks the affected commands. Local Stop, block and withdrawal remain separate.
Oversized catalogue projections are refused at the existing control socket
limit. Verify the pinned Core inventory and rollback before any rollout.

Run `python3 -B tests/paperclip-panel-api.py --disposable` only against a
dedicated isolated local_trusted Paperclip at 127.0.0.1 port 19347 with its
own database, disabled scheduler and no credentials. It writes synthetic
drafts and pending hires. It also checks held setups in a second company
and stores random, nonfunctional subscription references in two Claude
drafts. The browser scripts `paperclip-admin-browser.py`
and `paperclip-panel-contract-browser.py` in `frontend/tests` use Playwright
and intercepted replies. Repeat the shared-account scenario on an authorized
Native installation before declaring acceptance.

## Read and exact Stop

Open **Rozszerzenia → Paperclip → Przegląd** for the execution connection,
observed channel count, local block and active runs. Select **Historia**
for previous receipts. Process activity alone does not confirm Native. Unknown capacity is
shown as a dash. Use the individual project for access decisions.

**Aktywne wykonania / kanały** showing **0 / 2** means Core confirmed
zero active local Paperclip executions and recently observed both native
Runner channels. The numerator counts entries in the active list, including
any Qwen Process session. The denominator counts native channels only.
Check the separate llama.cpp inference slot in **llama.cpp**. The counter says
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
Organizacje** in DevStack. Match the name and prefix, click
**Podłącz do Native** and confirm. Refresh the list after an uncertain result. Test
the provider in Paperclip. Enrollment allows Native qualification and Chat
in the empty workspace. It does not sign in, activate an agent, change the
CEO wizard, create a task or grant access to any project.

**Odłącz od Native** withdraws manual enrollment and preserves the organization and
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

Only the local administrator can submit the [Process action](LOCAL-AI.md#add-a-local-model-to-an-organization).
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
to `paperclip_projects.digest([company_id, model_key])` for a registered model
or `paperclip_projects.digest(company_id)` for legacy Qwen. Preserve the evidence. A new
hire requires another explicit confirmation in DevStack.


### Native Retry

Paperclip owns the retry decision, attempt ID, prior run, workspace and
project authorization. The Beta 1 provider declares `freshWorkspaceVersion`
1 in the registered manifest and driver description. Existing installations
need the [provider upgrade](UPGRADING.md#native-provider-for-beta-1).

Check the failed run and any prior writes, then use **Retry** once. A
fresh attempt uses a new private copy of the current registered checkout,
including uncommitted changes. A Git repository is optional. The previous
checkout is retained. The copy is under the protected
`/var/lib/devstack/paperclip-fresh/<attempt-id>/checkout` directory. Only
the authenticated workspace owner with the same project binding can use
it for continuation. It is never merged into the primary checkout
automatically. Review and reconcile changes separately. A later fresh
attempt seeds from the registered project again.

The normal executor, grant, service selection, isolation and exact Stop
apply. Stop can interrupt copying. Incomplete copies cannot be resumed.
The provider refuses recovery archives, unbound projects, unsupported
nodes, links outside the tree, insufficient free space, over 65,536 tree
entries or over 2 GiB of files. The 15-second start window includes copy
and service setup. A slow or large checkout can still time out within
those size limits. A failed start can trigger Paperclip recovery attempts.
Check the run history before acting. To stop the task as well as a single
execution, use the task controls in Paperclip and confirm Stop in DevStack.
Keep the protected copies and receipts with project backups. They are retained
until reviewed manually. A fresh directory does not roll back a database,
mail, network operations or changes already made by an earlier execution.
Check those effects before requesting Retry. A repeated submission for the
same run cannot start a second worker.
