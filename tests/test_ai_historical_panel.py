"""The installed AI acceptance uses independent browser origins and cleans its fixture."""
import io
import json
import runpy
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError


SUPPORT = runpy.run_path(str(Path(__file__).with_name('ai-installed.py')))


class HistoricalAiPanelTests(TestCase):
    def test_completed_offline_request_has_no_diagnostic_traffic(self):
        done = Event()
        done.set()
        observer = SUPPORT['offline_request_observer']
        with patch.dict(observer.__globals__, offline_diagnostic_command=lambda *a, **k: self.fail(a)):
            observer(done, Path('/fixture-ca'))

    def test_slow_offline_control_uses_separate_local_probes(self):
        class Pending(Event):
            def wait(self, _timeout):
                return False

        calls = {}

        def capture(name, argv, **_):
            calls[name] = argv

        observer = SUPPORT['offline_request_observer']
        with patch.dict(observer.__globals__, offline_diagnostic_command=capture):
            observer(Pending(), Path('/fixture-ca'))
        self.assertEqual(list(calls)[0], 'processes_while_pending')
        self.assertEqual(calls['http_static'][-1], SUPPORT['base'] + '/manifest.webmanifest')
        self.assertEqual(calls['http_session'][-1], SUPPORT['base'] + '/api/session')
        for key in ('http_static', 'http_session'):
            self.assertEqual(calls[key][1], '--disable')
            self.assertIn('--cacert', calls[key])
            self.assertNotIn('--insecure', calls[key])
            self.assertNotIn('--cookie', calls[key])
        self.assertEqual(calls['unix_availability'][1:4], ['-n', '-u', 'devstackweb'])
        self.assertIn('"op":"ai_availability"', calls['unix_availability'][-1])

    def test_offline_diagnostics_reject_unsanitized_subprocess_output(self):
        diagnostic = SUPPORT['offline_diagnostic_command']
        with (patch('subprocess.run', return_value=CompletedProcess([], 0, 'exit:synthetic-secret')),
              patch('builtins.print') as output):
            diagnostic('http_session', ['fixture'])
        self.assertIn('outcome=invalid_sample', output.call_args.args[0])
        self.assertNotIn('synthetic-secret', output.call_args.args[0])
        allowed = SUPPORT['offline_diagnostic_value']
        self.assertEqual(allowed('http_session', '000 0.000100 0.001000 0.000000'),
                         '000 0.000100 0.001000 0.000000')
        self.assertEqual(allowed('unix_availability', 'ok'), 'ok')
        result = '{"daemon_wait":"file_lock","manager_wait":[],"manager_workers":0,"project_lock":"other"}'
        self.assertEqual(json.loads(allowed('processes_while_pending', result)), json.loads(result))
        self.assertEqual(allowed('processes_while_pending', result.replace('other', 'synthetic-secret')),
                         'invalid_sample')

    def test_instrumented_offline_check_preserves_the_original_failure(self):
        order = []

        class Fixture:
            def stop(self):
                order.append('stop')

            def server_close(self):
                order.append('close')

        class Panel:
            def available(self, state):
                order.append(state)
                raise TimeoutError('fixture timeout')

        verify = SUPPORT['verify_offline']
        with patch.dict('os.environ', {'RUNNER_TEMP': '/disposable'}), patch('builtins.print'):
            with self.assertRaisesRegex(TimeoutError, 'fixture timeout'):
                verify(Panel(), Fixture(), diagnose=True)
        self.assertEqual(order, ['stop', 'close', 'offline'])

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
