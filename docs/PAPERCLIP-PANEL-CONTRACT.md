# Paperclip panel acceptance contract

The [administrator API](PAPERCLIP-ADMIN.md) is shared by the Core monitor
and the project cards. Configuration belongs to the project. The monitor
keeps the existing `/#/extensions/local-ai` route for bookmarks. Qwen uses
`/#/extensions/qwen` with its [separate server controls](LOCAL-AI.md).

## Backend ownership

Extend the existing password-authenticated DevStack panel boundary in `backend/public/index.php` and the explicit RPC allowlist in `daemon/devstackd.py`. Route only the three typed operations below through the existing controller. Use the existing same-origin and CSRF checks for mutations and register them in the panel's notification policy. The Paperclip Process socket stays on its private admission path. Keep tokens, policy files, host paths, model details, and internal recovery diagnostics off the browser wire.

The controller owns one maximum cap per verified Paperclip integration and registered DevStack project. A new project starts at `none`. The integration starts with admissions disabled. `read-only` and `developer` map to the existing enforced RO and RW profiles. Every project workload must check the shared cap and its revision at final dispatch alongside the current checkout binding and exact grant. The native grant belongs to the project pair in the enrolled organization and environment. Paperclip selects the agent. A checkout-free Chat uses an empty sandbox and never selects a project grant.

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

The fixed local Paperclip link is navigation, not a health probe. The optional `integration.channel` value `recent` requires a confirmed idle inventory, open admission, a fresh owner heartbeat on the same invocation and a matching enrolled Core PID. It expires after 30 seconds on the boot clock. Suppress this hint on failed or ambiguous reads. Never derive permissions, session status or model availability from it. A verified running session attests the observed execution path, not availability for the next task or the readiness of Codex or Qwen. Suspend AI state reads while the tab is hidden. On return, fetch the current session list before offering Stop again. Display a confirmed empty run list as idle, even if connection and model readiness are unknown. Never turn an absent/failed/expired snapshot into idle, use local admission as proof of ready or disconnected, or add polling/qualification to populate these labels.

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

## Change a cap or stop a run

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
