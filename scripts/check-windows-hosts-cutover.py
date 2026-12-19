#!/usr/bin/env python3
"""Read-only preflight for retiring the legacy browser origin in WSL."""
import hashlib
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SYSTEM32 = Path('/mnt/c/Windows/System32')
KERNEL_RELEASE = Path('/proc/sys/kernel/osrelease')
INSTALLED_BROWSER = Path('/opt/devstack/scripts/devstack-browser-local-nginx.conf')
TASK = r'\DevStack Hosts Event Sync'
WINDOWS_POWERSHELL = r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
XMLNS = '{http://schemas.microsoft.com/windows/2004/02/mit/task}'
HOSTS_MARKERS = {b'# BEGIN DevStack managed domains', b'# DevStack local domains'}


def expected_actions(root):
    # The existing Windows installer hashes the two files as shipped. GitHub's
    # Windows checkout uses CRLF; other supported checkouts may use LF.
    sources = [(root / 'windows' / name).read_bytes().replace(b'\r\n', b'\n')
               for name in ('watch-hosts.ps1', 'hosts-lib.ps1')]
    actions = set()
    for newline in (b'\n', b'\r\n'):
        hashes = ':'.join(hashlib.sha256(data.replace(b'\n', newline)).hexdigest().upper()
                          for data in sources)
        release = hashlib.sha256(hashes.encode('ascii')).hexdigest()
        watcher = rf'C:\DevStack\Hosts\release-{release}\watch-hosts.ps1'
        actions.add(('-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden '
                     f'-ExecutionPolicy Bypass -File "{watcher}" -Once').casefold())
    return actions


def compatible_task(xml, root):
    if not xml or len(xml) > 65536:
        return False
    try:
        # schtasks /XML uses either UTF-16 (with BOM) or UTF-8. Match XML
        # elements, not localized status text or filename substrings.
        if xml.startswith((b'\xff\xfe', b'\xfe\xff')):
            source = xml.decode('utf-16')
        elif xml.startswith(b'<\x00'):
            source = xml.decode('utf-16-le')
        else:
            source = xml.decode('utf-8-sig')
        if '<!DOCTYPE' in source or '<!ENTITY' in source:
            return False
        task = ET.fromstring(source.strip())
    except (UnicodeError, ET.ParseError, ValueError):
        return False
    if task.tag != XMLNS + 'Task':
        return False
    principals = task.find(XMLNS + 'Principals')
    actions = task.find(XMLNS + 'Actions')
    triggers = task.find(XMLNS + 'Triggers')
    settings = task.find(XMLNS + 'Settings')
    if (principals is None or len(principals) != 1
            or principals[0].tag != XMLNS + 'Principal'
            or actions is None or len(actions) != 1 or actions[0].tag != XMLNS + 'Exec'
            or (triggers is not None and len(triggers))
            or settings is None):
        return False
    principal = principals[0]
    execution = actions[0]
    command = execution.findtext(XMLNS + 'Command', default='')
    arguments = execution.findtext(XMLNS + 'Arguments', default='')
    context = actions.get('Context')
    true = ('true', '1')
    return (settings.findtext(XMLNS + 'Enabled', default='true') in true
            and settings.findtext(XMLNS + 'AllowStartOnDemand', default='true') in true
            and bool(principal.findtext(XMLNS + 'UserId', default='').strip())
            and (context is None or context == principal.get('id'))
            and principal.findtext(XMLNS + 'LogonType') == 'S4U'
            and principal.findtext(XMLNS + 'RunLevel') == 'HighestAvailable'
            and command.isascii() and command.casefold() == WINDOWS_POWERSHELL.casefold()
            and arguments.isascii() and arguments.casefold() in expected_actions(root))


def windows_hosts_present(system32):
    drive = system32.parent.parent
    for path in (drive / 'DevStack/Hosts', drive / 'ProgramData/DevStack/watch-hosts.ps1',
                 drive / 'DevStack/LocalNotifications/DevStack.Notifications.exe'):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except PermissionError:
            # The protected Hosts directory is deliberately not readable.
            return True
        else:
            return True
    with (system32 / 'drivers/etc/hosts').open('rb') as hosts:
        # Only the managed markers are relevant; never print any host rows.
        return any(line.strip().removeprefix(b'\xef\xbb\xbf') in HOSTS_MARKERS for line in hosts)


def first_cutover(*, root, kernel_release, installed_browser, system32, windows_opt_in,
                  run=subprocess.run):
    if installed_browser.is_file() or 'microsoft' not in kernel_release.read_text().lower():
        return 'not-needed'
    scheduler = system32 / 'schtasks.exe'
    integrated = windows_opt_in or windows_hosts_present(system32)
    result = run([str(scheduler), '/Query', '/TN', TASK, '/XML'], check=False, timeout=8,
                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode == 0:
        return 'ready' if compatible_task(result.stdout, root) else 'incompatible'
    # A missing or unreadable task is never a PASS on a known Windows
    # deployment. A standalone WSL with no DevStack Windows files, managed
    # entries or opt-in does not require adding Windows integration.
    return 'unconfirmed' if integrated else 'standalone'


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('enabled', 'disabled'):
        return 2
    try:
        status = first_cutover(root=ROOT, kernel_release=KERNEL_RELEASE,
                               installed_browser=INSTALLED_BROWSER, system32=SYSTEM32,
                               windows_opt_in=sys.argv[1] == 'enabled')
    except (OSError, ValueError, subprocess.SubprocessError):
        status = 'unconfirmed'
    if status in ('not-needed', 'standalone', 'ready'):
        if status == 'ready':
            print('[Windows] Verified the registered v2 Hosts Event Sync action.')
        return 0
    print(f'[Windows] Hosts Event Sync is {status} for the first .local cutover. '
          'No deployment attempted. Prepare the existing task with the matching verified '
          'DevStack Windows bundle, then rerun the update. '
          'If the previously installed task is missing or unreadable, restore or verify it first.',
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
