"""Fail-closed service identity and signal test without host services."""
from pathlib import Path
import os
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemon"))
import paperclip_native_lifetime as life


UNIT = 'devstack-paperclip-native@0-123-456.service'
INV = '8' * 32
GROUP = '/system.slice/system-devstack\\x2dpaperclip\\x2dnative.slice/' + UNIT
FIELDS = dict(Id=UNIT, LoadState='loaded', ActiveState='active', InvocationID=INV,
              ControlGroup=GROUP, MainPID='123', KillMode='control-group', SendSIGKILL='yes',
              NotifyAccess='main', WatchdogUSec='1min', WatchdogSignal='9', Restart='no',
              BindsTo=life.CORE_UNIT, After='sysinit.target ' + life.CORE_UNIT)


class LifetimeWitness(unittest.TestCase):
    def verify(self, **overrides):
        with patch.object(life.subprocess, 'run') as command:
            command.return_value.returncode = 0
            command.return_value.stdout = '\n'.join(f'{k}={v}' for k, v in (FIELDS | overrides).items())
            life.verify_lifetime_owner(UNIT, INV, pid=123, cgroup=GROUP)
            self.assertEqual(command.call_args.args[0][-2:], ['--', UNIT])
            self.assertEqual(command.call_args.kwargs['timeout'], 3)

    def test_exact_instance_with_watchdog_passes(self):
        self.verify()

    def test_wrong_invocation_dead_or_unprotected_service_is_refused(self):
        for label, fields in [
                ('reused id', {'InvocationID': '2' * 32}), ('stalled', {'ActiveState': 'deactivating'}),
                ('foreign', {'ControlGroup': '/elsewhere/' + UNIT}), ('different peer', {'MainPID': '124'}),
                ('unbounded fallback', {'WatchdogUSec': '0'}), ('partial process kill', {'KillMode': 'process'}),
                ('not main', {'NotifyAccess': 'all'}), ('restart', {'Restart': 'on-failure'}), ('not bound', {'BindsTo': ''}),
                ('not ordered', {'After': 'sysinit.target'}),
                ('not escalated', {'SendSIGKILL': 'no'}), ('not core-free', {'WatchdogSignal': 'ABRT'}),
        ]:
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.verify(**fields)

    def test_unavailable_or_unsafe_syntax_is_refused_before_systemctl(self):
        for unit, inv in [('../' + UNIT, INV), ('-u x.service', INV), (UNIT, '0' * 32), (UNIT, None)]:
            with patch.object(life.subprocess, 'run') as command, self.assertRaises(ValueError):
                life.verify_lifetime_owner(unit, inv)
            command.assert_not_called()

    def test_inactive_dependencies_can_reorder_but_cannot_change(self):
        inactive = {**FIELDS, 'ActiveState': 'inactive', 'MainPID': '0',
                    'InvocationID': '', 'ControlGroup': '',
                    'BindsTo': 'a.service devstackd.service',
                    'After': r'sysinit.target "system-devstack\\x2dnative.slice" devstackd.service'}
        reordered = {**inactive, 'BindsTo': 'devstackd.service a.service',
                     'After': r'devstackd.service sysinit.target "system-devstack\\x2dnative.slice"'}
        with tempfile.TemporaryDirectory() as root, patch.object(life, 'CGROUP_ROOT', Path(root)):
            for change in ({}, {'After': 'devstackd.service'}, {'BindsTo': 'b.service devstackd.service'},
                           {'InvocationID': INV}, {'MainPID': '123'}, {'ActiveState': 'failed'}):
                with self.subTest(change=change), patch.object(life, '_show_owner', side_effect=[
                        (0, inactive.copy()), (0, reordered | change)]) as show:
                    self.assertEqual(life.lifetime_owner_stopped(UNIT, INV), not change)
                    self.assertEqual(show.call_count, 2)

    def test_stopped_lifetime_requires_both_manager_and_kernel(self):
        inactive = {**FIELDS, 'ActiveState': 'failed', 'MainPID': '0'}
        with tempfile.TemporaryDirectory() as root:
            with patch.object(life, 'CGROUP_ROOT', Path(root)):
                events = Path(root) / GROUP.lstrip('/') / 'cgroup.events'
                with patch.object(life, '_show_owner', return_value=(0, inactive)):
                    self.assertTrue(life.lifetime_owner_stopped(UNIT, INV))
                    events.parent.mkdir(parents=True)
                    self.assertFalse(life.lifetime_owner_stopped(UNIT, INV))
                    events.write_text('populated 1\nfrozen 0\n')
                    self.assertFalse(life.lifetime_owner_stopped(UNIT, INV))
                    events.write_text('populated 0\nfrozen 0\n')
                    self.assertTrue(life.lifetime_owner_stopped(UNIT, INV))
                reused = inactive | {'InvocationID': '2' * 32}
                with patch.object(life, '_show_owner', return_value=(0, reused)):
                    self.assertFalse(life.lifetime_owner_stopped(UNIT, INV))
                with patch.object(life, '_show_owner', side_effect=[(0, inactive), (0, FIELDS)]):
                    self.assertFalse(life.lifetime_owner_stopped(UNIT, INV))
                with patch.object(life, '_show_owner', side_effect=OSError):
                    self.assertFalse(life.lifetime_owner_stopped(UNIT, INV))
                collected = inactive | {'LoadState': 'not-found', 'ActiveState': 'inactive',
                                        'InvocationID': '0' * 32, 'ControlGroup': ''}
                with patch.object(life, '_show_owner', return_value=(1, collected)):
                    self.assertTrue(life.lifetime_owner_stopped(UNIT, INV))

    def test_requires_enrollment_from_own_real_context(self):
        env = {'INVOCATION_ID': INV, 'WATCHDOG_USEC': '60000000', 'NOTIFY_SOCKET': '@fixture',
               'WATCHDOG_PID': str(os.getpid())}
        with patch.dict(os.environ, env, clear=True), patch.object(Path, 'read_text', return_value='0::' + GROUP + '\n'), \
             patch.object(life, 'verify_lifetime_owner') as verify, \
             patch.object(life, 'require_controller_watchdog') as core:
            self.assertEqual(life.require_lifetime_owner(), (UNIT, INV))
            verify.assert_called_once_with(UNIT, INV, pid=os.getpid(), cgroup=GROUP)
            core.assert_called_once_with()
        with patch.dict(os.environ, {'WATCHDOG_USEC': '10000'}, clear=True), self.assertRaises(ValueError):
            life.Watchdog.from_environment(required=True)

    def test_core_witness_requires_the_effective_main_loop_watchdog(self):
        core = {**FIELDS, 'Id': life.CORE_UNIT, 'ControlGroup': '/system.slice/' + life.CORE_UNIT,
                'WatchdogUSec': '3min', 'Restart': 'on-failure'}
        with patch.object(life, '_show_owner', return_value=(0, core)) as show:
            life.require_controller_watchdog()
            show.assert_called_once_with(life.CORE_UNIT)
        for fields in ({'WatchdogUSec': '0'}, {'NotifyAccess': 'all'}, {'MainPID': '0'},
                       {'ActiveState': 'deactivating'}, {'WatchdogSignal': 'SIGTERM'}):
            with patch.object(life, '_show_owner', return_value=(0, core | fields)), self.assertRaises(ValueError):
                life.require_controller_watchdog()

    def test_only_healthy_main_loop_ticks_send_datagram(self):
        daemon = life.Watchdog('/run/fixture')
        with patch.object(life.socket, 'socket') as sock, patch.object(life.time, 'monotonic', side_effect=[100, 103, 116]):
            channel = sock.return_value.__enter__.return_value
            self.assertTrue(daemon.heartbeat())
            self.assertFalse(daemon.heartbeat(can_kick=False))
            self.assertFalse(daemon.heartbeat())
            self.assertTrue(daemon.heartbeat())
            self.assertEqual(channel.sendto.call_count, 2)
            channel.sendto.assert_called_with(b'WATCHDOG=1', '/run/fixture')


if __name__ == '__main__':
    unittest.main()
