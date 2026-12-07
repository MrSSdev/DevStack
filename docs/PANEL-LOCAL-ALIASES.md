# Optional .local addresses for the two panels

The existing `devstack.test` and `paperclip.test` URLs remain available.
Workspaces and project domains stay on `.test`. The two optional panel vhosts
add only `devstack.local` and `paperclip.local` on the existing loopback HTTPS
listener. Hosts Sync writes only `127.0.0.1` for these names and leaves a manual
mapping in place. If either name already resolves elsewhere, resolve that
conflict before enabling it. The `.local` suffix is reserved for multicast DNS
([RFC 6762, section 3](https://www.rfc-editor.org/rfc/rfc6762#section-3)).
Acceptance must confirm that the actual Windows resolver uses the managed
loopback entries, including after a Hosts Sync restart.

## Stage and verify

1. Preserve the current Core release and Windows Hosts Sync package. Update
   Core, then update the existing
   [Windows Hosts integration](INSTALL-WINDOWS-WSL.md#5-update-windows-hosts-integration)
   with the matching package. Core update does not enable these vhosts. Record
   the existing trusted HTTPS baselines for `devstack.test`, `paperclip.test`
   and the broker's pinned `127.0.0.1:3443` endpoint before changing Nginx.
2. On the existing Linux installation, use the already-trusted mkcert CA in
   `/var/lib/devstack/ca`. Check the expected fingerprint of the public
   `rootCA.pem` and that the matching protected CA key already exists before
   running mkcert. Issue one leaf per enabled alias with an exact DNS SAN in a
   new root-only staging directory. For example, with that directory as the
   working directory, use
   `CAROOT=/var/lib/devstack/ca mkcert -cert-file devstack.local.pem -key-file devstack.local-key.pem devstack.local`.
   Use the same command with `paperclip.local` for the other leaf. Verify each
   leaf with `openssl verify -CAfile /var/lib/devstack/ca/rootCA.pem -verify_hostname NAME LEAF`.
   Put the new leaves and root-only 0600 keys at the paths in the vhost files,
   stopping on any collision. Keep the existing CA, trust store, certificates
   and default HTTPS vhost.
3. Enable the
   [DevStack vhost](../scripts/panel-local/devstack-nginx.conf)
   as the new root-owned file `/etc/nginx/sites-enabled/zz-devstack.local.conf`.
   This assumes the stock manager's PHP-FPM socket and that `zz-` follows the
   existing default site in the include order. Validate with `nginx -t` before
   reloading Nginx. Use the existing CA with curl and
   `--resolve devstack.local:443:127.0.0.1` to verify `/api/session`. Exercise
   session login, a same-origin POST and the mail preview. Confirm the other
   panel origin is rejected for a POST and that session cookies are Secure,
   host-only and independent between the two addresses. Publish the name only
   after HTTPS passes, from the configured developer's shell.

   ```bash
   sudo -- /usr/bin/python3 -I /opt/devstack/daemon/devstackd.py --register-tool-domain devstack.local
   ```
4. Paperclip is separately provisioned. The
   [Paperclip vhost](../extensions/devstack-tools/examples/zz-paperclip.local.conf)
   assumes the reviewed private PC-01 instance on `127.0.0.1:3100`. Keep its
   existing HTTPS vhost and the 3443 proxy. For the pinned Paperclip
   `2026.1202.0`, append `paperclip.local` to the effective
   `server.allowedHostnames` (or its existing
   `PAPERCLIP_ALLOWED_HOSTNAMES` override) and append only
   `https://paperclip.local` to the existing
   `BETTER_AUTH_TRUSTED_ORIGINS`. Keep the old public/auth base URL values so
   existing canonical links still work. Preserve authenticated/private mode,
   disabled signup, loopback bind, database, owner, and signing secret. Stage
   and back up the exact configuration being changed. Restart only the
   private Paperclip web unit after validating the configuration. Validate
   and reload Nginx with the new root-owned
   `/etc/nginx/sites-enabled/zz-paperclip.local.conf`. Before publishing the
   alias, verify normal TLS using the existing CA, health, a real login and
   cookie on the new host, an authenticated live-events WebSocket, and the old
   browser and broker endpoints. If the stock auth flow returns to the
   canonical old host instead of establishing a local session, leave the old
   URLs in service and roll back the alias. Do not rewrite Origin or cookies
   to force compatibility. Once the checks pass, rerun
   `bash extensions/devstack-tools/update.sh` as the configured developer.
   Tools registers the Paperclip alias through Core, including on an
   unchanged-build rerun.
5. On a disposable Windows/WSL pair, verify the existing Hosts Sync task
   publishes both entries, preserves project and manual entries, and respects
   an existing conflicting manual mapping. Check the browser loads both
   aliases with normal trust. Widgets, notification launchers and the
   `web+devstack` protocol continue to target `devstack.test`. The optional
   DevStack PWA on `.local` has its own origin and no ownership of that
   protocol. Verify a Widget shortcut and a notification click still open
   the existing app. An existing login, permission or installed PWA on
   `.test` does not carry over to the new origin.

## Roll back

1. While the new Hosts consumer is still installed, take the two optional
   vhost files out of the Nginx include. Validate and reload Nginx. Restore
   only the Paperclip host/origin settings changed for the alias and restart
   only its web unit. Recheck the old names, default TLS certificate and
   pinned 3443 health. Keep all data and the existing CA.
2. From the configured developer's terminal, remove the new registrations
   with `sudo -- /usr/bin/python3 -I /opt/devstack/daemon/devstackd.py --unregister-tool-domain devstack.local`
   and the same command for `paperclip.local`. Verify the existing task
   removed the two managed entries and kept all manual entries. Only then
   switch back to the older Windows Hosts package or Core if needed. The
   older Windows consumer cannot parse managed `.local` rows.
