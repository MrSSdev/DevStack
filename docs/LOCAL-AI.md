# Qwen and the existing llama.cpp service

Open **Rozszerzenia → Qwen** with a password-authenticated administrator
session. The page has no prompt or assignment controls. Reading it never
starts a server. It reads health and model IDs over the existing loopback
transport. A loading response, unreachable peer, invalid reply and ready
model are distinct. Only valid `/slots` observations show activity. The
last confirmed time is local to the daemon process. The UI displays only
model basenames. Full IDs are used internally for requests.

The former direct DevStack chat is retired. For Qwen work, assign a task
in a [shared Paperclip project](PAPERCLIP-ADMIN.md#share-or-change-one-project).
Paperclip selects the agent. The existing project permit covers both Qwen
and native Codex. Changing the model grants no additional access.

## ASUS launcher

Keep the existing `llama_cpp` configuration, model and launcher. The ASUS
listener is `127.0.0.1:9931` with one slot. The Windows helper uses WSL
Interop as the configured developer for this fixed action. It checks both
launcher digests before starting, follows the launcher's child processes
and records the server PID and start time in memory. Different launchers
require review before use. The helper never installs software or edits
model settings. A daemon restart drops ownership. A manually started or
unrecognized process must be stopped in its own Windows console.

The helper accepts only the reviewed `C:\AI\launcher\Uruchom-LLM.cmd`
and `Start-LLM-Vulkan.ps1` pair. The PowerShell script reads the model,
vision projector and MTP draft from `C:\AI\models\Qwen3.8-27B`.
The server remains at `C:\AI\llama.cpp\llama-server.exe`. The Windows
script owns the model paths. If startup fails after moving files, check
the three GGUF files and compare both launcher files with the SHA-256
values in [the Core helper](../scripts/qwen-launcher.ps1). A change to
either script, including its encoding, can change its digest.

Stop requires the same process, executable, start time, sole loopback
listener and an idle slot. A running Process request excludes server
control. Use exact Stop in **Paperclip** for the invocation. Closing an HTTP
stream alone never proves that inference ended. If the slot cannot be
verified, check the server and retry cleanup before new work on that grant.
No cloud fallback exists.

## Paperclip Process adapter

The pinned native qualification requires the Codex provider, OpenAI
subscription and protected Runner identity. The stock Process adapter
receives a local agent JWT for a legacy run. It does not own a native
Runner lease. The optional Process binding below reuses the existing
PC-01 socket and registered executor. It leaves the native owners alone.

OpenCode and Pi can target a custom OpenAI-compatible endpoint. The pinned
Paperclip configuration builders accepted the local model in both cases.
For a plugin environment the execution target resolver returned no target
for `opencode_local` or `pi_local`. The shipped DevStack driver accepts only
`paperclip_runner` leases. Its preparation step rejected both OpenCode and
ACPX with Pi before launch. The project MCP tools select workspaces and
repositories but do not provide the registered file and test session.
Keep the existing project isolation. Pointing a local adapter at the
developer's checkout would bypass the controller.

The Process adapter handles individual assignments using the issue title
and description. It does not import agent instructions, follow-up comments,
connection instructions or conversation history. For a revision, provide
complete instructions in a new assignment. Automatic recovery and repair
attempts cannot replay the previous file edits. A fresh assignment, explicit
invocation or a Paperclip status change that resumes work can start a run.
Check the original issue, worktree and run before retrying. An interrupted
run may have already saved a change.

The [Tools 0.5.0 first installation](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
prepares the Process socket and service override. It never installs or starts
the Windows model. An existing installation that already has the confirmed
Qwen socket needs no change.

### Add Qwen to an organization

Create the organization in Paperclip first. Sign in to DevStack with the
administrator password, open **Rozszerzenia → Qwen → Dodaj Qwen w Paperclip**,
choose the organization by name and prefix, then use **Potwierdź dodanie**.
The enrolled Paperclip administrator must be an active owner of that
organization. Check **Otwórz Paperclip** for preparation status or a pending
approval. The pinned wizard marks Process unavailable and the import path
does not preserve its explicit Local selection. This single action calls
Paperclip's official agent hire endpoint with Local and the fixed wrapper
below. It leaves the instance default, projects and existing agents intact.
Paperclip applies its own internal permissions. Scheduled heartbeat is off.
Adding the agent does not start llama.cpp, assign a task or grant access.

Manage the agent and initiate work in Paperclip. Start the model separately
in DevStack when needed. If a request is interrupted, check agents and
approvals before retrying. An existing matching agent is recognized without
changing it. See [unconfirmed hires](PAPERCLIP-ADMIN.md#unconfirmed-qwen-hires)
if no result appears.

### Legacy installation and Process configuration

When migrating a legacy pilot, an administrator must first verify that the
previous disposable Process pilot is offline, its socket is unused and
Paperclip runs as the dedicated `paperclip-sdk-check` service user. During
the approved installation window use the shipped
`scripts/devstack-paperclip.socket` and `scripts/devstack-paperclip-instance.service`
as `devstack-paperclip.socket` and `devstack-paperclip@.service`. Apply
`scripts/paperclip-qwen-socket.conf` and `scripts/paperclip-qwen-service.conf`
as the respective systemd drop-ins. Reload the units, verify the effective
listener group and command and start only this socket. Keep the pilot
disabled. Rollback requires draining any Qwen invocation and restoring
the previous unit files and their state. The Core update itself does not
activate this optional socket or change system groups.

The pinned Paperclip release requires the **Process** adapter with the
agent's explicit **Local** environment. Keep DevStack Native as the
instance default. Importing an agent that inherits Native does not select
Local. The Process command runs as the dedicated Paperclip service with the
fixed command `/usr/bin/python3` and the following argument array.

```json
["-I", "-S", "/opt/devstack/daemon/paperclip_pc01.py", "qwen"]
```

Leave API authentication to Paperclip. Use an ordinary active project task
assigned to that agent. The controller checks the signed run through the
canonical API, agent configuration, assignment, company and mapped project.
The one existing project permit, its generation, service selection and
cap revision remain authoritative. The checkout receives bounded structured
tool requests over its private lease. The model and Paperclip credentials
stay outside the checkout. The adapter processes at most 16 responses,
with at most eight tools each, in a 15-minute invocation. It does not create
follow-up tasks. After local settlement it rechecks the assignment and
publishes the final text only to the same issue, verifying the comment's
run and author. It never marks an issue done based on a model response.

For a task created by a person without a review workflow, the adapter
submits one issue update with the comment and hands the result back to
that person in `in_review`. A separate QA task on the same project lets
Codex inspect the result after the Qwen run. A configured review stage
takes precedence. Paperclip may cancel the outgoing legacy run during
an agent-to-agent reassignment. Verify both the comment and the next
participant in Paperclip before taking further action. For an agent-created
task without a configured reviewer, the adapter only publishes a comment.
The team must decide how to proceed. No ambiguous update is retried.

Stop in DevStack settles a single execution. To withdraw a task as well,
cancel it in Paperclip. Revoke removes the project's access for all models.
After a model outage, start the local server explicitly, check its slot
and issue a fresh assignment. Do not rely on an automatic recovery run.

## Editing and acceptance

File content is written to an anonymous inode in the pinned directory.
Creation publishes with an exclusive link. Replacing an existing file
preserves ordinary permission bits, keeps hard-link siblings intact and
uses a short link/rename interval. Stop and revoke take the same lock as
publication before draining the worker. A handled failure removes only the
pinned staging inode. A hard kill between link and rename can still leave
a named file. The protected worker output at offset 4096 records its exact
parent, name and inode before linking. Recovery verifies absence in the
same registered checkout and refuses settlement on a leftover or changed
parent. Inspect that single entry before recovering, preserve unknown
files and never clean by pattern. The host controller never deletes a
project file. Stop cannot undo a completed publication.

The [Qwen acceptance record](https://github.com/MrSSdev/DevStack/issues/106)
links the [adapter checks](https://github.com/MrSSdev/DevStack/issues/223),
[interrupted creation and replacement](https://github.com/MrSSdev/DevStack/issues/224)
and [physical Qwen execution, Stop, revoke and restart](https://github.com/MrSSdev/DevStack/issues/225).
The latter requires confirmed worker and slot drain and stable files after
Stop. The [independent Codex review](https://github.com/MrSSdev/DevStack/issues/226)
used separate executions on the same shared project. A model-only call,
protocol fixture or browser test cannot establish those outcomes.
