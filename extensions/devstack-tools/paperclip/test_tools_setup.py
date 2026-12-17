"""No root, installed Core, real network, database, app or host filesystem required."""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

import bootstrap_owner as boot
import provision_native as native


def identifier(value):
    return str(UUID(int=value))


def encode(data):
    return (json.dumps(data, sort_keys=True) + '\n').encode()


def digest(data):
    return hashlib.sha256(encode(data)).hexdigest()


OWNER = 'synthetic-owner'
AUTH = {'owner': OWNER, 'token': 'pcp_board_' + '0' * 48}
CHALLENGE = 'pcp_cli_auth_' + '1' * 48
PIN = 'e' * 64
PLUGIN, COMPANY, LOCAL, ENV, KEY, CHALLENGE_ID = map(identifier, range(1, 7))
ROOT = 'companies/' + COMPANY
HEALTH = {'status': 'ok', 'commit': boot.COMMIT, 'deploymentMode': 'authenticated',
          'deploymentExposure': 'private', 'authReady': True, 'bootstrapStatus': 'ready',
          'bootstrapInviteActive': False}


class Board:
    route = SimpleNamespace(commit=boot.COMMIT, backend_port=17310, witness='route', server_bundle='bundle')
    company = None
    plugin = False
    environment = False
    default = LOCAL
    changed = False
    users = 1
    leases = []
    health = HEALTH

    def __init__(self):
        self.events = []
        self.after = lambda method, path: None

    def authorize(self):
        return dict(AUTH)

    def request(self, path):
        ids = [COMPANY] if self.company else []
        if path == 'cli-auth/me':
            return dict(userId=OWNER, companyIds=ids, isInstanceAdmin=True, source='board_key', keyId=KEY)
        if path == 'admin/users':
            return [dict(id=OWNER, email=boot.EMAIL, isInstanceAdmin=True,
                         activeCompanyMembershipCount=len(ids))] * self.users
        if path == 'health':
            return self.health
        if path in ('companies', 'companies?scope=accessible'):
            return [self.company] if ids else []
        if path == 'plugins':
            driver = {'driverKey': 'devstack-native', 'kind': 'environment_driver', 'displayName': 'DevStack Native',
                      'supportsTasks': True, 'freshWorkspaceVersion': 1, 'taskStartAuthorizationVersion': 1, 'taskReadinessVersion': 1,
                      'configSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}}
            manifest = dict(id=native.KEY, version=native.VERSION, environmentDrivers=[driver],
                            entrypoints={'worker': './dist/worker.js', 'ui': './dist/ui'},
                            capabilities=['environment.drivers.register', 'ui.action.register'])
            return [dict(pluginKey=native.KEY, packageName=native.NAME, version=native.VERSION, status='ready',
                         packagePath=str(native.PACKAGE), id=PLUGIN, manifestJson=manifest)] * int(self.plugin)
        if path == 'plugins/' + PLUGIN + '/health':
            return dict(pluginId=PLUGIN, status='ready', healthy=True, checks=[dict(passed=True)])
        if path == 'instance/settings':
            return {'defaultEnvironmentId': self.default}
        if path == 'environments/' + LOCAL:
            return dict(driver='local', id=LOCAL)
        if self.environment:
            if path == 'environments/' + ENV:
                return dict(native.ENV, id=ENV, pluginDriver=native.DRIVER)
            if path == 'environments/' + ENV + '/leases':
                return self.leases
        if self.company:
            if path == ROOT:
                return dict(self.company, status='active', issueCounter=0, defaultResponsibleUserId=OWNER)
            if path == ROOT + '/members':
                return dict(members=[dict(companyId=COMPANY, principalId=OWNER, principalType='user',
                                          membershipRole='owner', status='active')])
            if path == ROOT + '/environments':
                return [dict(id=LOCAL, driver='local')] + ([dict(id=ENV, driver='plugin')] if self.environment else [])
            if path == ROOT + '/ai-connections':
                return dict(connections=[], pools=[])
            if path == ROOT + '/tools/connections':
                return dict(connections=[], hiddenCount=0)
            if path.startswith(ROOT + '/'):
                return [{}] if self.changed else []
        raise AssertionError('Unexpected read')

    def send(self, method, path, body):
        self.events.append((method, path))
        if (method, path) == ('POST', 'plugins/install') and body == native.INSTALL:
            self.plugin = True
            response = dict(id=PLUGIN)
        elif (method, path) == ('POST', 'companies'):
            self.company = dict(id=COMPANY, name=body['name'], createdAt='initial', updatedAt='same')
            response = dict(self.company)
        elif (method, path) == ('POST', ROOT + '/environments') and body == native.ENV:
            self.environment = True
            response = dict(id=ENV)
        elif (method, path) == ('PATCH', 'instance/settings') and body == {'defaultEnvironmentId': ENV}:
            self.default = ENV
            response = body
        elif (method, path) == ('DELETE', ROOT):
            self.company = None
            response = dict(ok=True)
        else:
            raise AssertionError('Unexpected write')
        self.after(method, path)
        return response


class Fixture(unittest.TestCase):
    def setUp(self):
        self.board = Board()
        self.store = {'board': encode(AUTH), 'enrolled': encode({'owner_user_id': OWNER})}
        self.fence = dict(mode='off', revision='one')
        self.journal = ({}, {})
        self.generation = 0
        self.channels = 2
        sessions = SimpleNamespace(encoded=encode, replace_private=self.save, TERMINAL={'settled'})
        admin = SimpleNamespace(RECOVERY_ENROLLMENT='enrolled', idle_channel_observed=lambda: self.channels,
                                owner_settled=lambda: True, pilot_records=lambda: self.journal)
        admission = SimpleNamespace(read=lambda: dict(self.fence), operation_lock=lambda _: nullcontext(),
                                    OWNER_RECOVERY_WITNESS='pending-recovery')
        pc = SimpleNamespace(CONFIG='policy', AGENT='native', uuid=lambda value: str(UUID(value)),
                             protected_bytes=lambda path, _: self.store[path], json_object=json.loads,
                             load_policy=lambda: dict(self.private('policy'), config_stamp=self.generation),
                             company_enrolled=lambda policy, name: name in policy['project_companies'].values())
        self.pp = SimpleNamespace(private=self.private, digest=digest, admission=admission, pc=pc, admin=admin,
                                  sessions=sessions, protected_parents=lambda _: None, PENDING='pending', BOARD='board',
                                  Board=lambda: self.board, catalogue=lambda _: {'state': 'ready', 'companies': []},
                                  caps=SimpleNamespace(state_directory=lambda: Path('/mock/caps')))
        for item, name, value in ((native, 'pp', self.pp), (native, 'files', lambda: ('verified', 'bundle')),
                                  (boot, 'tls', lambda: (None, PIN)), (native.Setup, 'send', self.board.send),
                                  (os.path, 'lexists', lambda path: path in self.store),
                                  (boot.FirstOwner, 'request', lambda api, path, *, board=None: self.board.request(path))):
            self.enterContext(patch.object(item, name, value))

    def private(self, path):
        if path not in self.store:
            raise FileNotFoundError
        return json.loads(self.store[path])

    def save(self, path, data):
        if path == 'policy':
            self.generation += 1
        self.store[path] = data


class SetupTests(Fixture):
    def prepare(self):
        return native.Setup('prepare').prepare()

    def test_public_health_is_redacted_but_board_health_must_confirm_auth(self):
        redacted = {k: v for k, v in HEALTH.items() if k != 'authReady'}
        boot.healthy(redacted, public=True)
        with self.assertRaises(boot.Stop):
            boot.healthy(redacted)
        with self.assertRaises(boot.Stop):
            boot.healthy(dict(redacted, commit='other'), public=True)

    def test_read_only_inspect_after_open_does_not_close_or_modify_the_gate(self):
        self.prepare()
        self.fence.update(mode='open', revision='two')
        before = dict(self.store)
        self.assertEqual(native.Setup('inspect').inspect(),
                         dict(protected_package=True, owner=True, gate='open', organizations=0,
                              plugin_ready=True, channels=2, settled=True))
        self.assertEqual(self.fence, {'mode': 'open', 'revision': 'two'})
        self.assertEqual(before, self.store)
        self.assertEqual(len(self.board.events), 5)

    def test_exact_mutations_policy_and_repeat(self):
        result = self.prepare()
        self.assertEqual(self.board.events, [('POST', 'plugins/install'), ('POST', 'companies'),
                         ('POST', ROOT + '/environments'), ('PATCH', 'instance/settings'), ('DELETE', ROOT)])
        self.assertEqual(self.private('policy'), {'company_id': None, 'native_environment_id': ENV,
                         'api_cert_sha256': PIN, 'api_port': 17443, 'project_companies': {},
                         'project_revisions': {}, 'projects': {}, 'late_write_issue_ids': []})
        self.assertEqual(self.prepare(), result)
        self.assertEqual(native.Setup('verify').verify(), result)
        self.assertEqual(len(self.board.events), 5)
        self.assertEqual(self.generation, 1)
        self.assertEqual(result['channels'], 2)
        self.assertNotIn(AUTH['token'], str(self.store[native.RECEIPT]))

    def test_empty_already_configured_instance_keeps_its_policy_and_default(self):
        self.board.plugin = self.board.environment = True
        self.board.default = ENV
        self.store['policy'] = json.dumps(native.empty_policy(ENV, PIN)).encode()
        self.prepare()
        self.assertEqual(self.generation, 0)
        self.assertEqual(self.board.events, [])

    def test_protect_nonempty_policy_pin_mapping_and_previous_bytes(self):
        for changes in (dict(company_id=COMPANY), dict(projects={KEY: 'demo'}), dict(api_cert_sha256='0' * 64)):
            self.store['policy'] = encode(dict(native.empty_policy(ENV, PIN), **changes))
            with self.assertRaises(boot.Stop):
                self.prepare()
        self.assertFalse(self.board.events)
        self.store['policy'] = encode(native.empty_policy(LOCAL, PIN))
        self.prepare()
        self.assertEqual(self.private('policy')['native_environment_id'], ENV)
        self.store['policy'] += b' '
        with self.assertRaises(boot.Stop):
            self.prepare()

    def test_must_be_private_pinned_idle_empty_and_gate_closed(self):
        for field, value in [('plugin', 2), ('company', dict(id=COMPANY)), ('users', 2),
                             ('health', dict(HEALTH, commit='other')), ('health', dict(HEALTH, cloud=True))]:
            with patch.object(self.board, field, value), self.assertRaises(boot.Stop):
                self.prepare()
        self.journal = ({'sid': dict(state='authorized', request={'agent_id': 'native'})}, {})
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.journal = ({}, {})
        self.fence['mode'] = 'open'
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertEqual(self.board.events, [])

    def test_channel_loss_or_live_lease_stops_policy_publication(self):
        self.board.plugin = self.board.environment = True
        self.board.default = ENV
        self.board.leases = [object()]
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.board.leases = []
        self.channels = 1
        with patch.object(native.time, 'monotonic', side_effect=[0, 60]), self.assertRaises(boot.Stop):
            self.prepare()
        self.assertNotIn('policy', self.store)
        self.assertFalse(self.board.events)

    def test_changed_organization_prevents_delete_and_publish(self):
        def changed(method, path):
            if method == 'PATCH':
                self.board.changed = True
        self.board.after = changed
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertNotIn(('DELETE', ROOT), self.board.events)
        self.assertNotIn('policy', self.store)
        self.board.changed = False
        self.board.company['updatedAt'] = 'later'
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertNotIn(('DELETE', ROOT), self.board.events)

    def test_lost_create_reply_never_adopts_organization_by_name(self):
        def lost(method, path):
            if path == 'companies':
                raise TimeoutError
        self.board.after = lost
        with self.assertRaises(TimeoutError):
            self.prepare()
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertEqual(len(self.board.events), 2)

    def test_lost_environment_creation_does_not_duplicate_or_delete(self):
        def lost(method, path):
            if path.endswith('/environments'):
                raise TimeoutError
        self.board.after = lost
        with self.assertRaises(TimeoutError):
            self.prepare()
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertEqual(len(self.board.events), 3)
        self.assertIsNotNone(self.board.company)

    def test_lost_delete_reply_recovers_without_replay(self):
        def lost(method, path):
            if method == 'DELETE':
                raise TimeoutError
        self.board.after = lost
        with self.assertRaises(TimeoutError):
            self.prepare()
        self.assertNotIn('policy', self.store)
        self.prepare()
        self.assertEqual(len(self.board.events), 5)

    def test_changed_policy_after_delete_never_replaced(self):
        other = encode(native.empty_policy(LOCAL, PIN))
        def concurrent(method, path):
            if method == 'DELETE':
                self.store['policy'] = other
        self.board.after = concurrent
        for _ in range(2):
            with self.assertRaises(boot.Stop):
                self.prepare()
        self.assertEqual(self.store['policy'], other)

    def test_lost_local_write_confirmation_verifies_exact_target(self):
        def interrupted(path, data):
            self.save(path, data)
            if path == 'policy':
                raise OSError
        with patch.object(self.pp.sessions, 'replace_private', interrupted), self.assertRaises(OSError):
            self.prepare()
        self.prepare()
        self.assertEqual(self.generation, 1)
        self.assertEqual(len(self.board.events), 5)

    def test_gate_change_before_publication_refuses_to_write(self):
        def unlock(deadline):
            self.fence.update(mode='open', revision='two')
            return nullcontext()
        self.pp.admission.operation_lock = unlock
        with self.assertRaises(boot.Stop):
            self.prepare()
        self.assertNotIn('policy', self.store)

    def test_outstanding_grant_receipt_blocks_mutations(self):
        root = self.pp.caps.state_directory()
        self.store.update({root.parent: None, root: None})
        self.pp.sessions.private_directory = lambda path: None
        self.pp.caps.records = lambda key: ({'profile': 'read-only'}, None)
        with patch.object(Path, 'iterdir', return_value=[root / ('1' * 32 + '.json')]), self.assertRaises(boot.Stop):
            self.prepare()
        self.assertEqual(self.board.events, [])

    def test_machine_route_identity_cannot_differ(self):
        with patch.object(boot.FirstOwner, 'verify', side_effect=boot.Stop('Wrong owner')), self.assertRaises(boot.Stop):
            self.prepare()
        self.assertEqual(self.board.events, [])

    def test_browser_bundle_witness_must_match_before_board_authorization(self):
        with patch.object(self.board.route, 'server_bundle', 'other'), patch.object(self.board, 'authorize') as auth:
            with self.assertRaises(boot.Stop):
                self.prepare()
            auth.assert_not_called()
        self.assertEqual(self.board.events, [])


class SignupTests(Fixture):
    def local_login(self, *, changed=False, already=False):
        api = boot.FirstOwner(None, PIN)
        self.steps = []
        def request(path, body=None, *, board=None):
            self.steps.append(path)
            if path == 'health':
                return HEALTH if already or len(self.steps) > 1 else dict(HEALTH, bootstrapStatus='bootstrap_pending')
            if path == 'auth/sign-up/email':
                api.cookies = [object()]
                self.assertEqual(body['email'], boot.EMAIL)
                return dict(user=dict(id=OWNER, email=boot.EMAIL))
            if path == 'auth/get-session':
                return dict(user=dict(id='changed' if changed else OWNER, email=boot.EMAIL))
            if path == 'bootstrap/claim':
                return dict(claimed=True, userId=OWNER)
            if path == 'cli-auth/challenges':
                self.assertEqual(body['requestedAccess'], 'board')
                return dict(id=CHALLENGE_ID, token=CHALLENGE, boardApiToken=AUTH['token'])
            if path == 'cli-auth/challenges/' + CHALLENGE_ID + '/approve':
                self.assertEqual(body, {'token': CHALLENGE})
                return dict(approved=True, status='approved', userId=OWNER, keyId=KEY, companyId=None, agentId=None)
            if path == 'auth/sign-out':
                return {'success': True}
            if path == 'cli-auth/me':
                self.assertEqual(board, AUTH['token'])
            return self.board.request(path)
        api.request = request
        reader, writer = os.pipe()
        with os.fdopen(writer, 'wb') as stream:
            stream.write(b'x' * 30 + b'\n')
        with os.fdopen(reader, 'rb') as stream:
            return api.bootstrap(stream)

    def test_signup_claim_exact_challenge_board_and_logout(self):
        self.assertEqual(self.local_login(), AUTH)
        self.assertLess(self.steps.index('bootstrap/claim'), self.steps.index('cli-auth/challenges'))
        self.assertEqual(self.steps[-1], 'auth/sign-out')

    def test_no_takeover_on_rerun_or_wrong_login(self):
        with self.assertRaises(boot.Stop):
            self.local_login(already=True)
        self.assertEqual(self.steps, ['health'])
        with self.assertRaises(boot.Stop):
            self.local_login(changed=True)
        self.assertNotIn('bootstrap/claim', self.steps)
        self.assertEqual(self.steps[-1], 'auth/sign-out')

    def test_no_regular_file_password_input(self):
        api = boot.FirstOwner(None, PIN)
        api.request = Mock(return_value=dict(HEALTH, bootstrapStatus='bootstrap_pending'))
        with open(os.devnull, 'rb') as source, self.assertRaises(boot.Stop):
            api.bootstrap(source)
        api.request.assert_called_once_with('health')

    def test_enroll_and_recover_exact_pair_without_reissuing(self):
        self.store.clear()
        api = boot.FirstOwner(None, PIN)
        with patch.object(boot, 'unprivileged_signup', return_value=AUTH) as signup:
            boot.enroll(self.pp, api, lambda: None)
            del self.store['enrolled']
            boot.enroll(self.pp, api, lambda: None)
            boot.enroll(self.pp, api, lambda: None)
        signup.assert_called_once()
        self.assertEqual(self.private('enrolled'), {'owner_user_id': OWNER})
        self.assertEqual(self.private('board'), AUTH)

    def test_unrelated_enrollment_is_never_overwritten(self):
        self.store['enrolled'] = encode({'owner_user_id': 'elsewhere'})
        with self.assertRaises(boot.Stop):
            boot.enroll(self.pp, boot.FirstOwner(None, PIN), lambda: None)
        self.assertEqual(self.private('enrolled'), {'owner_user_id': 'elsewhere'})
