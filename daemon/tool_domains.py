"""Root-owned local DNS aliases for installed DevStack tools."""
import json
from pathlib import Path
import re

from project_isolation_preflight import DOMAIN as PROJECT_DOMAIN, read_control_json

STATE_DIR = Path('/var/lib/devstack')
ALIASES = STATE_DIR / 'tool-domains.json'
PROJECTS = STATE_DIR / 'projects.json'
CORE_DOMAIN = 'devstack.test'
TOOL_DOMAIN = re.compile(r'[a-z](?:[a-z0-9-]{0,38}[a-z0-9])?\.test')
PANEL_ALIASES = frozenset({'devstack.local', 'paperclip.local'})
MAX_ALIASES = 32


def valid_alias(domain):
    return isinstance(domain, str) and (domain in PANEL_ALIASES
                                       or (domain != CORE_DOMAIN and TOOL_DOMAIN.fullmatch(domain) is not None))


def project_domains(*, include_pending=False):
    try:
        state = json.loads(PROJECTS.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return set()
    return {domain for project in state.values()
            if include_pending or project.get('isolation_publish_pending') is not True
            if isinstance(domain := project.get('domain'), str)
            and domain != CORE_DOMAIN and PROJECT_DOMAIN.fullmatch(domain)}


def read_aliases():
    try:
        data = read_control_json(ALIASES)
    except FileNotFoundError:
        return set()
    if set(data) != {'domains'}:
        raise ValueError('Invalid DevStack tool domains file.')
    rows = data['domains']
    if (not isinstance(rows, list) or len(rows) > MAX_ALIASES or not all(valid_alias(row) for row in rows)
            or len(set(rows)) != len(rows)):
        raise ValueError('Invalid DevStack tool domains file.')
    return set(rows)


def register(domain, write):
    """Call under the Core project operations lock."""
    if not valid_alias(domain):
        raise ValueError('Expected a supported local alias.')
    if domain in project_domains(include_pending=True):
        return False
    aliases = read_aliases()
    if domain not in aliases:
        if len(aliases) == MAX_ALIASES:
            raise ValueError('DevStack tool domains limit reached.')
    # A repeat is also a sync signal for an already-running Linux watcher.
    write(ALIASES, {'domains': sorted(aliases | {domain})})
    return True


def unregister(domain, write):
    """Remove only a registered alias under the project operations lock."""
    if not valid_alias(domain):
        raise ValueError('Expected a supported local alias.')
    aliases = read_aliases()
    if domain in aliases:
        write(ALIASES, {'domains': sorted(aliases - {domain})})


def available_aliases():
    return read_aliases() - project_domains(include_pending=True)
