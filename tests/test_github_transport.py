"""Offline route checks and ordinary clients talking to a loopback fixture."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from github_transport import Route, classify


REPOS = {'Team/Site': 101, 'team/docs': 202}
SITE = '/repos/team/site'
GIT = 'github.com'
API = 'api.github.com'
UPLOAD = 'uploads.github.com'


class Routing(unittest.TestCase):
    def test_smart_http_including_discovery(self):
        for prefix, repo_id in (('/Team/Site.git', 101), ('/team/docs', 202)):
            for service, write in (('git-upload-pack', False), ('git-receive-pack', True)):
                expected = Route(repo_id, write)
                self.assertEqual(classify(GIT, 'GET', prefix + '/info/refs?service=' + service, b'', REPOS), expected)
                self.assertEqual(classify(GIT, 'POST', prefix + '/' + service, b'0000\x00\xff', REPOS), expected)

    def test_read_only_resources(self):
        for suffix in ('', '/issues?state=all&per_page=50', '/issues/1/comments', '/pulls/7/reviews',
                       '/pulls/7/reviews/1/comments', '/pulls/7/files', '/pulls/7/merge',
                       '/commits/main/check-runs', '/compare/main...release', '/contents/src/main.py?ref=dev',
                       '/actions/workflows/ci.yml/runs', '/actions/runs/42/jobs', '/actions/jobs/8/logs',
                       '/actions/runs/42/attempts/2/logs', '/check-runs/12/annotations',
                       '/releases/latest', '/releases/tags/v1.0', '/tags', '/git/ref/heads/feature/fix'):
            with self.subTest(suffix=suffix):
                self.assertEqual(classify(API, 'GET', SITE + suffix, b'', REPOS), Route(101, False))
        self.assertEqual(classify(API, 'HEAD', '/repos/Team/Docs', b'', REPOS), Route(202, False))

    def test_mutations_require_write_even_without_a_body(self):
        for method, suffix, fields in (
                ('POST', 'issues', {'title': 'Fix', 'body': 'Zażółć'}),
                ('PATCH', 'issues/3', {'state': 'closed'}),
                ('POST', 'issues/3/comments', {'body': 'Resolved'}),
                ('POST', 'pulls', {'head': 'docs/branch', 'base': 'main', 'title': 'Document'}),
                ('PATCH', 'pulls/7', {'body': 'Revised'}),
                ('POST', 'pulls/7/reviews', {'event': 'COMMENT', 'comments': [{'path': 'README', 'body': 'More'}]}),
                ('POST', 'pulls/7/comments/18/replies', {'body': 'Done'}),
                ('PUT', 'pulls/7/merge', {'sha': '1' * 40, 'merge_method': 'squash'}),
                ('POST', 'actions/runs/123/rerun', None),
                ('POST', 'actions/workflows/ci.yml/dispatches', {'ref': 'main'}),
                ('POST', 'git/tags', {'tag': 'v1', 'message': 'Release', 'object': '2' * 40, 'type': 'commit'}),
                ('POST', 'git/refs', {'ref': 'refs/tags/v1', 'sha': '3' * 40}),
                ('DELETE', 'git/refs/heads/feature/docs', None),
                ('POST', 'releases', {'tag_name': 'v1', 'generate_release_notes': True}),
                ('PATCH', 'releases/4', {'draft': False}),
                ('DELETE', 'releases/assets/4', None)):
            with self.subTest(method=method, resource=suffix):
                body = json.dumps(fields).encode() if fields is not None else b''
                self.assertEqual(classify(API, method, f'{SITE}/{suffix}', body, REPOS), Route(101, True))
        asset = '/repos/team/docs/releases/9/assets?name=doc.zip&label=Za%C5%BC%C3%B3%C5%82%C4%87'
        self.assertEqual(classify(UPLOAD, 'POST', asset, b'\x00\xff', REPOS), Route(202, True))

    def test_live_repository_map_required_for_all_operations(self):
        for repos in ({}, {'team/other': 101}, {'team/site': True}, {'team/site': 0},
                      {'team/site': '101'}, {'team/site': 2**53}, {'team/site': 101, 'TEAM/SITE': 102},
                      {'team/site': 101, 'team/other': 101}):
            for host, method, target in ((API, 'GET', SITE), (API, 'POST', SITE + '/issues'),
                                         (GIT, 'POST', '/team/site.git/git-receive-pack'),
                                         (UPLOAD, 'POST', SITE + '/releases/9/assets?name=x')):
                with self.subTest(host=host, repos=repos), self.assertRaises(ValueError):
                    classify(host, method, target, b'', repos)

    def test_change_between_discovery_and_transfer(self):
        repos = dict(REPOS)
        discovery = '/team/site.git/info/refs?service=git-receive-pack'
        transfer = '/team/site.git/git-receive-pack'
        self.assertEqual(classify(GIT, 'GET', discovery, b'', repos), Route(101, True))
        del repos['Team/Site']
        with self.assertRaises(ValueError):
            classify(GIT, 'POST', transfer, b'0000', repos)
        repos['Team/Site'] = 303
        self.assertEqual(classify(GIT, 'POST', transfer, b'0000', repos), Route(303, True))

    def test_no_other_hosts_routes_or_ambiguous_request_targets(self):
        for host, method, target in (
                ('github.com.example', 'GET', SITE), ('api.github.com:443', 'GET', SITE),
                (GIT, 'GET', '/team/site.git/HEAD'), (GIT, 'GET', '/team/site.git/info/refs'),
                (GIT, 'GET', '/team/site.git/info/refs?service=git-upload-pack&service=git-receive-pack'),
                (GIT, 'POST', '/team/site.git/git-upload-pack?service=git-receive-pack'),
                (GIT, 'POST', '/team/site.git.git/git-receive-pack'),
                (API, 'GET', 'https://api.github.com' + SITE), (API, 'GET', '//repos/team/site'),
                (API, 'GET', '/repos/team%2fother/site'), (API, 'GET', SITE + '/../other'),
                (API, 'GET', SITE + '/contents/a%2Fb'), (API, 'GET', SITE + '/contents/%2e%2e/README'),
                (API, 'GET', SITE + '/issues/../settings'), (API, 'GET', SITE + '/issues#fragment'),
                (API, 'GET', SITE + '/issues?page=1&page=2'), (API, 'GET', SITE + '/issues?state=open;repo=x'),
                (API, 'GET', SITE + '/issues?state=%00'), (API, 'GET', SITE + '/issues?%73tate=open'),
                (API, 'GET', SITE + '/issues?_method=DELETE'), (API, 'GET', SITE + '/issues\r\n'),
                (API, 'GET', SITE + '/issues?repo=team/other'), (API, 'GET', SITE + '/issues?state=%ZZ'),
                (API, 'GET', SITE + '/commits/main/unknown'), (API, 'GET', SITE + '/issues?access_token=x'),
                (API, 'GET', '/orgs/team/repos'), (API, 'GET', SITE + '/actions/secrets'),
                (API, 'GET', SITE + '/actions/permissions'), (API, 'GET', SITE + '/hooks'),
                (API, 'GET', SITE + '/branches/main/protection'), (API, 'POST', SITE + '/transfer'),
                (API, 'PATCH', SITE), (API, 'DELETE', SITE), (API, 'PUT', SITE + '/collaborators/user'),
                (API, 'POST', SITE + '/forks'), (API, 'PUT', SITE + '/pulls/7/update-branch'),
                (API, 'POST', SITE + '/issues?repo=other'), (API, 'POST', '/graphql'),
                (UPLOAD, 'POST', SITE + '/releases/1/assets?name=one&name=two'),
                (UPLOAD, 'GET', SITE + '/releases/1/assets?name=file'), (UPLOAD, 'POST', SITE + '/issues'),
                (API, 'POST', SITE + '/releases/9/assets?name=asset')):
            with self.subTest(host=host, method=method, target=target), self.assertRaises(ValueError):
                classify(host, method, target, b'', REPOS)

    def test_reject_ambiguous_bodies_and_other_repositories(self):
        for method, resource, body in (
                ('GET', 'issues', b'{}'), ('POST', 'pulls', b'{"head":"outside:other"}'),
                ('POST', 'pulls', b'{"head":"local","head_repo":"outside"}'),
                ('POST', 'pulls', b'{"head":"one","head":"two"}'),
                ('POST', 'pulls/1/reviews', b'{"comments":[{"body":"a","body":"b"}]}'),
                ('POST', 'issues', b'{"title":"Test","_method":"DELETE"}'),
                ('POST', 'issues', b'{"title":"Test","repository_id":202}'),
                ('POST', 'git/refs', b'{"ref":"refs/pull/42/head"}'),
                ('PATCH', 'pulls/1', b'{"base":"outside:other"}'),
                ('PATCH', 'issues/1', b'{"state":NaN}'), ('PATCH', 'issues/1', b'[]'),
                ('POST', 'issues', b'\xff'), ('POST', 'issues', b'{}{}')):
            with self.subTest(body=body), self.assertRaises(ValueError):
                classify(API, method, SITE + '/' + resource, body, REPOS)


class Fixture(BaseHTTPRequestHandler):
    """Only serve the two synthetic repositories in a temporary directory."""
    def log_message(self, *args):
        pass

    def request_route(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        api = self.path.startswith(('/repos/', '/graphql'))
        try:
            route = classify(API if api else GIT, self.command, self.path, body, REPOS)
        except ValueError:
            self.send_error(403)
            return
        self.server.observed.append((self.command, self.path, route))
        if route.write and not self.server.writable:
            self.send_error(403)
            return
        if api:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'id': route.repo_id, 'write': route.write}).encode())
            return
        path, _, query = self.path.partition('?')
        env = dict(self.server.environment, GIT_PROJECT_ROOT=self.server.directory, GIT_HTTP_EXPORT_ALL='1',
                   REMOTE_USER='fixture', REQUEST_METHOD=self.command, PATH_INFO=path, QUERY_STRING=query,
                   CONTENT_TYPE=self.headers.get('Content-Type', ''), CONTENT_LENGTH=str(len(body)),
                   HTTP_GIT_PROTOCOL=self.headers.get('Git-Protocol', ''))
        response = subprocess.run(['git', 'http-backend'], cwd=self.server.directory, env=env, input=body,
                                  check=True, stdout=subprocess.PIPE, timeout=10).stdout
        headers, _, payload = response.partition(b'\r\n\r\n')
        self.send_response(200)
        for field in headers.decode().splitlines():
            name, value = field.split(': ', 1)
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = request_route


class LocalClients(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.environment = {'HOME': directory, 'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1',
                            'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_GLOBAL': '/dev/null',
                            'GH_CONFIG_DIR': directory, 'GH_NO_UPDATE_NOTIFIER': '1', 'GH_PROMPT_DISABLED': '1'}
        self.server = self.enterContext(HTTPServer(('127.0.0.1', 0), Fixture))
        self.server.directory = directory
        self.server.environment = self.environment
        self.server.writable = False
        self.server.observed = []
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        worker = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def client(self, *argv, denied=False):
        env = self.environment
        if argv[0] == 'gh':
            env = dict(env, GH_TOKEN='fixture', GH_ENTERPRISE_TOKEN='fixture')
        result = subprocess.run(argv, cwd=self.server.directory, env=env, timeout=12, capture_output=True, text=True)
        if denied:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('403', result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    @unittest.skipUnless(shutil.which('git'), 'git CLI required')
    def test_real_git_push_clone_fetch_and_pull(self):
        origin = self.url + '/team/site.git'
        self.client('git', 'init', '--bare', '-b', 'main', 'team/site.git')
        self.client('git', 'init', '-b', 'main', 'source')
        commit = ['git', '-C', 'source', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.com',
                  'commit', '--allow-empty', '-m', 'Fixture']
        push = ['git', '-C', 'source', 'push', origin, 'main']
        self.client(*commit)
        self.client(*push, denied=True)
        self.server.writable = True
        self.client(*push)
        self.server.writable = False
        self.client('git', 'clone', origin, 'copy')
        self.client(*commit)
        self.client(*push, denied=True)
        self.assertEqual(self.client('git', '-C', 'copy', 'rev-parse', 'HEAD'),
                         self.client('git', '-C', 'team/site.git', 'rev-parse', 'HEAD'))
        self.server.writable = True
        self.client(*push)
        self.server.writable = False
        self.client('git', '-C', 'copy', 'fetch')
        self.client('git', '-C', 'copy', 'pull', '--ff-only')
        self.assertEqual(self.client('git', '-C', 'copy', 'rev-parse', 'HEAD'),
                         self.client('git', '-C', 'source', 'rev-parse', 'HEAD'))
        self.assertIn(('POST', '/team/site.git/git-upload-pack', Route(101, False)), self.server.observed)
        self.assertIn(('POST', '/team/site.git/git-receive-pack', Route(101, True)), self.server.observed)

    @unittest.skipUnless(shutil.which('gh'), 'gh CLI required')
    def test_filtered_native_shell_with_a_read_only_gh_profile(self):
        from project_workspace import GH_CONFIG
        config = Path(self.server.directory) / '.config'
        profile = config / 'gh'
        profile.mkdir(parents=True)
        env = dict(PATH='/usr/bin:/bin', HOME=self.server.directory, XDG_CONFIG_HOME=str(config),
                   GH_NO_UPDATE_NOTIFIER='1', GH_PROMPT_DISABLED='1', HTTPS_PROXY=self.url)
        def invoke():
            return subprocess.run(['gh', 'api', self.url + '/repos/team/docs/issues'],
                                  cwd=self.server.directory, env=env, capture_output=True, timeout=5)

        self.assertNotEqual(invoke().returncode, 0)
        self.assertFalse(self.server.observed)
        for name, content in GH_CONFIG.items():
            (profile / name).write_text(content)
            (profile / name).chmod(0o444)
        result = invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'id': 202, 'write': False})
        self.assertEqual(self.server.observed, [('GET', '/repos/team/docs/issues', Route(202, False))])

    @unittest.skipUnless(shutil.which('gh'), 'gh CLI required')
    def test_real_gh_api_reads_and_writes_on_loopback(self):
        url = self.url + '/repos/team/docs/issues'
        self.assertEqual(json.loads(self.client('gh', 'api', url)), {'id': 202, 'write': False})
        create = ['gh', 'api', url, '-f', 'title=Fixture']
        self.client(*create, denied=True)
        self.server.writable = True
        self.assertEqual(json.loads(self.client(*create)), {'id': 202, 'write': True})
        self.client('gh', 'api', self.url + '/repos/team/other/issues', '-f', 'title=Fixture', denied=True)
        self.assertEqual(len(self.server.observed), 3)

    @unittest.skipUnless(shutil.which('gh'), 'gh CLI required')
    def test_real_gh_api_collaboration_routes(self):
        self.server.writable = True
        sha = '1' * 40
        for method, suffix, options in (
                ('GET', 'issues?state=open', []),
                ('PATCH', 'issues/3', ['-f', 'state=closed']),
                ('POST', 'issues/3/comments', ['-f', 'body=Done']),
                ('POST', 'pulls', ['-f', 'title=Fixture', '-f', 'head=dev', '-f', 'base=main']),
                ('POST', 'pulls/7/reviews', ['-f', 'event=COMMENT', '-f', 'body=Fixture']),
                ('POST', 'pulls/7/comments/18/replies', ['-f', 'body=Done']),
                ('GET', 'actions/runs?per_page=1&exclude_pull_requests=true', []),
                ('GET', 'actions/runs/42/jobs', []),
                ('GET', 'actions/jobs/8/logs', []),
                ('PUT', 'pulls/7/merge', ['-f', 'sha=' + sha, '-f', 'merge_method=squash']),
                ('POST', 'git/refs', ['-f', 'ref=refs/tags/v1', '-f', 'sha=' + sha]),
                ('POST', 'releases', ['-f', 'tag_name=v1', '-f', 'body=Fixture']),
                ('GET', 'releases/tags/v1', [])):
            path = SITE + '/' + suffix
            with self.subTest(path=path):
                reply = self.client('gh', 'api', self.url + path, '-X', method, *options)
                self.assertEqual(json.loads(reply), {'id': 101, 'write': method != 'GET'})
                self.assertEqual(self.server.observed[-1], (method, path, Route(101, method != 'GET')))
        self.client('gh', 'api', self.url + '/graphql', '-f', 'query=query { viewer { login } }', denied=True)
