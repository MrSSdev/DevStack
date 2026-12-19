#!/usr/bin/env bash
# Back up a registered MariaDB project. Keep the historical CLI.
set -Eeuo pipefail
if (( EUID != 0 )); then echo "Use sudo from the developer account." >&2; exit 2; fi
exec /usr/bin/python3 -ISB /opt/devstack/scripts/project_db.py backup "$@"
