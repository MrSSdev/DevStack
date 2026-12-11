"""Contract checks for the installed Core readiness helper and project HTTPS."""
from pathlib import Path
import runpy
from subprocess import CompletedProcess
from unittest import TestCase
from unittest.mock import patch


class ManagerOriginTests(TestCase):
    def setUp(self):
        support = runpy.run_path(str(Path(__file__).with_name('project-activation-smoke.py')))
        self.wait_manager = support['wait_manager']
        self.read_status = support['read_status']
        self.urls = []
        self.ready_calls = []
        self.responses = {}
        self.enterContext(patch.dict(self.wait_manager.__globals__, run=self.curl, rpc=self.rpc,
                                     until=self.once))

    def curl(self, *args, check):
        self.assertFalse(check)
        self.assertIn('--cacert', args)
        self.assertIn('--noproxy', args)
        self.assertNotIn('-k', args)
        self.assertNotIn('--insecure', args)
        self.assertNotIn('--resolve', args)
        url = args[-1]
        self.urls.append(url)
        status = self.responses.get(url, 404)
        return CompletedProcess(args, 0, 'disposable fixture\n' + str(status), '')

    def rpc(self, op):
        self.ready_calls.append(op)

    def once(self, probe):
        result = probe()
        if not result:
            raise AssertionError('not ready')
        return result

    def test_current_panel_uses_local_and_still_requires_the_helper(self):
        url = 'https://devstack.local/api/session'
        self.responses[url] = 200
        self.wait_manager()
        self.assertEqual(self.urls, [url])
        self.assertEqual(self.ready_calls, ['status'])

    def test_historical_panel_is_explicit_and_project_domains_still_use_test(self):
        urls = ['https://devstack.test/api/session', 'https://isolation-sibling.test/proof']
        self.responses.update(dict.fromkeys(urls, 200))
        self.wait_manager(legacy=True)
        self.assertEqual(self.read_status('/proof', slug='isolation-sibling')[0], 200)
        self.assertEqual(self.urls, urls)

    def test_unavailable_canonical_panel_never_falls_back_to_legacy(self):
        self.responses['https://devstack.test/api/session'] = 200
        with self.assertRaisesRegex(AssertionError, r'https://devstack\.local/api/session.*404'):
            self.wait_manager()
        self.assertEqual(self.urls, ['https://devstack.local/api/session'])
        self.assertEqual(self.ready_calls, [])
