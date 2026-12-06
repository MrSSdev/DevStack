from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
sys.path.insert(0, str(ROOT / 'tests/fixtures/llama_cpp'))
import ai_project_tools as tools
import devstackd
import local_ai as ai
from server import serve_fixture


def configured_transport(fixture, **timeouts):
    host, port = fixture.server_address
    return ai.LocalAI(lambda: {'llama_cpp': {'host': host, 'port': port, **timeouts}}).transport()


class LocalModel(unittest.TestCase):
    def test_panel_rpc_rejects_chat_operations_before_entering_adapter(self):
        scope = {'project': 'a' * 32, 'session': 'b' * 32}
        with patch.object(ai, 'admin_enabled', return_value=True), \
             patch.object(devstackd, '_local_ai', None), \
             patch.object(ai, 'LocalAI') as adapter:
            for operation, data in (
                ('ai_chat', {**scope, 'model': 'fixture-text-model', 'prompt': 'Read the fixture.'}),
                ('ai_response', scope),
                ('ai_cancel', {**scope, 'response': 'c' * 32}),
            ):
                with self.subTest(operation=operation):
                    result = json.loads(devstackd.handle(json.dumps({'op': operation, 'data': data}).encode()))
                    self.assertEqual(result, {'ok': False, 'error': 'Nieobslugiwana operacja.'})
            adapter.assert_not_called()

    def test_chat_timeout_config_defaults_bounds_and_scope(self):
        endpoint = {'host': '127.0.0.1', 'port': 8123}
        adapter = ai.LocalAI(lambda: {'llama_cpp': endpoint})
        self.assertEqual((adapter.transport().io_timeout, adapter.transport().deadline), (5, 30))
        endpoint['chat_total_timeout_seconds'] = 300
        self.assertEqual((adapter.transport().io_timeout, adapter.transport().deadline), (5, 300))
        endpoint['chat_idle_timeout_seconds'] = 120
        self.assertEqual((adapter.transport().io_timeout, adapter.transport().deadline), (120, 300))
        probed = Event()

        def discover(_peer):
            probed.set()
            return {'state': 'ready', 'models': []}

        with patch.object(ai, 'discover', side_effect=discover) as probe:
            adapter.availability()
            self.assertTrue(probed.wait(2))
            probe.assert_called_once()
            peer, = probe.call_args.args
            self.assertEqual((peer.connect_timeout, peer.io_timeout, peer.deadline), (2, 5, 30))
        for name in ai.CHAT_TIMEOUT_FIELDS:
            for value in (None, False, True, '8', -1, 0, 301, float('inf'), float('nan')):
                with self.subTest(name=name, value=value):
                    invalid = ai.LocalAI(lambda: {'llama_cpp': {**endpoint, name: value}})
                    with self.assertRaises(ValueError):
                        invalid.transport()
                    self.assertEqual(invalid.availability()['reason'], 'unconfigured')
        for bad in ({'host': 'localhost'}, {'host': '192.0.2.1'}, {'port': True}, {'proxy': '127.0.0.1'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ai.LocalAI(lambda: {'llama_cpp': {**endpoint, **bad}}).transport()

    def test_configured_chat_idle_and_total_limits(self):
        for scenario, idle, total, expected in [('timeout', .2, 3, 'io_timeout'),
                                                ('paced-text', 3, 1.2, 'deadline')]:
            with self.subTest(expected=expected), TemporaryDirectory() as folder, serve_fixture(scenario=scenario) as fixture:
                permit = Path(folder) / 'permit'
                permit.touch()
                transport = configured_transport(fixture, chat_idle_timeout_seconds=idle, chat_total_timeout_seconds=total)
                call = transport.chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}')
                run = ai.Response(call, {'profile': 'read-only'})
                with patch.object(ai, 'admin_enabled', return_value=True):
                    run.run(os.open(permit, os.O_RDONLY), permit, lambda: True)
                self.assertTrue(fixture.stream_started.is_set())
                self.assertEqual((run.state, run.error), ('failed', expected))

    def test_cancel_during_chat_with_extended_timeouts(self):
        with TemporaryDirectory() as folder, serve_fixture(scenario='slow') as fixture:
            permit = Path(folder) / 'permit'
            permit.touch()
            transport = configured_transport(fixture, chat_idle_timeout_seconds=120, chat_total_timeout_seconds=180)
            call = transport.chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}')
            run = ai.Response(call, {'profile': 'read-only'})
            with patch.object(ai, 'admin_enabled', return_value=True):
                worker = Thread(target=run.run, args=(os.open(permit, os.O_RDONLY), permit, lambda: True))
                worker.start()
                try:
                    self.assertTrue(fixture.stream_started.wait(2))
                    run.cancel()
                    self.assertTrue(fixture.disconnected.wait(2))
                    self.assertEqual((run.state, run.error), ('cancelled', 'cancelled'))
                finally:
                    fixture.stopping.set()
                    worker.join(3)

    def test_verified_fixture_discovery(self):
        with serve_fixture(loading_checks=1) as fixture:
            peer = ai.LocalTransport(*fixture.server_address)
            self.assertEqual(ai.discover(peer)['state'], 'loading')
            self.assertEqual(ai.discover(peer), {'state': 'ready', 'models': ['fixture-text-model']})
            fixture.scenario = 'unknown-health'
            self.assertEqual(ai.discover(peer)['state'], 'unknown')
        with self.assertRaises(ai.TransportError) as error:
            ai.discover(peer)
        self.assertEqual(error.exception.code, 'unreachable')

    def test_only_complete_valid_tools_reach_dispatch(self):
        with TemporaryDirectory() as folder, serve_fixture() as fixture:
            permit = Path(folder) / 'permit'
            permit.touch()
            for scenario, profile, expected in [('project', 'developer', True), ('project', 'read-only', False),
                                                ('project-read', 'read-only', True), ('tool', 'developer', False),
                                                ('model-error', 'developer', False), ('aborted', 'developer', False),
                                                ('malformed', 'developer', False)]:
                with self.subTest(scenario=scenario, profile=profile):
                    fixture.scenario = scenario
                    call = ai.LocalTransport(*fixture.server_address).chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}')
                    run = ai.Response(call, {'profile': profile})
                    with patch.object(ai, 'invoke_tools', return_value=[]) as dispatch, patch.object(ai, 'admin_enabled', return_value=True):
                        run.run(os.open(permit, os.O_RDONLY), permit, lambda: True)
                    self.assertEqual(dispatch.called, expected)
                    self.assertEqual(run.state, 'complete' if expected else 'failed')

    def test_withdrawal_after_deltas_before_done(self):
        with TemporaryDirectory() as folder, serve_fixture(scenario='late-project') as fixture:
            permit = Path(folder) / 'permit'
            permit.touch()
            transport = configured_transport(fixture, chat_idle_timeout_seconds=120, chat_total_timeout_seconds=180)
            run = ai.Response(transport.chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}'),
                              {'profile': 'developer'})
            with patch.object(ai, 'invoke_tools') as dispatch, patch.object(ai, 'admin_enabled', return_value=True):
                lease = os.open(permit, os.O_RDONLY)
                worker = Thread(target=run.run, args=(lease, permit, lambda: True))
                worker.start()
                try:
                    self.assertTrue(fixture.tool_deltas.wait(2))
                    permit.rename(permit.with_suffix('.withdrawn'))
                    permit.touch()  # Explicit successor has a different inode.
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                    fixture.release_finish.set()
                    self.assertTrue(fixture.late_finish.wait(2))
                    dispatch.assert_not_called()
                    self.assertIn(run.state, ('failed', 'cancelled'))
                finally:
                    fixture.release_finish.set()
                    worker.join(2)

    def test_delayed_cancel_cannot_close_successor_on_same_session(self):
        with TemporaryDirectory() as folder, serve_fixture() as fixture, patch.object(ai, 'admin_enabled', return_value=True):
            permit = Path(folder) / 'permit'
            permit.touch()
            project, sid = 'a' * 32, 'b' * 32
            req = {'session_id': sid, 'project_id': project, 'profile': 'developer'}
            transport = ai.LocalTransport(*fixture.server_address)
            body = b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}'
            first = ai.Response(transport.chat(body), req)
            first.run(os.open(permit, os.O_RDONLY), permit, lambda: True)
            self.assertEqual(first.state, 'complete')
            fixture.scenario = 'paced-text'
            fixture.stream_started.clear()
            successor = ai.Response(transport.chat(body), req)
            adapter = ai.LocalAI(dict)
            adapter.responses[sid] = successor
            worker = Thread(target=successor.run, args=(os.open(permit, os.O_RDONLY), permit, lambda: True))
            worker.start()
            try:
                self.assertTrue(fixture.stream_started.wait(2))
                with self.assertRaisesRegex(ValueError, 'no longer active'):
                    adapter.cancel({'project': project, 'session': sid, 'response': first.id})
                self.assertEqual(adapter.response({'project': project, 'session': sid})['response_id'], successor.id)
                self.assertEqual(successor.state, 'streaming')
            finally:
                fixture.release_finish.set()
                worker.join(2)
            self.assertEqual(successor.state, 'complete')

    def test_durable_stop_cancels_pending_reader_when_permit_rename_fails(self):
        with TemporaryDirectory() as folder, serve_fixture(scenario='late-project') as fixture:
            journal = SimpleNamespace(path=Path(folder) / 'journal.json')
            row = {'state': 'authorized', 'request': {'session_id': 'ours', 'profile': 'developer'}}
            def commit(ours, sibling):
                stage = journal.path.with_suffix('.new')
                stage.write_text(json.dumps({'records': {'ours': ours, 'other': sibling}}))
                stage.replace(journal.path)
            commit(row, {'state': 'authorized'})
            permit = Path(folder) / 'permit'
            permit.touch()
            transport = configured_transport(fixture, chat_idle_timeout_seconds=120, chat_total_timeout_seconds=180)
            call = transport.chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}')
            run = ai.Response(call, row['request'])
            guard = ai.authorization_guard(journal, SimpleNamespace(entry=row, session_id='ours'))
            with patch.object(ai, 'read_control_json', side_effect=lambda path: json.loads(path.read_text())), \
                 patch.object(ai, 'invoke_tools') as dispatch, patch.object(ai, 'admin_enabled', return_value=True):
                worker = Thread(target=run.run, args=(os.open(permit, os.O_RDONLY), permit, guard))
                worker.start()
                try:
                    self.assertTrue(fixture.tool_deltas.wait(2))
                    commit(row, {'state': 'finished'})
                    self.assertTrue(guard())
                    commit({**row, 'state': 'stopping'}, {'state': 'finished'})
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                    self.assertTrue(permit.exists())
                    fixture.release_finish.set()
                    self.assertTrue(fixture.late_finish.wait(2))
                    dispatch.assert_not_called()
                finally:
                    fixture.release_finish.set()
                    worker.join(2)

    def test_real_dispatch_reloads_original_grant_after_complete(self):
        journal = object()
        denied = Event()
        def withdrawn(_journal, sid, project):
            self.assertIs(_journal, journal)
            self.assertEqual((sid, project), ('original', 'selected'))
            denied.set()
            raise ai.sessions.SessionError('Unknown executor session')
        req = {'session_id': 'original', 'project_id': 'selected', 'profile': 'developer'}
        with TemporaryDirectory() as folder, serve_fixture(scenario='project') as fixture:
            permit = Path(folder) / 'permit'
            permit.touch()
            run = ai.Response(ai.LocalTransport(*fixture.server_address).chat(b'{"stream":true,"messages":[{"role":"user","content":"fixture"}]}'), req)
            with patch.object(ai, 'admin_enabled', return_value=True), patch.object(ai.sessions, 'update_read_lock', nullcontext), \
                 patch.object(ai.sessions, 'administrative_journal', return_value=nullcontext(journal)), \
                 patch.object(ai, 'scope', side_effect=withdrawn), patch.object(ai.sessions, 'dispatch') as execute:
                run.run(os.open(permit, os.O_RDONLY), permit, lambda: True)
            self.assertTrue(denied.is_set())
            self.assertEqual(run.state, 'failed')
            execute.assert_not_called()

    def test_tool_contract_validates_whole_batch_and_profile(self):
        def complete(*calls):
            return ai.protocol.StreamComplete('tool_calls', tuple(ai.protocol.ToolCall(i, str(i), name, json.dumps(args))
                                                                  for i, (name, args) in enumerate(calls)))
        read = ('project_read', {'path': 'README.md'})
        write = ('project_write', {'path': 'README.md', 'content': 'hello'})
        self.assertEqual(ai.tool_batch(complete(read), 'read-only'), [read])
        for bad, profile in [(complete(read, write), 'read-only'), (complete(read), 'none'),
                             (complete(('project_read', {'path': '/outside'})), 'developer'),
                             (complete(('project_build', {'project': 'other'})), 'developer'),
                             (complete(('project_write', {'path': 'doc', 'content': 'x' * 17000})), 'developer')]:
            with self.assertRaises(ValueError):
                ai.tool_batch(bad, profile)

    def test_pinned_project_edit_preserves_other_inode_and_rejects_links(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            original = Path.cwd()
            try:
                os.chdir(root)
                Path('note').write_text('kept')
                os.link('note', 'sibling-name')
                tools.file_action('project_write', {'path': 'note', 'content': 'updated'})
                self.assertEqual(Path('sibling-name').read_text(), 'kept')
                self.assertEqual(tools.file_action('project_read', {'path': 'note'}), 'updated')
                Path('alias').symlink_to('note')
                with self.assertRaises(OSError):
                    tools.file_action('project_read', {'path': 'alias'})
            finally:
                os.chdir(original)


class PanelServices(unittest.TestCase):
    def setUp(self):
        self.adapter = ai.LocalAI(dict)
        self.project = 'a' * 32
        self.generation = 'b' * 32
        self.request = {'project': self.project, 'generation': self.generation,
                        'profile': 'developer', 'previous': None}
        self.journal = SimpleNamespace(hot={}, generation=lambda _: None)
        self.enterContext(patch.object(ai.sessions, 'administrative_journal', return_value=nullcontext(self.journal)))
        self.start = self.enterContext(patch.object(ai.sessions, 'start', return_value={'state': 'authorized'}))
        self.registered = self.enterContext(patch.object(ai, 'registered', return_value=({'settings': {'local_mail': True}}, None, None)))

    def test_fresh_service_options_are_checked_again_before_issuing(self):
        with patch.object(ai, 'installed_developer_services',
                          side_effect=[['dependencies', 'browser', 'private_mail'], ['dependencies', 'private_mail']]):
            self.adapter.profile(self.request)
            self.start.assert_called_once_with(self.journal, self.project, self.generation, ai.AGENT,
                                               profile='developer', services=['dependencies', 'browser', 'private_mail'])
            self.start.reset_mock()
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.adapter.profile({**self.request, 'services': ['browser']})
            self.start.assert_not_called()

    def test_omitted_services_default_only_to_the_available_project_services(self):
        self.registered.return_value = ({'settings': {'local_mail': False}}, None, None)
        with patch.object(ai, 'installed_developer_services', return_value=['dependencies', 'private_mail']):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.adapter.profile({**self.request, 'services': ['private_mail']})
            self.start.assert_not_called()
            self.adapter.profile(self.request)
            self.start.assert_called_once_with(self.journal, self.project, self.generation, ai.AGENT,
                                               profile='developer', services=['dependencies'])

    def test_omitted_services_on_a_replay_reuse_the_existing_policy(self):
        self.journal.generation = lambda _: {'binding': {'services': ['dependencies', 'browser']}}
        with patch.object(ai, 'installed_developer_services') as installed:
            self.adapter.profile(self.request)
            installed.assert_not_called()
        self.start.assert_called_once_with(self.journal, self.project, self.generation, ai.AGENT,
                                           profile='developer', services=['dependencies', 'browser'])

    def test_missing_tools_is_optional_but_a_broken_publication_blocks_developer(self):
        with patch.object(ai, 'tools_release', return_value=nullcontext((None, None))), \
                patch.object(ai, 'private_mail_files', return_value=('mailpit', 'VERSION')):
            self.assertEqual(ai.installed_developer_services(), ['dependencies', 'private_mail'])
        sid = 'c' * 32
        self.journal.hot[sid] = {'state': 'authorized', 'request': {
            'session_id': sid, 'project_id': self.project, 'agent_id': ai.AGENT,
        }}
        with patch.object(ai, 'tools_release', side_effect=FileNotFoundError):
            self.assertIsNone(ai.installed_developer_services())
            with self.assertRaisesRegex(ValueError, 'Developer workspace is unavailable'):
                self.adapter.profile({**self.request, 'previous': sid, 'services': ['dependencies']})
            self.start.assert_not_called()
            self.adapter.profile({**self.request, 'previous': sid, 'profile': 'read-only'})
            self.start.assert_called_once_with(self.journal, self.project, self.generation, ai.AGENT,
                                               profile='read-only', services=None)


if __name__ == '__main__':
    unittest.main()
