"""Run the browser provisioning shell flow against disposable files/services."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_HELPER = ROOT / 'scripts/install-browser-local.sh'


class BrowserMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trace = self.root / 'calls'
        self.backup = self.root / 'var/backups/devstack/update-Abc12Def'
        self.receipt = self.backup / 'browser-local.pending'
        self.certs = self.root / 'etc/devstack/certs'
        self.ca = self.root / 'var/lib/devstack/ca'
        self.sites = self.root / 'etc/nginx/sites-available'
        self.links = self.root / 'etc/nginx/sites-enabled'
        self.core = self.root / 'opt/devstack/scripts'
        self.bin = self.root / 'bin'
        for directory in (self.backup, self.certs, self.ca, self.sites, self.links, self.core, self.bin):
            directory.mkdir(parents=True, mode=0o700)
        self.files = [self.certs / 'devstack.local.pem', self.certs / 'devstack.local-key.pem',
                      self.sites / 'devstack-browser-local.conf', self.links / 'devstack-browser-local.conf']
        self.prior_files = {
            self.ca / 'rootCA.pem': b'disposable existing CA\n',
            self.ca / 'rootCA-key.pem': b'disposable existing CA key\n',
            self.certs / 'devstack.pem': b'unchanged private legacy leaf\n',
            self.certs / 'devstack-key.pem': b'unchanged private legacy key\n',
            self.sites / 'devstack-manager.conf': b'unchanged private legacy vhost\n',
        }
        for path, data in self.prior_files.items():
            path.write_bytes(data)
        (self.ca / 'rootCA-key.pem').chmod(0o600)
        template = self.core / 'devstack-browser-local-nginx.conf'
        template.write_text('disposable browser site\n')
        # Mirror the installed package mode regardless of the CI runner's umask.
        template.chmod(0o644)

        self.exe('mkcert', '''
[[ "$CAROOT" == "$EXPECTED_CA" && "$1" == -cert-file && "$3" == -key-file && "$5" == devstack.local ]]
printf 'disposable browser leaf\\n' > "$2"
printf 'disposable browser key\\n' > "$4"
echo mint >> "$TRACE"
''')
        self.exe('nginx', '''
[[ "$*" == '-t' ]]
echo check >> "$TRACE"
if [[ "${NGINX_CONFLICT:-0}" == 1 ]]; then
    echo 'nginx: [warn] conflicting server name "devstack.local" on 127.0.0.1:443, ignored' >&2
fi
''')
        self.exe('systemctl', '''
[[ "$*" == 'reload nginx' ]]
echo reload >> "$TRACE"
[[ "${RELOAD_FAIL:-0}" == 0 ]]
''')
        self.exe('witness', '''
[[ "$1" == -I && "$2" == -B && "$3" == -c && "$4" == *verify_required_browser* ]]
echo witness >> "$TRACE"
[[ "${HTTPS_WITNESS_FAIL:-0}" == 0 ]]
''')

        # Bind the real script to a disposable directory and current test UID.
        # Test doubles model the cert/daemon commands; private-file hashing,
        # record lifecycle, branch conditions, and deletion use the real shell.
        script = PRODUCTION_HELPER.read_text()
        for prefix in ('/opt/devstack', '/etc/devstack', '/etc/nginx', '/var/lib/devstack', '/var/backups'):
            script = script.replace(prefix, str(self.root) + prefix)
        uid = str(os.getuid())
        script = script.replace('"$EUID" -ne 0', '"$EUID" -ne ' + uid)
        script = script.replace(' == 0 &&', ' == ' + uid + ' &&')
        script = script.replace(' == 0 ]]', ' == ' + uid + ' ]]')
        script = script.replace("'0 600 1'", f"'{uid} 600 1'").replace("'0 1'", f"'{uid} 1'")
        script = script.replace('"0 $mode 1"', f'"{uid} $mode 1"')
        script = script.replace("$(stat -c '%u' -- \"$enabled\")\" == 0",
                                "$(stat -c '%u' -- \"$enabled\")\" == " + uid)
        script = script.replace(' -o root -g root', '')
        script = script.replace('/usr/bin/python3', str(self.bin / 'witness'))
        self.helper = self.core / PRODUCTION_HELPER.name
        self.helper.write_text(script)

    def exe(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/bash\nset -euo pipefail\n' + body)
        path.chmod(0o700)

    def phase(self, mode, **environment):
        return subprocess.run(['bash', str(self.helper), mode, str(self.backup)],
                              env={**os.environ, 'PATH': str(self.bin) + ':/usr/bin:/bin',
                                   'TRACE': str(self.trace), 'EXPECTED_CA': str(self.ca), **environment},
                              check=False, text=True, capture_output=True, timeout=5)

    def assert_prior_untouched(self):
        for path, data in self.prior_files.items():
            self.assertEqual(path.read_bytes(), data, str(path))

    def previous_browser(self):
        template = self.core / 'devstack-browser-local-nginx.conf'
        current = (ROOT / 'scripts' / template.name).read_text()
        start = current.index('    # Keep the one-time registration')
        stop = current.index('    location /assets/', start)
        previous = (current[:start] + current[stop:]).replace(
            '        fastcgi_param DEVSTACK_GITHUB_CALLBACK_PRIVATE 1;\n', '')
        template.write_text(previous)
        result = self.phase('--prepare-update')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.receipt.unlink()
        self.trace.unlink()
        (self.backup / 'panel-domains.before.json').write_text('{}')
        template.write_text(current)
        return previous, current

    def test_exact_vhost_upgrade_and_rollback_preserve_certificates_and_link(self):
        previous, current = self.previous_browser()
        retained = [self.files[index] for index in (0, 1, 3)]
        identities = [path.lstat().st_ino for path in retained]
        result = self.phase('--prepare-update')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files[2].read_text(), current)
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.trace.read_text().splitlines(), ['check', 'reload', 'witness'])
        result = self.phase('--rollback-update')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.files[2].read_text(), previous)
        self.assertEqual(identities, [path.lstat().st_ino for path in retained])
        self.assert_prior_untouched()

    def test_failed_upgrade_witness_restores_exact_previous_site(self):
        previous, _ = self.previous_browser()
        failed = self.phase('--prepare-update', HTTPS_WITNESS_FAIL='1')
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.files[2].read_text(), previous)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.trace.read_text().splitlines(), ['check', 'reload', 'witness', 'check', 'reload'])

    def test_retry_rollback_after_failed_reload_reuses_only_its_restored_vhost(self):
        previous, _ = self.previous_browser()
        self.assertEqual(self.phase('--prepare-update').returncode, 0)
        site = self.files[2]
        self.assertNotEqual(self.phase('--rollback-update', RELOAD_FAIL='1').returncode, 0)
        self.assertEqual(site.read_text(), previous)
        restored = site.stat()
        self.assertTrue(self.receipt.exists())
        retry = self.phase('--rollback-update')
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue(os.path.samestat(restored, site.stat()))
        self.assertEqual(self.trace.read_text().splitlines()[-4:], ['check', 'reload', 'check', 'reload'])
        self.assertFalse(self.receipt.exists())
        self.assert_prior_untouched()

    def test_retry_rollback_refuses_identical_replacement_after_failed_reload(self):
        previous, _ = self.previous_browser()
        self.assertEqual(self.phase('--prepare-update').returncode, 0)
        self.assertNotEqual(self.phase('--rollback-update', RELOAD_FAIL='1').returncode, 0)
        site = self.files[2]
        foreign = site.with_name('foreign')
        foreign.write_text(previous)
        foreign.chmod(0o644)
        foreign.replace(site)
        before = site.stat()
        self.trace.unlink()
        self.assertNotEqual(self.phase('--rollback-update').returncode, 0)
        self.assertTrue(os.path.samestat(before, site.stat()))
        self.assertTrue(self.receipt.exists())
        self.assertFalse(self.trace.exists())
        self.assert_prior_untouched()

    def test_template_upgrade_rejects_changes_before_and_after_publication(self):
        previous, current = self.previous_browser()
        site = self.files[2]
        site.write_text(previous + '# customized\n')
        self.assertEqual(self.phase('--prepare-update').returncode, 3)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(site.read_text(), previous + '# customized\n')
        site.write_text(previous)
        self.assertEqual(self.phase('--prepare-update').returncode, 0)
        foreign = site.with_name('foreign')
        foreign.write_text(current)
        foreign.chmod(0o644)
        foreign.replace(site)
        self.assertNotEqual(self.phase('--rollback-update').returncode, 0)
        self.assertTrue(self.receipt.exists())
        self.assertEqual(site.read_text(), current)
        self.assert_prior_untouched()

    def test_previously_published_missing_site_is_never_recreated(self):
        (self.backup / 'panel-domains.before.json').write_text('{}')
        self.assertNotEqual(self.phase('--prepare-update').returncode, 0)
        self.assertFalse(self.trace.exists())
        self.assertFalse(self.receipt.exists())

    def test_prepare_uses_existing_ca_and_rolls_back_only_owned_site(self):
        result = self.phase('--prepare-update')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), ['mint', 'check', 'reload', 'witness'])
        self.assertTrue(all(path.exists() for path in self.files))
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assert_prior_untouched()
        result = self.phase('--rollback-update')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(path.exists() or path.is_symlink() for path in self.files))
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.trace.read_text().splitlines()[-2:], ['check', 'reload'])
        self.assert_prior_untouched()

    def test_managed_site_without_receipt_is_reused_only_after_a_new_trusted_witness(self):
        first = self.phase('--prepare-update')
        self.assertEqual(first.returncode, 0, first.stderr)
        self.receipt.unlink()
        self.trace.unlink()
        old_identities = [path.lstat().st_ino for path in self.files]
        # An existing certificate or config alone cannot publish the panel.
        denied = self.phase('--prepare-update', HTTPS_WITNESS_FAIL='1')
        self.assertEqual(denied.returncode, 1, denied.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), ['witness'])
        self.assertFalse(self.receipt.exists())
        self.trace.unlink()
        accepted = self.phase('--prepare-update')
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), ['witness'])
        self.assertEqual([path.lstat().st_ino for path in self.files], old_identities)
        self.assertFalse(self.receipt.exists())
        self.assert_prior_untouched()

    def test_foreign_file_is_not_replaced_or_adopted(self):
        self.files[0].write_bytes(b'foreign browser leaf')
        result = self.phase('--prepare-update')
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(self.files[0].read_bytes(), b'foreign browser leaf')
        self.assertFalse(self.receipt.exists())
        self.assertFalse(self.trace.exists())
        self.assert_prior_untouched()

    def test_tool_error_cannot_masquerade_as_foreign_vhost_skip(self):
        self.exe('mkcert', 'exit 3\n')
        result = self.phase('--prepare-update')
        self.assertEqual(result.returncode, 1)
        self.assertFalse(any(path.exists() for path in self.files))
        self.assertFalse(self.receipt.exists())
        self.assert_prior_untouched()

    def test_changed_artifact_prevents_any_rollback_deletion(self):
        ready = self.phase('--prepare-update')
        self.assertEqual(ready.returncode, 0, ready.stderr)
        self.files[2].write_bytes(b'operator modified this vhost')
        result = self.phase('--rollback-update')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('artifact changed', result.stderr)
        self.assertTrue(all(path.exists() for path in self.files))
        self.assertTrue(self.receipt.exists())
        self.assert_prior_untouched()

    def test_missing_live_witness_unloads_owned_site_without_publication(self):
        result = self.phase('--prepare-update', HTTPS_WITNESS_FAIL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(path.exists() or path.is_symlink() for path in self.files))
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.trace.read_text().splitlines(), ['mint', 'check', 'reload', 'witness', 'check', 'reload'])
        self.assert_prior_untouched()

    def test_nginx_name_collision_never_loads_our_vhost(self):
        result = self.phase('--prepare-update', NGINX_CONFLICT='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('existing Nginx vhost claims', result.stderr)
        self.assertFalse(any(path.exists() or path.is_symlink() for path in self.files))
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.trace.read_text().splitlines(), ['mint', 'check'])
        self.assert_prior_untouched()

    def test_racer_with_identical_bytes_is_never_overwritten_or_removed(self):
        self.exe('ln', '''
if [[ "$#" -eq 5 && "$1" == -P && "$5" == "$RACE_TARGET" ]]; then
    # Another administrator wins the name just before the no-replace link.
    # Its bytes intentionally match: only exact ownership distinguishes it.
    cp -- "$4" "$5"
fi
exec /usr/bin/ln "$@"
''')
        result = self.phase('--prepare-update', RACE_TARGET=str(self.files[2]))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.files[0].exists())
        self.assertFalse(self.files[1].exists())
        self.assertEqual(self.files[2].read_text(), 'disposable browser site\n')
        self.assertFalse(self.files[3].exists())
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.trace.read_text().splitlines(), ['mint'])
        self.assert_prior_untouched()

    def test_same_content_replacement_is_not_this_updates_artifact(self):
        ready = self.phase('--prepare-update')
        self.assertEqual(ready.returncode, 0, ready.stderr)
        previous_file = self.files[2]
        replacement = previous_file.with_name('foreign')
        replacement.write_bytes(previous_file.read_bytes())
        replacement.replace(previous_file)
        result = self.phase('--rollback-update')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('artifact changed', result.stderr)
        self.assertTrue(all(path.exists() for path in self.files))
        self.assertTrue(self.receipt.exists())
        self.assert_prior_untouched()

    def test_after_publication_rollback_removes_migration_before_restoring_core(self):
        self.exercise_late_browser_rollback(reuse=False)

    def test_after_publication_rollback_preserves_reused_site_without_pending_record(self):
        self.exercise_late_browser_rollback(reuse=True)

    def exercise_late_browser_rollback(self, *, reuse):
        ready = self.phase('--prepare-update')
        self.assertEqual(ready.returncode, 0, ready.stderr)
        old_identities = [path.lstat().st_ino for path in self.files]
        if reuse:
            self.receipt.unlink()
            self.trace.unlink()
            ready = self.phase('--prepare-update')
            self.assertEqual(ready.returncode, 0, ready.stderr)
            self.assertFalse(self.receipt.exists())
        installed = self.core.parent
        self.inventory = self.root / 'var/lib/devstack/panel-domains.json'
        updater = (ROOT / 'scripts/apply-update.sh').read_text()
        start = updater.index('rollback() {')
        stop = updater.index("trap 'rollback ", start)
        identity = updater[updater.index('payload_identity() {'):start]
        rollback = updater[start:stop].replace('/opt/devstack', str(installed))
        publication = updater[updater.index('  browser_publication_release="$(browser_step'):
                              updater.index("\nfi", updater.index('  browser_publication_release="$(browser_step'))]
        publication = publication.replace('/opt/devstack', str(installed))
        health_gate = updater[updater.index('healthy=0\nfor attempt'):
                              updater.index('# The release/services and browser decision are now committed.')]
        self.exe('systemctl', '''
case "$*" in
    'reload nginx') echo rollback-nginx >> "$TRACE" ;;
    'stop devstackd') echo stop-helper >> "$TRACE" ;;
    'reload php8.5-fpm') echo reload-php >> "$TRACE" ;;
    *) exit 1 ;;
esac
''')
        setup = r"""
set -Eeuo pipefail
scratch="$ROOT"
old_moved=1
helper_stopped=0
browser_disarm_started=0
notice_units_created=0
notice_timer_was_active=0
core_unit_changed=0
unit_tmp=''
baseline_id=''
backup_dir="$BACKUP"
browser_migration_receipt="$backup_dir/browser-local.pending"
stage_dir="$scratch/stage"
prior_dir="$scratch/old-core"
clean_prior_dir="$scratch/no-clean-copy"
mkdir "$prior_dir"
touch "$prior_dir/previous"
payload_before_rename="$(payload_identity "$prior_dir")"
staged_payload_before_rename="$(payload_identity "$INSTALLED")"
next_unit_digest=''
exec {executor_lock_fd}<>"$scratch/executor"
exec {project_lock_fd}<>"$scratch/project"
flock -x "$executor_lock_fd"
flock -x "$project_lock_fd"
expected_site_state() {
    if [[ "$REUSE" == 1 ]]; then [[ -e "$RETIRED_SITE" ]]; else [[ ! -e "$RETIRED_SITE" ]]; fi
}
restart_helper() {
    [[ -f "$INSTALLED/previous" && ! -e "$INVENTORY" ]] && expected_site_state || return 1
    echo restart-helper >> "$TRACE"
}
restore_native_socket() { echo restore-native >> "$TRACE"; }
dashboard_healthy() { return 1; }
sleep() { :; }
browser_step() {
    case "$2" in
      candidate-release)
        [[ ! -e "$INVENTORY" ]] || return 1
        printf '%s\n' disposable-this-attempt
        ;;
      publish)
        [[ "$3" == disposable-this-attempt ]] || return 1
        printf '%s\n' "$3" > "$INVENTORY"
        echo published >> "$TRACE"
        ;;
      discard-candidate)
        [[ ! -e "$INSTALLED/previous" && "$3" == "$(cat "$INVENTORY")" ]] || return 1
        if flock -x -n "$scratch/executor" true; then return 1; fi
        rm -- "$INVENTORY"
        echo discard-candidate >> "$TRACE"
        ;;
      notify)
        [[ -f "$INSTALLED/previous" && ! -e "$INVENTORY" ]] && expected_site_state || return 1
        flock -x -n "$scratch/executor" true || return 1
        echo notify >> "$TRACE"
        ;;
      *) return 1 ;;
    esac
}
"""
        scenario = identity + setup + rollback + "\ntrap 'rollback \"$?\"' ERR\n" + publication + '\n' + health_gate
        result = subprocess.run(['bash', '-s'], input=scenario,
                                env={**os.environ, 'PATH': str(self.bin) + ':/usr/bin:/bin',
                                     'ROOT': str(self.root), 'BACKUP': str(self.backup),
                                     'TRACE': str(self.trace), 'INSTALLED': str(installed),
                                     'RETIRED_SITE': str(self.files[2]), 'INVENTORY': str(self.inventory),
                                     'REUSE': '1' if reuse else '0'},
                                check=False, text=True, capture_output=True, timeout=7)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('Dashboard health check failed after deployment.', result.stderr)
        self.assertNotIn('could not', result.stderr.lower())
        expected = ['published', 'discard-candidate']
        if not reuse:
            expected += ['check', 'rollback-nginx']
        expected += ['stop-helper', 'restart-helper', 'reload-php', 'restore-native', 'notify']
        self.assertEqual(self.trace.read_text().splitlines()[-len(expected):], expected)
        self.assertFalse(self.inventory.exists())
        self.assertFalse(self.receipt.exists())
        self.assertFalse((installed / 'core-release.json').exists(), 'historical Core has no release witness')
        if reuse:
            self.assertEqual([path.lstat().st_ino for path in self.files], old_identities)
        else:
            self.assertFalse(any(path.exists() for path in self.files))
        self.assert_prior_untouched()

    def test_prior_installed_helper_can_capture_and_restore_without_new_attempt_symbols(self):
        installed = self.core.parent
        daemon = installed / 'daemon'
        daemon.mkdir()
        (daemon / 'devstackd.py').write_text('sync_parent = write_json_atomic = lambda *args: None\n')
        (daemon / 'project_pilot.py').write_text('registry_lock = lambda **kwargs: None\n')
        (daemon / 'panel_domains.py').write_text(
            'browser_commit_lock = publish = read_inventory_record = lambda *args: None\n'
            'def capture_browser_update(path, backup, write): print("capture", path, backup)\n'
            'def restore_browser_update(path, backup, write, lock): print("restore", path, backup)\n')
        updater = (ROOT / 'scripts/apply-update.sh').read_text()
        start = updater.index('browser_step() {')
        stop = updater.index('\nrollback() {', start)
        invocation = f'browser_step "{installed}" "$1"\n'
        env = {**os.environ, 'browser_inventory': str(self.root / 'inventory'),
               'browser_backup': str(self.backup / 'inventory')}
        for mode in ('capture', 'restore'):
            with self.subTest(mode=mode):
                result = subprocess.run(['bash', '-es', '--', mode], env=env,
                                        input=updater[start:stop] + invocation, text=True,
                                        capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.startswith(mode + ' '), result.stdout)

    def test_receipt_is_retired_only_after_rollback_disabled(self):
        updater = (ROOT / 'scripts/apply-update.sh').read_text()
        start = updater.index('# The release/services and browser decision are now committed.')
        stop = updater.index('if [[ -n "$baseline_id" ]]; then', start)
        finish = updater[start:stop]
        setup = r"""
set -Eeuo pipefail
trap 'echo rollback' ERR INT TERM
scratch="$ROOT"
baseline_id=''
retention_source_verified() { return 0; }
retain_core_backup() { [[ ! -e "$browser_migration_receipt" ]] && ! flock -n "$scratch/executor" true; }
browser_migration_receipt="$scratch/pending"
prior_dir="$scratch/previous"
clean_prior_dir="$scratch/old-copy"
touch "$browser_migration_receipt"
exec {executor_lock_fd}<>"$scratch/executor"
flock -x "$executor_lock_fd"
rm() {
    case "$(trap -p ERR INT TERM)" in
        ''|"trap -- '' SIGINT") command rm "$@" ;;
        *) return 1 ;;
    esac
}
browser_step() {
    [[ "$2" == notify && ! -e "$browser_migration_receipt" ]] || return 1
    flock -x -n "$scratch/executor" true || return 1
    echo notify
}
"""
        # A Bash process started asynchronously can inherit SIGINT ignored.
        # Resetting traps must remove the rollback handler in either case.
        for disposition in ('default', 'ignore'):
            with self.subTest(sigint=disposition):
                result = subprocess.run(['env', '--default-signal=TERM', f'--{disposition}-signal=INT', 'bash', '-s'],
                                        input=setup + finish, env={**os.environ, 'ROOT': str(self.root)},
                                        check=False, text=True, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'notify')


if __name__ == '__main__':
    unittest.main()
