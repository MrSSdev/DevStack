from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import windows_widgets_version as widgets


class WindowsWidgetsVersionTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_probe_uses_only_fixed_command_under_developer_credentials(self):
        unit = None
        description = None

        def call(args, **kwargs):
            nonlocal unit, description
            if args[0].endswith('systemctl'):
                return
            unit = next(arg.removeprefix('--unit=') for arg in args if arg.startswith('--unit='))
            description = next(arg.removeprefix('--description=') for arg in args if arg.startswith('--description='))
            self.assertIn('--uid=1234', args)
            self.assertIn('--gid=2345', args)
            self.assertIn('-NoProfile', args)
            self.assertIn('--collect', args)
            self.assertIn('--property=PartOf=devstackd.service', args)
            self.assertEqual(args[-2], '-EncodedCommand')
            self.assertEqual(kwargs['timeout'], 15)
            prefix = '--property=StandardOutput=file:'
            output = next(arg[len(prefix):] for arg in args if arg.startswith(prefix))
            Path(output).write_bytes(b'installed 4.12.3.8\r\n')

        def show(args, **kwargs):
            self.assertEqual(args[-1], unit)
            state = {'Id': unit, 'LoadState': 'loaded', 'Transient': 'yes', 'Description': description,
                     'ActiveState': 'active', 'SubState': 'exited', 'Result': 'success',
                     'ExecMainCode': '1', 'ExecMainStatus': '0'}
            return '\n'.join(f'{key}={state[key]}' for key in (
                arg.removeprefix('--property=') for arg in args if arg.startswith('--property=')))

        with (patch.object(Path, 'is_file', return_value=True),
              patch.object(subprocess, 'run', side_effect=call) as run,
              patch.object(subprocess, 'check_output', side_effect=show)):
            self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'installed', 'version': '4.12.3.8'})
        self.assertRegex(unit, r'^devstack-windows-widgets-version-[a-f0-9]{32}\.service$')
        self.assertEqual([call.args[0][2:] for call in run.call_args_list[1:]], [['stop', '--', unit]])
        self.assertEqual(list(self.runtime.iterdir()), [])

    def test_absence_is_distinct_from_unavailable_or_invalid_result(self):
        self.assertEqual(widgets.parse_result(b'absent\r\n'), {'status': 'absent'})
        for value in (b'', b'unavailable', b'installed 1.2.3', b'installed 0.3.8.65536',
                      b'installed 0.5.3.0\nabsent', b'installed 0.01.3.0'):
            with self.subTest(value=value):
                self.assertEqual(widgets.parse_result(value), {'status': 'unavailable'})

    def test_start_errors_only_stop_a_unit_owned_by_this_probe(self):
        for error in (subprocess.TimeoutExpired('fixture', 15), subprocess.CalledProcessError(1, 'fixture')):
            for owned in (True, False):
                with (self.subTest(error=type(error).__name__, owned=owned),
                      patch.object(Path, 'is_file', return_value=True),
                      patch.object(subprocess, 'run') as run,
                      patch.object(subprocess, 'check_output') as show):
                    run.side_effect = [error, None]

                    def state(args, **kwargs):
                        unit = args[-1]
                        command = run.call_args_list[0].args[0]
                        self.assertIn('--unit=' + unit, command)
                        description = next(arg.removeprefix('--description=') for arg in command
                                           if arg.startswith('--description='))
                        if not owned:
                            description = 'Foreign transient unit'
                        return f'Id={unit}\nLoadState=loaded\nTransient=yes\nDescription={description}\n'

                    show.side_effect = state
                    self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'unavailable'})
                    cleanup = [call.args[0][2:] for call in run.call_args_list[1:]]
                    self.assertEqual(cleanup, [['stop', '--', show.call_args.args[0][-1]]] if owned else [])
                    self.assertEqual(list(self.runtime.iterdir()), [])

    def test_no_developer_or_no_windows_skips_systemd(self):
        with patch.object(Path, 'is_file', return_value=True):
            with patch.object(subprocess, 'run') as run:
                self.assertEqual(widgets.probe(self.runtime, 0, 0), {'status': 'unavailable'})
                run.assert_not_called()
        with patch.object(Path, 'is_file', return_value=False), patch.object(subprocess, 'run') as run:
            self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'unavailable'})
            run.assert_not_called()
