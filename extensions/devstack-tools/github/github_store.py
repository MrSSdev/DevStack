"""Private state shared by the root administrator and the optional relay."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
import time

ROOT = Path('/var/lib/devstack/github-service')
REGISTRY = Path('/var/lib/devstack/projects.json')
CONFIG = Path('/etc/devstack/server.json')
AUTH = Path('/etc/devstack/auth.mode')
RUNTIME = Path('/run/devstack-tools-github')


def require(ok):
    if not ok:
        raise ValueError('Unsafe GitHub state')


def encoded(data):
    return (json.dumps(data, sort_keys=True) + '\n').encode()


def directory(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o022 and path.resolve(strict=True) == path)


def read(path, default=None, *, required=False):
    try:
        directory(path.parent)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if required:
            raise
        return default
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and info.st_nlink == 1 and not info.st_mode & 0o077 and info.st_size <= 4194304)
        data = f.read(4194305)
        require(len(data) <= 4194304)
        return json.loads(data)


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, data):
    directory(path.parent, create=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.transaction-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(encoded(data))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextmanager
def lock():
    directory(ROOT, create=True)
    with (ROOT / 'service.lock').open('a') as f:
        until = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise
                time.sleep(.025)
        yield


def enabled():
    return AUTH.read_text().strip() == 'required'
