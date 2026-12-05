# Paperclip administrator API

The loopback DevStack panel uses its existing password-bound administrator session for both operations. Stop also requires the exact panel origin and a valid session CSRF token. The private worker socket and Process authentication remain independent of the panel.

## Read and exact Stop

`GET /api/paperclip/admin/state` reports `blocked` with reason `disabled` when the protected policy is absent and the controller confirms an empty run inventory. Idle and uncertain observations report `unknown`. A verified observation requires the live worker's readiness, systemd invocation, boot-local permit, cgroup and deadline. The controller must also confirm that the protected grant and worker marker match the current integration and project binding and that the marker's cap revision still allows the grant profile. Legacy markers can still identify exact Stop targets.

Only a confirmed inventory can contain active entries. An idle grant is absent from `active.runs`. A current entry carries the exact project, session, run and applicable Stop capability. Each eligible mapped registration shows its saved limit and opaque revision. Before publishing an effective profile, the panel rechecks the enrolled checkout binding with the controller's bounded verifier and resamples the exact worker under the final registry lock. A failed final proof leaves effective access unknown. The default cap is `none` and admission also requires a separate compatible grant. Both model executors report `unknown` on this model-free runtime.

`POST /api/paperclip/admin/stop` accepts only `project_id`, `session_id`, and `run_id`. The installed controller checks the exact target again before settling. A confirmed response carries the original tuple and the protected receipt's actual outcome. The response may also contain the panel's standard `notification_id`. An exact historical receipt can confirm an earlier outcome while a successor on the same session is active. HTTP `409` reports a stale tuple and `503` reports unavailable or unconfirmed settlement. A confirmed Stop preserves any existing grant that the controller kept authorized.

## Change a project cap

`POST /api/paperclip/admin/access` accepts exactly `project_id`, `profile`, and `previous_revision`. It uses the same administrator login, exact origin and CSRF boundary as Stop. The installed controller makes the compare-and-set decision and confirms drain when required. Its dedicated stale exit maps to HTTP `409`. Any unsettlement, unreadable controller response or invalid receipt maps to HTTP `503`. While a validated pending change fences admission, the panel exposes `recovery_required` and the controller's exact retry profile. A failed observation supplies no writable profiles.

Confirming an existing `none` cap rechecks withdrawal even if a managed grant was enrolled after the last revoke. The controller keeps the same revision and reports confirmed drain only after withdrawing any remaining managed grants and verifying cleanup. A project removed from the protected mapping is omitted from the panel. A root operator can use the protected cap read and exact controller command to narrow a previously enrolled project to `none` using its current revision. Malformed protected state requires local recovery before the controller can confirm that operation.

Service controls and emergency Stop remain unavailable. The [controller contract](PAPERCLIP-PROJECT-CAP.md) describes the protected binding, revision, and drain rules.
