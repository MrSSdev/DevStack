#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -ne 0 && $# == 0 ]] || { echo 'Run bash install.sh as the developer.' >&2; exit 2; }
exec sudo -- /bin/bash "$(dirname -- "${BASH_SOURCE[0]}")/publish.sh" install
