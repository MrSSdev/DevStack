import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'devstack_baseline', Path(__file__).resolve().parents[1] / 'scripts/devstack-baseline.py')
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
protected_path = baseline.protected


class BaselineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backup = Path(directory.name)
        self.tree = self.backup / 'installed'
        assets = self.tree / 'public/assets'
        assets.mkdir(parents=True)
        self.asset = assets / 'index-build.js'
        self.asset.write_text('fixture bundle')
        (self.tree / 'public/index.html').write_text('<div id="root"></div>')
        tracked = []
        for i in range(43):
            name = f'installed-file-{i}'
            content = name.encode()
            (self.tree / name).write_bytes(content)
            tracked.append((name, hashlib.sha256(content).digest()))
        self.enterContext(patch.object(baseline, 'BASELINE', baseline.fingerprint(tracked)))

        # Filesystem shape and bytes are real. Ownership enforcement is
        # checked separately without requiring root in the unit test.
        def protected(path, *, directory, mode=None):
            if path.is_symlink() or path.is_dir() != directory:
                raise ValueError('Unsafe baseline path')
            actual = path.lstat()
            if not directory and actual.st_nlink != 1:
                raise ValueError('Unsafe baseline path')
            return actual

        self.enterContext(patch.object(baseline, 'protected', side_effect=protected))
        (self.backup / baseline.SEAL).write_text(baseline.baseline_digest(self.tree) + '\n')

    def test_exact_snapshot_and_modified_generated_assets(self):
        baseline.verify_backup(self.backup, self.tree)
        self.asset.write_text('replacement')
        with self.assertRaisesRegex(ValueError, 'differs from its protected seal'):
            baseline.verify_backup(self.backup, self.tree)

    def test_modified_tracked_code_and_extra_controller(self):
        (self.tree / 'installed-file-1').write_text('different version')
        with self.assertRaisesRegex(ValueError, 'supported #57 baseline'):
            baseline.verify_backup(self.backup, self.tree)
        (self.tree / 'installed-file-1').write_text('installed-file-1')
        (self.tree / 'session-controller.py').write_text('mixed tree')
        with self.assertRaises(ValueError):
            baseline.verify_backup(self.backup, self.tree)

    def test_aliased_tree_entry_and_malformed_seal(self):
        alias = self.asset.with_name('alias.js')
        for setup in (lambda: os.link(self.asset, alias), lambda: alias.symlink_to(self.asset)):
            setup()
            with self.assertRaises(ValueError):
                baseline.verify_backup(self.backup, self.tree)
            alias.unlink()
        (self.backup / baseline.SEAL).write_text('z' * 64 + '\n')
        with self.assertRaises(ValueError):
            baseline.verify_backup(self.backup, self.tree)

    def test_owner_write_permissions_and_link_count(self):
        original = dict(st_uid=0, st_gid=0, st_mode=0o100644, st_nlink=1)
        for changes in ({'st_uid': 1000}, {'st_gid': 1000}, {'st_mode': 0o100664}, {'st_nlink': 2}):
            with self.subTest(changes=changes), patch.object(Path, 'lstat', return_value=SimpleNamespace(
                    **(original | changes))):
                with self.assertRaises(ValueError):
                    protected_path(self.asset, directory=False, mode=0o644)


if __name__ == '__main__':
    unittest.main()
