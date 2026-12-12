"""The installed PC-01 witness strips underlying data and remains read-only."""
from contextlib import nullcontext
import errno
import json
from pathlib import Path
import runpy
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


WITNESS = runpy.run_path(str(Path(__file__).parent / 'fixtures/paperclip-pc01/native-journal-observer.py'))


class NativeJournalObserverTest(unittest.TestCase):
    def test_suppressed_exception_is_observed_without_leaking_details(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            journal = folder / 'journal.json'
            journal.write_text('fixture private content that must never appear')
            def inspect(*, recover):
                self.assertIs(recover, False)
                try:
                    raise PermissionError(errno.EACCES, 'fixture private identifier', '/private/fixture/journal.json')
                except PermissionError:
                    raise RuntimeError('Executor journal requires administrator recovery') from None
            guard = Mock(return_value=nullcontext())
            report = WITNESS['observe'](SimpleNamespace(SESSION_STATE=folder, Journal=inspect), guard)
            guard.assert_called_once_with(blocking=False)
            self.assertEqual(report['observation'], 'refused')
            self.assertEqual(report['causes'][0]['reason'], 'journal-unconfirmed')
            self.assertEqual(report['causes'][1]['kind'], 'permission')
            self.assertEqual(report['causes'][1]['errno'], errno.EACCES)
            self.assertEqual(report['paths']['retired.sqlite3'], {'present': False})
            public = json.dumps(report)
            self.assertNotIn('fixture private', public)
            self.assertNotIn('/private/', public)
            self.assertTrue(journal.read_text().startswith('fixture private content'))

    def test_foreign_source_and_sqlite_error_only_emit_fixed_codes(self):
        try:
            database = sqlite3.connect(':memory:')
            try:
                database.execute('select * from private_fixture_name')
            finally:
                database.close()
        except sqlite3.Error as error:
            report = WITNESS['cause_entry'](error)
        self.assertEqual(report['kind'], 'sqlite')
        self.assertEqual(report['sqlite_code'], sqlite3.SQLITE_ERROR)
        self.assertIsNone(report['source'])
        self.assertNotIn('private_fixture_name', json.dumps(report))

    def test_busy_controller_is_not_replayed_or_opened_for_recovery(self):
        def guard(**_kwargs):
            raise BlockingIOError
        journal = Mock()
        report = WITNESS['observe'](SimpleNamespace(SESSION_STATE=Path('/not-read'), Journal=journal), guard)
        self.assertEqual(report, {'observation': 'busy', 'causes': [], 'paths': {}})
        journal.assert_not_called()


if __name__ == '__main__':
    unittest.main()
