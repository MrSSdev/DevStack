import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    'runtime_systemd_smoke', Path(__file__).with_name('project-runtime-systemd-smoke.py')
)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

UNIT = 'devstack-runtime-probe-fixture'
SOCKET = '/fixture/php.sock'


class StandaloneFPMStopDeadlineTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.clock = self.enterContext(patch.object(smoke, 'time', Mock()))
        self.clock.monotonic.side_effect = lambda: self.now
        self.command = self.enterContext(patch.object(smoke.subprocess, 'run'))
        socket = self.enterContext(patch.object(smoke.socket, 'socket'))
        self.client = socket.return_value.__enter__.return_value

    def cgroup_reader(self, slice_directory):
        unit_directory = slice_directory.return_value.__truediv__.return_value
        return unit_directory.__truediv__.return_value.read_text

    def test_commands_and_socket_share_remaining_budget(self):
        def run_command(args, **_):
            self.now = 2 if args[1] == 'stop' else 4.5
            return SimpleNamespace(stdout='ActiveState=inactive\n', returncode=0)

        self.command.side_effect = run_command
        self.client.connect.side_effect = ConnectionRefusedError
        with patch.object(smoke, 'Path') as slice_directory:
            self.cgroup_reader(slice_directory).side_effect = ['populated 1', 'populated 0']
            smoke.stop_standalone_fpm(UNIT, SOCKET)
        self.assertEqual([call.kwargs['timeout'] for call in self.command.call_args_list], [5, 3])
        self.client.settimeout.assert_called_once_with(0.5)

    def test_expired_stop_prevents_state_query(self):
        def run_command(*_, **__):
            self.now = 5
            return SimpleNamespace(stdout='', returncode=0)

        self.command.side_effect = run_command
        with self.assertRaisesRegex(AssertionError, 'deadline expired.*confirming unit state'):
            smoke.stop(UNIT, deadline=5)
        self.command.assert_called_once()

    def test_unit_collection_at_deadline_is_rejected(self):
        def run_command(args, **_):
            self.now = 1 if args[1] == 'stop' else 5
            return SimpleNamespace(stdout='LoadState=not-found\n', returncode=0)

        self.command.side_effect = run_command
        with self.assertRaisesRegex(AssertionError, 'deadline expired.*confirming unit state'):
            smoke.stop(UNIT, deadline=5)
        self.assertEqual(self.command.call_count, 2)

    def test_cgroup_terminal_results_at_deadline_are_rejected(self):
        for terminal in ('populated 0', FileNotFoundError):
            with self.subTest(terminal=terminal), patch.object(smoke, 'Path') as slice_directory:
                self.now = 0

                def read_cgroup():
                    if self.now == 0:
                        self.now = 1
                        return 'populated 1'
                    self.now = 5
                    if terminal is FileNotFoundError:
                        raise FileNotFoundError
                    return terminal

                self.command.return_value = SimpleNamespace(stdout='ActiveState=inactive\n', returncode=0)
                self.cgroup_reader(slice_directory).side_effect = read_cgroup
                with self.assertRaisesRegex(AssertionError, 'deadline expired.*waiting for cgroup drain'):
                    smoke.stop_standalone_fpm(UNIT, SOCKET)
                self.client.connect.assert_not_called()

    def test_socket_terminal_errors_at_deadline_are_rejected(self):
        for terminal in (ConnectionRefusedError, FileNotFoundError):
            with self.subTest(terminal=terminal):
                self.now = 4.75

                def connect(_):
                    self.now = 5
                    raise terminal

                self.client.reset_mock()
                self.client.connect.side_effect = connect
                with self.assertRaisesRegex(AssertionError, 'deadline expired.*confirming socket closure'):
                    smoke.assert_socket_closed(SOCKET, deadline=5)
                self.client.settimeout.assert_called_once_with(0.25)

    def test_socket_retry_cannot_connect_after_deadline(self):
        self.now = 4.96875

        def sleep(delay):
            self.now += delay

        self.clock.sleep.side_effect = sleep
        with self.assertRaisesRegex(AssertionError, 'deadline expired.*confirming socket closure'):
            smoke.assert_socket_closed(SOCKET, deadline=5)
        self.clock.sleep.assert_called_once_with(0.03125)
        self.client.connect.assert_called_once_with(SOCKET)

    def test_other_fixture_stops_keep_existing_timeouts(self):
        self.command.return_value = SimpleNamespace(stdout='ActiveState=inactive\n', returncode=0)
        smoke.stop(UNIT)
        self.assertEqual([call.kwargs['timeout'] for call in self.command.call_args_list], [30, 10])
        self.clock.monotonic.assert_not_called()
