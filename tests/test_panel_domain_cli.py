"""Exercise both real panel-domain CLI branches under an isolated Python."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'daemon/devstackd.py'


class PanelDomainCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.daemon = self.root / 'opt/devstack/daemon'
        self.daemon.mkdir(parents=True)
        self.cwd = self.root / 'untrusted'
        self.cwd.mkdir()
        (self.cwd / 'panel_domains.py').write_text('raise RuntimeError("untrusted cwd or PYTHONPATH")\n')
        self.config = self.root / 'server.json'
        self.config.write_text('{"dev_user":"devfixture","projects_dir":"/home/devfixture/projects"}')
        installers = self.daemon.parent / 'framework-installers'
        installers.mkdir()
        shutil.copyfile(ROOT / 'framework-installers/common.py', installers / 'common.py')
        shutil.copyfile(ROOT / 'daemon/managed_services.py', self.daemon / 'managed_services.py')
        shutil.copyfile(ROOT / 'daemon/project_removal.py', self.daemon / 'project_removal.py')

        # Use the actual entry point, flags, probe/refresh dispatch and import
        # logic. Rebase only fixed filesystem paths/owner to fixture values;
        # mock service/registry dependencies to avoid using the host.
        source = SCRIPT.read_text()
        substitutions = (
            ("pathlib.Path('/opt/devstack/daemon')", f"pathlib.Path({str(self.daemon)!r})"),
            ("pathlib.Path('/etc/devstack/server.json')", f"pathlib.Path({str(self.config)!r})"),
            ("pathlib.Path('/var/lib/devstack/projects.json')", f"pathlib.Path({str(self.root / 'projects.json')!r})"),
            ('if os.geteuid() != 0:', f'if os.geteuid() != {os.geteuid()}:'),
            ('or info.st_uid != 0 or info.st_mode', f'or info.st_uid != {os.geteuid()} or info.st_mode'),
            ("WINDOWS_SCHTASKS = pathlib.Path('/mnt/c/Windows/System32/schtasks.exe')",
             f'WINDOWS_SCHTASKS = pathlib.Path({str(self.root / "no-windows-fixture")!r})'),
        )
        for before, after in substitutions:
            self.assertEqual(source.count(before), 1, before)
            source = source.replace(before, after)
        self.script = self.daemon / SCRIPT.name
        self.script.write_text(source)
        (self.daemon / 'project_executor_sessions.py').write_text(textwrap.dedent('''
            from contextlib import nullcontext
            def update_read_lock():
                return nullcontext()
        '''))
        (self.daemon / 'project_pilot.py').write_text(textwrap.dedent('''
            from contextlib import nullcontext
            busy = True
            def registry_lock(*, blocking):
                global busy
                assert blocking is False
                if busy:
                    busy = False
                    raise BlockingIOError
                return nullcontext()
        '''))
        (self.daemon / 'project_isolation_preflight.py').write_text(
            'protected_control = protected_parents = read_control_json = None\n')
        shutil.copyfile(ROOT / 'daemon/panel_domains.py', self.daemon / 'installed_panel.py')
        (self.daemon / 'panel_domains.py').write_text(textwrap.dedent('''
            from installed_panel import browser_commit_lock
            import sys
            INVENTORY_FILE = 'panel-domains.json'
            def publish(path, write, lock, *, core_attempts):
                assert sys.flags.isolated and sys.flags.dont_write_bytecode
                with lock():
                    write(path, {'core_attempts': core_attempts})
                return True, 'protected installed publish'
        '''))

    def invoke(self, mode, *flags, developer='devfixture'):
        return subprocess.run([sys.executable, *flags, str(self.script), mode], cwd=self.cwd,
                              env={**os.environ, 'PYTHONPATH': str(self.cwd), 'SUDO_USER': developer},
                              text=True, capture_output=True, timeout=5)

    def test_require_and_refresh_resolve_installed_siblings_under_isolated_python(self):
        for mode, attempts in (('--require-core-browser-domain', 4), ('--refresh-panel-domains', 1)):
            with self.subTest(mode=mode):
                result = self.invoke(mode, '-I', '-B')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'protected installed publish')
                self.assertEqual(json.loads((self.root / 'panel-domains.json').read_text()),
                                 {'core_attempts': attempts})

    def test_rejects_nonisolated_or_unprotected_install_before_import(self):
        result = self.invoke('--refresh-panel-domains', '-B')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('with python3 -I -B', result.stderr)
        self.daemon.parent.chmod(0o775)
        result = self.invoke('--require-core-browser-domain', '-I', '-B')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires a protected Core installation', result.stderr)
        self.assertFalse((self.root / 'panel-domains.json').exists())

    def test_keeps_configured_developer_check(self):
        result = self.invoke('--refresh-panel-domains', '-I', '-B', developer='other')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('configured developer via sudo', result.stderr)
        self.assertFalse((self.root / 'panel-domains.json').exists())


if __name__ == '__main__':
    unittest.main()
