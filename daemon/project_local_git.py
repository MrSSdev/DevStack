"""Initialize a new, empty Git repository after registration, never as the controller."""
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
import tempfile
from contextlib import ExitStack


DIR = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
REVISION = re.compile(r'[0-9a-f]{64}')
MESSAGES = {
    'created': 'Utworzono lokalne repozytorium Git bez commitów.',
    'existing': 'Wykryto lokalne repozytorium Git. Zachowano je bez zmian.',
    'parent': 'Projekt znajduje się wewnątrz innego repozytorium Git.',
    'conflict': 'Wykryto inne metadane Git. Sprawdź katalog projektu.',
    'absent': 'Brak lokalnego repozytorium Git.',
    'stale': 'Katalog lub rejestracja projektu uległy zmianie. Odśwież widok.',
    'legacy': 'Projekt bez identyfikatora rejestracji. Inicjalizacja Git jest niedostępna.',
}


def mode(directory, name):
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return 0


def metadata(directory):
    marker = mode(directory, '.git')
    if marker:
        if stat.S_ISDIR(marker):
            git = os.open('.git', DIR, dir_fd=directory)
            try:
                if (stat.S_ISREG(mode(git, 'HEAD')) and stat.S_ISDIR(mode(git, 'objects'))
                        and stat.S_ISDIR(mode(git, 'refs')) and not mode(git, 'commondir')):
                    return 'existing'
            finally:
                os.close(git)
        return 'conflict'
    if mode(directory, 'HEAD') and (mode(directory, 'objects') or mode(directory, 'refs')):
        return 'conflict'  # A bare repository must not become a nested working tree.
    return 'absent'


def publish(stage, root):
    # Linux RENAME_NOREPLACE prevents even an empty directory created by a
    # competing editor from being overwritten between inspection and publication.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(stage, b'.git', root, b'.git', 1) != 0:
        raise OSError(ctypes.get_errno(), 'Git initialization could not be published')


def work(path, registration, initialize, expected):
    """Developer worker. Never ask Git to open the existing project or its config."""
    if os.geteuid() == 0 or os.getegid() == 0:
        raise ValueError('Developer identity required')
    with ExitStack() as stack:
        root = None
        parents = []
        for part in path.parts:
            if root is not None:
                parents.append(root)
            root = os.open(part, DIR, dir_fd=root)
            stack.callback(os.close, root)
        if any(metadata(fd) != 'absent' for fd in parents):
            return {'state': 'parent'}
        info = os.fstat(root)
        if info.st_uid != os.geteuid():
            return {'state': 'conflict'}
        revision = hashlib.sha256(f'{registration}:{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}'.encode()).hexdigest()
        if expected is not None and expected != revision:
            return {'state': 'stale'}
        state = metadata(root)
        if not initialize or state != 'absent':
            return {'state': state, 'revision': revision}
        # A fresh directory on this filesystem allows one atomic publication.
        # Empty templates and an isolated environment avoid host hooks/config.
        with tempfile.TemporaryDirectory(prefix='.devstack-git-', dir=f'/proc/self/fd/{root}') as folder:
            with ExitStack() as staging:
                stage = os.open(folder, DIR)
                staging.callback(os.close, stage)
                subprocess.run(['/usr/bin/git', 'init', '--quiet', '--initial-branch=main', '--template='],
                               cwd=f'/proc/self/fd/{stage}', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, check=True, timeout=4,
                               env={'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1',
                                    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_DIR': '.git', 'GIT_WORK_TREE': '.'})
                if (metadata(stage) != 'existing' or metadata(root) != 'absent'
                        or any(metadata(fd) != 'absent' for fd in parents)
                        or not os.path.samestat(info, path.stat(follow_symlinks=False))):
                    return {'state': 'conflict'}
                publish(stage, root)
        if metadata(root) != 'existing' or not os.path.samestat(info, path.stat(follow_symlinks=False)):
            return {'state': 'conflict'}
        return {'state': 'created'}


def require_idle(project):
    """Caller holds registry_lock through publication. Leave idle grants untouched."""
    import project_executor_sessions as sessions

    journal = sessions.Journal(recover=False)
    units = sessions.require_tracked_resources(journal, project_id=project)
    for sid, entry in journal.records.items():
        if entry['request']['project_id'] != project:
            continue
        session = sessions.DurableSession(journal.base, sid, entry)
        if (entry['state'] not in sessions.TERMINAL and entry['state'] != 'authorized'
                or sessions.paperclip_run(session) is not None
                or session.unit in units or sessions.BROWSER_PREFIX + sid + '.service' in units):
            raise ValueError('Project is in use')


def operate(slug, *, initialize=False, expected=None):
    from project_isolation_preflight import CONFIG, REGISTRY, project_spec, read_control_json

    registry = read_control_json(REGISTRY)
    spec = project_spec(read_control_json(CONFIG), registry, slug)
    if spec['identity'] == 'legacy':
        return {'state': 'legacy', 'message': MESSAGES['legacy']}
    row = registry[slug]
    account = pwd.getpwnam(spec['developer'])
    if (spec['identity'] != 'registered' or row.get('isolation_publish_pending')
            or row.get('engine_status', 'ready') != 'ready' or account.pw_uid == 0 or account.pw_gid == 0
            or account.pw_dir != '/home/' + spec['developer']):
        raise ValueError('Unconfirmed project')
    properties = []
    if initialize:
        require_idle(row['project_id'])
        properties.append('--property=ReadWritePaths=' + row['path'])
    result = subprocess.run(
        ['/usr/bin/systemd-run', '--quiet', '--wait', '--pipe', '--collect', '--service-type=exec',
         '--uid=' + spec['developer'], '--gid=' + str(account.pw_gid), '--working-directory=/',
         '--property=NoNewPrivileges=yes', '--property=ProtectSystem=strict', '--property=ProtectHome=read-only',
         '--property=PrivateNetwork=yes', '--property=PrivateDevices=yes', '--property=PrivateTmp=yes',
         '--property=InaccessiblePaths=-/etc/devstack -/var/lib/devstack -/var/lib/devstack-web -/run/devstack -/mnt/c',
         '--property=PartOf=devstackd.service', '--property=RuntimeMaxSec=7s', '--property=UMask=0077', *properties,
         '/usr/bin/python3', '-I', '-S', '-B', str(Path(__file__).resolve())],
        input=json.dumps([slug, row['project_id'], initialize, expected]), capture_output=True,
        text=True, timeout=10, check=True, close_fds=True)
    view = json.loads(result.stdout)
    state = view['state']
    if state not in MESSAGES or not initialize and state == 'created':
        raise ValueError('Invalid Git status')
    public = {'state': state, 'message': MESSAGES[state]}
    if state == 'absent':
        if not REVISION.fullmatch(view['revision']):
            raise ValueError('Invalid Git revision')
        public['revision'] = view['revision']
    return public


if __name__ == '__main__':
    account = pwd.getpwuid(os.geteuid())
    slug, registration, initialize, expected = json.load(sys.stdin)
    if (account.pw_name in ('devstackweb', 'www-data') or not re.fullmatch(r'[a-z][a-z0-9-]{1,39}', slug)
            or slug == 'devstack-source' or type(initialize) is not bool):
        sys.exit(1)
    print(json.dumps(work(Path(account.pw_dir) / 'projects' / slug, registration, initialize, expected)))
