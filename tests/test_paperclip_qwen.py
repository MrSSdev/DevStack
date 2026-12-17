"""Process adapter contract. These fixtures never count as a physical model run."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_qwen as q
from test_paperclip_pc01 import (COMPANY, AGENT, RUN, ISSUE, PROJECT, OTHER, COMMENT, LOCAL, POLICY,
                                 api_rows, request)

POLICY_TEAM = {key: value for key, value in POLICY.items() if key != 'agent_id'} | {'native_environment_id': OTHER}
THREAD = dict(name='Local', title='', role='engineer', capabilities='', instructions='', summary='', comments=[])
TASK = {'title': 'Read one file', 'description': 'Only in this checkout'}


class ProcessContract(unittest.TestCase):
    def setUp(self):
        self.policy = POLICY_TEAM.copy()
        self.enterContext(patch.object(q.pc, 'load_policy', return_value=self.policy))
        self.board = self.enterContext(patch.object(q, 'Board')).return_value
        self.board.route.commit = 'test-commit'
        self.rows = api_rows()
        self.rows[0].update(commit=self.board.route.commit)
        self.rows[1]['adapterConfig'] = dict(command=q.pc.COMMAND, args=q.ProcessAPI.arguments)
        self.rows[2]['invocationSource'] = 'assignment'
        self.rows[2]['contextSnapshot']['wakeReason'] = 'issue_assigned'
        self.rows[-1].update(status='in_progress', createdByUserId='operator', **TASK)
        self.board.request.side_effect = self.rows
        self.api = q.ProcessAPI(request())

    def conversation(self):
        self.rows[2]['invocationSource'] = 'on_demand'
        snapshot = self.rows[2]['contextSnapshot']
        snapshot.pop('projectId')
        snapshot.update(conversationMode=True, conversationSessionGeneration=1,
                        source='issue.comment', wakeReason='issue_commented', wakeCommentId=COMMENT)
        self.rows[-1].update(projectId=None, conversationAgentId=AGENT, conversationUserId='operator',
                             conversationSessionGeneration=1, conversationState='active',
                             conversationBoundaryCommentId=OTHER)
        self.rows[1].update(role='engineer', name='Local')
        return self.api.assignment()[1]

    def test_empty_chat_scoped_to_generation_no_tools_or_project_handoff(self):
        issue = self.conversation()
        wake = dict(id=COMMENT, issueId=ISSUE, companyId=COMPANY, authorUserId='operator', body='cześć')
        comments = [wake, dict(wake, id=OTHER, body='/new'), dict(wake, id=PROJECT, body='old session')]
        self.board.request.side_effect = [dict(issue=issue, wakeComment=wake,
                                               continuationSummary=dict(body='old session')), comments, []]
        thread = self.api.thread(issue)
        ask = Mock(return_value=('Hej!', q.ai.protocol.StreamComplete('stop')))
        execute = Mock()
        q.run_task(None, 'Qwen', issue, 'read-only', [], ask, execute, thread=thread)
        payload = ask.call_args.args[1]
        self.assertFalse(payload['tools'])
        self.assertNotIn('old session', str(payload))
        self.assertNotIn('/new', str(payload))
        self.assertNotIn(issue['title'], str(payload))
        self.assertIn('cześć', str(payload))
        execute.assert_not_called()
        receipt = dict(id=PROJECT, issueId=ISSUE, authorAgentId=AGENT, createdByRunId=RUN,
                       body='Qwen · DevStack\n\nHej!')
        self.board.request.side_effect = [*self.rows, receipt]
        with patch.object(q.pc,'peer_gone',return_value=False), patch.object(self.api,'same_project',return_value=True):
            self.assertEqual(self.api.deliver(None, (ISSUE, None), 'Hej!'), PROJECT)
        self.board.request.assert_called_with('issues/' + ISSUE + '/comments', {'body': receipt['body']}, run_id=RUN)
        self.rows[-1]['conversationSessionGeneration'] += 1
        self.board.request.side_effect = self.rows
        with self.assertRaises(q.pc.Refused):
            self.api.assignment()

    def test_projectless_task_is_blocked_with_notification_before_slot(self):
        self.rows[2]['contextSnapshot'].pop('projectId')
        self.rows[-1]['projectId'] = None
        self.board.request.side_effect = [*self.rows, dict(self.rows[-1], status='blocked')]
        with (patch('paperclip_native_owner.notify_missing_project') as notify,
              patch.object(q, 'model_transport') as peer, self.assertRaises(q.pc.Refused)):
            q.serve_run(Mock(), request(), 'a'*32)
        notify.assert_called_once_with(RUN)
        fields = self.board.request.call_args.args[1]
        self.assertEqual(fields['status'], 'blocked')
        self.assertEqual(fields['unblockDescriptor']['owner'], {'agentId': AGENT})
        peer.assert_not_called()

    def test_thread_filters_history_and_respects_project_cutoff(self):
        self.rows[1].update(role='engineer', name='Local')
        self.rows[1]['adapterConfig'].update(instructionsBundleMode='managed')
        self.rows[2].update(invocationSource='automation')
        self.rows[2]['contextSnapshot'].update(source='issue.comment', wakeReason='issue_commented', commentId=COMMENT)
        issue = self.api.assignment()[1]
        wake = dict(id=COMMENT, issueId=ISSUE, companyId=COMPANY, authorAgentId=OTHER, body='review',
                    createdAt='2026-01-03T00:00:00Z')
        rows = [wake, dict(wake, id=AGENT, authorAgentId=AGENT, body='answer'),
                dict(wake, id=RUN, deletedAt='deleted', body='removed'),
                dict(wake, id=PROJECT, sourceTrust=dict(disposition='quarantined'), body='unsafe'),
                dict(wake, id=COMPANY, createdAt='2026-01-01T00:00:00Z', body='prior project')]
        event = dict(entityId=ISSUE, entityType='issue', action='issue.updated', companyId=COMPANY,
                     details=dict(changes=dict(projectId=PROJECT)), createdAt='2026-01-02T00:00:00Z')
        self.board.request.side_effect = [dict(issue=issue, wakeComment=wake, continuationSummary=dict(body='old')),
            rows, [event], dict(companyId=COMPANY, agentId=AGENT, mode='managed', entryFile='AGENTS.md'),
            dict(path='AGENTS.md', isEntryFile=True, content='role')]
        thread = self.api.thread(issue)
        self.assertEqual(thread['comments'], [(True, 'agent '+OTHER, 'review'), (False, 'self', 'answer')])
        self.assertEqual(thread['instructions'], 'role')
        self.assertEqual(thread['summary'], '')
        thread['comments'].extend([(False, 'user/system', 'ą'*20000)]*22)
        prompt = q.initial_messages(issue, thread, 5000)
        self.assertLessEqual(len(prompt[-1]['content'].encode()), 5000)
        self.assertIn('answer', prompt[-1]['content'])
        self.assertEqual(json.loads(prompt[-1]['content'])['wake']['body'], 'review')
        self.board.request.side_effect = [dict(issue=issue, wakeComment=wake), [dict(wake, issueId=OTHER)], []]
        with self.assertRaises(q.pc.Refused):
            self.api.thread(issue)

    def test_exact_task_and_delivery_require_fresh_assignment_and_run_bound_receipt(self):
        binding, _ = self.api.assignment(initial=True)
        self.assertEqual(binding, (ISSUE, PROJECT))
        body = 'Qwen · DevStack\n\nverified'
        receipt = dict(id=COMMENT, issueId=ISSUE, authorAgentId=AGENT, createdByRunId=RUN, body=body)
        updated = dict(id=ISSUE, companyId=COMPANY, projectId=PROJECT, status='in_review',
                       assigneeUserId='operator', assigneeAgentId=None, comment=receipt)
        self.enterContext(patch.object(q.pc, 'peer_gone', return_value=False))
        self.board.request.side_effect = [*self.rows, updated]
        self.assertEqual(self.api.deliver(None, binding, 'verified'), COMMENT)
        self.board.request.assert_called_with('issues/' + ISSUE,
                dict(status='in_review', assigneeUserId='operator', assigneeAgentId=None, comment=body),
                run_id=RUN, patch_issue=True)
        self.board.authorize.assert_not_called()
        for invalid in [dict(comment=dict(receipt, createdByRunId=OTHER)), dict(projectId=OTHER),
                        dict(status='done'), dict(assigneeUserId='other'), dict(comment=None)]:
            self.board.request.side_effect = [*self.rows, {**updated, **invalid}]
            with self.assertRaises(q.pc.Refused):
                self.api.deliver(None, binding, 'verified')
        self.board.request.side_effect = [*self.rows[:-1], dict(self.rows[-1], executionRunId=OTHER)]
        with self.assertRaises(q.pc.Refused):
            self.api.deliver(None, binding, 'verified')

    def test_workflow_owns_assignment_and_ambiguous_patch_is_never_retried(self):
        self.rows[-1]['executionPolicy'] = {'stages': [{'type': 'review'}]}
        self.board.request.side_effect = [*self.rows, TimeoutError()]
        with patch.object(q.pc, 'peer_gone', return_value=False), self.assertRaises(TimeoutError):
            self.api.deliver(None, (ISSUE, PROJECT), r'expected after\n')
        self.board.request.assert_called_with('issues/' + ISSUE, dict(status='in_review',
                comment='Qwen · DevStack\n\n' + r'expected after\n'), run_id=RUN, patch_issue=True)
        self.assertEqual(self.board.request.call_count, len(self.rows) + 1)

    def test_repair_recovery_and_retry_cannot_replay_an_edit(self):
        for source, context in [('automation', {}), ('timer', {}), ('on_demand', {'wakeReason': 'task_retry'}), ('assignment', {'retryOfRunId': OTHER}),
                                ('on_demand', {'wakeReason': 'issue_disposition_repair'}),
                                ('assignment', {'wakeReason': 'execution_changes_requested'}),
                                ('assignment', {'recoveryActionId': OTHER})]:
            run = dict(self.rows[2], invocationSource=source, contextSnapshot={**self.rows[2]['contextSnapshot'], **context})
            self.board.request.side_effect = [*self.rows[:2], run, self.rows[-1]]
            with patch.object(q, 'model_transport') as peer, self.assertRaises(q.pc.Refused):
                q.serve_run(Mock(), request(), 'a'*32)
            peer.assert_not_called()

    def test_other_local_model_is_rejected_before_project_reservation(self):
        key = q.ai.launchers.model_key('model-x')
        context = dict(request(), model_key=key)
        with self.assertRaises(q.pc.Refused):
            q.ProcessAPI(context).assignment(initial=True)
        self.rows[1]['adapterConfig']['args'] = [*q.ProcessAPI.arguments, key]
        with (patch.object(q, 'model_transport'),
              patch.object(q.ai, 'discover', return_value={'models': ['Qwen']}) as discover,
              patch.object(q.ai, 'slots', return_value=q.IDLE), patch.object(q.ai, 'qwen_lock'),
              patch.object(q, 'process', side_effect=q.ai.TransportError('closed')) as work):
            client = Mock()
            self.board.request.side_effect = self.rows
            q.serve_run(client, context, 'a'*32)
            work.assert_not_called()
            self.assertEqual(json.loads(client.sendall.call_args.args[0]), {'outcome': 'unavailable'})
            self.board.request.side_effect = self.rows
            discover.return_value = {'models': ['model-x']}
            q.serve_run(client, context, 'a'*32)
            work.assert_called_once()

    def test_transport_interrupted_after_dispatch_does_not_change_task(self):
        client = Mock()
        with (patch.object(q, 'model_transport'), patch.object(q.ai, 'discover', return_value={'models': ['Qwen']}),
              patch.object(q.ai, 'slots', return_value=q.IDLE), patch.object(q.ai, 'qwen_lock'),
              patch.object(q, 'process', side_effect=q.ai.TransportError('closed')),
              patch.object(q.ProcessAPI, 'deliver') as publish):
            q.serve_run(client, request(), 'a'*32)
        publish.assert_not_called()
        self.assertEqual(json.loads(client.sendall.call_args.args[0]), {'outcome': 'interrupted'})

    def test_explicit_todo_resume_and_agent_created_work_without_review_policy(self):
        self.rows[2]['invocationSource'] = 'automation'
        self.rows[2]['contextSnapshot'].update(source='issue.status_change', wakeReason='issue_status_changed')
        self.rows[-1].pop('createdByUserId')
        body = 'Qwen · DevStack\n\nverified'
        saved = dict(id=COMMENT, issueId=ISSUE, authorAgentId=AGENT, createdByRunId=RUN, body=body)
        self.board.request.side_effect = [*self.rows, saved]
        with patch.object(q.pc, 'peer_gone', return_value=False):
            self.assertEqual(self.api.deliver(None, (ISSUE, PROJECT), 'verified'), COMMENT)
        self.board.request.assert_called_with('issues/' + ISSUE + '/comments', {'body': body}, run_id=RUN)

    def test_wrong_organization_unmapped_project_and_legacy_command_refused(self):
        self.policy['project_companies'] = {PROJECT: OTHER}
        with self.assertRaises(q.pc.Refused):
            self.api.assignment()
        self.policy.pop('project_companies')
        self.policy['projects'] = {}
        self.enterContext(patch('paperclip_native_owner.notify_missing_project'))
        self.board.request.side_effect = self.rows
        with self.assertRaises(q.pc.Refused):
            self.api.assignment()
        self.board.request.side_effect = api_rows()
        with self.assertRaises(q.pc.Refused):
            self.api.assignment()
        with self.assertRaises(q.pc.Refused):
            q.ProcessAPI(dict(request(), company_id=OTHER))

    def test_scoped_mapping_changes_only_fence_the_affected_project(self):
        newer = dict(self.policy, projects={PROJECT: LOCAL, OTHER: 'd' * 32}, config_stamp=[6] * 5,
                     project_revisions={PROJECT: list(self.policy['config_stamp']), OTHER: [5] * 5})
        with patch.object(q.pc, 'load_policy', return_value=newer):
            self.assertTrue(self.api.same_project(PROJECT))
            newer['project_revisions'][PROJECT] = [7] * 5
            self.assertFalse(self.api.same_project(PROJECT))
            newer['projects'].pop(PROJECT)
            self.assertFalse(self.api.same_project(PROJECT))

    def test_missing_model_never_claims_a_project_or_falls_back(self):
        client = Mock()
        with (patch.object(q, 'model_transport'), patch.object(q.ai, 'discover', return_value={'models': []}),
              patch.object(q, 'reserve') as reserve):
            q.serve_run(client, request(), 'a'*32)
        reserve.assert_not_called()
        self.assertEqual(self.board.request.call_count, len(self.rows))
        self.assertEqual(json.loads(client.sendall.call_args.args[0]), {'outcome': 'unavailable'})

    def test_process_uses_the_same_permit_and_the_whole_service_set(self):
        binding = q.caps.project_binding(LOCAL, self.policy)
        services = list(q.caps.NATIVE_ORDER)
        req = dict(project_id=LOCAL, agent_id=q.pc.AGENT, profile='developer', session_id='a'*32, generation='b'*32)
        cap = dict(profile='developer', services=services, revision='c'*32, binding=binding, draining=False)
        session = Mock(entry={'binding': {'services': services}})
        session.request.return_value = req
        permit = {'request': req, 'paperclip_binding': binding}
        for target, name, result in [(q.pc, 'admission_locks', nullcontext(None)), (q.pc, 'claim_run', None),
                (q.sessions, 'Journal', Mock()), (q.sessions, 'read_permit', permit), (q.sessions, 'lookup', session),
                (q.sessions, 'permitted', True), (q.caps, 'read', cap)]:
            self.enterContext(patch.object(target, name, return_value=result))
        send = self.enterContext(patch.object(q.sessions, 'dispatch', return_value={'state': 'starting'}))
        listener = Mock()
        *_, marker = q.reserve(None, self.api, (ISSUE, PROJECT), listener, 'r')
        self.assertEqual(send.call_args.args[1:], ('a'*32, LOCAL, 'b'*32, q.pc.AGENT, 'developer'))
        self.assertEqual(send.call_args.kwargs, {'listener': listener, 'paperclip': marker})
        self.assertEqual(marker['paperclip_binding'], binding)
        self.assertEqual(marker['run_id'], RUN)
        self.assertEqual(q.sessions.worker_service(session.entry, q.pc.QWEN_MODE), tuple(services))
        self.enterContext(patch('paperclip_native_owner.notify_missing_project'))
        permit['paperclip_binding'] = '0'*64
        with self.assertRaises(q.pc.Refused):
            q.reserve(None, self.api, (ISSUE, PROJECT), listener, 'r')
        send.assert_called_once()


class ModelTools(unittest.TestCase):
    def test_past_adapter_failure_is_history_and_the_current_task_is_explicit(self):
        thread = dict(THREAD, summary='Latest run failed. Inspect the error.')
        task = dict(title='cześć', description='cześć')
        ask = Mock(return_value=('Cześć!', q.ai.protocol.StreamComplete('stop')))
        execute = Mock()
        self.assertEqual(q.run_task(None, 'local', task, 'developer', [], ask, execute,
                                    thread=thread), 'Cześć!')
        messages = ask.call_args.args[1]['messages']
        self.assertIn('reply directly without tools', messages[0]['content'])
        self.assertEqual(json.loads(messages[1]['content'])['task'], task)
        execute.assert_not_called()

    def test_read_failure_allows_only_a_tool_free_answer(self):
        proto = q.ai.protocol
        read = proto.ToolCall(0, 'r', 'project_read', '{"path":"absent"}')
        write = proto.ToolCall(1, 'w', 'project_write', '{"path":"file","content":"new"}')
        request = proto.StreamComplete('tool_calls', (read,))
        actions = []
        reader, worker = q.socket.socketpair()
        with reader, worker:
            worker.sendall(b'{"failed":41}\n')
            execute = Mock(side_effect=lambda batch: q.tool_response(reader, lambda: True))
            ask = Mock(side_effect=[('', request), ('Unavailable', proto.StreamComplete('stop'))])
            self.assertEqual(q.run_task(None, 'local', TASK, 'developer', [], ask, execute,
                                        thread=THREAD, actions=actions), 'Unavailable')
            self.assertEqual(ask.call_args.args[1]['tools'], [])
            self.assertEqual(actions, ['project_read (unavailable)'])
            execute.assert_called_once()
        for calls in [(read,), (write, read)]:
            ask = Mock(side_effect=[('', proto.StreamComplete('tool_calls', calls)),
                                    ('', proto.StreamComplete('tool_calls', (write,)))])
            execute = Mock(side_effect=q.ReadFailed())
            with self.assertRaises((ValueError, q.pc.Refused)):
                q.run_task(None, 'local', TASK, 'developer', [], ask, execute, thread=THREAD)
            execute.assert_called_once()
            self.assertEqual(ask.call_count, 1 if write in calls else 2)

    def test_partial_tool_reply_does_not_delay_cancellation(self):
        reader, worker = q.socket.socketpair()
        with reader, worker:
            worker.sendall(b'[{}]\n')
            self.assertEqual(q.tool_response(reader, lambda: True), [{}])
            worker.sendall(b'[')
            with self.assertRaises(q.pc.Refused):
                q.tool_response(reader, Mock(side_effect=[True, False]))

    def test_read_edit_test_result_and_denied_tool(self):
        protocol = q.ai.protocol
        batch = [('project_read', {'path': 'note'}), ('project_write', {'path': 'note', 'content': 'edited'}),
                 ('project_test', {'filter': ''})]
        calls = tuple(protocol.ToolCall(i, str(i), name, json.dumps(args)) for i, (name, args) in enumerate(batch))
        ask = Mock(side_effect=[('', protocol.StreamComplete('tool_calls', calls)),
                                ('verified', protocol.StreamComplete('stop'))])
        execute = Mock(return_value=[{'tool': name, 'result': 'ok'} for name, _ in batch])
        self.assertEqual(q.run_task(None, 'Qwen', TASK, 'developer', [], ask, execute, thread=THREAD), 'verified')
        execute.assert_called_once_with(batch)
        request = ask.call_args.args[1]
        self.assertEqual([msg['tool_call_id'] for msg in request['messages'][-3:]], ['0', '1', '2'])
        self.assertNotIn('project_browser', {tool['function']['name'] for tool in request['tools']})
        for profile in ('read-only', 'developer'):
            attempt = protocol.ToolCall(0, 'test', 'project_browser', '{}')
            ask = Mock(return_value=('', protocol.StreamComplete('tool_calls', (attempt,))))
            with self.assertRaises(ValueError):
                q.run_task(None, 'Qwen', TASK, profile, [], ask, execute, thread=THREAD)
        execute.assert_called_once()

    def test_slot_occupancy_is_independent_of_http_close(self):
        decode = q.ai.protocol.decode_slots
        self.assertIsNone(decode(503, b'[]'))
        for invalid in [b'[]', b'[{"id":0,"is_processing":0}]', b'[{"id":0,"is_processing":false,"id":1}]',
                        b'[{"id":0,"is_processing":false},{"id":0,"is_processing":false}]']:
            self.assertIsNone(decode(200, invalid))
        busy = decode(200, b'[{"id":0,"is_processing":true,"prompt":"private"}]')
        self.assertEqual(busy, {'busy': 1, 'total': 1})
        peer = q.ai.LocalTransport('127.0.0.1', 1234)
        with patch.object(q.ai, 'slots', side_effect=[busy, None, q.IDLE]):
            self.assertFalse(q.slot_idle(peer, timeout=0))
            self.assertFalse(q.slot_idle(peer, timeout=0))
            self.assertTrue(q.slot_idle(peer, timeout=0))

    def test_interruption_before_publication_and_after_commit(self):
        for existing in (True, False):
            for after in (True, False):
                with self.subTest(existing=existing, after=after), tempfile.TemporaryDirectory() as working:
                    path = Path(working) / 'note'
                    if existing:
                        path.write_text('old')
                    unexpected = path.with_name('.ai-edit-unrelated')
                    unexpected.write_text('untouched')
                    child = os.fork()
                    if not child:
                        try:
                            os.chdir(working)
                            name = 'replace' if existing and after else 'link'
                            original = getattr(os, name)

                            def interrupt(*args, **kwargs):
                                if after:
                                    original(*args, **kwargs)
                                os.kill(os.getpid(), signal.SIGKILL)

                            with patch.object(os, name, interrupt):
                                q.ai.tools.file_action('project_write', {'path': 'note', 'content': 'new'})
                        finally:
                            os._exit(1)
                    self.assertEqual(os.waitpid(child, 0)[1], signal.SIGKILL)
                    self.assertEqual(path.read_text() if path.exists() else None, 'new' if after else 'old' if existing else None)
                    self.assertEqual(list(path.parent.glob('.ai-edit-*')), [unexpected])
                    self.assertEqual(unexpected.read_text(), 'untouched')

    def test_interrupted_rename_never_unlinks_a_replacement(self):
        from contextlib import chdir
        for swapped in (True, False):
            with tempfile.TemporaryDirectory() as work, chdir(work):
                Path('note').write_text('old')
                def interrupt(source, *args, **kwargs):
                    if swapped:
                        Path(source).unlink()
                        Path(source).write_text('other')
                    raise InterruptedError
                with patch.object(os, 'replace', interrupt), self.assertRaises(InterruptedError):
                    q.ai.tools.file_action('project_write', {'path': 'note', 'content': 'new'})
                self.assertEqual(Path('note').read_text(), 'old')
                self.assertEqual([p.read_text() for p in Path('.').glob('.ai-edit-*')], ['other'] if swapped else [])

    def test_forced_kill_between_link_and_rename_requires_exact_cleanup_evidence(self):
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as work, chdir(work), tempfile.TemporaryFile() as output:
            Path('note').write_text('old')
            Path('.ai-edit-unrelated').write_text('keep')
            output.write(b'ready 1 1\n')
            output.flush()
            child = os.fork()
            if not child:
                try:
                    with patch.object(os, 'replace', side_effect=lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)):
                        q.ai.tools.file_action('project_write', {'path': 'note', 'content': 'new'}, receipt=output.fileno())
                finally:
                    os._exit(1)
            self.assertEqual(os.waitpid(child, 0)[1], signal.SIGKILL)
            pending = os.pread(output.fileno(), 4096, 4096)
            root = os.open('.', os.O_DIRECTORY)
            self.addCleanup(os.close, root)
            self.assertFalse(q.publication_clean(root, pending))
            self.assertEqual(Path('note').read_text(), 'old')
            leftover = Path(json.loads(pending)[1])
            self.assertEqual(leftover.read_text(), 'new')
            leftover.rename('preserved')
            leftover.write_text('other')
            with self.assertRaises(q.sessions.SessionError):
                q.publication_clean(root, pending)
            self.assertEqual(leftover.read_text(), 'other')
            leftover.unlink()
            self.assertTrue(q.publication_clean(root, pending))
            self.assertEqual(Path('.ai-edit-unrelated').read_text(), 'keep')

    def test_stop_excludes_publication_and_success_clears_the_receipt(self):
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as work, chdir(work):
            Path('note').write_text('old')
            with open('output', 'wb') as worker, open('output', 'rb') as controller:
                worker.write(b'ready 1 1\n')
                worker.flush()
                q.fcntl.flock(controller, q.fcntl.LOCK_EX)
                args = {'path': 'note', 'content': 'new'}
                with self.assertRaises(BlockingIOError):
                    q.ai.tools.file_action('project_write', args, receipt=worker.fileno())
                self.assertEqual(Path('note').read_text(), 'old')
                q.fcntl.flock(controller, q.fcntl.LOCK_UN)
                q.ai.tools.file_action('project_write', args, receipt=worker.fileno())
                self.assertEqual(controller.read(), b'ready 1 1\n')
                self.assertEqual(Path('note').read_text(), 'new')

    def test_launcher_needs_an_owned_process_and_confirmed_idle_slot(self):
        # Isolate the fixture lock from an actual local inference on the same checkout.
        folder = self.enterContext(tempfile.TemporaryDirectory())
        script = Path(folder) / 'local_ai.py'
        script.touch()
        self.enterContext(patch.object(q.ai, '__file__', str(script)))
        model = q.ai.LocalAI(lambda: {'dev_user': 'root', 'llama_cpp': {'host': '127.0.0.1', 'port': 9931}})
        with q.ai.qwen_lock(), self.assertRaisesRegex(ValueError, 'Trwa wykonanie'):
            model.qwen({'action': 'stop'})
        with (patch.object(q.ai, 'admin_enabled', return_value=True),
              patch.object(model, 'availability', side_effect=lambda: dict(state='ready', models=[r'C:\private\Qwen.gguf'], slots=q.IDLE)),
              patch('windows_widgets_version.POWERSHELL') as ps, patch('windows_widgets_version.windows_action') as run,
              patch.object(q.ai, 'slots', side_effect=[None, {'busy': 1, 'total': 1}, q.IDLE])):
            ps.is_file.return_value = True
            self.assertEqual(model.qwen({})['models'], ['Qwen.gguf'])
            self.assertFalse(model.qwen({})['can_stop'])
            with self.assertRaises(ValueError):
                model.qwen({'action': 'stop'})
            model.windows_server = (101, 639329675665917343)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    model.qwen({'action': 'stop'})
            run.assert_not_called()
            run.return_value = {'status': 'stopped'}
            self.assertEqual(model.qwen({'action': 'stop'}), {'state': 'stopped'})
            self.assertEqual(run.call_args.args[-2], 'Stop-DevStackQwen 101 639329675665917343')
            self.assertIsNone(model.windows_server)
