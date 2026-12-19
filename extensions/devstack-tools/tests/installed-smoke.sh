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
