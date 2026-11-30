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
        def call(args, **kwargs):
            if args[0].endswith('systemctl'):
                return
            self.assertIn('--uid=1234', args)
            self.assertIn('--gid=2345', args)
            self.assertIn('-NoProfile', args)
            self.assertEqual(args[-2], '-EncodedCommand')
            self.assertEqual(kwargs['timeout'], 15)
            prefix = '--property=StandardOutput=file:'
            output = next(arg[len(prefix):] for arg in args if arg.startswith(prefix))
            Path(output).write_bytes(b'installed 4.12.3.8\r\n')

        state = 'ActiveState=active\nSubState=exited\nResult=success\nExecMainCode=1\nExecMainStatus=0\n'
        with (patch.object(Path, 'is_file', return_value=True),
              patch.object(subprocess, 'run', side_effect=call),
              patch.object(subprocess, 'check_output', return_value=state)):
            self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'installed', 'version': '4.12.3.8'})
        self.assertEqual(list(self.runtime.iterdir()), [])

    def test_absence_is_distinct_from_unavailable_or_invalid_result(self):
        self.assertEqual(widgets.parse_result(b'absent\r\n'), {'status': 'absent'})
        for value in (b'', b'unavailable', b'installed 1.2.3', b'installed 0.3.8.65536',
                      b'installed 0.5.3.0\nabsent', b'installed 0.01.3.0'):
            with self.subTest(value=value):
                self.assertEqual(widgets.parse_result(value), {'status': 'unavailable'})

    def test_timeout_start_failure_and_no_windows(self):
        with patch.object(Path, 'is_file', return_value=True):
            for exc in (subprocess.TimeoutExpired('fixture', 15), subprocess.CalledProcessError(1, 'fixture')):
                with patch.object(subprocess, 'run', side_effect=exc):
                    self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'unavailable'})
            with patch.object(subprocess, 'run') as run:
                self.assertEqual(widgets.probe(self.runtime, 0, 0), {'status': 'unavailable'})
                run.assert_not_called()
        with patch.object(Path, 'is_file', return_value=False), patch.object(subprocess, 'run') as run:
            self.assertEqual(widgets.probe(self.runtime, 1234, 2345), {'status': 'unavailable'})
            run.assert_not_called()
