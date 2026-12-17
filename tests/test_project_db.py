"""Owner CLI boundaries. Real SQL coverage lives in mariadb-backup-smoke.py."""
import dataclasses
import gzip
import hashlib
from io import BytesIO
import os
from pathlib import Path
import sys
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
        self.target = db.Target('example', 'a' * 32, 'isoexample12345678',
                                db.Account('isuexample12345678', 'x' * 48), 'b' * 32)

    def test_require_exact_confirmation_and_checksum(self):
        prefix = ['restore', 'example', 'archive.sql.gz', '--confirm']
        for slug, sha in [('other', 'a' * 64), ('example', 'bad'), ('example', 'a' * 63)]:
            with self.assertRaises(db.Refused):
                db.parse(prefix + [slug, '--sha256', sha])
        for command in [['backup', '../example'], ['verify', 'archive.sql.gz', "bad`"]]:
            with self.assertRaises(db.Refused):
                db.parse(command)

    def test_owner_identity_and_pending_deletion_guard_both_transports(self):
        project = self.target
        core, control = Mock(), Mock()
        core.check_slug.return_value = project.slug
        core.STATE_FILE = self.root / 'projects.json'
        core._held_database_path.return_value = self.root / 'held-claim'
        core.db_identifiers.return_value = ('devexample12345678', 'dsexample12345678')
        spec = control.project_spec.return_value = {'developer': self.owner.pw_name, 'identity': 'registered'}
        record = {'project_id': project.project, 'database': True, 'db_name': 'devexample12345678',
                  'db_user': 'dsexample12345678'}
        registry = {project.slug: record}
        credential = {'password': project.account.password}
        control.read_control_json.side_effect = lambda path, **kwargs: (
            registry if path == core.STATE_FILE else {project.slug: credential})

        def current():
            return db.target(core, control, self.owner, project.slug)

        ordinary = current()
        self.assertEqual(ordinary.account.host, '127.0.0.1')
        record['db_user'] = 'another'
        with self.assertRaises(db.Refused):
            current()
        record['isolated_database_owner'] = project.reservation
        proof = {'name': project.schema, 'user': project.account.user, 'project_id': project.project,
                 'reservation_id': project.reservation}
        core._registered_isolated_database.return_value = proof
        with self.assertRaises(db.Refused):
            current()
        credential.update(proof)
        self.assertEqual(current(), project)
        self.assertNotIn(project.account.password, repr(project))
        self.assertNotIn(project.account.password.encode(), project.header())
        with patch.dict(record, {'deletion': {}}), self.assertRaises(db.Refused):
            current()
        with patch.dict(spec, {'developer': 'someoneelse'}), self.assertRaises(db.Refused):
            current()
        core._held_database_path.return_value.touch()
        with self.assertRaises(db.Refused):
            current()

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
            server = db.Server(socket.fileno(), Mock())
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

    def test_require_core_scope_and_positive_schema_privileges(self):
        project = self.target
        scope = Mock(side_effect=ValueError('Scope mismatch'))
        server = db.Server(17, scope)
        with patch.object(server, 'execute') as execute:
            with self.assertRaisesRegex(ValueError, 'Scope mismatch'):
                server.validate(project.schema, project.account)
            scope.assert_called_once_with(17, project.schema, project.account.user, project.account.host)
            execute.assert_not_called()
            scope.side_effect = None
            execute.side_effect = [f'{project.account.user}@localhost\t{project.schema}\t/data', '/data', '0']
            with self.assertRaisesRegex(db.Refused, 'privileges'):
                server.validate(project.schema, project.account)

    def test_no_paperclip_installation_needs_no_journal_or_permits(self):
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'daemon'), *sys.path]):
            import project_executor_sessions as sessions
        journal = sessions.Journal
        base = self.root / 'absent'
        with patch.object(sessions, 'Journal', side_effect=lambda **kw: journal(base, **kw)), \
                patch.object(sessions, 'boot_receipts', return_value=[]) as receipts, \
                patch.object(sessions, 'resource_units', return_value=set()):
            db.no_executions(sessions, self.target.project)
            self.assertFalse(base.exists())
            receipts.return_value = [base / 'orphan.permit']
            with self.assertRaises(sessions.SessionError):
                db.no_executions(sessions, self.target.project)

    def test_unsettled_execution_blocks_only_its_project(self):
        sessions = Mock()
        journal = sessions.Journal.return_value
        sessions.TERMINAL = {'finished', 'failed'}
        journal.records = {'session': {'state': 'authorized', 'request': {'project_id': self.target.project}}}
        db.no_executions(sessions, 'other')
        with self.assertRaisesRegex(db.Refused, 'withdraw'):
            db.no_executions(sessions, self.target.project)
        journal.records['session']['state'] = 'finished'
        with self.assertRaises(db.Refused):
            db.no_executions(sessions, self.target.project)
        sessions.paperclip_run.return_value = None
        db.no_executions(sessions, self.target.project)

    def test_incomplete_pre_restore_snapshot_aborts_before_change(self):
        server = Mock()
        server.verify_data.return_value = ([], {})
        source = BytesIO(self.target.header())
        with patch.object(db, 'rehearse', return_value=([('TABLE', 'sample')], {})), patch.object(db, 'dump'):
            with self.assertRaisesRegex(db.Refused, 'Live data'):
                db.restore(server, self.target, self.owner, source, self.target.account)
        server.replace.assert_not_called()


if __name__ == '__main__':
    unittest.main()
