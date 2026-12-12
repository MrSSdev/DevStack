"""Systemd lifecycle witness for an unbounded installed native task.

Private runtime support only: no orchestration, claims or durable settlement.
"""
import os
from pathlib import Path
import re
import socket
import subprocess
import time


OWNER_UNIT = re.compile(r'devstack-paperclip-native@[A-Za-z0-9._:-]{1,120}\.service\Z', re.ASCII)
INVOCATION = re.compile(r'[0-9a-f]{32}\Z', re.ASCII)
OWNER_WATCHDOG_US = 60_000_000
CGROUP_ROOT = Path('/sys/fs/cgroup')
OWNER_SLICE = r'/system.slice/system-devstack\x2dpaperclip\x2dnative.slice/'


def owner_unit_name(value):
    return isinstance(value, str) and OWNER_UNIT.fullmatch(value) is not None


def owner_invocation_id(value):
    return isinstance(value, str) and INVOCATION.fullmatch(value) is not None and int(value, 16) != 0


def _show_owner(unit):
    query = ('Id,LoadState,ActiveState,MainPID,InvocationID,ControlGroup,KillMode,'
             'SendSIGKILL,NotifyAccess,WatchdogUSec,WatchdogSignal,Restart')
    result = subprocess.run(['/usr/bin/systemctl', 'show', '--no-pager', '--all',
                             '--property=' + query, '--', unit], check=False,
                            timeout=3, encoding='ascii', stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    pairs = [line.split('=', 1) for line in result.stdout.splitlines() if '=' in line]
    fields = dict(pairs)
    if len(pairs) != len(fields) or fields.get('Id') != unit:
        raise ValueError('Unconfirmed native owner manager response')
    return result.returncode, fields


def verify_lifetime_owner(unit, invocation, *, pid=None, cgroup=None):
    """Refuse absent, replaced, foreign or non-watchdog service witnesses."""
    if not owner_unit_name(unit) or not owner_invocation_id(invocation):
        raise ValueError('Invalid native owner lifetime identity')
    status, fields = _show_owner(unit)
    group = fields.get('ControlGroup', '')
    main = fields.get('MainPID', '')
    if (status or fields.get('LoadState') != 'loaded'
            or fields.get('ActiveState') != 'active' or fields.get('InvocationID') != invocation
            or not re.fullmatch(r'[1-9][0-9]{0,15}', main) or int(main) <= 1
            or group != OWNER_SLICE + unit
            or (pid is not None and main != str(pid)) or (cgroup is not None and group != cgroup)
            or fields.get('KillMode') != 'control-group' or fields.get('SendSIGKILL') != 'yes'
            or fields.get('NotifyAccess') != 'main' or fields.get('WatchdogUSec') not in ('1min', '60s')
            or fields.get('WatchdogSignal') not in ('9', 'KILL', 'SIGKILL') or fields.get('Restart') != 'no'):
        raise ValueError('The exact watchdog-owned native service is unavailable')


def lifetime_owner_stopped(unit, invocation):
    """Corroborate that this owner cgroup died; never a settlement receipt."""
    if not owner_unit_name(unit) or not owner_invocation_id(invocation):
        return False
    group = OWNER_SLICE + unit

    def inactive():
        status, fields = _show_owner(unit)
        loaded, active = fields.get('LoadState'), fields.get('ActiveState')
        if (fields.get('MainPID') != '0' or fields.get('ControlGroup') not in ('', group)
                or fields.get('InvocationID') not in (invocation, '', '0' * 32)):
            return None
        if status == 0 and loaded == 'loaded' and active in ('failed', 'inactive'):
            return fields
        if status in (0, 1) and loaded == 'not-found' and active == 'inactive' and fields.get('ControlGroup') == '':
            return fields
        return None

    try:
        path = CGROUP_ROOT / group.lstrip('/') / 'cgroup.events'

        def empty_group():
            try:
                rows = path.read_text(encoding='ascii').splitlines()
                return [r for r in rows if r.startswith('populated ')] == ['populated 0']
            except FileNotFoundError:
                # Missing events is not absence if the cgroup itself persists.
                try:
                    path.parent.stat()
                except FileNotFoundError:
                    return True
                return False

        # Most reconciliations race an ordinary live owner's cleanup. Avoid
        # manager calls under the registry lock if its group is populated.
        if not empty_group():
            return False
        witness = inactive()
        return witness is not None and empty_group() and witness == inactive()
    except (OSError, ValueError, subprocess.SubprocessError):
        return False

def require_lifetime_owner():
    records = Path('/proc/self/cgroup').read_text(encoding='ascii').splitlines()
    if len(records) != 1 or not records[0].startswith('0::/system.slice/'):
        raise ValueError('Native owner cgroup is unconfirmed')
    group = records[0][len('0::'):]
    unit, invocation = group.rsplit('/', 1)[-1], os.environ.get('INVOCATION_ID')
    Watchdog.from_environment(required=True)
    verify_lifetime_owner(unit, invocation, pid=os.getpid(), cgroup=group)
    return unit, invocation


class Watchdog:
    """Only call from the protected owner's main event loop at healthy boundaries."""
    def __init__(self, address):
        self.address = address
        self.poll_seconds = OWNER_WATCHDOG_US / 4_000_000
        self.last = None

    @classmethod
    def from_environment(cls, *, required=False):
        address = os.environ.get('NOTIFY_SOCKET')
        watchdog_pid = os.environ.get('WATCHDOG_PID')
        watchdog_usec = os.environ.get('WATCHDOG_USEC')
        if (address and address.startswith(('/', '@')) and len(os.fsencode(address)) < 108
                and watchdog_pid in (None, str(os.getpid()))
                and watchdog_usec == str(OWNER_WATCHDOG_US)):
            return cls('\x00' + address[1:] if address.startswith('@') else address)
        if required:
            raise ValueError('Native owner watchdog is unconfirmed')
        return None

    def heartbeat(self, *, can_kick=True):
        if not can_kick:
            return False
        now = time.monotonic()
        if self.last is not None and now - self.last < self.poll_seconds:
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as notify:
            notify.sendto(b'WATCHDOG=1', self.address)
        self.last = now
        return True
