#!/usr/bin/env bash
set -Eeuo pipefail
source /etc/os-release
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 ]]
[[ $ID == ubuntu && $VERSION_ID == 26.04 && $(ps -p 1 -o comm=) == systemd ]]
[[ $# == 1 && ( $1 == fresh || $1 == upgrade ) ]]
release="$GITHUB_WORKSPACE/release"
harness="$GITHUB_WORKSPACE/harness/tests/core-baseline.py"
checkout="$HOME/projects/devstack-source"
test "$(git -C "$release" rev-parse HEAD)" = "$CORE_TARGET"
test "$(git -C "$release" rev-parse HEAD^)" = "$CORE_PREVIOUS"
echo "Harness $(git -C "$GITHUB_WORKSPACE/harness" rev-parse HEAD), release $CORE_TARGET, previous $CORE_PREVIOUS"

# The real updater pulls main. Give this VM a read-only upstream pinned to
# the release, independent of subsequent changes to branches at GitHub.
git -C "$release" branch pinned "$CORE_TARGET"
mkdir -p "$HOME/projects"
git clone --no-local --single-branch --branch pinned "$release" "$checkout"
cd "$checkout"
initial="$CORE_TARGET"
if [[ $1 == upgrade ]]; then initial="$CORE_PREVIOUS"; fi
git switch -c main "$initial"
git branch --set-upstream-to=origin/pinned main
test "$(git rev-parse HEAD)" = "$initial"
test -z "$(git status --porcelain)"
test ! -e /opt/devstack
sudo test ! -e /etc/devstack
test ! -L /opt && test "$(stat -c %u /opt)" = 0
sudo chmod go-w /opt
bash scripts/build-frontend.sh
printf '2\nDISABLE\n' | sudo bash scripts/install.sh
sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem /usr/local/share/ca-certificates/devstack-activation.crt
sudo update-ca-certificates
printf '127.0.0.1 devstack.test core-baseline.test\n' | sudo tee -a /etc/hosts
mkdir -p "$HOME/.pki/nssdb"
if [[ ! -f $HOME/.pki/nssdb/cert9.db ]]; then certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"; fi
certutil -A -d "sql:$HOME/.pki/nssdb" -n DevStack-baseline -t 'C,,' -i /usr/local/share/ca-certificates/devstack-activation.crt
sudo apt-get install -y python3-venv
python3 -m venv "$RUNNER_TEMP/baseline-venv"
py="$RUNNER_TEMP/baseline-venv/bin/python"
"$py" -m pip install playwright==1.60.0
export DEVSTACK_CHROMIUM
DEVSTACK_CHROMIUM="$(command -v google-chrome)"
"$DEVSTACK_CHROMIUM" --version
export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/devstack-activation.crt

# Keep evidence and browser fixtures outside either release checkout.
cd "$RUNNER_TEMP"
"$py" "$harness" payload "$initial"
"$py" "$harness" browser "$initial"
if [[ $1 == upgrade ]]; then
  "$py" "$harness" seed
  "$py" "$harness" verify-state > before.json
  cd "$checkout"
  git pull --ff-only
  test "$(git rev-parse HEAD)" = "$CORE_TARGET"
  test -z "$(git status --porcelain)"
  # Simulate the same benign post-swap unit mismatch as optional-services.
  unit=/etc/systemd/system/devstack-notifications.service
  cp "$unit" "$RUNNER_TEMP/notification-unit"
  restore_unit() {
    sudo install -m 0644 "$RUNNER_TEMP/notification-unit" "$unit"
    sudo systemctl daemon-reload
  }
  trap restore_unit EXIT
  printf '\n# Disposable rollback fixture\n' | sudo tee -a "$unit" >/dev/null
  if bash scripts/update.sh > "$RUNNER_TEMP/update-failure.log" 2>&1; then
    echo 'The mismatched notification unit should refuse the update' >&2
    exit 1
  fi
  tail -25 "$RUNNER_TEMP/update-failure.log"
  grep -Fq 'Notification unit differs: devstack-notifications.service' "$RUNNER_TEMP/update-failure.log"
  grep -Fq 'restoring previous installed application' "$RUNNER_TEMP/update-failure.log"
  restore_unit
  trap - EXIT
  cd "$RUNNER_TEMP"
  "$py" "$harness" backups 1
  "$py" "$harness" browser "$CORE_PREVIOUS"
  "$py" "$harness" verify-state > rollback.json
  cmp before.json rollback.json
  (cd "$checkout" && bash scripts/update.sh)
  "$py" "$harness" backups 2
  "$py" "$harness" verify-state > upgraded.json
  cmp before.json upgraded.json
  "$py" "$harness" payload "$CORE_TARGET"
  "$py" "$harness" browser "$CORE_TARGET"
else
  sudo apt-get install -y --no-install-recommends bubblewrap
  bash "$release/tests/project-sandbox-probe.sh"
  # Run the existing complete PWA group with the same real mailbox and
  # authentication as browser.yml, including its separate Widgets fixtures.
  sudo bash "$checkout/scripts/install-mailpit.sh"
  DEVSTACK_E2E_PASSWORD="$(openssl rand -hex 24)"
  echo "::add-mask::$DEVSTACK_E2E_PASSWORD"
  export DEVSTACK_E2E_PASSWORD DEVSTACK_E2E_ISOLATED=1
  printf '%s\n%s\n' "$DEVSTACK_E2E_PASSWORD" "$DEVSTACK_E2E_PASSWORD" |
    sudo php /opt/devstack/scripts/configure-auth.php --password
  "$py" "$release/tests/browser-smoke.py" --group pwa
fi
