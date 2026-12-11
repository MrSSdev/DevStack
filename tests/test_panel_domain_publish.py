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
PC_HEALTH = {'status': 'ok', 'deploymentMode': 'authenticated', 'deploymentExposure': 'private',
             'commit': 'f' * 40}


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
            self.assertEqual(release, RELEASE)
            self.assertTrue(locked)
            return current

        def put(path, data):
            nonlocal current
            self.assertTrue(locked)
            writes.append((path, data))
            current = data['domains']

        def probe(name):
            self.assertFalse(locked, 'the project operations lock may not cover HTTPS')
            return answers.get(name)

        target = Path('/var/lib/devstack/panel-domains.json')
        with (patch.object(panel, 'read_inventory', side_effect=get),
              patch.object(panel, 'protected_release', return_value=RELEASE),
              patch.object(panel, 'probe', side_effect=probe)):
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current, [panel.CORE_NAME])
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(len(writes), 1)
            answers[panel.PAPERCLIP_NAME] = ([], json.dumps(PC_HEALTH).encode())
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(current, [panel.CORE_NAME, panel.PAPERCLIP_NAME])
            self.assertTrue(panel.publish(target, put, lock)[0])
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[-1][1]['coreReleaseSha256'], WITNESS)

    def test_uncertain_core_never_probes_paperclip_or_schedules_cached_rows(self):
        with (patch.object(panel, 'protected_release', return_value=RELEASE),
              patch.object(panel, 'probe', return_value=([b'x-devstack-core: wrong'], b'<div id="root"></div>')) as probe,
              patch.object(panel, 'read_inventory', return_value=[panel.CORE_NAME, panel.PAPERCLIP_NAME]) as inventory):
            def unexpected(*_):
                self.fail('unexpected write/lock')
            received, _ = panel.publish(Path('/unused'), unexpected, unexpected)
            self.assertFalse(received)
            probe.assert_called_once_with(panel.CORE_NAME)
            inventory.assert_not_called()

    def test_replaced_core_prevents_writing_or_signalling(self):
        with (patch.object(panel, 'protected_release', side_effect=[RELEASE, b'replaced']),
              patch.object(panel, 'probe', return_value=([b'x-devstack-core: ' + WITNESS.encode()], b'<div id="root"></div>')),
              patch.object(panel, 'read_inventory') as inventory):
            def unexpected(*_):
                self.fail('unexpected write')
            received, _ = panel.publish(Path('/unused'), unexpected, nullcontext)
            self.assertFalse(received)
            inventory.assert_not_called()

    def test_paperclip_health_must_be_authenticated_private_and_pinned_format(self):
        for health in ({}, {**PC_HEALTH, 'deploymentMode': 'local_trusted'},
                       {**PC_HEALTH, 'deploymentExposure': 'public'},
                       {**PC_HEALTH, 'commit': 'unknown'}, list(PC_HEALTH)):
            with self.subTest(health=health):
                self.assertFalse(panel.paperclip_healthy(lambda _: ([], json.dumps(health).encode())))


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


if __name__ == '__main__':
    unittest.main()
