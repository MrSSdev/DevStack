"""Filesystem counterexamples confined to disposable installed Qwen CI."""
import errno
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

ORIGINAL = b'Existing fixture target.\n'
STAGED = b'Disposable candidate bytes.\n'


def report(case, **observations):
    print(json.dumps({'suite': 'installed-qwen-scratch', 'case': case, **observations}), flush=True)


def report_worker_mounts(mountinfo):
    mounts = {}
    for line in mountinfo.splitlines():
        description, filesystem = line.split(' - ', 1)
        mount_id, _, _, _, target, *_ = description.split()
        mounts[target] = (int(mount_id), filesystem.split()[0])
    workspace = mounts['/workspace']
    temporary = mounts['/tmp']
    assert workspace[0] != temporary[0] and temporary[1] == 'tmpfs'
    assert not any(target == '/var/lib/devstack/executor-sessions' or
                   target.startswith('/run/devstack-executor-session-') for target in mounts)
    report('installed-worker-mounts', workspace_mount=workspace, tmp_mount=temporary,
           visible_controller_staging_mount=False)


def mount_id(fd):
    return int(next(line.split()[1] for line in Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
                    if line.startswith('mnt_id:')))


def bind_control(directory):
    assert os.geteuid() != 0
    source = os.open(directory / 'bound', os.O_RDONLY | os.O_DIRECTORY)
    destination = os.open(directory / 'destination', os.O_RDONLY | os.O_DIRECTORY)
    try:
        source_mount, destination_mount = mount_id(source), mount_id(destination)
        assert os.fstat(source).st_dev == os.fstat(destination).st_dev
        assert source_mount != destination_mount
        try:
            os.replace('scratch', 'target', src_dir_fd=source, dst_dir_fd=destination)
        except OSError as failure:
            assert failure.errno == errno.EXDEV
        else:
            raise AssertionError('Rename unexpectedly crossed separate bind mounts')
        assert (directory / 'bound' / 'scratch').read_bytes() == STAGED
        assert (directory / 'destination' / 'target').read_bytes() == ORIGINAL
        report('separate-bind-mount', same_device=True, mount_ids=[source_mount, destination_mount],
               rename_error='EXDEV', scratch_unchanged=True, destination_unchanged=True)
    finally:
        os.close(destination)
        os.close(source)


def same_device_bind_probe(directory):
    for name in ('source', 'bound', 'destination'):
        (directory / name).mkdir(mode=0o700)
    scratch = directory / 'source' / 'scratch'
    target = directory / 'destination' / 'target'
    scratch.write_bytes(STAGED)
    target.write_bytes(ORIGINAL)
    subprocess.run(['sudo', '/usr/bin/unshare', '--mount', '--propagation', 'private', '/bin/sh', '-eu', '-c',
                    'mount --bind "$1/source" "$1/bound"; '
                    'exec /usr/bin/setpriv --reuid "$2" --regid "$3" --clear-groups --no-new-privs '
                    '/usr/bin/python3 -I "$4" bind "$1"',
                    'qwen-scratch-fixture', str(directory), str(os.getuid()), str(os.getgid()), __file__],
                   check=True, timeout=15)
    expected = scratch.stat()
    scratch.replace(target)
    actual = target.stat()
    assert target.read_bytes() == STAGED and os.path.samestat(expected, actual)
    assert (expected.st_uid, expected.st_gid, expected.st_mode) == (actual.st_uid, actual.st_gid, actual.st_mode)
    report('same-mount-control', replaced=True, staging_inode_preserved=True, source_owner_and_mode_preserved=True)


def anonymous_writer(directory, stage):
    assert os.geteuid() != 0
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        staging = os.open('.', os.O_WRONLY | os.O_TMPFILE, 0o600, dir_fd=parent)
    except OSError as failure:
        if failure.errno not in (errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS):
            raise
        print('unsupported', errno.errorcode[failure.errno], flush=True)
        return
    assert os.write(staging, STAGED) == len(STAGED)
    if stage == 'after-link':
        source = f'/proc/self/fd/{staging}'
        try:
            os.link(source, 'target', dst_dir_fd=parent, follow_symlinks=True)
        except FileExistsError as failure:
            assert failure.errno == errno.EEXIST
        else:
            raise AssertionError('Anonymous inode link replaced an existing target')
        os.link(source, 'published-scratch', dst_dir_fd=parent, follow_symlinks=True)
    print('ready', flush=True)
    signal.pause()


def anonymous_probe(directory, stage):
    (directory / 'target').write_bytes(ORIGINAL)
    with subprocess.Popen([sys.executable, '-I', __file__, 'anonymous', str(directory), stage],
                          stdout=subprocess.PIPE, text=True) as worker:
        try:
            assert select.select([worker.stdout], [], [], 5)[0], 'Anonymous-inode fixture did not reach checkpoint'
            state = worker.stdout.readline().strip()
            if state.startswith('unsupported '):
                assert worker.wait(timeout=5) == 0
                report('anonymous-inode-' + stage, supported=False, open_error=state.split()[1])
                return
            assert state == 'ready'
        finally:
            if worker.poll() is None:
                worker.kill()
            exit_status = worker.wait(timeout=5)
    assert exit_status == -signal.SIGKILL
    assert (directory / 'target').read_bytes() == ORIGINAL
    names = {path.name for path in directory.iterdir()}
    if stage == 'after-link':
        assert names == {'target', 'published-scratch'}
        assert (directory / 'published-scratch').read_bytes() == STAGED
    else:
        assert names == {'target'}
    report('anonymous-inode-' + stage, supported=True, forced_kill=True, destination_unchanged=True,
           named_residue='published-scratch' in names,
           direct_link_to_existing_target='EEXIST' if stage == 'after-link' else 'not-attempted')


def run_scratch_probes():
    from paperclip_qwen_installed import require_installed_runner

    require_installed_runner()
    # Use ordinary installation-backed storage for disposable files outside both checked-out projects.
    with TemporaryDirectory(dir=os.environ['RUNNER_TEMP']) as directory:
        root = Path(directory)
        report('fixture-filesystem', filesystem=subprocess.check_output(
            ['findmnt', '--target', directory, '--noheadings', '--output', 'FSTYPE'], text=True, timeout=5).strip())
        same_device_bind_probe(root)
        for stage in ('before-link', 'after-link'):
            case = root / stage
            case.mkdir(mode=0o700)
            anonymous_probe(case, stage)


if __name__ == '__main__':
    if sys.argv[1] == 'bind':
        bind_control(Path(sys.argv[2]))
    else:
        assert sys.argv[1] == 'anonymous' and sys.argv[3] in ('before-link', 'after-link')
        anonymous_writer(Path(sys.argv[2]), sys.argv[3])
