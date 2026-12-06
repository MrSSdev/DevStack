#!/usr/bin/env bash
set -Eeuo pipefail

[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd ]]
[[ $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]
umask 022

version=2026.1202.0
paperclip_commit=1ffe1fecb0d2dab06987d89069fe502842f75d9b
tarball_integrity=evjgTTc5wP+mFv+yTuGIBS0J0aeNMefJCkjZec0xvEUxLkdn5UbYqRBpAz2UqG5fW3d4ju/f51QZ5v8v36pdIA==
package_url="https://registry.npmjs.org/@paperclipai/server/-/server-${version}.tgz"
account=pc01-paperclip-ci
unit=devstack-pc01-paperclip-process
stage=$(mktemp -d /tmp/devstack-pc01-paperclip.XXXXXX)
account_created=false

cleanup() {
  local result=$?
  trap - EXIT
  if [[ $account_created == true ]]; then
    if ! sudo userdel "$account"; then result=1; fi
  fi
  if ! sudo rm -rf -- "$stage"; then result=1; fi
  exit "$result"
}
trap cleanup EXIT

chmod 0755 "$stage"
install -d -m 0755 "$stage/install" "$stage/code"
install -m 0644 tests/fixtures/paperclip-pc01/process-{smoke,worker}.mjs "$stage/code/"

tag_ref="refs/tags/v${version}"
tag_sha=$(git ls-remote --exit-code --refs https://github.com/paperclipai/paperclip.git "$tag_ref" | cut -f1)
[[ $tag_sha == "$paperclip_commit" ]]
tarball="$stage/install/server.tgz"
curl --fail --silent --show-error --location --proto '=https' --retry 2 --output "$tarball" "$package_url"
[[ $(openssl dgst -sha512 -binary "$tarball" | openssl base64 -A) == "$tarball_integrity" ]]
{
  printf 'paperclip_tag=v%s paperclip_commit=%s server_integrity=sha512-%s\n' "$version" "$paperclip_commit" "$tarball_integrity"
  printf 'runner_os=ubuntu-26.04 kernel=%s node=%s npm=%s\n' "$(uname -r)" "$(node --version)" "$(npm --version)"
} | tee "$PC01_EVIDENCE_DIR/upstream.txt"

(
  cd "$stage/install"
  # Run the published server without lifecycle installers for unused model harnesses.
  npm --cache "$stage/npm-cache" --userconfig /dev/null --loglevel error install \
    --ignore-scripts --omit=dev --no-audit --no-fund --registry https://registry.npmjs.org ./server.tgz
  printf 'npm_lock_sha256=%s\n' "$(sha256sum package-lock.json | cut -d' ' -f1)" >> "$PC01_EVIDENCE_DIR/upstream.txt"
  # Recreate only the packaged embedded PostgreSQL library symlinks.
  cd node_modules/@embedded-postgres/linux-x64
  node scripts/hydrate-symlinks.js
)

if getent passwd "$account" >/dev/null; then
  printf 'Disposable Paperclip service account already exists\n' >&2
  exit 1
fi
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$account"
account_created=true
sudo install -d -m 0700 -o "$account" -g "$account" "$stage/state"
sudo systemd-run --quiet --wait --pipe --collect --unit="$unit" --working-directory="$stage" \
  --property="User=$account" --property="Group=$account" \
  --property=NoNewPrivileges=yes --property=CapabilityBoundingSet= \
  --property=IPAddressDeny=any --property=IPAddressAllow=localhost \
  --property=ProtectHome=yes --property=KillMode=control-group --property=RuntimeMaxSec=180s \
  -- /usr/bin/env -i PATH=/usr/bin:/bin HOME="$stage/state" \
  "$(command -v node)" "$stage/code/process-smoke.mjs" "$stage/install" "$stage/state"

sudo cat "$stage/state/evidence.json" | tee "$PC01_EVIDENCE_DIR/process-receipt.json"
{
  printf '### Standalone Paperclip Process passed\n\n'
  printf 'An authenticated reader retrieved the fixed worker receipt from the synthetic task.\n'
  printf 'This job covers standalone Paperclip Process on Ubuntu 26.04.\n'
} >> "$GITHUB_STEP_SUMMARY"
