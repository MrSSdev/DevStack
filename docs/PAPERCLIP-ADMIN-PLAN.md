# Paperclip administration plan and contract map

## Baseline before implementation

GitHub main 7facae3 and the checkout have identical trees. The reference host reports
Core 76011e9 (the next change, #325, documents #324). The running service
reported 89c6e38ad182962d6deb99f58580b822131316f2 at /api/health. Its
OpenAPI document matched buildOpenApiDocument() from the installed
2026.1207.0-d9afd1d package byte for byte (SHA-256
b355ed3a422e2eaa3a20d2c696461773f447b9f780c09d5c00efaa8255caf727).
The spec declares API 1.0.0, independent of the upstream commit.

| Source | Reuse and boundary |
| --- | --- |
| #302, #316, paperclip_projects.Board, panel_domains | Keep canonical TLS witness, CLI challenge, enrolled owner, protected token, Tools installation and project workflow. |
| #317, add_qwen | Use the same fixed Process configuration, Local listener and persistent pending marker. No command field. |
| #318, apps/connect | Use the official app gallery and sign-in UI, Local for authentication. Refresh connections on return. |
| #319, organizations | Preserve admission revisions, mappings, drain checks and offline manual detach. |
| #320, paperclip_agent_setup | Share the owner draft, binding, approval, hire and readback checks. Add an explicit setupId creation before that flow. |
| #321–325 | Preserve predecessor inventories, scoped CI, projectless refusal and exact Stop. |
| LocalAiView, AgentSessions, ui, ai-panel | Reuse Tools cards, native selects, combobox, dialogs, alert dialog, badges, notices, polling and Stop focus handling. |

## Sequence

1. Check the subset of OpenAPI used by each operation. Bound the larger
   spec and gallery separately. Keep the existing PHP session, origin,
   CSRF, local notification policy and a finite RPC contract. Expose only
   projections of remote rows.
2. Combine the company directory and statistics with local enrollment in
   one selector. Create or edit name and description. Prefer archive over
   permanent company deletion. Archive can pause agents and cancel work.
3. Read tools/gallery and ai-connections, including grant scope. Only
   Paperclip handles sign-in. Check access again on connection changes.
4. Implement one five-step form. Check the Runner schema and models,
   active membership, environment, grant, manager and company policy.
   POST agents with setupId creates a paused owner draft, even when board
   approval is required. Re-read it, then use #320 with setupAgentId.
   Direct hires lack this stable draft recovery point. Do not call
   test-environment or override approval. Treat lost replies as reads only.
5. Offer revision-checked edits, lifecycle actions and the original draft
   confirmation on the roster. The forced Runner requalification contract
   requires operator drain and a Runner digest. Only ordinary lifecycle
   retries belong in day-to-day administration. Keep project controls separate.
6. Verify with backend and browser tests, visual inspection, independent
   review, and separately authorized hardware acceptance. Record evidence
   and remaining limitations in both repositories.
