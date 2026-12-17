"""No Windows execution. The only paths here are a temporary fake AI directory."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import llama_launchers as launch
import local_ai
import windows_widgets_version as windows


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(launch, 'ROOT', self.root))
        self.catalog = self.root / 'saved.json'
        self.enterContext(patch.object(launch, 'CATALOG', self.catalog))
        self.enterContext(patch.object(launch, 'read_control_json',
                                       side_effect=lambda path, **_: json.loads(path.read_bytes()) if path.exists() else {}))
        self.entry = self.root / 'launcher' / 'My model.cmd'
        self.config = self.root / 'configs' / 'Example.ps1'
        for item in (self.entry, self.config):
            item.parent.mkdir()
        self.entry.write_bytes(br'powershell.exe -File "%~dp0..\configs\Example.ps1" %*')
        self.config.write_text("$server = 'llama.cpp\\llama-server.exe'\n$modelId = 'example-4'\n")
        self.add = dict(action='add', revision=launch.candidates()[0]['revision'], name='Example 4', model='example-4')

    def test_detect_add_restart_and_forget_without_modifying_files(self):
        data = launch.inventory()
        item, = data['candidates']
        self.assertEqual(item['model'], 'example-4')
        self.assertEqual(item['script'], 'configs\\Example.ps1')
        self.assertNotIn('server.exe', json.dumps(item))
        key = launch.change(self.add)['id']
        self.assertTrue(launch.inventory()['launchers'][0]['valid'])
        self.assertEqual(launch.resolve(key)['name'], 'Example 4')
        self.assertEqual(self.catalog.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            launch.change(self.add)
        proof = json.loads(base64.b64decode(launch.start_operation(key).split("'")[1]))
        self.assertEqual(set(proof), {'entry', 'sha', 'script', 'scriptSha'})
        self.assertEqual(proof['entry'], self.entry.name)
        self.assertEqual(launch.change(dict(action='remove', id=key)), dict(state='removed'))
        self.assertFalse(launch.saved())
        self.assertEqual(item, launch.inventory()['candidates'][0])
        key2 = launch.change(self.add)['id']
        self.assertNotEqual(key, key2)
        with self.assertRaises(ValueError):
            launch.change(dict(action='remove', id=key))

    def test_changed_files_require_enrollment_again(self):
        key = launch.change(self.add)['id']
        for target in (self.entry, self.config):
            original = target.read_bytes()
            target.write_bytes(original + b' ')
            self.assertFalse(launch.inventory()['launchers'][0]['valid'])
            with self.assertRaises(ValueError):
                launch.start_operation(key)
            target.write_bytes(original)
        self.config.unlink()
        self.assertFalse(launch.candidates())
        launch.change(dict(action='remove', id=key))
        with self.assertRaises(ValueError):
            launch.change(self.add)

    def test_admin_only_and_no_caller_paths_or_commands(self):
        model = local_ai.LocalAI(lambda: {'dev_user': 'root', 'llama_cpp': {'host': '127.0.0.1', 'port': 9931}})
        with patch.object(local_ai, 'admin_enabled', return_value=False), self.assertRaises(ValueError):
            model.qwen(self.add)
        with (patch.object(local_ai, 'admin_enabled', return_value=True),
              patch.object(windows, 'windows_action') as run,
              patch.object(model, 'availability', return_value=dict(state='offline', models=[])),
              patch.object(windows, 'POWERSHELL') as ps):
            ps.is_file.return_value = True
            for change in (dict(path='a'), dict(name=''), dict(model='a&b'), dict(revision='a'*64)):
                with self.assertRaises(ValueError):
                    model.qwen(dict(self.add, **change))
            key = model.qwen(self.add)['id']
            for start in (dict(action='start'), dict(action='start', id=self.entry.name),
                          dict(action='start', id=key, command='a')):
                with self.assertRaises(ValueError):
                    model.qwen(start)
            run.assert_not_called()
            run.return_value = dict(status='started', identity=(12, 123))
            self.assertEqual(model.qwen(dict(action='start', id=key)), dict(state='started'))
            self.assertEqual(run.call_args.args[-2], launch.start_operation(key))
            with self.assertRaises(ValueError):
                model.qwen(dict(action='start', id=key))
            self.assertEqual(model.windows_server, (12, 123))

    def test_ambiguous_stop_only_observes_exit_and_never_repeats_kill(self):
        for result in ('exited', 'occupied'):
            model = local_ai.LocalAI(lambda: {'llama_cpp': {'host': '127.0.0.1', 'port': 9931}})
            model.windows_server = (12, 123)
            with (patch.object(local_ai, 'admin_enabled', return_value=True),
                  patch.object(windows, 'POWERSHELL') as ps,
                  patch.object(model, 'availability', return_value=dict(state='ready', models=[])),
                  patch.object(local_ai, 'slots', return_value={'busy': 0, 'total': 1}),
                  patch.object(model, 'windows_control', side_effect=[dict(status='unavailable'),
                                                                     dict(status=result)]) as run):
                ps.is_file.return_value = True
                if result == 'exited':
                    self.assertEqual(model.qwen(dict(action='stop')), dict(state='stopped'))
                else:
                    with self.assertRaises(ValueError):
                        model.qwen(dict(action='stop'))
                    self.assertEqual(model.windows_server, (12, 123))
                self.assertEqual([x.args[0] for x in run.call_args_list],
                                 ['Stop-DevStackQwen 12 123', 'Test-DevStackLlamaExit'])

    def test_discovery_only_reads_supported_local_files(self):
        self.assertNotEqual(launch.model_key('org-a/test'), launch.model_key('org-b/test'))
        self.assertNotEqual(launch.model_key('org/test.gguf'), launch.model_key('test.gguf'))
        self.assertEqual(launch.model_key(r'C:\AI\test.gguf'), launch.model_key('test.gguf'))
        self.assertEqual(launch.suggest(r'-m "C:\AI\main file.gguf" --mmproj "C:\AI\mm.gguf" -md "C:\AI\draft.gguf"'), 'main file.gguf')
        self.entry.write_text(r'pwsh.exe -File "%~dp0..\configs\Example.ps1"')
        self.assertFalse(launch.candidates())
        self.entry.write_text('echo llama-server.exe')
        self.assertFalse(launch.candidates())
        self.assertEqual(launch.suggest("$model = Join-Path $models 'Example-Q4.gguf'"), 'Example-Q4.gguf')
        self.entry.write_text(r'"C:\AI\llama.cpp\llama-server.exe" --alias my-model -np 1')
        self.assertEqual(launch.candidates()[0]['model'], 'my-model')
        self.entry.write_text(r'powershell.exe -File "%~dp0..\..\Else.ps1"')
        self.assertFalse(launch.candidates())
        self.entry.unlink()
        self.entry.symlink_to(self.config)
        self.assertFalse(launch.candidates())
        for path in ('../foo.cmd', 'x&start.cmd', 'a%windir%.cmd', 'other.ps1'):
            with self.assertRaises(ValueError):
                launch.inspect_entry(path)

    def test_closed_cmd_releases_loading_without_waiting_for_start_deadline(self):
        ai = local_ai.LocalAI(lambda: {'dev_user': 'root', 'llama_cpp': {'host': '127.0.0.1', 'port': 9931}})
        ai.peer = ai.transport()
        ai.started_at = time.monotonic()
        ai.windows_server = (101, 639329675665917343)
        ai.launcher_id = launch.change(self.add)['id']
        with (patch.object(local_ai, 'discover', side_effect=local_ai.TransportError('connect_timeout')),
              patch.object(windows, 'POWERSHELL') as ps, patch.object(windows, 'windows_action') as run):
            ps.is_file.return_value = True
            for value in (b'occupied', b'unexpected', b'exited'):
                run.return_value = local_ai.launcher_receipt(value)
                ai.probe(ai.peer, ai.windows_server)
                self.assertEqual(run.call_args.args[-2], 'Test-DevStackLlamaExit')
                state = ai.qwen({})
                self.assertEqual(state['state'], 'offline' if value == b'exited' else 'loading')
                self.assertEqual(state['can_start'], value == b'exited')
                self.assertFalse(state['can_stop'])
                if value == b'occupied':
                    ai.started_at -= 121
                    stalled = ai.qwen({})
                    self.assertEqual((stalled['state'], stalled['reason']), ('unknown', 'windows_busy'))
                    self.assertFalse(stalled['can_start'])
                    ai.started_at += 121
            self.assertIsNone(ai.windows_server)
            self.assertIsNone(ai.launcher_id)
            self.assertEqual(ai.started_at, 0)
            ai.probe(ai.peer, None)
            self.assertEqual(run.call_count, 3)

    def test_previous_probe_cannot_forget_a_new_windows_process(self):
        ai = local_ai.LocalAI(lambda: {'llama_cpp': {'host': '127.0.0.1', 'port': 9931}})
        ai.peer = ai.transport()
        ai.started_at = time.monotonic()
        ai.windows_server = (102, 639329675665917350)
        with (patch.object(local_ai, 'discover', return_value=dict(state='unknown', models=[])),
              patch.object(ai, 'windows_control', return_value=dict(status='exited'))):
            ai.probe(ai.peer, (101, 639329675665917343))
            self.assertEqual(ai.windows_server, (102, 639329675665917350))
            self.assertTrue(ai.started_at)
