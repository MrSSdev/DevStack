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

from daemon import devstackd as core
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
            server = db.Server(socket.fileno(), core, Mock())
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
        server = db.Server(17, core, Mock())
        self.enterContext(patch.object(core.removal, 'check_scope', scope))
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


class RehearsalTests(unittest.TestCase):
    """Run real receipt/erase phases against a simulated MariaDB connection."""

    def setUp(self):
        private = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(core, 'STATE_FILE', Path(private) / 'projects.json'))
        self.server = db.Server(17, core, lambda path, **kw: core.read_json(path))
        self.schema = self.account = self.tag = self.lost = None
        self.datadir = [1, 2, 3, 'created']
        self.offline = False
        self.events = []
        for name, response in dict(
            datadir_identity=lambda fd: self.datadir,
            schema_stamp=lambda fd, name: self.schema,
            account_stamp=lambda fd, user, host: self.account,
            check_scope=lambda *args: None,
            sql=lambda fd, sql: self.ddl(sql),
        ).items():
            self.enterContext(patch.object(core.removal, name, response))
        self.enterContext(patch.object(self.server, 'execute', self.ddl))
        self.enterContext(patch.object(self.server, 'validate'))

    def ddl(self, sql):
        receipt = core.read_json(self.server.receipt)
        name, user = 'devstackverify' + receipt['id'], 'vfy' + receipt['id']
        self.assertEqual(self.server.receipt.stat().st_mode & 0o777, 0o600)
        if self.offline:
            raise OSError('database unreachable')
        if sql.startswith('SELECT HEX(SCHEMA_COMMENT)'):
            return self.tag.encode().hex().upper()
        if sql.startswith('SELECT COUNT(*) FROM information_schema.PROCESSLIST'):
            return '0'
        if sql.startswith(('GRANT ', 'ALTER USER ', 'SELECT @@event_scheduler')):
            return 'OFF'
        operation = ' '.join(sql.split()[:2])
        self.events.append(operation)
        self.assertIn(name if operation.endswith('DATABASE') else user, sql)
        if operation == 'CREATE DATABASE':
            self.assertIn("COMMENT '" + receipt['tag'] + "'", sql)
            self.schema, self.tag = [1, 23, 4, 'own'], receipt['tag']
        elif operation == 'CREATE USER':
            self.assertEqual(receipt['sql']['schema'], self.schema)
            self.account = receipt['stamp']
        elif operation == 'DROP DATABASE':
            self.assertEqual(receipt['sql']['phase'], 'database')
            self.schema = None
        elif operation == 'DROP USER':
            self.assertEqual(receipt['sql']['phase'], 'accounts')
            self.account = None
        else:
            self.fail(operation)
        if self.lost == operation:
            self.lost = None
            raise OSError('connection lost after DDL commit')

    def test_lost_create_or_drop_reply_reconciles_exact_temporary_resources(self):
        ddl = ['CREATE DATABASE', 'CREATE USER', 'DROP DATABASE', 'DROP USER']
        for fault in ddl:
            with self.subTest(fault=fault):
                self.events.clear()
                self.lost = fault
                if fault.startswith('CREATE'):
                    with self.assertRaisesRegex(OSError, 'connection lost'), self.server.rehearsal():
                        self.fail('Unconfirmed CREATE must not proceed to import')
                else:
                    with self.server.rehearsal() as (_, account):
                        self.assertNotIn(account.password, self.server.receipt.read_text())
                self.assertEqual(self.events, ddl[::2] if fault == 'CREATE DATABASE' else ddl)
                self.assertIsNone(self.schema)
                self.assertIsNone(self.account)
                self.assertFalse(self.server.receipt.exists())

    def test_resume_requires_same_server_schema_account_and_no_second_import(self):
        with self.assertRaisesRegex(db.Refused, 'Temporary cleanup unconfirmed'), self.server.rehearsal():
            self.offline = True
        self.offline = False
        self.assertTrue(self.server.receipt.exists())
        for field in ('datadir', 'schema', 'account'):
            with self.subTest(field=field), patch.object(self, field, 'foreign'):
                with self.assertRaises(db.Refused), self.server.rehearsal():
                    self.fail('Replaced rehearsal resource must never be dropped')
                self.assertEqual(self.events, ['CREATE DATABASE', 'CREATE USER'])
        self.server.cleanup_rehearsal()
        self.assertEqual(self.events[-2:], ['DROP DATABASE', 'DROP USER'])
        self.assertFalse(self.server.receipt.exists())

    def test_unconfirmed_create_with_wrong_database_comment_is_preserved(self):
        self.lost = 'CREATE DATABASE'
        with patch.object(self.server, 'marked_schema', return_value=False):
            with self.assertRaisesRegex(db.Refused, 'Unconfirmed rehearsal schema'), self.server.rehearsal():
                self.fail('unexpected import')
        self.assertEqual(self.events, ['CREATE DATABASE'])
        self.assertTrue(self.server.receipt.exists())


if __name__ == '__main__':
    unittest.main()
