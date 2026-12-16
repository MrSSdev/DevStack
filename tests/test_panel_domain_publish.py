"""Loopback HTTPS and publication contracts for Windows Hosts inventory."""
from contextlib import contextmanager, nullcontext
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import panel_domains as panel


RELEASE = b'fixture installed Core record\n'
WITNESS = hashlib.sha256(RELEASE).hexdigest()
PRIOR = panel.ReleaseWitness(RELEASE, (1, 2, 3))
read_actual_release = panel.protected_release
PC_HEALTH = {'status': 'ok', 'deploymentMode': 'authenticated', 'deploymentExposure': 'private',
             'commit': 'f' * 40}

PC_ROUTE = panel.PaperclipRoute('f' * 40, 'b' * 64, 18321, 'c' * 64)
PC_HEADER = panel.PAPERCLIP_ROUTE_HEADER + b': ' + PC_ROUTE.witness.encode()
PC_UI_HEADER = b'x-devstack-paperclip-canonical-ui: enforced-v1'
PC_RESPONSE = ([PC_HEADER, PC_UI_HEADER], json.dumps(PC_HEALTH).encode())
PC_STOCK_RESPONSE = ([PC_HEADER], PC_RESPONSE[1])
PC_REGISTRATION = {'version': 2, 'paperclipCommit': PC_ROUTE.commit, 'serverBundleSha256': PC_ROUTE.server_bundle,
                   'backendPort': PC_ROUTE.backend_port, 'vhostSha256': PC_ROUTE.vhost_sha}
DUAL = [panel.CORE_NAME, panel.PAPERCLIP_NAME]


class PanelPublishTests(unittest.TestCase):
    def test_paperclip_can_arrive_later_and_repeat_never_rewrites(self):
        current = None
        writes = []
        locked = False
        answers = {panel.CORE_NAME: ([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')}

        @contextmanager
        def lock():
            nonlocal locked
            self.assertFalse(locked)
            locked = True
            try:
                yield
            finally:
                locked = False

        def get(_, *, release):
            self.assertEqual(release, PRIOR)
            self.assertTrue(locked)
            return current

        def put(path, data):
            nonlocal current
            self.assertTrue(locked)
            writes.append((path, data))
            current = data

        def probe(name):
            self.assertFalse(locked, 'the project operations lock may not cover HTTPS')
            return answers.get(name)

        target = Path('/var/lib/devstack/panel-domains.json')
        with (patch.object(panel, 'read_inventory_record', side_effect=lambda path: get(path, release=PRIOR)),
              patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'probe', side_effect=probe),
              patch.object(panel, 'paperclip_route', return_value=PC_ROUTE)):
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current['domains'], [panel.CORE_NAME])
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(len(writes), 1)
            # Pinned native health and the loaded proxy route are not proof
            # that the live backend enforces the canonical browser-only gate.
            answers[panel.PAPERCLIP_NAME] = PC_STOCK_RESPONSE
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current['domains'], [panel.CORE_NAME])
            self.assertEqual(len(writes), 1)
            answers[panel.PAPERCLIP_NAME] = PC_RESPONSE
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current['domains'], DUAL)
            self.assertEqual(current['paperclipRouteIdentity'], PC_ROUTE.inventory_identity)
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[-1][1]['coreReleaseSha256'], WITNESS)
            answers[panel.PAPERCLIP_NAME] = PC_STOCK_RESPONSE
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current['domains'], [panel.CORE_NAME])
            self.assertEqual(len(writes), 3)

    def test_production_publication_does_not_probe_without_protected_registration(self):
        def probe(name):
            self.assertEqual(name, panel.CORE_NAME, 'production cannot probe a guessed Paperclip port')
            return ([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')
        writes = []
        with (patch.object(panel, 'read_inventory_record', return_value=None),
              patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'paperclip_route', return_value=None),
              patch.object(panel, 'probe', side_effect=probe)):
            self.assertTrue(panel.publish(Path('/inventory'), lambda _, info: writes.append(info), nullcontext)[0])
        self.assertEqual(writes, [panel.inventory_record([panel.CORE_NAME], PRIOR)])

    def test_first_install_can_wait_for_the_new_vhost_without_retrying_commit(self):
        ready = ([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')
        writes = []
        with (patch.object(panel, 'read_inventory_record', return_value=None),
              patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'probe', side_effect=[None, ready]) as probe,
              patch.object(panel.time, 'sleep') as sleep):
            self.assertTrue(panel.publish(Path('/inventory'), lambda _, info: writes.append(info),
                                          nullcontext, core_attempts=4)[0])
        self.assertEqual(probe.call_count, 2)
        sleep.assert_called_once_with(0.25)
        self.assertEqual(len(writes), 1)

    def test_required_browser_witness_refuses_to_commit_new_site_until_trusted(self):
        previous = ([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')
        required = ([*previous[0], b'x-devstack-github-callback: private-v1'], previous[1])
        with (patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'probe', side_effect=[None, previous, required]) as probe,
              patch.object(panel.time, 'sleep')):
            self.assertIsNone(panel.verify_required_browser())
        self.assertEqual(probe.call_count, 3)
        with patch.object(panel, 'probe', return_value=previous):
            self.assertTrue(panel.confirm_core_browser(PRIOR), 'Prior release remains eligible for rollback')
        missing_core = ([b'x-devstack-github-callback: private-v1'], required[1])
        for response in (None, previous, missing_core):
            with (patch.object(panel, 'protected_release', return_value=PRIOR),
                  patch.object(panel, 'probe', return_value=response),
                  patch.object(panel.time, 'sleep')):
                with self.assertRaisesRegex(ValueError, 'Panel devstack.local nie został potwierdzony'):
                    panel.verify_required_browser()

    def test_uncertain_core_never_probes_paperclip_or_schedules_cached_rows(self):
        with (patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'probe', return_value=([b'x-devstack-core: wrong'], b'<div id="root"></div>')) as probe,
              patch.object(panel, 'read_inventory_record') as inventory):
            def unexpected(*_):
                self.fail('unexpected write/lock')
            received, _ = panel.publish(Path('/unused'), unexpected, unexpected)
            self.assertFalse(received)
            probe.assert_called_once_with(panel.CORE_NAME)
            inventory.assert_not_called()

    def test_replaced_core_prevents_writing_or_signalling(self):
        with (patch.object(panel, 'protected_release', side_effect=[PRIOR, panel.ReleaseWitness(b'replaced', (1, 4, 5))]),
              patch.object(panel, 'probe', return_value=([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')),
              patch.object(panel, 'read_inventory_record') as inventory):
            def unexpected(*_):
                self.fail('unexpected write')
            received, _ = panel.publish(Path('/unused'), unexpected, nullcontext)
            self.assertFalse(received)
            inventory.assert_not_called()

    def test_health_independently_requires_route_ui_gate_and_exact_build(self):
        for health in ({}, {**PC_HEALTH, 'deploymentMode': 'local_trusted'},
                       {**PC_HEALTH, 'deploymentExposure': 'public'},
                       {**PC_HEALTH, 'commit': 'e' * 40}, list(PC_HEALTH)):
            with self.subTest(health=health):
                self.assertFalse(panel.paperclip_healthy(
                    lambda _: (PC_RESPONSE[0], json.dumps(health).encode()), PC_ROUTE))
        for headers in ([], [PC_HEADER], [PC_UI_HEADER], [PC_HEADER, PC_HEADER, PC_UI_HEADER],
                        [PC_HEADER, PC_UI_HEADER, PC_UI_HEADER],
                        [panel.PAPERCLIP_ROUTE_HEADER + b': wrong', PC_UI_HEADER],
                        [PC_HEADER, panel.PAPERCLIP_CANONICAL_UI_HEADER + b': wrong']):
            with self.subTest(headers=headers):
                self.assertFalse(panel.paperclip_healthy(lambda _: (headers, PC_RESPONSE[1]), PC_ROUTE))
        self.assertTrue(panel.paperclip_healthy(lambda _: PC_RESPONSE, PC_ROUTE))

    def test_registration_is_fixed_protected_and_rejects_site_digest_mismatch(self):
        for bad in ({}, {**PC_REGISTRATION, 'url': 'https://other.invalid'}, {**PC_REGISTRATION, 'version': 1},
                    {**PC_REGISTRATION, 'backendPort': True}, {**PC_REGISTRATION, 'version': True},
                    {**PC_REGISTRATION, 'paperclipCommit': 'wrong'}):
            with (self.subTest(bad=bad), patch.object(panel, 'read_control_json', return_value=bad),
                  patch.object(panel, 'read_enabled_paperclip_site') as site):
                self.assertIsNone(panel.paperclip_route())
                site.assert_not_called()
        with (patch.object(panel, 'read_control_json', return_value=PC_REGISTRATION) as read,
              patch.object(panel, 'read_enabled_paperclip_site', side_effect=['e' * 64, PC_ROUTE.vhost_sha])):
            self.assertIsNone(panel.paperclip_route())
            self.assertEqual(panel.paperclip_route(), PC_ROUTE)
            read.assert_called_with(panel.PAPERCLIP_REGISTRATION)
        with (patch.object(panel, 'read_control_json', return_value=PC_REGISTRATION),
              patch.object(panel, 'read_enabled_paperclip_site', side_effect=PermissionError)):
            self.assertIsNone(panel.paperclip_route())

    def test_replaced_enrollment_under_publish_lock_keeps_core_only(self):
        core = ([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')
        writes = []
        with (patch.object(panel, 'protected_release', return_value=PRIOR),
              patch.object(panel, 'read_inventory_record', return_value=None),
              patch.object(panel, 'paperclip_route', side_effect=[PC_ROUTE, None]),
              patch.object(panel, 'probe', side_effect=[core, PC_RESPONSE])):
            self.assertTrue(panel.publish(Path('/inventory'), lambda _, record: writes.append(record), nullcontext)[0])
        self.assertEqual(writes, [panel.inventory_record([panel.CORE_NAME], PRIOR)])


class PanelUpdateTests(unittest.TestCase):
    def setUp(self):
        self.inventory = Path('/state')
        self.backup = Path('/snapshot')
        self.release = PRIOR
        self.served_release = RELEASE
        self.route = None
        self.paperclip_response = None
        self.records = {}
        self.writes = []
        self.enterContext(patch.object(panel, 'read_inventory_record', side_effect=self.records.get))
        self.enterContext(patch.object(panel, 'protected_release', side_effect=lambda: self.release))
        self.enterContext(patch.object(panel, 'probe', side_effect=self.probe))
        self.enterContext(patch.object(panel.time, 'sleep'))
        self.enterContext(patch.object(panel, 'paperclip_route', side_effect=lambda: self.route))

    def probe(self, name):
        if name == panel.PAPERCLIP_NAME:
            self.assertIsNotNone(self.route, 'never probe a guessed Paperclip browser endpoint')
            return self.paperclip_response
        self.assertEqual(name, panel.CORE_NAME)
        if self.served_release is None:
            return None
        digest = panel.release_digest(self.served_release).encode()
        return [b'x-devstack-core: ' + digest], b'<div id="root"></div>'

    def write(self, name, record):
        self.records[name] = record.copy()
        self.writes.append(name)

    def enroll_previous(self):
        self.records[self.inventory] = panel.inventory_record([panel.CORE_NAME], PRIOR)
        panel.capture_browser_update(self.inventory, self.backup, self.write)
        self.assertEqual(self.records[self.backup], self.records[self.inventory])

    def test_legacy_or_stale_inventory_does_not_opt_in_on_ordinary_update(self):
        panel.capture_browser_update(self.inventory, self.backup, self.write)
        self.records[self.inventory] = panel.inventory_record([panel.CORE_NAME], panel.ReleaseWitness(b'stale', (1, 8, 9)))
        panel.capture_browser_update(self.inventory, self.backup, self.write)
        self.assertEqual(self.writes, [])

    def test_successful_update_rewitnesses_new_release(self):
        self.enroll_previous()
        self.served_release = b'legitimate new exact release'
        self.release = panel.ReleaseWitness(self.served_release, (1, 4, 5))
        self.assertIsNone(panel.read_inventory(self.inventory))
        self.assertTrue(panel.publish(self.inventory, self.write, nullcontext)[0])
        self.assertEqual(panel.read_inventory(self.inventory), [panel.CORE_NAME])
        self.assertNotEqual(self.records[self.inventory], self.records[self.backup])
        self.assertEqual(self.writes, [self.backup, self.inventory])

    def test_update_and_rollback_reverify_the_previous_exact_dual_inventory(self):
        self.route, self.paperclip_response = PC_ROUTE, PC_RESPONSE
        self.records[self.inventory] = panel.inventory_record(DUAL, PRIOR, paperclip_identity=PC_ROUTE.inventory_identity)
        panel.capture_browser_update(self.inventory, self.backup, self.write)
        self.release = panel.ReleaseWitness(b'new Core', (1, 4, 5))
        self.served_release = self.release.content
        self.assertTrue(panel.publish(self.inventory, self.write, nullcontext)[0])
        self.assertEqual(panel.read_inventory(self.inventory), DUAL)
        self.assertEqual(self.records[self.inventory]['paperclipRouteIdentity'], PC_ROUTE.inventory_identity)
        self.release, self.served_release = PRIOR, RELEASE
        panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertEqual(self.records[self.inventory], self.records[self.backup])
        self.paperclip_response = None
        panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertEqual(self.records[self.inventory], panel.inventory_record([panel.CORE_NAME], PRIOR))

    def test_optional_route_change_or_loss_never_blocks_core_update_or_rollback(self):
        self.route, self.paperclip_response = PC_ROUTE, PC_RESPONSE
        self.records[self.inventory] = panel.inventory_record(DUAL, PRIOR, paperclip_identity=PC_ROUTE.inventory_identity)
        panel.capture_browser_update(self.inventory, self.backup, self.write)
        self.release = panel.ReleaseWitness(b'new Core', (1, 4, 5))
        self.served_release = self.release.content
        self.route = None
        self.assertTrue(panel.publish(self.inventory, self.write, nullcontext)[0])
        self.assertEqual(panel.read_inventory(self.inventory), [panel.CORE_NAME])
        self.route = panel.PaperclipRoute(PC_ROUTE.commit, PC_ROUTE.server_bundle, PC_ROUTE.backend_port, 'd' * 64)
        self.release, self.served_release = PRIOR, RELEASE
        panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertEqual(panel.read_inventory(self.inventory), [panel.CORE_NAME])

    def test_wrong_release_witness_never_replaces_prior_inventory(self):
        self.enroll_previous()
        self.release = panel.ReleaseWitness(b'unverified new exact release', (1, 4, 5))
        # Nginx responds with the old Core's genuine record, not the new one.
        self.assertFalse(panel.publish(self.inventory, self.write, nullcontext, core_attempts=4)[0])
        self.assertEqual(self.writes, [self.backup])
        self.assertEqual(self.records[self.inventory], self.records[self.backup])
        self.assertIsNone(panel.read_inventory(self.inventory))

    def test_rollback_restores_previous_only_after_live_exact_proof(self):
        self.enroll_previous()
        self.served_release = b'candidate that later rolled back'
        self.release = panel.ReleaseWitness(self.served_release, (1, 4, 5))
        self.assertTrue(panel.publish(self.inventory, self.write, nullcontext)[0])
        self.release = PRIOR
        with self.assertRaisesRegex(ValueError, 'restored'):
            panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertIsNone(panel.read_inventory(self.inventory))
        self.served_release = RELEASE
        panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertEqual(panel.read_inventory(self.inventory), [panel.CORE_NAME])
        self.assertEqual(self.records[self.inventory], self.records[self.backup])


    def test_same_sha_reinstall_cannot_replay_its_record_on_failed_rollback(self):
        self.enroll_previous()
        # The updater durably disarms the old receipt while Windows defers.
        self.records.pop(self.inventory)
        self.release = panel.ReleaseWitness(RELEASE, (1, 4, 5))
        self.assertTrue(panel.publish(self.inventory, self.write, nullcontext)[0])
        self.assertEqual(self.records[self.inventory]['coreReleaseSha256'],
                         self.records[self.backup]['coreReleaseSha256'])
        self.assertNotEqual(self.records[self.inventory]['coreReleaseIdentity'],
                            self.records[self.backup]['coreReleaseIdentity'])

        self.release = PRIOR
        self.served_release = None
        self.assertIsNone(panel.read_inventory(self.inventory))
        with self.assertRaisesRegex(ValueError, 'restored'):
            panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertIsNone(panel.read_inventory(self.inventory))
        self.served_release = RELEASE
        panel.restore_browser_update(self.inventory, self.backup, self.write, nullcontext)
        self.assertEqual(panel.read_inventory(self.inventory), [panel.CORE_NAME])

    def test_cleanup_keeps_other_generation_even_when_release_bytes_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / 'panel-domains.json'
            receipt.write_text('immutable prior receipt fixture')
            self.records[receipt] = panel.inventory_record([panel.CORE_NAME], PRIOR)
            candidate = panel.ReleaseWitness(RELEASE, (1, 4, 5))
            candidate_identity = panel.publication_identity(candidate)
            syncs = []

            # A different live installation does not confer permission to discard a receipt.
            with self.assertRaisesRegex(ValueError, 'before.*discarded'):
                panel.discard_browser_update(receipt, candidate_identity, nullcontext, syncs.append)
            # Even with the candidate installed, the previous receipt is not its receipt.
            self.release = candidate
            panel.discard_browser_update(receipt, candidate_identity, nullcontext, syncs.append)
            self.assertEqual(receipt.read_text(), 'immutable prior receipt fixture')
            self.assertEqual(syncs, [])

            # A reproduced late failure withdraws the exact published receipt only.
            self.records[receipt] = panel.inventory_record([panel.CORE_NAME], candidate)
            panel.discard_browser_update(receipt, candidate_identity, nullcontext, syncs.append)
            self.assertFalse(receipt.exists())
            self.assertEqual(syncs, [receipt])
            self.records.pop(receipt)
            with patch.object(panel, 'protected_release', side_effect=FileNotFoundError):
                panel.capture_browser_update(receipt, self.backup, self.write)
            self.assertEqual(self.writes, [])

    def test_exact_published_dual_receipt_is_discarded_without_losing_prior_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / 'panel-domains.json'
            receipt.write_text('disposable dual receipt')
            self.release = panel.ReleaseWitness(RELEASE, (1, 4, 5))
            names = [panel.CORE_NAME, panel.PAPERCLIP_NAME]
            self.records[receipt] = panel.inventory_record(
                names, self.release, paperclip_identity=PC_ROUTE.inventory_identity)
            prior = panel.inventory_record(names, PRIOR, paperclip_identity=PC_ROUTE.inventory_identity)
            self.records[self.backup] = prior
            syncs = []
            panel.discard_browser_update(receipt, panel.publication_identity(self.release), nullcontext, syncs.append)
            self.assertFalse(receipt.exists())
            self.assertEqual(syncs, [receipt])
            self.assertEqual(self.records[self.backup], prior)

    def test_wrong_attempt_identity_refuses_publication_even_for_same_release_bytes(self):
        self.release = panel.ReleaseWitness(RELEASE, (1, 4, 5))
        earlier = panel.publication_identity(PRIOR)
        with patch.object(panel, 'probe') as probe:
            verified, _ = panel.publish(self.inventory, self.write, nullcontext, expected_attempt=earlier)
        self.assertFalse(verified)
        self.assertEqual(self.writes, [])
        probe.assert_not_called()

    def test_short_project_lock_retries_only_acquisition(self):
        misses = [True, True, False]
        entered = []
        @contextmanager
        def factory():
            busy = misses.pop(0)
            if busy:
                raise BlockingIOError
            yield
        with self.assertRaises(BlockingIOError):
            with panel.browser_commit_lock(factory):
                entered.append(True)
                raise BlockingIOError
        self.assertEqual(entered, [True])
        self.assertEqual(misses, [])


    def test_release_file_identity_distinguishes_same_bytes_and_survives_directory_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            live = directory / 'installed'
            previous = directory / 'previous'
            successor = directory / 'successor'
            live.mkdir()
            successor.mkdir()
            target = live / 'core-release.json'
            target.write_bytes(RELEASE)
            (successor / target.name).write_bytes(RELEASE)
            with (patch.object(panel, 'RELEASE', target),
                  patch.object(panel, 'protected_parents'),
                  patch.object(panel, 'protected_control')):
                original = read_actual_release()
                live.rename(previous)
                successor.rename(live)
                new = read_actual_release()
                self.assertEqual(new.content, original.content)
                self.assertNotEqual(new.identity, original.identity)
                live.rename(successor)
                previous.rename(live)
                self.assertEqual(read_actual_release(), original)


    def test_before_first_rename_rollback_releases_project_lock_but_defers_hosts(self):
        updater = Path(__file__).resolve().parents[1] / 'scripts/apply-update.sh'
        content = updater.read_text()
        start = content.index('rollback() {')
        stop = content.index("trap 'rollback ", start)
        identity = content[content.index('payload_identity() {'):start]
        rollback = content[start:stop].replace('/opt/devstack', '$scratch/installed')
        setup = r"""
set -Eeuo pipefail
scratch="$1"
stage_dir="$scratch/stage"
mkdir "$stage_dir" "$scratch/installed"
touch "$scratch/installed/previous"
prior_dir="$scratch/not-moved"
clean_prior_dir="$scratch/no-clean-copy"
backup_dir="$scratch/backups"
baseline_tool="$scratch/verify.py"
source_snapshot=fixture-source
payload_before_rename="$(payload_identity "$scratch/installed")"
staged_payload_before_rename="$(payload_identity "$stage_dir")"
next_unit_digest=''
old_moved=1
helper_stopped=1
browser_disarm_started=1
core_unit_changed=0
notice_units_created=0
notice_timer_was_active=0
unit_tmp=''
baseline_id=''
exec {executor_lock_fd}<>"$scratch/executor"
exec {project_lock_fd}<>"$scratch/project"
flock -x "$executor_lock_fd"
flock -x "$project_lock_fd"

require_project_is_free() { flock -x -n "$scratch/project" true; }
require_executor_is_held() { ! flock -x -n "$scratch/executor" true; }
restart_helper() {
  [[ -f "$scratch/source-verified" ]] && require_executor_is_held && require_project_is_free && echo restarted
}
restore_native_socket() { :; }
systemctl() { [[ "$*" == 'reload php8.5-fpm' ]]; }
browser_step() {
  case "$2" in
    restore)
      require_executor_is_held && require_project_is_free && echo restored
      ;;
    notify)
      flock -x -n "$scratch/executor" true &&
        require_project_is_free && echo notified
      ;;
    *)
      echo "unexpected phase $2" >&2
      return 1
      ;;
  esac
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'verify.py').write_text(
                'import sys\nfrom pathlib import Path\n'
                'assert sys.argv[1:] == ["verify-update-source", "fixture-source"]\n'
                'root = Path(__file__).parent\n'
                'assert (root / "installed/previous").is_file()\n'
                '(root / "source-verified").touch()\n'
            )
            result = subprocess.run(['bash', '-s', '--', tmp],
                                    input=identity + setup + rollback + '\nrollback 9\n',
                                    text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['restarted', 'restored', 'notified'])


class PanelTlsTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('openssl') and Path('/usr/bin/curl').exists(), 'requires openssl and curl')
    def test_verified_loopback_tls_sni_and_exact_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            leaf, key = directory / 'devstack.crt', directory / 'devstack.key'
            subprocess.run(
                ['openssl', 'req', '-new', '-x509', '-nodes', '-days', '1',
                 '-subj', '/CN=devstack.local', '-addext', 'subjectAltName=DNS:devstack.local',
                 '-keyout', str(key), '-out', str(leaf)],
                capture_output=True, check=True, timeout=10,
            )

            class FixtureHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path != '/':
                        self.send_error(404)
                        return
                    body = b'<div id="root"></div>'
                    self.send_response(200)
                    self.send_header('X-DevStack-Core', WITNESS)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *_):
                    pass

            class FixtureServer(ThreadingHTTPServer):
                def handle_error(self, request, address):
                    # Curl can close during the expected wrong-host TLS rejection.
                    if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
                        super().handle_error(request, address)

            with FixtureServer(('127.0.0.1', 0), FixtureHandler) as server:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(leaf, key)
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    with patch.object(panel, 'CA', leaf), patch.object(panel, 'HTTPS_PORT', server.server_port):
                        self.assertTrue(panel.core_healthy(panel.probe, RELEASE))
                        self.assertFalse(panel.core_healthy(panel.probe, b'wrong installed Core'))
                        # Same listening address/test CA is not enough: SNI/cert must match.
                        self.assertIsNone(panel.probe(panel.PAPERCLIP_NAME))
                finally:
                    server.shutdown()
                    worker.join(3)


    @unittest.skipUnless(shutil.which('openssl') and Path('/usr/bin/curl').exists(), 'requires openssl and curl')
    def test_paperclip_uses_real_tls_and_requires_both_independent_witnesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            leaf, key = directory / 'fixture.crt', directory / 'fixture.key'
            subprocess.run(
                ['openssl', 'req', '-new', '-x509', '-nodes', '-days', '1',
                 '-subj', '/CN=paperclip.local', '-addext', 'subjectAltName=DNS:paperclip.local',
                 '-keyout', str(key), '-out', str(leaf)],
                capture_output=True, check=True, timeout=10,
            )

            class FixtureHandler(BaseHTTPRequestHandler):
                witness = PC_ROUTE.witness
                canonical_ui = False

                def do_GET(self):
                    if self.path != '/api/health':
                        self.send_error(404)
                        return
                    body = PC_RESPONSE[1]
                    self.send_response(200)
                    self.send_header('X-DevStack-Paperclip-Route', type(self).witness)
                    if type(self).canonical_ui:
                        self.send_header('X-DevStack-Paperclip-Canonical-UI', 'enforced-v1')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *_):
                    pass

            with ThreadingHTTPServer(('127.0.0.1', 0), FixtureHandler) as server:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(leaf, key)
                server.socket = context.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    with patch.object(panel, 'CA', leaf), patch.object(panel, 'HTTPS_PORT', server.server_port):
                        self.assertFalse(panel.paperclip_healthy(panel.probe, PC_ROUTE))
                        FixtureHandler.canonical_ui = True
                        self.assertTrue(panel.paperclip_healthy(panel.probe, PC_ROUTE))
                        FixtureHandler.witness = 'd' * 64
                        self.assertFalse(panel.paperclip_healthy(panel.probe, PC_ROUTE))
                finally:
                    server.shutdown()
                    worker.join(3)


if __name__ == '__main__':
    unittest.main()
