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
CORE_WATCHDOG_US = 180_000_000
CORE_UNIT = "devstackd.service"
CGROUP_ROOT = Path('/sys/fs/cgroup')
OWNER_SLICE = r'/system.slice/system-devstack\x2dpaperclip\x2dnative.slice/'


def owner_unit_name(value):
    return isinstance(value, str) and OWNER_UNIT.fullmatch(value) is not None


def owner_invocation_id(value):
    return isinstance(value, str) and INVOCATION.fullmatch(value) is not None and int(value, 16) != 0


def _show_owner(unit):
    query = ('Id,LoadState,ActiveState,MainPID,InvocationID,ControlGroup,KillMode,'
             'SendSIGKILL,NotifyAccess,WatchdogUSec,WatchdogSignal,Restart,BindsTo,After')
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
            or fields.get('WatchdogSignal') not in ('9', 'KILL', 'SIGKILL') or fields.get('Restart') != 'no'
            or any(CORE_UNIT not in fields.get(key, '').split() for key in ('BindsTo', 'After'))):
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
        # systemctl may enumerate the same dependencies in a different
        # order on every read. Keep multiplicity and all other fields exact.
        fields = fields.copy()
        for key in ('After', 'BindsTo'):
            if key in fields:
                fields[key] = tuple(sorted(fields[key].split()))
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

def require_controller_watchdog():
    status, core = _show_owner(CORE_UNIT)
    if (status or core.get('LoadState') != 'loaded' or core.get('ActiveState') != 'active'
            or not owner_invocation_id(core.get('InvocationID'))
            or not re.fullmatch(r'[1-9][0-9]{0,15}', core.get('MainPID', ''))
            or core.get('ControlGroup') != '/system.slice/' + CORE_UNIT
            or core.get('NotifyAccess') != 'main' or core.get('WatchdogUSec') not in ('3min', '180s')
            or core.get('WatchdogSignal') not in ('9', 'KILL', 'SIGKILL')
            or core.get('KillMode') != 'control-group' or core.get('SendSIGKILL') != 'yes'):
        raise ValueError('The Core watchdog witness is unavailable')


def require_lifetime_owner():
    records = Path('/proc/self/cgroup').read_text(encoding='ascii').splitlines()
    if len(records) != 1 or not records[0].startswith('0::/system.slice/'):
        raise ValueError('Native owner cgroup is unconfirmed')
    group = records[0][len('0::'):]
    unit, invocation = group.rsplit('/', 1)[-1], os.environ.get('INVOCATION_ID')
    Watchdog.from_environment(required=True)
    verify_lifetime_owner(unit, invocation, pid=os.getpid(), cgroup=group)
    require_controller_watchdog()
    return unit, invocation


def recent_channel(core_unit, *, owners=1):
    """Observe the last authenticated peer heartbeat without opening the private socket."""
    query = 'Id,MainPID,ActiveState,InvocationID,NotifyAccess,StatusText,ControlGroup'
    result = subprocess.run(['/usr/bin/systemctl', 'show', '--no-pager', '--all', '--property=' + query,
                             '--', core_unit, 'devstack-paperclip-native@*.service'],
                            timeout=0.5, check=True, encoding='ascii', stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    active = {}
    for block in result.stdout.strip().split('\n\n'):
        pairs = [line.split('=', 1) for line in block.splitlines()]
        fields = dict(pairs)
        if len(pairs) != len(fields) or set(fields) != set(query.split(',')):
            return False
        if fields['ActiveState'] == 'active':
            if fields['Id'] in active or not re.fullmatch(r'[1-9][0-9]{0,15}', fields['MainPID']):
                return False
            active[fields['Id']] = fields
    if owners not in (1, 2) or len(active) != owners + 1 or core_unit not in active:
        return False
    core = active.pop(core_unit)
    if len({item['MainPID'] for item in active.values()}) != owners:
        return False
    return all(current_channel(unit, owner, core) for unit, owner in active.items())


def current_channel(unit, owner, core):
    if (not owner_unit_name(unit) or owner['ControlGroup'] != OWNER_SLICE + unit
            or owner['NotifyAccess'] != 'main' or not owner_invocation_id(owner['InvocationID'])):
        return False
    match = re.fullmatch(r'channel ([a-f0-9]{32}) ([0-9]+) ([0-9]{1,20})', owner['StatusText'])
    if not match or match[1] != owner['InvocationID'] or match[2] != core['MainPID']:
        return False
    return 0 <= time.clock_gettime_ns(time.CLOCK_BOOTTIME) - int(match[3]) < 30_000_000_000


class Watchdog:
    """Notify only from the supervised service main loop at healthy boundaries."""
    def __init__(self, address, watchdog_usec=OWNER_WATCHDOG_US):
        self.address = address
        self.poll_seconds = watchdog_usec / 4_000_000
        self.last = None

    @classmethod
    def from_environment(cls, *, required=False, watchdog_usec=OWNER_WATCHDOG_US):
        address = os.environ.get('NOTIFY_SOCKET')
        watchdog_pid = os.environ.get('WATCHDOG_PID')
        configured_usec = os.environ.get('WATCHDOG_USEC')
        if (address and address.startswith(('/', '@')) and len(os.fsencode(address)) < 108
                and watchdog_pid in (None, str(os.getpid()))
                and configured_usec == str(watchdog_usec)):
            return cls('\x00' + address[1:] if address.startswith('@') else address, watchdog_usec)
        if required:
            raise ValueError('Native owner watchdog is unconfirmed')
        return None

    def _notify(self, message):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as notify:
            notify.sendto(message, self.address)

    def clear_channel(self):
        try:
            self._notify(b'STATUS=')
        except OSError:
            pass  # A missed status update must never prevent cleanup.

    def heartbeat(self, *, can_kick=True, force=False, peer_pid=None):
        if not can_kick:
            return False
        now = time.monotonic()
        if not force and self.last is not None and now - self.last < self.poll_seconds:
            return False
        message = b'WATCHDOG=1'
        invocation = os.environ.get('INVOCATION_ID')
        if peer_pid is not None and owner_invocation_id(invocation):
            stamp = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            message += f'\nSTATUS=channel {invocation} {peer_pid} {stamp}'.encode('ascii')
        self._notify(message)
        self.last = now
        return True
