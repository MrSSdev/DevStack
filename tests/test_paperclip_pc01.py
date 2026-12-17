import base64
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
import paperclip_maintenance as maintenance
import paperclip_native_exec as native
import paperclip_pc01 as pilot
import paperclip_project_cap as caps
import project_executor_sessions as sessions
import project_pilot
from test_project_executor_sessions import authorized


COMPANY, AGENT, RUN, ISSUE, PROJECT, COMMENT, OTHER = (
    f'40000000-0000-4000-8000-{n:012d}' for n in range(1, 8))
LOCAL, SID, GENERATION = 'a' * 32, 'b' * 32, 'c' * 32
POLICY = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': COMPANY,
          'agent_id': AGENT, 'projects': {PROJECT: LOCAL}, 'late_write_issue_ids': [],
          'config_stamp': (1, 2, 3, 4, 5)}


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


def use_disposable_registry(test, work):
    test.enterContext(patch.object(project_pilot, 'REGISTRY', work / 'projects.json'))
    test.enterContext(patch.object(project_pilot, 'protected_parents'))
    # Keep real opens and flock on the disposable lock. Substitute only
    # ownership metadata so this fixture runs as an ordinary test user.
    def lock_stat(fd):
        info = os.fstat(fd)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_nlink=info.st_nlink)

    registry_os = SimpleNamespace(open=os.open, close=os.close, fstat=lock_stat, O_CREAT=os.O_CREAT,
                                  O_RDONLY=os.O_RDONLY, O_NOFOLLOW=os.O_NOFOLLOW, O_CLOEXEC=os.O_CLOEXEC)
    test.enterContext(patch.object(project_pilot, 'os', registry_os))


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
            deadline = time.monotonic() + 2
            self.assertEqual(api.active_context(deadline=deadline), (ISSUE, PROJECT))
            self.assertEqual([call.args for call in read.call_args_list],
                             [('health',), ('agents/me',), ('heartbeat-runs/' + RUN,),
                              ('issues/' + ISSUE + '?view=core',)])
            self.assertEqual([call.kwargs for call in read.call_args_list], [{'deadline': deadline}] * 4)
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

    def test_buffered_tls_reads_consume_one_deadline(self):
        conn, peer = socket.socketpair()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.sslsocket_class = pilot.AdmissionSocket
        clock = Mock(return_value=1.0)
        with conn, peer, context.wrap_socket(conn, do_handshake_on_connect=False) as tls, tls.makefile('rb') as stream:
            tls.deadline = 2.0
            timeouts = []

            def read_piece(buffer, _nbytes, _flags):
                timeouts.append(tls.gettimeout())
                buffer[:1] = b'x'
                clock.return_value += 0.5
                return 1

            with patch.object(pilot.time, 'monotonic', clock), \
                    patch.object(ssl.SSLSocket, 'recv_into', side_effect=read_piece), \
                    self.assertRaisesRegex(pilot.Refused, 'admission deadline expired'):
                stream.readline()
            self.assertEqual(timeouts, [1.0, 0.5])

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

    def test_native_organization_policy_cannot_be_mixed_with_the_pilot(self):
        base = {key: value for key, value in POLICY.items() if key not in ('config_stamp', 'agent_id')}
        with tempfile.TemporaryDirectory() as work:
            config = Path(work) / 'policy.json'
            with (patch.object(pilot, 'CONFIG', config),
                  patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)),
                  patch('project_isolation_preflight.protected_parents')):
                team = dict(base, native_environment_id=OTHER)
                config.write_text(json.dumps(team))
                policy = pilot.load_policy()
                self.assertEqual(policy['native_environment_id'], OTHER)
                with self.assertRaises(pilot.Refused):
                    pilot.token_shape(request(), policy)
                scoped = dict(team, project_companies={PROJECT: OTHER}, project_revisions={PROJECT: [1, 2, 3, 4, 5]})
                config.write_text(json.dumps(scoped))
                self.assertEqual(pilot.project_company(pilot.load_policy(), PROJECT), OTHER)
                for bad in (dict(scoped, project_companies={}), dict(scoped, project_companies={PROJECT: None}),
                            dict(scoped, project_companies={PROJECT: COMPANY, RUN: OTHER}),
                            dict(team, project_companies={PROJECT: COMPANY}),
                            dict(base, agent_id=AGENT, project_companies={PROJECT: OTHER},
                                 project_revisions=scoped['project_revisions']),
                            base, dict(team, agent_id=AGENT), dict(team, native_environment_id=None),
                            dict(team, late_write_issue_ids=[ISSUE])):
                    config.write_text(json.dumps(bad))
                    with self.assertRaises(pilot.Refused):
                        pilot.load_policy()

    def test_explicit_native_companies_are_canonical_and_native_only(self):
        legacy = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        native = dict(legacy, native_environment_id=OTHER, native_companies=[AGENT, RUN])
        del native['agent_id']
        with tempfile.TemporaryDirectory() as work, \
                patch.object(pilot, 'CONFIG', Path(work) / 'policy.json'), \
                patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)), \
                patch('project_isolation_preflight.protected_parents'):
            pilot.CONFIG.write_bytes(sessions.encoded(native))
            policy = pilot.load_policy()
            self.assertEqual(pilot.project_company(policy, PROJECT), COMPANY)
            for company in (COMPANY, AGENT, RUN):
                self.assertTrue(pilot.company_enrolled(policy, company))
            self.assertFalse(pilot.company_enrolled(policy, ISSUE))
            self.assertFalse(pilot.company_enrolled(policy, None))
            for bad in (None, [], RUN, {}, [None], [[]], ['invalid'], ['00000000-0000-0000-0000-000000000000'],
                        [COMPANY], [AGENT, AGENT], [RUN, AGENT]):
                with self.subTest(enrollment=bad), self.assertRaises(pilot.Refused):
                    pilot.CONFIG.write_bytes(sessions.encoded(dict(native, native_companies=bad)))
                    pilot.load_policy()
            for bad in (dict(legacy, native_companies=[RUN]),
                        dict(native, codex_subscription={'issue_id': ISSUE, 'account_sha256': 'a' * 64}),
                        dict(native, late_write_issue_ids=[ISSUE])):
                with self.subTest(policy=bad), self.assertRaises(pilot.Refused):
                    pilot.CONFIG.write_bytes(sessions.encoded(bad))
                    pilot.load_policy()

    def test_native_without_default_enrolls_only_explicit_mapped_organizations(self):
        empty = {k: v for k, v in POLICY.items() if k not in ('agent_id', 'config_stamp')}
        empty.update(company_id=None, native_environment_id=OTHER, projects={},
                     project_companies={}, project_revisions={})
        scope = {'agentId': AGENT, 'companyId': COMPANY, 'environmentId': OTHER}
        with tempfile.TemporaryDirectory() as work:
            config = Path(work) / 'policy.json'
            with (patch.object(pilot, 'CONFIG', config),
                  patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)),
                  patch('project_isolation_preflight.protected_parents')):
                config.write_text(json.dumps(empty))
                policy = pilot.load_policy()
                self.assertFalse(pilot.company_enrolled(policy, None))
                self.assertFalse(pilot.native_enrolled(policy, scope))
                self.assertIsNone(caps.project_binding(LOCAL, policy))
                with self.assertRaises(ValueError):
                    caps.read(None)
                with self.assertRaises(pilot.Refused):
                    pilot.token_shape(request(), policy, team=True)

                mapped = dict(empty, projects={PROJECT: LOCAL}, project_companies={PROJECT: COMPANY},
                              project_revisions={PROJECT: [1, 2, 3, 4, 5]})
                config.write_text(json.dumps(mapped))
                policy = pilot.load_policy()
                self.assertTrue(pilot.native_enrolled(policy, scope))
                self.assertFalse(pilot.native_enrolled(policy, dict(scope, companyId=RUN)))
                self.assertFalse(pilot.native_enrolled(policy, dict(scope, environmentId=RUN)))
                self.assertEqual(pilot.token_shape(request(), policy, team=True), (COMPANY, AGENT, RUN))
                binding = caps.project_binding(LOCAL, policy)
                self.assertIsNotNone(binding)
                self.assertEqual(caps.snapshot(LOCAL, caps.INITIAL, None, binding)['profile'], 'none')
                chat = caps.read(None)
                self.assertEqual(chat['profile'], 'read-only')
                self.assertFalse(caps.allows(chat, 'developer', binding=chat['binding']))
                self.assertFalse(caps.allows(chat, 'read-only', service='mariadb', binding=chat['binding']))
                self.assertFalse(caps.allows(chat, 'read-only', binding=binding))

                legacy = {k: v for k, v in POLICY.items() if k != 'config_stamp'}
                for bad in (dict(legacy, company_id=None), dict(empty, native_environment_id=None),
                            {k: v for k, v in empty.items() if k != 'project_companies'},
                            {k: v for k, v in empty.items() if k != 'project_revisions'},
                            dict(mapped, project_companies={}), dict(mapped, project_companies={PROJECT: None}),
                            dict(mapped, project_companies={RUN: COMPANY}), dict(mapped, project_revisions={})):
                    config.write_text(json.dumps(bad))
                    with self.assertRaises(pilot.Refused):
                        pilot.load_policy()

    def test_completion_policy_is_optional_and_disjoint_from_other_workloads(self):
        base = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        with tempfile.TemporaryDirectory() as work:
            config = Path(work) / 'policy.json'
            with patch.object(pilot, 'CONFIG', config), \
                    patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)), \
                    patch('project_isolation_preflight.protected_parents'):
                config.write_text(json.dumps(base))
                self.assertNotIn('complete_read_only_issue_id', pilot.load_policy())
                for workload in ({}, {'late_write_issue_ids': [ISSUE]}, {'browser_issue_ids': [ISSUE]},
                                 {'mail_issue_ids': [ISSUE]}, {'codex_issue_id': ISSUE}):
                    with self.subTest(workload=workload):
                        config.write_text(json.dumps({**base, **workload, 'complete_read_only_issue_id': ISSUE}))
                        if workload:
                            with self.assertRaises(pilot.Refused):
                                pilot.load_policy()
                        else:
                            self.assertEqual(pilot.load_policy()['complete_read_only_issue_id'], ISSUE)

    def test_project_mapping_allows_empty_and_three_projects_with_strict_unique_ids(self):
        base = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        mapped = {PROJECT: LOCAL, OTHER: 'd' * 32, COMMENT: 'e' * 32}
        sandbox = {'issue_id': ISSUE, 'account_sha256': 'a' * 64}
        with tempfile.TemporaryDirectory() as work, \
                patch.object(pilot, 'CONFIG', Path(work) / 'policy.json'), \
                patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)), \
                patch('project_isolation_preflight.protected_parents'):
            for projects in ({}, mapped):
                pilot.CONFIG.write_text(json.dumps({**base, 'projects': projects}))
                self.assertEqual(pilot.load_policy()['projects'], projects)
            for projects in ('not-a-map', {**mapped, AGENT: LOCAL}, {**mapped, 'bad-uuid': 'f' * 32},
                             {**mapped, AGENT: 'bad-local-id'}):
                with self.subTest(projects=projects):
                    pilot.CONFIG.write_text(json.dumps({**base, 'projects': projects}))
                    with self.assertRaises(ValueError):
                        pilot.load_policy()
            for projects in ({}, mapped):
                pilot.CONFIG.write_text(json.dumps({**base, 'projects': projects, 'codex_subscription': sandbox}))
                with self.assertRaisesRegex(pilot.Refused, 'Invalid subscription pilot enrollment'):
                    pilot.load_policy()

    def test_subscription_policy_accepts_one_native_business_pro_lite_workspace(self):
        base = {key: value for key, value in POLICY.items() if key != 'config_stamp'}
        enrollment = {'issue_id': ISSUE, 'account_sha256': 'a' * 64}
        with tempfile.TemporaryDirectory() as work, \
                patch.object(pilot, 'CONFIG', Path(work) / 'policy.json'), \
                patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)), \
                patch('project_isolation_preflight.protected_parents'):
            for value, valid in ((OTHER, True), ([OTHER], False), (None, False), ('business', False)):
                with self.subTest(value=value):
                    config = {**enrollment, 'business_prolite_workspace_id': value}
                    pilot.CONFIG.write_text(json.dumps({**base, 'codex_subscription': config}))
                    if valid:
                        self.assertEqual(pilot.load_policy()['codex_subscription'], config)
                    else:
                        with self.assertRaises(pilot.Refused):
                            pilot.load_policy()

    def test_subscription_completion_reuses_one_confirmed_status_and_receipt_patch(self):
        policy = {**POLICY, 'projects': {PROJECT: LOCAL},
                  'codex_subscription': {'issue_id': ISSUE, 'account_sha256': 'a' * 64}}
        api = pilot.PaperclipAPI(policy, request())
        body = (f'DevStack PC-01 subscription | passed | run {RUN} | session {SID} | generation {GENERATION}'
                f' | read-only | {pilot.CODEX_SUBSCRIPTION} | {pilot.SUBSCRIPTION_PROOF} | task sha256 ' + 'b' * 64)
        comment = {'id': COMMENT, 'issueId': ISSUE, 'authorAgentId': AGENT, 'createdByRunId': RUN, 'body': body}
        saved = {'id': ISSUE, 'companyId': COMPANY, 'projectId': PROJECT, 'assigneeAgentId': AGENT,
                 'status': 'done', 'comment': comment}
        receipt = {'outcome': 'passed', 'session_id': SID, 'generation': GENERATION, 'profile': 'read-only',
                   'mode': pilot.CODEX_SUBSCRIPTION, 'operation': pilot.SUBSCRIPTION_PROOF, 'task_sha256': 'b' * 64}
        rows = api_rows()
        rows[2]['startedAt'] = (datetime.now(timezone.utc) - timedelta(seconds=121)).isoformat()
        rows[-1]['status'] = 'in_progress'
        with patch.object(api, 'call', side_effect=rows), self.assertRaisesRegex(pilot.Refused, 'run is too old'):
            api.active_context()
        for index, changed in ((2, {'status': 'cancelled'}), (3, {'executionRunId': OTHER}),
                               (3, {'assigneeAgentId': OTHER}), (3, {'projectId': OTHER})):
            changed_rows = [{**row, **changed} if i == index else row for i, row in enumerate(rows)]
            with self.subTest(changed=changed), patch.object(api, 'call', side_effect=changed_rows) as call, \
                    self.assertRaises(pilot.Refused):
                api.report((ISSUE, PROJECT), receipt.copy(), lambda: False)
            self.assertTrue(all(entry.kwargs.get('method') != 'PATCH' for entry in call.call_args_list))
        with patch.object(pilot, 'load_policy', return_value=policy), \
                patch.object(api, 'call', side_effect=[*rows, saved]) as call:
            self.assertEqual(api.report((ISSUE, PROJECT), receipt.copy(), lambda: False), COMMENT)
        self.assertEqual(call.call_count, 5)
        call.assert_called_with('issues/' + ISSUE, {'status': 'done', 'comment': body}, method='PATCH')
        rows[2]['startedAt'] = (datetime.now(timezone.utc) - timedelta(seconds=281)).isoformat()
        with patch.object(api, 'call', side_effect=rows), self.assertRaisesRegex(pilot.Refused, 'run is too old'):
            api.report((ISSUE, PROJECT), receipt, lambda: False)

    def test_read_only_completion_uses_one_status_and_receipt_patch(self):
        policy = {**POLICY, 'complete_read_only_issue_id': ISSUE}
        api = pilot.PaperclipAPI(policy, request())
        body = (f'DevStack synthetic PC-01 | passed | run {RUN} | session {SID} | generation {GENERATION}'
                ' | read-only | probe | A marker verified | write denied (EROFS)')
        comment = {'id': COMMENT, 'issueId': ISSUE, 'authorAgentId': AGENT, 'createdByRunId': RUN, 'body': body}
        saved = {'id': ISSUE, 'companyId': COMPANY, 'projectId': PROJECT, 'assigneeAgentId': AGENT,
                 'status': 'done', 'comment': comment}
        receipt = {'outcome': 'passed', 'session_id': SID, 'generation': GENERATION, 'profile': 'read-only',
                   'mode': 'probe', 'operation': 'write denied (EROFS)', '_complete_read_only': True}
        rows = api_rows()
        rows[-1]['status'] = 'in_progress'
        for response, error in ((saved, None), ({**saved, 'status': 'todo'}, pilot.Refused),
                                ({**saved, 'comment': {**comment, 'createdByRunId': OTHER}}, pilot.Refused),
                                (ConnectionError('ambiguous'), ConnectionError)):
            with self.subTest(response=response), patch.object(pilot, 'load_policy', return_value=policy), \
                    patch.object(api, 'call', side_effect=[*rows, response]) as read:
                if error:
                    with self.assertRaises(error):
                        api.report((ISSUE, PROJECT), receipt.copy(), lambda: False)
                else:
                    self.assertEqual(api.report((ISSUE, PROJECT), receipt.copy(), lambda: False), COMMENT)
                self.assertEqual(read.call_count, 5)
                read.assert_called_with('issues/' + ISSUE, {'status': 'done', 'comment': body}, method='PATCH')

        for latest, status in ((POLICY, 'in_progress'), (policy, 'blocked'), (policy, 'done')):
            rows[-1]['status'] = status
            with self.subTest(status=status, policy=latest), patch.object(pilot, 'load_policy', return_value=latest), \
                    patch.object(api, 'call', side_effect=rows) as read, self.assertRaises(pilot.Refused):
                api.report((ISSUE, PROJECT), receipt.copy(), lambda: False)
            self.assertEqual(read.call_count, 4)

        stopped = (f'DevStack synthetic PC-01 | stopped | run {RUN} | session {SID} | generation {GENERATION}'
                   ' | read-only | probe')
        with patch.object(api, 'call', side_effect=[*rows, {**comment, 'body': stopped}]) as read:
            self.assertEqual(api.report((ISSUE, PROJECT), {**receipt, 'outcome': 'stopped'}, lambda: False), COMMENT)
        self.assertEqual(read.call_args.args[0], 'issues/' + ISSUE + '/comments')

    def test_completion_transport_uses_pinned_peer_and_accepts_patch_200(self):
        certificate = b'synthetic leaf certificate'
        policy = {**POLICY, 'api_cert_sha256': hashlib.sha256(certificate).hexdigest()}
        api = pilot.PaperclipAPI(policy, request())
        conn = Mock()
        conn.sock.getpeercert.return_value = certificate
        response = conn.getresponse.return_value
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.status = 200
        response.headers.get_content_type.return_value = 'application/json'
        response.read.return_value = b'{"status":"done"}'
        with patch.object(pilot.http.client, 'HTTPSConnection', return_value=conn):
            self.assertEqual(api.call('issues/' + ISSUE, {'status': 'done'}, method='PATCH'), {'status': 'done'})
        conn.request.assert_called_once_with('PATCH', '/api/issues/' + ISSUE, b'{"status": "done"}',
                                             {**api.headers, 'Content-Type': 'application/json'})


class PaperclipDispatch(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))
        self.enterContext(patch.object(pilot, 'load_policy', return_value=POLICY))
        self.enterContext(patch.object(caps, 'read', return_value={
            'profile': 'developer', 'revision': 'd' * 32, 'draining': False,
            'binding': caps.project_binding(LOCAL, POLICY)}))

    def test_replay_claim_is_exclusive_across_reopen(self):
        with tempfile.TemporaryDirectory() as work, patch.object(sessions, 'SESSION_STATE', Path(work) / 'sessions'), \
                patch.object(sessions, 'private_directory'):
            pilot.claim_run(RUN)
            with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                pilot.claim_run(RUN)
            pilot.claim_run(OTHER)
            self.assertEqual({path.name for path in (Path(work) / 'paperclip-pc01-runs').iterdir()}, {RUN, OTHER})

    def test_subscription_claim_is_exclusive_across_run_ids(self):
        with tempfile.TemporaryDirectory() as work, patch.object(sessions, 'SESSION_STATE', Path(work) / 'sessions'), \
                patch.object(sessions, 'private_directory'):
            pilot.claim_run(RUN)
            pilot.claim_run(ISSUE, subscription=True)
            pilot.claim_run(OTHER)
            with self.assertRaisesRegex(pilot.Refused, 'assignment was already claimed'):
                pilot.claim_run(ISSUE, subscription=True)

    def test_subscription_diagnostic_reports_only_allowed_fields_or_unknown(self):
        marker = b'Paperclip subscription failure: turn-start turn=send-started app=pending exec=-9\n'
        extended = (b'Paperclip subscription failure: thread-start turn=not-started app=pending exec=-9 '
                    b'thread_start=lease-expired thread_budget_ms=700\n')
        private = b'Bearer fixture-secret /private/workspace private@example.invalid'
        for raw, expected in (
                (private + b'\n' + marker + private, 'turn-start turn=send-started app=pending exec=-9'),
                (private + b'\n' + extended + private,
                 'thread-start turn=not-started app=pending exec=-9 thread_start=lease-expired thread_budget_ms=700'),
                (extended.replace(b'lease-expired', b'invented-state'),
                 'unavailable turn=unknown app=unknown exec=unknown'),
                (extended.replace(b'700', b'120000'),
                 'thread-start turn=not-started app=pending exec=-9 thread_start=lease-expired thread_budget_ms=120000'),
                (extended.replace(b'700', b'120001'), 'unavailable turn=unknown app=unknown exec=unknown'),
                (extended.rstrip() + b' ' + private + b'\n', 'unavailable turn=unknown app=unknown exec=unknown'),
                (marker.rstrip() + b' ' + private + b'\n', 'unavailable turn=unknown app=unknown exec=unknown'),
                (marker.replace(b'turn-start', b'private-workspace'), 'unavailable turn=unknown app=unknown exec=unknown'),
                (marker.replace(b'send-started', b'invented-state'), 'unavailable turn=unknown app=unknown exec=unknown'),
                (OSError(private), 'unavailable turn=unknown app=unknown exec=unknown')):
            with self.subTest(expected=expected), redirect_stderr(io.StringIO()) as output, \
                    patch.object(pilot.os, 'pread', side_effect=[raw]) as read:
                pilot.report_subscription_failure(72)
                read.assert_called_once_with(72, 4096, 0)
                self.assertEqual(output.getvalue(), f'DevStack PC-01 subscription diagnostic: {expected}\n')

    def test_subscription_diagnostic_reads_pinned_output_after_exact_stop_attempt(self):
        marker = {'mode': pilot.CODEX_SUBSCRIPTION,
                  'deadline': time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 2_000_000_000}
        line = (b'Paperclip subscription failure: thread-start turn=not-started app=pending exec=-9 '
                b'thread_start=rpc-rejected thread_budget_ms=700\n')
        for stop_failed in (False, True):
            with self.subTest(stop_failed=stop_failed), tempfile.TemporaryDirectory() as work:
                path = Path(work) / 'output'
                path.touch()
                fd = os.open(path, os.O_RDONLY)
                conn, wrapper = socket.socketpair()
                log = io.StringIO()

                def stop(session, run, output_fd, **_):
                    self.assertEqual((session, run, output_fd), (SID, RUN, fd))
                    self.assertEqual(log.getvalue(), '')
                    path.write_bytes(line)
                    path.unlink()
                    path.write_bytes(b'private replacement data')
                    if stop_failed:
                        raise sessions.SessionError('synthetic stop failure')
                    return {'settlement': 'confirmed', 'outcome': 'stopped'}

                reserved = {'session_id': SID, 'outcome': 'stopped'}, (marker, fd)
                with conn, wrapper, redirect_stderr(log), \
                        patch.object(pilot, 'reserve_probe', return_value=reserved), \
                        patch.object(sessions, 'stop_paperclip_run', side_effect=stop) as settle:
                    wrapper.close()
                    if stop_failed:
                        with self.assertRaisesRegex(sessions.SessionError, 'synthetic stop failure'):
                            pilot.run_probe(conn, SimpleNamespace(run=RUN), (ISSUE, PROJECT))
                    else:
                        result = pilot.run_probe(conn, SimpleNamespace(run=RUN), (ISSUE, PROJECT))
                        self.assertEqual(result['outcome'], 'stopped')
                settle.assert_called_once()
                self.assertEqual(log.getvalue(), 'DevStack PC-01 subscription diagnostic: thread-start '
                                 'turn=not-started app=pending exec=-9 thread_start=rpc-rejected thread_budget_ms=700\n')
                with self.assertRaises(OSError):
                    os.fstat(fd)

    def test_subscription_terminal_dispatch_reports_unit_start_refusal_without_private_details(self):
        policy = {**POLICY, 'codex_subscription': {'issue_id': ISSUE, 'account_sha256': 'a' * 64}}
        api = SimpleNamespace(policy=policy, run=RUN)
        approval = caps.project_binding(LOCAL, policy)
        cap = {'profile': 'read-only', 'revision': 'd' * 32, 'draining': False, 'binding': approval}
        grant = {'session_id': SID, 'generation': GENERATION, 'profile': 'read-only'}
        permit = {'request': grant, 'binding': {'path': '/tmp/executor-accept-paperclip-a'},
                  'paperclip_binding': approval}
        session = SimpleNamespace(request=lambda: grant, entry={'state': 'authorized', 'paperclip_binding': approval})
        with patch.object(pilot, 'admission_locks', return_value=nullcontext(123)), \
                patch.object(pilot, 'load_policy', return_value=policy), patch.object(pilot, 'claim_run') as claim, \
                patch.object(caps, 'read', return_value=cap), patch.object(sessions, 'Journal'), \
                patch.object(sessions, 'read_permit', return_value=permit), \
                patch.object(sessions, 'lookup', return_value=session), \
                patch.object(sessions, 'dispatch', return_value={'state': 'failed', 'reason': 'private detail'}) as dispatch, \
                patch.object(sessions, 'private_file') as output_file, redirect_stderr(io.StringIO()) as log:
            self.assertEqual(pilot.reserve_probe(None, api, (ISSUE, PROJECT), None, 'fixture'),
                             ({'outcome': 'probe-failed'}, None))
        dispatch.assert_called_once()
        claim.assert_any_call(ISSUE, deadline=123, subscription=True)
        output_file.assert_not_called()
        self.assertEqual(log.getvalue(),
                         'DevStack PC-01 subscription diagnostic: unit-start-refused turn=not-started app=not-started exec=not-started\n')

    def test_subscription_rejects_other_issue_before_claim_or_reporting(self):
        policy = {**POLICY, 'codex_subscription': {'issue_id': ISSUE, 'account_sha256': 'a' * 64}}
        api = Mock(policy=policy, run=RUN)
        api.active_context.return_value = (OTHER, PROJECT)
        api.report.return_value = COMMENT
        conn = Mock()
        conn.recv.return_value = json.dumps(request()).encode() + b'\n'
        with patch.object(pilot, 'peer_uid', return_value=1000), patch.object(pilot, 'peer_gone', return_value=False), \
                patch.object(pilot, 'PaperclipAPI', return_value=api), \
                patch.object(pilot, 'admission_locks', return_value=nullcontext(123)), \
                patch.object(pilot, 'load_policy', return_value=policy), \
                patch.object(pilot, 'claim_run') as claim, \
                patch.object(caps, 'project_binding') as project_binding, \
                patch.object(caps, 'read') as read_cap, \
                patch.object(sessions, 'Journal') as journal, \
                patch.object(sessions, 'read_permit') as read_permit, \
                patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'outside the subscription pilot'):
                pilot.serve(conn, 1000)
        for operation in (claim, project_binding, read_cap, journal, read_permit, dispatch, api.report, conn.sendall):
            operation.assert_not_called()

    def test_subscription_policy_is_revalidated_under_admission_lock(self):
        policy = {**POLICY, 'codex_subscription': {'issue_id': ISSUE, 'account_sha256': 'a' * 64}}
        changed = {**policy, 'codex_subscription': {**policy['codex_subscription'], 'issue_id': OTHER}}
        api = SimpleNamespace(policy=policy, run=RUN)
        with patch.object(pilot, 'admission_locks', return_value=nullcontext(123)), \
                patch.object(pilot, 'load_policy', return_value=changed), \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'mapping changed'):
                pilot.reserve_probe(None, api, (ISSUE, PROJECT), None, 'fixture')
        claim.assert_not_called()
        dispatch.assert_not_called()

    def test_subscription_needs_exact_read_only_grant(self):
        workspace = '123e4567-e89b-42d3-a456-426614174000'
        policy = {**POLICY, 'projects': {PROJECT: LOCAL},
                  'codex_subscription': {'issue_id': ISSUE, 'account_sha256': 'a' * 64,
                                         'business_prolite_workspace_id': workspace}}
        api = SimpleNamespace(policy=policy, run=RUN)
        approval = caps.project_binding(LOCAL, policy)
        cap = {'profile': 'read-only', 'revision': 'd' * 32, 'draining': False, 'binding': approval}
        for profile, slug in (('developer', 'executor-accept-paperclip-a'),
                              ('read-only', 'executor-accept-paperclip-b'),
                              ('read-only', 'executor-accept-paperclip-a')):
            grant = {'session_id': SID, 'generation': GENERATION, 'profile': profile}
            permit = {'request': grant, 'binding': {'path': '/tmp/' + slug, 'services': []},
                      'paperclip_binding': approval}
            session = SimpleNamespace(request=lambda: grant, output='fixture',
                                      entry={'state': 'authorized', 'paperclip_binding': approval})
            with self.subTest(profile=profile, slug=slug), \
                    patch.object(pilot, 'admission_locks', return_value=nullcontext(123)), \
                    patch.object(pilot, 'claim_run') as claim, patch.object(pilot, 'load_policy', return_value=policy), \
                    patch.object(caps, 'read', return_value=cap), patch.object(sessions, 'Journal'), \
                    patch.object(sessions, 'read_permit', return_value=permit), \
                    patch.object(sessions, 'lookup', return_value=session), \
                    patch.object(sessions, 'dispatch', return_value={'state': 'starting'}) as dispatch, \
                    patch.object(sessions, 'private_file', return_value=44), \
                    patch.object(pilot.time, 'clock_gettime_ns', return_value=1_000_000_000):
                pilot.reserve_probe(None, api, (ISSUE, PROJECT), None, 'fixture')
                eligible = profile == 'read-only' and slug.endswith('-a')
                if eligible:
                    self.assertEqual(dispatch.call_args.kwargs['paperclip']['mode'], pilot.CODEX_SUBSCRIPTION)
                    self.assertEqual(dispatch.call_args.kwargs['paperclip']['deadline'], 121_000_000_000)
                    self.assertEqual(dispatch.call_args.kwargs['paperclip']['account_sha256'], 'a' * 64)
                    self.assertEqual(dispatch.call_args.kwargs['paperclip']['business_prolite_workspace_id'], workspace)
                    self.assertEqual(claim.call_count, 2)
                    claim.assert_any_call(RUN, deadline=123)
                    claim.assert_any_call(ISSUE, deadline=123, subscription=True)
                else:
                    dispatch.assert_not_called()
                    claim.assert_called_once_with(RUN, deadline=123)

    def test_paperclip_worker_budget_preserves_wsl_network_and_fixture_isolated_loopback(self):
        cases = ((pilot.CODEX_SUBSCRIPTION, False, '120s', 122_000_000_000),
                 (native.MODE, False, '240000ms', 242_000_000_000),
                 (native.MODE, False, '30999ms', 32_999_900_000),
                 (pilot.CODEX_MODE, True, '25s', 27_000_000_000),
                 ('probe', False, '25s', 27_000_000_000))
        for mode, private, runtime, deadline in cases:
            profile = 'developer' if mode == native.MODE else 'read-only'
            session = sessions.DurableSession(Path('/unused'), SID, {'request': {'profile': profile}, 'nonce': 'fixture'})
            with (self.subTest(mode=mode, runtime=runtime),
                  patch.object(sessions, 'paperclip_run', return_value={'mode': mode, 'deadline': deadline}),
                  patch.object(sessions.time, 'clock_gettime_ns', return_value=2_000_000_000),
                  patch.object(sessions, 'run') as command):
                session.enqueue()
                argv = command.call_args.args[0]
                self.assertEqual('--property=PrivateNetwork=yes' in argv, private)
                self.assertIn('--property=KillMode=control-group', argv)
                self.assertIn(f'--property=RuntimeMaxSec={runtime}', argv)
                self.assertIn('--property=TimeoutStopSec=3s', argv)
                if mode == pilot.CODEX_SUBSCRIPTION:
                    from paperclip_codex_fixture import APP_FILE_BYTES
                    self.assertIn(f'--property=LimitFSIZE={sessions.EXECUTOR_FILE_BYTES}:{APP_FILE_BYTES}', argv)

    def test_native_enqueue_refuses_expired_or_submillisecond_budget(self):
        session = sessions.DurableSession(Path('/unused'), SID,
                                          {'request': {'profile': 'developer'}, 'nonce': 'fixture'})
        for deadline in (2_000_000_000, 2_000_999_999):
            marker = {'mode': native.MODE, 'deadline': deadline}
            with (self.subTest(deadline=deadline), patch.object(sessions, 'paperclip_run', return_value=marker),
                  patch.object(sessions.time, 'clock_gettime_ns', return_value=2_000_000_000),
                  patch.object(sessions, 'run') as command,
                  self.assertRaisesRegex(pilot.Refused, 'worker deadline elapsed')):
                session.enqueue()
            command.assert_not_called()

    def test_no_grant_never_dispatches(self):
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN)
        with conn, wrapper, patch.object(pilot, 'claim_run') as claim, \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=None), \
                patch.object(sessions, 'dispatch') as dispatch:
            self.assertEqual(pilot.run_probe(conn, api, (ISSUE, PROJECT)), {'outcome': 'denied'})
        claim.assert_called_once_with(RUN, deadline=ANY)
        dispatch.assert_not_called()

    def test_completion_authority_requires_the_named_read_only_probe_on_a(self):
        for assigned, slug, profile, expected in (
                (ISSUE, 'executor-accept-paperclip-a', 'read-only', True),
                (OTHER, 'executor-accept-paperclip-a', 'read-only', False),
                (ISSUE, 'executor-accept-paperclip-b', 'read-only', False),
                (ISSUE, 'executor-accept-paperclip-a', 'developer', False)):
            policy = {**POLICY, 'complete_read_only_issue_id': assigned}
            api = SimpleNamespace(policy=policy, run=RUN)
            approval = caps.project_binding(LOCAL, policy)
            cap = {'profile': 'developer', 'revision': 'd' * 32, 'draining': False, 'binding': approval}
            grant = {'session_id': SID, 'generation': GENERATION, 'profile': profile}
            permit = {'request': grant, 'binding': {'path': '/tmp/' + slug, 'services': []},
                      'paperclip_binding': approval}
            session = SimpleNamespace(request=lambda: grant, output='fixture',
                                      entry={'state': 'authorized', 'paperclip_binding': approval})
            with self.subTest(assigned=assigned, slug=slug, profile=profile), \
                    patch.object(pilot, 'admission_locks', return_value=nullcontext(123)), \
                    patch.object(pilot, 'claim_run') as claim, patch.object(pilot, 'load_policy', return_value=policy), \
                    patch.object(caps, 'read', return_value=cap), patch.object(sessions, 'Journal'), \
                    patch.object(sessions, 'read_permit', return_value=permit), \
                    patch.object(sessions, 'lookup', return_value=session), \
                    patch.object(sessions, 'dispatch', return_value={'state': 'starting'}), \
                    patch.object(sessions, 'private_file', return_value=44):
                result, _ = pilot.reserve_probe(None, api, (ISSUE, PROJECT), None, 'fixture')
                self.assertIs(result.get('_complete_read_only', False), expected)
                self.assertEqual(result['mode'], 'probe')
                claim.assert_called_once_with(RUN, deadline=123)

    def test_transient_registry_contention_rechecks_run_before_claiming(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        update_lock = self.enterContext(patch.object(sessions, 'update_read_lock', side_effect=nullcontext))
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN, active_context=Mock())
        with conn, wrapper, ExitStack() as reconciliation, \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'Journal'), \
                patch.object(sessions, 'read_permit', return_value=None):
            reconciliation.enter_context(sessions.registry_lock())

            def check_context(*, deadline):
                claim.assert_not_called()
                self.assertGreater(deadline, time.monotonic())
                reconciliation.close()
                return ISSUE, PROJECT

            api.active_context.side_effect = check_context
            self.assertEqual(pilot.run_probe(conn, api, (ISSUE, PROJECT)), {'outcome': 'denied'})
        self.assertEqual(api.active_context.call_count, 1)
        claim.assert_called_once_with(RUN, deadline=api.active_context.call_args.kwargs['deadline'])
        self.assertEqual(update_lock.call_count, 2)

    def test_registry_wait_refuses_changed_authority_before_claiming(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN, active_context=Mock(return_value=(OTHER, PROJECT)))
        with conn, wrapper, sessions.registry_lock(), \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'task changed'):
                pilot.run_probe(conn, api, (ISSUE, PROJECT))
        self.assertEqual(api.active_context.call_count, 1)
        claim.assert_not_called()
        dispatch.assert_not_called()

    def test_reauthorization_started_near_expiry_uses_remaining_budget(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        conn, wrapper = socket.socketpair()
        api = pilot.PaperclipAPI(POLICY, request())
        clock = Mock(return_value=100.0)
        tcp = Mock()

        def wait_for_peer(_conn, _seconds=0):
            clock.return_value = 101.99
            return False

        def connect(_address, *, timeout):
            self.assertAlmostEqual(timeout, 0.01)
            clock.return_value = 102.0
            return nullcontext(tcp)

        with conn, wrapper, sessions.registry_lock(), patch.object(pilot.time, 'monotonic', clock), \
                patch.object(pilot, 'peer_gone', side_effect=wait_for_peer), \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(pilot.socket, 'create_connection', side_effect=connect) as dial, \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'admission deadline expired'):
                pilot.run_probe(conn, api, (ISSUE, PROJECT))
        self.assertEqual(dial.call_count, 1)
        tcp.settimeout.assert_not_called()
        claim.assert_not_called()
        dispatch.assert_not_called()

    def test_expiry_after_registry_lock_acquisition_prevents_claim(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        conn, wrapper = socket.socketpair()
        clock = Mock(return_value=100.0)
        api = SimpleNamespace(policy=POLICY, run=RUN, active_context=Mock())
        registry_lock = sessions.registry_lock

        @contextmanager
        def slow_acquire(*, blocking):
            with registry_lock(blocking=blocking):
                clock.return_value = 102.0
                yield

        with conn, wrapper, patch.object(pilot.time, 'monotonic', clock), \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'registry_lock', side_effect=slow_acquire), \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'admission deadline expired'):
                pilot.run_probe(conn, api, (ISSUE, PROJECT))
        api.active_context.assert_not_called()
        claim.assert_not_called()
        dispatch.assert_not_called()

    def test_replay_capacity_check_crossing_deadline_leaves_no_claim_or_dispatch(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        self.enterContext(patch.object(sessions, 'SESSION_STATE', work / 'sessions'))
        self.enterContext(patch.object(sessions, 'private_directory'))
        pilot.claim_run(OTHER)
        claim = pilot.ledger_path(RUN)
        conn, wrapper = socket.socketpair()
        clock = Mock(return_value=100.0)
        api = SimpleNamespace(policy=POLICY, run=RUN)
        grant = {'project_id': LOCAL, 'session_id': SID, 'generation': GENERATION, 'profile': 'read-only'}
        permit = {'request': grant, 'binding': {'path': '/tmp/executor-accept-paperclip-a'}}
        session = SimpleNamespace(request=lambda: grant, entry={'state': 'authorized'})
        statvfs = os.statvfs

        def capacity(directory):
            if directory == claim.parent:
                clock.return_value = 100.0 + pilot.REGISTRY_WAIT_SECONDS
            return statvfs(directory)

        with conn, wrapper, patch.object(pilot.time, 'monotonic', clock), \
                patch.object(os, 'statvfs', capacity), patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=permit), \
                patch.object(sessions, 'lookup', return_value=session), \
                patch.object(sessions, 'dispatch', return_value={'state': 'failed'}) as dispatch:
            with self.assertRaisesRegex(pilot.Refused, 'admission deadline expired'):
                pilot.run_probe(conn, api, (ISSUE, PROJECT))
        self.assertTrue(pilot.ledger_path(OTHER).is_file())
        self.assertFalse(claim.exists())
        dispatch.assert_not_called()

    def test_registry_wait_expires_or_stops_on_peer_loss_without_claiming(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        use_disposable_registry(self, work)
        for disconnect, message in ((False, 'admission deadline expired'), (True, 'wrapper disconnected')):
            with self.subTest(disconnect=disconnect):
                conn, wrapper = socket.socketpair()
                api = SimpleNamespace(policy=POLICY, run=RUN, active_context=Mock())
                with conn, wrapper, sessions.registry_lock(), patch.object(pilot, 'REGISTRY_WAIT_SECONDS', 0.05), \
                        patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                        patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
                    if disconnect:
                        wrapper.close()
                    with self.assertRaisesRegex(pilot.Refused, message):
                        pilot.run_probe(conn, api, (ISSUE, PROJECT))
                api.active_context.assert_not_called()
                claim.assert_not_called()
                dispatch.assert_not_called()

    def test_disconnect_after_dispatch_settles_only_open_invocation(self):
        conn, wrapper = socket.socketpair()
        api = SimpleNamespace(policy=POLICY, run=RUN)
        grant = {'project_id': LOCAL, 'session_id': SID, 'generation': GENERATION, 'profile': 'developer'}
        binding = caps.project_binding(LOCAL, POLICY)
        permit = {'request': grant, 'binding': {'path': '/home/test/projects/executor-accept-paperclip-a', 'services': []},
                  'paperclip_binding': binding}
        with conn, wrapper, tempfile.NamedTemporaryFile() as output:
            session = Mock(output=Path(output.name), entry={'state': 'authorized', 'paperclip_binding': binding})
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
                    patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=permit), \
                    patch.object(sessions, 'lookup', return_value=session), \
                    patch.object(sessions, 'private_file', side_effect=lambda *_args: os.dup(output.fileno())), \
                    patch.object(sessions, 'dispatch', side_effect=start_and_drop), \
                    patch.object(sessions, 'paperclip_run', side_effect=marker), \
                    patch.object(sessions, 'stop_paperclip_run',
                                 return_value={'settlement': 'confirmed', 'outcome': 'stopped'}) as settle:
                result = pilot.run_probe(conn, api, (ISSUE, PROJECT))
            self.assertEqual(result, {'outcome': 'stopped', 'session_id': SID, 'generation': GENERATION,
                                      'profile': 'developer', 'mode': 'probe'})
            self.assertEqual(settle.call_args.args[:2], (SID, RUN))
            self.assertEqual(settle.call_args.kwargs['expected_marker'], dispatch.call_args.kwargs['paperclip'])
            with self.assertRaises(OSError):
                os.fstat(settle.call_args.args[2])

    def test_exact_stop_rejects_successor_and_replaced_output(self):
        with tempfile.NamedTemporaryFile() as old, tempfile.NamedTemporaryFile() as current:
            session = SimpleNamespace(entry={'state': 'running'}, output=Path(current.name))
            with patch.object(sessions, 'paperclip_run', return_value={'run_id': OTHER}), \
                    patch.object(sessions, 'return_to_grant', return_value={'state': 'authorized'}) as keep:
                with self.assertRaisesRegex(sessions.SessionError, 'no longer active'):
                    sessions.settle_paperclip(None, session, RUN, old.fileno())
                with self.assertRaisesRegex(sessions.SessionError, 'changed'):
                    sessions.settle_paperclip(None, session, OTHER, old.fileno())
                keep.assert_not_called()
                sessions.settle_paperclip(None, session, OTHER, current.fileno())
                keep.assert_called_once_with(None, session, paperclip={'run_id': OTHER}, outcome='stopped', proof=None)

    def test_exact_stop_can_read_a_previous_run_receipt_without_touching_successor(self):
        session = SimpleNamespace(session_id=SID, entry={'state': 'running'})
        receipt = {'session_id': SID, 'run_id': RUN, 'settlement': 'confirmed', 'outcome': 'stopped'}
        with patch.object(sessions, 'paperclip_run', return_value={'run_id': OTHER}), \
                patch.object(pilot, 'read_settlement', return_value=receipt) as read, \
                patch.object(sessions, 'return_to_grant') as stop:
            self.assertEqual(sessions.settle_paperclip(None, session, RUN), receipt)
        read.assert_called_once_with(RUN, SID)
        stop.assert_not_called()

    def test_open_invocation_does_not_record_stop_when_cleanup_is_unconfirmed(self):
        session = SimpleNamespace(entry={'state': 'running'})
        unknown = {'state': 'recovery_required'}
        with patch.object(sessions, 'paperclip_run', return_value={'run_id': RUN}), \
                patch.object(sessions, 'return_to_grant', return_value=unknown), \
                patch.object(pilot, 'record_settlement') as record:
            self.assertEqual(sessions.settle_paperclip(None, session, RUN), unknown)
        record.assert_not_called()

    def test_probe_result_allows_only_expected_mount_denial_and_fixed_changes(self):
        base = {'schema': 'devstack-pc01-probe-v1', 'marker': 'devstack-pc01:project-a'}
        for profile, fields, expected in (
                ('read-only', {'create': 'denied', 'errno': 'EROFS'}, 'write denied (EROFS)'),
                ('read-only', {'create': 'denied', 'errno': 'EACCES'}, None),
                ('developer', {'create': 'verified', 'edit': 'verified', 'delete': 'verified'},
                 'create, edit and delete verified'),
                ('developer', {'create': 'verified', 'edit': 'verified', 'delete': 'verified', 'secret': 'x'}, None)):
            with self.subTest(profile=profile, fields=fields), tempfile.TemporaryFile() as output:
                output.write(b'ready 23 34\n' + json.dumps({**base, 'write': fields}).encode() + b'\ncomplete 99\n')
                output.flush()
                self.assertEqual(pilot.operation(output.fileno(), (23, 34), profile, 'probe', 100), expected)
                self.assertIsNone(pilot.operation(output.fileno(), (23, 34), profile, 'probe', 99))

    def test_common_admission_excludes_pilot_and_existing_checkout_writers_in_either_order(self):
        root = {'source': [[8, 72, 0, 0, 0]]}
        for incoming, active, incoming_pilot in (('developer', sessions.CHECKOUT_RW, True),
                                                ('developer', 'developer', True),
                                                ('developer', 'developer', False),
                                                (sessions.CHECKOUT_RW, 'developer', False)):
            with self.subTest(incoming=incoming, active=active, pilot_first=not incoming_pilot):
                # Two IDs alias the same pinned checkout in this synthetic journal.
                entry = {'state': 'running', 'binding': root,
                         'request': {'project_id': LOCAL, 'profile': active}}
                state = 'reserved' if incoming == sessions.CHECKOUT_RW else 'authorized'
                session = Mock(session_id=SID, entry={'state': state})
                session.request.return_value = {'project_id': 'd' * 32, 'profile': incoming}
                journal = SimpleNamespace(records={GENERATION: entry}, base=Path('/unused'))
                pilot_marker = {'run_id': RUN}
                with patch.object(sessions, 'paperclip_run', return_value=None if incoming_pilot else pilot_marker), \
                        patch.object(sessions, 'stop', return_value={'state': 'failed'}) as stop:
                    if state == 'reserved':
                        self.assertEqual(sessions.enqueue(journal, session, [], root), {'state': 'failed'})
                        stop.assert_called_once_with(journal, session, 'start-failed')
                    else:
                        with self.assertRaisesRegex(sessions.SessionError, 'occupies the pilot checkout'):
                            sessions.enqueue(journal, session, [], root, paperclip=pilot_marker if incoming_pilot else None)
                        stop.assert_not_called()
                session.enqueue.assert_not_called()


class PaperclipSettlementRecovery(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = work / 'sessions'
        self.registry_lock = work / 'project-operations.lock'
        self.enterContext(patch.object(sessions, 'SESSION_STATE', self.base))
        self.enterContext(patch.object(sessions, 'PERMITS', work / 'permits'))
        use_disposable_registry(self, work)
        self.enterContext(patch.object(sessions, 'private_directory'))
        self.enterContext(patch.object(sessions, 'private_file', side_effect=lambda path, _:
                                      os.open(path, os.O_RDONLY | os.O_NOFOLLOW)))
        self.enterContext(patch.object(sessions, 'read_control_json', side_effect=lambda path:
                                      json.loads(path.read_bytes())))
        self.enterContext(patch.object(sessions.DurableSession, 'observe', return_value=('absent', None)))
        self.enterContext(patch.object(sessions.DurableSession, 'identity', return_value=[802, 803]))
        self.enterContext(patch.object(sessions, 'verified_binding'))
        self.drain = self.enterContext(patch.object(sessions, 'wait_for_cleanup'))
        journal = sessions.Journal(self.base)
        entry = authorized(SID, LOCAL, pilot.AGENT, GENERATION)
        entry.update(state='starting', invocation='e' * 32)
        sessions.publish_permit(entry)
        entry = journal.save(SID, {**entry, 'state': 'running'})
        session = sessions.DurableSession(self.base, SID, entry)
        session.record.mkdir(mode=0o700)
        (session.record / 'identity-s.json').touch(mode=0o600)
        self.marker = session.record / 'paperclip-pc01.json'
        self.output = session.output
        self.stage_run(RUN)

    def stage_run(self, run_id):
        self.marker.write_bytes(sessions.encoded({'run_id': run_id, 'mode': 'probe', 'deadline': 1}))
        self.marker.chmod(0o600)
        self.output.write_bytes(b'fixed synthetic output\n')
        self.output.chmod(0o600)
        pilot.claim_run(run_id)

    def reopen(self):
        journal = sessions.Journal(self.base)
        return journal, sessions.lookup(journal, SID)

    def stop_from_cli(self, run_id=RUN):
        return sessions.main(['stop-paperclip', SID, run_id])

    def stage_successor(self):
        journal, session = self.reopen()
        successor = {**session.entry, 'state': 'starting', 'invocation': 'f' * 32}
        sessions.publish_permit(successor)
        journal.save(SID, {**successor, 'state': 'running'})
        self.stage_run(OTHER)
        self.drain.reset_mock()

    def fail_registry_lock(self):
        self.registry_lock.unlink(missing_ok=True)
        self.registry_lock.mkdir()

    def assert_successor_untouched(self):
        current = sessions.read_permit(sessions.permit_path(LOCAL, pilot.AGENT))
        self.assertEqual(current['invocation'], 'f' * 32)
        self.assertEqual(json.loads(self.marker.read_bytes())['run_id'], OTHER)
        self.assertTrue(self.output.exists())
        self.drain.assert_not_called()

    def test_exact_stop_drains_subscription_with_the_full_budget_still_available(self):
        deadline = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 120_000_000_000
        self.marker.write_bytes(sessions.encoded({
            'run_id': RUN, 'mode': pilot.CODEX_SUBSCRIPTION, 'deadline': deadline,
            'account_sha256': 'a' * 64, 'cap_revision': 'd' * 32, 'paperclip_binding': 'e' * 64,
        }))
        with patch.object(sessions, 'paperclip_cap_stop_reason', return_value=None):
            receipt = self.stop_from_cli()
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']),
                         ('authorized', 'stopped', 'confirmed'))
        self.drain.assert_called()
        self.assertFalse(self.marker.exists())
        self.assertGreater(pilot.seconds_left(deadline), 100)

    def test_intent_write_failure_leaves_exact_marker_and_unconfirmed_receipt(self):
        with patch.object(pilot, 'prepare_settlement', side_effect=OSError('ledger unavailable')):
            with self.assertRaisesRegex(OSError, 'ledger unavailable'):
                self.stop_from_cli()
        self.drain.assert_called_once()
        self.assertTrue(self.output.exists())
        self.assertTrue(self.marker.exists())
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertEqual(self.stop_from_cli()['settlement'], 'confirmed')
        self.assertFalse(self.marker.exists())

    def test_interrupted_grant_checkpoint_recovers_original_outcome_without_output(self):
        journal, session = self.reopen()
        with patch.object(journal, 'save', side_effect=OSError('journal unavailable')):
            with self.assertRaisesRegex(OSError, 'journal unavailable'):
                sessions.settle_paperclip(journal, session, RUN, outcome='timed-out')
        self.assertEqual(pilot.settlement_entry(RUN, SID)['settlement'], 'prepared')
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.output.exists())
        receipt = self.stop_from_cli()
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']),
                         ('authorized', 'timed-out', 'confirmed'))
        self.assertFalse(self.marker.exists())

    def test_publication_failure_after_authorization_recovers_then_leaves_successor_alone(self):
        with patch.object(pilot, 'record_settlement', side_effect=OSError('receipt unavailable')):
            with self.assertRaisesRegex(OSError, 'receipt unavailable'):
                self.stop_from_cli()
        journal, session = self.reopen()
        self.assertEqual(session.entry['state'], 'authorized')
        self.assertTrue(self.marker.exists())
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        with self.assertRaisesRegex(sessions.SessionError, 'no longer available'):
            sessions.dispatch(journal, SID, LOCAL, GENERATION, pilot.AGENT, 'read-only',
                              paperclip={'cap_revision': '1' * 32})
        receipt = sessions.refresh(journal, session)
        self.assertEqual(receipt['settlement'], 'confirmed')
        self.assertFalse(self.marker.exists())

        self.stage_successor()
        self.assertEqual(self.stop_from_cli(), receipt)
        self.assertEqual(self.reopen()[1].entry['invocation'], 'f' * 32)
        self.assertTrue(self.output.exists())
        self.drain.assert_not_called()

    def test_stale_cli_stop_during_lock_failure_returns_history_without_withdrawal(self):
        receipt = self.stop_from_cli()
        self.stage_successor()
        self.fail_registry_lock()
        self.assertEqual(self.stop_from_cli(), receipt)
        with self.assertRaises(IsADirectoryError):
            self.stop_from_cli(COMMENT)
        self.assert_successor_untouched()

    def test_unreadable_journal_cannot_authorize_exact_stop_even_with_current_marker(self):
        receipt = self.stop_from_cli()
        self.stage_successor()
        (self.base / 'journal.json').write_bytes(b'invalid journal checkpoint')
        self.assertEqual(self.stop_from_cli(), receipt)
        with self.assertRaisesRegex(sessions.SessionError, 'journal requires administrator recovery'):
            self.stop_from_cli(OTHER)
        self.assert_successor_untouched()

    def test_stale_broker_finalizer_with_failed_lock_returns_history_without_withdrawal(self):
        old_marker = json.loads(self.marker.read_bytes())
        output_fd = os.open(self.output, os.O_RDONLY)
        try:
            self.stop_from_cli()
            self.stage_successor()
            self.fail_registry_lock()
            broker_fd = os.dup(output_fd)
            conn, wrapper = socket.socketpair()
            with conn, wrapper:
                wrapper.close()
                reservation = ({'session_id': SID, 'outcome': 'stopped'}, (old_marker, broker_fd))
                with patch.object(pilot, 'reserve_probe', return_value=reservation):
                    self.assertEqual(pilot.run_probe(conn, SimpleNamespace(run=RUN), (ISSUE, PROJECT))['outcome'],
                                     'stopped')
            with self.assertRaises(OSError):
                os.fstat(broker_fd)
            self.assert_successor_untouched()
        finally:
            os.close(output_fd)

    def test_receipt_rename_without_directory_sync_keeps_marker_until_successful_retry(self):
        ledger = pilot.ledger_path(RUN)
        sync = sessions.sync_directory

        def fail_confirmed_directory(path):
            if path == ledger.parent and json.loads(ledger.read_bytes())['settlement'] == 'confirmed':
                raise OSError('receipt directory sync failed')
            sync(path)

        with patch.object(sessions, 'sync_directory', side_effect=fail_confirmed_directory):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, 'receipt directory sync failed'):
                    self.stop_from_cli()
                self.assertTrue(self.marker.exists())
        self.assertEqual(self.stop_from_cli()['settlement'], 'confirmed')
        self.assertFalse(self.marker.exists())

    def test_revoked_worker_receipt_recovers_after_terminal_checkpoint(self):
        journal, session = self.reopen()
        with patch.object(pilot, 'record_settlement', side_effect=OSError('receipt unavailable')):
            with self.assertRaisesRegex(OSError, 'receipt unavailable'):
                sessions.stop(journal, session, 'revoked')
        self.assertIsNone(sessions.read_permit(sessions.permit_path(LOCAL, pilot.AGENT)))
        self.assertTrue(self.marker.exists())
        self.assertIsNone(pilot.read_settlement(RUN, SID))
        receipt = self.stop_from_cli()
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']),
                         ('finished', 'revoked', 'confirmed'))
        self.assertFalse(self.marker.exists())

    def test_interrupted_revocation_recovers_requested_reason_before_terminal_intent(self):
        journal, session = self.reopen()
        with patch.object(sessions, 'drain_known', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                sessions.stop(journal, session, 'revoked')
        pending = self.reopen()[1].entry
        self.assertEqual((pending['state'], pending['stop_reason']), ('stopping', 'revoked'))
        self.assertIsNone(pilot.settlement_entry(RUN, SID))
        self.assertIsNone(sessions.read_permit(sessions.permit_path(LOCAL, pilot.AGENT)))

        with patch.object(sessions, 'wait_for_cleanup', side_effect=sessions.CleanupPending('cleanup-unconfirmed')):
            self.assertEqual(self.stop_from_cli()['state'], 'recovery_required')
        self.assertEqual(self.reopen()[1].entry['stop_reason'], 'revoked')
        receipt = self.stop_from_cli()
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']),
                         ('finished', 'revoked', 'confirmed'))
        self.assertNotIn('stop_reason', self.reopen()[1].entry)

    def test_exact_retry_preserves_revocation_already_fenced_in_boot_store(self):
        _, session = self.reopen()
        permit = sessions.permit_path(LOCAL, pilot.AGENT)
        self.assertIsNotNone(sessions.withdraw(permit, session.entry))
        self.assertEqual(self.reopen()[1].entry['state'], 'running')
        receipt = self.stop_from_cli()
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']),
                         ('finished', 'revoked', 'confirmed'))

    def test_controller_restart_recovers_revoke_after_withdrawal_before_stopping_checkpoint(self):
        journal, session = self.reopen()
        withdraw = sessions.withdraw
        receipt_paths = []

        def interrupt_after_rename(*args, **kwargs):
            receipt_paths.append(withdraw(*args, **kwargs))
            raise KeyboardInterrupt

        # Run the real stop/withdraw path through the rename, then interrupt
        # before stop can write the stopping journal record or drain.
        with sessions.registry_lock(), patch.object(sessions, 'withdraw', side_effect=interrupt_after_rename):
            with self.assertRaises(KeyboardInterrupt):
                sessions.stop(journal, session, 'revoked')
        self.assertEqual(self.reopen()[1].entry['state'], 'running')
        self.assertIsNone(pilot.settlement_entry(RUN, SID))
        self.assertIsNone(sessions.read_permit(sessions.permit_path(LOCAL, pilot.AGENT)))
        receipt_path, = receipt_paths
        self.assertTrue(receipt_path.is_file())
        self.drain.assert_not_called()

        # Reopen the on-disk journal through the daemon's restart path.
        # Only OS worker observation and resource inventory are simulated.
        journal_type = sessions.Journal
        with sessions.registry_lock(), \
                patch.object(sessions, 'Journal', side_effect=lambda: journal_type(self.base)), \
                patch.object(sessions, 'resource_units', return_value=set()):
            sessions.reconcile(restart=True)
        self.drain.assert_called_once()
        self.assertFalse(receipt_path.exists())
        terminal = self.reopen()[1].entry
        self.assertEqual((terminal['state'], terminal['reason']), ('finished', 'revoked'))
        self.assertEqual(self.stop_from_cli()['outcome'], 'revoked')
        self.assertFalse(self.marker.exists())

    def test_pending_success_cannot_publish_after_grant_restoration_fails(self):
        journal, session = self.reopen()
        with patch.object(journal, 'save', side_effect=OSError('journal unavailable')):
            with self.assertRaisesRegex(OSError, 'journal unavailable'):
                sessions.settle_paperclip(journal, session, RUN, outcome='passed', proof='write denied (EROFS)')
        self.assertEqual(pilot.settlement_entry(RUN, SID)['outcome'], 'passed')
        journal, session = self.reopen()
        with patch.object(sessions, 'verified_binding', side_effect=sessions.SessionError('binding lost')):
            receipt = sessions.settle_paperclip(journal, session, RUN)
        self.assertEqual((receipt['state'], receipt['outcome'], receipt['settlement']), ('failed', 'stopped', 'confirmed'))
        self.assertNotIn('operation', receipt)

    def test_replay_bookkeeping_keeps_one_reusable_scratch_slot(self):
        path = pilot.ledger_path(RUN)
        scratch = path.with_name('.settlement.tmp')
        scratch.write_bytes(b'interrupted earlier write')
        pilot.claim_run(OTHER)
        for blocks, inodes in ((0, 100), (100, 1)):
            space = SimpleNamespace(f_favail=inodes, f_bavail=blocks, f_frsize=4096)
            with patch.object(os, 'statvfs', return_value=space):
                with self.assertRaisesRegex(pilot.Refused, 'ledger capacity'):
                    pilot.claim_run(COMMENT)
                self.assertFalse(pilot.ledger_path(COMMENT).exists())
        self.assertEqual(scratch.read_bytes(), b'interrupted earlier write')
        self.stop_from_cli()
        self.assertEqual({p.name for p in path.parent.iterdir()}, {RUN, OTHER})


class InstalledAssignmentWitness(unittest.TestCase):
    def test_first_assignment_has_one_run_and_cannot_replace_board_retry(self):
        fixture = runpy.run_path(str(ROOT / 'tests/fixtures/paperclip-pc01/installed-smoke.py'))
        board = fixture['Paperclip']('http://fixture.invalid')
        row = {'runId': RUN, 'wakeupRequestId': COMMENT}
        detail = {'id': RUN, 'wakeupRequestId': COMMENT, 'issueId': ISSUE, 'agentId': AGENT,
                  'invocationSource': 'assignment'}
        initial = {'wakeReason': 'issue_assigned', 'source': 'issue.assigned_todo_liveness_dispatch'}

        def assign(context, rows=None, **changes):
            todo = {'id': ISSUE, 'status': 'todo', 'assigneeAgentId': None}
            board.request = Mock(side_effect=[todo, [], {**todo, 'assigneeAgentId': AGENT},
                                              rows or [row], {**detail, 'contextSnapshot': context, **changes}])
            return board.start_unassigned_task(AGENT, ISSUE, allow_initial_liveness=True)

        self.assertEqual(assign(initial), RUN)
        self.assertEqual(assign({**initial, 'source': 'issue.update'}), RUN)
        with self.assertRaises(AssertionError):
            assign({**initial, 'source': 'foreign'})
        with self.assertRaises(AssertionError):
            assign(initial, [row, {**row, 'runId': OTHER}])
        with self.assertRaises(AssertionError):
            assign(initial, id=OTHER)
        with self.assertRaises(AssertionError):
            assign(initial, retryOfRunId=OTHER)
        board.request = Mock(side_effect=[[row], {**detail, 'contextSnapshot': {
            **initial, 'previousRunId': OTHER, 'taskRetryRequestId': PROJECT}}])
        with self.assertRaises(AssertionError):
            board.wait_task_attempt(AGENT, ISSUE, previous_run=OTHER, retry_id=PROJECT)


class InstalledCancellationWitness(unittest.TestCase):
    def test_status_and_release_wait_for_confirmed_receipt_and_passive_marker_removal(self):
        for companion in (False, True):
            with self.subTest(companion=companion):
                self.check_cancellation(companion)

    def check_cancellation(self, companion):
        fixture = runpy.run_path(str(ROOT / 'tests/fixtures/paperclip-pc01/installed-smoke.py'))
        cancel = fixture['Cases'].cancel
        cgroup = '/fixture-cancel-group'
        grant = {'session_id': SID, 'project_id': LOCAL, 'agent_id': pilot.AGENT, 'profile': 'developer',
                 'generation': GENERATION, 'state': 'authorized'}
        prepared = {**grant, 'run_id': RUN, 'outcome': 'stopped', 'settlement': 'prepared'}
        confirmed = {**prepared, 'settlement': 'confirmed'}
        with tempfile.TemporaryDirectory() as work:
            state = Path(work) / 'sessions'
            marker = state / ('session-' + SID) / 'paperclip-pc01.json'
            marker.parent.mkdir(parents=True)
            marker.write_text(json.dumps({'run_id': RUN}))
            case = SimpleNamespace(arm=Mock(return_value=(ISSUE, RUN, cgroup)), session=SID, agent=AGENT,
                                   local={fixture['A']: LOCAL}, root=Path(work), release=Mock(), record=Mock(),
                                   status=Mock(), settlement=Mock(), paperclip=Mock())
            case.cancel_and_wait = fixture['Cases'].cancel_and_wait.__get__(case)
            browser = Path(work) / 'companion'
            if companion:
                browser.mkdir()
            case.paperclip.request.return_value = {'status': 'cancelled'}
            case.paperclip.receipts.return_value = []
            ledger = Mock(side_effect=[SimpleNamespace(returncode=0, stdout=data)
                                      for data in ('', json.dumps(prepared), json.dumps(confirmed))])
            probes = Mock(wraps=subprocess.run)

            def admin(*args, **kwargs):
                if args[0] == 'cat':
                    return ledger(*args, **kwargs)
                self.assertEqual(args[:5], ('/usr/bin/python3', '-I', '-S', '-B', '-c'))
                self.assertEqual(args[-2:], (marker, RUN))
                return probes(args, text=True, capture_output=True, check=True)

            def status():
                self.assertFalse(marker.exists(), 'status must not reconcile a still-present marker')
                return grant if ledger.call_count == 3 else {**grant, 'state': 'running'}

            case.status.side_effect = status

            def poll(observe, _label, timeout=30):
                self.assertEqual(timeout, 12)
                for _ in range(3):
                    case.status.assert_not_called()
                    case.settlement.assert_not_called()
                    case.release.assert_not_called()
                    self.assertFalse(observe())
                self.assertEqual(ledger.call_count, 3)
                if companion:
                    case.status.assert_not_called()
                    self.assertEqual(probes.call_count, 0)
                    browser.rmdir()
                    self.assertFalse(observe())
                self.assertEqual(probes.call_count, 1)
                case.status.assert_not_called()
                case.release.assert_not_called()
                marker.unlink()
                self.assertTrue(observe())

            with patch.dict(cancel.__globals__, {'until': poll, 'admin': admin, 'verify_drain': Mock(),
                                                'CONTROLLER_STATE': state}):
                if companion:
                    observed = case.cancel_and_wait(RUN, [Path(work) / 'worker', browser])
                    self.assertIn('controller_settled_ms', observed)
                else:
                    cancel(case)
            case.paperclip.cancel.assert_called_once_with(RUN)
            self.assertEqual(ledger.call_count, 3)
            ledger.assert_called_with('cat', fixture['LEDGER'] / RUN, check=False)
            self.assertEqual(probes.call_count, 2)
            case.status.assert_called_once_with()
            case.settlement.assert_not_called()
            if companion:
                case.release.assert_not_called()
            else:
                case.release.assert_called_once_with()
                self.assertIn('controller_settled_ms', case.record.call_args.kwargs)


class PaperclipWorkerLease(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))

    @staticmethod
    def deadline(seconds):
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME) + int(seconds * 1_000_000_000)

    def test_worker_waiting_for_authority_expires_without_controller_progress(self):
        sender, worker = socket.socketpair()
        with sender, worker:
            result = subprocess.run([sys.executable, '-I', '-S', '-c', pilot.WORKER, 'late-write',
                                     'rw', '/home/synthetic/projects', str(self.deadline(0.5))],
                                    stdin=worker, capture_output=True, timeout=4)
        self.assertIn(result.returncode, (-signal.SIGALRM, 124))
        self.assertEqual(result.stdout, b'')

    def test_worker_rechecks_elapsed_boot_time_after_lease_release(self):
        deadline = 5_000_000_000
        clock = ('import time\n'
                 f'readings = iter((0, {deadline}))\n'
                 'time.clock_gettime_ns = lambda _: next(readings)\n')
        sender, worker = socket.socketpair()
        with sender, worker:
            sender.sendall(b'+')
            result = subprocess.run([sys.executable, '-I', '-S', '-c', clock + pilot.WORKER, 'late-write',
                                     'rw', '/home/synthetic/projects', str(deadline)],
                                    stdin=worker, capture_output=True, timeout=4)
        self.assertEqual(result.returncode, 124)
        self.assertEqual(result.stdout, b'')

    def test_wrapper_disconnect_fences_an_open_lease_without_registry_progress(self):
        conn, wrapper = socket.socketpair()
        broker, worker = socket.socketpair()
        deadline = self.deadline(pilot.SUBSCRIPTION_WORKER_SECONDS)
        with conn, wrapper, broker, worker, pilot.WorkerLease(conn, broker, deadline) as lease:
            wrapper.close()
            worker.settimeout(2)
            self.assertEqual(worker.recv(1), b'')
            self.assertEqual(lease.reason, 'stopped')

    def test_timeout_independently_fences_an_open_lease(self):
        conn, wrapper = socket.socketpair()
        broker, worker = socket.socketpair()
        with conn, wrapper, broker, worker, pilot.WorkerLease(conn, broker, self.deadline(0.15)) as lease:
            worker.settimeout(2)
            self.assertEqual(worker.recv(1), b'')
            self.assertEqual(lease.reason, 'timed-out')

    def test_changed_paperclip_context_never_releases_the_waiting_worker(self):
        conn, wrapper = socket.socketpair()
        api = Mock(run=RUN)
        api.active_context.return_value = (OTHER, PROJECT)
        marker = {'run_id': RUN, 'deadline': self.deadline(4)}
        worker = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        with tempfile.TemporaryDirectory(dir='/tmp') as work, tempfile.TemporaryFile() as output, conn, wrapper, worker:
            def reserve(_, __, ___, listener, _revision):
                endpoint = work + '/lease'
                listener.bind(endpoint)
                listener.listen(1)
                worker.connect(endpoint)
                return {'session_id': SID, 'outcome': 'stopped'}, (marker, os.dup(output.fileno()))

            with patch.object(pilot, 'reserve_probe', side_effect=reserve), patch.object(pilot, 'peer_uid', return_value=0), \
                    patch.object(sessions, 'stop_paperclip_run',
                                 return_value={'settlement': 'confirmed', 'outcome': 'stopped'}) as settle:
                with self.assertRaisesRegex(pilot.Refused, 'task changed before worker release'):
                    pilot.run_probe(conn, api, (ISSUE, PROJECT))
            self.assertEqual(worker.recv(1), b'')
            self.assertEqual(settle.call_args.kwargs, {'expected_marker': marker, 'outcome': 'stopped', 'proof': None})


class PaperclipWrapper(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(maintenance, 'read', return_value=maintenance.INITIAL))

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
