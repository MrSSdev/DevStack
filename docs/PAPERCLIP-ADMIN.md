# Paperclip administrator API

The loopback DevStack panel uses its existing password-bound administrator session for both operations. Stop also requires the exact panel origin and a valid session CSRF token. The private worker socket and Process authentication remain independent of the panel.

## Read and exact Stop

`GET /api/paperclip/admin/state` reports `blocked` with reason `disabled` when the protected policy is absent and the controller confirms an empty run inventory. An idle configured integration, a changing invocation, and an unavailable observation report `unknown`. `verified` is scoped to an observed live model-free invocation for a mapped project. The protected worker output can report readiness only after the broker checks authenticated Paperclip run and task ownership and releases the private worker lease. The controller matches that readiness to the current run marker, systemd invocation, boot-local permit, live cgroup, and deadline. This observation describes the admitted run. Paperclip availability between runs and later changes to its board state require fresh evidence.

Only a confirmed inventory can contain active entries. An idle grant is absent from `active.runs`. A current entry carries the exact project, session, run and applicable Stop capability. Mapped local registrations carry a stable ID and slug, with `cap: null`, unknown effective access, and no writable profiles. `default_project_access: "none"` expresses the default admission requirement. Both model executors report `unknown` on this model-free runtime.

`POST /api/paperclip/admin/stop` accepts only `project_id`, `session_id`, and `run_id`. The installed controller checks the exact target again before settling. A confirmed response carries the original tuple and the protected receipt's actual outcome. The response may also contain the panel's standard `notification_id`. An exact historical receipt can confirm an earlier outcome while a successor on the same session is active. HTTP `409` reports a stale tuple and `503` reports unavailable or unconfirmed settlement. A confirmed Stop preserves any existing grant that the controller kept authorized.

## Enforcing a project ceiling

The remaining access operation needs a protected per-integration record keyed by the stable project registration. Default absent entries to `none` and use an opaque revision for changes. Apply the cap under the same registry and dispatch serialization used by the controller. Every Paperclip execution identity must check the current cap and revision at final dispatch alongside its exact grant and verified checkout binding. A grant issued through another operator path cannot confer broader Paperclip access.

Persist the lower cap or revoked revision before withdrawing superseded permissions. Fence admission and drain the affected project's exact runs and resources before confirming the change. Retain a recoverable checkpoint and keep admission fenced when cleanup is unconfirmed. Do the compare-and-set and freeze under controller locks, keep sibling projects independent, and reject stale revisions. The current per-agent grants do not by themselves implement this shared enforcement. The admin API advertises no profile, revoke-and-drain, service, or emergency Stop capability.
