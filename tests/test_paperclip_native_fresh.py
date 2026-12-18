"""Fresh checkout tests use only disposable, unprivileged files."""
from contextlib import contextmanager, ExitStack, nullcontext
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_fresh_workspace as fresh
import paperclip_pc01 as pc
import project_data_views as views
import project_executor_sessions as sessions
import project_registered_executor as registered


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

    def test_retry_serializes_host_probe_and_rechecks_after_unlocked_copy(self):
        events = []
        locked = False

        @contextmanager
        def registry():
            nonlocal locked
            self.assertFalse(locked)
            locked = True
            try:
                yield
            finally:
                locked = False

        @contextmanager
        def binding(session, expected):
            self.assertTrue(locked)
            events.append('probe')
            root = os.dup(self.root)
            try:
                yield root, expected, self.mapping
            finally:
                os.close(root)

        @contextmanager
        def copy(source, mapping, request, marker):
            self.assertFalse(locked)
            self.assertTrue(os.path.samestat(os.fstat(source), os.fstat(self.root)))
            self.assertFalse(os.get_inheritable(source))
            events.append('copy')
            yield 123

        def prepare(current, **options):
            self.assertTrue(locked)
            self.assertEqual(options['fresh_fd'], 123)
            events.append('recheck')
            def start():
                self.assertFalse(locked)
                events.append('start')
            return start

        session = Mock(cgroup='/executor', session_id='session')
        session.request.return_value = dict(agent_id=pc.AGENT, profile='developer')
        session.observe.return_value = ('active', 'unit')
        journal = Mock()
        journal.save.side_effect = lambda sid, entry: entry
        permitted = Mock(return_value=True)
        self.enterContext(patch.multiple(sessions, require_backend=Mock(), paperclip_run=Mock(return_value=self.marker),
            paperclip_cap_stop_reason=Mock(return_value=None), permitted=permitted, private_file=lambda *_: os.dup(1),
            permit_lock=nullcontext, publish_permit=Mock(), registry_lock=registry, require_current_installation=Mock(),
            Journal=Mock(), lookup=Mock(return_value=session), launch_registered_locked=prepare))
        self.enterContext(patch.dict(os.environ, INVOCATION_ID='unit'))
        self.enterContext(patch.object(Path, 'read_text', return_value='0::/executor'))
        self.enterContext(patch.object(registered, 'checkout_binding', binding))
        self.enterContext(patch.object(fresh, 'fresh_checkout', copy))
        for revoke in (False, True):
            events.clear()
            session.entry = dict(state='starting', invocation=None, nonce='one', binding={}, paperclip_binding='bound')
            with ExitStack() as resources:
                with registry(), patch.object(os.path, 'samestat', return_value=True):
                    pending = sessions.launch(journal, session, 'one', resources)
                self.assertEqual(events, ['probe'])
                if revoke:
                    permitted.return_value = False
                    with self.assertRaises(sessions.SessionError):
                        pending()
                    self.assertEqual(events, ['probe', 'copy'])
                else:
                    pending()
                    self.assertEqual(events, ['probe', 'copy', 'recheck', 'start'])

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
        (self.source / 'large').write_bytes(b'x' * (fresh.SMALL_FILE + 1))
        with patch.object(fresh.os, 'copy_file_range', return_value=0):
            with self.assertRaises(ValueError):
                self.checkout()
        self.assertFalse((self.store / self.attempt[0] / 'ready.json').exists())

    def test_checkout_mount_matches_fdinfo_without_following_symlinks(self):
        (self.source / 'link').symlink_to('/proc/self')
        for path in (self.source, self.source / 'work', self.source / 'link', Path('/proc')):
            child = os.open(path, os.O_PATH | os.O_NOFOLLOW)
            self.addCleanup(os.close, child)
            self.assertEqual(views.checkout_mount_id(child), fresh.mount_id(child))
        with patch.object(views, '_statx', return_value=0), self.assertRaises(views.PublicationError):
            views.validate_shared_tree(self.root, self.mapping, fresh.mount_id(self.root), checkout=True)
        with patch.object(views, '_statx', return_value=-1), self.assertRaises(OSError):
            self.checkout()
        with patch.object(fresh, 'checkout_mount_id', return_value=-1), self.assertRaises(ValueError):
            self.checkout(native_fresh=[str(uuid4()), 'c' * 64])
        self.assertFalse(list(self.store.glob('*/ready.json')))

    def test_parent_descriptor_follows_whole_path_and_closes(self):
        contents = {'work': b'before', 'a/work': b'one', 'a/lib/work': b'two',
                    'b/lib/work': b'three', 'b/lib/empty': b'', 'b/lib/other': b'other',
                    'end': b'last', 'a/large': b'x' * (fresh.SMALL_FILE + 1)}
        for name, value in contents.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
            path.chmod(0o751)
        before = len(os.listdir('/proc/self/fd'))
        target = self.checkout()
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
        for name, value in contents.items():
            self.assertEqual((target / name).read_bytes(), value)
            self.assertEqual((target / name).stat().st_mode & 0o777, 0o751)
            self.assertFalse((target / name).samefile(self.source / name))

    def test_existing_leaf_is_never_reopened_for_writing(self):
        outside = self.source.parent / 'outside'
        outside.write_text('unchanged')
        (self.source.parent / 'work').symlink_to(outside)
        parent = os.open(self.source.parent, fresh.DIR_FLAGS)
        self.addCleanup(os.close, parent)
        child = os.open(self.source / 'work', os.O_PATH)
        self.addCleanup(os.close, child)
        with self.assertRaises(FileExistsError):
            fresh.copy_file(child, os.fstat(child), parent, 'work', self.mapping.developer, 0o600)
        self.assertEqual(outside.read_text(), 'unchanged')

    def test_short_write_on_small_file_prevents_publication(self):
        before = len(os.listdir('/proc/self/fd'))
        with patch.object(fresh.os, 'write', return_value=1):
            with self.assertRaisesRegex(ValueError, 'Short Retry write'):
                self.checkout()
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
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
