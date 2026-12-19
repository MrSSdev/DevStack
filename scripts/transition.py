#!/usr/bin/env python3
"""Offline compatibility checks and reversible retirement of Beta 1 entry points."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

STATE = Path('/var/lib/devstack')
UNITS = Path('/etc/systemd/system')
NGINX = Path('/etc/nginx')
OLD_PANEL = '868c8f3569ef10ab77aa0bbdf45e3bc77ce34ebc4fa387fe7b8ac4f3e1523de4'
PREVIOUS_PANELS = {OLD_PANEL, 'dba6dbe2bf13d3fe4458f1c56e1142415bed9fb10c8d6ef20eaf169a2ccf6219'}
PRIVATE_SITES = {
    'b74612fd9d637b1fa84c9ca90aa0ccf0a3ec614b422394ee2fe8a349d495b5c3',
    'ceda5a563b7eb3d14a456d4256b16357cbf02a42e767026dc76df143c993999f',
}
SOCKETS = ('devstack-paperclip.socket', 'devstack-paperclip-native.socket')
FILES = [UNITS / name for name in (*SOCKETS, 'devstack-paperclip@.service', 'devstack-paperclip-native@.service')]
FILES += [UNITS / (name + '.d') for name in (*SOCKETS, 'devstack-paperclip@.service', 'devstack-paperclip-native@.service')]
FILES += [UNITS / 'devstackd.service.wants' / name for name in SOCKETS]
FILES += [NGINX / sub / 'devstack-manager.conf' for sub in ('sites-enabled', 'sites-available')]
PANEL = NGINX / 'sites-available/devstack-browser-local.conf'


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def check_registry(state):
    for slug, project in state.items():
        require(re.fullmatch('[a-z][a-z0-9-]{1,39}', slug) and isinstance(project, dict), 'Invalid project')
        require(not project.get('agent_grants') and not project.keys() & {
            'isolation_id', 'isolated_database_owner', 'isolation_publish_pending', 'deletion'
        }, f'{slug} needs a separate data/hosting conversion before this update. See docs/TRANSITION.md.')


def check():
    check_registry(json.loads((STATE / 'projects.json').read_text()))
    job = STATE / 'engine-job.json'
    if job.exists():
        require(json.loads(job.read_text()).get('state') in ('failed', 'succeeded'), 'Installer busy')
    require(not (STATE / 'engine-db-reservation.json').exists(), 'Pending database reservation')
    require(not PANEL.is_symlink() and PANEL.is_file(), 'Missing protected browser site')
    source = Path(__file__).with_name('devstack-browser-local-nginx.conf')
    require(PANEL.read_bytes() == source.read_bytes() or hashlib.sha256(PANEL.read_bytes()).hexdigest() in PREVIOUS_PANELS,
            'Custom browser site needs review')
    private = FILES[-1]
    if os.path.lexists(private):
        require(not private.is_symlink() and hashlib.sha256(private.read_bytes()).hexdigest() in PRIVATE_SITES,
                'Custom legacy site needs review')
    if os.path.lexists(FILES[-2]):
        require(FILES[-2].is_symlink() and FILES[-2].resolve() == private, 'Unknown enabled site')
    active = subprocess.check_output(['systemctl', 'list-units', '--no-legend', '--plain', '--no-pager',
                                      'devstack-paperclip*@*.service', 'devstack-pilot-*', 'devstack-executor-*',
                                      'devstack-engine-*'], text=True)
    require(not active.strip(), 'Stop legacy project jobs before updating')


def ctl(*args):
    subprocess.run(['systemctl', *args], check=True)


def migrate(backup):
    check()
    active = []
    for name in SOCKETS:
        if (UNITS / name).exists() and subprocess.run(['systemctl', 'is-active', '--quiet', name]).returncode == 0:
            active.append(name)
    (backup / 'sockets.json').write_text(json.dumps(active))
    for name in active:
        ctl('stop', name)
    check()
    for path in FILES:
        if os.path.lexists(path):
            saved = backup / str(path).lstrip('/')
            saved.parent.mkdir(parents=True, exist_ok=True)
            path.rename(saved)
    if hashlib.sha256(PANEL.read_bytes()).hexdigest() in PREVIOUS_PANELS:
        shutil.copy2(PANEL, backup / PANEL.name)
        shutil.copyfile(Path(__file__).with_name('devstack-browser-local-nginx.conf'), PANEL)
    ctl('daemon-reload')
    subprocess.run(['nginx', '-t'], check=True)
    ctl('reload', 'nginx')


def rollback(backup):
    if not (backup / 'sockets.json').exists():
        return
    if (backup / PANEL.name).exists():
        shutil.copy2(backup / PANEL.name, PANEL)
    for path in reversed(FILES):
        saved = backup / str(path).lstrip('/')
        if os.path.lexists(saved):
            require(not os.path.lexists(path), 'Conflicting file during rollback')
            saved.rename(path)
    ctl('daemon-reload')
    subprocess.run(['nginx', '-t'], check=True)
    ctl('reload', 'nginx')
    for name in json.loads((backup / 'sockets.json').read_text()):
        require(name in SOCKETS, 'Unexpected service')
        ctl('start', name)


if __name__ == '__main__':
    require(os.geteuid() == 0, 'Root required')
    if sys.argv[1:] == ['check']:
        check()
    else:
        action, name = sys.argv[1:]
        require(re.fullmatch('/var/backups/devstack/update-[A-Za-z0-9]{8}', name), 'Invalid backup')
        folder = Path(name)
        require(not folder.is_symlink() and folder.stat().st_uid == 0 and folder.stat().st_mode & 0o077 == 0,
                'Unsafe backup')
        {'migrate': migrate, 'rollback': rollback}[action](folder)
