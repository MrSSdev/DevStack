# Used by the disposable PC-01 and native Runner workflows.
ci_bwrap_source_version=0.13.1-1
ci_bwrap_version=0.13.1-1~ubuntu26.04.1+devstack1
ci_codex_pin=29eb79e9866b3262a777fdf8195c1b9e63684c91
ci_codex_integrity='6cCZJaZL17tiTAvhd1Pirt8vsV1dP8CfG94+IHygUO4m24oYLQrIInJJLyKzcMv/uUonbu1dF2JmcXhA/s5bsg=='

build_ci_bwrap() {
  local work=$1 compat="$PWD/tests/bubblewrap_backport_compat.py"
  mkdir "$work/backport"
  python3 -I tests/bubblewrap_backport_source.py "$work/backport" "$ci_bwrap_source_version"
  (
    cd "$work/backport/source"
    printf '%s  %s\n' 0e85c8702248b8dd64144f594147553650cdd0e4c951690345faace79c217c4d \
      bubblewrap_0.13.1.orig.tar.xz | sha256sum --check
    dpkg-source -x bubblewrap_0.13.1-1.dsc "$work/build"
    cd "$work/build"
    python3 -I "$compat"
    DEBFULLNAME='DevStack CI' DEBEMAIL='ci@example.invalid' dch --force-bad-version \
      --distribution resolute --newversion "$ci_bwrap_version" 'Rebuild signed source for disposable PC-01.'
    dpkg-checkbuilddeps
    DEB_BUILD_OPTIONS=parallel=2 dpkg-buildpackage -us -uc -b -j2
  )
  local candidate="$work/bubblewrap_${ci_bwrap_version}_amd64.deb"
  [[ $(dpkg-deb -f "$candidate" Package) == bubblewrap && $(dpkg-deb -f "$candidate" Version) == "$ci_bwrap_version" ]]
}

fetch_ci_stock_codex() {
  local work=$1
  [[ $(git ls-remote https://github.com/openai/codex.git 'refs/tags/rust-v0.170.0^{}' | cut -f1) == "$ci_codex_pin" ]]
  curl --fail --silent --show-error --location --proto '=https' --retry 2 \
    --output "$work/codex.tgz" 'https://registry.npmjs.org/@openai/codex/-/codex-0.170.0-linux-x64.tgz'
  [[ $(openssl dgst -sha512 -binary "$work/codex.tgz" | openssl base64 -A) == "$ci_codex_integrity" ]]
  tar -xOzf "$work/codex.tgz" package/vendor/x86_64-unknown-linux-musl/bin/codex > "$work/codex"
  printf '%s  %s\n' 880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971 "$work/codex" | sha256sum --check
}
