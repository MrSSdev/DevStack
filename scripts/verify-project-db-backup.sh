#!/usr/bin/env bash
# Verify a trusted backup in a disposable schema on the existing server.
set -Eeuo pipefail
if (( EUID != 0 )); then echo "Use sudo from the developer account." >&2; exit 2; fi
exec /usr/bin/python3 -ISB /opt/devstack/scripts/project_db.py verify "$@"
