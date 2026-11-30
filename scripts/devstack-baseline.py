#!/usr/bin/env python3
"""Seal or verify a protected installed-code backup of the reviewed #57 baseline."""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys

BACKUPS = Path('/var/backups/devstack')
INSTALLED = Path('/opt/devstack')
# SHA-256 of sorted (installed pathname, NUL, SHA-256 of bytes) for
# the 43 tracked files deployed by scripts/install.sh at 42d48173b4e4.
# Vite's generated index and assets are sealed with the full backup.
BASELINE = '58be629590a30d64a7dba327c39adc7151c0789a1185b2fabc18c40501f9f6ec'
# Same installed-file digest format for the session-aware a8e7fc9 release.
# It is used only to recognize legacy cache during an upgrade.
SESSION_BASELINE = '25026a6ce6cd02423a55e63504c89677dd90f7072b8e2a98517e03ec5ca34fdf'
SEAL = 'baseline-42d4817.sha256'
ASSET_TYPES = {'.js', '.css', '.svg', '.woff2', '.woff', '.png', '.jpg', '.webp', '.map', '.ico'}
MAX_ENTRIES = 1024
MAX_BYTES = 64 * 1024 * 1024
CACHE_MODULES = {
    'daemon/__pycache__': frozenset({
        'devstackd', 'extension_instruction_worker', 'extension_instructions',
        'extension_manifest', 'managed_services', 'project_access', 'project_data_views',
        'project_executor', 'project_executor_sessions', 'project_frameworks', 'project_http',
        'project_idmap', 'project_isolation_preflight', 'project_lifecycle', 'project_mounts',
        'project_pilot', 'project_registered_executor', 'project_runtime',
        'project_runtime_identity', 'wsl_ca',
    }),
    'framework-installers/__pycache__': frozenset({'common', 'registry', 'runner'}),
    'framework-installers/laravel/__pycache__': frozenset({'__init__', 'adapter'}),
}
CACHE_NAME = re.compile(r'([a-z_]+)\.' + re.escape(sys.implementation.cache_tag)
                        + r'(?:\.opt-[12])?\.pyc\Z')
MAX_CACHE_BYTES = 4 * 1024 * 1024


def protected(path, *, directory, mode=None):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid or info.st_gid or info.st_mode & 0o022
            or not directory and info.st_nlink != 1
            or mode is not None and stat.S_IMODE(info.st_mode) != mode):
        raise ValueError(f'Unsafe baseline path: {path} (owner {info.st_uid}:{info.st_gid}, '
                         f'mode {stat.S_IMODE(info.st_mode):04o}, links {info.st_nlink})')
    return info


def walk_error(error):
    raise error


def protected_tree(tree, *, omit=frozenset()):
    for parent in reversed(tree.parents):
        protected(parent, directory=True)
    protected(tree, directory=True, mode=0o755)
    files = {}
    entries = []
    total = 0

    for directory, dirs, names in os.walk(tree, followlinks=False, onerror=walk_error):
        if len(entries) + len(dirs) + len(names) > MAX_ENTRIES:
            raise ValueError('Baseline tree exceeds the entry limit')
        for name in dirs + names:
            path = Path(directory) / name
            relative = path.relative_to(tree).as_posix()
            if relative in omit:
                # Only a caller that has checked the exact cache directory
                # and all its children can use this projection.
                dirs.remove(name)
                continue
            if not re.fullmatch(r'[A-Za-z0-9_./-]+', relative):
                raise ValueError('Unexpected baseline pathname')
            if name in dirs:
                protected(path, directory=True, mode=0o755)
                entries.append((relative + '/', b''))
                continue
            info = protected(path, directory=False, mode=0o644)
            total += info.st_size
            if total > MAX_BYTES:
                raise ValueError('Baseline tree exceeds the size limit')
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').digest()
            files[relative] = digest
            entries.append((relative, digest))
    return files, entries


def fingerprint(entries):
    digest = hashlib.sha256()
    for name, value in sorted(entries):
        digest.update(name.encode('ascii') + b'\0' + value)
    return digest.hexdigest()


def installed_release(tree, files):
    assets = {name for name in files if name.startswith('public/assets/')}
    index = 'public/index.html'
    tracked = {name: content for name, content in files.items() if name not in assets and name != index}
    if (not assets or any(Path(asset).suffix not in ASSET_TYPES for asset in assets)
            or index not in files
            or b'<div id="root"></div>' not in (tree / index).read_bytes()):
        return None
    digest = fingerprint(tracked.items())
    if len(tracked) == 43 and digest == BASELINE:
        return '57'
    if len(tracked) == 48 and digest == SESSION_BASELINE:
        return '58'
    return None


def baseline_digest(tree):
    files, entries = protected_tree(tree)
    if installed_release(tree, files) != '57':
        raise ValueError('Installed code does not match the supported #57 baseline')
    return fingerprint(entries)


def cache_paths(tree):
    paths = []
    for directory, dirs, names in os.walk(tree, followlinks=False, onerror=walk_error):
        for name in dirs + names:
            path = Path(directory) / name
            if name == '__pycache__' or path.suffix in ('.pyc', '.pyo'):
                paths.append(path.relative_to(tree).as_posix())
                if name in dirs:
                    dirs.remove(name)
    return set(paths)


def require_clean(tree):
    if not tree.is_dir() or cache_paths(tree):
        raise ValueError('Unexpected Python cache in protected deployment tree')


def cache_stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def legacy_snapshot(tree):
    paths = cache_paths(tree)
    if not paths:
        return None
    if paths - CACHE_MODULES.keys():
        raise ValueError('Unrecognized Python cache path in installed code')
    # This migration supports ordinary files in the installed filesystem.
    # Mounts on or beneath the tree (including same-device binds) are ambiguous.
    tree_bytes = os.fsencode(tree)
    with Path('/proc/self/mountinfo').open('rb') as mounts:
        for line in mounts:
            mount = line.split()[4]
            if mount == tree_bytes or mount.startswith(tree_bytes + b'/'):
                raise ValueError('Mounted entries in a cached installation require review')
    for relative in paths:
        info = protected(tree / relative, directory=True)
        if stat.S_IMODE(info.st_mode) not in (0o700, 0o755):
            raise ValueError('Unexpected Python cache directory permissions')
    files, entries = protected_tree(tree, omit=paths)
    release = installed_release(tree, files)
    if release is None:
        raise ValueError('Cached installation differs from the recognized #57/#58 code')
    cache_entries = []
    for relative in sorted(paths):
        directory = tree / relative
        before = cache_stamp(protected(directory, directory=True))
        children = list(directory.iterdir())
        if len(children) > len(CACHE_MODULES[relative]) * 3:
            raise ValueError('Unexpected contents in the Python cache directory')
        for path in children:
            match = CACHE_NAME.fullmatch(path.name)
            source = (Path(relative).parent / (match[1] + '.py')).as_posix() if match else None
            if not match or match[1] not in CACHE_MODULES[relative] or source not in files:
                raise ValueError('Unrecognized Python cache entry: ' + path.relative_to(tree).as_posix())
            info = protected(path, directory=False)
            if (stat.S_IMODE(info.st_mode) not in (0o600, 0o644)
                    or not 16 < info.st_size <= MAX_CACHE_BYTES):
                raise ValueError('Unexpected Python cache file permissions or size')
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                if cache_stamp(os.fstat(stream.fileno())) != cache_stamp(info):
                    raise ValueError('Python cache changed while being checked')
                header = stream.read(8)
                if (header[:4] != importlib.util.MAGIC_NUMBER or len(header) != 8
                        or struct.unpack('<I', header[4:])[0] not in (0, 1, 3)):
                    raise ValueError('Unrecognized CPython cache format')
                # Bound the read even if the file grows. Keep the
                # non-blocking open so a substituted FIFO cannot stall it.
                remainder = stream.read(info.st_size - len(header) + 1)
                if (len(header) + len(remainder) != info.st_size
                        or cache_stamp(os.fstat(stream.fileno())) != cache_stamp(info)):
                    raise ValueError('Python cache changed while being checked')
                digest = hashlib.sha256(header + remainder).digest()
            cache_entries.append((path.relative_to(tree).as_posix(), repr(cache_stamp(info)).encode() + digest))
        if cache_stamp(protected(directory, directory=True)) != before:
            raise ValueError('Python cache directory changed while being checked')
        cache_entries.append((relative + '/', repr(before).encode()))
    if cache_paths(tree) != paths:
        raise ValueError('Installed Python cache inventory changed while being checked')
    code = fingerprint(entries)
    token = 'legacy-' + fingerprint([('installed-tree', bytes.fromhex(code)), *cache_entries])
    return release, paths, code, token


def capture_update(tree, target):
    snapshot = legacy_snapshot(tree)
    if snapshot is None:
        subprocess.run(['/usr/bin/cp', '-a', '--', str(tree), str(target)], check=True)
        require_clean(target)
        token = 'clean'
    else:
        _, directories, code, token = snapshot

        def omit(directory, names):
            return {name for name in names
                    if (Path(directory) / name).relative_to(tree).as_posix() in directories}

        # All non-cache paths in this source were checked above. Never
        # open a legacy .pyc as code or modify the original installation.
        shutil.copytree(tree, target, symlinks=True, ignore=omit)
        require_clean(target)
        if fingerprint(protected_tree(target)[1]) != code:
            raise ValueError('Installed source changed while making the protected backup')
    verify_update_source(tree, token)
    return token


def verify_update_source(tree, token):
    snapshot = legacy_snapshot(tree)
    if token != (snapshot[3] if snapshot else 'clean'):
        raise ValueError('Installed Python cache changed after the protected backup')


def backup_path(identifier):
    if not re.fullmatch(r'update-[A-Za-z0-9]{8}', identifier):
        raise ValueError('Expected an updater backup ID')
    base = BACKUPS / identifier
    for parent in reversed(base.parents):
        protected(parent, directory=True, mode=0o700 if parent == BACKUPS else None)
    protected(base, directory=True, mode=0o700)
    return base


def verify_backup(base, tree):
    seal = base / SEAL
    if protected(seal, directory=False, mode=0o600).st_size != 65:
        raise ValueError('Invalid baseline backup seal')
    expected = seal.read_text(encoding='ascii')
    if not re.fullmatch(r'[0-9a-f]{64}\n', expected) or baseline_digest(tree) + '\n' != expected:
        raise ValueError('Baseline backup differs from its protected seal')


def updater_stage(location):
    stage = Path(location)
    if stage.parent != INSTALLED.parent or not re.fullmatch(r'\.devstack-stage\.[A-Za-z0-9]{8}', stage.name):
        raise ValueError('Invalid protected updater stage')
    return stage


def main(argv):
    if os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site:
        raise ValueError('Run the baseline verifier as root with python3 -I -S')
    match argv:
        case ['verify-installed']:
            snapshot = legacy_snapshot(INSTALLED)
            if snapshot is None:
                baseline_digest(INSTALLED)
            elif snapshot[0] != '57':
                raise ValueError('Cached installation is not the supported #57 baseline')
            else:
                print('Verified #57 source and recognized legacy Python cache')
        case ['capture-update', identifier]:
            print(capture_update(INSTALLED, backup_path(identifier) / 'installed'))
        case ['validate-update-source']:
            snapshot = legacy_snapshot(INSTALLED)
            if snapshot is not None:
                print(f'Verified #{snapshot[0]} source and recognized legacy Python cache')
        case ['verify-update-source', token]:
            verify_update_source(INSTALLED, token)
        case ['check-clean', location]:
            tree = INSTALLED if location == str(INSTALLED) else updater_stage(location)
            protected(tree, directory=True)
            require_clean(tree)
        case ['seal', identifier]:
            base = backup_path(identifier)
            try:
                digest = baseline_digest(base / 'installed')
            except (OSError, ValueError):
                return 3
            fd = os.open(base / SEAL, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='ascii') as stream:
                stream.write(digest + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            fd = os.open(base, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        case ['verify', identifier]:
            base = backup_path(identifier)
            verify_backup(base, base / 'installed')
        case ['verify-stage', identifier, location]:
            verify_backup(backup_path(identifier), updater_stage(location))
        case _:
            raise ValueError('Unknown baseline verification operation')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit('DevStack baseline: ' + str(exc))
