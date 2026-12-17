#!/usr/bin/env bash
# No project-controlled code runs as root. The implementation is part of installed Core.
set -euo pipefail
if [[ $EUID != 0 || $# != 2 || ! $1 =~ ^[a-z][a-z0-9-]{1,39}$ || ! $2 =~ ^(enable|disable)$ ]]; then
    echo 'Usage: sudo bash scripts/project-db-owner.sh <slug> enable|disable' >&2
    exit 2
fi
exec /usr/bin/python3 -ISB /opt/devstack/daemon/project_removal.py owner "$1" "$2"
