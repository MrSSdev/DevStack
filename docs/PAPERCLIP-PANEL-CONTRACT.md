# Paperclip panel acceptance contract

The [administrator API](PAPERCLIP-ADMIN.md) is shared by the Core monitor
and the project cards. Configuration belongs to the project. The monitor
keeps the existing `/#/extensions/local-ai` route for bookmarks. Qwen uses
`/#/extensions/qwen` with its [separate server controls](LOCAL-AI.md).

## Backend ownership

The password-authenticated DevStack panel uses `backend/public/index.php`
and the explicit RPC allowlist in `daemon/devstackd.py`. Mutations require
the existing origin and CSRF checks. The Paperclip Process socket stays on
its private admission path. Keep credentials, policy files, host paths and
internal recovery diagnostics out of panel responses.

The controller owns [one cap per registered project](PAPERCLIP-PROJECT-CAP.md).
A new project starts at `none`. The local admission gate has its own state.
`read-only` and `developer` map to the enforced RO and RW profiles. Every
project workload must check the shared cap and its revision at final dispatch
alongside the current checkout binding and exact grant. Paperclip selects
the agent. A checkout-free Chat never selects a project grant.

Keep operator settings and observed state separate. Project cap settings describe the maximum the operator allowed. Effective access describes what the controller can currently substantiate. Provisioning and enabling the integration stay with the trusted operator. Integration verification requires fresh backend evidence of the named private Paperclip identity and admission path. Policy presence, an active socket, a model inventory, and the last successful run are insufficient evidence. Verification of an execution remains scoped to its run.

## Read current state

The browser accepts success from the Paperclip admin routes only with the response's own `ok: true` and object `result` fields. `GET /api/paperclip/admin/state` returns the following fields in `result`:

| Field | Meaning |
| --- | --- |
| `integration` | `{state: "blocked" | "unknown" | "verified"}`. `blocked` means an authoritative refusal such as disabled admissions. `unknown` means an absent, expired, or failed observation. `verified` requires current trusted evidence. |
| `projects[]` | `{project_id, name, cap, access, set_cap_profiles}` for registered local projects in the approved scope. IDs are stable registration IDs. |
| `projects[].cap` | `{profile, revision}` for a known setting, including the default `none`, or `null` if the setting could not be read. `revision` is opaque. A replacement gets a fresh value, including when the profile returns to a previous value. |
| `projects[].access` | `{state: "confirmed", profile}` for an observed effective cap, or `{state: "unknown" | "recovery_required"}`. A failed or unavailable read has no effective profile. An empty run list says nothing about the cap. |
| `projects[].set_cap_profiles` | The exact profile changes the backend can enforce for that row now. Each item is `none`, `read-only`, or `developer`. An empty array disables writes. A blocked integration may still advertise `none` when revocation is available. |
| `active` | `{state: "confirmed", runs: […]}` or `{state: "unknown"}`. Only a confirmed empty array means no active runs. A run is `{project_id, session_id, run_id, state, can_stop}`, with `state` one of `starting`, `running`, `stopping`, or `recovery_required`. |

The fixed local Paperclip link opens the panel. The optional
`integration.channel` value `recent` requires a confirmed idle inventory,
open admission, fresh owner heartbeats on their current invocations and a
matching enrolled Core PID. The observations expire after 30 seconds on
the boot clock. `integration.channels` reports one or two confirmed native
channels. Omit the count if any required channel is unconfirmed. Never
derive permissions, session status, queue depth or model readiness from it.

Suspend monitor reads while the tab is hidden. On return, fetch the current
session list before offering Stop again. Only a confirmed empty run list
means idle. A missing, failed or expired observation remains unknown.
An open local gate by itself says nothing about connectivity.

A run may include its requested `profile` (`developer` or `read-only`) and `executor: "native_runner"` for a verified native invocation. These are display hints only. Never infer them from the current project ceiling or a previous run. Missing or unsupported hints leave exact Stop available. A native invocation alone does not verify model-free execution or readiness for another task.

Chat has an explicit null project ID in the active view, history and Stop request. It can only have a read-only executor. It never contributes to a project's effective access or service indicators. The native owner records an authenticated Runner welcome for the current run. An allocated process alone cannot confirm a native session.

The controller derives active invocations from the bound Paperclip run marker and verified executor lifecycle. A grant in `authorized` state can be idle. An admission lookup that returns no grant during an active invocation is insufficient for building this snapshot. Display the current effective profile independently of the operator's draft. A missing snapshot, passwordless refusal, or unknown row cannot be used to synthesize either a grant or a `none` confirmation.

## Read session history

The authenticated administrator explicitly opens history using
`GET /api/paperclip/admin/state?view=history`. The active view remains the
default and its polls never scan the replay ledger. History selects up to
20 recent nonempty run records by file modification time and shows confirmed
settlements once their active marker has gone. This timestamp describes the
local record. It does not measure task duration. A matching recovery marker
takes priority over older evidence and never enables a historical Stop.

The response exposes only local project, session and run IDs, profile,
technical outcome and the timestamp for confirmed cleanup. A failed or
inconsistent read displays unknown. The authoritative task result stays in
Paperclip. Local Stop, lease completion and cleanup cannot establish task
success or failure. Viewing history never expires an entry or releases a grant.

## Project cards and local controls

The [sharing form](PAPERCLIP-ADMIN.md#share-or-change-one-project) uses
`GET /api/paperclip/admin/projects` for the directory, supported services,
saved selection and grant. The installer accepts the same choice at creation.
For an existing project, one `POST` to that route requests `share`, `revoke`
or `unlink`. The monitor keeps project configuration out of the session list.
It uses [maintenance](PAPERCLIP-ADMIN.md#maintenance-and-emergency-stop)
for the local block and the exact Stop route below for a single execution.

The project response separates `cap`, `gate` and `grant`. A permit can
change between `inactive` and `authorized` while the configuration
`revision` stays the same. Render the latest accepted grant observation.
Treat an expired observation as `unknown`. Neither the saved cap nor the
channel count can prove that a permit exists.

The project card checks again while visible, on return to the tab and
after cancelling an edit. Preserve an open draft while its old grant
indication expires. A read never activates a grant. For regression coverage,
simulate permit loss and restoration with the same revision, check the
badge and expanded status, and verify that no mutation was submitted.
This tests presentation separately from [controller recovery](PAPERCLIP-PROJECT-CAP.md#restart-checks).

## Lower-level cap and Stop routes

- `POST /api/paperclip/admin/access` takes `{project_id, profile, previous_revision}`. The backend compares the revision and checks the advertised capability again under its controller locks. `profile: "none"` revokes this integration's access to the project. Revocation and downgrade fence further admission with the old cap before draining its affected runs and resources. Confirm success only after verifying drain, with `{state: "confirmed", project_id, cap: {profile, revision}, drain: "confirmed"}`. A change that requires no drain uses `drain: "not_required"`. On unconfirmed cleanup, return an error and expose `recovery_required` on refresh while the old access stays fenced. A replaced or stale revision must fail without changing the cap. Leave other projects alone.
- `POST /api/paperclip/admin/stop` takes `{project_id, session_id, run_id}`. This is the panel wrapper around the existing exact-run stop and settlement, with a server-side project scope check. A grant can keep the same session ID across successive runs. Capture and confirm the exact session and run pair, and require `{settlement: "confirmed", project_id, session_id, run_id, outcome}` for the requested pair before reporting its actual outcome. A valid historical receipt is confined to its run. If a successor appears or the row loses Stop capability before confirmation, dismiss the dialog and refresh. If it appears after the request, apply feedback to the old run only. Confirmed Stop leaves the project cap in place.

Use `409` for stale or replaced targets, `403` for authorization denial, and `503` for unavailable observations or an operation without confirmed cleanup. Keep submitted versus confirmed state distinct and refresh after mutation or conflict. Discard obsolete read results, including a response for a request issued before the latest mutation. The browser cannot authorize either action and must respect the capabilities in the latest accepted snapshot. Keep the existing retired chat routes rejected at both the panel and daemon RPC boundaries.

The panel expires accepted observations after five seconds and aborts reads that take ten seconds. Expiry clears stale capabilities and dismisses a stale Stop confirmation without submitting it. The backend still makes the final authorization decision for the exact tuple.

## Browser acceptance

Run `frontend/tests/paperclip-panel-contract-browser.py --origin URL` against
the candidate. Controlled replies exercise the two themes, touch at 320 and
390 pixels, optional creation, an explicit link, one service submission, the
emergency control after Tools removal and the Qwen busy state. The independent
monitor checks cover keyboard use, replacement, exact and parallel Stop,
stale reads, visibility changes and account recovery. The installed Process
pilot continues to exercise its original controller routes over HTTPS.
Use the real service for deployment acceptance. A browser fixture alone
cannot prove an execution or a physical slot drain.
