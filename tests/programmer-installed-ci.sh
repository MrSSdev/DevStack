#!/usr/bin/env bash
set -Eeuo pipefail
[[ $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' ]]
sudo chmod go-w /opt
sudo apt-get install --no-install-recommends -y composer php8.5-bcmath php8.5-curl php8.5-intl php8.5-zip nodejs npm
mkdir -p "$HOME/projects" "$HOME/.local/bin"
ln -sf "$(command -v node)" "$HOME/.local/bin/node"
ln -sf "$(command -v npm)" "$HOME/.local/bin/npm"
git config --global user.name 'DevStack CI'
git config --global user.email 'ci@example.invalid'
composer global require laravel/installer --no-interaction --no-ansi --no-progress --prefer-dist
bash scripts/build-frontend.sh
printf '2\nDISABLE\n' | sudo bash scripts/install.sh --core-only
printf 'allow-passwordless\n' | sudo tee /etc/devstack/engine-access.mode >/dev/null
printf '127.0.0.1 devstack.test\n' | sudo tee -a /etc/hosts >/dev/null
sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem "$RUNNER_TEMP/programmer-public-ca.pem"
sudo bash scripts/install-mailpit.sh
bash extensions/devstack-tools/install.sh
starter="$RUNNER_TEMP/official-livewire"
git init -q "$starter"
git -C "$starter" fetch -q https://github.com/laravel/livewire-starter-kit.git refs/tags/v1.0.1:refs/tags/v1.0.1
pin=8e54da01418915757eb9f6e4bbb4f5213651bb17
test "$(git -C "$starter" rev-parse 'v1.0.1^{commit}')" = "$pin"
git -C "$starter" bundle create "$RUNNER_TEMP/starter.bundle" refs/tags/v1.0.1
python3 tests/programmer-installed.py "$RUNNER_TEMP/starter.bundle" "$RUNNER_TEMP/programmer-public-ca.pem"
