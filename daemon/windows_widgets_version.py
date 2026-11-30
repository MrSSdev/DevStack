"""Refresh a bounded, read-only MSIX snapshot through WSL Interop."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

POWERSHELL = Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/read-windows-widgets.ps1'
REFRESH_SECONDS = 120
VERSION = re.compile(rb'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}')


def parse_result(stdout):
    value = stdout.strip()
    if value == b'absent':
        return {'status': 'absent'}
    if value.startswith(b'installed '):
        version = value[len(b'installed '):]
        if VERSION.fullmatch(version) and all(int(part) <= 65535 for part in version.split(b'.')):
            return {'status': 'installed', 'version': version.decode('ascii')}
    return {'status': 'unavailable'}


def probe(runtime, uid, gid):
    if not uid or not gid or not POWERSHELL.is_file():
        return {'status': 'unavailable'}
    unit = 'devstack-windows-widgets-version.service'
    control = ['/usr/bin/systemctl', '--system']
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    expected = {'ActiveState': 'active', 'SubState': 'exited', 'Result': 'success',
                'ExecMainCode': '1', 'ExecMainStatus': '0'}
    started = False
    try:
        command = SCRIPT.read_text(encoding='ascii') + '\nRead-DevStackWidgetRegistration\n'
        encoded = base64.b64encode(command.encode('utf-16le')).decode('ascii')
        # PID 1 opens the private, root-owned output path before applying the
        # developer identity. The Windows request receives only fixed code.
        with tempfile.TemporaryDirectory(dir=runtime, prefix='.widgets-probe-') as folder:
            output = Path(folder) / 'result'
            started = True
            subprocess.run(
                ['/usr/bin/systemd-run', '--system', '--quiet', '--service-type=oneshot',
                 '--unit=' + unit, '--uid=' + str(uid), '--gid=' + str(gid), '--working-directory=/',
                 '--expand-environment=no', '--property=PartOf=devstackd.service',
                 '--property=NoNewPrivileges=yes', '--property=PrivateTmp=yes',
                 '--property=PrivateDevices=yes', '--property=ProtectKernelTunables=yes',
                 '--property=ProtectKernelModules=yes', '--property=ProtectControlGroups=yes',
                 '--property=RemainAfterExit=yes', '--property=CollectMode=inactive',
                 '--property=TimeoutStartSec=8s', '--property=TimeoutStopSec=2s',
                 '--property=StandardInput=null', '--property=StandardError=null',
                 '--property=UMask=0077', '--property=StandardOutput=file:' + str(output),
                 '/usr/bin/env', '-i', '--chdir=' + str(POWERSHELL.parents[2]), 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8',
                 str(POWERSHELL), '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                **quiet, timeout=15, check=True,
            )
            status = subprocess.check_output(
                [*control, 'show', '--no-pager', *('--property=' + key for key in expected), '--', unit],
                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=3,
            )
            properties = dict(line.split('=', 1) for line in status.splitlines() if '=' in line)
            if all(properties.get(key) == value for key, value in expected.items()):
                with output.open('rb') as stream:
                    payload = stream.read(128)
                if len(payload) < 128:
                    return parse_result(payload)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    finally:
        if started:
            for action, timeout in (('stop', 4), ('reset-failed', 3)):
                try:
                    subprocess.run([*control, action, '--', unit], **quiet, timeout=timeout)
                except (OSError, subprocess.SubprocessError):
                    pass
    return {'status': 'unavailable'}


def collect(cache, uid, gid):
    while True:
        result = probe(cache.parent, uid, gid)
        result['checkedAt'] = int(time.time())
        try:
            with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(json.dumps(result, separators=(',', ':')).encode('ascii'))
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o644)
                    temporary.replace(cache)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError:
            # The web reader expires any previous snapshot independently.
            pass
        time.sleep(REFRESH_SECONDS)


def start(cache, uid, gid):
    if POWERSHELL.is_file():
        threading.Thread(target=collect, args=(cache, uid, gid), daemon=True).start()
