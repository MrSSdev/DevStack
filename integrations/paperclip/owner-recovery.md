# Optional protected local Paperclip owner recovery

This is a fixed root-operated recovery action for an explicitly enrolled
standalone local Paperclip instance. It is not a Paperclip HTTP endpoint,
a generic account or database editor, or an available feature by default.

## Enrollment and verified installation

- Prepare the exact pinned source with
  `bash integrations/paperclip/prepare-native-source.sh <new-directory> --canonical-browser --owner-recovery`.
  The latter switch applies and verifies the optional owner overlay; the
  standard source preparation does not include it. Its pin is bound to the
  exact native readiness tree, not a mutable upstream branch.
- Use the exact reviewed Paperclip pin including the native owner module.
  Build with the installed pinned Better Auth/Drizzle dependencies. Place the
  normal compiled entry plus its dependencies in the same root protection
  boundary as the Paperclip app. Never execute that JavaScript as root.
  Keep the lockfile-pinned `tsx` package in the protected app's pnpm
  layout. The launcher checks its exact loader and invokes Node with an
  explicit `--import` path, since the workspace DB package exposes
  TypeScript sources. Existing runtime enrollment fields stay the same.
- Install the reviewed launcher root:root at
  `/opt/devstack/paperclip-native/recover-owner`, mode 0755, and deploy its
  accompanying admission guard. Do not copy deployment-specific values into
  source control or provision dynamically from a web request.
- Configure `/etc/devstack/paperclip-owner-recovery.json` root:root 0600:
  only `owner_user_id`, already verified as the sole exact local instance
  administrator and existing Better Auth credential user. Do not add a
  default account, owner selector, or credential.
- Configure `/etc/devstack/paperclip-owner-recovery-runtime.json` root:root
  0600 only after proving the stopped-Core boundary at the site. Its fields:
  `units` is exactly `core`, `db`, `bridge`, `tls` (four existing
  static unit names); `service_user`, `tls_user` are enrolled dedicated
  nonroot service identities; `working_directory` is the protected app
  directory under /opt; `node` is the protected exact Node executable under
  /opt; `module` is the protected compiled recovery entry within that app;
  `sha256` is the entry digest; `environment_files` are exactly two existing
  Core files (root-owned 0640 and 0600 in the same order as the unit);
  `pg_socket`, `pg_port` match the existing private Unix listener. The
  runner verifies actual socket type, no symlink, same nonroot owner and mode
  0700 on the private directory before allowing the pinned driver to connect.
  There is no new DB listener, password file or fixed owner in code.
- Confirm that the enrolled Core/bridge/TLS account for *all* auth ingress:
  stable canonical local vhost, runtime units and no independent auth
  handler, socket activation or public ingress. DB must remain active and
  independent when those exact three units stop. The launcher fails closed
  on unsupported service graphs, unit identity, filesystem path or state.
- Some `socat` builds turn SIGTERM into numerical exit status 143. The
  launcher recognizes that status only for an enrolled TLS or Unix bridge
  service when the protected `socat` executable, systemd invocation and main
  PID match the service observed before its explicit Stop and the exit is fresh.
  Both PIDs must be zero, the cgroup empty and the DB invocation unchanged.
  Leave the unit's normal failure reporting intact. Other exits, stale stop
  records and surviving processes still block recovery.
- Verify with a disposable copy that systemd correctly passes the one
  read-only root-owned enrollment FD to the nonroot helper, protected
  EnvironmentFile bindings resolve the same private existing PostgreSQL
  instance, and issuer/account ID, uniqueness, revocation and rollback
  tests pass. Do not enable the bridge before a protected probe succeeds.

## Lifecycle

The DevStack administrator bridge verifies fresh password proof and
canonical origin/CSRF. The fixed launcher receives only the new alias and
password via bounded stdin. An independent fixed root transient systemd
unit owns stop/restoration, not the web or CLI client. It runs alias-only
read-only checks for enrolled account and queue, closes DevStack admission
with the same protected controller, confirms no pending/running work,
stops and verifies empty Core/Bridge/TLS cgroups, and checks that the same
DB invocation survives. Only the fixed nonroot native transaction can then
commit. It resets the same local credential and revokes that owner's
browser sessions without modifying membership, CLI keys or AI connections.

The restore witness contains only scoped service names/states and the
admission revision. It is written before any action, consumed only after
the previous active services are restored, and guarded by the same
admission lock. A lost client never authorizes a second reset.
`ExecStopPost` independently restores after launcher failure/SIGKILL;
qualified service recovery is checked before issuing a success receipt.
Each restore attempt has a shared 30-second monotonic deadline for unit
inspection and starts, DB checks, verified HTTPS, and final admission.
Readiness requires HTTPS 200 and a JSON health response with status `ok`.
The HTTPS check gets at most 16 seconds of that budget, with two seconds
reserved for admission and the witness. The native transaction keeps its
8-second runtime limit. The daemon waits up to 45 seconds for the receipt.
The recovery RPC has 53 seconds for the response plus up to three
seconds to connect, within the panel's 60-second FastCGI read timeout.
The systemd coordinator keeps its 52-second runtime and 35-second stop
budget. A client timeout still allows independent restoration.
Admission stays closed if restart/health is not proven. A previous manual
off state stays off; an automatically restored open state receives a
fresh revision. On a timeout or unknown commit do not retry automatically.
Use the protected witness and exact service health to reconcile, then
sign in to Paperclip on the canonical local origin to confirm the new alias.
Physical power loss is outside systemd's restoration guarantee.

The customer's actual final acceptance is an explicit DevStack UI action
and sign-in through Edge, not a local mock or a direct DB reset by a test.
