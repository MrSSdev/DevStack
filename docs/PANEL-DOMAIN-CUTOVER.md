# Browser panel domain cutover (staged)

The target browser URLs are `https://devstack.local` and
`https://paperclip.local`. Project names stay on `.test`. This slice stages the
DevStack browser vhost and exact browser origin handling. A fresh Core install
now provisions the DevStack browser vhost from the existing local CA, validates
its live HTTPS installation, and publishes it for the existing Windows task.
An ordinary Core update also provisions the browser for a stock, previously
unenrolled installation. It will not adopt or overwrite existing browser
files it cannot identify. Paperclip publication and installed launchers
(Widgets, notifications and existing PWA ownership) are not retargeted.

The v2 export preserves `devstack.test` as a compatibility row. The original
certificate, site, private Runner route, and trust path are unchanged. Standard
Windows setup imports the public CA separately and leaves the Hosts file to
the already-supported, one-shot task. This is not a change to WSL's resolver,
and the Windows row does not establish that WSL itself resolves `devstack.test`.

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
never modifies the existing CA, legacy site, or private Runner listener.
An explicitly selected old baseline withdraws `.local` rather than claiming
the old Core supplies that browser. Until installed update/rollback and
Windows acceptance cover fresh-to-next, leave this slice unpromoted and
retain the legacy route.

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

On a disposable Windows/WSL pair, publish the aliases using the existing
one-shot DevStack Hosts Event Sync task. Use leaves from the existing CA with
the intended DNS names; verify both in Windows Edge with normal certificate
validation, authenticated sessions, and a working Paperclip WebSocket on its
matching origin. In the same installed candidate, confirm that the private
Runner still resolves its expected host and passes a projectless readiness
check over its original TLS identity. In particular, do not remove a managed
legacy entry before confirming the existing private Runner's Linux-side
resolution is independent of it. Do not send a model task merely to verify the
browser host cutover. In native WSL the exact resolver contract is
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

Only after those checks retarget Windows launchers, direct widget URLs,
notifications and PWA protocol ownership. Test actual Windows clicks. The
existing systemd service, Windows task, project domains, and Runner protocol
remain independent of those user-facing defaults.

Before restoring old Core/Windows components or withdrawing the browser
vhosts, remove the corresponding verified inventory deliberately and reconcile
with the new Hosts transformer still installed. This also applies to an
identical-release reinstall and to rollback to a previously installed release
digest. The older Windows transformer cannot parse a managed `.local` block.
