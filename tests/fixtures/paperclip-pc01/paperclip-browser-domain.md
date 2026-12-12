# Paperclip browser-domain acceptance (disposable runner only)

The separate `browser-domains` job in
[`paperclip-native-readiness.yml`](../../../.github/workflows/paperclip-native-readiness.yml)
reconstructs the pinned source with the existing overlay verifier and the optional
canonical-browser delta, builds the Paperclip UI, and invokes the test-only launcher
on the ephemeral runner. Existing native
readiness job cases are unchanged. This check is not a Windows or ASUS acceptance.

From the DevStack root, the launcher command used by CI after preparing the pinned
source and virtualenv is:

```sh
bash tests/fixtures/paperclip-pc01/paperclip-browser-domain-ci.sh \
  "$RUNNER_TEMP/paperclip-browser-source" "$RUNNER_TEMP/paperclip-browser-venv/bin/python"
```

The launcher deliberately refuses to run outside a non-root GitHub Actions runner.
It allocates temporary loopback ports, starts disposable nginx and the actual pinned
Paperclip with a new embedded PostgreSQL database, and seeds only a synthetic board
and company. For onboarding it uses the stock `paperclipai auth bootstrap-ceo`
command and stock signup/accept/companies APIs from the pinned smoke path. No agent,
task, project grant, external model credential or real account is used.

Both phases must pass:

1. With the old private origin canonical, close signup after seeding. Verify pinned
   TLS/private health, anonymous API denial, actual synthetic login in Chromium,
   a host-scoped Secure HttpOnly session, seeded company read and its normal
   authenticated live-events WebSocket. The backend's canonical UI attestation
   must be absent.
2. With the same fixture DB, backend listener and keys, switch the canonical
   browser origin to `paperclip.local`. Keep the old private API URL and permitted
   private hostname. Repeat the browser checks in a fresh context. Canonical
   HTTPS health must carry the separate Nginx route and backend UI attestation;
   old private health must not carry the backend's canonical witness. The old entrance
   must return 404 without panel HTML for root, index, SPA and plugin UI routes.
   Check both HTTPS entrances and verify that the authenticated synthetic client can
   still read the company and pinned machine help text outside `/api` on the old
   private route. It is not signed in again and
   its old cookie is not copied into Chromium.

Each entrance uses actual certificate validation, loopback-only nginx with strict
SNI/Host and fixed forwarded headers. The new browser entrance is rendered from the
[production template](../../../integrations/paperclip/browser-domain.nginx.in), using
its disposable TLS-port option. The exact browser upgrade-Origin check is verified in
configuration; the runtime browser sends only normal same-origin WebSockets. Browser sandboxing remains enabled. No system hosts
changes or changes to a system nginx service are needed. Ports are fixture-specific,
not installation defaults.

Only phase status or a named failed stage is emitted. Synthetic cookie files, CLI
bootstrap output and local server logs are deleted with the disposable state; nothing
is uploaded. The launcher checks process/database shutdown. This job does not test
the production Unix bridge or substitute for the existing projectless readiness job.

Safe local checks, without provisioning or using any network service:

```sh
bash -n tests/fixtures/paperclip-pc01/paperclip-browser-domain-ci.sh
bash tests/fixtures/paperclip-pc01/paperclip-browser-domain-ci.sh --check-config
python3 -B tests/fixtures/paperclip-pc01/paperclip-browser-domain.py --self-test
```
