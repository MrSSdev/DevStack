#!/usr/bin/env bash
# Publish only the fixed Mail CLI inventory. Keep prior releases for rollback.
set -Eeuo pipefail
umask 022
base=/opt/devstack-tools
src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ $EUID == 0 && $# == 1 && -n ${SUDO_USER:-} && $SUDO_USER != root ]]
case "$1" in install|remove|rollback) ;; *) exit 2;; esac
if [[ ! -e $base && ! -L $base && $1 == install ]]; then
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
  ln -s "$1" "$base/.activate-$$"
  mv -Tf "$base/.activate-$$" "$base/$2"
}
current=''
if [[ -L $base/current ]]; then
  current="$(readlink "$base/current")"
  validate "$current"
elif [[ -e $base/current ]]; then exit 1; fi
if [[ -e $base/bin || -L $base/bin ]]; then
  [[ $(readlink "$base/bin") == current/bin ]]
fi
# Retire only the aliases owned by the earlier publisher. Preserve a list
# with the new release so that rollback can put back those exact aliases.
aliases=(playwright browsers skills)
case "$1" in
  install)
    stage="$(mktemp -d "$base/releases/release-XXXXXXXX")"
    install -d -m 0755 "$stage/bin" "$stage/mail"
    install -m 0755 "$src/bin/devstack-mail" "$stage/bin/"
    for file in cli contract mailpit message; do
      install -m 0644 "$src/mail/$file.py" "$stage/mail/"
    done
    /usr/bin/python3 -I -S -B "$stage/mail/cli.py" --version
    for alias in "${aliases[@]}"; do
      if [[ -L $base/$alias && $(readlink "$base/$alias") == "current/$alias" ]]; then
        touch "$stage/.restore-$alias"
      fi
    done
    chmod 0755 "$stage"
    if [[ -n $current ]]; then activate "$current" previous; fi
    activate "releases/${stage##*/}" current
    if [[ ! -L $base/bin ]]; then ln -s current/bin "$base/bin"; fi
    for alias in "${aliases[@]}"; do
      if [[ -f $stage/.restore-$alias ]]; then unlink "$base/$alias"; fi
    done
    ;;
  rollback)
    previous="$(readlink "$base/previous")"
    validate "$previous"
    [[ -n $current ]]
    for alias in "${aliases[@]}"; do
      if [[ -f $base/$current/.restore-$alias ]]; then
        [[ ! -e $base/$alias && ! -L $base/$alias ]] || exit 1
        ln -s "current/$alias" "$base/$alias"
      fi
    done
    activate "$previous" current
    ;;
  remove)
    [[ -n $current && -L $base/bin && ! -e $base/$current/playwright ]]
    # Only deactivate the CLI. Never recursively remove a shared installation.
    unlink "$base/bin"
    unlink "$base/current"
    ;;
esac
