#!/usr/bin/env bash
set -Eeuo pipefail
[[ $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' ]]
sudo chmod go-w /opt
sudo apt-get install --no-install-recommends -y libnss3-tools composer php8.5-bcmath php8.5-curl php8.5-intl php8.5-zip nodejs npm
# GitHub's image builder chmods the preloaded /opt tree after installation.
# Install the actual vendor package with its packaged permissions on this
# disposable runner. The executor checks its real path and never repairs it.
chrome=/opt/google/chrome/chrome
[[ $(cat /sys/module/apparmor/parameters/enabled) == Y ]]
[[ $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns) == 1 ]]
stat -c 'preinstalled %U:%G %a %n' /opt /opt/google /opt/google/chrome "$chrome"
if [[ -n $(find /opt/google -maxdepth 2 ! -type l \( ! -user root -o -perm /022 \) -print -quit) ]]; then
  browser_pkg="$RUNNER_TEMP/chrome-package"
  mkdir -p "$browser_pkg/lists/partial"
  curl -fsSL https://dl.google.com/linux/linux_signing_key.pub -o "$browser_pkg/google.asc"
  cat > "$browser_pkg/vendor.sources" <<SOURCE
Types: deb
URIs: https://dl.google.com/linux/chrome/deb/
Suites: stable
Components: main
Architectures: amd64
Signed-By: $browser_pkg/google.asc EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796
SOURCE
  vendor=(-o "Dir::Etc::sourcelist=$browser_pkg/vendor.sources" -o Dir::Etc::sourceparts=-
          -o "Dir::State::lists=$browser_pkg/lists" -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache=)
  (cd "$browser_pkg" && apt-get "${vendor[@]}" update && apt-get "${vendor[@]}" download google-chrome-stable)
  debs=("$browser_pkg"/google-chrome-stable_*.deb)
  [[ ${#debs[@]} == 1 && $(dpkg-deb -f "${debs[0]}" Package) == google-chrome-stable ]]
  sha256sum "${debs[0]}"
  sudo apt-get remove -y google-chrome-stable
  # rmdir succeeds only for an empty package directory.
  if [[ -d /opt/google/chrome ]]; then sudo rmdir /opt/google/chrome; fi
  if [[ -d /opt/google ]]; then sudo rmdir /opt/google; fi
  sudo apt-get install -y "${debs[0]}"
fi
stat -c 'installed %U:%G %a %n' /opt /opt/google /opt/google/chrome "$chrome"
dpkg-query -W google-chrome-stable
echo "Hosted AppArmor user namespace restriction: $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)"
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
sudo bash scripts/install-mailpit.sh || {
  rc=$?
  [[ $rc == 22 ]] || exit "$rc"
  echo 'Mailpit release download returned an HTTP error. Retrying the checksum-pinned installer once in 20 seconds.'
  sleep 20
  sudo bash scripts/install-mailpit.sh
}
case ${PROGRAMMER_TOOLS_MODE:-fresh} in
  fresh) bash extensions/devstack-tools/install.sh ;;
  upgrade) bash tests/programmer-tools-upgrade.sh ;;
  *) echo 'Unexpected Programmer Tools installation mode' >&2; exit 2 ;;
esac
starter="$RUNNER_TEMP/official-livewire"
git init -q "$starter"
git -C "$starter" fetch -q https://github.com/laravel/livewire-starter-kit.git refs/tags/v1.0.1:refs/tags/v1.0.1
pin=8e54da01418915757eb9f6e4bbb4f5213651bb17
test "$(git -C "$starter" rev-parse 'v1.0.1^{commit}')" = "$pin"
git -C "$starter" bundle create "$RUNNER_TEMP/starter.bundle" refs/tags/v1.0.1
python3 tests/programmer-installed.py "$RUNNER_TEMP/starter.bundle" "$RUNNER_TEMP/programmer-public-ca.pem"
python3 -I -S tests/fixtures/paperclip-browser/installed.py

mkdir -p "$HOME/.pki/nssdb"
if [[ ! -f $HOME/.pki/nssdb/cert9.db ]]; then certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"; fi
certutil -A -d "sql:$HOME/.pki/nssdb" -n DevStack-local-AI -t 'C,,' -i "$RUNNER_TEMP/programmer-public-ca.pem"
result=0
for gate in runtime panel; do
  if python3 tests/ai-installed.py "$gate"; then
    echo "PASS installed AI $gate at $(git rev-parse HEAD)" >> "$GITHUB_STEP_SUMMARY"
  else
    echo "FAIL installed AI $gate at $(git rev-parse HEAD)" >> "$GITHUB_STEP_SUMMARY"
    result=1
  fi
done
exit "$result"
