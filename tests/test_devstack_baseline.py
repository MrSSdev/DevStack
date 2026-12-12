import hashlib
import importlib.util
import os
from pathlib import Path
import py_compile
import re
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'devstack_baseline', Path(__file__).resolve().parents[1] / 'scripts/devstack-baseline.py')
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
protected_path = baseline.protected


class CoreUpdateRenameRollbackTests(unittest.TestCase):
    def test_exact_previous_payload_is_required_before_resuming_rollback_operations(self):
        updater = (Path(__file__).resolve().parents[1] / 'scripts/apply-update.sh').read_text()
        functions = ('payload_identity', 'helper_unit_is_protected', 'restore_helper_unit', 'rollback')
        rollback = '\n'.join(re.search(rf'^{name}\(\) \{{\n.*?^\}}', updater, re.M | re.S)[0]
                             for name in functions).replace('/opt/devstack', '"$fixture/current"')
        self.assertIn('old_moved=1\nmv -T -- /opt/devstack "$prior_dir"', updater)
        # Run the actual rollback with real temporary directory renames and an
        # entirely simulated service manager, ownership and source verifier.
        harness = r'''
backup_dir=$fixture/backup; unit_path=$fixture/unit; baseline_tool=$fixture/verify.py; source_snapshot=verified
stage_dir=$fixture/stage; prior_dir=$fixture/prior; clean_prior_dir=$fixture/clean; baseline_id=''
old_moved=1; helper_stopped=1; core_unit_changed=0; notice_units_created=0; notice_timer_was_active=0
browser_disarm_started=0; unit_tmp=''; project_lock_fd=7; executor_lock_fd=8
browser_publication_release=''; browser_migration_receipt=$backup_dir/browser-local.pending
payload_before_rename=$(payload_identity "$fixture/current")
notice_payload_before_update=$payload_before_rename
staged_payload_before_rename=$(payload_identity "$stage_dir")
next_unit_digest=$(sha256sum < "$backup_dir/devstackd.service.next")
rollback_unit_digest=$(sha256sum < "$backup_dir/devstackd.service.rollback")
case "$scenario" in
  moved|swapped|foreign-target) mv "$fixture/current" "$prior_dir";;
esac
case "$scenario" in
  swapped) mv "$stage_dir" "$fixture/current"; core_unit_changed=1;;
  foreign-target) mkdir "$fixture/current";;
  symlink-prior) ln -s "$fixture/missing" "$prior_dir";;
  changed-source) printf tampered > "$fixture/current/revision";;
  changed-unit) printf tampered > "$unit_path";;
  changed-backup) printf tampered > "$backup_dir/devstackd.service.rollback";;
esac
case "$scenario" in
  refused|moved|foreign-target|symlink-prior|changed-source|staging-failed|no-snapshot|unsafe-notifier)
    browser_disarm_started=1; notice_timer_was_active=1
    printf 'prior browser witness' > "$backup_dir/panel-domains.before.json"
    ;;
esac
case "$scenario" in
  staging-failed|no-snapshot|unsafe-notifier) old_moved=0; helper_stopped=0;;
esac
if [[ "$scenario" == no-snapshot ]]; then unset source_snapshot; fi
if [[ "$scenario" == symlink-prior ]]; then
  baseline_id=legacy
  printf 'prior local route' > "$backup_dir/devstack-manager.before.conf"
fi
flock() { :; }
stat() {
  if [[ "$2" != '%u:%g:%a:%h' ]]; then command stat "$@"
  elif [[ "${*: -1}" == "$unit_path" ]]; then echo 0:0:644:1
  else echo 0:0:600:1; fi
}
systemctl() {
  case "$*" in
    'show -p FragmentPath --value devstackd.service') echo "$unit_path";;
    'show -p ActiveState --value devstackd.service') echo inactive;;
    'show -p MainPID --value devstackd.service'|'show -p ControlPID --value devstackd.service') echo 0;;
    'stop devstackd'|'reload php8.5-fpm') :;;
    'start devstack-notifications.timer') echo timer-start >> "$fixture/events";;
    *) echo unexpected-service-operation >> "$fixture/events"; return 1;;
  esac
}
helper_unit_changed() { cat "$1" > "$unit_path"; echo normalized >> "$fixture/events"; }
restart_helper() { [[ $(cat "$unit_path") == safe ]] || return 1; echo restart >> "$fixture/events"; }
restore_native_socket() { :; }
protected_code_file() { [[ "$scenario" != unsafe-notifier ]]; }
browser_step() { printf 'browser:%s\n' "$2" >> "$fixture/events"; }
rollback 71
'''
        for scenario in ('refused', 'moved', 'swapped', 'foreign-target', 'symlink-prior', 'changed-source',
                         'changed-unit', 'changed-backup', 'staging-failed', 'no-snapshot', 'unsafe-notifier'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                for directory in ('current', 'stage', 'backup'):
                    (root / directory).mkdir()
                for name, value in {'current/revision': 'known', 'stage/revision': 'candidate', 'unit': 'legacy',
                                    'backup/devstackd.service.before': 'legacy', 'backup/devstackd.service.next': 'next',
                                    'backup/devstackd.service.rollback': 'safe'}.items():
                    (root / name).write_text(value)
                (root / 'verify.py').write_text('import os, sys\nfrom pathlib import Path\n'
                                              'assert sys.argv[1:] == ["verify-update-source", "verified"]\n'
                                              'assert (Path(os.environ["fixture"]) / "current/revision").read_text() == "known"\n')
                proc = subprocess.run(['/bin/bash', '-s'], input=rollback + '\n' + harness, text=True,
                                      env={**os.environ, 'fixture': work, 'scenario': scenario},
                                      capture_output=True, timeout=5)
                self.assertEqual(proc.returncode, 71, proc.stderr)
                events = (root / 'events').read_text().splitlines() if (root / 'events').exists() else []
                if scenario in ('refused', 'moved', 'swapped'):
                    expected = ['normalized', 'restart']
                    if scenario in ('refused', 'moved'):
                        expected += ['browser:restore', 'timer-start']
                    expected += ['browser:notify']
                    self.assertEqual(events, expected, proc.stderr)
                    self.assertEqual((root / 'current/revision').read_text(), 'known')
                elif scenario == 'staging-failed':
                    self.assertEqual(events, ['browser:restore', 'timer-start', 'browser:notify'], proc.stderr)
                elif scenario in ('no-snapshot', 'unsafe-notifier'):
                    self.assertEqual(events, ['browser:restore', 'browser:notify'], proc.stderr)
                    self.assertIn('previous payload was not verified', proc.stderr)
                else:
                    self.assertEqual(events, [], proc.stderr)
                    if scenario in ('foreign-target', 'symlink-prior', 'changed-source'):
                        self.assertIn('previous Core directory identity is unconfirmed', proc.stderr)
                        self.assertIn('Previous-code backup:', proc.stderr)
                        self.assertTrue((root / 'stage/revision').is_file())
                        self.assertTrue((root / 'backup/panel-domains.before.json').is_file())

    def test_windows_wrapper_transfers_ownership_only_at_root_handoff(self):
        updater = (Path(__file__).resolve().parents[1] / 'scripts/update.sh').read_text()
        start = updater.index('if [[ "$windows_local" -eq 1 ]]; then\n  echo \'[Windows] Preparing')
        wrapper = updater[start:].replace('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
                                          '$fixture/powershell').replace(
                                              '/mnt/c/DevStack/LocalNotifications/DevStack.Notifications.exe',
                                              '$fixture/launcher')
        harness = r'''
set -Eeuo pipefail
windows_local=1; root=$fixture; apply_args=(--expected-sha 1111111111111111111111111111111111111111)
wslpath() { printf '%s\n' "$2"; }
systemctl() {
  case "$1" in
    is-active) [[ "$scenario" != inactive ]];;
    show) echo inactive;;
    *) return 99;;
  esac
}
sudo() {
  case "$*" in
    '-n true') :;;
    'systemctl stop devstack-notifications.timer')
      echo stop >> "$fixture/events"
      [[ "$scenario" != stop-failed ]];;
    'systemctl start devstack-notifications.timer') echo wrapper-start >> "$fixture/events";;
    'bash scripts/apply-update.sh '*)
      printf 'root:%s\n' "$3" >> "$fixture/events"
      if [[ "$3" == --notification-timer-paused ]]; then shift 3; else shift 2; fi
      [[ "$*" == '--expected-sha 1111111111111111111111111111111111111111' ]] || return 99
      case "$scenario" in
        root-ok) echo root-start >> "$fixture/events";;
        root-rollback) echo root-start >> "$fixture/events"; return 71;;
        root-unknown|sudo-refused|inactive) return 71;;
        *) return 99;;
      esac;;
    'bash scripts/enable-windows-local-notifications.sh') echo opt-in >> "$fixture/events";;
    *) return 99;;
  esac
}
'''
        paused = 'root:--notification-timer-paused'
        cases = {
            'stop-failed': (1, ['stop', 'wrapper-start']),
            'installer-failed': (1, ['stop', 'installer', 'wrapper-start']),
            'sudo-refused': (1, ['stop', 'installer', paused]),
            'root-unknown': (1, ['stop', 'installer', paused]),
            'root-rollback': (1, ['stop', 'installer', paused, 'root-start']),
            'root-ok': (0, ['stop', 'installer', paused, 'root-start', 'opt-in', 'cleanup']),
            'inactive': (1, ['installer', 'root:--expected-sha']),
        }
        for scenario, (code, events) in cases.items():
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                launcher = root / 'powershell'
                launcher.write_text('#!/bin/bash\nif [[ "$*" == *CleanupLegacy ]]; then\n'
                                    '  echo cleanup >> "$fixture/events"\nelse\n'
                                    '  echo installer >> "$fixture/events"\n'
                                    '  [[ "$scenario" != installer-failed ]] || exit 1\n'
                                    '  touch "$fixture/launcher"\nfi\n')
                launcher.chmod(0o700)
                proc = subprocess.run(['/bin/bash', '-s'], input=harness + wrapper, text=True,
                                      env={**os.environ, 'fixture': work, 'scenario': scenario},
                                      capture_output=True, timeout=5)
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertEqual((root / 'events').read_text().splitlines(), events, proc.stderr)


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
