"""Publish the Windows Hosts inventory after verified local panel HTTPS."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from project_isolation_preflight import protected_control, protected_parents, read_control_json

INVENTORY_FILE = 'panel-domains.json'
CORE_NAME = 'devstack.local'
PAPERCLIP_NAME = 'paperclip.local'
CA = Path('/var/lib/devstack/ca/rootCA.pem')
RELEASE = Path('/opt/devstack/core-release.json')
HTTPS_PORT = 443
FIXED_PANELS = {CORE_NAME: '/', PAPERCLIP_NAME: '/api/health'}


@dataclass(frozen=True)
class ReleaseWitness:
    content: bytes
    identity: tuple[int, int, int]


def inventory_record(domains, release):
    return {'domains': domains, 'coreReleaseSha256': release_digest(release.content),
            'coreReleaseIdentity': list(release.identity)}


def record_matches(record, release):
    return (record['coreReleaseSha256'] == release_digest(release.content)
            and record['coreReleaseIdentity'] == list(release.identity))


def read_inventory_record(path):
    try:
        inventory = read_control_json(path)
    except FileNotFoundError:
        return None
    domains = inventory.get('domains')
    digest = inventory.get('coreReleaseSha256')
    identity = inventory.get('coreReleaseIdentity')
    if (set(inventory) != {'domains', 'coreReleaseSha256', 'coreReleaseIdentity'}
            or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or not isinstance(identity, list) or len(identity) != 3
            or any(type(value) is not int or value < 0 for value in identity) or identity[1] == 0
            or domains not in ([CORE_NAME], [CORE_NAME, PAPERCLIP_NAME])):
        raise ValueError('Invalid DevStack panel domains inventory.')
    return inventory


def read_inventory(path, *, release=None):
    inventory = read_inventory_record(path)
    if inventory is None:
        return None
    # An unrelated Hosts request after a Core replacement must not republish a
    # prior release's inventory. Migration refreshes only after live HTTPS passes.
    if not record_matches(inventory, protected_release() if release is None else release):
        return None
    return inventory['domains']


def release_digest(release):
    return hashlib.sha256(release).hexdigest()


def capture_browser_update(path, backup, write):
    """Record only a currently enrolled DevStack browser; never invent an enrollment."""
    record = read_inventory_record(path)
    if record is None or not record_matches(record, protected_release()):
        return
    if record['domains'] != [CORE_NAME]:
        raise ValueError('This Core updater cannot change a different panel enrollment.')
    write(backup, record)


def restore_browser_update(path, backup, write, lock):
    """Re-attest the restored release before making its known browser name eligible."""
    record = read_inventory_record(backup)
    release = protected_release()
    if (record is None or record['domains'] != [CORE_NAME]
            or not record_matches(record, release)
            or not confirm_core_browser(release, attempts=4)):
        raise ValueError('The restored devstack.local HTTPS browser panel is not ready.')
    # The caller holds the exclusive update lock; normal export and Tools defer.
    with lock():
        if protected_release() != release:
            raise ValueError('Core changed while checking the restored browser panel.')
        if record != read_inventory_record(path):
            write(path, record)


@contextmanager
def browser_commit_lock(lock_factory):
    """Retry only brief project-lock acquisition, never the state mutation."""
    for attempt in range(5):
        with ExitStack() as stack:
            try:
                stack.enter_context(lock_factory())
            except BlockingIOError:
                if attempt == 4:
                    raise
            else:
                yield
                return
        time.sleep(0.1)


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
    # Construction atomically replaces this file, even at the same revision.
    # A successor's receipt cannot match the previously installed directory.
    fd = os.open(RELEASE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        return ReleaseWitness(stream.read(), (info.st_dev, info.st_ino, info.st_ctime_ns))


def confirm_core_browser(release, *, attempts=1):
    for attempt in range(attempts):
        if core_healthy(probe, release.content):
            return True
        if attempt + 1 < attempts:
            time.sleep(0.25)
    return False


def verify_required_browser():
    """Read-only readiness witness for the fresh installer before it commits its site."""
    if not confirm_core_browser(protected_release(), attempts=4):
        raise ValueError('The trusted devstack.local HTTPS browser panel is not ready.')


def publish(path, write, lock, *, paperclip_supported=False, core_attempts=1):
    """Probe outside the project lock, then publish only verified names."""
    release = protected_release()
    if not confirm_core_browser(release, attempts=core_attempts):
        # Do not let a failed probe re-add cached names to a missing Windows block.
        # An authorized Core rollback owns deliberate withdrawal of this inventory.
        return False, 'Panel devstack.local nie został potwierdzony; bez synchronizacji wpisów.'
    confirmed = [CORE_NAME]
    # A private health payload proves application shape, not that this is the
    # supported existing Paperclip deployment. Keep it off in production until
    # the real protected provisioning contract can vouch for the browser vhost.
    if paperclip_supported and paperclip_healthy(probe):
        confirmed.append(PAPERCLIP_NAME)
    with lock():
        if protected_release() != release:
            return False, 'Wersja Core zmieniła się podczas sprawdzania adresów; ponów aktualizację Tools.'
        if confirmed != read_inventory(path, release=release):
            write(path, inventory_record(confirmed, release))
    return True, 'DevStack Hosts: ' + ', '.join(confirmed)
