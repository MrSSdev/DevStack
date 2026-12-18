"""Private, attempt-scoped Native checkouts for Paperclip freshWorkspaceVersion 1."""
from contextlib import contextmanager
import ctypes
import json
import os
import resource
import stat

from project_access import descriptor_path, visit
from project_data_views import MAX_CHECKOUT_ENTRIES, checkout_mount_id, validate_shared_tree
from project_executor import DEVELOPER_FILE_BYTES, EXECUTOR_FILE_BYTES
from project_mounts import DIR_FLAGS, mount_id
from project_runtime_identity import SESSION_STATE, sync_directory

STORE = SESSION_STATE.with_name('paperclip-fresh')
MAX_COPY_BYTES = 2 * 1024**3
SMALL_FILE = 64 * 1024


def require_space(store, size=0):
    # Leave room for both workers and the protected session journal.
    stats = os.statvfs(store)
    if stats.f_bavail * stats.f_frsize < 128 * 1024**2 + 2 * size or stats.f_favail < 1024:
        raise ValueError('Insufficient free space for Retry')


@contextmanager
def persist_checkout(target):
    # Thousands of individual fsyncs can exceed Paperclip's start gate.
    # Flush data and directory metadata together on the destination mount.
    # The protected receipt is published separately, only after success.
    # Open before the first write so the kernel's writeback error cursor
    # covers the complete copy, including data flushed in the background.
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        yield
        if ctypes.CDLL(None, use_errno=True).syncfs(fd) != 0:
            raise OSError(ctypes.get_errno(), 'Retry checkout sync failed')
    finally:
        os.close(fd)


def copy_file(child, info, parent, name, developer, mode):
    # Reopen only the validated source descriptor. The destination directory
    # is private to this attempt and the new leaf must not already exist.
    src = os.open(descriptor_path(child), os.O_RDONLY)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        out = os.open(name, flags, 0o600, dir_fd=parent)
        try:
            left = info.st_size
            while left:
                if info.st_size <= SMALL_FILE:
                    chunk = os.read(src, left)
                    count = os.write(out, chunk)
                    if count != len(chunk):
                        raise ValueError('Short Retry write')
                else:
                    count = os.copy_file_range(src, out, min(left, 8 * 1024**2))
                if not count:
                    raise ValueError('Short Retry source')
                left -= count
            after = os.fstat(src)
            if (after.st_ctime_ns, after.st_size) != (info.st_ctime_ns, info.st_size):
                raise ValueError('Retry file changed during copy')
            os.fchown(out, *developer)
            os.fchmod(out, mode)
        finally:
            os.close(out)
    finally:
        os.close(src)


def copy_checkout(root, target, mapping):
    """Copy the already validated descriptor tree. No link to the original."""
    device = mount_id(root)
    remaining = MAX_COPY_BYTES
    directories = []
    links = {}
    parent = previous = None
    try:
        for index, (parts, child) in enumerate(visit(root)):
            info = os.fstat(child)
            if (index >= MAX_CHECKOUT_ENTRIES or checkout_mount_id(child) != device
                    or (info.st_uid, info.st_gid) != mapping.developer):
                raise ValueError('Retry source changed')
            regular = stat.S_ISREG(info.st_mode)
            require_space(target.parent, info.st_size if regular else 0)
            if not stat.S_ISDIR(info.st_mode) and info.st_nlink != 1:
                if not regular or info.st_nlink < 2:
                    raise ValueError('Invalid Retry link')
                key = info.st_dev, info.st_ino
                expected, count = links.get(key, (info.st_nlink, 0))
                if expected != info.st_nlink or count >= expected:
                    raise ValueError('Retry link count changed')
                links[key] = expected, count + 1
            # target is reachable only by the owner service. visit never descends
            # through links. Never resolve a source pathname after validating it.
            mode = stat.S_IMODE(info.st_mode) & 0o777
            if stat.S_ISDIR(info.st_mode):
                dest = target.joinpath(*parts)
                dest.mkdir(mode=0o700)
                directories.append((dest, mode))
            elif stat.S_ISLNK(info.st_mode):
                dest = target.joinpath(*parts)
                dest.symlink_to(os.readlink('', dir_fd=child))
                os.lchown(dest, *mapping.developer)
            elif regular:
                remaining -= info.st_size
                if remaining < 0 or info.st_size > DEVELOPER_FILE_BYTES:
                    raise ValueError('Retry source exceeds checkout limit')
                # Siblings share one destination descriptor. Check the complete
                # parent tuple when traversal returns from a nested directory.
                if parts[:-1] != previous:
                    if parent is not None:
                        old, parent = parent, None
                        os.close(old)
                    previous = parts[:-1]
                    parent = os.open(target.joinpath(*previous), DIR_FLAGS)
                copy_file(child, info, parent, parts[-1], mapping.developer, mode)
            else:
                raise ValueError('Unsupported Retry node')
    finally:
        if parent is not None:
            os.close(parent)
    if any(expected != count for expected, count in links.values()):
        raise ValueError('Retry file linked outside the checkout')
    for directory, mode in reversed(directories):
        os.chown(directory, *mapping.developer, follow_symlinks=False)
        directory.chmod(mode)


def checkout_at(store, root, mapping, request, marker):
    from paperclip_pc01 import uuid
    from project_executor_sessions import private_directory, private_file, replace_private, encoded

    attempt, fingerprint = marker['native_fresh']
    info = os.fstat(root)
    scope = dict(attempt=uuid(attempt), fingerprint=fingerprint, agent=marker['native_agent_id'],
                 project=request['project_id'], binding=marker['paperclip_binding'],
                 checkout=[info.st_dev, info.st_ino], developer=list(mapping.developer))
    require_space(store.parent)
    store.mkdir(mode=0o700, exist_ok=True)
    private_directory(store)
    record = store / attempt
    target = record / 'checkout'
    receipt = record / 'ready.json'
    try:
        # Atomic claim even across owner channels. A crash before ready.json
        # leaves an unusable attempt, never an invitation to recopy or merge.
        record.mkdir(mode=0o700)
    except FileExistsError:
        private_directory(record)
        with os.fdopen(private_file(receipt, 2048), 'rb') as stream:
            saved = json.load(stream)
        if saved.get('scope') != scope or saved.get('firstRun') == marker['run_id']:
            raise ValueError('Retry attempt replay or workspace scope changed')
    else:
        private_directory(record)
        sync_directory(store.parent)
        sync_directory(store)
        with persist_checkout(target):
            copy_checkout(root, target, mapping)
        saved = dict(scope=scope, firstRun=marker['run_id'])
        replace_private(receipt, encoded(saved))
    return os.open(target, DIR_FLAGS)


@contextmanager
def fresh_checkout(root, mapping, request, marker):
    # Inside the already admitted systemd worker. The original source,
    # lease, service selection, access mode and Stop fence remain pinned.
    from paperclip_pc01 import require_worker_window
    require_worker_window(marker)
    validate_shared_tree(root, mapping, mount_id(root), checkout=True)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    if (soft, hard) != (EXECUTOR_FILE_BYTES, DEVELOPER_FILE_BYTES):
        raise ValueError('Unexpected Retry preparation limit')
    resource.setrlimit(resource.RLIMIT_FSIZE, (hard, hard))
    try:
        fd = checkout_at(STORE, root, mapping, request, marker)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, soft if request['profile'] == 'read-only' else hard))
    try:
        validate_shared_tree(fd, mapping, mount_id(fd), checkout=True)
        require_worker_window(marker)
        yield fd
    finally:
        os.close(fd)
