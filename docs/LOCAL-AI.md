# Local models in llama.cpp

Use **Rozszerzenia → llama.cpp** in a password-authenticated administrator
session. The existing bookmark and API still use `qwen`. Opening the page
only reads the server and launcher inventory. Status is based on health,
model IDs and valid slot observations from the configured loopback server.
The last confirmed availability time is local to the daemon process.

## ASUS launcher

1. Place a trusted Windows launcher in `C:\AI\launcher`. Keep your model,
   GGUF files and settings on Windows. The launcher must run
   `C:\AI\llama.cpp\llama-server.exe` on `127.0.0.1:9931` with one slot.
   Use a direct CMD invocation or Windows PowerShell with a literal
   `-File "%~dp0Start.ps1"` or `-File "%~dp0..\configs\Example.ps1"`.
   Keep the child in the foreground. Detached launchers and pwsh are
   unsupported. Review everything the scripts call before starting.
2. Open **Dodaj launcher**. Drag the CMD into the dialog, choose a file
   or select a detected launcher. The browser matches the name and SHA-256 locally.
   It sends no contents, arbitrary path or command. Source files are
   limited to 64 KiB each. Discovery suggests a literal model ID, alias
   or GGUF filename without executing the script. Check or correct the
   display name and exact llama.cpp model ID, then choose **Dodaj do listy**.
3. **Uruchom** starts the selected launcher as the configured Windows
   developer through WSL. Only one server can run. Check its reported
   model before assigning work. If startup cannot be confirmed, check
   the Windows console before trying again. If you close CMD during
   loading, the panel rechecks Windows after an unsuccessful HTTP probe.
   Once both the process and listener are gone, Start becomes available
   without a page reload or a second launch. A restart of the daemon
   drops process ownership. Stop an unrecognized server in Windows.
4. **Usuń wpis** forgets the registration. It leaves files, active
   processes, agents and project access unchanged. A change to the CMD
   or referenced PS1 invalidates the saved revision. Review the files,
   remove the old entry and add it again. The private catalogue of up
   to 32 entries survives Core updates. It is never seeded by Core.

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

### Conversation and task continuity

Select the same agent in Paperclip **Chat** for conversation or assign an
issue in a shared project for work with files. Chat uses the same empty
read-only sandbox as Codex. The local model receives no project tools.
Start the selected model first and wait for one idle slot. Changing the
agent, project or service selection requires an explicit operation outside
the model. An ordinary projectless task is refused with a DevStack notice.

For each authenticated invocation, Core reads the current assignment,
role, capabilities, managed entry instructions and thread from Paperclip
using the signed run identity. It never follows an instructions path on
the host. A managed bundle must expose its entry through the Paperclip API.
Connection settings and additional linked files are outside this scope.

Core reads the latest 24 comments, the wake comment and the available
continuation summary. It gives priority to the current request and the
agent's last reply. Other agents' feedback stays in the same issue. Deleted,
quarantined and fast-response receipts are excluded. History stops at
a project change, the recent activity boundary or the current Chat session
boundary after `/new`. The current Chat generation must match the run.
A restart rebuilds this view from Paperclip. There is no separate chat
store, model session file or cross-task memory.

The per-slot llama.cpp context limit controls the prompt budget. Core
reserves generation space, caps input at 60 KiB, clips long text and
removes whole older tool exchanges. The answer records tool names and
counts. If a batch consisting entirely of reads fails, the agent receives
no file contents from that batch. It can give one final answer without
tools. The footer marks those reads unavailable. A failed batch that
includes another operation stops the run. Recover unpublished changes by inspecting the current
checkout and run state. An interrupted tool may already have saved a file.
Automatic repair runs, Process task Retry and unsupported decision wakes
cannot replay earlier edits. Send a new comment or assign the issue again
in Paperclip. Native Retry has a [separate contract](PAPERCLIP-ADMIN.md#native-retry).

The [Tools 0.5.0 first installation](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
prepares the Process socket and service override. It never installs or starts
the Windows model. An existing installation that already has the confirmed
Qwen socket needs no change.

### Add a local model to an organization

Select **Dodaj do Paperclip** beside the model. The Paperclip agent
form opens with the Process profile and name filled in. Select an active
organization that you own, edit the name if needed and review Local,
the model ID and the general role. Only the final confirmation requests
a hire. Check for pending approval or preparation in Paperclip. This
action starts no server or task and grants no project access.

The existing single project permit covers Native and Process. DevStack
uses the fixed wrapper below with an extra SHA-256 of the model ID.
Before admission it checks that the current agent has that binding and
that llama.cpp reports exactly one matching model. For a full Windows
GGUF path, use the filename. A different model must be started separately.
Existing Qwen agents keep their original family check and argument list.
The panel recognizes an existing Process profile for the same model in
the same company. See [unconfirmed hires](PAPERCLIP-ADMIN.md#unconfirmed-qwen-hires)
before retrying an interrupted operation.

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
