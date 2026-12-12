# Browser panel domain cutover (staged)

The only supported browser panel URLs are `https://devstack.local` and
`https://paperclip.local`. Do not publish a legacy browser alias or use it
as a launcher fallback. Project names stay on `.test`, independently of
the panel names. Paperclip's browser address is published only after
verified protected enrollment. This candidate stages the
DevStack browser vhost and exact browser origin handling. A fresh Core install
now provisions the DevStack browser vhost from the existing local CA, validates
its live HTTPS installation, and publishes it for the existing Windows task.
An ordinary Core update also provisions the browser for a stock, previously
unenrolled installation. It will not adopt or overwrite existing browser
files it cannot identify. Windows consumer changes point managed launches
at the exact canonical HTTPS address. Existing pins, installed PWAs and
previously delivered actions are not rewritten. Paperclip uses the separately
provisioned [protected browser route](../integrations/paperclip/browser-domain.md).

Windows v2 export publishes only the current verified panel names and
registered project domains, never the private Runner name. For an existing
Windows integration, prepare the matching Windows bundle before the first
Core cutover. The ordinary WSL updater queries the registered one-shot action
as the signed-in user and checks that its protected action points to the
versioned v2 payload. A legacy, unexpected or unreadable action on a known
Windows integration stops a current updater before launcher preparation.
The privileged deployment entry point repeats that check as the configured
developer before touching installed Core, including when a previous updater
is still executing after fetching the new code. That older updater can have
prepared a Windows launcher already; do not use it as the first step of
the cutover. Use the existing Windows migration from the verified bundle
when its prior task is present. If an integrated Windows installation lost
the task, restore its prior verified task first. Do not edit the Hosts block
or add a second task. This checks action compatibility, not the current
Windows account's task ownership or the effect of running it. The Windows
installer verifies ownership; confirm actual Windows resolution after
cutover. Native Linux skips the check. In WSL this first-cutover check
requires the standard Windows drive and interop to be readable. With no
detected DevStack Windows integration, an absent task does not require
installing one. An unavailable Windows drive or a query that cannot run is
not proof that integration is absent. CA
import stays separate and the existing one-shot task owns the managed
Hosts block. The Core helper restores the Runner's private Linux-only
`devstack.test` name to IPv4 loopback at service startup if needed,
without replacing an administrator's conflicting mapping. The old loopback
TLS listener keeps its certificate and exact private Runner transport.
Requests to the retired dashboard, browser API, manifest or static resources
do not reach the browser service.

An ordinary Core update of a fresh `.local` install captures the previously
verified, exact release inventory. While the existing Core update lock is
held, a v2 Windows Hosts task exits without changing the prior entries. The
updater disarms the previous publication before swapping code, while the
Windows task is fenced. Each receipt names the actual installed release-file
generation as well as its content, so an identical-SHA reinstall cannot
replay an inventory from a different installed generation. After
normal service and release checks, the updater re-verifies the same live
browser vhost against the installed successor, records that witness and asks
the existing one-shot task to reconcile only after unlocking. For a legacy
install, the updater reuses the fresh helper after the other Core checks:
it stages only the browser leaf and vhost, creates a protected rollback
record in the existing update backup, proves trusted HTTPS, then publishes
the witnessed browser name. Conflicting unmanaged browser files are left
unchanged. No migration runs on the explicitly selected historical baseline.

On automatic rollback, a previously enrolled browser is eligible again
only after the restored release answers its own trusted HTTPS witness. An
unconfirmed rollback does not publish an inventory from the failed release.
A failed first migration removes only its own unchanged browser files and
restores the exact prior owned manager configuration. It does not replace
the existing CA, private certificate or Runner location. An explicitly
selected historical baseline reverts its own old manager site; this is not
a browser fallback for an active canonical release. Leave this slice
unpromoted until installed update/rollback and Windows acceptance cover it.

When composing this with the native socket recovery change, keep its existing
order and scope: restart the Core helper and restore only a previously active
native socket on the supported deployment. During automatic rollback, release
the project lock before restarting the old helper and PHP, then keep the native
socket recovery separate from the browser's HTTPS witness. No Windows task
runs until the browser's decision is complete and the executor maintenance
lock is released. Hosted coverage checks the fresh browser, migration from the
legacy baseline, and unchanged native socket recovery. None of these checks
substitutes for an actual Windows browser/WSL acceptance run.

Part of the private Runner protocol still uses `devstack.test`: the
[Runner handoff](../daemon/paperclip_native_exec.py) resolves that name and
generates its WSS URL, and the [owner bridge](../daemon/paperclip_native_owner.py)
uses it as the TLS server name. Do not blanket-replace it with the browser name,
reuse the browser vhost for that private endpoint, or change the Runner trust
store. The staged browser vhost intentionally does not serve the Runner path.
The existing relative manifest and service worker remain usable on the new
browser origin; they do not carry local sessions or an installed PWA across
origins.

## Gate before changing launcher defaults

On a disposable Windows/WSL pair, publish the two canonical panel names
using the existing one-shot DevStack Hosts Event Sync task. Use leaves
from the existing CA with
the intended DNS names; verify both in Windows Edge with normal certificate
validation, authenticated sessions, and a working Paperclip WebSocket on its
matching origin. In the same installed candidate, confirm that the private
Runner still resolves its expected host and passes a projectless readiness
check over its original TLS identity. In particular, do not remove a managed
legacy entry before confirming the existing private Runner's Linux-side
resolution is independent of it. With an already-enrolled native Runner,
run the real resolver check and a projectless readiness check after a cold
WSL start while the old Windows alias stays absent. A listening socket
alone is not evidence that the Runner can perform its private handshake.
If the resolver or readiness fails, record the private Runner as unavailable;
the Core-only browser does not depend on enrolling a Runner. Do not send a
model task merely to verify the browser host cutover. In native WSL the exact
resolver contract is
`require_local_prp_name()` in the installed Runner helper: it must see only
IPv4 `127.0.0.1` for `devstack.test`, not a lookup forced with `--resolve` or
a Windows-only hosts/dns result. The subsequent projectless native readiness
probe must use the existing protected SNI and authenticated route. Hosted
Linux fixtures can verify the same code and browser TLS, not WSL resolver
behavior or the native authenticated route.

Keep the supported private Paperclip deployment and its host/origin policy;
do not infer its upstream from historical sample vhosts. The deployment's
protected Nginx template, allowed browser host, canonical browser/auth URL and
private local listener must agree before it is eligible for publication.
A local HTTPS probe is not proof of an exclusive loopback bind or of the
identity of the configured Paperclip instance. Verify both on the candidate.

Only after those checks retarget Windows launchers, direct widget URLs and
notifications. New notifications use exact HTTPS. The active widget targets only
a verified canonical PWA package and otherwise opens the same HTTPS destination;
it never calls the default protocol handler. Test actual Windows clicks and confirm
that the old browser route no longer opens a panel. Install the PWA from the
[new DevStack address](NOTIFICATIONS.md#install); do not rewrite or delete
manual shortcuts, site data or previously delivered notifications. The
existing systemd service, Windows task, project domains, and Runner protocol
remain independent of those user-facing defaults.

## Deliberate historical downgrade

This is not a browser fallback for the current release. The sealed historical
Core predates the v2 withdrawal protocol. The new Windows task therefore
treats a deferred, missing or old export as no authority to alter its managed
Hosts block; the Linux receipt withdrawal alone does not remove Windows rows.

An explicitly approved historical downgrade is a Linux-only recovery path;
automatic Windows panel-row withdrawal is not supported there. Record any
retained mappings as stale, do not add a legacy panel row, and do not treat
that path as a passed Windows domain cutover. The existing Hosts Event Sync
task reconciles its managed block again after installing and verifying a
canonical Core release. Ordinary updates and automatic rollback between
canonical releases still use the existing protected inventory and task.

The next normal Core upgrade may reuse its exact unchanged protected
canonical vhost and certificate only after a new successful HTTPS witness.
A partial, different, or unconfirmed site never authorizes publication.
