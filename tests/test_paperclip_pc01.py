import base64
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
import paperclip_pc01 as pilot
import project_executor_sessions as sessions


COMPANY, AGENT, RUN, ISSUE, PROJECT, COMMENT, OTHER = (
    f'40000000-0000-4000-8000-{n:012d}' for n in range(1, 8))
LOCAL, SID, GENERATION = 'a' * 32, 'b' * 32, 'c' * 32
POLICY = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': COMPANY,
          'agent_id': AGENT, 'projects': {PROJECT: LOCAL}, 'late_write_issue_ids': []}


def token(**overrides):
    def segment(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip('=')

    claims = {'company_id': COMPANY, 'sub': AGENT, 'adapter_type': 'process',
              'run_id': RUN, 'instance_id': 'test', 'iat': int(time.time()), 'exp': int(time.time()) + 300}
    return '.'.join((segment({'alg': 'HS256', 'typ': 'JWT'}), segment({**claims, **overrides}), 'a' * 43))


def request():
    return {'company_id': COMPANY, 'agent_id': AGENT, 'run_id': RUN, 'token': token()}


def api_rows():
    return [
        {'status': 'ok', 'commit': pilot.PAPERCLIP_SHA, 'deploymentMode': 'authenticated',
         'deploymentExposure': 'private'},
        {'id': AGENT, 'companyId': COMPANY, 'adapterType': 'process',
         'adapterConfig': {'command': pilot.COMMAND, 'args': pilot.ARGS}},
        {'id': RUN, 'companyId': COMPANY, 'agentId': AGENT, 'status': 'running', 'scopeKind': 'issue',
         'runtimeMode': 'legacy', 'startedAt': datetime.now(timezone.utc).isoformat(), 'issueId': ISSUE,
         'contextSnapshot': {'issueId': ISSUE, 'projectId': PROJECT}},
        {'id': ISSUE, 'companyId': COMPANY, 'assigneeAgentId': AGENT, 'projectId': PROJECT, 'executionRunId': RUN},
    ]


class PaperclipAuthority(unittest.TestCase):
    def test_token_requires_fresh_signed_process_tuple_shape(self):
        self.assertEqual(pilot.token_shape(request(), POLICY), (COMPANY, AGENT, RUN))
        for bad_token in ('pcp_unscoped', token(run_id=OTHER), token(adapter_type='other'),
                          token(iat=int(time.time()) - 121), token(key_scope={'kind': 'task_bridge'})):
            with self.subTest(bad_token=bad_token[:13]), self.assertRaises(pilot.Refused):
                pilot.token_shape({**request(), 'token': bad_token}, POLICY)

    def test_context_requires_current_issue_ownership_and_consistent_project(self):
        api = pilot.PaperclipAPI(POLICY, request())
        with patch.object(api, 'call', side_effect=api_rows()) as read:
            self.assertEqual(api.active_context(), (ISSUE, PROJECT))
            self.assertEqual([call.args for call in read.call_args_list],
                             [('health',), ('agents/me',), ('heartbeat-runs/' + RUN,),
                              ('issues/' + ISSUE + '?view=core',)])
        for index, changed in ((0, {'commit': '0' * 40}), (0, {'deploymentMode': 'local_trusted'}),
                               (1, {'adapterConfig': {}}), (2, {'status': 'cancelled'}), (2, {'issueId': OTHER}),
                               (3, {'executionRunId': OTHER}), (3, {'assigneeAgentId': OTHER}),
                               (3, {'projectId': OTHER}), (3, {'checkoutRunId': OTHER})):
            with self.subTest(changed=changed):
                rows = api_rows()
                rows[index].update(changed)
                with patch.object(api, 'call', side_effect=rows), self.assertRaises(pilot.Refused):
                    api.active_context()

    def test_wrong_tls_peer_receives_no_http_request(self):
        api = pilot.PaperclipAPI(POLICY, request())
        conn = Mock()
        conn.sock.getpeercert.return_value = b'unexpected certificate'
        with patch.object(pilot.http.client, 'HTTPSConnection', return_value=conn), self.assertRaises(pilot.Refused):
            api.call('agents/me')
        conn.connect.assert_called_once()
        conn.request.assert_not_called()

    def test_report_checks_live_issue_then_posts_once_and_checks_receipt(self):
        api = pilot.PaperclipAPI(POLICY, request())
        body = f'DevStack synthetic PC-01 | denied | run {RUN}'
        for binding, disconnected in (((OTHER, PROJECT), False), ((ISSUE, PROJECT), True)):
            with patch.object(api, 'call', side_effect=api_rows()) as read, self.assertRaises(pilot.Refused):
                api.report(binding, {'outcome': 'denied'}, lambda: disconnected)
            self.assertEqual(read.call_count, 4)
        response = {'id': COMMENT, 'issueId': ISSUE, 'authorAgentId': AGENT, 'createdByRunId': RUN, 'body': body}
        with patch.object(api, 'call', side_effect=[*api_rows(), response]) as read:
            self.assertEqual(api.report((ISSUE, PROJECT), {'outcome': 'denied'}, lambda: False), COMMENT)
        self.assertEqual(read.call_args.args, ('issues/' + ISSUE + '/comments', {'body': body}))
        with patch.object(api, 'call', side_effect=[*api_rows(), ConnectionError()]) as read, \
                self.assertRaises(ConnectionError):
            api.report((ISSUE, PROJECT), {'outcome': 'denied'}, lambda: False)
        self.assertEqual(read.call_count, 5)


class PaperclipDispatch(unittest.TestCase):
    def test_replay_claim_is_exclusive_across_reopen(self):
        with tempfile.TemporaryDirectory() as work, patch.object(sessions, 'SESSION_STATE', Path(work) / 'sessions'), \
                patch.object(sessions, 'private_directory'):
            pilot.claim_run(RUN)
            with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                pilot.claim_run(RUN)
            pilot.claim_run(OTHER)
            self.assertEqual({path.name for path in (Path(work) / 'paperclip-pc01-runs').iterdir()}, {RUN, OTHER})

    def test_no_grant_never_dispatches(self):
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN)
        with conn, wrapper, patch.object(pilot, 'claim_run') as claim, \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=None), \
                patch.object(sessions, 'dispatch') as dispatch:
            self.assertEqual(pilot.run_probe(conn, api, (ISSUE, PROJECT)), {'outcome': 'denied'})
        claim.assert_called_once_with(RUN)
        dispatch.assert_not_called()

    def test_disconnect_after_dispatch_settles_only_open_invocation(self):
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN)
        grant = {'project_id': LOCAL, 'session_id': SID, 'generation': GENERATION, 'profile': 'developer'}
        permit = {'request': grant, 'binding': {'path': '/home/test/projects/executor-accept-paperclip-a', 'services': []}}
        with conn, wrapper, tempfile.NamedTemporaryFile() as output:
            session = Mock(output=Path(output.name), entry={'state': 'authorized'})
            session.request.return_value = grant
            session.observe.return_value = ('active', '1' * 32)
            dispatch = Mock(return_value={'state': 'starting'})

            def start_and_drop(*args, **kwargs):
                wrapper.close()
                return dispatch(*args, **kwargs)

            def marker(_session):
                return dispatch.call_args.kwargs['paperclip']

            with patch.object(pilot, 'claim_run'), \
                    patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                    patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()), \
                    patch.object(sessions, 'administrative_journal', side_effect=lambda **kwargs: nullcontext(None)), \
                    patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=permit), \
                    patch.object(sessions, 'lookup', return_value=session), \
                    patch.object(sessions, 'private_file', side_effect=lambda *_args: os.dup(output.fileno())), \
                    patch.object(sessions, 'dispatch', side_effect=start_and_drop), \
                    patch.object(sessions, 'paperclip_run', side_effect=marker), \
                    patch.object(sessions, 'settle_paperclip', return_value={'state': 'authorized'}) as settle:
                result = pilot.run_probe(conn, api, (ISSUE, PROJECT))
            self.assertEqual(result, {'outcome': 'stopped', 'session_id': SID, 'generation': GENERATION,
                                      'profile': 'developer', 'mode': 'probe'})
            self.assertEqual(settle.call_args.args[1:3], (session, RUN))
            with self.assertRaises(OSError):
                os.fstat(settle.call_args.args[3])

    def test_exact_stop_rejects_successor_and_replaced_output(self):
        with tempfile.NamedTemporaryFile() as old, tempfile.NamedTemporaryFile() as current:
            session = SimpleNamespace(entry={'state': 'running'}, output=Path(current.name))
            with patch.object(sessions, 'paperclip_run', return_value={'run_id': OTHER}), \
                    patch.object(sessions, 'return_to_grant') as keep:
                with self.assertRaisesRegex(sessions.SessionError, 'no longer active'):
                    sessions.settle_paperclip(None, session, RUN, old.fileno())
                with self.assertRaisesRegex(sessions.SessionError, 'changed'):
                    sessions.settle_paperclip(None, session, OTHER, old.fileno())
                keep.assert_not_called()
                sessions.settle_paperclip(None, session, OTHER, current.fileno())
                keep.assert_called_once_with(None, session)

    def test_probe_result_allows_only_expected_mount_denial_and_fixed_changes(self):
        base = {'schema': 'devstack-pc01-probe-v1', 'marker': 'devstack-pc01:project-a'}
        for profile, fields, expected in (
                ('read-only', {'create': 'denied', 'errno': 'EROFS'}, 'write denied (EROFS)'),
                ('read-only', {'create': 'denied', 'errno': 'EACCES'}, None),
                ('developer', {'create': 'verified', 'edit': 'verified', 'delete': 'verified'},
                 'create, edit and delete verified'),
                ('developer', {'create': 'verified', 'edit': 'verified', 'delete': 'verified', 'secret': 'x'}, None)):
            with self.subTest(profile=profile, fields=fields), tempfile.TemporaryFile() as output:
                output.write(b'ready 23 34\n' + json.dumps({**base, 'write': fields}).encode() + b'\n')
                output.flush()
                self.assertEqual(pilot.operation(output.fileno(), (23, 34), profile, 'probe'), expected)


class PaperclipWrapper(unittest.TestCase):
    def test_wrapper_entry_refuses_missing_run_environment(self):
        result = subprocess.run([sys.executable, '-I', '-S', str(ROOT / 'daemon/paperclip_pc01.py')],
                                env={}, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, 'DevStack synthetic PC-01: refused or unconfirmed\n')

    def test_wrapper_and_broker_exchange_one_sanitized_receipt_over_unix_socket(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as work, socket.socket(socket.AF_UNIX) as listener:
            endpoint = work + '/pilot.sock'
            listener.bind(endpoint)
            listener.listen(1)
            api = Mock(run=RUN)
            api.active_context.return_value = (ISSUE, PROJECT)
            api.report.return_value = COMMENT
            errors = []

            def serve_one():
                try:
                    conn, _ = listener.accept()
                    with conn:
                        pilot.serve(conn, 1000)
                except Exception as exc:
                    errors.append(exc)

            environ = {'PAPERCLIP_COMPANY_ID': COMPANY, 'PAPERCLIP_AGENT_ID': AGENT,
                       'PAPERCLIP_RUN_ID': RUN, 'PAPERCLIP_API_KEY': token()}
            with patch.object(pilot, 'SOCKET', endpoint), \
                    patch.object(pilot, 'peer_uid', side_effect=lambda __: 1000 if threading.current_thread() is server else 0), \
                    patch.object(pilot, 'load_policy', return_value=POLICY), \
                    patch.object(pilot, 'PaperclipAPI', return_value=api), \
                    patch.object(pilot, 'run_probe', return_value={'outcome': 'denied'}):
                server = threading.Thread(target=serve_one, daemon=True)
                server.start()
                self.assertEqual(pilot.wrapper(environ), 1)
                server.join(5)
            self.assertFalse(server.is_alive())
            self.assertEqual(errors, [])
            api.report.assert_called_once()
