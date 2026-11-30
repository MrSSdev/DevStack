import hashlib
import importlib.util
import os
from pathlib import Path
import py_compile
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
        names = [*(f'installed-file-{i}' for i in range(41)),
                 'daemon/project_pilot.py', 'framework-installers/common.py']
        for name in names:
            content = name.encode()
            if name.endswith('.py'):
                content = b'# unchanged baseline code\n'
            (self.tree / name).parent.mkdir(exist_ok=True)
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

    def cache(self):
        source = self.tree / 'daemon/project_pilot.py'
        return Path(py_compile.compile(str(source), doraise=True))

    def test_validate_legacy_and_capture_only_source_without_modifying_input(self):
        artifact = self.cache()
        original = artifact.read_bytes()
        self.assertEqual(baseline.legacy_snapshot(self.tree)[0], '57')
        target = self.backup / 'normalized'
        token = baseline.capture_update(self.tree, target)
        baseline.verify_update_source(self.tree, token)
        baseline.require_clean(target)
        self.assertEqual(artifact.read_bytes(), original)
        artifact.touch()
        with self.assertRaisesRegex(ValueError, 'after the protected backup'):
            baseline.verify_update_source(self.tree, token)

    def test_session_aware_predecessor_uses_a_distinct_cache_migration_digest(self):
        for i in range(5):
            (self.tree / f'session-release-{i}').write_text('#58 fixture')
        files, _ = baseline.protected_tree(self.tree)
        tracked = {name: digest for name, digest in files.items()
                   if not name.startswith('public/')}
        artifact = self.cache()
        with patch.object(baseline, 'SESSION_BASELINE', baseline.fingerprint(tracked.items())):
            snapshot = baseline.legacy_snapshot(self.tree)
            self.assertEqual(snapshot[0], '58')
            target = self.backup / 'normalized'
            baseline.capture_update(self.tree, target)
            baseline.require_clean(target)
            with self.assertRaisesRegex(ValueError, 'supported #57 baseline'):
                baseline.baseline_digest(target)
        self.assertTrue(artifact.exists())

    def test_unknown_cache_off_tree_and_unrecognized_module_are_refused(self):
        cache = self.cache()
        for path in (self.tree / 'unexpected.pyc', cache.parent / 'other.txt',
                     cache.with_name(cache.name.replace('project_pilot', 'unknown'))):
            with self.subTest(path=path):
                path.write_bytes(cache.read_bytes())
                with self.assertRaisesRegex(ValueError, 'Unrecognized Python cache'):
                    baseline.legacy_snapshot(self.tree)
                path.unlink()

    def test_legacy_cache_rejects_mixed_code_bad_mode_and_aliased_entries(self):
        cache = self.cache()
        source = self.tree / 'daemon/project_pilot.py'
        old_source = source.read_bytes()
        source.write_bytes(b'# modified source')
        with self.assertRaisesRegex(ValueError, 'differs from the recognized'):
            baseline.legacy_snapshot(self.tree)
        source.write_bytes(old_source)
        cache.chmod(0o664)
        with self.assertRaisesRegex(ValueError, 'cache file permissions'):
            baseline.legacy_snapshot(self.tree)
        cache.chmod(0o644)
        alias = cache.with_name(cache.name.replace('.pyc', '.opt-1.pyc'))
        for setup in (lambda: os.link(cache, alias), lambda: alias.symlink_to(cache)):
            setup()
            with self.assertRaisesRegex(ValueError, 'Unsafe baseline path'):
                baseline.legacy_snapshot(self.tree)
            alias.unlink()
        cache.unlink()
        cache.symlink_to(source)
        with self.assertRaisesRegex(ValueError, 'Unsafe baseline path'):
            baseline.legacy_snapshot(self.tree)

    def test_existing_seal_checks_the_entire_tree_including_empty_cache_directories(self):
        cache = self.cache()
        with self.assertRaises(ValueError):
            baseline.verify_backup(self.backup, self.tree)
        cache.unlink()
        # The previous verifier could seal a baseline with this empty
        # directory. Its existing seal remains byte-for-byte verifiable.
        (self.backup / baseline.SEAL).write_text(baseline.baseline_digest(self.tree) + '\n')
        baseline.verify_backup(self.backup, self.tree)
        cache.parent.rmdir()
        with self.assertRaisesRegex(ValueError, 'differs from its protected seal'):
            baseline.verify_backup(self.backup, self.tree)

    def test_unrecognized_bytes_or_python_tag_are_refused(self):
        cache = self.cache()
        content = cache.read_bytes()
        cache.write_bytes(b'unknown data exceeds the cache header')
        with self.assertRaisesRegex(ValueError, 'Unrecognized CPython cache format'):
            baseline.legacy_snapshot(self.tree)
        cache.write_bytes(content)
        cache.rename(cache.with_name(cache.name.replace(baseline.sys.implementation.cache_tag, 'cpython-11')))
        with self.assertRaisesRegex(ValueError, 'Unrecognized Python cache entry'):
            baseline.legacy_snapshot(self.tree)


if __name__ == '__main__':
    unittest.main()
