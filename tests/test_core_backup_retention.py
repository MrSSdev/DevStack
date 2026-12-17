"""Run the real locked commit tail, with only synthetic paths and no services."""
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
UPDATER = (SCRIPTS / 'apply-update.sh').read_text()
RELEASE = runpy.run_path(str(SCRIPTS / 'core-release.py'))


def section(start, end):
    return UPDATER[UPDATER.index(start):UPDATER.index(end, UPDATER.index(start))]


class Retention(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.backups = self.root / 'backups'
        self.backups.mkdir(mode=0o700)
        self.marker = self.backups / '.automatic-core-v1'
        self.stage = self.root / '.devstack-stage.AbCd1234'
        self.prior = self.stage.with_name(self.stage.name + '.previous')
        # Redirect the verifier and substitute the fixture owner for root. Keep
        # lstat, modes, link counts, actual bytes, device and inode checks.
        verifier = (SCRIPTS / 'devstack-baseline.py').read_text()
        verifier = verifier.replace("Path('/var/backups/devstack')", repr_path(self.backups))
        verifier = verifier.replace("Path('/opt/devstack')", repr_path(self.root / 'installed'))
        verifier = verifier.replace('info = path.lstat()', '''info = path.lstat()
    if path in BACKUPS.parent.parents:
        return info''', 1).replace('info.st_uid or info.st_gid', 'info.st_uid != os.getuid() or info.st_gid != os.getgid()')
        (self.root / 'devstack-baseline.py').write_text(verifier)
        shutil.copyfile(SCRIPTS / 'core-release.py', self.root / 'core-release.py')
        self.rotation = section('retention_source_verified() {', 'rollback() {').replace(
            "Path('/opt/devstack/scripts')", repr_path(self.root))
        self.config = section("backup_config=''", 'if ! cmp -s "$unit_path" "$new_unit"')
        self.tail = UPDATER[UPDATER.index('if [[ "$healthy" -ne 1 ]]'):]

    def snapshot(self, n):
        base = self.backups / f'update-{n:08d}'
        base.mkdir(mode=0o700)
        tree = base / 'installed'
        for name in RELEASE['files'](['assets/ui.js']):
            file = tree / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(f'fixture {n}'.encode())
        index = (tree / 'public/index.html').read_bytes()
        (tree / 'core-release.json').write_text(json.dumps({
            'schema': 1, 'source': 'git', 'revision': f'{n:040x}', 'version': '1.2.3',
            'indexSha256': hashlib.sha256(index).hexdigest()}))
        for path in [tree, *tree.rglob('*')]:
            path.chmod(0o755 if path.is_dir() else 0o644)
        for name in ('panel-domains.before.json', 'devstackd.service.before', 'devstackd.service.next',
                     'devstackd.pre-watchdog.service', 'devstackd.service.rollback'):
            path = base / name
            path.write_text('fixture')
            path.chmod(0o644 if name == 'devstackd.service.before' else 0o600)
        return base

    def commit(self, base, *, result='clean', setup='', inject=''):
        if self.prior.exists():
            shutil.rmtree(self.prior)
        shutil.copytree(base / 'installed', self.prior)
        harness = r'''
set -Eeuo pipefail
umask 077
backup_dir=$1; stage_dir=$2; prior_dir=$2.previous; clean_prior_dir=$2.previous-clean
backup_identity=$(stat -c '%d:%i' "$backup_dir")
payload_before_rename=$(stat -c '%d:%i:0:0:755' "$prior_dir")
browser_migration_receipt="$backup_dir/browser-local.pending"
baseline_id=''; source_snapshot=clean; core_unit_changed=1; healthy=1
staged_payload_before_rename=fixture
payload_identity() { echo fixture; }
protected_code_file() { [[ "$1" == /opt/devstack/scripts/* || ( -f "$1" && ! -L "$1" ) ]]; }
remember_config panel-domains.before.json devstackd.pre-watchdog.service devstackd.service.before devstackd.service.next devstackd.service.rollback
exec {executor_lock_fd}<>lock
flock -x "$executor_lock_fd"
browser_step() { flock -n lock true && echo notified; }
trap 'echo rollback; exit 19' ERR INT TERM
'''
        rotation = self.rotation.replace('identifier, identity, stage, original, token, config = sys.argv[1:]',
                                         inject + '\nidentifier, identity, stage, original, token, config = sys.argv[1:]')
        proc = subprocess.run(['/bin/bash', '-s', '--', str(base), str(self.stage)], cwd=self.root,
                              input=rotation + self.config + harness + setup + '\n' + self.tail,
                              capture_output=True, text=True, timeout=10)
        expected = {'clean': 0, 'warning': 0, 'rollback': 19, 'blocked': 1}
        self.assertEqual(proc.returncode, expected[result], proc.stderr)
        self.assertTrue(base.is_dir())
        self.assertEqual('WARNING:' in proc.stderr, result == 'warning', proc.stderr)
        self.assertEqual('rollback' in proc.stdout.splitlines(), result == 'rollback')
        if result != 'clean':
            self.assertNotIn('update successful', proc.stdout)
        if result == 'warning':
            self.assertIn('new Core is active', proc.stderr)
            self.assertIn('notified', proc.stdout)
        return proc

    def test_pre_database_inventory_is_only_valid_for_pinned_predecessor(self):
        base = self.snapshot(1)
        tree = base / 'installed'
        for name in ('daemon/paperclip_fresh_workspace.py', 'daemon/project_removal.py', 'scripts/project_db.py', 'scripts/cleanup-failed-db.py',
                     'daemon/paperclip_agent_setup.py', 'daemon/paperclip_panel.py', 'daemon/llama_launchers.py'):
            (tree / name).unlink()
        self.commit(base, result='warning')
        record = tree / 'core-release.json'
        record.write_text(json.dumps({**json.loads(record.read_text()),
                                      'revision': '485b0bf9c53c415bf2eda859e2dd6f8db52f49ce'}))
        self.commit(base, result='warning')
        self.rotation = self.rotation.replace('dde93f08b814f1c0c32e398a58f8f711fda8a6de8281e5a16a31aed7d52e83fa',
                                              hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest())
        self.commit(base)
        self.assertTrue(self.marker.is_file())

    def test_pre_agent_setup_inventory_requires_exact_release_and_payload(self):
        base = self.snapshot(1)
        tree = base / 'installed'
        helper = tree / 'daemon/paperclip_agent_setup.py'
        helper.unlink()
        (tree / 'daemon/paperclip_panel.py').unlink()
        (tree / 'daemon/llama_launchers.py').unlink()
        (tree / 'daemon/paperclip_fresh_workspace.py').unlink()
        record = tree / 'core-release.json'
        info = json.loads(record.read_text())
        # Current releases may never omit the helper.
        record.write_text(json.dumps({**info, 'revision': '917b550af8d9e8237d383bb9cfeab919d1648711'}))
        self.commit(base, result='warning')
        record.write_text(json.dumps({**info, 'revision': 'fb2f4539399b6d1fcbe3601ac019976f8a9615de'}))
        self.commit(base, result='warning')
        self.rotation = self.rotation.replace('73f2eccaf8e289bd79faaa2982401474b887ae6d9e900aa88c998bda22d3f389',
                                              hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest())
        helper.write_text('unexpected')
        self.commit(base, result='warning')
        helper.unlink()
        self.assertFalse(self.marker.exists())
        self.commit(base)
        self.assertTrue(self.marker.is_file())

    def test_installed_324_inventory_requires_the_exact_pre_panel_release(self):
        base = self.snapshot(1)
        tree = base / 'installed'
        (tree / 'daemon/paperclip_panel.py').unlink()
        (tree / 'daemon/llama_launchers.py').unlink()
        (tree / 'daemon/paperclip_fresh_workspace.py').unlink()
        self.commit(base, result='warning')
        record = tree / 'core-release.json'
        record.write_text(json.dumps({**json.loads(record.read_text()),
                                      'revision': '76011e9cef7987958d51ba66ad2e72803a4e20ef'}))
        self.commit(base, result='warning')
        self.rotation = self.rotation.replace('62e7bf11b1a41335e032d470ca8822f07a1f87a76f2f5998aa29ec35e385a755',
                                              hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest())
        self.commit(base)
        self.assertTrue(self.marker.is_file())

    def test_pre_launcher_release_requires_the_exact_panel_inventory(self):
        base = self.snapshot(1)
        tree = base / 'installed'
        (tree / 'daemon/llama_launchers.py').unlink()
        (tree / 'daemon/paperclip_fresh_workspace.py').unlink()
        self.commit(base, result='warning')
        record = tree / 'core-release.json'
        record.write_text(json.dumps({**json.loads(record.read_text()),
                                      'revision': '1977473c1fd6bd9eab1b5001f98fa12bdad6295a'}))
        self.commit(base, result='warning')
        self.rotation = self.rotation.replace('d9a445f819e8230c5b6181853b65b3716de09bf2bef3c763ce49932c698bb29c',
                                              hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest())
        self.commit(base)
        self.assertTrue(self.marker.is_file())

    def test_pre_retry_requires_prior_revision_and_exact_release_helper(self):
        base = self.snapshot(1)
        tree = base / 'installed'
        (tree / 'daemon/paperclip_fresh_workspace.py').unlink()
        self.commit(base, result='warning')
        record = tree / 'core-release.json'
        record.write_text(json.dumps({**json.loads(record.read_text()),
                                      'revision': 'a5b610d06291c6e864f29e015370b8335a2467bd'}))
        self.commit(base, result='warning')
        self.rotation = self.rotation.replace('0309af3457ff5c5c89314639a38209cf9411d0e4ed81872cbc1303c64a2eb0ae',
                                              hashlib.sha256((tree / 'scripts/core-release.py').read_bytes()).hexdigest())
        self.commit(base)
        self.assertTrue(self.marker.is_file())

    def test_only_previous_receipted_success_rotates(self):
        foreign, sealed, failed, old, middle, last = map(self.snapshot, range(6))
        (sealed / 'baseline-42d4817.sha256').write_text('preserve')
        self.commit(old)
        marker = self.marker.read_bytes()
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
        self.assertEqual(self.commit(failed, result='rollback', setup='healthy=0').returncode, 19)
        self.assertEqual(marker, self.marker.read_bytes())
        self.commit(middle)
        self.assertFalse(old.exists())
        self.commit(last)
        self.assertFalse(middle.exists())
        for path in (foreign, sealed, failed, last):
            self.assertTrue((path / 'installed/core-release.json').is_file())
        self.assertTrue(self.marker.read_text().startswith(last.name + ' '))

    def test_provider_ui_tracks_the_exact_predecessor_and_sealed_copy(self):
        ui = 'paperclip-native/dist/ui/index.js'

        def provider(n):
            base = self.snapshot(n)
            path = base / 'installed' / ui
            for folder in reversed(path.parents[:3]):
                folder.mkdir()
                folder.chmod(0o755)
            path.write_text(f'// provider build {n}')
            path.chmod(0o644)
            return base

        old = provider(1)
        self.commit(old)
        marker = self.marker.read_bytes()
        self.assertTrue(marker.startswith(old.name.encode() + b' '))
        setup = f'file={ui}; ui="$backup_dir/installed/$file"; '
        for n, change in enumerate((
                'printf changed > "$ui"',
                'install -m 0644 "$ui" "$ui.extra"; install -m 0644 "$ui" "$prior_dir/$file.extra"',
                'chmod 0755 "$ui"',
                'ln "$ui" extra-link',
                'ln -sf "$prior_dir/$file" "$ui"'), 2):
            with self.subTest(change=change):
                self.commit(provider(n), result='warning', setup=setup + change)
                self.assertEqual(self.marker.read_bytes(), marker)
                self.assertTrue(old.is_dir())
        new = provider(7)
        self.commit(new)
        self.assertFalse(old.exists())
        marker = self.marker.read_bytes()
        self.assertTrue(marker.startswith(new.name.encode() + b' '))
        (new / 'installed' / ui).write_text('// changed after recording')
        self.commit(self.snapshot(8), result='warning')
        self.assertEqual(self.marker.read_bytes(), marker)
        self.assertTrue(new.is_dir())

    def test_no_deletion_without_complete_proof(self):
        old = self.snapshot(1)
        self.commit(old)
        marker = self.marker.read_bytes()
        for i, setup in enumerate((
                'backup_identity=wrong', 'payload_before_rename=wrong',
                'echo changed > "$backup_dir/installed/security.php"',
                'rm "$backup_dir/devstackd.service.before"',
                'echo changed > "$backup_dir/panel-domains.before.json"',
                'touch "$backup_dir/unowned"',
                'chmod 0777 "$backup_dir"', 'ln -s . "$backup_dir/symlink"',
                'ln "$backup_dir/installed/security.php" extra-link',
                'rm "$backup_dir/installed/security.php" "$prior_dir/security.php"')):
            with self.subTest(case=setup):
                self.commit(self.snapshot(i + 2), result='warning', setup=setup)
                self.assertTrue(old.is_dir())
                self.assertEqual(self.marker.read_bytes(), marker)
        self.commit(self.snapshot(21), result='warning', inject="""
def reject_mounts(path):
    if path.name == 'update-00000001':
        raise ValueError('synthetic mount')
""")
        self.assertTrue(old.is_dir())
        self.assertEqual(self.marker.read_bytes(), marker)

    def test_browser_receipt_and_live_identity_fail_closed(self):
        old = self.snapshot(1)
        self.commit(old)
        marker = self.marker.read_bytes()
        for i, setup in enumerate(('staged_payload_before_rename=wrong', 'mkdir "$browser_migration_receipt"')):
            with self.subTest(case=setup):
                self.commit(self.snapshot(i + 2), result='blocked', setup=setup)
                self.assertTrue(old.is_dir())
                self.assertEqual(self.marker.read_bytes(), marker)

    def test_unrelated_stage_neighbour_is_not_removed(self):
        old, new = self.snapshot(1), self.snapshot(2)
        self.commit(old)
        other = self.prior.with_name(self.prior.name + '-clean')
        other.mkdir()
        self.commit(new, result='warning')
        self.assertTrue(other.is_dir())
        self.assertTrue(old.is_dir())
        self.assertTrue(self.marker.read_text().startswith(old.name + ' '))

    def test_replaced_or_untrusted_previous_is_protected(self):
        old, new = self.snapshot(1), self.snapshot(2)
        self.commit(old)
        stored = self.marker.read_bytes()
        self.marker.write_bytes(b'bad')
        self.commit(new, result='warning')
        self.marker.write_bytes(stored)
        self.marker.chmod(0o644)
        self.commit(new, result='warning')
        self.marker.chmod(0o600)
        moved = old.rename(self.root / 'outside')
        old.symlink_to(moved)
        self.commit(new, result='warning')
        self.assertTrue(old.is_symlink())
        old.unlink()
        shutil.copytree(moved, old)
        self.commit(new, result='warning')
        self.assertTrue(old.is_dir())
        self.assertTrue(moved.is_dir())

    def test_previous_cannot_acquire_a_seal_or_change_contents(self):
        old, new = self.snapshot(1), self.snapshot(2)
        self.commit(old)
        seal = old / 'baseline-42d4817.sha256'
        seal.write_text('preserve')
        self.commit(new, result='warning')
        self.assertTrue(seal.is_file())
        seal.unlink()
        (old / 'installed/security.php').write_text('changed')
        self.commit(new, result='warning')
        self.assertTrue(old.is_dir())

    def test_no_optional_files_and_unversioned_history(self):
        old, new, legacy = map(self.snapshot, range(3))
        self.commit(old)
        for filename in ('core-release.json', 'scripts/core-release.py'):
            (legacy / 'installed' / filename).unlink()
        self.commit(legacy)
        self.assertTrue(old.is_dir())
        for path in new.iterdir():
            if path.is_file():
                path.unlink()
        self.commit(new, setup="backup_config=''")
        self.assertFalse(old.exists())
        self.assertTrue(legacy.is_dir())

    def test_explicit_baseline_rollback_does_not_rotate(self):
        old = self.snapshot(1)
        self.commit(old)
        self.commit(self.snapshot(2), setup="baseline_id=update-AbCd1234")
        self.assertTrue(old.is_dir())
        self.assertTrue(self.marker.read_text().startswith(old.name + ' '))

    def interrupted(self, operation):
        old, new = self.snapshot(1), self.snapshot(2)
        self.commit(old)
        first = self.marker.read_text()
        self.commit(new, result='warning', inject="""
remove = shutil.rmtree
def interrupt(path):
    assert marker.read_text().startswith('retire ')
    %s
    raise OSError('synthetic retention error')
interrupt.avoids_symlink_attacks = True
shutil.rmtree = interrupt
""" % operation)
        header, kept, retiring = self.marker.read_text().splitlines(keepends=True)
        self.assertEqual(retiring, first)
        self.assertTrue(kept.startswith(new.name + ' '))
        digest = hashlib.sha256((kept + retiring).encode()).hexdigest()
        self.assertEqual(header, f'retire {digest}\n')
        return old, new

    def test_interruption_after_durable_intent_resumes_only_exact_pair(self):
        old, new = self.interrupted('os._exit(73)')
        self.assertTrue(old.is_dir())
        self.assertTrue(new.is_dir())
        last = self.snapshot(3)
        self.commit(last)
        self.assertFalse(old.exists())
        self.assertFalse(new.exists())
        self.assertTrue(self.marker.read_text().startswith(last.name + ' '))

    def test_failed_removal_retries_untouched_tree(self):
        old, new = self.interrupted('pass')
        self.assertTrue(old.is_dir())
        self.commit(new)
        self.assertFalse(old.exists())
        self.assertEqual(len(self.marker.read_text().splitlines()), 1)

    def test_silent_noop_removal_does_not_clear_intent(self):
        old, new = self.interrupted('return')
        pair = self.marker.read_bytes()
        (old / 'panel-domains.before.json').write_text('changed')
        self.commit(self.snapshot(3), result='warning')
        self.assertEqual(self.marker.read_bytes(), pair)
        self.assertTrue(old.is_dir())
        self.assertTrue(new.is_dir())

    def test_absence_after_removal_does_not_repeat_delete(self):
        old, new = self.interrupted('remove(path)')
        self.assertFalse(old.exists())
        self.commit(new, inject="shutil.rmtree = None")
        self.assertTrue(self.marker.read_text().startswith(new.name + ' '))

    def test_partial_removal_keeps_both_receipts_for_review(self):
        old, new = self.interrupted("(path / 'installed/security.php').unlink()")
        pair = self.marker.read_bytes()
        self.commit(self.snapshot(3), result='warning')
        self.assertTrue(old.is_dir())
        self.assertTrue(new.is_dir())
        self.assertFalse((old / 'installed/security.php').exists())
        self.assertEqual(self.marker.read_bytes(), pair)

    def test_pending_intent_rejects_changed_journal_mount_or_kept_tree(self):
        old, new = self.interrupted('pass')
        pair = self.marker.read_bytes()
        self.marker.write_bytes(pair.replace(old.name.encode(), b'update-00000009'))
        self.commit(new, result='warning')
        self.assertEqual(self.marker.read_bytes(), pair.replace(old.name.encode(), b'update-00000009'))
        self.marker.write_bytes(pair)
        self.commit(new, result='warning', inject="""
def reject_mounts(path):
    if path.name == 'update-00000001':
        raise ValueError('synthetic mount')
""")
        (new / 'installed/security.php').write_text('changed')
        self.commit(self.snapshot(3), result='warning')
        self.assertTrue(old.is_dir())
        self.assertTrue(new.is_dir())
        self.assertEqual(self.marker.read_bytes(), pair)


def repr_path(path):
    return f'Path({str(path)!r})'
