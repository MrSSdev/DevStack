"""Regression tests for the fixed, Linux-private Runner ingress."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import panel_routing as routing

ROOT = Path(__file__).resolve().parents[1]
FRESH_SITE = (ROOT / 'scripts/install.sh').read_bytes().split(
    b"cat > /etc/nginx/sites-available/devstack-manager.conf <<'NGINX'\n", 1
)[1].split(b'\nNGINX\n', 1)[0] + b'\n'
LEGACY_SITE = (FRESH_SITE.replace(routing.HTTP_PREFIX + routing.RETIRED_HTTP,
                                 routing.HTTP_PREFIX + routing.LEGACY_HTTP)
               .replace(routing.HTTPS_PREFIX + routing.PRIVATE_GUARD, routing.HTTPS_PREFIX))
RUNNER_LOCATION = b'    include /opt/devstack/scripts/devstack-paperclip-native-nginx.conf;\n'


class PanelRoutingTests(unittest.TestCase):
    def test_existing_narrow_private_location_is_kept_byte_for_byte(self):
        before = LEGACY_SITE.replace(routing.HTTPS_PREFIX, routing.HTTPS_PREFIX + RUNNER_LOCATION)
        after = routing.manager_route(before, private=True)
        self.assertIn(routing.HTTPS_PREFIX + routing.PRIVATE_GUARD + RUNNER_LOCATION, after)
        self.assertIn(routing.HTTP_PREFIX + routing.RETIRED_HTTP, after)
        self.assertNotIn(routing.LEGACY_HTTP, after)
        self.assertEqual(routing.manager_route(after, private=True), after)
        self.assertEqual(routing.manager_route(after, private=False), before)
        self.assertEqual(routing.manager_route(FRESH_SITE, private=True), FRESH_SITE)

    def test_unrecognized_manager_layout_is_never_rewritten(self):
        for config in (LEGACY_SITE.replace(routing.HTTPS_PREFIX, b'listen 443 ssl;'),
                       LEGACY_SITE.replace(routing.LEGACY_HTTP, b'    return 307 /dashboard;\n'),
                       LEGACY_SITE + routing.HTTPS_PREFIX):
            with self.subTest(config=config[-45:]), self.assertRaises(ValueError):
                routing.manager_route(config, private=True)

    def test_withdrawn_config_is_restored_from_exact_protected_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            site, link, backup = (directory / name for name in ('site', 'enabled', 'protected-before.conf'))
            site.write_bytes(LEGACY_SITE)
            link.symlink_to(site)
            # Only replace root ownership validation on our disposable files.
            with (patch.object(routing, 'MANAGER_SITE', site), patch.object(routing, 'MANAGER_LINK', link),
                  patch.object(routing, 'protected_parents'), patch.object(routing, 'protected_control'),
                  patch.object(routing, 'read_owned', side_effect=lambda path, *_: (path.read_bytes(), path.stat()))):
                self.assertTrue(routing.update_manager_site('private-site', backup))
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
                self.assertEqual(backup.read_bytes(), LEGACY_SITE)
                self.assertFalse(routing.update_manager_site('private-site', backup))
                canonical = site.read_bytes()
                site.write_bytes(canonical + b'# unrelated local change\n')
                with self.assertRaisesRegex(ValueError, 'changed independently'):
                    routing.update_manager_site('restore-site', backup)
                self.assertTrue(site.read_bytes().endswith(b'# unrelated local change\n'))
                site.write_bytes(canonical)
                self.assertTrue(routing.update_manager_site('restore-site', backup))
                self.assertEqual(site.read_bytes(), LEGACY_SITE)

    def test_generated_hosts_repair_is_local_idempotent_and_preserves_every_other_byte(self):
        regenerated = b'# WSL generated\n127.0.0.1 localhost\n10.2.3.4 unrelated.test # keep'
        actual = routing.private_hosts_content(regenerated)
        self.assertEqual(actual, regenerated + b'\n' + routing.PRIVATE_ROW)
        self.assertEqual(routing.private_hosts_content(actual), actual)
        manual = b'127.0.0.1 localhost DEVSTACK.TEST # existing intentional local mapping\n'
        self.assertIs(routing.private_hosts_content(manual), manual)

    def test_existing_non_ipv4_loopback_mapping_is_left_to_operator_not_shadowed(self):
        for address in (b'::1', b'127.0.0.2', b'192.0.2.5'):
            current = address + b' alias DEVSTACK.TEST. # existing\n'
            with self.subTest(address=address), self.assertRaisesRegex(ValueError, 'IPv4 loopback'):
                routing.private_hosts_content(current)


if __name__ == '__main__':
    unittest.main()
