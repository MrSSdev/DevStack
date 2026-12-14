"""Fixed Playwright service for an authorized Programmer. No project code or checkout in this unit."""
import base64
import grp
import os
import pwd
from pathlib import Path
import stat
import subprocess
import syslog
import time

from project_isolation_preflight import protected_control, protected_parents
from project_lifecycle import IO_URING_SYSCALLS, RUNTIME_SECURITY_SETTINGS, SYSTEMD_RUN

CHROME = Path('/opt/google/chrome/chrome')


def available(release):
    if release is None:
        return False
    playwright = release / 'playwright/node_modules/playwright/package.json'
    try:
        if not CHROME.is_file() or not playwright.is_file():
            return False
        protected_parents(playwright)
        protected_control(playwright, directory=False)
        protected_parents(CHROME)
        protected_control(CHROME, directory=False)
        for folder, dirs, files in os.walk(CHROME.parent):
            for name in (*dirs, *files):
                path = Path(folder, name)
                if path.is_symlink():
                    if not path.resolve(strict=True).is_relative_to(CHROME.parent):
                        raise ValueError('Chrome dependency outside the package directory')
                else:
                    protected_control(path, directory=path.is_dir())
        owner = subprocess.run(['/usr/bin/dpkg-query', '-S', str(CHROME)], capture_output=True,
                               text=True, timeout=5, check=True, env={'LANG': 'C', 'PATH': '/usr/bin:/bin'})
        if owner.stdout.strip() != 'google-chrome-stable: ' + str(CHROME):
            raise ValueError('Unsupported browser package')
    except (OSError, ValueError, subprocess.SubprocessError):
        syslog.syslog(syslog.LOG_ERR, 'Programmer browser unavailable: invalid Chrome or Playwright installation')
        return False
    return True


def companion_ready(session, *, timeout=2):
    unit = f'devstack-browser-{session.session_id}.service'
    socket_path = Path('/run') / session.runtime_directory / 'browser-channel/endpoint/control.sock'
    try:
        if not stat.S_ISSOCK(socket_path.lstat().st_mode):
            return False
        return subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', unit], timeout=timeout,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start_browser(session, work, domain, release, net, *, fixture_only=False, native=False):
    # Full UUID, encoded to fit a Linux account name. PID 1 owns the separate
    # short-lived browser identity. A static account must never be selected.
    browser_user = 'dsb-' + base64.b32encode(bytes.fromhex(session.session_id)).decode().rstrip('=').lower()
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(browser_user)
        except KeyError:
            continue
        raise ValueError('Browser identity is already in use')
    root = work / 'browser-root'
    gate = work / 'browser-channel'
    gate.mkdir(mode=0o700)
    control = gate / 'endpoint'
    root.mkdir()
    root.chmod(0o755)
    etc = root / 'etc'
    etc.mkdir()
    etc.chmod(0o755)
    for filename, data in {
        'hosts': f'127.0.0.1 localhost {domain}\n::1 localhost\n',
        'nsswitch.conf': 'hosts: files\npasswd: files\ngroup: files\n',
    }.items():
        path = etc / filename
        path.write_text(data)
        path.chmod(0o644)
    for entry in ('passwd', 'group'):
        (etc / entry).symlink_to('/tmp/' + entry)
    for entry in ('bin', 'lib', 'lib64'):
        (root / entry).symlink_to('usr/' + entry)
    # Only root can traverse gate on the host. The worker sees a writable bind
    # and the launcher maps a read-only view in the terminal's private namespace.
    control.mkdir()
    control.chmod(0o733)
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
    # of the verified session. Cleanup also checks the companion cgroup.
    properties = [
        f'BindsTo={session.unit}', f'After={session.unit}', 'DynamicUser=yes', f'User={browser_user}',
        f'RootDirectory={root}', 'MountAPIVFS=yes', 'BindLogSockets=no', 'PrivatePIDs=yes', 'PrivateDevices=yes',
        'PrivateIPC=yes', 'PrivateMounts=yes', 'ProtectSystem=strict', 'ProtectHome=yes',
        'ProtectKernelTunables=yes', 'ProtectKernelModules=yes', 'ProtectKernelLogs=yes',
        'ProtectControlGroups=yes', 'RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6',
        'CapabilityBoundingSet=', 'UMask=0077', 'Restart=no', 'KillMode=control-group',
        # The native executor enforces the Paperclip budget and stop via BindsTo.
        'TimeoutStopSec=3s', 'RuntimeMaxSec=infinity' if native and not fixture_only else 'RuntimeMaxSec=1800s',
        'MemoryMax=1G', 'TasksMax=256',
        'LimitCORE=0', 'CPUQuota=200%', 'StandardOutput=null', 'StandardError=journal',
        'TemporaryFileSystem=/tmp:rw,nosuid,nodev,size=256M,mode=1777',
        'InaccessiblePaths=-/sys -/usr/lib/wsl -/run/host -/run/systemd -/run/dbus -/run/credentials',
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
    if fixture_only:
        args.append('paperclip-fixture')
    try:
        subprocess.run(args, check=True, timeout=12, close_fds=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
    except (OSError, subprocess.SubprocessError) as exc:
        # The socket stays unavailable. An optional browser installation
        # cannot take away the project's terminal and private mail.
        detail = (getattr(exc, 'stderr', b'') or b'')[:512].decode(errors='replace')
        syslog.syslog(syslog.LOG_ERR, f'Browser {session.session_id} could not start: {type(exc).__name__} {detail}')
        return None
    # Type=exec confirms execve, before Node loads Playwright and imports the
    # CA. Publish the capability only after the worker is listening. This
    # also avoids tearing down an initializing root for a short-lived shell.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            mode = (control / 'control.sock').lstat().st_mode
            if stat.S_ISSOCK(mode) and stat.S_IMODE(mode) == 0o666:
                return control
        except FileNotFoundError:
            pass
        time.sleep(.05)
    syslog.syslog(syslog.LOG_ERR, 'Programmer browser unavailable: session socket did not become ready')
    return None
