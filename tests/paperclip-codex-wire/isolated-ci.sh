#!/usr/bin/env bash
set -euo pipefail

# Collect only socket paths on the disposable host before entering a fresh
# network namespace. The inner check refuses any visible host pathname socket.
if [[ ${1:-} != --inside ]]; then
  test "$#" -ge 1
  test "$(id -u)" -ne 0
  script=$(realpath -- "${BASH_SOURCE[0]}")
  probe_dir=$(mktemp -d /tmp/pc100-host-socket-XXXXXX)
  trap 'rm -f -- "$probe_dir/socket"; rmdir -- "$probe_dir"' EXIT
  python3 - "$probe_dir/socket" <<'PY'
import socket
import sys

with socket.socket(socket.AF_UNIX) as probe:
    probe.bind(sys.argv[1])
PY
  test -S "$probe_dir/socket"
  # Paths under the temporary mounts are tested by absence below. Keep the
  # host socket inventory on stdin and never print its contents.
  python3 - <<'PY' | sudo -- unshare --mount --propagation private --net --pid --fork --kill-child --mount-proc \
    bash "$script" --inside "$(id -u)" "$(id -g)" "$PATH" "$probe_dir/socket" "$@"
from pathlib import Path
import sys

for line in Path("/proc/net/unix").read_bytes().splitlines()[1:]:
    parts = line.split(None, 7)
    if len(parts) == 8 and parts[7].startswith(b"/"):
        sys.stdout.buffer.write(parts[7] + b"\0")
PY
  exit
fi

shift
uid=$1
gid=$2
program_path=$3
host_probe=$4
shift 4
test "$(id -u)" -eq 0
test "$(readlink -f /var/run)" = /run

# Cover the host's runtime, temporary and shared-memory directories without
# changing their mounts on the host. The fixtures create their own endpoints.
mount -t tmpfs -o mode=0755,nosuid,nodev tmpfs /run
for directory in /tmp /var/tmp /dev/shm; do
  mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs "$directory"
done
ip link set dev lo up

# The inventory compares only paths in the original host socket table.
# Root checks existence too, including paths the test user could not stat.
while IFS= read -r -d '' path; do
  if [[ -S "$path" ]]; then
    echo 'A pre-existing host pathname socket is still visible inside the test mounts' >&2
    exit 1
  fi
done
test ! -e "$host_probe"
echo 'Private mounts hid the host socket probe and the original pathname socket inventory'

exec setpriv --reuid="$uid" --regid="$gid" --clear-groups --no-new-privs \
  env -i PATH="$program_path" LANG=C.UTF-8 TMPDIR=/var/tmp PC100_REQUIRE_LOOPBACK_NAMESPACE=1 \
  bash -euc '
    [[ $(ip -o link show | cut -d: -f2 | tr -d " ") == lo ]]
    [[ -z $(ip -4 route show default) && -z $(ip -6 route show default) ]]
    [[ $(awk "/^Groups:/ {print NF}" /proc/self/status) == 1 ]]
    [[ $(awk "/^NoNewPrivs:/ {print \$2}" /proc/self/status) == 1 ]]
    echo "No supplementary groups. Network namespace has only loopback and no default routes"
    exec "$@"
  ' bash "$@" </dev/null
