#!/usr/bin/env python3
"""Export project domains and optionally distinguish tool aliases for Hosts Sync."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from tool_domains import CORE_DOMAIN, available_aliases, project_domains

print(CORE_DOMAIN)
for domain in sorted(project_domains()):
    print(domain)
if sys.argv[1:] == ['--tool-domains']:
    for domain in sorted(available_aliases()):
        print('TOOL ' + domain)
