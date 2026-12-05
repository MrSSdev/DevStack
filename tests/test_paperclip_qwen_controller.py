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
import ai_project_tools as tools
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

    def test_qwen_denial_is_persisted_before_reporting_and_is_final_for_the_run(self):
        binding = (pc01.ISSUE, pc01.PROJECT)
        api = SimpleNamespace(policy=QWEN_POLICY, run=pc01.RUN, active_context=Mock(return_value=binding),
                              report=Mock())
        existing = pc01.authorized(pc01.SID, pc01.LOCAL, pilot.QWEN_AGENT, pc01.GENERATION)
        existing['binding']['path'] = '/home/test/projects/executor-accept-paperclip-a'
        session = SimpleNamespace(request=lambda: existing['request'], entry=existing)

        def report(_binding, receipt, _disconnected):
            self.assertEqual(receipt, {'outcome': 'denied'})
            persisted = json.loads(pilot.ledger_path(pc01.RUN).read_bytes())
            self.assertEqual((persisted['run_id'], persisted['outcome']), (pc01.RUN, 'denied'))
            return pc01.COMMENT

        def deliver():
            conn, peer = socket.socketpair()
            with conn, peer:
                peer.sendall(json.dumps(pc01.request()).encode() + b'\n')
                pilot.serve(conn, 1000)
                return json.loads(peer.recv(1024))

        api.report.side_effect = report
        with tempfile.TemporaryDirectory() as work, patch.object(sessions, 'SESSION_STATE', Path(work) / 'sessions'), \
                patch.object(sessions, 'private_directory'), patch.object(pilot, 'peer_uid', return_value=1000), \
                patch.object(pilot, 'request_policy', return_value=QWEN_POLICY), \
                patch.object(pilot, 'PaperclipAPI', return_value=api), \
                patch.object(sessions, 'update_read_lock', side_effect=nullcontext), \
                patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()), \
                patch.object(sessions, 'Journal'), patch.object(sessions, 'paperclip_run', return_value=None), \
                patch.object(sessions, 'authorized_agent_session', side_effect=[None, None, session]) as resolve, \
                patch.object(sessions, 'dispatch') as dispatch, patch.object(paperclip_qwen, 'propose') as propose:
            self.assertEqual(deliver(), {'outcome': 'denied', 'comment_id': pc01.COMMENT})
            for _ in range(2):
                with self.assertRaisesRegex(pilot.Refused, 'already claimed'):
                    deliver()
        self.assertTrue(all(call.kwargs['agent_id'] == pilot.QWEN_AGENT for call in resolve.call_args_list))
        api.report.assert_called_once()
        dispatch.assert_not_called()
        propose.assert_not_called()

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
        for case in ('exact', 'generation', 'revoked', 'marker', 'external-owner', 'unlisted-operation', 'late-permit'):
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

                clock = Mock(return_value=marker['deadline'] - 1_000_000_000)

                def read_permit(_path):
                    if case == 'late-permit' and api.active_context.called:
                        clock.return_value = marker['deadline']
                    return {'request': request}

                stack.enter_context(patch.object(pilot.time, 'clock_gettime_ns', clock))
                stack.enter_context(patch.object(sessions, 'update_read_lock', side_effect=nullcontext))
                stack.enter_context(patch.object(sessions, 'registry_lock', side_effect=lambda **_: nullcontext()))
                stack.enter_context(patch.object(sessions, 'Journal'))
                stack.enter_context(patch.object(sessions, 'lookup', return_value=session))
                stack.enter_context(patch.object(sessions, 'read_permit', side_effect=read_permit))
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
                if case == 'late-permit':
                    self.assertEqual(result['outcome'], 'timed-out')

    def test_expired_worker_cannot_start_file_io(self):
        for name, args in (('project_read', {'path': pilot.QWEN_PATH}),
                           ('project_write', {'path': pilot.QWEN_PATH, 'content': pilot.QWEN_EDIT})):
            with self.subTest(tool=name), patch.object(tools.time, 'clock_gettime_ns', return_value=100), \
                    patch.object(tools.os, 'open') as opened, self.assertRaises(TimeoutError):
                tools.file_action(name, args, deadline=100)
            opened.assert_not_called()

    def test_qwen_staging_stops_if_creation_or_write_crosses_deadline(self):
        data = pilot.QWEN_EDIT.encode()
        for boundary in ('create', 'write'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as work:
                marker = Path(work) / pilot.QWEN_PATH
                marker.write_text('original\n')
                clock = Mock(return_value=99)
                open_file, write, unlink = os.open, os.write, os.unlink
                staged_sizes = []

                def pinned_open(path, *args, **kwargs):
                    fd = open_file(work if path == '.' else path, *args, **kwargs)
                    if boundary == 'create' and path.startswith('.ai-edit-'):
                        clock.return_value = 100
                    return fd

                def write_staging(fd, content):
                    count = write(fd, content)
                    if boundary == 'write':
                        clock.return_value = 100
                    return count

                def unlink_staging(path, *, dir_fd=None):
                    staged_sizes.append(os.stat(path, dir_fd=dir_fd, follow_symlinks=False).st_size)
                    unlink(path, dir_fd=dir_fd)

                with patch.object(tools.time, 'clock_gettime_ns', clock), \
                        patch.object(tools.os, 'open', side_effect=pinned_open), \
                        patch.object(tools.os, 'write', side_effect=write_staging) as staged_write, \
                        patch.object(tools.os, 'fchmod', wraps=os.fchmod) as chmod, \
                        patch.object(tools.os, 'replace', wraps=os.replace) as replace, \
                        patch.object(tools.os, 'unlink', side_effect=unlink_staging), self.assertRaises(TimeoutError):
                    tools.file_action('project_write', {'path': pilot.QWEN_PATH, 'content': pilot.QWEN_EDIT}, deadline=100)
                self.assertEqual(staged_write.call_count, int(boundary == 'write'))
                chmod.assert_not_called()
                replace.assert_not_called()
                self.assertEqual(staged_sizes, [len(data) if boundary == 'write' else 0])
                self.assertEqual(marker.read_text(), 'original\n')
                self.assertEqual(list(Path(work).iterdir()), [marker])

    def test_deadline_crossed_during_staging_preserves_original_fixture_file(self):
        with tempfile.TemporaryDirectory() as work:
            marker = Path(work) / pilot.QWEN_PATH
            marker.write_text('original\n')
            clock = Mock(return_value=99)
            open_file, set_mode = os.open, os.fchmod

            def pinned_open(path, *args, **kwargs):
                return open_file(work if path == '.' else path, *args, **kwargs)

            def stage_complete(fd, mode):
                set_mode(fd, mode)
                clock.return_value = 100

            with patch.object(tools.time, 'clock_gettime_ns', clock), \
                    patch.object(tools.os, 'open', side_effect=pinned_open), \
                    patch.object(tools.os, 'fchmod', side_effect=stage_complete), \
                    patch.object(tools.os, 'replace', wraps=os.replace) as replace, self.assertRaises(TimeoutError):
                tools.file_action('project_write', {'path': pilot.QWEN_PATH, 'content': pilot.QWEN_EDIT}, deadline=100)
            replace.assert_not_called()
            self.assertEqual(marker.read_text(), 'original\n')
            self.assertEqual(list(Path(work).iterdir()), [marker])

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
