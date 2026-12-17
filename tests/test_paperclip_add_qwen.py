"""The only mutation of the Qwen owner action is a fixed Board hire."""
from copy import deepcopy
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_projects as flow

COMPANY, LOCAL, AGENT, APPROVAL, OTHER = (
    '40000000-0000-4000-8000-00000000000' + digit for digit in '12345')
ROOT = 'companies/' + COMPANY
HIRE = {'name': 'Qwen', 'role': 'general', 'adapterType': 'process', 'runner': 'legacy',
        'defaultEnvironmentId': LOCAL,
        'adapterConfig': {'command': '/usr/bin/python3',
                          'args': ['-I', '-S', '/opt/devstack/daemon/paperclip_pc01.py', 'qwen'],
                          'timeoutSec': 960, 'graceSec': 10},
        'runtimeConfig': {'heartbeat': {'enabled': False, 'wakeOnDemand': True}}}


class QwenHire(unittest.TestCase):
    def setUp(self):
        def fake(module, name, **options):
            return self.enterContext(patch.object(module, name, **options))

        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake(flow, 'REGISTRY', new=self.base / 'projects.json')
        fake(flow, 'protected_parents')
        fake(flow, 'private', side_effect=lambda path: {
            flow.BOARD: {'owner': 'owner', 'token': 'fixture-only-not-sent'},
            flow.admin.RECOVERY_ENROLLMENT: {'owner_user_id': 'owner'}}[path])
        self.admin = fake(flow.admin, 'require_admin_mode')
        self.channel = fake(flow, '_qwen_channel', return_value=True)
        fake(flow.Board, '__init__', return_value=None)
        self.api = fake(flow.Board, 'request', side_effect=self.request)
        self.company = {'id': COMPANY, 'issuePrefix': 'OR', 'name': 'Organization', 'status': 'active'}
        self.me = {'userId': 'owner', 'isInstanceAdmin': True, 'companyIds': [COMPANY],
                   'memberships': [{'companyId': COMPANY, 'membershipRole': 'owner', 'status': 'active'}]}
        self.environments = [{'driver': 'plugin', 'id': OTHER, 'status': 'active'},
                             {'driver': 'local', 'id': LOCAL, 'status': 'active'}]
        self.agent = dict(deepcopy(HIRE), id=AGENT, companyId=COMPANY, status='idle')
        self.agent.pop('runner')  # Paperclip consumes the runner selection at creation.
        self.agent['runtimeConfig']['heartbeat']['maxConcurrentRuns'] = 1
        self.approval = None
        self.agents, self.posts = [], []
        self.lost = False
        self.choice = {'company': COMPANY, 'company_revision': flow.Board().companies()[COMPANY]['revision']}

    def request(self, path, body=None):
        if body is not None:
            self.assertEqual(path, ROOT + '/agent-hires')
            self.assertEqual(body, getattr(self, "expected", HIRE))
            self.posts.append(path)
            self.agents.append(self.agent)
            if self.lost:
                raise TimeoutError
            return {'agent': self.agent, 'approval': self.approval}
        return {
            'cli-auth/me': self.me,
            'companies?scope=accessible': [self.company],
            ROOT + '/environments': self.environments,
            ROOT + '/agents': self.agents,
            ROOT + '/approvals?status=pending': [self.approval] if self.approval else [],
        }[path]

    def test_registered_model_process_is_distinct_and_idempotent(self):
        from llama_launchers import model_key
        self.agents.append(deepcopy(self.agent))
        config = flow.process_config(model_key('local-test'))
        profile = dict(name='Example', model='local-test')
        self.agent.update(name='Example', adapterConfig=config, id=OTHER)
        self.expected = dict(HIRE, name='Example', adapterConfig=config)
        self.assertEqual(flow.add_qwen(self.choice, profile=profile)['state'], 'added')
        self.assertEqual(flow.add_qwen(self.choice, profile=profile)['state'], 'existing')
        self.assertEqual(self.posts, [ROOT + '/agent-hires'])
        self.assertEqual(flow.process_binding(config), model_key('local-test'))
        self.assertIsNone(flow.process_binding(dict(config, shell=True)))

    def pending(self):
        self.agent['status'] = 'pending_approval'
        self.approval = {'id': APPROVAL, 'type': 'hire_agent', 'companyId': COMPANY,
                         'payload': {'agentId': AGENT}, 'status': 'pending'}

    def check(self, expected):
        self.assertEqual(flow.add_qwen(self.choice), {'state': expected})

    def test_explicit_local_hire_once_even_without_a_project(self):
        with (patch.object(flow.admin, 'access') as access, patch.object(flow.admin, 'mapping') as mapping,
              patch.object(flow.sessions, 'run') as command):
            self.check('added')
            self.check('existing')
            self.agent['name'] = 'Renamed in Paperclip'
            self.check('existing')
            access.assert_not_called()
            mapping.assert_not_called()
            command.assert_not_called()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_preparing_is_a_confirmed_hire_and_not_an_activation(self):
        self.agent.update(status='paused', lifecycleState='preparing', lifecycleHolds=[])
        self.check('added')
        self.assertEqual(list(self.base.iterdir()), [])
        self.check('existing')
        self.agent.update(status='idle', lifecycleState='ready')
        self.check('existing')
        self.assertEqual(len(self.posts), 1)

    def test_paused_with_a_hold_is_not_a_confirmed_preparation(self):
        self.agent.update(status='paused', lifecycleState='preparing', lifecycleHolds=['manual'])
        self.check('unconfirmed')
        self.assertEqual(len(list(self.base.iterdir())), 1)

    def test_approval_is_never_an_activation(self):
        self.pending()
        self.check('approval')
        self.check('approval')
        self.agent['status'] = 'idle'
        self.check('existing')
        self.assertEqual(len(self.posts), 1)

    def test_lost_reply_blocks_even_a_retry_before_catalogue_visibility(self):
        self.lost = True
        self.check('unconfirmed')
        marker, = self.base.iterdir()
        self.assertEqual(marker.read_bytes(), b'')
        self.agents.clear()
        self.check('unconfirmed')
        self.agents.append(self.agent)
        self.check('existing')
        self.assertFalse(marker.exists())
        self.assertEqual(len(self.posts), 1)

    def test_orphan_pending_hire_requires_matching_pending_approval(self):
        self.pending()
        self.approval['payload']['agentId'] = OTHER
        self.check('unconfirmed')
        self.check('unconfirmed')
        self.approval['payload']['agentId'] = AGENT
        self.check('approval')
        self.assertEqual(len(self.posts), 1)

    def test_admin_owner_scope_and_membership(self):
        self.admin.side_effect = ValueError
        self.check('unsupported')
        self.admin.side_effect = None
        for field, altered in [('userId', 'someone-else'), ('isInstanceAdmin', False), ('companyIds', [OTHER])]:
            with patch.dict(self.me, {field: altered}):
                self.check('unsupported')
        for field, altered in [('status', 'inactive'), ('companyId', OTHER), ('membershipRole', 'member')]:
            with patch.dict(self.me['memberships'][0], {field: altered}):
                self.check('unsupported')
        self.assertFalse(self.posts)

    def test_strict_input_and_stale_or_inaccessible_company(self):
        self.api.reset_mock()
        for value in (None, {}, dict(self.choice, company=COMPANY + '/projects'), dict(self.choice, role='ceo'),
                      dict(self.choice, company_revision=1), dict(self.choice, adapterConfig={})):
            self.assertEqual(flow.add_qwen(value), {'state': 'stale'})
        self.api.assert_not_called()
        for field, value in [('name', 'Updated'), ('updatedAt', 'later'), ('status', 'paused'), ('id', OTHER)]:
            with patch.dict(self.company, {field: value}):
                self.check('stale')
        self.assertFalse(self.posts)

    def test_no_fallback_to_instance_default_or_unavailable_channel(self):
        self.channel.return_value = False
        self.check('unsupported')
        self.channel.return_value = True
        with patch.dict(self.environments[1], {'status': 'disabled'}):
            self.check('unsupported')
        self.environments.append(dict(self.environments[1], id=AGENT))
        self.check('unsupported')
        self.assertFalse(self.posts)

    def test_conflicts_never_change_existing_agents(self):
        for field, changed in [('adapterType', 'paperclip_runner'), ('defaultEnvironmentId', OTHER),
                               ('runtimeConfig', {'heartbeat': {'enabled': True}}),
                               ('adapterConfig', dict(HIRE['adapterConfig'], cwd='/')),
                               ('name', 'Qwen')]:
            self.agents = [dict(self.agent, **{field: changed})]
            if field == 'name':
                self.agents.append(dict(self.agent, id=OTHER))
            self.check('conflict')
        self.agents = [dict(self.agent, name='qWeN!', adapterType='http')]
        self.check('conflict')
        self.agents = [dict(self.agent, companyId=OTHER)]
        self.check('unconfirmed')
        self.assertFalse(self.posts)

    def test_offline_and_explicit_refusal_have_distinct_outcomes(self):
        with patch.object(flow.Board, 'authorize', side_effect=TimeoutError):
            self.check('offline')
        with flow.QWEN_HIRE_LOCK:
            self.check('unconfirmed')

        def deny(path, body=None):
            if body is not None:
                raise flow.Failure(reason)
            return self.request(path)

        self.api.side_effect = deny
        for reason, expected in [('denied', 'unsupported'), ('not-sent', 'offline')]:
            self.check(expected)
            self.assertEqual(list(self.base.iterdir()), [])
        self.assertFalse(self.posts)


class QwenChannel(unittest.TestCase):
    def test_tls_failure_is_known_to_precede_the_hire(self):
        board = flow.Board.__new__(flow.Board)
        board.token = None
        board.context = flow.ssl.SSLContext(flow.ssl.PROTOCOL_TLS_CLIENT)
        with (patch.object(flow.socket, 'create_connection', side_effect=TimeoutError),
              self.assertRaises(flow.Failure) as rejected):
            board.request(ROOT + '/agent-hires', HIRE)
        self.assertEqual(rejected.exception.state, 'not-sent')

    def test_only_the_native_process_channel_without_starting_it(self):
        policy = dict(native_environment_id=OTHER, late_write_issue_ids=[], projects={})
        info = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_gid=100)
        with (patch.object(flow.admin, 'pilot_policy', return_value=policy),
              patch.object(flow.os, 'stat', return_value=info),
              patch.object(flow.grp, 'getgrnam', return_value=SimpleNamespace(gr_gid=100)),
              patch.object(flow.socket, 'create_connection') as connect):
            self.assertTrue(flow._qwen_channel())
            info.st_gid = 101
            self.assertFalse(flow._qwen_channel())
            info.st_gid = 100
            policy.pop('native_environment_id')
            self.assertFalse(flow._qwen_channel())
            connect.assert_not_called()
