from contextlib import nullcontext
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import stat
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
    def test_staging_preserves_only_the_reviewed_recovery_launchers_without_running_them(self):
        updater = (Path(__file__).resolve().parents[1] / 'scripts/apply-update.sh').read_text()
        start = updater.index('  kept_executables=()')
        end = updater.index('\nfi', start)
        pinned = baseline.CORE_702_OPTIONAL[baseline.RECOVERY_LAUNCHER][1]
        reviewed = {
            '236': b'#!/bin/sh\ntouch "$fixture/recovery-invoked"\n# synthetic #236\n',
            '245': b'#!/bin/sh\ntouch "$fixture/recovery-invoked"\n# synthetic #245\n',
            'current': (Path(__file__).resolve().parents[1] / 'integrations/paperclip/recover-owner').read_bytes(),
        }
        body = updater[start:end].replace('/opt/devstack', '$fixture/source').replace(
            pinned, hashlib.sha256(reviewed['236']).hexdigest()).replace(
            '8fa8c9908b3376b796e934b7e0514fff2c1616434e23c6e179cf762d1773defa',
            hashlib.sha256(reviewed['245']).hexdigest())
        harness = r'''
set -Eeuo pipefail
stage_dir=$fixture/stage
protected_code_file() { [[ -f "$1" && ! -L "$1" && "$(stat -c '%h' "$1")" == 1 ]]; }
stat() {
  if [[ "$2" == '%a %g' ]]; then printf '%s 0\n' "$(command stat -c '%a' "${*: -1}")"
  else command stat "$@"; fi
}
chown() { :; }
'''
        for generation, staged_matches, installed_mode, expected_mode in (
            ('236', True, 0o755, 0o755),
            ('245', True, 0o755, 0o755),
            ('current', True, 0o755, 0o755),
            ('current', False, 0o755, 0o644),
            ('current', True, 0o644, 0o644),
            ('unknown', True, 0o755, 0o644),
            ('245', False, 0o755, 0o644),
            ('245', True, 0o644, 0o644),
        ):
            with (self.subTest(generation=generation, staged_matches=staged_matches, mode=installed_mode),
                  tempfile.TemporaryDirectory() as work):
                root = Path(work)
                launcher = reviewed.get(generation, b'unknown launcher')
                staged_launcher = launcher if staged_matches else b'altered staged launcher'
                for directory in ('source', 'stage'):
                    folder = root / directory / 'paperclip-native'
                    folder.mkdir(parents=True)
                    for name, content in (
                        ('paperclip-runnerd', b'synthetic Runner'),
                        ('recover-owner', launcher if directory == 'source' else staged_launcher),
                    ):
                        path = folder / name
                        path.write_bytes(content)
                        path.chmod(installed_mode if directory == 'source' and name == 'recover-owner' else 0o755)
                result = subprocess.run(['/bin/bash', '-s'], input=harness + body, timeout=5,
                                        text=True, capture_output=True, env={**os.environ, 'fixture': work})
                self.assertEqual(result.returncode, 0, result.stderr)
                staged = root / 'stage/paperclip-native'
                self.assertEqual(stat.S_IMODE((staged / 'paperclip-runnerd').stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE((staged / 'recover-owner').stat().st_mode), expected_mode)
                self.assertEqual((staged / 'recover-owner').read_bytes(), staged_launcher)
                source = root / 'source/paperclip-native/recover-owner'
                self.assertEqual(source.read_bytes(), launcher)
                self.assertEqual(stat.S_IMODE(source.stat().st_mode), installed_mode)
                self.assertFalse((root / 'recovery-invoked').exists())

    def test_exact_previous_payload_is_required_before_resuming_rollback_operations(self):
        updater = (Path(__file__).resolve().parents[1] / 'scripts/apply-update.sh').read_text()
        functions = ('payload_identity', 'helper_unit_is_protected', 'restore_helper_unit', 'rollback')
        rollback = '\n'.join(re.search(rf'^{name}\(\) \{{\n.*?^\}}', updater, re.M | re.S)[0]
                             for name in functions).replace('/opt/devstack', '"$fixture/current"')
        cache_capture = re.search(r'^if \[\[ "\$source_snapshot" == legacy-\* \]\]; then\n.*?^fi',
                                  updater, re.M | re.S)[0]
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
prior_release_inode=$(stat -c '%d:%i' "$fixture/current/revision")
notice_payload_before_update=$payload_before_rename
staged_payload_before_rename=$(payload_identity "$stage_dir")
next_unit_digest=$(sha256sum < "$backup_dir/devstackd.service.next")
rollback_unit_digest=$(sha256sum < "$backup_dir/devstackd.service.rollback")
case "$scenario" in
  reviewed-cache-swapped)
    source_snapshot=reviewed-source-fixture
    eval "$cache_capture" || exit 99
    [[ ! -e "$clean_prior_dir" ]] || exit 99
    ;;
  a231-*)
    source_snapshot=a231-source-fixture
    mkdir "$fixture/current/__pycache__"
    [[ "$scenario" != a231-pre-swap ]] || old_moved=0
    ;;
esac
case "$scenario" in
  moved|swapped|foreign-target|reviewed-cache-swapped|a231-swapped|a231-refused) mv "$fixture/current" "$prior_dir";;
esac
case "$scenario" in
  swapped|reviewed-cache-swapped|a231-swapped|a231-refused) mv "$stage_dir" "$fixture/current"; core_unit_changed=1;;
  foreign-target) mkdir "$fixture/current";;
  symlink-prior) ln -s "$fixture/missing" "$prior_dir";;
  changed-source) printf tampered > "$fixture/current/revision";;
  changed-unit) printf tampered > "$unit_path";;
  changed-backup) printf tampered > "$backup_dir/devstackd.service.rollback";;
esac
case "$scenario" in
  refused|moved|foreign-target|symlink-prior|changed-source|staging-failed|no-snapshot|unsafe-notifier|reviewed-cache-swapped|a231-*)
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
native_socket_was_active=0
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
restart_helper() {
  [[ $(cat "$unit_path") == safe && ! -e "$fixture/current/__pycache__" ]] || return 1
  echo restart >> "$fixture/events"
}
restore_native_socket() { :; }
protected_code_file() { [[ "$scenario" != unsafe-notifier ]]; }
browser_step() {
  if [[ ( "$scenario" == reviewed-cache-swapped || "$scenario" == a231-* ) && "$2" == restore ]]; then
    [[ "$(stat -c '%d:%i' "$fixture/current/revision")" == "$prior_release_inode" ]] || return 1
  fi
  printf 'browser:%s\n' "$2" >> "$fixture/events"
}
rollback 71
'''
        for scenario in ('refused', 'moved', 'swapped', 'reviewed-cache-swapped', 'foreign-target', 'symlink-prior', 'changed-source',
                         'changed-unit', 'changed-backup', 'staging-failed', 'no-snapshot', 'unsafe-notifier',
                         'a231-pre-swap', 'a231-swapped', 'a231-refused'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                for directory in ('current', 'stage', 'backup'):
                    (root / directory).mkdir()
                for name, value in {'current/revision': 'known', 'stage/revision': 'candidate', 'unit': 'legacy',
                                    'backup/devstackd.service.before': 'legacy', 'backup/devstackd.service.next': 'next',
                                    'backup/devstackd.service.rollback': 'safe'}.items():
                    (root / name).write_text(value)
                (root / 'verify.py').write_text("""
import os
import sys
from pathlib import Path

root = Path(os.environ["fixture"])
scenario = os.environ["scenario"]
command, *args = sys.argv[1:]
if command == "prepare-a231-rollback":
    scope = "installed" if scenario == "a231-pre-swap" else "previous"
    assert args == [str(root / "stage"), scope, "a231-source-fixture"]
    previous = root / ("current" if scope == "installed" else "prior")
    assert (previous / "revision").read_text() == "known"
    if scenario == "a231-refused":
        sys.exit(1)
    (previous / "__pycache__").rename(root / "quarantined-cache")
    print("a231-source-clean")
else:
    token = "a231-source-clean" if scenario.startswith("a231-") else "verified"
    assert command == "verify-update-source" and args == [token]
    assert (root / "current/revision").read_text() == "known"
""")
                proc = subprocess.run(['/bin/bash', '-s'], input=rollback + '\n' + harness, text=True,
                                      env={**os.environ, 'fixture': work, 'scenario': scenario,
                                           'cache_capture': cache_capture},
                                      capture_output=True, timeout=5)
                self.assertEqual(proc.returncode, 71, proc.stderr)
                self.assertTrue((root / 'backup/devstackd.service.before').is_file())
                if scenario in ('changed-unit', 'changed-backup'):
                    self.assertIn('Rollback incomplete', proc.stderr)
                    self.assertTrue((root / 'stage/revision').is_file())
                elif scenario in ('swapped', 'staging-failed'):
                    self.assertFalse((root / 'stage').exists())
                    self.assertFalse((root / 'stage.failed').exists())
                events = (root / 'events').read_text().splitlines() if (root / 'events').exists() else []
                if scenario in ('refused', 'moved', 'swapped', 'reviewed-cache-swapped',
                                'a231-pre-swap', 'a231-swapped'):
                    expected = ['normalized', 'restart']
                    if scenario in ('refused', 'moved', 'reviewed-cache-swapped', 'a231-pre-swap', 'a231-swapped'):
                        expected += ['browser:restore', 'timer-start']
                    expected += ['browser:notify']
                    self.assertEqual(events, expected, proc.stderr)
                    self.assertEqual((root / 'current/revision').read_text(), 'known')
                    if scenario == 'reviewed-cache-swapped':
                        self.assertIn('Verified reviewed predecessor', proc.stdout)
                    if scenario.startswith('a231-'):
                        self.assertTrue((root / 'quarantined-cache').is_dir())
                        self.assertFalse((root / 'current/__pycache__').exists())
                elif scenario == 'a231-refused':
                    self.assertEqual(events, [], proc.stderr)
                    self.assertTrue((root / 'prior/__pycache__').is_dir())
                    self.assertIn('cache-free previous Core could not be verified', proc.stderr)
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
        privileged = (Path(__file__).resolve().parents[1] / 'scripts/apply-update.sh').read_text()
        commit = privileged[privileged.index('if [[ "$healthy" -ne 1 ]]'):]
        root_fixture = r'''
set -Eeuo pipefail
healthy=1; baseline_id=''; backup_dir=$fixture/backup; core_unit_changed=0
browser_migration_receipt=$fixture/pending; prior_dir=$fixture/prior; clean_prior_dir=$fixture/clean
exec {executor_lock_fd}<>"$fixture/lock"
flock -x "$executor_lock_fd"
echo root-start >> "$fixture/events"
retention_source_verified() { return 0; }
retain_core_backup() { [[ "$scenario" != *-retention ]]; }
rm() {
    if [[ "$1" == -f ]]; then [[ "$scenario" != a231-browser-blocked ]]
    else [[ "$scenario" != a231-temp-cleanup ]]; fi
}
browser_step() { :; }
trap 'echo rollback >> "$fixture/events"; exit 71' ERR INT TERM
''' + commit
        start = updater.index('prepare_windows_notifications() {')
        preflight = updater[updater.index('defer_windows=0\n'):updater.index("echo '[2/5]")]
        self.assertLess(updater.index(preflight), updater.index("echo '[2/5]"))
        preflight = preflight.replace('/usr/bin/python3', '"$fixture/preflight-python"')
        wrapper = updater[start:].replace('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
                                          '$fixture/powershell').replace(
                                              '/mnt/c/DevStack/LocalNotifications/DevStack.Notifications.exe',
                                              '$fixture/launcher')
        harness = r'''
set -Eeuo pipefail
windows_local=1; root=$fixture; apply_args=(--expected-sha 1111111111111111111111111111111111111111)
timer_active=1
if [[ "$scenario" == inactive ]]; then timer_active=0; fi
wslpath() { printf '%s\n' "$2"; }
systemctl() {
  case "$1" in
    is-active) [[ "$timer_active" -eq 1 ]] || return 3;;
    show) echo inactive;;
    *) return 99;;
  esac
}
sudo() {
  case "$*" in
    '-n true') :;;
    'systemctl stop devstack-notifications.timer')
      echo stop >> "$fixture/events"
      [[ "$scenario" != stop-failed ]] || return 1
      timer_active=0;;
    'systemctl start devstack-notifications.timer')
      echo wrapper-start >> "$fixture/events"
      case "$scenario" in
        a231-timer-start-failed|a231-installer-failed) return 75;;
        a231-timer-inactive) return 0;;
      esac
      timer_active=1;;
    'bash scripts/apply-update.sh '*)
      printf 'root:%s\n' "$3" >> "$fixture/events"
      if [[ "$3" == --notification-timer-paused ]]; then shift 3; else shift 2; fi
      [[ "$*" == '--expected-sha 1111111111111111111111111111111111111111' ]] || return 99
      case "$scenario" in
        root-retention|a231-retention|a231-temp-cleanup|a231-browser-blocked) bash "$fixture/root-tail";;
        root-rollback) echo root-start >> "$fixture/events"; return 71;;
        root-unknown|sudo-refused|inactive|a231-refused) return 71;;
        root-ok|a231-*) echo root-start >> "$fixture/events";;
        *) return 99;;
      esac;;
    'bash scripts/enable-windows-local-notifications.sh') echo opt-in >> "$fixture/events";;
    *) return 99;;
  esac
}
'''
        paused = 'root:--notification-timer-paused'
        deferred = ['root:--expected-sha', 'root-start', 'stop', 'installer']
        windows_complete = [*deferred, 'opt-in', 'cleanup', 'wrapper-start']
        cases = {
            'invalid-source': (1, []),
            'stop-failed': (1, ['stop', 'wrapper-start']),
            'installer-failed': (1, ['stop', 'installer', 'wrapper-start']),
            'sudo-refused': (1, ['stop', 'installer', paused]),
            'root-unknown': (1, ['stop', 'installer', paused]),
            'root-rollback': (1, ['stop', 'installer', paused, 'root-start']),
            'root-ok': (0, ['stop', 'installer', paused, 'root-start', 'opt-in', 'cleanup']),
            'inactive': (1, ['installer', 'root:--expected-sha']),
            'a231-refused': (1, ['root:--expected-sha']),
            'a231-deferred': (0, windows_complete),
            'a231-retention': (0, windows_complete),
            'a231-temp-cleanup': (0, windows_complete),
            'root-retention': (0, ['stop', 'installer', paused, 'root-start', 'opt-in', 'cleanup']),
            'a231-browser-blocked': (1, ['root:--expected-sha', 'root-start']),
            'a231-timer-start-failed': (75, windows_complete),
            'a231-timer-inactive': (3, windows_complete),
            'a231-installer-failed': (42, [*deferred, 'wrapper-start']),
        }
        for scenario, (code, events) in cases.items():
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                (root / 'root-tail').write_text(root_fixture)
                preflight_python = root / 'preflight-python'
                preflight_python.write_text('#!/bin/bash\n'
                                            '[[ "$*" == "-I -S -B $fixture/scripts/devstack-baseline.py validate-update-source" ]] || exit 99\n'
                                            'echo source-preflight >> "$fixture/events"\n'
                                            '[[ "$scenario" != invalid-source ]] || exit 1\n'
                                            'if [[ "$scenario" == a231-* ]]; then echo a231-core-before-windows; fi\n')
                preflight_python.chmod(0o700)
                launcher = root / 'powershell'
                launcher.write_text('#!/bin/bash\nif [[ "$*" == *CleanupLegacy ]]; then\n'
                                    '  echo cleanup >> "$fixture/events"\nelse\n'
                                    '  echo installer >> "$fixture/events"\n'
                                    '  [[ "$scenario" != installer-failed ]] || exit 1\n'
                                    '  [[ "$scenario" != a231-installer-failed ]] || exit 42\n'
                                    '  touch "$fixture/launcher"\nfi\n')
                launcher.chmod(0o700)
                proc = subprocess.run(['/bin/bash', '-s'], input=harness + preflight + '\n' + wrapper, text=True,
                                      env={**os.environ, 'fixture': work, 'scenario': scenario},
                                      capture_output=True, timeout=5)
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertEqual((root / 'events').read_text().splitlines(), ['source-preflight', *events],
                                 proc.stderr)
                self.assertEqual('DevStack Core deployed.' in proc.stdout, code == 0)
                if scenario in ('a231-retention', 'a231-temp-cleanup', 'root-retention'):
                    self.assertIn('WARNING: The new Core is active', proc.stderr)
                    self.assertNotIn('Linux deployment failed', proc.stderr)
                    self.assertNotIn('update successful', proc.stdout)
                    self.assertNotIn('update complete', proc.stdout)
                elif scenario == 'a231-browser-blocked':
                    self.assertIn('could not retire its protected browser preparation record', proc.stderr)
                if scenario in ('a231-timer-start-failed', 'a231-timer-inactive'):
                    self.assertIn('Core is deployed, but the Windows notification timer needs to be restored.',
                                  proc.stderr)


class BaselineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backup = Path(directory.name)
        self.tree = self.backup / 'installed'
        assets = self.tree / 'public/assets'
        for path in (self.tree, assets.parent, assets, self.tree / 'daemon', self.tree / 'framework-installers'):
            self.fixture_directory(path)
        self.asset = assets / 'index-build.js'
        self.fixture_file(self.asset, b'fixture bundle')
        self.fixture_file(self.tree / 'public/index.html', b'<div id="root"></div>')
        tracked = []
        names = [*(f'installed-file-{i}' for i in range(41)),
                 'daemon/project_pilot.py', 'framework-installers/common.py']
        for name in names:
            content = name.encode()
            if name.endswith('.py'):
                content = b'# unchanged baseline code\n'
            self.fixture_file(self.tree / name, content)
            tracked.append((name, hashlib.sha256(content).digest()))
        self.enterContext(patch.object(baseline, 'BASELINE', baseline.fingerprint(tracked)))

        # Filesystem shape and bytes are real. Ownership enforcement is
        # checked separately without requiring root in the unit test.
        def protected(path, *, directory, mode=None):
            actual = path.lstat()
            kind = stat.S_ISDIR if directory else stat.S_ISREG
            if (not kind(actual.st_mode) or not directory and actual.st_nlink != 1
                    or mode is not None and stat.S_IMODE(actual.st_mode) != mode):
                raise ValueError('Unsafe baseline path')
            return actual

        self.enterContext(patch.object(baseline, 'protected', side_effect=protected))
        seal = self.backup / baseline.SEAL
        self.fixture_file(seal, (baseline.baseline_digest(self.tree) + '\n').encode(), mode=0o600)

    # Match the protected installation modes even under the updater's umask.
    def fixture_directory(self, path):
        path.mkdir(exist_ok=True)
        path.chmod(0o755)

    def fixture_file(self, path, content, *, mode=0o644):
        path.write_bytes(content)
        path.chmod(mode)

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

    def cache(self, source='daemon/project_pilot.py'):
        bytecode = Path(py_compile.compile(str(self.tree / source), doraise=True))
        bytecode.parent.chmod(0o755)
        bytecode.chmod(0o644)
        return bytecode

    def reviewed_fixture(self, release_name='CORE_702'):
        source = 'daemon/paperclip_pc01.py'
        self.fixture_file(self.tree / source, b'raise RuntimeError("cache is fixture data")\n')
        bytecode = self.cache(source)
        rendered = {'public/index.html', 'public/assets/index-build.js'}
        files, _ = baseline.protected_tree(self.tree, omit={'daemon/__pycache__'})
        self.enterContext(patch.object(baseline, release_name + '_TRACKED', baseline.fingerprint(
            (name, digest) for name, digest in files.items() if name not in rendered)))
        self.enterContext(patch.object(baseline, release_name + '_PUBLIC', baseline.fingerprint(
            (name, files[name]) for name in rendered)))
        record = self.tree / 'core-release.json'
        release = {'schema': 1, 'version': '0.2.0', 'revision': getattr(baseline, release_name),
                   'source': 'git', 'indexSha256': files['public/index.html'].hex()}
        self.fixture_file(record, json.dumps(release).encode())
        self.enterContext(patch.object(baseline, release_name + '_RECORD', hashlib.sha256(record.read_bytes()).hexdigest()))
        optional = {}
        for name, (mode, _) in getattr(baseline, release_name + '_OPTIONAL').items():
            path = self.tree / name
            self.fixture_directory(path.parent)
            self.fixture_file(path, name.encode(), mode=mode)
            optional[name] = (mode, hashlib.sha256(path.read_bytes()).hexdigest())
        self.enterContext(patch.object(baseline, release_name + '_OPTIONAL', optional))
        return record, bytecode

    def test_exact_reviewed_cached_predecessor_captures_source_and_preserves_original(self):
        record, bytecode = self.reviewed_fixture()
        before = record.stat()
        old_cache = bytecode.read_bytes()
        target = self.backup / 'source-only'
        token = baseline.capture_update(self.tree, target)
        self.assertTrue(token.startswith('reviewed-source-'))
        baseline.verify_update_source(self.tree, token)
        baseline.require_clean(target)
        self.assertTrue(os.path.samestat(before, record.stat()))
        self.assertEqual(bytecode.read_bytes(), old_cache)
        self.assertEqual((target / 'core-release.json').read_bytes(), record.read_bytes())
        for name, (mode, _) in baseline.CORE_702_OPTIONAL.items():
            self.assertEqual(stat.S_IMODE((target / name).stat().st_mode), mode)
            self.assertEqual((target / name).read_bytes(), (self.tree / name).read_bytes())
        with self.assertRaisesRegex(ValueError, 'Unsafe baseline path|supported #57 baseline'):
            baseline.baseline_digest(target)
        bytecode.touch()
        with self.assertRaisesRegex(ValueError, 'after the protected backup'):
            baseline.verify_update_source(self.tree, token)

    def test_a231_private_cache_is_verified_by_root_and_never_used_for_rollback(self):
        self.check_private_cache_rollback('CORE_A231')

    def test_e0a6_private_cache_is_verified_by_root_and_never_used_for_rollback(self):
        self.check_private_cache_rollback('CORE_E0A6')

    def check_private_cache_rollback(self, release):
        record, bytecode = self.reviewed_fixture(release)
        bytecode.parent.chmod(0o700)
        inode = record.stat()
        launcher = self.tree / baseline.RECOVERY_LAUNCHER
        launcher_before = launcher.read_bytes()
        cache_before = bytecode.read_bytes()
        old_iterdir = Path.iterdir

        def private_cache(path):
            if path == bytecode.parent:
                raise PermissionError(13, 'fixture private cache', str(path))
            return old_iterdir(path)

        with patch.object(Path, 'iterdir', private_cache):
            self.assertEqual(baseline.validate_update_source(self.tree, operator=True), 'a231-core-before-windows')
            with self.assertRaises(PermissionError):
                baseline.validate_update_source(self.tree)
        backup = self.backup / 'source-only'
        token = baseline.capture_update(self.tree, backup)
        self.assertTrue(token.startswith(baseline.CORE_A231_TOKEN))
        self.assertEqual(bytecode.read_bytes(), cache_before)
        baseline.require_clean(backup)
        self.assertEqual((backup / baseline.RECOVERY_LAUNCHER).read_bytes(), launcher_before)
        self.assertEqual(stat.S_IMODE((backup / baseline.RECOVERY_LAUNCHER).stat().st_mode), 0o755)
        prior = self.tree.with_name('offline-prior')
        self.tree.rename(prior)
        quarantine = self.backup / 'quarantine'
        clean_token = baseline.prepare_a231_rollback(prior, quarantine, token)
        baseline.verify_update_source(prior, clean_token)
        baseline.require_clean(prior)
        self.assertEqual((quarantine / '__pycache__' / bytecode.name).read_bytes(), cache_before)
        self.assertEqual(baseline.cache_stamp((prior / 'core-release.json').stat()), baseline.cache_stamp(inode))

    def test_a231_refuses_unknown_payload_or_changed_cache_before_rollback(self):
        self.check_private_cache_refusals('CORE_A231')

    def test_e0a6_refuses_unknown_payload_or_changed_cache_before_rollback(self):
        self.check_private_cache_refusals('CORE_E0A6')

    def check_private_cache_refusals(self, release):
        record, bytecode = self.reviewed_fixture(release)
        token = baseline.legacy_snapshot(self.tree)[3]
        for path in (self.asset, self.tree / 'daemon/paperclip_pc01.py', self.tree / baseline.RECOVERY_LAUNCHER):
            with self.subTest(path=path.name):
                before = path.read_bytes()
                path.write_bytes(b'changed payload')
                with self.assertRaises(ValueError):
                    baseline.legacy_snapshot(self.tree)
                path.write_bytes(before)
        original = record.read_bytes()
        record.write_bytes(original.replace(getattr(baseline, release).encode(), b'f' * 40))
        with self.assertRaisesRegex(ValueError, 'reviewed predecessor'):
            baseline.legacy_snapshot(self.tree)
        record.write_bytes(original)
        bytecode.touch()
        quarantine = self.backup / 'quarantine'
        with self.assertRaisesRegex(ValueError, 'changed before cache-free rollback'):
            baseline.prepare_a231_rollback(self.tree, quarantine, token)
        self.assertFalse(quarantine.exists())
        self.assertTrue(bytecode.exists())
        bytecode.write_bytes(b'not CPython bytecode' * 2)
        with self.assertRaisesRegex(ValueError, 'CPython cache format'):
            baseline.legacy_snapshot(self.tree)

    def test_reviewed_cache_refuses_unknown_or_modified_artifacts(self):
        record, _ = self.reviewed_fixture()
        runner = self.tree / 'paperclip-native/paperclip-runnerd'
        for path in (runner, record, self.asset, self.tree / 'daemon/paperclip_pc01.py'):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    baseline.legacy_snapshot(self.tree)
                path.write_bytes(original)
        extra = self.tree / 'unexpected/manifest.js'
        self.fixture_directory(extra.parent)
        self.fixture_file(extra, b'unclassified provider file')
        with self.assertRaisesRegex(ValueError, 'payload does not match'):
            baseline.legacy_snapshot(self.tree)
        extra.unlink()
        extra.parent.rmdir()
        original = runner.read_bytes()
        runner.unlink()
        runner.symlink_to(record)
        with self.assertRaisesRegex(ValueError, 'Unsafe baseline path'):
            baseline.legacy_snapshot(self.tree)
        runner.unlink()
        os.mkfifo(runner, 0o755)
        with self.assertRaisesRegex(ValueError, 'Unsafe baseline path'):
            baseline.legacy_snapshot(self.tree)
        runner.unlink()
        self.fixture_file(runner, original, mode=0o755)
        real_open = Path.open

        def fake_mountinfo(path, *args, **kwargs):
            if path == Path('/proc/self/mountinfo'):
                row = b'42 41 0:12 / ' + os.fsencode(self.tree / 'paperclip-native') + b' rw - tmpfs tmpfs rw\n'
                return nullcontext(iter([row]))
            return real_open(path, *args, **kwargs)

        with patch.object(Path, 'open', new=fake_mountinfo):
            with self.assertRaisesRegex(ValueError, 'Mounted entries'):
                baseline.legacy_snapshot(self.tree)

    def test_cache_free_release_record_is_checked_by_preflight_and_snapshot_verifier(self):
        record = self.tree / 'core-release.json'
        index = self.tree / 'public/index.html'
        release = {'schema': 1, 'version': '0.2.0', 'source': 'git', 'revision': 'a' * 40,
                   'indexSha256': hashlib.sha256(index.read_bytes()).hexdigest()}
        flags = SimpleNamespace(isolated=1, no_site=1)
        with (patch.object(baseline, 'INSTALLED', self.tree), patch.object(baseline.os, 'geteuid', return_value=1000),
              patch.object(baseline.sys, 'flags', flags)):
            self.fixture_file(record, json.dumps(release).encode())
            self.assertEqual(baseline.main(['validate-update-source']), 0)
            for operation in (['capture-update', 'update-12345678'], ['verify-update-source', 'clean']):
                with self.assertRaisesRegex(ValueError, 'requires root'):
                    baseline.main(operation)
            baseline.verify_update_source(self.tree, 'clean')
            invalid = ('{bad json', json.dumps(dict(release, schema=True)),
                       json.dumps(dict(release, revision='short')),
                       json.dumps(dict(release, indexSha256='0' * 64)))
            for content in invalid:
                record.write_text(content)
                with self.assertRaisesRegex(ValueError, 'Invalid installed Core|index differs'):
                    baseline.main(['validate-update-source'])
                with self.assertRaisesRegex(ValueError, 'Invalid installed Core|index differs'):
                    baseline.verify_update_source(self.tree, 'clean')
                destination = self.backup / 'invalid-backup'
                with self.assertRaises(ValueError):
                    baseline.capture_update(self.tree, destination)
                self.assertFalse(destination.exists())
            record.unlink()
            companion = self.tree / 'scripts/core-release.py'
            self.fixture_directory(companion.parent)
            self.fixture_file(companion, b'# cache-free release requires its record\n')
            with self.assertRaises(FileNotFoundError):
                baseline.main(['validate-update-source'])

    def test_reviewed_cache_free_payload_is_bound_before_copy_and_before_swap(self):
        record, bytecode = self.reviewed_fixture()
        bytecode.unlink()
        bytecode.parent.rmdir()
        target = self.backup / 'known-source'
        token = baseline.capture_update(self.tree, target)
        self.assertTrue(token.startswith('reviewed-source-'))
        baseline.verify_update_source(self.tree, token)
        self.assertEqual((target / 'core-release.json').read_bytes(), record.read_bytes())

        # A still-valid record and index cannot vouch for a changed payload.
        changed = self.tree / 'daemon/paperclip_pc01.py'
        changed.write_text('# different synthetic source bytes\n')
        baseline.read_release_record(self.tree)
        with self.assertRaisesRegex(ValueError, 'payload does not match'):
            baseline.legacy_snapshot(self.tree)
        with self.assertRaisesRegex(ValueError, 'payload does not match'):
            baseline.capture_update(self.tree, self.backup / 'unverified-source')
        self.assertFalse((self.backup / 'unverified-source').exists())
        with self.assertRaisesRegex(ValueError, 'payload does not match'):
            baseline.verify_update_source(self.tree, token)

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
            self.fixture_file(self.tree / f'session-release-{i}', b'#58 fixture')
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
