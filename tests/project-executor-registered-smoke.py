#!/usr/bin/env python3
"""Administrative acceptance of the registered executor's single-file view."""
from contextlib import contextmanager, nullcontext
import grp
import os
from pathlib import Path
import pwd
import runpy
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'daemon'))
sys.path.insert(0, str(ROOT / 'tests'))

from project_executor import MODULES, identifier
from project_executor_workstation import check_account_hooks, protect_workstation
from project_isolation_preflight import protected_parents
from project_lifecycle import ENV
from project_mounts import reject_nested_mounts
from project_pilot import registry_lock, require_backend
from project_registered_executor import (MARKER, PROFILE, RegisteredSession, current_registration,
                                         marker_bytes, marker_directory, source_descriptors,
                                         verified_binding)
from project_runtime_identity import provision_executor_fixture, verify_binding

# Keep the existing fixture's privileged process/identity checks in one place.
support = runpy.run_path(str(ROOT / 'tests/project-executor-systemd-smoke.py'))
command = support['command']
as_developer = support['as_developer']
assert_clean = support['assert_clean']
wait_for = support['wait_for']
write_record = support['write_record']
verify_unused_accounts = support['verify_unused_accounts']


@contextmanager
def disposable_session(project_id, generation):
    protected_parents(Path('/var/lib/fixture'))
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError('Descriptor-based fixture cleanup is unavailable')
    base = Path(tempfile.mkdtemp(prefix='devstack-executor-probe-', dir='/var/lib'))
    base.chmod(0o711)
    base_info = base.lstat()
    identity = None
    cleanup_complete = False
    try:
        launcher = base / 'launcher'
        launcher.mkdir(mode=0o700)
        for name in (*MODULES, 'project_registered_executor.py'):
            shutil.copyfile(ROOT / 'daemon' / name, launcher / name)
        session = RegisteredSession(base, secrets.token_hex(16))
        session.record.mkdir(mode=0o700)
        write_record(session.record / 'launch.json', {
            'schema': 1, 'profile': PROFILE, 'agent_id': 'administrator-proof',
            'project_id': project_id, 'session_id': session.session_id, 'generation': generation,
        })
        identity = provision_executor_fixture(session.record, 'e', session.session_id)
        try:
            yield session, identity
        finally:
            if not os.path.samestat(base_info, base.lstat()) or base_info.st_mode != base.lstat().st_mode:
                raise RuntimeError('Temporary fixture directory changed')
            assert_clean(session)
            reject_nested_mounts(base)
            if verify_binding(session.record, 'e') != identity:
                raise RuntimeError('Temporary executor identity changed')
            verify_unused_accounts([identity])
            check_account_hooks()
            command('/usr/sbin/userdel', '--', identity['account'])
            for lookup in (pwd.getpwnam, grp.getgrnam):
                try:
                    lookup(identity['account'])
                except KeyError:
                    pass
                else:
                    raise RuntimeError('Temporary account or group was not removed')
            cleanup_complete = True
    finally:
        if cleanup_complete:
            shutil.rmtree(base)
        else:
            print('Protected fixture diagnostics:', base, file=sys.stderr, flush=True)


def expect_summary(action, reason):
    try:
        action()
    except (OSError, ValueError) as exc:
        if reason not in str(exc):
            raise
    else:
        raise AssertionError('Unexpectedly accepted: ' + reason)


def edit_as_developer(registration, code, *args, parent=False):
    owner = dict(zip(('uid', 'gid'), registration.developer))
    return as_developer(owner, '/usr/bin/python3', '-I', '-S', '-c', code, *args,
                        cwd=registration.path.parent if parent else registration.path)


def check_session(session, identity, registration, generation, *, hosted):
    output = session.record / 'output'
    client = subprocess.Popen(session.service_argv(), env=ENV, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        wait_for(lambda: client.poll() is not None or output.exists() and
                 'ready ' in output.read_text(), 'registered proof payload', timeout=45)
        if output.exists() and output.read_text().startswith('ready '):
            assert output.read_text().splitlines()[0] == f"ready {identity['uid']} {identity['gid']}"
            if hosted:
                # Atomic developer replacement while the view is already in use.
                edit_as_developer(registration, """
from pathlib import Path
import os, sys
os.umask(0o077)
source = Path(sys.argv[1]) / 'source.txt'
new = source.with_name('replacement.txt')
new.write_bytes(b'developer edit\\n')
new.replace(source)
assert source.read_bytes() == b'developer edit\\n'
s = source.stat()
assert (s.st_uid, s.st_gid) == (os.getuid(), os.getgid())
""", marker_directory(generation))
                assert client.poll() is None, 'Developer edit did not overlap the running proof'
        logs, _ = client.communicate(timeout=100)
        result = output.read_text() if output.exists() else ''
        if client.returncode or 'PASS: isolated registered read-only source' not in result:
            raise AssertionError((logs, result))
    finally:
        try:
            assert_clean(session)
        finally:
            client.communicate(timeout=20)
    print('PASS: real systemd, distinct session UID/GID, IDMAP and detached read-only Bubblewrap view',
          flush=True)


def check_bound_source(session, registration, generation):
    # Run only on the CI developer's two disposable registrations.
    slug = registration.path.name
    displaced = 'executor-displaced-' + generation
    edit_as_developer(registration, """
from pathlib import Path
import os, sys
os.umask(0o077)
source, displaced, marker = map(Path, sys.argv[1:4])
assert not displaced.exists() and not displaced.is_symlink()
source.rename(displaced)
source.mkdir(mode=0o700)
(source / marker).mkdir(mode=0o700)
(source / marker / 'source.txt').write_text(sys.argv[4])
""", slug, displaced, marker_directory(generation), marker_bytes(generation).decode(), parent=True)
    try:
        with registry_lock():
            expect_summary(lambda: verified_binding(session), 'Registered proof binding changed')
    finally:
        edit_as_developer(registration, """
from pathlib import Path
import sys
source, displaced, marker = map(Path, sys.argv[1:])
(source / marker / 'source.txt').unlink()
(source / marker).rmdir()
source.rmdir()
displaced.rename(source)
""", slug, displaced, marker_directory(generation), parent=True)
    print('PASS: replaced checkout refused for the protected binding', flush=True)


def check_unsafe_source(registration, generation):
    path = registration.path / marker_directory(generation)
    # Both mount paths and the alias target belong to this disposable proof.
    command('/usr/bin/mount', '-n', '--bind', str(path), str(path))
    try:
        with registry_lock():
            expect_summary(lambda: inspect_source(registration, generation), 'Nested project mount')
    finally:
        command('/usr/bin/umount', '-n', '--', str(path))
    for kind in ('symlink', 'hardlink', 'fifo'):
        edit_as_developer(registration, """
from pathlib import Path
import os, sys
source = Path(sys.argv[1]) / 'source.txt'
saved = source.with_name('saved.txt')
source.rename(saved)
if sys.argv[2] == 'symlink':
    source.symlink_to(saved.name)
elif sys.argv[2] == 'hardlink':
    os.link(saved, source)
else:
    os.mkfifo(source)
""", path.name, kind)
        try:
            with registry_lock():
                expect_summary(lambda: inspect_source(registration, generation),
                               'Unsafe registered proof metadata')
        finally:
            edit_as_developer(registration, """
from pathlib import Path
import sys
source = Path(sys.argv[1]) / 'source.txt'
source.unlink()
source.with_name('saved.txt').rename(source)
""", path.name)
    owner = dict(zip(('uid', 'gid'), registration.developer))
    as_developer(owner, '/usr/bin/setfacl', '-m', 'u:www-data:r--', '--', MARKER, cwd=path)
    try:
        with registry_lock():
            expect_summary(lambda: inspect_source(registration, generation),
                           'Unsupported registered proof permissions')
    finally:
        as_developer(owner, '/usr/bin/setfacl', '-b', '--', MARKER, cwd=path)
    print('PASS: real nested mount, selected links, special file and ACL refused', flush=True)


def inspect_source(registration, generation):
    with source_descriptors(registration, generation):
        pass


def check_stale_launch(session):
    output = session.record / 'output'
    output.unlink()
    try:
        result = subprocess.run(session.service_argv(), env=ENV, capture_output=True,
                                timeout=50, check=False, text=True)
        proof = output.read_text() if output.exists() else ''
        assert result.returncode and 'Registered proof binding changed' in proof, (result.stderr, proof)
        assert 'ready ' not in proof
    finally:
        assert_clean(session)
    print('PASS: systemd refused a stale source before launching Bubblewrap', flush=True)


def accept(project_id, generation, *, hosted):
    with registry_lock():
        registration = current_registration(project_id)
    slug = registration.path.name
    if (hosted and slug != 'isolation-livewire'
            or not hosted and not slug.startswith('executor-accept-')):
        raise ValueError('Expected the named disposable Laravel project for this acceptance')
    marker = registration.path / marker_directory(generation) / MARKER
    with disposable_session(project_id, generation) as (session, identity):
        with registry_lock():
            binding, _, _ = verified_binding(session, enroll=True)
            write_record(session.record / 'binding.json', binding)
        assert (marker.stat().st_uid, marker.stat().st_gid) == registration.developer
        check_session(session, identity, registration, generation, hosted=hosted)
        if hosted:
            check_stale_launch(session)
            check_bound_source(session, registration, generation)
            check_unsafe_source(registration, generation)
            edit_as_developer(registration, '''
from pathlib import Path
import sys
Path(sys.argv[1], 'source.txt').write_bytes(b'x' * int(sys.argv[2]))
''', marker_directory(generation), str(len(marker_bytes(generation))))
            with registry_lock():
                expect_summary(lambda: verified_binding(session, enroll=True), 'does not match the expected bytes')
            print('PASS: unapproved same-size marker contents refused', flush=True)
        else:
            with registry_lock():
                verified_binding(session)
            owner = dict(zip(('uid', 'gid'), registration.developer))
            assert marker_bytes(generation) == as_developer(
                owner, '/usr/bin/cat', str(marker)).encode('ascii')
    print('PASS: registered executor test unit, mounts, directory and account removed', flush=True)


def main():
    if (not sys.flags.isolated or sys.flags.optimize or os.geteuid() != 0
            or len(sys.argv) != 4 or sys.argv[1] not in ('--local', '--ci', '--ci-missing')
            or Path('/proc/1/comm').read_text().strip() != 'systemd'
            or not os.path.samestat(os.stat('/proc/self/ns/mnt'), os.stat('/proc/1/ns/mnt'))):
        raise SystemExit('Use sudo python3 -I on the systemd host with --local PROJECT_ID GENERATION')
    mode, project_id, generation = sys.argv[1:]
    identifier(project_id)
    identifier(generation)
    kernel = Path('/proc/sys/kernel/osrelease').read_text().lower()
    if mode == '--local':
        support['check_local'](kernel)
    elif ('microsoft' in kernel or os.getenv('GITHUB_ACTIONS') != 'true'
          or os.getenv('RUNNER_ENVIRONMENT') != 'github-hosted'):
        raise SystemExit('Expected a disposable hosted CI runner')
    os.umask(0o077)
    os.chdir('/')
    if mode == '--ci-missing':
        with registry_lock():
            expect_summary(lambda: current_registration(project_id), 'registration no longer exists')
        print('PASS: old project ID refused after managed delete and recreate', flush=True)
        return
    require_backend()
    check_account_hooks()
    signal.signal(signal.SIGTERM, support['interrupt'])
    with protect_workstation() if mode == '--local' else nullcontext():
        accept(project_id, generation, hosted=mode == '--ci')


if __name__ == '__main__':
    main()
