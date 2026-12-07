#!/usr/bin/env python3
"""Export project domains and optionally distinguish tool aliases for Hosts Sync."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from tool_domains import CORE_DOMAIN, project_domains, read_aliases

print(CORE_DOMAIN)
for domain in sorted(project_domains()):
    print(domain)
if sys.argv[1:] == ['--tool-domains']:
    try:
        aliases = read_aliases()
    except (OSError, ValueError, RecursionError):
        print('DevStack tool domains skipped: cannot verify tool-domains.json.', file=sys.stderr)
    else:
        if aliases:
            for domain in sorted(aliases - project_domains(include_pending=True)):
                print('TOOL ' + domain)
