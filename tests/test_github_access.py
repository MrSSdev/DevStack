"""Project GitHub decisions against synthetic Native runs, with no network."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import github_access as access
import paperclip_native_postdrain as native


class GitHubAccess(unittest.TestCase):
    def setUp(self):
        self.policy = {
            'project_id': 'a' * 32, 'revision': 'b' * 32,
            'repositories': [
                {'id': 12, 'name': 'MrSSdev/tools', 'access': 'read'},
                {'id': 13, 'name': 'MrSSdev/docs', 'access': 'write'},
                {'id': 14, 'name': 'MrSSdev/code', 'access': 'ask'},
                {'id': 15, 'name': 'MrSSdev/pages', 'access': 'ask'},
                {'id': 16, 'name': 'OtherOwner/code', 'access': 'ask'},
            ],
        }
        session = dict(project_id=self.policy['project_id'], session_id='c' * 32,
                       generation='d' * 32, profile='developer')
        scope = {field: str(uuid4()) for field in native.SCOPE}
        self.record = {
            'schema': 1, 'phase': 'running', 'scope': scope, 'session': session,
            'boot': str(uuid4()), 'taskId': str(uuid4()), 'leaseId': str(uuid4()),
            'writer': [100, 200, 1, 2], 'owner': ['devstack-paperclip-native@0-123-456.service', 'f' * 32],
            'artifact': ['sha256:' + 'a' * 64, 1000, 1000], 'rootIdentity': [1, 2],
            'homeIdentity': [[1, 3], [1, 4]], 'accountDigest': 'b' * 64, 'subscriptionDigest': 'c' * 64,
            'snapshotDigest': None,
        }
        self.grant = dict(session, boot=self.record['boot'], task_id=self.record['taskId'],
                          lease_id=self.record['leaseId'], run_id=scope['runId'], confirmed=True,
                          binding='d' * 64, cap_revision='e' * 32, policy_revision=self.policy['revision'])

    def request(self, *ids, **overrides):
        args = dict(now=100, expires_at=200, nonce='1' * 32)
        return access.request_write(self.policy, self.record, self.grant, list(ids), **{**args, **overrides})

    def approve(self, request, now=110):
        return access.approve(self.policy, self.record, self.grant, request, now=now, revision=request['revision'])

    def decide(self, repo=14, *, write=True, approval=None, now=110):
        return access.decide(self.policy, self.record, self.grant, repo, write=write, approval=approval, now=now)

    def test_native_record_compatibility_and_multiple_commands(self):
        with tempfile.TemporaryDirectory() as work, patch.object(native, 'protected_parents'), \
                patch.object(native, 'private_file', side_effect=lambda path, _: os.open(path, os.O_RDONLY)):
            path = Path(work) / native.RECORD
            path.write_text(json.dumps(self.record))
            self.record = native.load(path)
        request = self.request(15, 14)
        self.assertRegex(request['id'], r'^op-[0-9a-f]{32}$')
        self.assertRegex(request['revision'], r'^[0-9a-f]{64}$')
        self.assertEqual(self.request(14, 15), request)
        self.policy['repositories'].reverse()
        approval = json.loads(json.dumps(self.approve(request)))
        request['repository_ids'].append(16)
        for repo, now in ((14, 110), (15, 130), (14, 199)):
            self.assertEqual(self.decide(repo, approval=approval, now=now), 'allow')
        self.assertEqual(self.decide(16, approval=approval), 'deny')

    def test_modes_and_no_implicit_access(self):
        for repo, read, write in ((12, 'allow', 'deny'), (13, 'allow', 'allow'),
                                  (14, 'allow', 'ask'), (17, 'deny', 'deny')):
            self.assertEqual(self.decide(repo, write=False), read)
            self.assertEqual(self.decide(repo), write)
        for invalid in (None, 0, 'false', 1):
            self.assertEqual(self.decide(13, write=invalid), 'deny')
        for invalid in (13.0, '13', True, None):
            self.assertEqual(self.decide(invalid), 'deny')
        self.policy['repositories'] = []
        self.assertEqual(self.decide(13, write=False), 'deny')
        self.assertEqual(self.decide(13), 'deny')

    def test_bad_policy_is_rejected_as_a_whole(self):
        row = self.policy['repositories'][0]
        for changes in (dict(id=True), dict(id=0), dict(id=2**53), dict(id='12'), dict(id=14),
                        dict(name='MrSSdev/Docs'), dict(name='a/..'), dict(name='a/b.git'),
                        dict(name='a/b/c'), dict(name='a/code\n'), dict(name='https://github.com/x/y'),
                        dict(access='admin'), dict(agent='any'), dict(access=None)):
            with self.subTest(changes=changes):
                self.policy['repositories'][0] = {**row, **changes}
                with self.assertRaises(ValueError):
                    access.validate_policy(self.policy)
                self.assertEqual(self.decide(13), 'deny')
        self.policy['repositories'][0] = row
        for changes in (dict(revision='a' * 31), dict(project_id='B' * 32), dict(organization='x'),
                        dict(repositories={}), dict(repositories=None)):
            with self.assertRaises(ValueError):
                access.validate_policy({**self.policy, **changes})

    def test_only_exact_ask_relationships_can_be_requested(self):
        for ids in ((), (14, 14), (14, 12), (13,), (14, 99), (14.0,), (True,), ('14',)):
            with self.assertRaises(ValueError):
                self.request(*ids)
        pending = self.request(14)
        self.assertEqual(self.decide(approval=pending), 'deny')
        approved = self.approve(pending)
        self.assertEqual(self.decide(12, approval=approved), 'deny')
        approved['request']['repository_ids'].append(16)
        self.assertEqual(self.decide(16, approval=approved), 'deny')

    def test_stale_post_cannot_approve_a_replacement_or_modified_request(self):
        first = self.request(14)
        for new in (self.request(14, nonce='2' * 32), self.request(14, 15), self.request(14, expires_at=201)):
            self.assertNotEqual(first['id'], new['id'])
            with self.assertRaises(ValueError):
                access.approve(self.policy, self.record, self.grant, new, now=110, revision=first['revision'])
        for changes in (dict(id='op-' + 'e' * 32), dict(repository_ids=[15]), dict(created_at=99),
                        dict(expires_at=210), dict(confirmed=True), dict(revision='b' * 64)):
            with self.assertRaises(ValueError):
                self.approve({**first, **changes})

    def test_approval_is_bounded_and_expires_at_the_deadline(self):
        for changes in (dict(now=-1), dict(now=True), dict(expires_at=100),
                        dict(expires_at=101 + access.MAX_APPROVAL_SECONDS), dict(nonce='x')):
            with self.assertRaises(ValueError):
                self.request(14, **changes)
        pending = self.request(14)
        for now in (99, 200, 201, 111.0):
            with self.assertRaises(ValueError):
                self.approve(pending, now)
        granted = self.approve(pending)
        for now in (109, 200, 201, None):
            self.assertEqual(self.decide(approval=granted, now=now), 'deny')

    def test_unconfirmed_or_mismatched_execution_cannot_read_or_write(self):
        baseline = self.grant
        for field, value in (('confirmed', 1), ('confirmed', False), ('session_id', 'e' * 32),
                             ('project_id', 'e' * 32), ('generation', 'e' * 32), ('policy_revision', 'f' * 32),
                             ('cap_revision', None), ('binding', ''), ('task_id', str(uuid4())),
                             ('run_id', str(uuid4())), ('lease_id', str(uuid4())), ('boot', str(uuid4()))):
            self.grant = {**baseline, field: value}
            self.assertEqual(self.decide(12, write=False), 'deny')
            self.assertEqual(self.decide(13), 'deny')
        self.grant = baseline
        for phase in ('launching', 'lineage', 'reaped', 'retired', None):
            self.record['phase'] = phase
            self.assertEqual(self.decide(13), 'deny')
        self.record['phase'] = 'running'
        self.grant['profile'] = self.record['session']['profile'] = 'read-only'
        self.assertEqual(self.decide(12, write=False), 'deny')
        self.grant['project_id'] = self.record['session']['project_id'] = None
        self.assertEqual(self.decide(13), 'deny')

    def test_reused_session_or_changed_approval_context_invalidates_decisions(self):
        request = self.request(14)
        approval = self.approve(request)
        original = self.policy, self.record, self.grant
        for field in ('generation', 'session_id', 'runId', 'issueId', 'companyId', 'agentId', 'environmentId',
                      'taskId', 'leaseId', 'boot', 'owner', 'writer', 'binding', 'cap_revision', 'revision',
                      'name', 'access', 'removed'):
            with self.subTest(field=field):
                self.policy, self.record, self.grant = deepcopy(original)
                if field in ('session_id', 'generation'):
                    self.grant[field] = self.record['session'][field] = 'f' * 32
                elif field in native.SCOPE:
                    self.record['scope'][field] = str(uuid4())
                    self.grant['run_id'] = self.record['scope']['runId']
                elif field in ('taskId', 'leaseId', 'boot'):
                    key = {'taskId': 'task_id', 'leaseId': 'lease_id', 'boot': 'boot'}[field]
                    self.grant[key] = self.record[field] = str(uuid4())
                elif field == 'owner':
                    self.record['owner'][1] = 'a' * 32
                elif field == 'writer':
                    self.record['writer'][0] += 1
                elif field in ('binding', 'cap_revision'):
                    self.grant[field] = 'f' * len(self.grant[field])
                elif field == 'revision':
                    self.grant['policy_revision'] = self.policy['revision'] = 'f' * 32
                elif field == 'removed':
                    self.policy['repositories'].pop()
                else:
                    self.policy['repositories'][0][field] = 'owner/moved' if field == 'name' else 'write'
                self.assertEqual(self.decide(), 'ask')
                self.assertEqual(self.decide(approval=approval), 'deny')
                with self.assertRaises(ValueError):
                    self.approve(request)
