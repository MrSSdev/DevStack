"""Domain data and a real inotify handoff, using only disposable paths."""
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
import tool_domains


class ToolDomainTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.projects = self.base / 'projects.json'
        self.aliases = self.base / 'tool-domains.json'
        self.enterContext(patch.object(tool_domains, 'PROJECTS', self.projects))
        self.enterContext(patch.object(tool_domains, 'ALIASES', self.aliases))
        # The real control reader requires root-owned fixtures. Substitute
        # only that boundary; exercise real files and real inotify below.
        self.enterContext(patch.object(tool_domains, 'read_control_json',
                                       side_effect=lambda path: json.loads(path.read_text())))

    def publish(self, path, body):
        staged = self.base / '.fixture-new'
        staged.write_text(json.dumps(body))
        staged.replace(path)

    def export(self, with_tools):
        code = '''
import json, runpy, sys
from pathlib import Path
root, base = map(Path, sys.argv[1:3])
with_tools = sys.argv[3] == 'yes'
sys.path.insert(0, str(root / 'daemon'))
import tool_domains
tool_domains.PROJECTS = base / 'projects.json'
tool_domains.ALIASES = base / 'tool-domains.json'
tool_domains.read_control_json = lambda path: json.loads(path.read_text())
sys.argv = [str(root / 'scripts/list-domains.py')] + (['--tool-domains'] if with_tools else [])
runpy.run_path(sys.argv[0], run_name='__main__')
'''
        return subprocess.run(
            [sys.executable, '-I', '-B', '-c', code, str(ROOT), str(self.base), with_tools],
            capture_output=True, text=True, timeout=5)

    def test_exact_single_test_label_and_no_address_or_command(self):
        for value in ('*.test', 'a.b.test', 'devstack.test', '-tool.test',
                      'tool-.test', '127.0.0.1 tool.test', 'tool.test\nother.test',
                      'tool.test;cmd', 'tool.test/', 'A.test', 'tool.example', 'tool.local', '*.local',
                      'devstack.local:443', '127.0.0.1 paperclip.local'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                tool_domains.register(value, self.publish)
        self.assertFalse(self.aliases.exists())

    def test_project_collision_reserves_domain_even_during_publication(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                state = {'site': {'domain': 'example.test', 'isolation_publish_pending': pending}}
                self.projects.write_text(json.dumps(state))
                self.assertFalse(tool_domains.register('example.test', self.publish))
                self.assertFalse(self.aliases.exists())
                self.assertEqual(json.loads(self.projects.read_text()), state)
        self.publish(self.aliases, {'domains': ['example.test', 'test-tool.test']})
        result = self.export('yes')
        result.check_returncode()
        self.assertEqual(result.stdout.splitlines(), ['devstack.test', 'TOOL test-tool.test'])

    def test_malformed_registry_is_not_rewritten(self):
        for data in ({'domains': ['example.test', 'example.test']},
                     {'domains': ['192.0.2.1 example.test']}, {'domains': [], 'ip': '192.0.2.1'}):
            with self.subTest(data=data):
                self.publish(self.aliases, data)
                with self.assertRaises(ValueError):
                    tool_domains.register('example.test', self.publish)
                self.assertEqual(json.loads(self.aliases.read_text()), data)

    def test_invalid_optional_registry_leaves_project_export_usable(self):
        self.publish(self.projects, {'site': {'domain': 'site.test'}})
        for data in (b'{', b'\xff', b'{"domains":["paperclip.local","*.local"]}'):
            with self.subTest(data=data):
                self.aliases.write_bytes(data)
                result = self.export('yes')
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout.splitlines(), ['devstack.test', 'site.test'])
                self.assertEqual(result.stderr, 'DevStack tool domains skipped: cannot verify tool-domains.json.\n')
                self.assertEqual(self.aliases.read_bytes(), data)

        self.projects.write_text('{')
        self.assertNotEqual(self.export('yes').returncode, 0)

    def test_registration_repeat_and_restart_drive_real_sync_events(self):
        self.projects.write_text('{"site":{"domain":"site.test"}}')
        original_projects = self.projects.read_bytes()

        def start_watcher():
            code = '''
import runpy, sys
from pathlib import Path
from unittest.mock import patch
watch = runpy.run_path(sys.argv[1])['watch']
with patch('os.geteuid', return_value=0):
    watch.__globals__['STATE_DIR'] = Path(sys.argv[2])
    watch()
'''
            return subprocess.Popen(
                [sys.executable, '-I', '-B', '-c', code, str(ROOT / 'scripts/watch-domains.py'), str(self.base)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def stop(watcher):
            if watcher.poll() is None:
                watcher.terminate()
            watcher.communicate(timeout=5)

        def expect_sync(watcher):
            self.assertTrue(select.select([watcher.stdout], [], [], 5)[0], 'no inotify sync event')
            self.assertEqual(watcher.stdout.readline(), b'SYNC\n')

        def export(with_tools):
            result = self.export(with_tools)
            result.check_returncode()
            self.assertEqual(result.stderr, '')
            return result.stdout.splitlines()

        watcher = start_watcher()
        self.addCleanup(stop, watcher)
        expect_sync(watcher)
        self.assertEqual(export('yes'), ['devstack.test', 'site.test'])
        for _ in range(2):
            self.assertTrue(tool_domains.register('example.test', self.publish))
            expect_sync(watcher)
            self.assertEqual(export('yes'), ['devstack.test', 'site.test', 'TOOL example.test'])
            self.assertEqual(export('no'), ['devstack.test', 'site.test'])
        for domain in ('devstack.local', 'paperclip.local'):
            self.assertTrue(tool_domains.register(domain, self.publish))
            expect_sync(watcher)
            self.assertIn('TOOL ' + domain, export('yes'))
        for domain in ('paperclip.local', 'devstack.local'):
            tool_domains.unregister(domain, self.publish)
            expect_sync(watcher)
            self.assertNotIn('TOOL ' + domain, export('yes'))
        self.assertEqual(self.projects.read_bytes(), original_projects)
        stop(watcher)
        restarted = start_watcher()
        self.addCleanup(stop, restarted)
        expect_sync(restarted)
        self.assertEqual(export('yes'), ['devstack.test', 'site.test', 'TOOL example.test'])


if __name__ == '__main__':
    unittest.main()
