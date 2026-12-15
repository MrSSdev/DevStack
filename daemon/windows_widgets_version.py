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
import uuid

POWERSHELL = Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/read-windows-widgets.ps1'
REFRESH_SECONDS = 120
VERSION = re.compile(rb'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}')
SYSTEMCTL = ('/usr/bin/systemctl', '--system')
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def parse_result(stdout):
    value = stdout.strip()
    if value == b'absent':
        return {'status': 'absent'}
    if value.startswith(b'installed '):
        version = value[len(b'installed '):]
        if VERSION.fullmatch(version) and all(int(part) <= 65535 for part in version.split(b'.')):
            return {'status': 'installed', 'version': version.decode('ascii')}
    return {'status': 'unavailable'}


def unit_properties(unit, keys):
    status = subprocess.check_output(
        [*SYSTEMCTL, 'show', '--no-pager', *('--property=' + key for key in keys), '--', unit],
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=3,
    )
    return dict(line.split('=', 1) for line in status.splitlines() if '=' in line)


def stop_owned_unit(unit, identity):
    try:
        if unit_properties(unit, identity) == identity:
            subprocess.run([*SYSTEMCTL, 'stop', '--', unit], **QUIET, timeout=4)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass


def probe(runtime, uid, gid):
    return windows_action(runtime, uid, gid, SCRIPT, 'Read-DevStackWidgetRegistration', parse_result)


def windows_action(runtime, uid, gid, script, operation, parse):
    if not uid or not gid or not POWERSHELL.is_file():
        return {'status': 'unavailable'}
    try:
        command = script.read_text(encoding='ascii') + '\n' + operation + '\n'
        encoded = base64.b64encode(command.encode('utf-16le')).decode('ascii')
        # PID 1 opens the private, root-owned output path before applying the
        # developer identity. The Windows request receives only fixed code.
        with tempfile.TemporaryDirectory(dir=runtime, prefix='.widgets-probe-') as folder:
            output = Path(folder) / 'result'
            purpose = 'windows-widgets-version' if script == SCRIPT else 'qwen'
            unit = f'devstack-{purpose}-{uuid.uuid4().hex}.service'
            # The private directory gives each invocation a marker independent
            # of the name that PID 1 uses to reject collisions.
            description = 'DevStack ' + purpose + ' ' + output.parent.name
            identity = {'Id': unit, 'LoadState': 'loaded', 'Transient': 'yes', 'Description': description}
            expected = {**identity, 'ActiveState': 'active', 'SubState': 'exited', 'Result': 'success',
                        'ExecMainCode': '1', 'ExecMainStatus': '0'}
            try:
                subprocess.run(
                    ['/usr/bin/systemd-run', '--system', '--quiet', '--collect', '--service-type=oneshot',
                     '--unit=' + unit, '--description=' + description,
                     '--uid=' + str(uid), '--gid=' + str(gid), '--working-directory=/',
                     '--expand-environment=no', '--property=PartOf=devstackd.service',
                     '--property=NoNewPrivileges=yes', '--property=PrivateTmp=yes',
                     '--property=PrivateDevices=yes', '--property=ProtectKernelTunables=yes',
                     '--property=ProtectKernelModules=yes', '--property=ProtectControlGroups=yes',
                     '--property=RemainAfterExit=yes', '--property=TimeoutStartSec=8s',
                     '--property=TimeoutStopSec=2s', '--property=StandardInput=null',
                     '--property=StandardError=null', '--property=UMask=0077',
                     '--property=StandardOutput=file:' + str(output),
                     '/usr/bin/env', '-i', '--chdir=' + str(POWERSHELL.parents[2]), 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8',
                     str(POWERSHELL), '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                    **QUIET, timeout=15, check=True,
                )
                if unit_properties(unit, expected) == expected:
                    with output.open('rb') as stream:
                        payload = stream.read(128)
                    if len(payload) < 128:
                        return parse(payload)
            finally:
                # PID 1 can have accepted the start before the client fails
                # or times out. Verify ownership even on those paths.
                stop_owned_unit(unit, identity)
    except (OSError, UnicodeError, subprocess.SubprocessError):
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
