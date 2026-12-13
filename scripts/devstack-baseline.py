#!/usr/bin/env python3
"""Seal or verify a protected installed-code backup of the reviewed #57 baseline."""
import hashlib
import importlib.util
import json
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
# Exact reviewed 702005bf predecessor. The tracked digest comes from its Git
# release inventory, the public build and record from the verified deployment.
CORE_702 = '702005bf1b4afca44397b1a50339b3b41b5c542c'
CORE_702_TRACKED = '296efa4c715bcaf712a9083955db3370004964dae1c88055a4c0052e0fbf4724'
CORE_702_PUBLIC = '4200510fb79b3f7c27c3927fbd7b2b8be16ab1679b041f3f8275a356f9a4e853'
CORE_702_RECORD = '5e553f3304b3e3fa05991df518f03545dd6540dd0795cfbf9e308ed653fbd9d2'
CORE_702_STATIC = frozenset('public/' + name for name in (
    'index.html', 'sw.js', 'manifest.webmanifest', 'pwa/icon-192.png',
    'pwa/icon-512.png', 'pwa/devstack.svg',
))
RECOVERY_LAUNCHER = 'paperclip-native/recover-owner'
# Exact optional assets previously installed with this deployment. The Runner
# matches the protected provider pin; the recovery launcher is from 776e085b.
CORE_702_OPTIONAL = {
    'paperclip-native/paperclip-runnerd': (0o755, 'b9c10c7a4db1030b11e28a756556866ec1e677edebb86573d9c37b6bcc94b575'),
    RECOVERY_LAUNCHER: (0o755, '70493793a2575b4a4fd8472f5ef7596a9a13918b1afb01a450b67e5defc2e9f4'),
    'paperclip-native/package.json': (0o644, '6e85e90a5675d3032d89d0b1c41b33f7ba78c275e7c39b407b39bfd3b2818d4a'),
    'paperclip-native/dist/manifest.js': (0o644, '113d5ff1954657d386afefcb17a47a7dc08a1c29a5dc6797269a8815958a1656'),
    'paperclip-native/dist/worker.js': (0o644, 'b0205c7f39c50cc7f92a657e47af7b2c17170f9f246728dee89b1a95edcbbcfe'),
}
# Official a231624 Git inventory and the successful exact push UI artifact
# (49020829988 / 16636762020, SHA-256 b260410f0d2b7240fca5690a8a1471dd90eff0102af864fd2479df77472d5c4b).
CORE_A231 = 'a23162497a32d9f428c6508dabae5793e5f93681'
CORE_A231_TRACKED = '8d813beec21f3143955e6a7a81db1506ed64775251fc915fe0c5e290d30a72ed'
CORE_A231_PUBLIC = '2ac75c5a900dd04c79e4fcf9c6423efe223e95ac9a0ea134c7d312e76112c58b'
CORE_A231_RECORD = '41039af2d45bc5af69714dbeef072d94045e1a09a040b87c972fc3db1f05c48e'
CORE_A231_OPTIONAL = CORE_702_OPTIONAL | {
    RECOVERY_LAUNCHER: (0o755, '8fa8c9908b3376b796e934b7e0514fff2c1616434e23c6e179cf762d1773defa'),  # #245
}
# Exact push 49110945129 / artifact 16674951475, archive SHA-256
# 4a342896b19f4f0db7221ca9313e3605b03273e391a95b322af61d501e0d6ac3.
CORE_E0A6 = 'e0a6ae726d11ad40947198d91500e1b2f3903ddd'
CORE_E0A6_TRACKED = 'a7240a4c0269bb6b64aced29002154e6016935bbe093213480fc18bdb1bd8c56'
CORE_E0A6_PUBLIC = 'fbf1b10d5f235c8cc063d75621db5abda5c450d6416c299e83521f28d57ac172'
CORE_E0A6_RECORD = '2485041137053a0490fd765b8c2740a66000daaf5ed71f4aa455598da74edcf2'
CORE_E0A6_OPTIONAL = CORE_A231_OPTIONAL
# Both versions use the same source-only rollback and deferred Windows handoff.
PRIVATE_CACHE_RELEASES = (CORE_A231, CORE_E0A6)
CORE_A231_CACHE = 'daemon/__pycache__'
CORE_A231_TOKEN = 'a231-source-'
SEAL = 'baseline-42d4817.sha256'
ASSET_TYPES = {'.js', '.css', '.svg', '.woff2', '.woff', '.png', '.jpg', '.webp', '.map', '.ico'}
RELEASE_VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
                             r'(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?\Z')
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
CORE_702_CACHE_NAME = re.compile(r'([a-z_][a-z_0-9]*)\.' + re.escape(sys.implementation.cache_tag)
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


def protected_tree(tree, *, omit=frozenset(), executables=frozenset()):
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
            info = protected(path, directory=False, mode=0o755 if relative in executables else 0o644)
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


def read_release_record(tree):
    for parent in reversed((tree, *tree.parents)):
        protected(parent, directory=True)
    record_path = tree / 'core-release.json'
    if not 0 < protected(record_path, directory=False, mode=0o644).st_size <= 4096:
        raise ValueError('Invalid installed Core release record size')
    record = record_path.read_bytes()
    try:
        release = json.loads(record)
    except ValueError as error:
        raise ValueError('Invalid installed Core release record') from error
    fields = {'schema', 'version', 'source', 'revision', 'indexSha256'}
    if not isinstance(release, dict) or set(release) != fields:
        raise ValueError('Invalid installed Core release record')
    version, source, revision, index = (release[key] for key in ('version', 'source', 'revision', 'indexSha256'))
    if (type(release['schema']) is not int or release['schema'] != 1
            or not isinstance(version, str) or len(version) > 80 or not RELEASE_VERSION.fullmatch(version)
            or not isinstance(index, str) or not re.fullmatch(r'[0-9a-f]{64}', index)
            or not (source == 'git' and isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{40}', revision)
                    or source in ('modified', 'unknown') and revision is None)):
        raise ValueError('Invalid installed Core release record')
    protected(tree / 'public', directory=True)
    index_path = tree / 'public/index.html'
    if not 0 < protected(index_path, directory=False, mode=0o644).st_size <= MAX_BYTES:
        raise ValueError('Invalid installed Core index size')
    with index_path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != index:
            raise ValueError('Installed Core index differs from its release record')
    return record, release


def reviewed_core_tree(tree, *, omit=frozenset(), release_record=None):
    record, release = release_record if release_record is not None else read_release_record(tree)
    revision = release['revision']
    if revision == CORE_A231:
        record_pin, tracked_pin, public_pin = CORE_A231_RECORD, CORE_A231_TRACKED, CORE_A231_PUBLIC
        optional_pins = CORE_A231_OPTIONAL
    elif revision == CORE_E0A6:
        record_pin, tracked_pin, public_pin = CORE_E0A6_RECORD, CORE_E0A6_TRACKED, CORE_E0A6_PUBLIC
        optional_pins = CORE_E0A6_OPTIONAL
    elif revision == CORE_702:
        record_pin, tracked_pin, public_pin = CORE_702_RECORD, CORE_702_TRACKED, CORE_702_PUBLIC
        optional_pins = CORE_702_OPTIONAL
    else:
        raise ValueError('Cached Core release record does not match the reviewed predecessor')
    if hashlib.sha256(record).hexdigest() != record_pin:
        raise ValueError('Cached Core release record does not match the reviewed predecessor')
    executables = {name for name, (mode, _) in optional_pins.items() if mode == 0o755}
    files, entries = protected_tree(tree, omit=omit, executables=executables)
    if (files.get('core-release.json', b'').hex() != record_pin
            or release['source'] != 'git'
            or release['indexSha256'] != files.get('public/index.html', b'').hex()):
        raise ValueError('Cached Core release record or index does not match the reviewed predecessor')

    optional = files.keys() & optional_pins.keys()
    if any(files[name].hex() != optional_pins[name][1] for name in optional):
        raise ValueError('Cached Core optional asset does not match the reviewed predecessor')
    rendered = files.keys() & CORE_702_STATIC
    rendered |= {name for name in files if Path(name).parent.as_posix() == 'public/assets'
                 and Path(name).suffix in ASSET_TYPES}
    tracked = files.keys() - rendered - optional - {'core-release.json'}
    if (fingerprint((name, files[name]) for name in tracked) != tracked_pin
            or fingerprint((name, files[name]) for name in rendered) != public_pin):
        raise ValueError('Cached Core payload does not match the reviewed predecessor')
    expected_dirs = {part.as_posix() + '/' for name in files for part in Path(name).parents if part != Path('.')}
    if any(name.endswith('/') and name not in expected_dirs and name != 'backend/' for name, _ in entries):
        raise ValueError('Unexpected directory in the reviewed cached Core')
    return files, entries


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


def reject_mounts(tree):
    # This migration supports ordinary files in the installed filesystem.
    # Mounts on or beneath the tree (including same-device binds) are ambiguous.
    tree_bytes = os.fsencode(tree)
    with Path('/proc/self/mountinfo').open('rb') as mounts:
        for line in mounts:
            mount = line.split()[4]
            if mount == tree_bytes or mount.startswith(tree_bytes + b'/'):
                raise ValueError('Mounted entries in a cached installation require review')


def legacy_snapshot(tree):
    release_record = None
    if os.path.lexists(tree / 'core-release.json') or os.path.lexists(tree / 'scripts/core-release.py'):
        release_record = read_release_record(tree)
    revision = release_record[1]['revision'] if release_record else None
    reviewed = revision in (CORE_702, *PRIVATE_CACHE_RELEASES)
    paths = cache_paths(tree)
    if not paths and not reviewed:
        return None
    if paths - CACHE_MODULES.keys() or (revision in PRIVATE_CACHE_RELEASES and paths - {CORE_A231_CACHE}):
        raise ValueError('Unrecognized Python cache path in installed code')
    reject_mounts(tree)
    for relative in paths:
        info = protected(tree / relative, directory=True)
        if stat.S_IMODE(info.st_mode) not in (0o700, 0o755):
            raise ValueError('Unexpected Python cache directory permissions')
    if release_record is not None:
        files, entries = reviewed_core_tree(tree, omit=paths, release_record=release_record)
        release = revision
    else:
        files, entries = protected_tree(tree, omit=paths)
        release = installed_release(tree, files)
    if release is None:
        raise ValueError('Cached installation differs from the recognized #57/#58 code')
    cache_name = CORE_702_CACHE_NAME if reviewed else CACHE_NAME
    cache_entries = []
    for relative in sorted(paths):
        directory = tree / relative
        before = cache_stamp(protected(directory, directory=True))
        children = list(directory.iterdir())
        modules = CACHE_MODULES[relative]
        if reviewed:
            # Only adjacent Python sources authenticated by the pinned inventory.
            modules = {Path(name).stem for name in files if name.endswith('.py')
                       and Path(name).parent == Path(relative).parent}
        if len(children) > len(modules) * 3:
            raise ValueError('Unexpected contents in the Python cache directory')
        for path in children:
            match = cache_name.fullmatch(path.name)
            source = (Path(relative).parent / (match[1] + '.py')).as_posix() if match else None
            if not match or match[1] not in modules or source not in files:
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
    prefix = 'legacy-'
    if release in PRIVATE_CACHE_RELEASES:
        prefix = CORE_A231_TOKEN
    elif release == CORE_702:
        prefix = 'reviewed-source-'
    token = prefix + fingerprint([('installed-tree', bytes.fromhex(code)), *cache_entries])
    return release, paths, code, token


def capture_update(tree, target):
    snapshot = legacy_snapshot(tree)
    if snapshot is None:
        subprocess.run(['/usr/bin/cp', '-a', '--', str(tree), str(target)], check=True)
        require_clean(target)
        token = 'clean'
    else:
        release, directories, code, token = snapshot

        def omit(directory, names):
            return {name for name in names
                    if (Path(directory) / name).relative_to(tree).as_posix() in directories}

        # All non-cache paths in this source were checked above. Never
        # open a legacy .pyc as code or modify the original installation.
        shutil.copytree(tree, target, symlinks=True, ignore=omit)
        require_clean(target)
        if release in (CORE_702, *PRIVATE_CACHE_RELEASES):
            reject_mounts(target)
            _, entries = reviewed_core_tree(target)
        else:
            _, entries = protected_tree(target)
        if fingerprint(entries) != code:
            raise ValueError('Installed source changed while making the protected backup')
    verify_update_source(tree, token)
    return token


def verify_update_source(tree, token):
    snapshot = legacy_snapshot(tree)
    if token != (snapshot[3] if snapshot else 'clean'):
        raise ValueError('Installed Python cache changed after the protected backup')


def validate_update_source(tree, *, operator=False):
    try:
        snapshot = legacy_snapshot(tree)
    except PermissionError as exc:
        # A private cache is intentionally unreadable to the Windows operator.
        # Verify the readable payload, then defer Windows effects until the
        # normal privileged transaction has checked the cache and committed.
        cache = tree / CORE_A231_CACHE
        if not operator or exc.filename != str(cache) or cache_paths(tree) != {CORE_A231_CACHE}:
            raise
        record = read_release_record(tree)
        if record[1]['revision'] not in PRIVATE_CACHE_RELEASES:
            raise
        reject_mounts(tree)
        protected(cache, directory=True, mode=0o700)
        reviewed_core_tree(tree, omit={CORE_A231_CACHE}, release_record=record)
        return 'a231-core-before-windows'
    if snapshot is None:
        return ''
    release = snapshot[0]
    if operator and release in PRIVATE_CACHE_RELEASES:
        return 'a231-core-before-windows'
    if release in (CORE_702, *PRIVATE_CACHE_RELEASES):
        return f'Verified {release[:8]} source and recognized Python cache'
    return f'Verified #{release} source and recognized legacy Python cache'


def prepare_a231_rollback(tree, quarantine, token):
    snapshot = legacy_snapshot(tree)
    if snapshot is None or snapshot[0] not in PRIVATE_CACHE_RELEASES or snapshot[3] != token:
        raise ValueError('Previous Core changed before cache-free rollback')
    _, paths, code, _ = snapshot
    if paths:
        # Preserve evidence outside both payloads while retaining the
        # release file inode bound to the existing browser receipt.
        quarantine.mkdir(mode=0o700)
        (tree / CORE_A231_CACHE).rename(quarantine / '__pycache__')
    require_clean(tree)
    clean = legacy_snapshot(tree)
    if clean is None or clean[0] != snapshot[0] or clean[1] or clean[2] != code:
        raise ValueError('Previous Core could not be verified without its cache')
    return clean[3]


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
    if not sys.flags.isolated or not sys.flags.no_site:
        raise ValueError('Run the baseline verifier with python3 -I -S')
    if os.geteuid() != 0 and argv != ['validate-update-source']:
        raise ValueError('This baseline operation requires root')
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
            message = validate_update_source(INSTALLED, operator=os.geteuid() != 0)
            if message:
                print(message)
        case ['verify-update-source', token]:
            verify_update_source(INSTALLED, token)
        case ['prepare-a231-rollback', location, scope, token]:
            stage = updater_stage(location)
            if scope not in ('installed', 'previous'):
                raise ValueError('Invalid rollback source scope')
            tree = INSTALLED if scope == 'installed' else stage.with_name(stage.name + '.previous')
            print(prepare_a231_rollback(tree, stage.with_name(stage.name + '.cache'), token))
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
