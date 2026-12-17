"""Fresh checkout tests use only disposable, unprivileged files."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_fresh_workspace as fresh
import paperclip_pc01 as pc
import project_executor_sessions as sessions


class RetryTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = base / 'registered'
        self.source.mkdir()
        (self.source / 'work').write_text('before')
        self.store = base / 'store'
        self.root = os.open(self.source, fresh.DIR_FLAGS)
        self.addCleanup(os.close, self.root)
        self.mapping = SimpleNamespace(developer=(os.getuid(), os.getgid()))
        ids = [str(uuid4()) for _ in range(11)]
        self.args = ids[:8]
        self.attempt = tuple(ids[8:])
        assignment = pc.NativeTaskAssignment(*self.args, fresh=self.attempt)
        self.marker = dict(native_fresh=assignment.fresh_scope(), run_id=assignment.run_id,
                           native_agent_id=assignment.agent_id, paperclip_binding='a'*64)
        self.request = dict(project_id='b'*32)
        self.enterContext(patch.object(sessions, 'private_directory'))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=lambda p, n: os.open(p, os.O_RDONLY)))

    def checkout(self, **changes):
        marker = dict(self.marker, **changes)
        fd = fresh.checkout_at(self.store, self.root, self.mapping, self.request, marker)
        try:
            return Path(os.readlink(f'/proc/self/fd/{fd}'))
        finally:
            os.close(fd)

    def test_isolated_copy_and_distinct_continuation_without_replay(self):
        (self.source / 'link').symlink_to('work')
        target = self.checkout()
        self.assertNotEqual(target.stat().st_ino, self.source.stat().st_ino)
        (target / 'link').write_text('after')
        self.assertEqual((self.source / 'work').read_text(), 'before')
        with self.assertRaises(ValueError):
            self.checkout()
        resumed = self.checkout(run_id=str(uuid4()))
        self.assertEqual((resumed / 'work').read_text(), 'after')
        for change in [dict(native_agent_id=str(uuid4())), dict(paperclip_binding='c'*64),
                       dict(native_fresh=[self.attempt[0], 'e'*64])]:
            with self.assertRaises(ValueError):
                self.checkout(run_id=str(uuid4()), **change)

    def test_reject_cross_tree_links_and_unfinished_seed(self):
        os.link(self.source / 'work', self.source.parent / 'other')
        with self.assertRaises(ValueError):
            self.checkout()
        (self.source.parent / 'other').unlink()
        with self.assertRaises(FileNotFoundError):
            self.checkout(run_id=str(uuid4()))

    def test_space_and_copy_failure_never_publish(self):
        with patch.object(fresh.os, 'statvfs', return_value=SimpleNamespace(f_bavail=1, f_frsize=4096, f_favail=2)):
            with self.assertRaises(ValueError):
                self.checkout()
        self.assertFalse(self.store.exists())
        with patch.object(fresh.os, 'copy_file_range', return_value=0):
            with self.assertRaises(ValueError):
                self.checkout()
        self.assertFalse((self.store / self.attempt[0] / 'ready.json').exists())

    def test_no_project_no_retry_and_no_reuse_of_source_run(self):
        for args, attempt in [(self.args[:-1]+[None], self.attempt),
                              (self.args, (self.attempt[0], self.args[4], None))]:
            with self.assertRaises(pc.Refused):
                pc.NativeTaskAssignment(*args, fresh=attempt)

    def test_persistence_failure_prevents_publication_and_recopy(self):
        record = self.store / self.attempt[0]
        with patch.object(fresh.ctypes, 'CDLL') as libc:
            libc.return_value.syncfs.return_value = -1
            with self.assertRaises(OSError):
                self.checkout()
            libc.return_value.syncfs.assert_called_once()
        self.assertFalse((record / 'ready.json').exists())
        with self.assertRaises(FileNotFoundError):
            self.checkout(run_id=str(uuid4()))

    def test_flush_complete_tree_before_receipt_once_per_attempt(self):
        for i in range(32):
            (self.source / str(i)).write_text(str(i))
        target = self.store / self.attempt[0] / 'checkout'
        def verify(fd):
            self.assertTrue(os.path.samestat(os.fstat(fd), target.parent.stat()))
            self.assertFalse((target.parent / 'ready.json').exists())
            self.assertEqual(len(list(target.iterdir())), 33)
            return 0
        with patch.object(fresh.ctypes, 'CDLL') as libc:
            libc.return_value.syncfs.side_effect = verify
            self.checkout()
            self.checkout(run_id=str(uuid4()))
            libc.return_value.syncfs.assert_called_once()
