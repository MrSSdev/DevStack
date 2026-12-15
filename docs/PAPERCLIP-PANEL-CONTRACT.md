# Paperclip panel acceptance contract

This draft defines the admin boundary and its frontend consumer, based on the [direct-chat removal in #103](https://github.com/MrSSdev/DevStack/pull/103), [protected grant lookup in #109](https://github.com/MrSSdev/DevStack/pull/109), and [private Qwen pilot in #111](https://github.com/MrSSdev/DevStack/pull/111).

The [coordinated backend draft #115](https://github.com/MrSSdev/DevStack/pull/115) implements the read and exact Stop subset. At that stage, project rows have `cap: null`, `access.state: "unknown"`, and `set_cap_profiles: []`. The frontend displays them without enabling cap edits. The proposed access mutation becomes available only when the controller can enforce the shared cap and advertises allowed edits for a known revision. Optional backend metadata such as `default_project_access` or executor inventory cannot establish a project's effective cap or integration verification.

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

The #111 pilot only admits its Developer fixture with an explicit empty service list. This contract has no add-on controls. A later addition needs a backend capability that verifies both enforceable selection and effective service state for the particular scope. Emergency integration Stop also has no control here. It would need an integration-wide fence against new admissions and verified drain of all affected workers, with recovery when the drain cannot be confirmed.

## Frontend handoff and acceptance

Keep `/#/extensions/local-ai`, `PanelRead`/`ReadNotice`, and `runOperation`. Use the verified integration status in place of the legacy model inventory on this page. Reuse the labeled project/profile fields in `frontend/src/components/ai-panel/project-access.tsx` with a single cap form per project. Reuse the `AlertDialog` in `frontend/src/components/ai-panel/agent-sessions.tsx`, keyed by session and run. For the Polish UI, use named regions **Integracja Paperclip**, **Dostęp do projektu**, and **Sesje agentów**. Use text statuses **Zablokowana**, **Stan nieznany**, and **Zweryfikowana**. Keep **Zapisany limit** and **Potwierdzony profil** distinct. The Stop dialog shows the exact session and run IDs and focuses **Anuluj**. Escape returns focus to a surviving opener. Confirming Stop returns focus to the stable sessions heading while the run list refreshes.

- `frontend/tests/local-ai-controls-browser.py --origin URL` exercises the #103 baseline in its own checkout. It checks 320px reflow, keyboard dialog behavior, stale session replacement and chat absence alongside the baseline authorization and recovery behavior.
- `frontend/tests/paperclip-panel-contract-browser.py --origin URL` exercises the frontend consumer in this draft at 320px and 360px. Its intercepted API replies cover the read/Stop-only subset and the future cap mutation contract. It checks malformed envelopes, expiry and retry during a hung refresh, keyboard focus after Stop, same-session successor runs, wrong Stop receipts, and revoke with unconfirmed cleanup followed by verified drain.
- On installed disposable Ubuntu, prove that the server enforces the default and shared cap for both registered workload identities. Exercise denied, RO and RW, no optional services, stale revision and stale exact stop, confirmed drain on downgrade/revoke, and no side effect on a sibling project. Keep the #103 upgrade/legacy-request regression and installed PWA checks. A passing browser fixture does not establish controller enforcement.
