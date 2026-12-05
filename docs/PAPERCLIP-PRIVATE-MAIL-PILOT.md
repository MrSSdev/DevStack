# Fixed Paperclip private inbox pilot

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
sandbox with a fresh loopback namespace and temporary inbox. It sends one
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
