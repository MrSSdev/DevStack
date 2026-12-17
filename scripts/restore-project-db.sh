#!/usr/bin/env bash
# Replace a registered schema from its own verified backup.
set -Eeuo pipefail
if (( EUID != 0 )); then echo "Use sudo from the developer account." >&2; exit 2; fi
exec /usr/bin/python3 -ISB /opt/devstack/scripts/project_db.py restore "$@"
