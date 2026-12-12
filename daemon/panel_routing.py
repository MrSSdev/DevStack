"""Fixed private ingress for the local Runner, never a browser alias."""

import os
from pathlib import Path
import stat
import tempfile

from project_isolation_preflight import protected_control, protected_parents

MANAGER_SITE = Path('/etc/nginx/sites-available/devstack-manager.conf')
MANAGER_LINK = Path('/etc/nginx/sites-enabled/devstack-manager.conf')
HOSTS = Path('/etc/hosts')
PRIVATE_HOST = b'devstack.test'
PRIVATE_ROW = b'127.0.0.1 devstack.test # DevStack internal Runner only\n'
HTTP_PREFIX = b"    listen 127.0.0.1:80;\n    server_name devstack.test;\n"
HTTPS_PREFIX = b"    listen 127.0.0.1:443 ssl;\n    server_name devstack.test;\n"
LEGACY_HTTP = b"    return 308 https://devstack.test$request_uri;\n"
RETIRED_HTTP = b"    return 404; # DevStack browser is devstack.local\n"
PRIVATE_GUARD = (
    b"    # DevStack private Runner transport; not a browser panel.\n"
    b"    if ($ssl_server_name != devstack.test) { return 421; }\n"
    b"    if ($http_host != devstack.test) { return 421; }\n"
    b'    if ($uri !~ "^/api/runner/v1/connect/[0-9a-f-]{36}$") { return 404; }\n'
)


def manager_route(current, *, private):
    """Switch only the two known owned vhost prefixes, preserving all other bytes."""
    if (current.count(HTTP_PREFIX) != 1 or current.count(HTTPS_PREFIX) != 1
            or current.count(b'server_name devstack.test;') != 2):
        raise ValueError('The installed DevStack manager sites do not match the supported layout.')
    old = current.count(HTTP_PREFIX + LEGACY_HTTP) == 1 and PRIVATE_GUARD not in current
    new = (current.count(HTTP_PREFIX + RETIRED_HTTP) == 1
           and current.count(HTTPS_PREFIX + PRIVATE_GUARD) == 1)
    if old == new:
        raise ValueError('Unrecognized DevStack browser/private route state.')
    if private and old:
        return (current.replace(HTTP_PREFIX + LEGACY_HTTP, HTTP_PREFIX + RETIRED_HTTP)
                .replace(HTTPS_PREFIX, HTTPS_PREFIX + PRIVATE_GUARD))
    if not private and new:
        return (current.replace(HTTP_PREFIX + RETIRED_HTTP, HTTP_PREFIX + LEGACY_HTTP)
                .replace(HTTPS_PREFIX + PRIVATE_GUARD, HTTPS_PREFIX))
    return current


def private_hosts_content(current):
    """Supply the WSL/Linux-only transport name; do not shadow any extra address."""
    found = False
    for line in current.splitlines():
        terms = line.split(b'#', 1)[0].split()
        if len(terms) >= 2 and PRIVATE_HOST in (name.lower().rstrip(b'.') for name in terms[1:]):
            if terms[0] != b'127.0.0.1':
                raise ValueError('Existing private Runner name does not map only to IPv4 loopback.')
            found = True
    if found:
        return current
    return current + (b'\n' if current and not current.endswith(b'\n') else b'') + PRIVATE_ROW


def read_owned(path, mode=None):
    protected_parents(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK), 'rb') as channel:
        info = os.fstat(channel.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or info.st_mode & 0o022 or (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
            raise ValueError('Unsafe local routing file.')
        data = channel.read(262145)
    if len(data) > 262144:
        raise ValueError('Local routing file is unexpectedly large.')
    return data, info


def replace_owned(path, before, info, replacement):
    fd, temporary = tempfile.mkstemp(prefix='.devstack-routing-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as channel:
            os.fchown(channel.fileno(), info.st_uid, info.st_gid)
            os.fchmod(channel.fileno(), stat.S_IMODE(info.st_mode))
            channel.write(replacement)
            channel.flush()
            os.fsync(channel.fileno())
        data, live = read_owned(path)
        if data != before or (live.st_dev, live.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError('Local routing file changed while preparing it.')
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def remember_private_runner_host():
    # devstackd is already local root and runs once per WSL service start.
    # This is not a request operation; no request supplies a hostname or file.
    before, info = read_owned(HOSTS)
    updated = private_hosts_content(before)
    if updated != before:
        replace_owned(HOSTS, before, info, updated)


def update_manager_site(mode, backup):
    protected_parents(MANAGER_LINK)
    if not MANAGER_LINK.is_symlink() or MANAGER_LINK.readlink() != MANAGER_SITE:
        raise ValueError('DevStack manager site is not the expected enabled link.')
    protected_parents(backup)
    protected_control(backup.parent, directory=True)
    if stat.S_IMODE(backup.parent.stat().st_mode) != 0o700:
        raise ValueError('DevStack routing history is not private.')
    before, info = read_owned(MANAGER_SITE)
    if mode == 'restore-site':
        original, _ = read_owned(backup, 0o600)
        if before == original:
            return False
        if before not in (manager_route(original, private=True), manager_route(original, private=False)):
            raise ValueError('DevStack manager site changed independently; not restoring it.')
        replace_owned(MANAGER_SITE, before, info, original)
        return True
    if mode not in ('private-site', 'legacy-site'):
        raise ValueError('Invalid local routing transition.')
    updated = manager_route(before, private=(mode == 'private-site'))
    if updated == before:
        return False
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'wb') as channel:
        channel.write(before)
        channel.flush()
        os.fsync(channel.fileno())
    sync_directory(backup.parent)
    replace_owned(MANAGER_SITE, before, info, updated)
    return True
