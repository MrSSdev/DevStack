"""Publish the Windows Hosts inventory after verified local panel HTTPS."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from project_isolation_preflight import protected_control, protected_parents, read_control_json

INVENTORY_FILE = 'panel-domains.json'
CORE_NAME = 'devstack.local'
PAPERCLIP_NAME = 'paperclip.local'
CA = Path('/var/lib/devstack/ca/rootCA.pem')
RELEASE = Path('/opt/devstack/core-release.json')
HTTPS_PORT = 443
PAPERCLIP_REGISTRATION = Path('/etc/devstack/paperclip-browser-route.json')
PAPERCLIP_SITE = Path('/etc/nginx/sites-available/devstack-paperclip-browser.conf')
PAPERCLIP_ENABLED_SITE = Path('/etc/nginx/sites-enabled/devstack-paperclip-browser.conf')
PAPERCLIP_ROUTE_HEADER = b'x-devstack-paperclip-route'
PAPERCLIP_CANONICAL_UI_HEADER = b'x-devstack-paperclip-canonical-ui'
PAPERCLIP_CANONICAL_UI_VALUE = b'enforced-v1'
MAX_SITE_BYTES = 16384
FIXED_PANELS = {CORE_NAME: '/', PAPERCLIP_NAME: '/api/health'}


@dataclass(frozen=True)
class ReleaseWitness:
    content: bytes
    identity: tuple[int, int, int]


def is_digest(value, length):
    return isinstance(value, str) and len(value) == length and re.fullmatch(r'[0-9a-f]+', value) is not None


def route_witness(commit, bundle, backend_port):
    return hashlib.sha256(f'devstack-paperclip-browser-v2\n{commit}\n{bundle}\n{backend_port}'.encode()).hexdigest()


@dataclass(frozen=True)
class PaperclipRoute:
    commit: str
    server_bundle: str
    backend_port: int
    vhost_sha: str

    @property
    def witness(self):
        return route_witness(self.commit, self.server_bundle, self.backend_port)

    @property
    def inventory_identity(self):
        return hashlib.sha256(f'{self.witness}\n{self.vhost_sha}'.encode()).hexdigest()


def site_identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_enabled_paperclip_site():
    for path in (PAPERCLIP_SITE, PAPERCLIP_ENABLED_SITE):
        protected_parents(path)
    enabled = PAPERCLIP_ENABLED_SITE.lstat()
    if (not stat.S_ISLNK(enabled.st_mode) or enabled.st_uid != 0
            or os.readlink(PAPERCLIP_ENABLED_SITE) != str(PAPERCLIP_SITE)):
        raise ValueError('Paperclip browser site is not the fixed enabled configuration.')
    fd = os.open(PAPERCLIP_SITE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        site = os.fstat(fd)
        if (not stat.S_ISREG(site.st_mode) or site.st_uid != 0 or site.st_mode & 0o022
                or site.st_nlink != 1 or site.st_size > MAX_SITE_BYTES):
            raise ValueError('Paperclip browser site is not root-protected.')
        content = stream.read(MAX_SITE_BYTES + 1)
        if (len(content) > MAX_SITE_BYTES or site_identity(os.fstat(fd)) != site_identity(site)
                or site_identity(PAPERCLIP_SITE.lstat()) != site_identity(site)
                or site_identity(PAPERCLIP_ENABLED_SITE.lstat()) != site_identity(enabled)):
            raise ValueError('Paperclip browser site changed while being checked.')
    return hashlib.sha256(content).hexdigest()


def paperclip_route():
    # This is explicit protected provisioning input, not a discovery hint. The
    # caller independently verifies the loaded Nginx route and the pinned app.
    try:
        record = read_control_json(PAPERCLIP_REGISTRATION)
        if (set(record) != {'version', 'paperclipCommit', 'serverBundleSha256', 'backendPort', 'vhostSha256'}
                or type(record['version']) is not int or record['version'] != 2
                or not is_digest(record['paperclipCommit'], 40)
                or not is_digest(record['serverBundleSha256'], 64)
                or type(record['backendPort']) is not int or not 1024 <= record['backendPort'] <= 65535
                or not is_digest(record['vhostSha256'], 64)
                or read_enabled_paperclip_site() != record['vhostSha256']):
            return None
        return PaperclipRoute(record['paperclipCommit'], record['serverBundleSha256'],
                              record['backendPort'], record['vhostSha256'])
    except (OSError, ValueError):
        return None


def inventory_record(domains, release, *, paperclip_identity=None):
    record = {'domains': domains, 'coreReleaseSha256': release_digest(release.content),
              'coreReleaseIdentity': list(release.identity)}
    if domains == [CORE_NAME, PAPERCLIP_NAME]:
        if not is_digest(paperclip_identity, 64):
            raise ValueError('Missing the verified Paperclip browser enrollment.')
        record['paperclipRouteIdentity'] = paperclip_identity
    return record


def record_matches(record, release):
    return (record['coreReleaseSha256'] == release_digest(release.content)
            and record['coreReleaseIdentity'] == list(release.identity))


def publication_identity(release):
    # Include the installed file's identity: the same SHA can be installed again.
    return ':'.join([release_digest(release.content), *map(str, release.identity)])


def discard_browser_update(path, attempt, lock, sync):
    """Withdraw only a verified receipt belonging to this failed update attempt."""
    with lock():
        release = protected_release()
        if publication_identity(release) != attempt:
            raise ValueError('Core changed before the candidate browser receipt could be discarded.')
        record = read_inventory_record(path)
        if record is not None and record_matches(record, release):
            path.unlink()
            sync(path)


def read_inventory_record(path):
    try:
        inventory = read_control_json(path)
    except FileNotFoundError:
        return None
    domains = inventory.get('domains')
    digest = inventory.get('coreReleaseSha256')
    identity = inventory.get('coreReleaseIdentity')
    fields = {'domains', 'coreReleaseSha256', 'coreReleaseIdentity'}
    if domains == [CORE_NAME, PAPERCLIP_NAME]:
        fields.add('paperclipRouteIdentity')
    if (set(inventory) != fields
            or not is_digest(digest, 64)
            or not isinstance(identity, list) or len(identity) != 3
            or any(type(value) is not int or value < 0 for value in identity) or identity[1] == 0
            or domains not in ([CORE_NAME], [CORE_NAME, PAPERCLIP_NAME])
            or ('paperclipRouteIdentity' in fields and not is_digest(inventory.get('paperclipRouteIdentity'), 64))):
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
    if inventory['domains'] == [CORE_NAME, PAPERCLIP_NAME]:
        route = paperclip_route()
        if route is None or route.inventory_identity != inventory['paperclipRouteIdentity']:
            return [CORE_NAME]
    return inventory['domains']


def release_digest(release):
    return hashlib.sha256(release).hexdigest()


def capture_browser_update(path, backup, write):
    """Capture the current protected browser inventory, without creating an enrollment."""
    record = read_inventory_record(path)
    if record is None or not record_matches(record, protected_release()):
        return
    write(backup, record)


def restore_browser_update(path, backup, write, lock):
    """Re-attest the restored release before making its known browser name eligible."""
    record = read_inventory_record(backup)
    release = protected_release()
    if (record is None or not record_matches(record, release)
            or not confirm_core_browser(release, attempts=4)):
        raise ValueError('The restored devstack.local HTTPS browser panel is not ready.')
    # Restore a prior exact optional enrollment only; an unrelated new browser
    # registration can be witnessed by the normal Tools path, not by rollback.
    prior_identity = record.get('paperclipRouteIdentity')
    optional = observe_paperclip(identity=prior_identity) if prior_identity else None
    # The caller holds the exclusive update lock; normal export and Tools defer.
    with lock():
        if protected_release() != release:
            raise ValueError('Core changed while checking the restored browser panel.')
        restored = witnessed_record(release, optional)
        if restored != read_inventory_record(path):
            write(path, restored)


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


def core_healthy(probe_panel, release, *, private_callback=False):
    response = probe_panel(CORE_NAME)
    if response is None:
        return False
    headers, body = response
    if private_callback and b'x-devstack-github-callback: private-v1' not in headers:
        return False
    witness = release_digest(release).encode('ascii')
    return b'x-devstack-core: ' + witness in headers and b'<div id="root"></div>' in body


def paperclip_healthy(probe_panel, route):
    response = probe_panel(PAPERCLIP_NAME)
    if response is None:
        return False
    headers, body = response
    # The protected proxy and pinned backend attest separate properties.
    # An active route to a stock/misconfigured backend is not eligible.
    expected = {
        PAPERCLIP_ROUTE_HEADER: route.witness.encode('ascii'),
        PAPERCLIP_CANONICAL_UI_HEADER: PAPERCLIP_CANONICAL_UI_VALUE,
    }
    for name, value in expected.items():
        if [header for header in headers if header.partition(b':')[0] == name] != [name + b': ' + value]:
            return False
    try:
        health = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(health, dict) and health.get('status') == 'ok'
        and health.get('deploymentMode') == 'authenticated'
        and health.get('deploymentExposure') == 'private'
        and health.get('commit') == route.commit
    )


def observe_paperclip(*, identity=None):
    route = paperclip_route()
    if (route is not None and (identity is None or route.inventory_identity == identity)
            and paperclip_healthy(probe, route)):
        return route
    return None


def witnessed_record(release, optional):
    # Recheck the protected site and registration under the inventory lock.
    # No HTTPS or external process runs while this lock is held.
    if optional is not None and optional == paperclip_route():
        return inventory_record([CORE_NAME, PAPERCLIP_NAME], release, paperclip_identity=optional.inventory_identity)
    return inventory_record([CORE_NAME], release)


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


def confirm_core_browser(release, *, attempts=1, private_callback=False):
    for attempt in range(attempts):
        if core_healthy(probe, release.content, private_callback=private_callback):
            return True
        if attempt + 1 < attempts:
            time.sleep(0.25)
    return False


def verify_required_browser():
    """Wait for the new Nginx generation. Rollback still accepts the previous Core."""
    if not confirm_core_browser(protected_release(), attempts=4, private_callback=True):
        raise ValueError('Panel devstack.local nie został potwierdzony. Sprawdź HTTPS, wersję Core i obsługę powrotu z GitHub.')


def publish(path, write, lock, *, core_attempts=1, expected_attempt=None):
    """Probe outside the project lock, then publish only verified names."""
    release = protected_release()
    if expected_attempt is not None and publication_identity(release) != expected_attempt:
        return False, 'Core changed before publishing the candidate browser receipt.'
    if not confirm_core_browser(release, attempts=core_attempts):
        # Do not let a failed probe re-add cached names to a missing Windows block.
        # An authorized Core rollback owns deliberate withdrawal of this inventory.
        return False, 'Panel devstack.local nie został potwierdzony; bez synchronizacji wpisów.'
    optional = observe_paperclip()
    with lock():
        if protected_release() != release:
            return False, 'Wersja Core zmieniła się podczas sprawdzania adresów; ponów aktualizację Tools.'
        confirmed = witnessed_record(release, optional)
        if confirmed != read_inventory_record(path):
            write(path, confirmed)
    return True, 'DevStack Hosts: ' + ', '.join(confirmed['domains'])
