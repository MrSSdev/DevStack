from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import socket
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_paperclip_pc01 as pc01
import paperclip_pc01 as pilot
import paperclip_qwen
import project_executor_sessions as sessions


QWEN_POLICY = {k: v for k, v in pc01.POLICY.items() if k != 'late_write_issue_ids'}
QWEN_POLICY.update(agent_id=pc01.OTHER, fixture_port=8097)


class QwenController(unittest.TestCase):
    def test_request_requires_separate_protected_agent_registration(self):
        def read(path, _size):
            return json.dumps({pilot.CONFIG: pc01.POLICY, pilot.QWEN_CONFIG: QWEN_POLICY}[path]).encode()

        with patch.object(pilot, 'protected_bytes', side_effect=read):
            self.assertEqual(pilot.request_policy(pc01.request()), pc01.POLICY)
            native = {**pc01.request(), 'agent_id': pc01.COMMENT}
            with self.assertRaises(pilot.Refused):
                pilot.request_policy(native)
            qwen = {**pc01.request(), 'agent_id': pc01.OTHER, 'token': pc01.token(sub=pc01.OTHER)}
            api = pilot.PaperclipAPI(pilot.request_policy(qwen), qwen)
            rows = pc01.api_rows()
            for index, field in ((1, 'id'), (2, 'agentId'), (3, 'assigneeAgentId')):
                rows[index][field] = pc01.OTHER
            with patch.object(api, 'call', side_effect=rows), self.assertRaises(pilot.Refused):
                api.active_context()
            rows[1]['adapterConfig'] = {'command': pilot.COMMAND, 'args': [*pilot.ARGS, 'qwen']}
            with patch.object(api, 'call', side_effect=rows):
                self.assertEqual(api.active_context(), (pc01.ISSUE, pc01.PROJECT))

    def test_missing_qwen_grant_has_no_replay_claim_or_dispatch(self):
        api = SimpleNamespace(policy=QWEN_POLICY, run=pc01.RUN)
        conn, peer = socket.socketpair()
        with conn, peer, patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'read_permit', return_value=None) as read, \
                patch.object(pilot, 'claim_run') as claim, patch.object(sessions, 'dispatch') as dispatch:
            self.assertEqual(pilot.run_probe(conn, api, (pc01.ISSUE, pc01.PROJECT)), {'outcome': 'denied'})
        read.assert_called_once_with(sessions.permit_path(pc01.LOCAL, pilot.QWEN_AGENT))
        claim.assert_not_called()
        dispatch.assert_not_called()

    def test_qwen_grant_cannot_launch_a_generic_worker_or_pc01_probe(self):
        request = pc01.authorized(pc01.SID, pc01.LOCAL, pilot.QWEN_AGENT, pc01.GENERATION)['request']
        session = SimpleNamespace(request=lambda: request)
        with patch.object(sessions, 'lookup', return_value=session), patch.object(sessions, 'enqueue') as enqueue:
            for workload in (None, {'mode': 'probe'}):
                with self.assertRaisesRegex(sessions.SessionError, 'No matching Paperclip workload'):
                    sessions.dispatch(None, pc01.SID, pc01.LOCAL, pc01.GENERATION, pilot.QWEN_AGENT,
                                      'read-only', paperclip=workload)
        enqueue.assert_not_called()

    def test_qwen_release_needs_exact_grant_and_current_paperclip_owner(self):
        binding = (pc01.ISSUE, pc01.PROJECT)
        request = {'schema': 1, 'session_id': pc01.SID, 'project_id': pc01.LOCAL, 'generation': pc01.GENERATION,
                   'agent_id': pilot.QWEN_AGENT, 'profile': 'developer'}
        batch = [('project_write', {'path': pilot.QWEN_PATH, 'content': pilot.QWEN_EDIT})]
        for case in ('exact', 'generation', 'revoked', 'marker', 'external-owner', 'unlisted-operation'):
            with self.subTest(case=case), ExitStack() as stack:
                conn, wrapper = socket.socketpair()
                worker, sandbox = socket.socketpair()
                for channel in (conn, wrapper, worker, sandbox):
                    stack.enter_context(channel)
                sandbox.setblocking(False)
                api = SimpleNamespace(policy=QWEN_POLICY, run=pc01.RUN, active_context=Mock(return_value=binding))
                grant = request if case != 'generation' else {**request, 'generation': 'd' * 32}
                session = SimpleNamespace(request=lambda: grant, entry={'state': 'starting'})
                lease = SimpleNamespace(worker=worker, reason=None)
                result = {**request, 'outcome': 'stopped'}
                marker = {'mode': 'qwen', 'run_id': pc01.RUN,
                          'deadline': time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 4_000_000_000}
                if case == 'external-owner':
                    api.active_context.return_value = pc01.OTHER, pc01.PROJECT

                stack.enter_context(patch.object(sessions, 'update_read_lock', side_effect=nullcontext))
                stack.enter_context(patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()))
                stack.enter_context(patch.object(sessions, 'Journal'))
                stack.enter_context(patch.object(sessions, 'lookup', return_value=session))
                stack.enter_context(patch.object(sessions, 'read_permit', return_value={'request': request}))
                stack.enter_context(patch.object(sessions, 'paperclip_run', return_value=None if case == 'marker' else marker))
                stack.enter_context(patch.object(sessions, 'permitted', return_value=case != 'revoked'))
                proposal = [('project_build', {})] if case == 'unlisted-operation' else batch
                mocked = stack.enter_context(patch.object(paperclip_qwen, 'propose', return_value=proposal))
                if case == 'external-owner':
                    with self.assertRaisesRegex(pilot.Refused, 'task changed'):
                        pilot.release_qwen(conn, api, binding, lease, result, marker)
                else:
                    self.assertEqual(pilot.release_qwen(conn, api, binding, lease, result, marker), case == 'exact')
                self.assertEqual(mocked.call_args.kwargs['allowed_tools'], {'project_read', 'project_write'})
                if case == 'exact':
                    self.assertEqual(sandbox.recv(8), b'W')
                else:
                    with self.assertRaises(BlockingIOError):
                        sandbox.recv(8)

    def test_qwen_proof_is_specific_to_workload_and_profile(self):
        with tempfile.TemporaryFile() as output:
            for tool in ('project_read', 'project_write'):
                output.seek(0)
                output.truncate()
                output.write(b'ready 802 803\n' + json.dumps({'operation': tool}).encode() + b'\ncomplete 8\n')
                output.flush()
                fd = output.fileno()
                self.assertEqual(pilot.operation(fd, [802, 803], 'developer', 'qwen', 9), tool)
                self.assertIsNone(pilot.operation(fd, [802, 803], 'developer', 'probe', 9))
            self.assertIsNone(pilot.operation(fd, [802, 803], 'read-only', 'qwen', 9))

    def test_qwen_denial_receipt_can_settle_only_its_bound_grant(self):
        with tempfile.TemporaryDirectory() as work, patch.object(sessions, 'SESSION_STATE', Path(work) / 'sessions'), \
                patch.object(sessions, 'private_directory'), \
                patch.object(sessions, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)):
            entry = pc01.authorized(pc01.SID, pc01.LOCAL, pilot.QWEN_AGENT, pc01.GENERATION)
            ending = sessions.result(entry)
            pilot.claim_run(pc01.RUN)
            pilot.prepare_settlement(pc01.RUN, ending, 'denied')
            with self.assertRaises(pilot.Refused):
                pilot.record_settlement(pc01.RUN, {**ending, 'agent_id': pilot.AGENT})
            receipt = pilot.record_settlement(pc01.RUN, ending)
            self.assertEqual((receipt['agent_id'], receipt['outcome'], receipt['settlement']),
                             (pilot.QWEN_AGENT, 'denied', 'confirmed'))
