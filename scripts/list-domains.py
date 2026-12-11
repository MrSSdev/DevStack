#!/usr/bin/env python3
"""Export local DNS names for the existing Windows Hosts Event Sync."""
import json
from pathlib import Path
import re
import sys

# Reuse Core's installed descriptor-based reader for root-owned control state.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from panel_domains import INVENTORY_FILE, read_inventory

STATE_DIR = Path('/var/lib/devstack')
V2_ARGUMENT = '--panel-domains-v2'
PROJECT_DOMAIN = re.compile(r'[a-z][a-z0-9-]{0,39}\.test')


def export_domains(state_dir, *, panels_v2=False):
    local_panels = read_inventory(state_dir / INVENTORY_FILE) if panels_v2 else None
    # Preserve the exact existing .test DNS identity while the protected
    # native Runner still resolves it for WSS; it is not the browser default.
    panels = [*(local_panels or ()), 'devstack.test']
    path = state_dir / 'projects.json'
    if not path.exists():
        return panels

    state = json.loads(path.read_text(encoding='utf-8'))
    projects = []
    for project in state.values():
        if project.get('isolation_publish_pending') is True:
            continue
        domain = project.get('domain', '')
        if isinstance(domain, str) and PROJECT_DOMAIN.fullmatch(domain) and domain != 'devstack.test':
            projects.append(domain)
    return panels + projects


def hosts_export(state_dir, *, panels_v2):
    if not panels_v2:
        return export_domains(state_dir)

    from project_executor_sessions import CoreUpdateBusy, update_read_lock

    # A successor starting during a code swap must not downgrade an existing
    # Windows browser mapping based on an uncommitted installed release.
    try:
        with update_read_lock():
            return export_domains(state_dir, panels_v2=True)
    except CoreUpdateBusy:
        return None


if __name__ == '__main__':
    try:
        domains = hosts_export(STATE_DIR, panels_v2=(sys.argv[1:] == [V2_ARGUMENT]))
        if domains is None:
            sys.exit(75)
        for domain in domains:
            print(domain)
    except (OSError, ValueError, RuntimeError, RecursionError):
        print('Cannot read the DevStack domains inventory.', file=sys.stderr)
        sys.exit(1)
