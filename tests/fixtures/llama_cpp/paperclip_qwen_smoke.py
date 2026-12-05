"""Exercise stock Paperclip Process and one disposable Qwen fixture read."""
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from server import MODEL, QWEN_PATH, serve_fixture

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'daemon'))
from ai_project_tools import file_action
from llama_cpp_transport import LocalTransport
from paperclip_qwen import propose, QwenBinding

VERSION = '2026.1202.0'
COMMIT = '1ffe1fecb0d2dab06987d89069fe502842f75d9b'
MARKER = '{"name":"devstack/qwen-fixture"}\n'
RECEIPT = 'Qwen fixture | project_read verified | run '


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def api(origin, path, *, headers=None, method='GET', data=None):
    request = Request(origin + '/api/' + path, method=method, data=None if data is None else json.dumps(data).encode(),
                      headers={'Content-Type': 'application/json', 'Origin': origin, **(headers or {})})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
        return json.load(response), response.headers


def worker(port):
    # This CLI is a test fixture. Its binding represents only the disposable
    # project below. It neither opens nor impersonates a DevStack grant.
    origin = os.environ['PAPERCLIP_API_URL']
    if not origin.startswith('http://127.0.0.1:') or not origin[17:].isdigit():
        raise ValueError('Expected the fixture Paperclip URL')
    run = os.environ['PAPERCLIP_RUN_ID']
    agent = os.environ['PAPERCLIP_AGENT_ID']
    headers = {'Authorization': 'Bearer ' + os.environ['PAPERCLIP_API_KEY'], 'X-Paperclip-Run-Id': run}
    current, _ = api(origin, 'heartbeat-runs/' + run, headers=headers)
    if (current['status'], current['runtimeMode'], current['agentId']) != ('running', 'legacy', agent):
        raise ValueError('Expected an active stock Process run')
    issue_id = current['issueId']
    issue, _ = api(origin, 'issues/' + issue_id + '?view=core', headers=headers)
    if (issue['executionRunId'], issue['assigneeAgentId']) != (run, agent):
        raise ValueError('Expected the assigned fixture task')
    binding = QwenBinding(run, issue['projectId'], agent, 'fixture-session', 'fixture-generation', 'read-only', ())
    batch = propose(LocalTransport('127.0.0.1', port), binding=binding, model=MODEL,
                    prompt='Read the disposable manifest.', is_current=lambda candidate: candidate == binding)
    if batch != [('project_read', {'path': QWEN_PATH})] or file_action(*batch[0]) != MARKER:
        raise ValueError('Unexpected fixture operation')
    api(origin, 'issues/' + issue_id + '/comments', headers=headers, method='POST', data={'body': RECEIPT + run})


def poll(check, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.2)
    raise TimeoutError(check.__name__)


def smoke(install, fixture):
    installed = install / 'node_modules/@paperclipai/server'
    assert json.loads((installed / 'package.json').read_text())['version'] == VERSION
    assert json.loads((installed / 'dist/build-info.json').read_text())['commit'] == COMMIT
    with TemporaryDirectory(prefix='devstack-qwen-process-') as folder:
        state = Path(folder)
        checkout = state / 'fixture-checkout'
        ready = state / 'ready'
        checkout.mkdir()
        (checkout / QWEN_PATH).write_text(MARKER)
        git_env = {'PATH': os.environ['PATH'], 'HOME': folder, 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_CONFIG_GLOBAL': '/dev/null'}
        for command in (['init', '--quiet', '--initial-branch=main'], ['add', QWEN_PATH],
                        ['-c', 'user.name=Qwen fixture', '-c', 'user.email=fixture@example.invalid',
                         'commit', '--quiet', '-m', 'Disposable fixture']):
            subprocess.run(['git', *command], cwd=checkout, env=git_env, check=True)
        with closing(socket.socket()) as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        origin = f'http://127.0.0.1:{port}'
        env = {
            'PATH': os.environ['PATH'], 'HOME': folder, 'NODE_ENV': 'production',
            'PORT': str(port), 'PAPERCLIP_HOME': str(state / 'paperclip'),
            'PAPERCLIP_BIND': 'loopback', 'PAPERCLIP_DEPLOYMENT_MODE': 'authenticated',
            'PAPERCLIP_DEPLOYMENT_EXPOSURE': 'private', 'PAPERCLIP_AUTH_PUBLIC_BASE_URL': origin,
            'PAPERCLIP_AGENT_JWT_SECRET': secrets.token_hex(32), 'PAPERCLIP_MIGRATION_AUTO_APPLY': 'true',
            'PAPERCLIP_DB_BACKUP_ENABLED': 'false', 'PAPERCLIP_TELEMETRY_DISABLED': '1', 'SERVE_UI': 'false',
            'QWEN_FIXTURE_SERVER_READY': str(ready),
        }
        script = '''
import { writeFileSync } from "node:fs";
import { startServer } from "@paperclipai/server";
const instance = await startServer();
const address = instance.server.address();
if (address.address !== "127.0.0.1" || address.port !== Number(process.env.PORT)) {
  await instance.shutdown();
  throw new Error("Unexpected listener");
}
process.once("SIGTERM", async () => {
  await instance.shutdown();
  process.exit(0);
});
writeFileSync(process.env.QWEN_FIXTURE_SERVER_READY, "ready", { flag: "wx", mode: 0o600 });
'''
        with (state / 'server.log').open('w') as log:
            server = subprocess.Popen(['node', '--input-type=module', '--eval', script],
                                      cwd=install, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                def ready_check():
                    if server.poll() is not None:
                        raise RuntimeError('Paperclip exited before it became ready')
                    return ready.is_file()

                poll(ready_check, 120)
                exercise(origin, checkout, fixture)
            finally:
                server.terminate()
                try:
                    server.wait(15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def exercise(origin, checkout, fixture):
    health_info, _ = api(origin, 'health')
    observed = tuple(health_info.get(key) for key in
                     ('status', 'commit', 'deploymentMode', 'deploymentExposure'))
    assert observed == ('ok', COMMIT, 'authenticated', 'private'), observed
    _, signup = api(origin, 'auth/sign-up/email', method='POST', data={
        'name': 'Qwen disposable task reader', 'email': f'{secrets.token_hex(8)}@example.invalid',
        'password': secrets.token_urlsafe(32),
    })
    cookie = '; '.join(value.split(';', 1)[0] for value in signup.get_all('Set-Cookie'))
    headers = {'Cookie': cookie}

    def board(path, data=None, method='POST'):
        return api(origin, path, headers=headers, method='GET' if data is None else method, data=data)[0]

    assert board('bootstrap/claim', {})['claimed']
    company = board('companies', {'name': 'Qwen Process fixture'})
    company_path = 'companies/' + company['id']
    project = board(company_path + '/projects', {'name': 'Disposable project', 'workspace': {
        'sourceType': 'local_path', 'cwd': str(checkout), 'isPrimary': True,
    }})
    agent = board(company_path + '/agents', {
        'name': 'Qwen fixture worker', 'role': 'ceo', 'adapterType': 'process', 'runner': 'legacy',
        'runtimeConfig': {'heartbeat': {'enabled': False}},
        'adapterConfig': {'command': sys.executable, 'args': [str(Path(__file__).resolve()), '--worker',
                          str(fixture.server_address[1])], 'cwd': str(checkout), 'timeoutSec': 25},
    })
    issue = board(company_path + '/issues', {'title': 'Read disposable manifest', 'status': 'backlog',
                  'projectId': project['id']})
    issue_path = 'issues/' + issue['id']
    board(issue_path, {'assigneeAgentId': agent['id']}, method='PATCH')
    run_id = board('agents/' + agent['id'] + '/wakeup', {'payload': {'issueId': issue['id']}})['id']

    def finished_run():
        run = board('heartbeat-runs/' + run_id)
        return run if run['status'] not in ('queued', 'running') else None

    run = poll(finished_run, 45)
    assert (run['status'], run['issueId'], run['agentId']) == ('succeeded', issue['id'], agent['id']), (
        run['status'], run.get('errorCode'), run.get('errorMessage'))
    visible = [row for row in board(issue_path + '/comments') if row['body'] == RECEIPT + run_id]
    assert len(visible) == 1 and visible[0]['authorAgentId'] == agent['id'] and visible[0]['createdByRunId'] == run_id
    try:
        api(origin, issue_path + '/comments')
    except HTTPError as error:
        assert error.code in (401, 403, 404)
    else:
        raise AssertionError('Synthetic task receipt was readable without authentication')
    assert fixture.chat_observation() == (1, ('project_read',))
    assert (checkout / QWEN_PATH).read_text() == MARKER
    print(json.dumps({'paperclip': VERSION, 'paperclip_commit': COMMIT, 'adapter': 'process',
                      'operation': 'project_read', 'run': run_id, 'comment': visible[0]['id'],
                      'authority': 'test-only fixture, no DevStack grant or sandbox'}))


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--worker':
        worker(int(sys.argv[2]))
    else:
        with serve_fixture(scenario='qwen-read') as fixture:
            smoke(Path(sys.argv[1]).resolve(), fixture)
