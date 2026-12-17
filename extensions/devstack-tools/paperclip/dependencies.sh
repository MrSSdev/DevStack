#!/usr/bin/env bash
# Explicit --with-deps path, invoked from the reviewed checkout.
set -Eeuo pipefail
[[ $EUID -ne 0 && $(dpkg --print-architecture) == amd64 ]]
source /etc/os-release
[[ $ID:$VERSION_ID == ubuntu:26.04 ]] || { echo 'Requires Ubuntu 26.04 amd64 with systemd.' >&2; exit 1; }
apt_install() {
  sudo -- apt-get -o Acquire::Retries=3 --no-remove --no-install-recommends -y install "$@"
}
sudo -- apt-get -o Acquire::Retries=3 update
apt_install build-essential pkgconf libssl-dev rsync git curl openssl xz-utils ca-certificates \
  mawk socat iproute2 nftables libcap2-bin util-linux postgresql-client
version="$(dpkg-query -W -f='${Version}' bubblewrap 2>/dev/null || true)"
if [[ -z $version ]] || ! dpkg --compare-versions "$version" ge 0.13.1; then
  candidate="$(LC_ALL=C apt-cache policy bubblewrap | awk '/Candidate:/ {print $2}')"
  if [[ $candidate =~ ^[0-9] ]] && dpkg --compare-versions "$candidate" ge 0.13.1; then
    apt_install bubblewrap
  else
    # Reuse the reviewed signed Ubuntu source path. No persistent apt
    # repository, AppArmor or global namespace changes.
    apt_install ubuntu-keyring debian-keyring distro-info-data libdistro-info-perl debhelper devscripts \
      fakeroot bash-completion docbook-xml docbook-xsl libcap-dev libipc-run-perl libselinux-dev \
      meson perl xsltproc libseccomp2
    source tests/fixtures/paperclip-pc01/executor-ci-dependencies.sh
    work="$(mktemp -d /tmp/devstack-bwrap.XXXXXXXXXX)"
    trap 'rm -rf --one-file-system -- "$work"' EXIT
    (umask 022; build_ci_bwrap "$work")
    apt_install "$work/bubblewrap_${ci_bwrap_version}_amd64.deb"
  fi
fi
sudo -- /usr/bin/python3 -ISB -c 'import sys; sys.path.insert(0,"/opt/devstack/daemon"); import project_pilot; project_pilot.require_backend()'
