# Fixed Paperclip browser pilot

**Historical PC-01 fixture.** The single-service controls below belong
to this pilot. For current projects use the [Tools card](PAPERCLIP-ADMIN.md#share-or-change-one-project).

The accepted project-cap record can hold an explicit browser-only service
selection. Existing, replaced and newly created scopes default to no
services. A Developer cap is required for the browser. The private root
controller accepts `--services browser` or `--services ''` on the existing
`set-paperclip-project-cap` command. Both use the same project, expected
revision, durable intent, and authenticated integration binding. Switching
browser consent off revokes affected browser-only grants and confirms both
worker and companion cleanup while keeping the Developer ceiling. Other
grants can continue under the same checkout policy. The panel has no new
service control. During recovery of an interrupted service-only change,
the panel shows recovery required and offers no profile retry. Repeat the
exact root controller command with its explicit `--services` selection.

The protected stock Process configuration can list exact fixture issue IDs
in `browser_issue_ids`. Omission selects no browser workload. That list only
selects the fixed operation. It cannot authorize browser access. The
authenticated run needs both the explicit cap and an exact existing Developer
grant whose entire service selection is `browser`. At launch the worker
requires the supported installed Chromium and existing isolated browser
companion. At release the broker checks the exact protected grant, cap
revision, task ownership, companion and deadline under the existing lease.

The worker reads the literal synthetic fixture `public/paperclip-browser.html`
from a read-only view of the registered Laravel checkout. It serves only the
expected static bytes and accepts only the fixed root page and synthetic
title in Chromium. The Laravel application and project credentials are not
used. The worker receives no provider credentials or arbitrary target. The
browser socket stays inside the isolated worker and companion. The fixture
companion accepts only the fixed homepage operation and sends only a `GET`
to that page. The private namespace has no package relay or mailbox.
Ordinary checkout browsing uses the existing path.

The hosted topic-fresh PC-01 gate installs the supported browser and tools.
It requires the exact title proof, separately verified worker and companion
drain on Stop and browser withdrawal, rejection of missing consent, missing
grant service and Read-only authority, and no browser work after withdrawal.
It also cancels a run after Chromium opens the harmless fixture and before
its delayed readiness marker. The test records Paperclip cancellation and
independently verifies both cgroups drained and DevStack settled the exact
run as stopped. The other installed legs retain the no-services reference.
