"""Fixed Playwright service for an authorized Programmer. No project code or checkout in this unit."""
import os
from pathlib import Path
import subprocess
import syslog

from project_isolation_preflight import protected_control, protected_parents
from project_lifecycle import IO_URING_SYSCALLS, RUNTIME_SECURITY_SETTINGS, SYSTEMD_RUN

CHROME = Path('/opt/google/chrome/chrome')


def available():
    if not CHROME.exists():
        return False
    try:
        protected_parents(CHROME)
        protected_control(CHROME, directory=False)
    except (OSError, ValueError):
        syslog.syslog(syslog.LOG_ERR, 'Programmer browser unavailable: unprotected Chrome installation')
        return False
    return True


def start_browser(session, work, mapping, domain, release, net):
    uid, gid = mapping.runtime
    root = work / 'browser-root'
    control = work / 'browser-control'
    root.mkdir()
    root.chmod(0o755)
    etc = root / 'etc'
    etc.mkdir()
    etc.chmod(0o755)
    for name, data in {
        'passwd': f'programmer:x:{uid}:{gid}::/tmp/home:/usr/bin/false\n',
        'group': f'programmer:x:{gid}:\n',
        'hosts': f'127.0.0.1 localhost {domain}\n::1 localhost\n',
        'nsswitch.conf': 'hosts: files\npasswd: files\ngroup: files\n',
    }.items():
        path = etc / name
        path.write_text(data)
        path.chmod(0o644)
    for name in ('bin', 'lib', 'lib64'):
        (root / name).symlink_to('usr/' + name)
    control.mkdir(mode=0o700)
    os.chown(control, uid, gid)
    here = Path(__file__).parent
    sources = [str(path) for path in (
        '/usr/bin', '/usr/lib', '/usr/lib64', '/usr/share/fonts', '/usr/share/fontconfig',
        '/usr/share/nodejs', '/usr/share/mime', '/usr/share/icu', '/usr/share/zoneinfo',
        '/etc/fonts', '/etc/ld.so.cache', '/etc/ssl/certs/ca-certificates.crt',
    ) if Path(path).exists()]
    sources += [str(CHROME.parent), f'{release}/playwright:/opt/playwright',
                f'{here}/programmer_browser.cjs:/opt/browser.cjs',
                f'{here}/wsl_ca.py:/opt/trust.py',
                '/var/lib/devstack/ca/rootCA.pem:/opt/ca.pem']
    # Reverse stop ordering drains this service before systemd completes stop
    # of the verified session. Existing cleanup also checks the unique UID.
    properties = [
        f'BindsTo={session.unit}', f'After={session.unit}', f'User={uid}', f'Group={gid}',
        f'RootDirectory={root}', 'MountAPIVFS=yes', 'PrivatePIDs=yes', 'PrivateDevices=yes',
        'PrivateIPC=yes', 'PrivateMounts=yes', 'ProtectSystem=strict', 'ProtectHome=yes',
        'ProtectKernelTunables=yes', 'ProtectKernelModules=yes', 'ProtectKernelLogs=yes',
        'ProtectControlGroups=yes', 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6',
        'CapabilityBoundingSet=', 'UMask=0077', 'Restart=no', 'KillMode=control-group',
        'TimeoutStopSec=3s', 'RuntimeMaxSec=1800s', 'MemoryMax=1G', 'TasksMax=256',
        'LimitCORE=0', 'CPUQuota=200%', 'StandardOutput=null', 'StandardError=journal',
        'TemporaryFileSystem=/tmp:rw,nosuid,nodev,size=256M,mode=1777',
        'InaccessiblePaths=-/sys -/usr/lib/wsl -/run/host',
        f'NetworkNamespacePath=/proc/{os.getpid()}/fd/{net}',
        'BindReadOnlyPaths=' + ' '.join(sources),
        f'BindPaths={control}:/run/browser', 'ReadWritePaths=/run/browser',
        'SystemCallFilter=~' + IO_URING_SYSCALLS + ' ptrace process_vm_readv process_vm_writev '
        'bpf perf_event_open keyctl add_key request_key open_by_handle_at',
    ]
    args = [SYSTEMD_RUN, '--quiet', '--collect', '--service-type=exec',
            '--unit=devstack-browser-' + session.session_id + '.service',
            *(item for item in RUNTIME_SECURITY_SETTINGS if 'RestrictAddressFamilies=' not in item),
            *('--property=' + item for item in properties),
            '/usr/bin/env', '-i', 'HOME=/tmp/home', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8',
            '/usr/bin/node', '/opt/browser.cjs', domain]
    try:
        subprocess.run(args, check=True, timeout=12, close_fds=True,
                       env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
    except (OSError, subprocess.SubprocessError):
        # The socket stays unavailable. An optional browser installation
        # cannot take away the project's terminal and private mail.
        syslog.syslog(syslog.LOG_ERR, 'Programmer browser service could not start: ' + session.session_id)
    return control
