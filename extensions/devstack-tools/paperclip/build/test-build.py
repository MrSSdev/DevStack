"""Tiny offline staging exercise. Never import or execute the staged runtime."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('verifier', Path(__file__).with_name('verify-paperclip.py'))
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


def put(path, data='test', mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    path.chmod(mode)


@unittest.skipIf(os.geteuid() == 0, 'use an unprivileged user')
class StageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.umask(0o022)
        self.addCleanup(os.umask, previous)
        self.stage = Path(tmp.name).resolve()
        self.sdk = self.stage / 'opt' / v.SDK
        self.host = self.stage / 'opt/devstack/paperclip-native'
        self.node = self.stage / 'opt' / v.NODE / 'bin/node'
        put(self.node, mode=0o755)
        put(self.stage / 'opt/devstack-pc01-codex/codex', mode=0o555)
        for name in v.PINS:
            put(self.sdk / name, mode=0o755)
        for name in v.NATIVE:
            put(self.sdk / 'native-package' / name, mode=0o755)
            put(self.host / name, mode=0o755)
            if name not in {'paperclip-runnerd', 'recover-owner'}:
                put(self.sdk / v.PROVIDER / name)
        for name in [v.RUNNER, 'server/dist/vendor/paperclip-runner/bin/paperclip-runnerd',
                     'packages/db/src/migrations/meta/_journal.json', 'skills/paperclip/SKILL.md',
                     'server/dist-runtime/server.mjs', 'server/ui-dist/assets/app.js', 'server/ui-dist/assets/app.css',
                     v.PG + '/share/postgresql/postgres.bki', v.PG + '/lib/libpq.so.5.18']:
            put(self.sdk / name, mode=0o755)
        put(self.sdk / 'server/dist/build-info.json', json.dumps({'commit': v.UPSTREAM}))
        put(self.sdk / 'server/ui-dist/index.html', '<script src="/assets/app.js"><link href="/assets/app.css">')
        put(self.sdk / v.PG / 'pg-symlinks.json', json.dumps([
            {'source': 'native/lib/libpq.so.5.18', 'target': 'native/lib/libpq.so.5'}]))
        self.library = self.sdk / v.PG / 'lib/libpq.so.5'
        self.library.symlink_to('libpq.so.5.18')
        loader = self.sdk / 'server/node_modules/tsx'
        loader.parent.mkdir()
        loader.symlink_to('../../' + v.TSX)
        # Substitute content digests for this process's synthetic files only.
        v.NODE_SHA = v.CODEX_SHA = v.digest(self.node)
        v.PINS = {key: v.digest(self.sdk / key) for key in v.PINS}
        with contextlib.redirect_stdout(io.StringIO()):
            v.main(self.stage, True)

    def verify(self):
        with contextlib.redirect_stdout(io.StringIO()):
            v.main(self.stage, False)

    def test_roundtrip(self):
        self.verify()
        report = json.loads((self.stage / v.RECEIPT).read_bytes())
        self.assertEqual(report['links'], 2)
        self.assertEqual(report['tree'], v.TREE)
        self.assertEqual(report['entrypoint_sha256'], v.PINS['server/dist-runtime/index.mjs'])

    def test_missing_postgres_link(self):
        self.library.unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_native_copy(self):
        put(self.host / 'paperclip-runnerd', 'different', 0o755)
        with self.assertRaises(ValueError):
            self.verify()

    def test_replaced_ui(self):
        put(self.sdk / 'server/ui-dist/assets/app.js', 'updated')
        with self.assertRaises(ValueError):
            self.verify()

    def test_extra_file(self):
        put(self.sdk / 'other')
        with self.assertRaises(ValueError):
            self.verify()

    def test_changed_modes(self):
        self.node.chmod(0o644)
        with self.assertRaises(ValueError):
            self.verify()

    def test_inaccessible_server(self):
        (self.sdk / 'server').chmod(0o700)
        with self.assertRaises(ValueError):
            self.verify()

    def test_invalid_link(self):
        (self.sdk / 'outside').symlink_to('../' + v.NODE)
        with self.assertRaises(ValueError):
            self.verify()

    def test_stale_manifest(self):
        put(self.sdk / v.INVENTORIES[0], 'old checksum')
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == '__main__':
    unittest.main()
