#!/usr/bin/env python3
"""Read-only inventory for the Windows hosts bridge. No application API calls."""
import json
from pathlib import Path
import re
import sys

STATE = Path('/var/lib/devstack')


def export_domains(state=STATE):
    domains = ['devstack.local', 'paperclip.local']
    path = state / 'projects.json'
    registry = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    for project in registry.values():
        domain = project.get('domain', '')
        if isinstance(domain, str) and re.fullmatch(r'[a-z][a-z0-9-]{0,39}\.test', domain) and domain != 'devstack.test':
            domains.append(domain)
    return domains


if __name__ == '__main__':
    if sys.argv[1:] not in ([], ['--panel-domains-v2']):
        sys.exit(2)
    try:
        print(*export_domains(), sep='\n')
    except (OSError, ValueError, AttributeError):
        sys.exit(75)  # No partial inventory during a reload or corrupt state.
