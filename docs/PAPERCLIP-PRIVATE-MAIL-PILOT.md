# Fixed Paperclip private inbox pilot

**Historical PC-01 fixture.** The issue allowlist and local mail prerequisite
below apply to the pilot. For current projects see [private session mail](PAPERCLIP-ADMIN.md#browser-and-private-mail-for-the-native-developer).

This workload uses the installed Mailpit binary and the existing per-session
capture command. The protected stock Process policy selects disposable tasks
with `mail_issue_ids`. The selection defaults empty. A run requires the exact
verified task and managed mapping, an enrolled project with local mail enabled,
an exact `private_mail` Developer grant, and explicit project consent.

The existing root `set-paperclip-project-cap` command takes the local project,
expected revision, `developer` and `--services private_mail`. The service
argument replaces the whole allowlist. Use `--services browser,private_mail`
to consent to both services, `--services browser` to withdraw mail and retain
browser consent, or `--services ''` to withdraw all services. Withdrawal fences
pending releases and confirms the drain of the affected service grant. An
interrupted service-only change uses the same explicit root recovery command.

After release, the worker starts one Mailpit instance in its read-only checkout
sandbox with a fresh loopback namespace and in-memory inbox. It sends one
synthetic message to a reserved `.invalid` address via local SMTP. It checks the
message ID, headers and body via the same capture's fixed raw-message GET. The
result carries only the verification outcome. The process has no relay, host
mailbox socket, mailbox administration command, or Paperclip credential. The
worker lifetime governs the capture process and its storage.

The disposable installed topic-fresh gate verifies the fixed capture, separate
network namespaces and unchanged messages in the runner and concurrent sibling
inboxes. It verifies denial without consent or the exact grant and at Read-only,
live Mailpit drain on withdrawal, and denial afterward. A separately granted
Chromium run then exercises the retained browser consent and Developer ceiling.

In the password-authenticated DevStack panel, choose the project's Developer
ceiling before changing inbox consent. The inbox and managed browser have
separate save and withdrawal controls. Each change sends the complete selection
with the last observed cap revision. The administrator operation accepts one
service change at a time. The other selection comes from the same revision.
A stale revision requires refreshing before retrying.

Availability is based on the protected task enrollment, registered checkout
and installed runtime. Saved consent and observed use have separate fields.
Active inbox use requires a live exact Paperclip worker, its current grant and
cap revision, the fixed capture receipt and a Mailpit process in that worker's
cgroup. Service withdrawal reports success only after the controller confirms
drain. If a service-only change cannot be confirmed, reload and retry the
offered action. A pending root change affecting both services requires the
existing root recovery command with the intended exact selection.
