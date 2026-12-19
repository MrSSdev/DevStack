#!/usr/bin/env bash
# Publish only the selected, fixed inventory. Keep rollback compatible with Mail-only releases.
set -Eeuo pipefail
umask 022
base=/opt/devstack-tools
src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ $EUID == 0 && $# == 1 && -n ${SUDO_USER:-} && $SUDO_USER != root ]]
case "$1" in install|install-github|install-mail|remove|rollback) ;; *) exit 2;; esac
if [[ ! -e $base && ! -L $base && $1 == install* ]]; then
  install -d -m 0755 "$base" "$base/releases"
  printf '%s\n' devstack-tools-v1 > "$base/.managed"
  touch "$base/.lock"
fi
for dir in "$base" "$base/releases"; do
  [[ -d $dir && ! -L $dir && $(stat -c %u:%a "$dir") == 0:755 ]] || exit 1
done
[[ ! -L $base/.managed && $(cat "$base/.managed") == devstack-tools-v1 ]]
[[ -f $base/.lock && ! -L $base/.lock ]]
exec 9<"$base/.lock"
flock -x -w 15 9
validate() {
  [[ $1 =~ ^releases/release-[a-zA-Z0-9]{8}$ && -d $base/$1 && ! -L $base/$1 &&
     $(stat -c %u:%a "$base/$1") == 0:755 && -x $base/$1/bin/devstack-mail ]]
}
activate() {
  ln -s "$1" "$base/.activate-$$" || return 1
  mv -Tf "$base/.activate-$$" "$base/$2"
}
current=''
if [[ -L $base/current ]]; then
  current="$(readlink "$base/current")"
  validate "$current"
elif [[ -e $base/current ]]; then exit 1; fi
previous=''
if [[ -L $base/previous ]]; then
  previous="$(readlink "$base/previous")"
  [[ $previous =~ ^releases/release-[a-zA-Z0-9]{8}$ ]]
elif [[ -e $base/previous ]]; then exit 1; fi
had_bin=false
if [[ -e $base/bin || -L $base/bin ]]; then
  [[ $(readlink "$base/bin") == current/bin ]]
  had_bin=true
fi
unit=devstack-tools-github.service
unitfile=/etc/systemd/system/$unit
had_github=false
had_unit=false
enabled=false
active=false
if [[ -n $current && -f $base/$current/github/server.py ]]; then had_github=true; fi
if [[ -e $unitfile || -L $unitfile ]]; then
  "$had_github" && [[ -f $unitfile && ! -L $unitfile ]] &&
    cmp -s "$unitfile" "$base/$current/github/$unit" ||
      { echo "Refusing to replace unmanaged $unitfile" >&2; exit 1; }
  had_unit=true
  if systemctl is-enabled --quiet "$unit"; then enabled=true; fi
  if systemctl is-active --quiet "$unit"; then active=true; fi
fi
prepare_github() {
  [[ -f /etc/devstack/server.json && -f /var/lib/devstack/projects.json &&
     -x /usr/bin/openssl && -x /usr/bin/gh && -x /usr/bin/git ]] ||
    { echo "GitHub requires DevStack, openssl, git and gh." >&2; exit 1; }
  for path in /var/lib/devstack/github-service /var/lib/devstack/github-service/clients; do
    if [[ ! -e $path && ! -L $path ]]; then install -d -m 0700 "$path"; fi
    [[ -d $path && ! -L $path && $(stat -c %u:%a "$path") == 0:700 ]] || exit 1
  done
}
wait_github() {
  local i
  for i in {1..50}; do
    if [[ -S /run/devstack-tools-github/relay.sock ]] && systemctl is-active --quiet "$unit"; then return 0; fi
    sleep 0.1
  done
  echo "GitHub relay unavailable. Check systemd status." >&2
  return 1
}

# All link targets and the prior unit source are protected by the publisher
# lock. Recover from failed installation, update and rollback without copying
# credentials or keeping an extra release for a failed attempt.
stage=''
switching=false
unit_changed=false
retire=false
aliases=(playwright browsers skills)
declare -A old_links=([current]="$current" [previous]="$previous" [bin]='')
if "$had_bin"; then old_links[bin]=current/bin; fi
for alias in "${aliases[@]}"; do
  if [[ -L $base/$alias && $(readlink "$base/$alias") == "current/$alias" ]]; then
    old_links[$alias]="current/$alias"
  elif [[ ! -e $base/$alias && ! -L $base/$alias ]]; then
    old_links[$alias]=''
  fi
done
recover() {
  local status=$? key target incomplete=false
  trap - EXIT INT TERM HUP
  set +e
  if "$unit_changed" && [[ -f $unitfile ]]; then
    systemctl disable --now "$unit" || incomplete=true
    systemctl reset-failed "$unit" 2>/dev/null || true
  fi
  if "$switching"; then
    if [[ -L $base/.activate-$$ ]]; then unlink "$base/.activate-$$" || incomplete=true; fi
    for key in "${!old_links[@]}"; do
      target=${old_links[$key]}
      if [[ -n $target ]]; then
        if [[ $(readlink "$base/$key") != "$target" ]]; then activate "$target" "$key" || incomplete=true; fi
      elif [[ -L $base/$key ]]; then
        unlink "$base/$key" || incomplete=true
      fi
    done
  fi
  if "$unit_changed"; then
    if "$had_unit"; then
      install -m 0644 "$base/$current/github/$unit" "$unitfile" || incomplete=true
    elif [[ -f $unitfile ]]; then
      unlink "$unitfile" || incomplete=true
    fi
    systemctl daemon-reload || incomplete=true
    if "$enabled"; then systemctl enable "$unit" || incomplete=true; fi
    if "$active"; then systemctl restart "$unit" && wait_github || incomplete=true; fi
  fi
  if [[ $stage =~ ^/opt/devstack-tools/releases/release-[a-zA-Z0-9]{8}$ &&
        ! $stage -ef $base/current && ! $stage -ef $base/previous ]]; then
    rm -rf -- "$stage" || incomplete=true
  fi
  if "$incomplete"; then echo 'Tools recovery incomplete. Check release links and GitHub service.' >&2; fi
  exit "$status"
}
trap recover EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

deactivate_github() {
  if "$had_unit"; then
    unit_changed=true
    systemctl disable --now "$unit"
    unlink "$unitfile"
    systemctl daemon-reload
  fi
  retire=$had_github
}
switch_release() {
  if [[ -f $base/$1/github/server.py ]]; then
    unit_changed=true
    install -m 0644 "$base/$1/github/$unit" "$unitfile"
    activate "$1" current
    systemctl daemon-reload
    systemctl enable "$unit"
    if ! systemctl restart "$unit"; then
      echo "GitHub relay unavailable. Check systemd status." >&2
      return 1
    fi
    wait_github
  else
    deactivate_github
    activate "$1" current
  fi
}
# Retire only the aliases owned by the earlier publisher. Preserve a list
# with the new release so that rollback can put back those exact aliases.
case "$1" in
  install|install-github|install-mail)
    with_github=false
    if [[ $1 == install-github ]] || { [[ $1 == install ]] && "$had_github"; }; then
      prepare_github
      with_github=true
    fi
    stage="$(mktemp -d "$base/releases/release-XXXXXXXX")"
    install -d -m 0755 "$stage/bin" "$stage/mail"
    install -m 0755 "$src/bin/devstack-mail" "$stage/bin/"
    for file in cli contract mailpit message; do
      install -m 0644 "$src/mail/$file.py" "$stage/mail/"
    done
    /usr/bin/python3 -I -S -B "$stage/mail/cli.py" --version
    if "$with_github"; then
      install -d -m 0755 "$stage/github"
      install -m 0755 "$src/bin/devstack-github" "$stage/bin/"
      install -m 0644 "$src/github/$unit" "$stage/github/"
      for file in client github_access github_connection github_installation github_projects github_relay github_store github_transport server; do
        install -m 0644 "$src/github/$file.py" "$stage/github/"
      done
      /usr/bin/python3 -ISB "$stage/github/client.py" --version
    fi
    for alias in "${aliases[@]}"; do
      if [[ -L $base/$alias && $(readlink "$base/$alias") == "current/$alias" ]]; then
        touch "$stage/.restore-$alias"
      fi
    done
    chmod 0755 "$stage"
    switching=true
    if [[ -n $current ]]; then activate "$current" previous; fi
    switch_release "releases/${stage##*/}"
    if [[ ! -L $base/bin ]]; then ln -s current/bin "$base/bin"; fi
    for alias in "${aliases[@]}"; do
      if [[ -f $stage/.restore-$alias ]]; then unlink "$base/$alias"; fi
    done
    ;;
  rollback)
    validate "$previous"
    [[ -n $current ]]
    if [[ -f $base/$previous/github/server.py ]]; then prepare_github; fi
    switching=true
    for alias in "${aliases[@]}"; do
      if [[ -f $base/$current/.restore-$alias ]]; then
        [[ ! -e $base/$alias && ! -L $base/$alias ]] || exit 1
        ln -s "current/$alias" "$base/$alias"
      fi
    done
    switch_release "$previous"
    ;;
  remove)
    [[ -n $current && -L $base/bin && ! -e $base/$current/playwright ]]
    switching=true
    deactivate_github
    # Only deactivate the CLI. Never recursively remove a shared installation.
    unlink "$base/bin"
    unlink "$base/current"
    ;;
esac
# Retire grants only once all other fallible switch operations have completed.
if "$retire"; then /usr/bin/python3 -ISB "$base/$current/github/server.py" retire-all; fi
trap - EXIT INT TERM HUP
