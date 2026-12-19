#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ! -e /opt/devstack-tools ]]
cd "$(dirname "$0")/.."
bash install.sh
/opt/devstack-tools/bin/devstack-mail --version
first="$(readlink /opt/devstack-tools/current)"
sudo ln -s current/skills /opt/devstack-tools/skills
bash update.sh
[[ ! -L /opt/devstack-tools/skills ]]
[[ $(readlink /opt/devstack-tools/current) != "$first" ]]
sudo bash publish.sh rollback
[[ $(readlink /opt/devstack-tools/skills) == current/skills ]]
[[ $(readlink /opt/devstack-tools/current) == "$first" ]]
bash uninstall.sh --confirm
[[ ! -e /opt/devstack-tools/bin/devstack-mail ]]

# Isolated hosted CI only. No account, private key or GitHub network required.
[[ ! -e /etc/devstack && ! -e /var/lib/devstack && ! -e /etc/systemd/system/devstack-tools-github.service ]]
sudo install -d -m 0700 /etc/devstack /var/lib/devstack
printf '{"dev_user":"%s","projects_dir":"%s/projects"}\n' "$(id -un)" "$HOME" |
  sudo install -m 0600 /dev/stdin /etc/devstack/server.json
echo '{}' | sudo install -m 0600 /dev/stdin /var/lib/devstack/projects.json
echo required | sudo install -m 0600 /dev/stdin /etc/devstack/auth.mode
git init -q "$RUNNER_TEMP/unchanged"
base=/opt/devstack-tools
unit=devstack-tools-github.service
fixture="$(mktemp -d "$RUNNER_TEMP/failed-start-XXXXXXXX")"
trap 'rm -rf -- "$fixture"' EXIT
# Only replace the fixture unit. Do not edit the source or a running release.
ln -s "$PWD/publish.sh" "$PWD/bin" "$PWD/mail" "$fixture/"
mkdir "$fixture/github"
ln -s "$PWD"/github/*.py "$fixture/github/"
sed -e 's|^ExecStart=.*|ExecStart=/usr/bin/false|' -e 's/^Restart=.*/Restart=no/' \
  "github/$unit" > "$fixture/github/$unit"
fail_start() {
  local before output
  before=$(find "$base" -maxdepth 2 -printf '%p %l\n' | sort)
  if output=$(sudo bash "$fixture/publish.sh" install-github 2>&1); then
    echo "Expected the invalid relay to fail." >&2
    exit 1
  fi
  printf '%s\n' "$output"
  [[ $output == *'GitHub relay unavailable.'* && $output != *'Tools recovery incomplete.'* ]]
  # current, previous, bin, legacy links and staged release inventory.
  [[ $(find "$base" -maxdepth 2 -printf '%p %l\n' | sort) == "$before" ]]
}
fail_start
test ! -e "/etc/systemd/system/$unit"
test ! -e /run/devstack-tools-github/relay.sock
if systemctl is-active --quiet "$unit"; then exit 1; fi
bash install.sh --github
/opt/devstack-tools/bin/devstack-github --version
systemctl is-active --quiet devstack-tools-github.service
epoch="$(sudo sha256sum /run/devstack-tools-github/epoch)"
bash update.sh
/opt/devstack-tools/bin/devstack-github --version
test -S /run/devstack-tools-github/relay.sock
test "$epoch" != "$(sudo sha256sum /run/devstack-tools-github/epoch)"
fail_start
systemctl is-enabled --quiet "$unit"
systemctl is-active --quiet "$unit"
test -S /run/devstack-tools-github/relay.sock
cmp "github/$unit" "/etc/systemd/system/$unit"
"$base/bin/devstack-mail" --version
"$base/bin/devstack-github" --version
sudo /usr/bin/python3 -ISB /opt/devstack-tools/current/github/server.py admin \
  <<< '{"action":"status","payload":{}}' | grep -q '"state": "disconnected"'
printf '%s\n' '{"owner":"example","mode":"installation"}' | sudo install -m 0600 /dev/stdin /etc/devstack/github-projects.json
sudo /usr/bin/python3 -ISB /opt/devstack-tools/current/github/server.py admin \
  <<< '{"action":"connect","payload":{"browser":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}}' |
  grep -q '"state": "pending"'
bash update.sh --without-github
test ! -e /run/devstack-tools-github/relay.sock
test ! -e /opt/devstack-tools/bin/devstack-github
/opt/devstack-tools/bin/devstack-mail --version
sudo bash publish.sh rollback
/opt/devstack-tools/bin/devstack-github --version
test -S /run/devstack-tools-github/relay.sock
bash uninstall.sh --confirm
test ! -e /run/devstack-tools-github/relay.sock
test ! -e /etc/systemd/system/devstack-tools-github.service
git -C "$RUNNER_TEMP/unchanged" status --short
