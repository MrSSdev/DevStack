# Local llama.cpp in the DevStack panel

Open **Rozszerzenia → AI** in the installed dashboard. A host administrator can add the following member to the existing root-owned, mode-0600 `/etc/devstack/server.json`, preserving the installation settings. The numeric port must be the administrator’s chosen inference listener.

```json
"llama_cpp": {"host": "127.0.0.1", "port": 8080}
```

The daemon reads the setting again on discovery. Health and model discovery use two fixed GET requests. Ready requires a valid health response and a valid nonempty model inventory. An unreachable endpoint is offline, the documented 503 loading response is loading, and invalid or ambiguous replies are unknown. A browser or model cannot supply an endpoint, headers, proxy or redirect.

For slower models, the administrator can optionally add `chat_idle_timeout_seconds` and `chat_total_timeout_seconds` to the `llama_cpp` object. Both accept numbers greater than zero and at most 300. The defaults are 5 seconds of idle I/O and 30 seconds total per chat request. The total limit also applies when the server keeps sending bytes. The connection limit remains 2 seconds, and discovery retains its own default limits. Chat reports `io_timeout` or `deadline` depending on which limit expired.

Sign in with the configured DevStack administrator password to manage an assignment or request model work. An existing pre-upgrade login may need a fresh sign-in. Passwordless mode can display availability. Consent for passwordless framework installers does not apply to AI operations. The model has no panel identity or daemon socket.

## Project work

Choose an isolated, ready installer-managed Laravel/SQLite project, select a profile, and submit. The confirmed profile follows the installed controller receipt. The logical agent ID is fixed to `local-llama-cpp`; model IDs select inference only. The page and the installed CLI see the same session. A draft belongs to the exact confirmed session. A replacement resets the choice, even when the project and profile labels stay the same. The controller also checks the previous session ID on submission.

- **Brak dostępu** withdraws this agent’s permission for the selected project.
- **Tylko odczyt** supports bounded UTF-8 reads through the pinned, kernel-enforced RO checkout.
- **Deweloper** supports a project text read or edit, the project’s npm build, a PHP test run, and opening the assigned application in its managed Chromium. The existing Programmer session executes the tools after credential drop. Build and test scripts have the normal Developer profile inside that session. The browser tool starts Laravel on the private Programmer application port for the duration of the visit and uses the existing project HTTPS listener.

Choose a discovered model and enter a prompt. Text is available as the model streams. A response may request up to eight tools in one ordered batch. The adapter validates all names and arguments after a tool finish, `[DONE]`, and clean end of body. The executor consumes its one-shot grant when the batch starts. Its results appear in the panel. A later batch requires an explicit fresh assignment. Text-only responses can reuse an authorized grant. Responses stay in bounded daemon memory, with at most 16 recent sessions retained. Prompts, arguments and output are excluded from notification history.

The prompt field clears when the selected project or its assigned session changes, including a replacement session with the same profile. While a state read is unconfirmed, the panel blocks submission. If the same project and session return on the next successful read, the draft is available again.

**Anuluj odpowiedź** closes the displayed HTTP response by its response ID. A delayed cancellation for an earlier prompt cannot close a later stream on the same grant. Cancellation checks the live grant without initiating withdrawal. A failed lookup leaves explicit stop and revoke as separate administrator actions. **Zatrzymaj sesję** stops the exact registered session and **Brak dostępu** withdraws the assignment. During inference, the reader pins the existing boot-local permit. Withdrawal moves that permit, closes the affected reader and waits for cleanup. The reader also observes the original durable journal entry so a stop can close it if the boot filesystem becomes read-only. Completed calls must still match the original session, generation, project, profile, permit and checkout when dispatched. A replacement generation has its own receipt. After a reader timeout the controller keeps the withdrawal receipt and reports recovery required. A stop retry must match that receipt and confirm reader release before recording terminal cleanup. During the same host boot, missing, ambiguous or inconsistent reader evidence keeps any previously bound grant in recovery from the first observation, including periodic reconciliation. After a verified kernel boot change the controller can close the old session without its volatile receipt only after confirming the old session and browser units, cgroups, mounts, runtime directory and credentials are clear. A daemon restart retains the same kernel boot identity. During execution the controller also drains the registered unit and browser companion.

## Cloud acceptance and E2.4b

The installed runtime gate uses the synthetic loopback service and two owned projects on disposable Ubuntu 26.04. Its checks include real stream progress, protocol/transport errors, a Laravel edit, build, test and browser operation, refusal under the wrong scope, active and pending stop/revoke, late completion and sibling continuity. The installed panel gate exercises password login, passwordless refusal, confirmed assignments, session stop, withdrawal and PWA navigation in desktop and mobile Chromium. Each CI job records the exact checkout and reports the two gate outcomes separately.

For the later physical E2.4b acceptance, first establish which numeric loopback address and port in WSL reach the intended native Windows llama.cpp process with the workstation’s existing network configuration. Verify the server build, actual model inventory, and tool support before granting a disposable project. Repeat health, streaming, project work, stop and revoke on that setup. An unreachable configured peer stays offline. Keep the listener private. The cloud fixture proves client disconnect and DevStack session cleanup. Actual cessation of native inference requires observation on the model host.
