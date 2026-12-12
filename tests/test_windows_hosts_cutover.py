"""Exercise the existing scheduler registration check without Windows mutations."""
import hashlib
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/check-windows-hosts-cutover.py'
GATE = runpy.run_path(str(SCRIPT))


def actual_release(style):
    # Equivalent to Get-DevStackHostsReleaseName in the real packager.
    def hash_script(name):
        text = (ROOT / 'windows' / name).read_text(encoding='utf-8')
        return hashlib.sha256(text.replace('\n', style).encode()).hexdigest().upper()

    scripts = hash_script('watch-hosts.ps1') + ':' + hash_script('hosts-lib.ps1')
    return hashlib.sha256(scripts.encode('ascii')).hexdigest()


def task_xml(style='\n'):
    watcher = rf'C:\DevStack\Hosts\release-{actual_release(style)}\watch-hosts.ps1'
    args = f'-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{watcher}" -Once'
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        '<Triggers/><Principals><Principal id="Author"><UserId>fixture</UserId>'
        '<LogonType>S4U</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>'
        '<Settings><Enabled>true</Enabled></Settings><Actions Context="Author"><Exec>'
        f'<Command>{GATE["WINDOWS_POWERSHELL"]}</Command>'
        f'<Arguments>{escape(args)}</Arguments></Exec></Actions></Task>'
    )


class WindowsHostsCutoverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.kernel = base / 'kernel-release'
        self.kernel.write_text('6.6.1-microsoft-standard-WSL2\n')
        self.installed = base / 'install-browser-local.sh'
        self.system32 = base / 'c/Windows/System32'
        self.hosts = self.system32 / 'drivers/etc/hosts'
        self.hosts.parent.mkdir(parents=True)
        self.hosts.write_text('# BEGIN DevStack managed domains\n127.0.0.1 devstack.test\n')
        self.result = subprocess.CompletedProcess(['fixture'], 0, stdout=task_xml().encode('utf-16'))
        self.runner = Mock(return_value=self.result)

    def cutover(self, opt_in=False):
        return GATE['first_cutover'](root=ROOT, kernel_release=self.kernel,
                                     installed_browser=self.installed, system32=self.system32,
                                     windows_opt_in=opt_in, run=self.runner)

    def test_reads_real_task_name_and_accepts_both_supported_bundle_byte_shapes(self):
        for style in ('\n', '\r\n'):
            self.result.stdout = task_xml(style).encode('utf-16')
            self.assertEqual(self.cutover(), 'ready')
        self.runner.assert_called_with(
            [str(self.system32 / 'schtasks.exe'), '/Query', '/TN', r'\DevStack Hosts Event Sync', '/XML'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False, timeout=8)
        self.result.stdout = task_xml().encode('utf-16-le')
        self.assertEqual(self.cutover(), 'ready')

    def test_legacy_and_other_actions_are_incompatible_even_if_schtasks_succeeds(self):
        good = task_xml()
        for xml in (
            good.replace(rf'C:\DevStack\Hosts\release-{actual_release(chr(10))}\watch-hosts.ps1',
                         r'C:\ProgramData\DevStack\watch-hosts.ps1'),
            good.replace(actual_release(chr(10)), 'f' * 64),
            good.replace('<Enabled>true</Enabled>', '<Enabled>false</Enabled>'),
            good.replace('</Settings>', '<AllowStartOnDemand>false</AllowStartOnDemand></Settings>'),
            good.replace('<Triggers/>', '<Triggers><LogonTrigger/></Triggers>'),
            good.replace('</Exec>', '</Exec><Exec/>'),
            good.replace('S4U', 'InteractiveToken'),
            good.replace('<UserId>fixture</UserId>', ''),
            good.replace('Context="Author"', 'Context="Other"'),
            good.replace('HighestAvailable', 'LeastPrivilege'),
            good.replace(GATE['WINDOWS_POWERSHELL'], r'C:\Other\powershell.exe'),
            good.replace(' -Once', ' -Once -Unrecognized'),
            '<Task>not valid',
        ):
            with self.subTest(xml=xml[:100]):
                self.result.stdout = xml.encode('utf-16')
                self.assertEqual(self.cutover(), 'incompatible')

    def test_missing_or_unreadable_task_never_passes_for_known_windows_integration(self):
        self.result.returncode = 1
        self.assertEqual(self.cutover(), 'unconfirmed')
        self.hosts.write_text('# ordinary file\n')
        self.assertEqual(self.cutover(opt_in=True), 'unconfirmed')
        (self.system32.parent.parent / 'DevStack/Hosts').mkdir(parents=True)
        self.assertEqual(self.cutover(), 'unconfirmed')

    def test_standalone_wsl_does_not_require_installing_a_windows_task(self):
        self.result.returncode = 1
        self.hosts.write_text('127.0.0.1 unrelated.test\n')
        self.assertEqual(self.cutover(), 'standalone')

    def test_linux_and_already_canonical_installations_do_not_query_windows(self):
        self.kernel.write_text('6.6.1-generic\n')
        self.assertEqual(self.cutover(), 'not-needed')
        self.kernel.write_text('6.6.1-microsoft-standard-WSL2\n')
        self.installed.touch()
        self.assertEqual(self.cutover(), 'not-needed')
        self.runner.assert_not_called()

    def test_cli_reports_failure_without_exposing_scheduler_or_local_details(self):
        main = GATE['main']
        with patch.dict(main.__globals__, {'first_cutover': Mock(
            side_effect=subprocess.TimeoutExpired('fixture-sensitive-arg', 8))}), \
                patch('sys.argv', [str(SCRIPT), 'enabled']), patch('sys.stderr') as err:
            self.assertEqual(main(), 1)
        output = ''.join(args[0] for args, _ in err.write.call_args_list)
        self.assertIn('No deployment attempted', output)
        self.assertNotIn('fixture-sensitive-arg', output)

    def test_update_gate_precedes_windows_and_core_writes(self):
        source = (ROOT / 'scripts/update.sh').read_text()
        gate = '/usr/bin/python3 -I -S -B scripts/check-windows-hosts-cutover.py "$hosts_opt_in"'
        self.assertEqual(source.count(gate), 1)
        for operation in ('bash scripts/build-frontend.sh', 'windows/install-local-notifications.ps1',
                          'sudo bash scripts/apply-update.sh'):
            self.assertLess(source.index(gate), source.index(operation))
        privileged = (ROOT / 'scripts/apply-update.sh').read_text()
        # Even a pre-cutover update.sh that pulled the new version calls this
        # exact file; check enforcement precedes lock/stage/service mutations.
        call = '"$src/scripts/check-windows-hosts-cutover.py" "$hosts_opt_in"'
        self.assertEqual(privileged.count(call), 1)
        self.assertLess(privileged.index(call), privileged.index('executor_lock='))
