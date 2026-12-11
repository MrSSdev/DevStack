# Paperclip browser domain: protected provisioning handoff

`browser-domain.nginx.in` is the browser-only version of the earlier loopback TLS
example. It does not configure or start a service. The versioned
[native Nginx location](../../scripts/devstack-paperclip-native-nginx.conf) is
only the existing protected Runner transport, not a Paperclip application installer.
The versioned source preparation builds pinned artifacts but does not choose the live
Paperclip service, its HTTP origin, or the owner of the current private ingress.

## Prepare without altering the machine transport

1. At the existing trusted Paperclip installation, verify the current protected
   service/bundle against its approved manifest and read the actual loopback HTTP
   backend binding from that installation's supported configuration. Verify that
   the existing protected API ingress and Unix bridge address the same installation.
   Use that explicit port, not a discovered listener or the historical example port.
2. Stage the browser site against that backend. Obtain a leaf with `paperclip.local`
   in its SAN from the existing trusted DevStack CA; retain restrictive permissions on
   the existing CA key and the new leaf key. Render to staging only:

   ```sh
   python3 -B integrations/paperclip/render-browser-domain.py \
     --backend-port "$VERIFIED_PAPERCLIP_HTTP_PORT" \
     --certificate "$PROTECTED_BROWSER_LEAF" \
     --certificate-key "$PROTECTED_BROWSER_KEY" >"$STAGED_BROWSER_VHOST"
   ```

   The output belongs in the existing Nginx `http` scope, with a loopback-only
   browser site. It does not include credentials and does not read the key. It blocks
   non-canonical browser upgrades and does not expose the separate native Runner
   connect route on this name. Validate the composed configuration with `nginx -t`
   under the existing protected operator procedure before any activation.
3. In the verified existing Paperclip config keep `authenticated` / `private` and
   explicit `auth.baseUrlMode`; set `auth.publicBaseUrl` to `https://paperclip.local`.
   Retain the exact already verified private internal API with `PAPERCLIP_API_URL` and
   its prior host in `server.allowedHostnames`, if it was previously only derived from
   the old auth base. Do not copy cookies, broaden browser trusted origins, or change
   Runner, credentials, the private route or a configured model. Preserve the earlier
   config and vhost for rollback.
4. Confirm the new browser site over strict CA-validated loopback HTTPS with exact
   SNI/Host. Health must match the pinned installed Paperclip build and
   `ok` / `authenticated` / `private`. Verify ordinary browser login and WebSocket on
   the canonical origin and confirm the already existing private ingress and bridge
   without a project grant or a model task. A compatible new browser cookie is
   independent of the existing Codex connection.

## Windows publication remains closed unless provisioned

The Core/Tools callback intentionally does not yet attest a portable Paperclip
installation. Do not set `paperclip_supported` from `/api/health`, a listening port,
the optional config template, or a filename. Its eventual input must come only from
the protected provisioning owner for the exact existing approved installation: verified
installed artifact identity, enabled vhost and explicit verified loopback binding, with
the attribution rechecked before a protected inventory commit. The callback also must
require trusted local HTTPS with the exact expected installed build; stale, incomplete
or withdrawn provisioning must not publish the name.

Without a portable protected provisioner and its lifecycle, Tools keeps the current
DevStack-only publication. The Core update/rollback paths also currently handle only
the DevStack enrollment; support retaining/rechecking the separate Paperclip enrollment
before publishing both names. Do not edit hosts manually or add a new scanner, privileged
RPC, reverse-proxy service or fallback. Once the protected handoff is available, the
existing Tools invocation of Hosts Event Sync owns Windows name publication.
