#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -ne 0 && $# -le 1 ]] || { echo 'Run bash install.sh [--github | --without-github] as the developer.' >&2; exit 2; }
case "${1-}" in
  '') mode=install;;
  --github) mode=install-github;;
  --without-github) mode=install-mail;;
  *) exit 2;;
esac
exec sudo -- /bin/bash "$(dirname -- "${BASH_SOURCE[0]}")/publish.sh" "$mode"
