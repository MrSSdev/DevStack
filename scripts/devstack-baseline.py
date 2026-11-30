#!/usr/bin/env python3
"""Seal or verify a protected installed-code backup of the reviewed #57 baseline."""
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

BACKUPS = Path('/var/backups/devstack')
INSTALLED = Path('/opt/devstack')
# SHA-256 of sorted (installed pathname, NUL, SHA-256 of bytes) for
# the 43 tracked files deployed by scripts/install.sh at 42d48173b4e4.
# Vite's generated index and assets are sealed with the full backup.
BASELINE = '58be629590a30d64a7dba327c39adc7151c0789a1185b2fabc18c40501f9f6ec'
SEAL = 'baseline-42d4817.sha256'
ASSET_TYPES = {'.js', '.css', '.svg', '.woff2', '.woff', '.png', '.jpg', '.webp', '.map', '.ico'}
MAX_ENTRIES = 1024
MAX_BYTES = 64 * 1024 * 1024


def protected(path, *, directory, mode=None):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid or info.st_gid or info.st_mode & 0o022
            or not directory and info.st_nlink != 1
            or mode is not None and stat.S_IMODE(info.st_mode) != mode):
        raise ValueError('Unsafe baseline path')
    return info


def protected_tree(tree):
    for parent in reversed(tree.parents):
        protected(parent, directory=True)
    protected(tree, directory=True, mode=0o755)
    files = {}
    entries = []
    total = 0

    def stop(error):
        raise error

    for directory, dirs, names in os.walk(tree, followlinks=False, onerror=stop):
        if len(entries) + len(dirs) + len(names) > MAX_ENTRIES:
            raise ValueError('Baseline tree exceeds the entry limit')
        for name in dirs + names:
            path = Path(directory) / name
            relative = path.relative_to(tree).as_posix()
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


def baseline_digest(tree):
    files, entries = protected_tree(tree)
    assets = [name for name in files if name.startswith('public/assets/')]
    index = 'public/index.html'
    tracked = {name: content for name, content in files.items() if name not in assets and name != index}
    if (len(tracked) != 43 or fingerprint(tracked.items()) != BASELINE
            or not assets or any(Path(asset).suffix not in ASSET_TYPES for asset in assets)
            or index not in files
            or b'<div id="root"></div>' not in (tree / index).read_bytes()):
        raise ValueError('Installed code does not match the supported #57 baseline')
    return fingerprint(entries)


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


def main(argv):
    if os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site:
        raise ValueError('Run the baseline verifier as root with python3 -I -S')
    match argv:
        case ['verify-installed']:
            baseline_digest(INSTALLED)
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
            stage = Path(location)
            if stage.parent != INSTALLED.parent or not re.fullmatch(r'\.devstack-stage\.[A-Za-z0-9]{8}', stage.name):
                raise ValueError('Invalid protected updater stage')
            verify_backup(backup_path(identifier), stage)
        case _:
            raise ValueError('Unknown baseline verification operation')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as exc:
        sys.exit('DevStack baseline: ' + str(exc))
