"""Existing-installation migration, using the same API fixture as first setup."""
import hashlib
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from test_tools_setup import Board, PLUGIN
import upgrade_provider as upgrade


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ('STAGE', 'BACKUP', 'PACKAGE'):
            self.enterContext(patch.object(upgrade, name, root / name))
        self.enterContext(patch.object(upgrade, 'protected'))
        self.enterContext(patch.object(upgrade, 'sync'))
        self.wait = self.enterContext(patch.object(upgrade.time, 'sleep'))
        self.pp = SimpleNamespace(pc=SimpleNamespace(uuid=lambda value: value),
            admin=SimpleNamespace(idle_channel_observed=lambda: 2), sessions=SimpleNamespace(private_directory=lambda p: None))
        self.payload = {}
        for folder, label in [(upgrade.STAGE, 'NEW'), (upgrade.PACKAGE / 'dist', 'OLD')]:
            folder.mkdir(parents=True)
            data = {n: (n + label).encode() for n in upgrade.OLD}
            for name, content in data.items():
                (folder / name).write_bytes(content)
            self.payload[label] = data
            self.enterContext(patch.object(upgrade, label, {n: hashlib.sha256(d).hexdigest() for n, d in data.items()}))
        self.board = Board()
        self.board.plugin = True
        self.row, = self.board.request('plugins')
        self.driver = self.row['manifestJson']['environmentDrivers'][0]
        self.driver.pop('freshWorkspaceVersion')
        self.row['packagePath'] = str(upgrade.PACKAGE)
        self.writes = []
        original = self.board.request

        def request(path, body=None):
            if path == 'plugins':
                return [self.row]
            if body is None:
                return original(path)
            expected = '/enable' if self.row['status'] == 'error' else '/upgrade'
            self.assertEqual((path, body), ('plugins/' + PLUGIN + expected, {}))
            self.row.update(status='ready', lastError=None)
            self.writes.append(path)
            if 'freshWorkspaceVersion' in self.driver:
                self.driver.pop('freshWorkspaceVersion')
            else:
                self.driver.update(freshWorkspaceVersion=1)
            raise TimeoutError()

        self.board.request = request
        read = upgrade.read
        self.enterContext(patch.object(upgrade, 'read', side_effect=lambda p, pins:
            None if p.name in ('package.json', 'index.js') else read(p, pins)))

    def test_roundtrip_timeout_readback_without_replay(self):
        self.assertIsNone(upgrade.install(self.board, self.pp, 'check'))
        self.assertEqual(upgrade.install(self.board, self.pp, 'install'), 1)
        self.wait.assert_called_once_with(31)
        self.assertEqual(upgrade.files(upgrade.BACKUP, upgrade.OLD), self.payload['OLD'])
        self.assertEqual(upgrade.files(upgrade.PACKAGE / 'dist', upgrade.NEW), self.payload['NEW'])
        self.assertIsNone(upgrade.install(self.board, self.pp, 'restore'))
        self.assertEqual(upgrade.files(upgrade.PACKAGE / 'dist', upgrade.OLD), self.payload['OLD'])
        self.assertEqual(len(self.writes), 2)

    def test_failed_activation_allows_only_restore_and_enable(self):
        upgrade.install(self.board, self.pp, 'install')
        self.row.update(status='error', lastError='activation failure')
        with self.assertRaises(ValueError):
            upgrade.install(self.board, self.pp, 'install')
        self.assertIsNone(upgrade.install(self.board, self.pp, 'restore'))
        self.assertEqual(self.writes, ['plugins/' + PLUGIN + suffix for suffix in ('/upgrade', '/enable')])
        self.assertEqual(upgrade.files(upgrade.PACKAGE / 'dist', upgrade.OLD), self.payload['OLD'])

    def test_unverified_bytes_or_another_source_prevent_mutation(self):
        (upgrade.STAGE / 'worker.js').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            upgrade.install(self.board, self.pp, 'install')
        self.row['packagePath'] = '/tmp/other'
        with self.assertRaises(ValueError):
            upgrade.install(self.board, self.pp, 'check')
        self.assertFalse(upgrade.BACKUP.exists())
        self.assertFalse(self.writes)
