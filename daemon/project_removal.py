"""Check and optionally remove one confirmed registration as the project owner."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys


def ensure(ok, text='Nie potwierdzono tożsamości zasobów projektu.'):
    if not ok:
        raise ValueError(text)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def identity(path):
    info = path.lstat()
    ensure(stat.S_ISDIR(info.st_mode) and path.resolve(strict=True) == path)
    # Device numbers may change on WSL startup. Include birth time to detect inode reuse.
    created = subprocess.check_output(['/usr/bin/stat', '-c', '%w', '--', str(path)],
                                      env={'TZ': 'UTC', 'LC_ALL': 'C'}, text=True, timeout=3).strip()
    ensure(created not in ('', '-'))
    return [os.statvfs(path).f_fsid, info.st_ino, info.st_uid, created]


def folder_id(project):
    try:
        return identity(Path(project['path']))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return None


def revision(project):
    return digest([project, folder_id(project)])


def mount_id(fd):
    for line in Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines():
        if line.startswith('mnt_id:'):
            return int(line.split()[1])
    raise ValueError('Nie rozpoznano montowania.')


DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC


def walk(fd, mount, *, remove):
    # All operations are descriptor-relative and run as the developer. Never follow
    # a symlink, including at the tree root. A bind mount can have the same st_dev.
    ensure(mount_id(fd) == mount, 'Katalog zawiera inne montowanie.')
    for leaf in os.listdir(fd):
        st = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            sub = os.open(leaf, DIR, dir_fd=fd)
            try:
                ensure(os.path.samestat(st, os.fstat(sub)))
                walk(sub, mount, remove=remove)
            finally:
                os.close(sub)
            if remove:
                os.rmdir(leaf, dir_fd=fd)
        elif remove:
            os.unlink(leaf, dir_fd=fd)
    if remove:
        os.fsync(fd)


def files_worker(slug, key, expected, *, remove):
    user = pwd.getpwuid(os.getuid())
    ensure(user.pw_uid != 0 and user.pw_dir == '/home/' + user.pw_name)
    ensure(re.fullmatch('[a-z][a-z0-9-]{1,39}', slug) and re.fullmatch('[a-f0-9]{32}', key))
    ensure(slug not in {'devstack-source', 'devstack-integration', 'devstack', 'asusdevdoc'})
    base = Path(user.pw_dir) / 'projects'
    ensure(base.resolve(strict=True) == base and expected[2] == user.pw_uid)
    hold = '.devstack-delete-' + key
    parent = os.open(base, DIR)
    try:
        original, parked = os.path.lexists(base / slug), os.path.lexists(base / hold)
        ensure(not (original and parked))
        if not original and not parked:
            ensure(remove)
            return
        leaf = slug if original else hold
        ensure((remove or original) and identity(base / leaf) == expected)
        fd = os.open(leaf, DIR, dir_fd=parent)
        try:
            ensure(os.fstat(fd).st_ino == expected[1] and mount_id(fd) == mount_id(parent))
            if remove and original:
                rename = ctypes.CDLL(None, use_errno=True).renameat2
                ensure(rename(parent, os.fsencode(slug), parent, os.fsencode(hold), 1) == 0)
                os.fsync(parent)
                leaf = hold
            ensure(os.path.samestat(os.stat(leaf, dir_fd=parent, follow_symlinks=False), os.fstat(fd)))
            walk(fd, mount_id(parent), remove=remove)
            if remove:
                ensure(os.path.samestat(os.stat(leaf, dir_fd=parent, follow_symlinks=False), os.fstat(fd)))
                os.rmdir(leaf, dir_fd=parent)
                os.fsync(parent)
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def files(cfg, slug, key, expected, *, remove):
    user = pwd.getpwnam(cfg['dev_user'])
    ensure(user.pw_uid > 0 and user.pw_gid > 0 and user.pw_dir == '/home/' + user.pw_name
           and cfg['projects_dir'] == user.pw_dir + '/projects' and re.fullmatch('[a-f0-9]{32}', key)
           and re.fullmatch('[a-z][a-z0-9-]{1,39}', slug) and expected)
    # As in project_frameworks, let PID 1 apply the developer identity. The
    # hardened daemon cannot reliably change groups in a forked child.
    command = [
        '/usr/bin/systemd-run', '--quiet', '--wait', '--pipe', '--collect',
        '--service-type=exec', '--unit=devstack-removal-' + key,
        '--uid=' + str(user.pw_uid), '--gid=' + str(user.pw_gid),
        '--working-directory=/', '--setenv=PATH=/usr/bin:/bin',
        '--property=NoNewPrivileges=yes', '--property=CapabilityBoundingSet=',
        '--property=ProtectSystem=strict', '--property=PrivateNetwork=yes',
        '--property=PrivateDevices=yes', '--property=PrivateTmp=yes',
        '--property=ProtectKernelTunables=yes', '--property=ProtectKernelModules=yes',
        '--property=ProtectControlGroups=yes', '--property=RestrictSUIDSGID=yes',
        '--property=InaccessiblePaths=-/etc/devstack -/var/lib/devstack -/var/lib/devstack-web -/run/devstack -/mnt/c',
        '--property=PartOf=devstackd.service', '--property=TimeoutStartSec=6s',
        '--property=TimeoutStopSec=3s', '--property=RuntimeMaxSec=10s', '--property=UMask=0077',
    ]
    if remove:
        command.append('--property=ReadWritePaths=' + cfg['projects_dir'])
    command.extend(['/usr/bin/python3', '-ISB', str(Path(__file__).resolve()),
                    'remove' if remove else 'check', slug, key])
    try:
        result = subprocess.run(command, text=True, input=json.dumps(expected), capture_output=True,
                                env={'LANG': 'C', 'PATH': '/usr/bin:/bin'}, cwd='/', timeout=12)
    except subprocess.TimeoutExpired:
        raise ValueError('Przekroczono czas obsługi katalogu.') from None
    except OSError:
        raise ValueError('Nie można uruchomić sprawdzania katalogu projektu.') from None
    # A clean systemd stop alone does not prove that the worker reached
    # the end of the walk, or even that it checked the directory.
    ensure(result.returncode == 0 and result.stdout == 'complete\n',
           'Nie potwierdzono katalogu, jego praw lub montowań. Sprawdź projekt i ponów.')


if __name__ == '__main__':
    ensure(len(sys.argv) == 4 and sys.argv[1] in ('check', 'remove'))
    files_worker(sys.argv[2], sys.argv[3], json.load(sys.stdin), remove=sys.argv[1] == 'remove')
    print('complete', flush=True)
