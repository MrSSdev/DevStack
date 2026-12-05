# Local llama.cpp status and session controls

This development version disables direct chat in DevStack. The AI panel shows provider health and model inventory and lets administrators manage assignments and sessions. It has no model picker, prompt, response, or model tool controls. The former chat, response, and cancellation routes return HTTP 404 for authenticated requests with valid request credentials. The panel-facing daemon socket also rejects the corresponding operations.

Qwen remains a permanent Paperclip team member for simple changes. DevStack retains its llama.cpp adapter and the registered controller, tool interfaces, and session cleanup they use.

Open **Rozszerzenia → AI** in the installed dashboard. A host administrator can add the following member to the existing root-owned, mode-0600 `/etc/devstack/server.json`, preserving the installation settings. The numeric port must be the administrator’s chosen inference listener.

```json
"llama_cpp": {"host": "127.0.0.1", "port": 8080}
```

The daemon reads the setting again on discovery. Health and model discovery use two fixed GET requests. Ready requires a valid health response and a valid nonempty model inventory. An unreachable endpoint is offline, the documented 503 loading response is loading, and invalid or ambiguous replies are unknown. A browser or model cannot supply an endpoint, headers, proxy or redirect.

For slower models, the administrator can optionally add `chat_idle_timeout_seconds` and `chat_total_timeout_seconds` to the `llama_cpp` object. Both accept numbers greater than zero and at most 300. The defaults are 5 seconds of idle I/O and 30 seconds total per chat request. The total limit also applies when the server keeps sending bytes. The connection limit remains 2 seconds, and discovery retains its own default limits. Chat reports `io_timeout` or `deadline` depending on which limit expired.

Sign in with the configured DevStack administrator password to manage assignments and sessions. An existing pre-upgrade login may need a fresh sign-in. Passwordless mode can display availability. Consent for passwordless framework installers does not apply to AI operations. The model has no panel identity or daemon socket.

## Project work

Choose a supported managed agent and an isolated, ready installer-managed Laravel/SQLite project, then select a profile. The confirmed profile follows the installed controller receipt for that exact agent and project. The first supported agent is `local-llama-cpp`. Its assignment is available while the inference endpoint is offline. The page and the installed CLI see the same session. A replacement resets the profile form, even when the project and profile labels stay the same. The controller checks the previous session ID on submission.

- **Brak dostępu** withdraws this agent’s permission for the selected project.
- **Tylko odczyt** supports bounded UTF-8 reads through the pinned, kernel-enforced RO checkout.
- **Deweloper** supports a project text read or edit, the project’s npm build, and a PHP test run. The existing Programmer session executes the tools after credential drop. Build and test scripts have the normal Developer profile inside that session. With the managed browser enabled, the browser tool starts Laravel on the private Programmer application port for the duration of the visit and uses the existing project HTTPS listener.

New Developer assignments default to public dependency downloads and whichever of managed Chromium and private test mail are available for the project. The controller checks availability again when you submit. If a selected service has become unavailable, refresh the panel before retrying. A service omitted from the assignment requires a new assignment even after it becomes available. An existing grant keeps its service policy, and the panel shows any previously granted service that is currently unavailable. Saving a replacement grant includes only the services you can currently select.

Developer commands can run on a Core installation without DevStack Tools. If Tools is present, Developer workspace setup requires a valid, accessible publication. A broken or temporarily locked publication blocks new Developer assignments and Developer command setup. Existing grants keep their recorded profile. Read-only and revocation remain available.

The dependency relay allows anonymous public package retrieval, including GitHub distribution archives. Authenticated GitHub repository read, GitHub write, and external API access are unavailable. Mailpit runs with a session-private mailbox when the project has local mail enabled. Read-only sessions have no optional services.

## Internal adapter and session cleanup

The adapter can stream text and accepts up to eight tools in one ordered batch. It validates all names and arguments after a tool finish, `[DONE]`, and clean end of body. After the worker and its resources have been drained and the checkout and permission are still verified, further batches can use the same assignment. The adapter retains responses for up to 16 recent sessions in memory. Cancellation checks the live grant and the exact response ID. A delayed cancellation for an earlier request cannot close a later stream on the same grant. A failed lookup leaves stop and revoke available to the administrator.

**Zatrzymaj sesję** stops the exact registered session and **Brak dostępu** withdraws the assignment. During inference, the reader pins the existing boot-local permit. Withdrawal moves that permit, closes the affected reader and waits for cleanup. The reader also observes the original durable journal entry so a stop can close it if the boot filesystem becomes read-only. Completed calls must still match the original session, generation, project, profile, permit and checkout when dispatched. A replacement generation has its own receipt. After a reader timeout the controller keeps the withdrawal receipt and reports recovery required. A stop retry must match that receipt and confirm reader release before recording terminal cleanup. During the same host boot, missing, ambiguous or inconsistent reader evidence keeps any previously bound grant in recovery from the first observation, including periodic reconciliation. After a verified kernel boot change the controller can close the old session without its volatile receipt only after confirming the old session and browser units, cgroups, mounts, runtime directory and credentials are clear. A daemon restart retains the same kernel boot identity. During execution the controller also drains the registered unit and browser companion.

## Cloud acceptance and E2.4b

The installed runtime gate verifies that the retired HTTP and Unix RPC operations are refused without reaching inference or changing the granted project. On disposable Ubuntu 26.04, a private test process exercises the installed adapter against the synthetic loopback service and two owned projects. Its checks include real stream progress, protocol and transport errors, a Laravel edit, build, test and browser operation, refusal under the wrong scope, active and pending stop/revoke, late completion and sibling continuity. The installed panel gate exercises password login, passwordless refusal, confirmed assignments, session stop, withdrawal, absence of direct chat controls and requests, and PWA navigation in desktop and mobile Chromium. Each CI job records the exact checkout and reports the two gate outcomes separately.

The runtime gate also stages the exact chat-enabled base `893c7e8c7cf60934bec74e9a7b09ff659f3259bc` on its disposable runner. It verifies that the updater blocks a swap during the old grant, stops that grant, and updates to the exact CI checkout. The original authenticated HTTP client replays its earlier requests after the update. The test checks the preserved terminal receipt, refusal before the inference fixture receives a chat request, and successful grant, stop, and revoke from a fresh authenticated session. The installed Chromium gate then exercises the updated panel.

The existing ASUS installation is outside this development acceptance. Later physical E2.4b acceptance will require observing native inference and session cleanup on the model host.
