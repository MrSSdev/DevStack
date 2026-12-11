"""Publish the Windows Hosts inventory after verified local panel HTTPS."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from project_isolation_preflight import protected_control, protected_parents, read_control_json

INVENTORY_FILE = 'panel-domains.json'
CORE_NAME = 'devstack.local'
PAPERCLIP_NAME = 'paperclip.local'
CA = Path('/var/lib/devstack/ca/rootCA.pem')
RELEASE = Path('/opt/devstack/core-release.json')
HTTPS_PORT = 443
FIXED_PANELS = {CORE_NAME: '/', PAPERCLIP_NAME: '/api/health'}


def read_inventory(path, *, release=None):
    try:
        inventory = read_control_json(path)
    except FileNotFoundError:
        return None
    domains = inventory.get('domains')
    digest = inventory.get('coreReleaseSha256')
    if (set(inventory) != {'domains', 'coreReleaseSha256'}
            or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or domains not in ([CORE_NAME], [CORE_NAME, PAPERCLIP_NAME])):
        raise ValueError('Invalid DevStack panel domains inventory.')
    # An unrelated Hosts request after a Core replacement must not republish a
    # prior release's inventory. Migration refreshes only after live HTTPS passes.
    if digest != release_digest(protected_release() if release is None else release):
        return None
    return domains


def release_digest(release):
    return hashlib.sha256(release).hexdigest()


def probe(domain):
    path = FIXED_PANELS[domain]
    port = '' if HTTPS_PORT == 443 else f':{HTTPS_PORT}'
    try:
        result = subprocess.run(
            ['/usr/bin/curl', '--disable', '--silent', '--fail', '--include',
             '--noproxy', '*', '--proto', '=https', '--max-time', '3', '--max-filesize',
             '65536', '--cacert', str(CA), '--capath', str(CA.parent),
             '--resolve', f'{domain}:{HTTPS_PORT}:127.0.0.1',
             f'https://{domain}{port}{path}'],
            capture_output=True, timeout=4, check=False,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C'},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    head, separator, body = result.stdout.partition(b'\r\n\r\n')
    status = head.splitlines()[0].split() if head else []
    if result.returncode or not separator or status[1:2] != [b'200']:
        return None
    return head.lower().splitlines()[1:], body


def core_healthy(probe_panel, release):
    response = probe_panel(CORE_NAME)
    if response is None:
        return False
    headers, body = response
    witness = release_digest(release).encode('ascii')
    return b'x-devstack-core: ' + witness in headers and b'<div id="root"></div>' in body


def paperclip_healthy(probe_panel):
    response = probe_panel(PAPERCLIP_NAME)
    if response is None:
        return False
    _, body = response
    try:
        health = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(health, dict) and health.get('status') == 'ok'
        and health.get('deploymentMode') == 'authenticated'
        and health.get('deploymentExposure') == 'private'
        and isinstance(health.get('commit'), str)
        and bool(re.fullmatch(r'[0-9a-f]{40}', health['commit']))
    )


def protected_release():
    for protected in CA, RELEASE:
        protected_parents(protected)
        protected_control(protected, directory=False)
    return RELEASE.read_bytes()


def publish(path, write, lock):
    """Probe outside the project lock, then publish only verified names."""
    release = protected_release()
    if not core_healthy(probe, release):
        # Do not let a failed probe re-add cached names to a missing Windows block.
        # An authorized Core rollback owns deliberate withdrawal of this inventory.
        return False, 'Panel devstack.local nie został potwierdzony; bez synchronizacji wpisów.'
    confirmed = [CORE_NAME]
    if paperclip_healthy(probe):
        confirmed.append(PAPERCLIP_NAME)
    with lock():
        if protected_release() != release:
            return False, 'Wersja Core zmieniła się podczas sprawdzania adresów; ponów aktualizację Tools.'
        if confirmed != read_inventory(path, release=release):
            write(path, {'domains': confirmed, 'coreReleaseSha256': release_digest(release)})
    return True, 'DevStack Hosts: ' + ', '.join(confirmed)
