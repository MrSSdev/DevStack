#!/usr/bin/env bash
# Run a hosted Noble fixture with its normal signed indexes and package choices.
set -euo pipefail
source /etc/os-release
[[ $ID == ubuntu && $VERSION_CODENAME == noble && $EUID == 0 ]]

apt-get() (
  set -euo pipefail
  case "$1" in
    # Retry transient HTTP failures only during acquisition. Keep the same
    # signed sources and require every index before running the installer.
    update) exec /usr/bin/apt-get --error-on=any -o Acquire::Retries=5 "$@" ;;
    install) ;;
    *) echo "Unsupported fixture apt-get command: $1" >&2; exit 1 ;;
  esac

  # Only the runner's dedicated Ubuntu mirror list may be overlaid. Reject
  # different source layouts before acquiring anything. Leave PPAs alone.
  local mirrors=/etc/apt/apt-mirrors.txt
  [[ -f $mirrors && ! -L $mirrors ]]
  /usr/bin/apt-get indextargets --format '$(ORIGIN)|$(SITE)|$(TRUSTED)|$(RELEASE)' 'Identifier: Packages' |
    awk -F'|' -v site="mirror+file:$mirrors" '
      $1 == "Ubuntu" || $2 == site {
        if ($1 != "Ubuntu" || $2 != site || $3 != "yes" || $4 !~ /^noble(-(updates|security|backports))?$/) exit 1
        found = 1
      }
      END { if (!found) exit 1 }
    ' || { echo 'Unsupported Noble fixture package indexes' >&2; exit 1; }

  local work
  work=$(mktemp -d /var/tmp/devstack-noble-apt.XXXXXXXX)
  trap 'rm -rf -- "$work"' EXIT
  chmod 0755 "$work"
  mkdir -m 0755 "$work/archives"
  printf '%s\n' https://azure.archive.ubuntu.com/ubuntu/ > "$work/mirrors"
  chmod 0644 "$work/mirrors"
  local archives="Dir::Cache::archives=$work/archives"

  # Keep the index URIs (including security), keyrings and digests intact.
  # The private mount disappears when the download process exits. dpkg and
  # its maintainer scripts run once, in the original mount namespace.
  unshare --mount --propagation private bash -eu -c '
    mount --bind "$1" "$2"
    shift 2
    exec /usr/bin/apt-get --download-only -o Acquire::Retries=5 "$@"
  ' bash "$work/mirrors" "$mirrors" -o "$archives" "$@"
  /usr/bin/apt-get --no-download -o "$archives" "$@"
)
export -f apt-get
"$@"
