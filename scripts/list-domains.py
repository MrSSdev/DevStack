#!/usr/bin/env python3
"""Export local DNS names for the existing Windows Hosts Event Sync."""
import json
from pathlib import Path
import re
import sys

# Reuse Core's installed descriptor-based reader for root-owned control state.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from project_isolation_preflight import read_control_json

STATE_DIR = Path('/var/lib/devstack')
PANEL_INVENTORY = 'panel-domains.json'
V2_ARGUMENT = '--panel-domains-v2'
PROJECT_DOMAIN = re.compile(r'[a-z][a-z0-9-]{0,39}\.test')


def read_panel_inventory(path):
    try:
        inventory = read_control_json(path)
    except FileNotFoundError:
        return ['devstack.test']

    domains = inventory.get('domains')
    if set(inventory) != {'domains'} or domains not in (
        ['devstack.local'], ['devstack.local', 'paperclip.local'],
    ):
        raise ValueError('Invalid DevStack panel domains inventory.')
    return domains


def export_domains(state_dir, *, panels_v2=False):
    panels = read_panel_inventory(state_dir / PANEL_INVENTORY) if panels_v2 else ['devstack.test']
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


if __name__ == '__main__':
    try:
        for domain in export_domains(STATE_DIR, panels_v2=(sys.argv[1:] == [V2_ARGUMENT])):
            print(domain)
    except (OSError, ValueError, RecursionError):
        print('Cannot read the DevStack domains inventory.', file=sys.stderr)
        sys.exit(1)
