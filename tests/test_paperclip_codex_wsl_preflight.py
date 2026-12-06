from pathlib import Path
import runpy
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = runpy.run_path(str(ROOT / 'scripts/paperclip-codex-wsl-preflight.py'))
EXAMPLES = ROOT / 'docs/examples/paperclip-codex-wsl'


class WslPreflightTest(unittest.TestCase):
    def test_example_matches_subscription_scope_and_requires_operator_values(self):
        with (EXAMPLES / 'config.toml').open('rb') as config:
            self.assertEqual(tomllib.load(config), PREFLIGHT['CONFIG'])
        with (EXAMPLES / 'pilot.toml').open('rb') as manifest:
            with self.assertRaises(ValueError):
                PREFLIGHT['policy_fields'](tomllib.load(manifest))

    def test_one_loopback_endpoint_and_expected_account(self):
        valid = {'proxy': 'http://127.0.0.1:3128', 'expected_user_id': 'synthetic-owner',
                 'private_store_bytes': 8 * 1024 * 1024}
        self.assertEqual(PREFLIGHT['policy_fields'](valid), (valid['proxy'], valid['private_store_bytes']))
        for proxy in ('http://192.0.2.1:3128', 'https://127.0.0.1:3128',
                      'http://synthetic@127.0.0.1:3128', 'http://127.0.0.1:65536'):
            with self.subTest(proxy=proxy), self.assertRaises(ValueError):
                PREFLIGHT['policy_fields']({**valid, 'proxy': proxy})
        with self.assertRaises(ValueError):
            PREFLIGHT['policy_fields']({**valid, 'expected_user_id': ''})

    def test_selected_workspace_requires_exact_approved_origin(self):
        policy = {'proxy': 'http://127.0.0.1:3128', 'expected_email': 'owner@example.invalid',
                  'private_store_bytes': 8388608}
        workspace = {'id': '01234567-0123-4567-89ab-0123456789ab', 'backend_origin': 'https://chatgpt.com',
                     'routing_override': 'NO_CONSTRAINT'}
        self.assertTrue(PREFLIGHT['policy_fields']({**policy, 'workspace': workspace}))
        for origin in ('https://api.openai.com', 'https://chatgpt.com/unexpected', 'https://other.invalid'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                PREFLIGHT['policy_fields']({**policy, 'workspace': {**workspace, 'backend_origin': origin}})


if __name__ == '__main__':
    unittest.main()
