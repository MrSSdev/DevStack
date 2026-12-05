#!/usr/bin/env bash
# Prepare a disposable installed Core before entering the network-isolated callback fixture.
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(dpkg --print-architecture) == amd64 ]]
[[ $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]
[[ $# == 3 ]]
umask 022
source_root=$(realpath "$1")
callback_tree=$(realpath "$2")
runner_digest=$3
test "$(git -C "$source_root" rev-parse HEAD)" = 5ae95f1dc1f7bcb905fa897dbf6872fc8dbfd709
test "$(git -C "$callback_tree" rev-parse HEAD)" = 1ffe1fecb0d2dab06987d89069fe502842f75d9b
fixture=$(realpath "$(dirname -- "$0")")
work=$(mktemp -d /tmp/pc100-installed-ci.XXXXXX)
restore=false
cleanup() {
  local result=$?
  trap - EXIT
  if [[ $restore == true ]]; then
    sudo apt-get -y --allow-downgrades --no-remove install "${old_packages[0]}" || result=1
  fi
  sudo rm -rf -- "$work"
  exit "$result"
}
trap cleanup EXIT
sudo apt-get update
sudo apt-get install -y --no-install-recommends ubuntu-keyring debian-keyring distro-info-data libdistro-info-perl \
  build-essential debhelper devscripts fakeroot bash-completion docbook-xml docbook-xsl iproute2 libcap-dev \
  libcap2-bin libipc-run-perl libselinux-dev meson perl pkgconf python3 xsltproc bubblewrap composer jq nodejs npm \
  php8.5-cli php8.5-bcmath php8.5-curl php8.5-intl php8.5-zip php8.5-xml php8.5-mbstring php8.5-sqlite3
mkdir "$work"/{backport,rollback}
old_version=$(dpkg-query -W -f='${Version}' bubblewrap)
(cd "$work/rollback" && apt-get download "bubblewrap=$old_version")
old_packages=("$work/rollback/"bubblewrap_*.deb)
test "${#old_packages[@]}" = 1
test "$(dpkg-deb -f "${old_packages[0]}" Version)" = "$old_version"
version=0.13.1-1~ubuntu26.04.1+devstack1
dpkg --compare-versions "$version" gt "$old_version"
python3 -I "$source_root/tests/bubblewrap_backport_source.py" "$work/backport" 0.13.1-1
(
  cd "$work/backport/source"
  printf '%s  %s\n' 0e85c8702248b8dd64144f594147553650cdd0e4c951690345faace79c217c4d \
    bubblewrap_0.13.1.orig.tar.xz | sha256sum --check
  dpkg-source -x bubblewrap_0.13.1-1.dsc "$work/build"
  cd "$work/build"
  python3 -I "$source_root/tests/bubblewrap_backport_compat.py"
  DEBFULLNAME='DevStack CI' DEBEMAIL='ci@example.invalid' dch --force-bad-version \
    --distribution resolute --newversion "$version" 'Disposable native fixture backport.'
  dpkg-checkbuilddeps
  DEB_BUILD_OPTIONS=parallel=2 dpkg-buildpackage -us -uc -b -j2
)
package="$work/bubblewrap_${version}_amd64.deb"
sudo apt-get --simulate --no-remove install "$package"
sudo apt-get -y --no-remove install "$package"
restore=true
[[ $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' && $(stat -c '%a %u %g' /usr/bin/bwrap) == '755 0 0' ]]
[[ -z $(getcap /usr/bin/bwrap) ]]

sudo chmod go-w /opt
mkdir -p "$HOME/projects" "$HOME/.local/bin"
ln -sf "$(command -v node)" "$HOME/.local/bin/node"
ln -sf "$(command -v npm)" "$HOME/.local/bin/npm"
composer global require laravel/installer --no-interaction --no-ansi --no-progress --prefer-dist
(
  cd "$source_root"
  bash scripts/build-frontend.sh
  printf '2\nDISABLE\n' | sudo bash scripts/install.sh --core-only
)
test "$(jq -er '.revision' /opt/devstack/core-release.json)" = "$(git -C "$source_root" rev-parse HEAD)"
printf 'allow-passwordless\n' | sudo tee /etc/devstack/engine-access.mode >/dev/null
sudo install -m 0600 -o root -g root "$fixture/installed-broker.py" "$work/installed-broker.py"
python3 -I "$fixture/installed-project.py" "$source_root" "$callback_tree" "$runner_digest" "$work/installed-broker.py"
