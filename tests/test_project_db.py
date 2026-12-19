"""Owner CLI boundaries. Real SQL coverage lives in mariadb-backup-smoke.py."""
import dataclasses
import gzip
import hashlib
from io import BytesIO
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import project_db as db


class ProjectBackupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.owner = SimpleNamespace(pw_name='tester', pw_dir=directory.name, pw_uid=os.getuid(), pw_gid=os.getgid())
        self.target = db.Target('example', 'a' * 32, 'devexample12345678',
                                db.Account('dsexample12345678', 'x' * 48), 'b' * 32)

    def test_require_exact_confirmation_and_checksum(self):
        prefix = ['restore', 'example', 'archive.sql.gz', '--confirm']
        for slug, sha in [('other', 'a' * 64), ('example', 'bad'), ('example', 'a' * 63)]:
            with self.assertRaises(db.Refused):
                db.parse(prefix + [slug, '--sha256', sha])
        for command in [['backup', '../example'], ['verify', 'archive.sql.gz', "bad`"]]:
            with self.assertRaises(db.Refused):
                db.parse(command)

    def test_archive_cannot_cross_registration_reservation_or_transport(self):
        for change in (dict(project='c' * 32), dict(reservation='d' * 32), dict(slug='elsewhere'),
                       dict(account=db.Account('dsexample12345678', 'y' * 48, '127.0.0.1'))):
            other = dataclasses.replace(self.target, **change)
            server = Mock()
            with self.assertRaisesRegex(db.Refused, 'registration'):
                db.restore(server, other, self.owner, BytesIO(self.target.header()), other.account)
            self.assertFalse(server.mock_calls)

    def test_corruption_unsafe_mode_and_replaced_checksum_are_refused(self):
        archive = self.root / 'example.sql.gz'
        checksum = Path(str(archive) + '.sha256')

        def create(payload):
            data = gzip.compress(payload)
            archive.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            checksum.write_text(digest)
            for path in archive, checksum:
                path.chmod(0o600)
            return digest

        trusted = create(b'original')
        with tempfile.TemporaryFile() as copy:
            db.checked_copy(archive, self.owner, copy, trusted=trusted)
            self.assertEqual(copy.read(), b'original')
            archive.write_bytes(b'changed')
            with self.assertRaisesRegex(db.Refused, 'mismatch'):
                db.checked_copy(archive, self.owner, copy)
            create(b'substituted')
            with self.assertRaisesRegex(db.Refused, 'checksum'):
                db.checked_copy(archive, self.owner, copy, trusted=trusted)
            checksum.chmod(0o644)
            with self.assertRaises(db.Refused):
                db.checked_copy(archive, self.owner, copy)

    def test_symlink_and_hardlink_rejected(self):
        (self.root / 'devstack-backups').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError), db.output_dir(self.owner):
            self.fail('unexpected output directory')
        file = self.root / 'plain'
        file.touch(mode=0o600)
        (self.root / 'linked').hardlink_to(file)
        with self.assertRaises(db.Refused), db.private_file(file, os.getuid()):
            self.fail('unexpected hardlink')

    def test_import_never_uses_root_account_or_password_argv(self):
        with tempfile.TemporaryFile() as socket, tempfile.TemporaryFile() as stream:
            server = db.Server()
            with patch.object(db.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=None)) as run:
                with self.assertRaises(db.Refused):
                    server.execute(source=stream)
                run.assert_not_called()
                server.execute(source=stream, schema=self.target.schema, account=self.target.account)
                command = run.call_args.args[0]
                self.assertIn('--sandbox', command)
                self.assertIn('--local-infile=0', command)
                self.assertNotIn('--user=root', command)
                self.assertNotIn(self.target.account.password, repr(run.call_args))

    def test_refuse_account_with_wide_grants(self):
        server = db.Server()
        with patch.object(server, 'execute', return_value='1'), self.assertRaises(db.Refused):
            server.validate(self.target.schema, self.target.account)

    def test_incomplete_pre_restore_snapshot_aborts_before_change(self):
        server = Mock()
        server.verify_data.return_value = ([], {})
        source = BytesIO(self.target.header())
        with patch.object(db, 'rehearse', return_value=([('TABLE', 'sample')], {})), patch.object(db, 'dump'):
            with self.assertRaisesRegex(db.Refused, 'Live data'):
                db.restore(server, self.target, self.owner, source, self.target.account)
        server.replace.assert_not_called()
