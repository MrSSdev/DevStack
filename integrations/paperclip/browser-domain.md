# Paperclip browser domain: protected provisioning handoff

`browser-domain.nginx.in` is the browser-only version of the earlier loopback TLS
example. It does not configure or start a service. The versioned
[native Nginx location](../../scripts/devstack-paperclip-native-nginx.conf) is
only the existing protected Runner transport, not a Paperclip application installer.
The versioned source preparation builds pinned artifacts but does not choose the live
Paperclip service, its HTTP origin, or the owner of the current private ingress.

## One browser host, existing private machine transport

Stock Paperclip serves the static browser application, plugin UI and a generic
SPA fallback under the same process. Its `SERVE_UI` setting applies to the whole
listener, not to an origin. Nginx cannot just forward a guessed subset of
`/api`: stock Paperclip also exposes official machine paths outside that prefix,
and an unmatched request can reach the SPA fallback. Do not retain the old site
as a second browser alias.

Build the protected Paperclip bundle from
`prepare-native-source.sh NEW_DIRECTORY --canonical-browser`. This composes the
verified native overlay and a pinned delta limited to `server/src/app.ts`.
On an authenticated/private instance configured with `https://paperclip.local` as
its explicit browser base, the React shell, static files and plugin UI are served
only for the exact canonical Host. The gate is on the application UI routers,
after the normal HTTP protocol routes; native Runner WebSocket routes still
use their existing separate listener handlers. An instance whose canonical
browser host has not been migrated retains its previous behavior.

The browser Nginx site forwards its fixed canonical Host. The unchanged
private TLS entrance must keep forwarding its own original private Host, not
rewrite it to `paperclip.local`; its machine API, authentication and Unix/Runner
transport are unchanged. Do not make a browser redirect or launcher fallback
to a `.test` or private machine address.

## Prepare without altering the machine transport

1. At the existing trusted Paperclip installation, verify the approved installed
   server bundle manifest and build commit. Identify its actual HTTP loopback
   backend binding from the protected service configuration and verify the backend
   belongs to that service. Confirm the already protected API ingress and Unix
   bridge use that same installation. Do not select a listener by port, probe
   an arbitrary host, or take an address from a project or a web response.
2. Stage the fixed browser site. Obtain a leaf with `paperclip.local` in its SAN
   from the existing trusted DevStack CA; keep keys protected. Render a vhost and
   matching registration from the exact same, operator-verified inputs:

   ```sh
   set -- --backend-port "$VERIFIED_PAPERCLIP_HTTP_PORT" \
     --paperclip-commit "$VERIFIED_PAPERCLIP_COMMIT" \
     --server-bundle-digest "$VERIFIED_SERVER_BUNDLE_SHA256" \
     --certificate "$PROTECTED_BROWSER_LEAF" --certificate-key "$PROTECTED_BROWSER_KEY"
   python3 -B integrations/paperclip/render-browser-domain.py "$@" >"$STAGED_BROWSER_VHOST"
   python3 -B integrations/paperclip/render-browser-domain.py "$@" --registration >"$STAGED_BROWSER_ENROLLMENT"
   ```

   These commands render to staging only. The existing protected operator
   procedure activates the generated root-owned site at
   `/etc/nginx/sites-available/devstack-paperclip-browser.conf`, with the exact
   absolute symlink to it at `/etc/nginx/sites-enabled/devstack-paperclip-browser.conf`.
   Validate the composed configuration with `nginx -t` before reloading the already
   running Nginx. The native Runner connect endpoint stays off the browser hostname.
3. In the verified existing Paperclip config keep `authenticated` / `private` and
   explicit `auth.baseUrlMode`; set `auth.publicBaseUrl` to `https://paperclip.local`.
   Retain the exact already verified private internal API with `PAPERCLIP_API_URL` and
   its prior host in `server.allowedHostnames`, if it was previously only derived from
   the old auth base. Do not copy cookies, broaden browser trusted origins, or change
   Runner, credentials, the private route or a configured model. Preserve the earlier
   config and vhost for rollback.
4. Confirm the new browser site over strict CA-validated loopback HTTPS with exact
   SNI/Host. Health must match the pinned installed Paperclip build and
   `ok` / `authenticated` / `private`. The active vhost must supply its route
   witness and the pinned backend must separately supply
   `X-DevStack-Paperclip-Canonical-UI: enforced-v1` on canonical health. The
   header comes only from the active application gate after the pinned static
   UI mounts, never from Nginx. API-only or missing-UI deployments cannot attest.
   Verify ordinary browser login and WebSocket on the
   canonical origin. Confirm that the old machine ingress does not serve the
   root/index/SPA panel or plugin UI, but continues to accept the previously
   authorized machine API and bridge. The first browser session at the new host
   is separate from the existing Codex connection.
5. On the final protected installation, verify the existing saved agent using
   Paperclip's supported projectless qualification (lifecycle retry only if a
   fresh qualification is required). Confirm the authenticated owner over the
   unchanged private bridge, model configuration, actual App Server/Runner
   shutdown and no remaining resources. This is not a project grant, task,
   model turn or new login. Browser live events and the hosted owner fixture
   are separate checks; neither is physical evidence for this installed bridge.

## Enable Windows publication only after the protected handoff

After the checks above, the provisioning owner atomically installs the generated
version 2 registration as root-owned, non-group/other-writable
`/etc/devstack/paperclip-browser-route.json`. The bundle digest is the operator's
attestation of the approved installed backend; the helper does not discover
processes, choose a bind address, read credentials or create this registration.
The fixed registration has no host, URL, credentials or arbitrary path field.
It includes the exact expected active vhost bytes and the prescribed backend port
tied to the non-secret route witness. Earlier alias-only registration is not accepted.
A TLS health payload is never sufficient.

The normal Tools update calls the existing Core refresh and Hosts Event Sync.
Before publishing `paperclip.local`, Core checks the protected enabled vhost
and registration, strict TLS, the separate route and canonical UI headers,
and the expected private Paperclip build. A stock or noncanonical backend does
not qualify, even when the registered TLS proxy is active. The private
endpoint and Unix bridge are not changed. The only
possible inventory is `devstack.local`, optionally with the exact enrolled
`paperclip.local`; ordinary Core updates revalidate the latter, and rollback
retains it only when the exact prior enrollment is still revalidated. An absent,
unsafe, stale or unhealthy Paperclip does not block the independently verified
DevStack panel. Removal or loss of the protected enrollment prevents a later
Hosts export from replaying the old Paperclip name; ordinary Tools refresh also
updates the stored inventory. Serialize enrolment/withdrawal with the existing
protected maintenance procedure rather than changing the file concurrently.

No Windows hosts edits, additional service or DNS discovery are part of this
handoff. The portable tooling does not install or activate an existing Paperclip
service; a trusted operator must still prove that deployment and follow the
staging, rollback and health gates above once. No fixture output is an ASUS
provisioning attestation.
