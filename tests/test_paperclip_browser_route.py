"""Contract checks for the fixed, non-installing Paperclip browser route."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import hashlib
import unittest


source = Path(__file__).resolve().parents[1] / "integrations/paperclip/render-browser-domain.py"
spec = spec_from_file_location("paperclip_browser_domain", source)
assert spec is not None and spec.loader is not None
renderer = module_from_spec(spec)
spec.loader.exec_module(renderer)


def render(*inputs, **kwargs):
    return renderer.render(*inputs, paperclip_commit='a' * 40, server_bundle='b' * 64, **kwargs)


class PaperclipBrowserRouteTests(unittest.TestCase):
    def test_exact_canonical_local_tls_and_explicit_backend(self):
        rendered = render(12509, "/fixture/managed/cert.pem", "/fixture/managed/key.pem")
        for expected in (
            "listen 127.0.0.1:443 ssl;",
            "server_name paperclip.local;",
            "allow 127.0.0.1;",
            "deny all;",
            "proxy_pass http://127.0.0.1:12509;",
            "proxy_set_header Host paperclip.local;",
            "proxy_set_header X-Forwarded-Host paperclip.local;",
            '"upgrade:https://paperclip.local" 0;',
            'proxy_hide_header X-DevStack-Paperclip-Route;',
            'add_header X-DevStack-Paperclip-Route "' + renderer.route_witness('a' * 40, 'b' * 64, 12509) + '" always;',

            "if ($devstack_paperclip_browser_reject_upgrade) { return 403; }",
            "location ^~ /api/runner/v1/connect/ { return 404; }",
        ):
            self.assertIn(expected, rendered)
        # The loaded proxy supplies only its own witness, never the application's.
        self.assertNotIn("x-devstack-paperclip-canonical-ui", rendered.lower())
        for forbidden in ("0.0.0.0", "3100", "proxy_set_header Origin", "proxy_cookie_domain", ":443\" 0;"):
            self.assertNotIn(forbidden, rendered)

    def test_disposable_renderer_retains_port_in_exact_browser_origin(self):
        rendered = render(12509, "/fixture/managed/cert.pem", "/fixture/managed/key.pem", tls_port=18443)
        self.assertIn("listen 127.0.0.1:18443 ssl;", rendered)
        self.assertIn("proxy_set_header Host paperclip.local:18443;", rendered)
        self.assertIn('"upgrade:https://paperclip.local:18443" 0;', rendered)

    def test_registration_hashes_the_exact_canonical_vhost_and_provenance(self):
        record = renderer.registration(12509, '/fixture/cert.pem', '/fixture/key.pem',
                                       paperclip_commit='a' * 40, server_bundle='b' * 64)
        self.assertEqual(record, {
            'version': 2, 'paperclipCommit': 'a' * 40, 'serverBundleSha256': 'b' * 64, 'backendPort': 12509,
            'vhostSha256': hashlib.sha256(render(12509, '/fixture/cert.pem', '/fixture/key.pem').encode()).hexdigest(),
        })
        other = renderer.registration(12509, '/fixture/cert.pem', '/fixture/key.pem',
                                      paperclip_commit='a' * 40, server_bundle='c' * 64)
        self.assertNotEqual(record['vhostSha256'], other['vhostSha256'])
        with self.assertRaises(ValueError):
            renderer.registration(12509, '/fixture/cert.pem', '/fixture/key.pem',
                                  paperclip_commit='bad', server_bundle='b' * 64)

    def test_rejects_non_numeric_backend_duplicate_listener_and_extra_directives(self):
        for backend in ("localhost:3100", "https://127.0.0.1:12509", True, 0, 65536):
            with self.subTest(backend=backend), self.assertRaises(ValueError):
                render(backend, "/fixture/cert", "/fixture/key")
        for tls in ("443", 80, 12509):
            with self.subTest(tls=tls), self.assertRaises(ValueError):
                render(12509, "/fixture/cert", "/fixture/key", tls_port=tls)
        for cert in ("relative.pem", "//unrelated", "/fixture/../private", "/fixture/x.pem; listen 0.0.0.0:443"):
            with self.subTest(cert=cert), self.assertRaises(ValueError):
                render(12509, cert, "/fixture/key")
        with self.assertRaises(ValueError):
            render(12509, "/fixture/one", "/fixture/one")


if __name__ == "__main__":
    unittest.main()
