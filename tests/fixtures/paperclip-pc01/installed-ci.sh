#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(dpkg --print-architecture) == amd64 ]]
[[ $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]
umask 022

account=devstack-paperclip
state=/var/lib/devstack-paperclip
unit=devstack-pc01-paperclip-ci
work=$(mktemp -d /tmp/devstack-pc01-installed.XXXXXX)
account_created=false
codex_fixture_created=false
codex_tls_created=false
private_state=/run/devstack-pc01-codex-private-ci
private_state_created=false
private_state_mounted=false
units_installed=false
old_bwrap=
backport_installed=false
target=$(git rev-parse HEAD)
source_dir=$PWD

cleanup() {
  local result=$?
  trap - EXIT
  if [[ $units_installed == true ]]; then
    sudo systemctl stop devstack-paperclip.socket 'devstack-paperclip@*.service' || result=1
    sudo rm -f /etc/systemd/system/{devstack-paperclip.socket,devstack-paperclip@.service}
    sudo systemctl daemon-reload || result=1
  fi
  if [[ $account_created == true ]]; then
    sudo systemctl stop "$unit" || result=1
    sudo userdel "$account" || result=1
    sudo rm -rf -- "$state"
  fi
  if [[ $private_state_mounted == true ]]; then
    if sudo umount -- "$private_state" && ! mountpoint -q "$private_state"; then
      printf 'PASS disposable private state backing unmounted\n'
    else
      result=1
    fi
  fi
  if [[ $private_state_created == true ]]; then
    sudo rmdir -- "$private_state" || result=1
  fi
  if [[ $codex_fixture_created == true ]]; then
    sudo userdel devstack-pc01-codex || result=1
    sudo rm -f /opt/devstack-pc01-codex/routed-fixture.py || result=1
    if [[ $codex_tls_created == true ]]; then
      sudo rm -f /opt/devstack-pc01-codex/tls-fixture/{ca.pem,origin.pem,origin-key.pem} || result=1
      sudo rmdir /opt/devstack-pc01-codex/tls-fixture || result=1
    fi
    sudo rm -f /opt/devstack-pc01-codex/codex || result=1
    sudo rmdir /opt/devstack-pc01-codex || result=1
  fi
  if [[ $backport_installed == true ]]; then
    sudo apt-get -y --allow-downgrades --no-remove install "$old_bwrap" || result=1
  fi
  sudo rm -rf -- "$work"
  exit "$result"
}
trap cleanup EXIT

chmod 0755 "$work"
install -d "$work"/{backport,rollback,paperclip}
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  ubuntu-keyring debian-keyring distro-info-data libdistro-info-perl \
  build-essential debhelper devscripts fakeroot bash-completion docbook-xml \
  docbook-xsl iproute2 libcap-dev libcap2-bin libipc-run-perl libselinux-dev \
  meson perl pkgconf python3 xsltproc bubblewrap composer jq nodejs npm php8.5-cli php8.5-bcmath \
  php8.5-curl php8.5-intl php8.5-zip php8.5-xml php8.5-mbstring php8.5-sqlite3

# Use the same authenticated source and compatibility transform as the existing
# Backport CI. The installed test needs Bubblewrap throughout its whole run.
old_version=$(dpkg-query -W -f='${Version}' bubblewrap)
old_bwrap=$(cd "$work/rollback" && apt-get download "bubblewrap=$old_version" >&2 && printf '%s\n' "$PWD"/bubblewrap_*.deb)
[[ $(dpkg-deb -f "$old_bwrap" Package) == bubblewrap && $(dpkg-deb -f "$old_bwrap" Version) == "$old_version" ]]
source_version=0.13.1-1
backport_version=0.13.1-1~ubuntu26.04.1+devstack1
dpkg --compare-versions "$backport_version" gt "$old_version"
dpkg --compare-versions "$backport_version" lt "$source_version"
compat="$PWD/tests/bubblewrap_backport_compat.py"
python3 -I tests/bubblewrap_backport_source.py "$work/backport" "$source_version"
(
  cd "$work/backport/source"
  printf '%s  %s\n' 0e85c8702248b8dd64144f594147553650cdd0e4c951690345faace79c217c4d \
    bubblewrap_0.13.1.orig.tar.xz | sha256sum --check
  dpkg-source -x bubblewrap_0.13.1-1.dsc "$work/build"
  cd "$work/build"
  python3 -I "$compat"
  DEBFULLNAME='DevStack CI' DEBEMAIL='ci@example.invalid' dch --force-bad-version \
    --distribution resolute --newversion "$backport_version" 'Rebuild signed source for disposable PC-01.'
  dpkg-checkbuilddeps
  DEB_BUILD_OPTIONS=parallel=2 dpkg-buildpackage -us -uc -b -j2
)
candidate="$work/bubblewrap_${backport_version}_amd64.deb"
[[ $(dpkg-deb -f "$candidate" Package) == bubblewrap && $(dpkg-deb -f "$candidate" Version) == "$backport_version" ]]
sudo apt-get --simulate --no-remove install "$candidate"
sudo apt-get -y --no-remove install "$candidate"
backport_installed=true
[[ $(stat -c '%a %u %g' /usr/bin/bwrap) == '755 0 0' && -z $(getcap /usr/bin/bwrap) ]]
[[ $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' ]]
# Bubblewrap binds the distro tools tree. Actions' Node lives outside it.
[[ -d /usr/share/nodejs && -x /usr/bin/node && -x /usr/bin/npm ]]

sudo chmod go-w /opt
mkdir -p "$HOME/projects" "$HOME/.local/bin"
ln -sf "$(command -v node)" "$HOME/.local/bin/node"
ln -sf "$(command -v npm)" "$HOME/.local/bin/npm"
composer global require laravel/installer --no-interaction --no-ansi --no-progress --prefer-dist
case "$INSTALL_MODE" in
  fresh)
    bash scripts/build-frontend.sh
    printf '2\nDISABLE\n' | sudo bash scripts/install.sh --core-only
    ;;
  upgrade)
    git merge-base --is-ancestor "$EVENT_BASE" "$target"
    git branch pc01-ci-upstream "$target"
    checkout="$HOME/projects/devstack-source"
    git clone --no-local --single-branch --branch pc01-ci-upstream "$source_dir" "$checkout"
    (
      cd "$checkout"
      git switch -c main "$EVENT_BASE"
      git branch --set-upstream-to=origin/pc01-ci-upstream
      test "$(git rev-parse HEAD)" = "$EVENT_BASE"
      bash scripts/build-frontend.sh
      printf '2\nDISABLE\n' | sudo bash scripts/install.sh --core-only
      test "$(jq -er '.revision' /opt/devstack/core-release.json)" = "$EVENT_BASE"
      bash scripts/update.sh --expected-sha "$target"
      test "$(git rev-parse HEAD)" = "$target"
    )
    ;;
  *) printf 'Unexpected install mode\n' >&2; exit 2 ;;
esac
[[ $(jq -er '.revision' /opt/devstack/core-release.json) == "$target" ]]
printf 'install=%s event_base=%s installed=%s\n' "$INSTALL_MODE" "$EVENT_BASE" "$target" | tee "$PC01_EVIDENCE_DIR/install.txt"
printf 'allow-passwordless\n' | sudo tee /etc/devstack/engine-access.mode >/dev/null
sudo test -f /opt/devstack/daemon/paperclip_pc01.py
sudo test -f /opt/devstack/scripts/devstack-paperclip.socket

install_codex_fixture() {
  codex_pin=29eb79e9866b3262a777fdf8195c1b9e63684c91
  codex_integrity='6cCZJaZL17tiTAvhd1Pirt8vsV1dP8CfG94+IHygUO4m24oYLQrIInJJLyKzcMv/uUonbu1dF2JmcXhA/s5bsg=='
  [[ $(git ls-remote https://github.com/openai/codex.git 'refs/tags/rust-v0.170.0^{}' | cut -f1) == "$codex_pin" ]]
  curl --fail --silent --show-error --location --proto '=https' --retry 2 \
    --output "$work/codex.tgz" 'https://registry.npmjs.org/@openai/codex/-/codex-0.170.0-linux-x64.tgz'
  [[ $(openssl dgst -sha512 -binary "$work/codex.tgz" | openssl base64 -A) == "$codex_integrity" ]]
  tar -xOzf "$work/codex.tgz" package/vendor/x86_64-unknown-linux-musl/bin/codex > "$work/codex"
  printf '%s  %s\n' 880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971 "$work/codex" | sha256sum --check
  ! getent passwd devstack-pc01-codex >/dev/null
  sudo test ! -e /opt/devstack-pc01-codex
  sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin devstack-pc01-codex
  codex_fixture_created=true
  sudo install -d -o root -g root -m 0755 /opt/devstack-pc01-codex
  sudo install -o root -g root -m 0755 "$work/codex" /opt/devstack-pc01-codex/codex
  printf 'codex_source=%s archive_integrity=sha512-%s\n' "$codex_pin" "$codex_integrity" >> "$PC01_EVIDENCE_DIR/upstream.txt"
}

if [[ ${PC01_NATIVE_RUNNER_STDIO:-} == 1 ]]; then
  [[ $INSTALL_MODE == fresh && ${PC01_WORKLOAD_CODEX:-} == 1 ]]
  : "${PAPERCLIP_NATIVE_CHECKOUT:?pinned Paperclip Runner checkout is required}"
  install_codex_fixture
  bash tests/native-runner-installed/run.sh "$PAPERCLIP_NATIVE_CHECKOUT"
  printf 'isolated_checkout_read_only_denied_write_and_stop=PASS\n' > "$PC01_EVIDENCE_DIR/native-runner-result.txt"
  exit 0
fi

if [[ ${PC01_NATIVE_SDK_OWNER_CI:-} == 1 ]]; then
  [[ $INSTALL_MODE == fresh && ${PC01_WORKLOAD_CODEX:-} == 1 ]]
  : "${PAPERCLIP_NATIVE_CHECKOUT:?pinned Paperclip Runner checkout is required}"
  : "${SDK_OWNER_RUNNER:?verified harness is required}"
  : "${SDK_OWNER_SMOKE:?verified synthetic smoke is required}"
  install_codex_fixture
  sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem /usr/local/share/ca-certificates/devstack-activation.crt
  printf '127.0.0.1 devstack.test\n' | sudo tee -a /etc/hosts >/dev/null
  bash "$SDK_OWNER_RUNNER" --preflight "$PAPERCLIP_NATIVE_CHECKOUT" "$SDK_OWNER_SMOKE"
  bash "$SDK_OWNER_RUNNER" "$PAPERCLIP_NATIVE_CHECKOUT" "$SDK_OWNER_SMOKE"
  printf 'sdk_owner_start_stop_credentials_and_release=PASS\n' > "$PC01_EVIDENCE_DIR/native-sdk-owner-result.txt"
  exit 0
fi

paperclip_version=2026.1202.0
paperclip_commit=1ffe1fecb0d2dab06987d89069fe502842f75d9b
integrity=evjgTTc5wP+mFv+yTuGIBS0J0aeNMefJCkjZec0xvEUxLkdn5UbYqRBpAz2UqG5fW3d4ju/f51QZ5v8v36pdIA==
[[ $(git ls-remote --exit-code --refs https://github.com/paperclipai/paperclip.git "refs/tags/v$paperclip_version" | cut -f1) == "$paperclip_commit" ]]
(
  cd "$work/paperclip"
  curl --fail --silent --show-error --location --proto '=https' --retry 2 \
    --output server.tgz "https://registry.npmjs.org/@paperclipai/server/-/server-${paperclip_version}.tgz"
  [[ $(openssl dgst -sha512 -binary server.tgz | openssl base64 -A) == "$integrity" ]]
  npm --cache "$work/npm-cache" --userconfig /dev/null --loglevel error install \
    --ignore-scripts --omit=dev --no-audit --no-fund --registry https://registry.npmjs.org ./server.tgz
  printf 'npm_lock_sha256=%s\n' "$(sha256sum package-lock.json | cut -d' ' -f1)" >> "$PC01_EVIDENCE_DIR/upstream.txt"
  cd node_modules/@embedded-postgres/linux-x64
  node scripts/hydrate-symlinks.js
)
{
  printf 'paperclip_tag=v%s paperclip_commit=%s server_integrity=sha512-%s\n' "$paperclip_version" "$paperclip_commit" "$integrity"
  printf 'runner_os=ubuntu-26.04 kernel=%s node=%s bubblewrap=%s\n' "$(uname -r)" "$(node --version)" "$backport_version"
} | tee -a "$PC01_EVIDENCE_DIR/upstream.txt"

! getent passwd "$account" >/dev/null
sudo test ! -e "$state"
sudo useradd --system --user-group --no-create-home --home-dir "$state" --shell /usr/sbin/nologin "$account"
account_created=true
sudo install -d -m 0700 -o "$account" -g "$account" "$state"
sudo install -m 0644 /opt/devstack/scripts/devstack-paperclip.socket /etc/systemd/system/devstack-paperclip.socket
sudo install -m 0644 /opt/devstack/scripts/devstack-paperclip-instance.service /etc/systemd/system/devstack-paperclip@.service
units_installed=true
sudo systemctl daemon-reload
sudo install -o root -g root -m 0600 tests/fixtures/paperclip-pc01/probe.py /etc/devstack/paperclip-pc01-probe.py
if [[ ${PC01_WORKLOAD_CODEX:-} == 1 ]]; then
  install_codex_fixture
fi
if [[ ${PC01_WORKLOAD_CODEX_OWNED_TLS:-} == 1 ]]; then
  [[ $codex_fixture_created == true && $INSTALL_MODE == fresh ]]
  [[ -x /usr/lib/systemd/systemd-socket-proxyd ]]
  install -d -m 0700 "$work/tls-material"
  sudo install -d -o root -g root -m 0755 /opt/devstack-pc01-codex/tls-fixture
  codex_tls_created=true
  (
    cd "$work/tls-material"
    umask 077
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 1 \
      -subj '/CN=PC-01 synthetic CA' -addext 'basicConstraints=critical,CA:TRUE' \
      -addext 'keyUsage=critical,keyCertSign' -keyout ca-key.pem -out ca.pem
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc \
      -subj '/CN=PC-01 synthetic origin' -keyout origin-key.pem -out origin.csr
    alternatives=IP:127.0.0.1
    if [[ ${PC01_CODEX_ROUTED_EGRESS:-} == 1 ]]; then
      alternatives+=,IP:198.18.10.2,IP:2001:db8:71::2
    fi
    printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' \
      'extendedKeyUsage=serverAuth' "subjectAltName=$alternatives" > origin.ext
    openssl x509 -req -in origin.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial \
      -days 1 -extfile origin.ext -out origin.pem
    openssl verify -CAfile ca.pem -verify_ip 127.0.0.1 origin.pem
    sudo install -o root -g root -m 0444 ca.pem origin.pem /opt/devstack-pc01-codex/tls-fixture/
    sudo install -o root -g devstack-pc01-codex -m 0440 origin-key.pem /opt/devstack-pc01-codex/tls-fixture/
  )
  rm -r -- "$work/tls-material"
  dpkg-query -W systemd | tee "$PC01_EVIDENCE_DIR/owned-tls-packages.txt"
fi
if [[ ${PC01_CODEX_ROUTED_EGRESS:-} == 1 ]]; then
  [[ $codex_tls_created == true && ${PC01_CODEX_PRIVATE_STATE:-} == 1 ]]
  sudo apt-get install -y --no-install-recommends python3-websockets nftables iproute2
  sudo install -o root -g root -m 0444 tests/fixtures/paperclip-pc01/codex-routed-egress.py \
    /opt/devstack-pc01-codex/routed-fixture.py
fi
if [[ ${PC01_WORKLOAD_CODEX_TRANSPORT:-} == 1 ]]; then
  [[ ${PC01_WORKLOAD_CODEX:-} == 1 && $INSTALL_MODE == fresh ]]
  sudo apt-get install -y --no-install-recommends python3-websockets
  [[ -x /usr/lib/systemd/systemd-socket-proxyd ]]
  dpkg-query -W systemd python3-websockets | tee "$PC01_EVIDENCE_DIR/transport-packages.txt"
fi
if [[ ${PC01_CODEX_PRIVATE_STATE:-} == 1 ]]; then
  [[ $codex_fixture_created == true && $INSTALL_MODE == fresh ]]
  sudo mkdir -m 0711 -- "$private_state"
  private_state_created=true
  sudo mount -t tmpfs -o size=8m,nr_inodes=128,mode=0711,nosuid,nodev,noexec tmpfs "$private_state"
  private_state_mounted=true
  sudo install -d -m 0700 -o devstack-pc01-codex -g devstack-pc01-codex "$private_state/home"
  sudo install -m 0600 -o devstack-pc01-codex -g devstack-pc01-codex /dev/null "$private_state/home/config.toml"
  sudo install -m 0600 -o devstack-pc01-codex -g devstack-pc01-codex /dev/null "$private_state/home/environments.toml"
fi
if [[ ${PC01_WORKLOAD_BROWSER:-} == 1 ]]; then
  bash tests/programmer-installed-ci.sh chrome-only
fi
if [[ ${PC01_WORKLOAD_BROWSER:-} == 1 || ${PC01_WORKLOAD_MAIL:-} == 1 ]]; then
  bash extensions/devstack-tools/install.sh
fi
if [[ ${PC01_WORKLOAD_MAIL:-} == 1 ]]; then
  sudo bash scripts/install-mailpit.sh || {
    rc=$?
    [[ $rc == 22 ]] || exit "$rc"
    sleep 20
    sudo bash scripts/install-mailpit.sh
  }
fi
py=/usr/bin/python3
if [[ ${PC01_PANEL_BROWSER:-} == 1 ]]; then
  sudo apt-get install -y --no-install-recommends python3-venv
  python3 -m venv "$work/browser"
  py="$work/browser/bin/python"
  "$py" -m pip install playwright==1.60.0
  ca=/usr/local/share/ca-certificates/devstack-pc01-panel.crt
  sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem "$ca"
  sudo update-ca-certificates
  export NODE_EXTRA_CA_CERTS="$ca"
  printf '127.0.0.1 devstack.test\n' | sudo tee -a /etc/hosts > /dev/null
  mkdir -p "$HOME/.pki/nssdb"
  if [[ ! -f $HOME/.pki/nssdb/cert9.db ]]; then certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"; fi
  certutil -A -d "sql:$HOME/.pki/nssdb" -n DevStack-PC01-panel -t 'C,,' -i "$ca"
fi
"$py" -I tests/fixtures/paperclip-pc01/installed-smoke.py "$work" "$(command -v node)"
