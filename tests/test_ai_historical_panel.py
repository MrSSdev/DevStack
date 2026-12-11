"""The installed AI acceptance uses independent browser origins and cleans its fixture."""
import io
import json
import runpy
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError


SUPPORT = runpy.run_path(str(Path(__file__).with_name('ai-installed.py')))


class HistoricalAiPanelTests(TestCase):
    def test_auth_is_origin_bound_and_retired_response_need_not_be_json(self):
        requests = []
        cookie_jars = []

        class Reply(io.BytesIO):
            status = 200

        class Opener:
            def open(self, request, *, timeout):
                if isinstance(request, str):
                    raise HTTPError(request, 404, 'Not Found', {}, io.BytesIO(b'<html>Not Found</html>'))
                requests.append((request.full_url, request.get_header('Origin'), request.data))
                return Reply(b'{"csrf":"synthetic"}')

        def opener(_proxy, cookies, _ssl):
            cookie_jars.append(cookies.cookiejar)
            return Opener()

        panel_type = SUPPORT['Panel']
        with (patch.dict(panel_type.__init__.__globals__, build_opener=opener),
              patch.dict('os.environ', {'RUNNER_TEMP': '/disposable'}),
              patch('ssl.create_default_context')):
            previous = panel_type(SUPPORT['legacy_base'])
            current = panel_type(SUPPORT['base'])
            previous.login('fixture-only-password')
            previous.request('/api/ai/chat', {'prompt': 'fixture'})
            current.request('/api/ai/chat', {'prompt': 'fixture'})
            self.assertEqual(previous.browser_status(SUPPORT['legacy_base'], '/api/session'), 404)
        self.assertIsNot(cookie_jars[0], cookie_jars[1])
        self.assertEqual([(url, origin) for url, origin, _ in requests], [
            ('https://devstack.test/api/session', 'https://devstack.test'),
            ('https://devstack.local/api/session', 'https://devstack.local'),
            ('https://devstack.test/api/login', 'https://devstack.test'),
            ('https://devstack.test/api/ai/chat', 'https://devstack.test'),
            ('https://devstack.local/api/ai/chat', 'https://devstack.local'),
        ])
        self.assertEqual(json.loads(requests[-2][2]), json.loads(requests[-1][2]))

    def test_fixture_restores_routing_on_failure_before_retiring_snapshot(self):
        fixture = SUPPORT['historical_chat_vhost']
        with tempfile.TemporaryDirectory() as temporary:
            scratch = Path(temporary)
            calls = []

            def sudo(*args, **_):
                exe = Path(args[0]).name
                if exe == 'mktemp':
                    return CompletedProcess(args, 0, str(scratch) + '\n')
                if exe == 'python3':
                    self.assertEqual(args[1:5], ('-I', '-S', '-B', '-c'))
                    self.assertEqual(args[-2], scratch / 'manager.before.conf')
                    calls.append(args[-1])
                else:
                    calls.append(exe)
                return CompletedProcess(args, 0)

            with (patch.dict(fixture.__wrapped__.__globals__, sudo=sudo),
                  patch.dict('os.environ', {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted'}),
                  patch('os.getuid', return_value=1000),
                  patch.object(Path, 'read_text', return_value='systemd\n'),
                  patch('subprocess.run', return_value=CompletedProcess([], 0))):
                with self.assertRaisesRegex(RuntimeError, 'simulated old fixture failure'):
                    with fixture():
                        raise RuntimeError('simulated old fixture failure')
            self.assertEqual(calls, ['install', 'install', 'legacy-site', 'restore-site', 'rm', 'rmdir'])
