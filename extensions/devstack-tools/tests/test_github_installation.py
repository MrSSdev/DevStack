"""Offline GitHub App acceptance client tests, using a throwaway in-memory key."""
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
import github_installation as app


OWNER = 'Example-Team'
REPOS = {'Example-Team/code': 41, 'Example-Team/docs': 42}
READ = dict(contents='read', issues='read', pull_requests='read', actions='read',
            checks='read', metadata='read', statuses='read')
WRITE = dict(READ, contents='write', issues='write', pull_requests='write')


def _reply(status, payload=None):
    response = Mock(status=status, length=0)
    response.getheader.return_value = None
    response.read.return_value = json.dumps(payload).encode()
    return response


def _exchange(repo_id=41, write=False, *, selection='selected', private=True, login=OWNER, repos=REPOS):
    owner = dict(login=login, id=12, type='User')
    installation = dict(id=19, app_id=11, app_slug='test-app', account=owner, target_type='User',
                        target_id=12, permissions=WRITE.copy(), repository_selection=selection,
                        suspended_at=None, suspended_by=None)
    repo = dict(id=repo_id, full_name=next(name for name, value in repos.items() if value == repo_id),
                owner=owner, private=private, visibility='private' if private else 'public')
    expires = datetime.fromtimestamp(time.time() + 3500, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    token = dict(token=f'test-credential-{repo_id}', permissions=(WRITE if write else READ).copy(),
                 expires_at=expires, repositories=[repo], repository_selection='selected')
    return [_reply(200, [installation]), _reply(201, token),
            _reply(200, dict(total_count=1, repositories=[repo])), _reply(204)]


def _modify(response, change):
    data = json.loads(response.read.return_value)
    change(data)
    response.read.return_value = json.dumps(data).encode()


def _catalog(selection='selected'):
    installation, token, _, revoke = _exchange(selection=selection)
    _modify(token, lambda data: data.pop('repositories'))
    _modify(token, lambda data: data.update(permissions={'metadata': 'read'}, repository_selection=selection))
    owner = dict(login=OWNER, id=12, type='User')
    repos = [dict(id=41, full_name=OWNER + '/code', owner=owner, private=True),
             dict(id=42, full_name=OWNER + '/docs', owner=owner, private=False),
             dict(id=43, full_name=OWNER + '/sdk', owner=owner, private=False)]
    first = _reply(200, dict(total_count=3, repositories=repos[:2]))
    first.getheader.return_value = '<https://unrelated.invalid/>; rel="next"'
    return [installation, token, first, _reply(200, dict(total_count=3, repositories=repos[2:])), revoke]


class InstallationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        key = subprocess.check_output(['/usr/bin/openssl', 'genpkey', '-algorithm', 'RSA',
                                       '-pkeyopt', 'rsa_keygen_bits:2048'], stderr=subprocess.DEVNULL)
        cls.registration = dict(pem=key.decode('ascii'), slug='test-app', id=11)
        cls.public = subprocess.check_output(['/usr/bin/openssl', 'pkey', '-pubout'], input=key)

    def setUp(self):
        connection = patch.object(app.http.client, 'HTTPSConnection')
        self.addCleanup(connection.stop)
        self.connection = connection.start()
        self.client = self.connection.return_value
        self.installation = app.Installation(self.registration, OWNER, REPOS)

    def test_jwt_signature_and_key_not_in_command_or_environment(self):
        with patch.object(app.subprocess, 'run', wraps=subprocess.run) as run:
            encoded = app._jwt(11, self.registration['pem'].encode())
            command = run.call_args.args[0]
            self.assertNotIn('PRIVATE KEY', str(command))
            self.assertEqual(run.call_args.kwargs['env'], {'LC_ALL': 'C'})
            self.assertEqual(run.call_args.kwargs['stderr'], subprocess.DEVNULL)
        header, claims, signature = encoded.split('.')
        self.assertEqual(json.loads(base64.urlsafe_b64decode(header + '==')), dict(alg='RS256', typ='JWT'))
        data = json.loads(base64.urlsafe_b64decode(claims + '=='))
        self.assertEqual(data['iss'], '11')
        self.assertAlmostEqual(data['iat'], time.time() - 60, delta=5)
        self.assertAlmostEqual(data['exp'], time.time() + 300, delta=5)
        with os.fdopen(os.memfd_create('public'), 'w+b') as key, os.fdopen(os.memfd_create('sig'), 'w+b') as sig:
            key.write(self.public)
            sig.write(base64.urlsafe_b64decode(signature + '=='))
            key.seek(0)
            sig.seek(0)
            subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-verify', f'/proc/self/fd/{key.fileno()}',
                            '-signature', f'/proc/self/fd/{sig.fileno()}'], pass_fds=(key.fileno(), sig.fileno()),
                           input=(header + '.' + claims).encode(), check=True, stdout=subprocess.PIPE)

    def test_recheck_each_operation_and_revoke_immediately(self):
        self.client.getresponse.side_effect = _exchange(41) + _exchange(42) + _exchange(41, True)
        self.installation.verify()
        with self.installation.token(41, write=True) as token:
            self.assertEqual(token, 'test-credential-41')
            self.assertEqual(self.client.request.call_count, 11)
        self.assertEqual(self.client.close.call_count, 12)
        self.assertTrue(all(call.args == ('api.github.com',) for call in self.connection.call_args_list))
        for index, (repo_id, permissions) in enumerate([(41, READ), (42, READ), (41, WRITE)]):
            calls = self.client.request.call_args_list[4 * index:4 * (index + 1)]
            self.assertEqual([call.args for call in calls], [
                ('GET', '/app/installations'), ('POST', '/app/installations/19/access_tokens'),
                ('GET', '/installation/repositories'), ('DELETE', '/installation/token')])
            self.assertEqual(json.loads(calls[1].kwargs['body']),
                             dict(repository_ids=[repo_id], permissions=permissions))
            for call in calls[2:]:
                self.assertEqual(call.kwargs['headers']['Authorization'], f'Bearer test-credential-{repo_id}')

    def test_invalid_key_and_unapproved_inputs_never_contact_github(self):
        for owner, repos in [('Other', REPOS), (OWNER, dict(REPOS, extra=43)),
                             (OWNER, {}), (OWNER, {OWNER + '/one': 1}),
                             (OWNER, {OWNER + '/a': 41, OWNER + '/A': 42}),
                             (OWNER, {OWNER + '/..': 41, OWNER + '/b': 42}),
                             (OWNER, dict.fromkeys(REPOS, 41)), (OWNER, {'Other/a': 41, 'Other/b': 42})]:
            with self.assertRaises(app.InstallationError):
                app.Installation(self.registration, owner, repos)
        for repo, write in [(43, False), (41.0, False), (42, 'false'), (41, 1)]:
            with self.assertRaises(app.InstallationError), self.installation.token(repo, write=write):
                self.fail()
        broken = dict(self.registration, pem=self.registration['pem'].splitlines()[0] + '\ninvalid')
        with self.assertRaisesRegex(app.InstallationError, 'signing failed'):
            app.Installation(broken, OWNER, REPOS).verify()
        self.connection.assert_not_called()

    def test_acceptance_catalog_only_verifies_the_configured_pair(self):
        pair = {'AnotherOwner/web': 81, 'AnotherOwner/guides': 90}
        self.client.getresponse.side_effect = (_exchange(81, login='AnotherOwner', repos=pair)
                                               + _exchange(90, login='AnotherOwner', repos=pair))
        found = app.Installation.catalog(self.registration, 'AnotherOwner', pair)
        self.assertEqual(found, pair)
        self.assertIsNot(found, pair)
        posts = [json.loads(c.kwargs['body']) for c in self.client.request.call_args_list if c.args[0] == 'POST']
        self.assertEqual(posts, [dict(permissions=READ, repository_ids=[81]),
                                 dict(permissions=READ, repository_ids=[90])])
        self.assertEqual(self.client.request.call_count, 8)

    def test_reinstallation_requires_new_connection(self):
        response = _exchange(41) + _exchange(42)
        _modify(response[4], lambda rows: rows[0].update(id=96))
        self.client.getresponse.side_effect = response
        with self.assertRaisesRegex(app.InstallationError, 'installation changed'):
            self.installation.discover()
        self.assertEqual(self.installation.identity, [19, 12])
        self.assertEqual(self.client.request.call_count, 5)
        self.client.getresponse.side_effect = _exchange(41)
        with self.assertRaisesRegex(app.InstallationError, 'installation changed'):
            app.Installation(self.registration, OWNER, REPOS, identity=[19, 20]).verify()
        self.assertEqual(self.client.request.call_count, 6)

    def test_acceptance_catalog_cannot_fall_back_to_discovery(self):
        for allowed in ({}, False, [], {OWNER + '/code': 41}):
            with self.assertRaises(app.InstallationError):
                app.Installation.catalog(self.registration, OWNER, allowed)
        with self.assertRaises(app.InstallationError):
            app.Installation(self.registration, OWNER, REPOS, acceptance=0)
        self.connection.assert_not_called()
        self.client.getresponse.side_effect = _exchange() + _exchange(42, private=False)[:2] + [_reply(204)]
        with self.assertRaises(app.InstallationError):
            app.Installation.catalog(self.registration, OWNER, REPOS)
        self.assertEqual(self.client.request.call_args.args, ('DELETE', '/installation/token'))

    @patch.object(app, '_PAGE_SIZE', 2)
    def test_explicit_catalog_lists_only_installation_pages_with_metadata_read(self):
        for selection in ('all', 'selected'):
            self.client.reset_mock()
            self.client.getresponse.side_effect = _catalog(selection)
            self.assertEqual(app.Installation.catalog(self.registration, OWNER, None),
                             {**REPOS, OWNER + '/sdk': 43})
            calls = self.client.request.call_args_list
            self.assertEqual([c.args for c in calls], [
                ('GET', '/app/installations'), ('POST', '/app/installations/19/access_tokens'),
                ('GET', '/installation/repositories?per_page=2&page=1'),
                ('GET', '/installation/repositories?per_page=2&page=2'), ('DELETE', '/installation/token')])
            self.assertEqual(json.loads(calls[1].kwargs['body']), {'permissions': {'metadata': 'read'}})
            self.assertTrue(all(c.args == ('api.github.com',) for c in self.connection.call_args_list))

    @patch.object(app, '_PAGE_SIZE', 2)
    def test_catalog_refuses_drift_and_revokes_even_after_partial_read(self):
        for index, change in [(1, lambda data: data.update(permissions=READ)),
                              (1, lambda data: data.update(repository_selection='all')),
                              (2, lambda data: data['repositories'].pop()),
                              (3, lambda data: data.update(total_count=4)),
                              (3, lambda data: data['repositories'][0].update(id=41)),
                              (3, lambda data: data['repositories'][0].update(full_name=OWNER + '/DOCS')),
                              (3, lambda data: data['repositories'][0].update(full_name='Other/public')),
                              (3, lambda data: data['repositories'][0]['owner'].update(id=13))]:
            replies = _catalog()
            _modify(replies[index], change)
            self.client.getresponse.side_effect = replies[:index+1] + replies[-1:]
            with self.assertRaises(app.InstallationError):
                app.Installation.catalog(self.registration, OWNER, None)
            self.assertEqual(self.client.request.call_args.args, ('DELETE', '/installation/token'))

    def test_non_acceptance_operations_still_require_a_single_named_repository(self):
        one = app.Installation(self.registration, OWNER, {OWNER + '/code': 41}, acceptance=False)
        with self.assertRaises(app.InstallationError), one.token(42, write=True):
            self.fail()
        self.connection.assert_not_called()
        for selection in ('all', 'selected'):
            self.client.getresponse.side_effect = _exchange(41, True, selection=selection, private=False)
            with one.token(41, write=True) as token:
                self.assertEqual(token, 'test-credential-41')
            post = self.client.request.call_args_list[-3]
            self.assertEqual(json.loads(post.kwargs['body']), dict(repository_ids=[41], permissions=WRITE))
        responses = _exchange(selection='all')
        _modify(responses[1], lambda data: data.update(repository_selection='all'))
        self.client.getresponse.side_effect = responses[:2] + responses[-1:]
        with self.assertRaises(app.InstallationError), one.token(41, write=False):
            self.fail()
        self.assertEqual(self.client.request.call_args.args, ('DELETE', '/installation/token'))

    def test_foreign_suspended_broad_and_unconfirmed_installations(self):
        for change in (lambda rows: rows.append(rows[0]), lambda rows: rows[0].update(app_id=12),
                       lambda rows: rows[0]['account'].update(login='Other'),
                       lambda rows: rows[0].update(repository_selection='all'),
                       lambda rows: rows[0].update(suspended_at='now'),
                       lambda rows: rows[0]['permissions'].update(administration='write')):
            response = _exchange()[0]
            _modify(response, change)
            self.client.getresponse.side_effect = [response]
            with self.assertRaises(app.InstallationError):
                self.installation.verify()
            self.assertEqual(self.client.request.call_args.args[0], 'GET')

    def test_revoke_even_if_token_or_live_repository_is_wrong(self):
        for index, change in [(1, lambda row: row.update(permissions=WRITE)),
                              (1, lambda row: row.update(repository_selection='all')),
                              (1, lambda row: row.update(expires_at='2020-01-01T10:00:00Z')),
                              (1, lambda row: row['repositories'][0].update(id=42)),
                              (2, lambda row: row.update(total_count=2)),
                              (2, lambda row: row['repositories'][0].update(id=43)),
                              (2, lambda row: row['repositories'][0].update(full_name='Other/code')),
                              (2, lambda row: row['repositories'][0].update(private=False)),
                              (2, lambda row: row['repositories'][0].update(visibility='public')),
                              (2, lambda row: row['repositories'][0]['owner'].update(id=1))]:
            responses = _exchange()
            _modify(responses[index], change)
            self.client.getresponse.side_effect = responses[:index+1] + responses[-1:]
            with self.assertRaises(app.InstallationError), self.installation.token(41, write=False):
                self.fail()
            self.assertEqual(self.client.request.call_args.args, ('DELETE', '/installation/token'))

    def test_revoke_on_operation_error_and_report_unconfirmed_revoke(self):
        self.client.getresponse.side_effect = _exchange()
        with self.assertRaisesRegex(ValueError, 'cancelled'), self.installation.token(41, write=False):
            raise ValueError('cancelled')
        self.assertEqual(self.client.request.call_args.args, ('DELETE', '/installation/token'))
        for failure in (_reply(500, {'message': 'sensitive'}), TimeoutError('sensitive')):
            self.client.getresponse.side_effect = _exchange()[:-1] + [failure]
            with self.assertRaisesRegex(app.InstallationError, 'DELETE') as result:
                with self.installation.token(41, write=False):
                    pass
            self.assertNotIn('sensitive', str(result.exception))

    def test_no_redirect_pagination_duplicate_or_oversized_response(self):
        for variant in ('redirect', 'pagination', 'duplicate', 'oversized'):
            row = _exchange()[0]
            if variant == 'redirect':
                row.status = 302
            elif variant == 'pagination':
                row.getheader.return_value = '<https://api.github.com/>; rel="next"'
            elif variant == 'duplicate':
                row.read.return_value = b'[{"id":1,"id":2}]'
            else:
                row.read.return_value += b' ' * app._MAX_RESPONSE
            self.client.getresponse.side_effect = [row]
            with self.assertRaises(app.InstallationError):
                self.installation.verify()


if __name__ == '__main__':
    unittest.main()
