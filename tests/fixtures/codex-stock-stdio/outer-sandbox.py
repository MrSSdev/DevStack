"""Stock externalSandbox with the checkout namespace restrictions kept active.

Only the ephemeral hosted fixture uses this process owner. The installed
Paperclip reservation, result delivery, Stop, and revoke are outside this check.
"""
import ctypes
import http.server
import json
import os
from pathlib import Path
import pwd
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from accept import FakeModel, codex, cmdline, next_message, out, read_messages, request, send

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'daemon'))
from project_executor import socket_filter


APP = 'pc01-codex-fixture-app'
WORKER = 'pc01-codex-fixture-work'
WORKSPACE = Path('/workspace')
ENVIRONMENT = [{'environmentId': 'fixture', 'cwd': str(WORKSPACE)}]


def child_identity(account):
    entry = pwd.getpwnam(account)
    assert entry.pw_uid > 0 and entry.pw_gid > 0
    return {'user': entry.pw_uid, 'group': entry.pw_gid, 'extra_groups': []}


def proc_uid(pid):
    status = Path(f'/proc/{pid}/status').read_text()
    return int(next(line for line in status.splitlines() if line.startswith('Uid:')).split()[1])


class OuterFakeModel(FakeModel):
    def observe_worker(self):
        current = self.server.executor_pid
        descendants = [current]
        for pid in descendants:
            children = Path(f'/proc/{pid}/task/{pid}/children')
            descendants.extend(int(child) for child in children.read_text().split())
            if cmdline(pid)[1:4] == [b'exec-server', b'--listen', b'stdio']:
                assert proc_uid(pid) == self.server.worker_uid
                assert proc_uid(self.server.app_pid) == self.server.app_uid
                sandbox_root = Path(f'/proc/{pid}/root')
                assert (sandbox_root / 'workspace').stat().st_ino == self.server.checkout_inode
                try:
                    (sandbox_root / self.server.private_home.lstrip('/')).stat()
                except FileNotFoundError:
                    pass
                else:
                    raise RuntimeError('App Server home is visible inside the checkout namespace')
                self.server.evidence['separate_identities'] = True
                self.server.evidence['private_home_unmounted'] = True
                return pid
        raise RuntimeError('Stock Exec Server process was not observed')


def outer_command(bundle, project, filter_fd):
    # Preserve user, PID, network, IPC and UTS isolation, disabled nested user
    # namespaces, no capabilities, an empty env, and only one writable checkout.
    args = ['/usr/bin/bwrap', '--unshare-user', '--unshare-pid', '--unshare-net',
            '--unshare-ipc', '--unshare-uts', '--disable-userns', '--cap-drop', 'ALL',
            '--die-with-parent', '--new-session', '--clearenv']
    for tree in ('/usr/bin', '/usr/lib', '/usr/lib64'):
        if Path(tree).exists():
            args.extend(('--ro-bind', tree, tree))
    return [*args, '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
            '--symlink', 'usr/lib64', '/lib64', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/tmp', '--dir', '/tmp/home', '--ro-bind', str(bundle), '/opt/codex',
            '--bind', str(project), str(WORKSPACE), '--remount-ro', '/', '--chdir', str(WORKSPACE),
            '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp/home',
            '--setenv', 'CODEX_HOME', '/tmp/home', '--setenv', 'LANG', 'C.UTF-8',
            '--seccomp', str(filter_fd),
            '--', '/opt/codex/bin/codex', 'exec-server', '--listen', 'stdio']


def run_turn(process):
    messages = queue.Queue()
    threading.Thread(target=read_messages, args=(process.stdout, messages), daemon=True).start()
    deadline = time.monotonic() + 65
    request(process, messages, 1, 'initialize',
            {'clientInfo': {'name': 'pc01-external-sandbox-fixture', 'version': '1'},
             'capabilities': {'experimentalApi': True}}, deadline)
    send(process, {'method': 'initialized'})
    thread_id = request(process, messages, 2, 'thread/start',
                        {'model': 'gpt-5.4', 'approvalPolicy': 'never', 'sandbox': 'read-only',
                         'environments': ENVIRONMENT}, deadline)['thread']['id']
    # This released policy delegates enforcement to the already-running outer
    # sandbox. It does not ask Codex to start a second Linux user namespace.
    request(process, messages, 3, 'turn/start',
            {'threadId': thread_id, 'environments': ENVIRONMENT, 'approvalPolicy': 'never',
             'sandboxPolicy': {'type': 'externalSandbox', 'networkAccess': 'restricted'},
             'input': [{'type': 'text', 'text': 'Read fixture.txt, edit it, then run smoke.sh.',
                        'text_elements': []}]}, deadline)
    while True:
        event = next_message(messages, deadline)
        if 'id' in event and 'method' in event:
            raise RuntimeError(f'Unexpected trusted-side request: {event["method"]}')
        if event.get('method') == 'turn/completed':
            return event['params']['turn']['status']


def require_no_new_privileges():
    # PR_SET_NO_NEW_PRIVS, inherited by both account processes. Do this after
    # CI has staged the fixed executable and unprivileged fixture identities.
    assert ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) == 0


def fixture(evidence):
    app = child_identity(APP)
    worker = child_identity(WORKER)
    assert app['user'] != worker['user'] and app['group'] != worker['group']
    with tempfile.TemporaryDirectory(prefix='pc01-external-', dir='/var/tmp') as directory:
        base = Path(directory)
        base.chmod(0o711)
        bundle = base / 'codex'
        shutil.copytree(codex.parent.parent, bundle)
        assert subprocess.check_output([codex, '--version'], text=True,
                                       env={'PATH': '/usr/bin:/bin', 'HOME': directory}).strip() == 'codex-cli 0.170.0'
        app_home, project = base / 'app-home', base / 'project'
        for path, identity in ((app_home, app), (project, worker)):
            path.mkdir(mode=0o700)
            os.chown(path, identity['user'], identity['group'])
        relay = base / 'relay.py'
        shutil.copyfile(Path(__file__).with_name('relay.py'), relay)
        for name, content in {
            'fixture.txt': 'before\n',
            'smoke.sh': 'set -eu\ntest "$(cat fixture.txt)" = after\nprintf "%s\\n" stock-stdio-test-ok > proof.txt\ncat proof.txt\n',
        }.items():
            path = project / name
            path.write_text(content)
            os.chown(path, worker['user'], worker['group'])
        with open(out / 'worker.stderr', 'w') as worker_log, open(out / 'app.stderr', 'w') as app_log, \
                http.server.ThreadingHTTPServer(('127.0.0.1', 0), OuterFakeModel) as model:
            model.app_uid, model.worker_uid = app['user'], worker['user']
            model.evidence, model.worker, model.project, model.requests = evidence, None, WORKSPACE, 0
            model.private_home = str(app_home)
            model.checkout_inode = project.stat().st_ino
            require_no_new_privileges()
            with os.fdopen(socket_filter(), 'rb') as filter_file, \
                    subprocess.Popen(outer_command(bundle, project, filter_file.fileno()),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=worker_log,
                                     pass_fds=(filter_file.fileno(),), cwd=base,
                                     env={'PATH': '/usr/bin:/bin'}, **worker) as executor:
                assert executor.stdin is not None and executor.stdout is not None
                model.executor_pid = executor.pid
                environments = ('default = "fixture"\ninclude_local = false\n[[environments]]\nid = "fixture"\n'
                                f'program = "/usr/bin/python3"\nargs = ["-I", "-S", "{relay}", '
                                f'"{executor.stdout.fileno()}", "{executor.stdin.fileno()}"]\n')
                (app_home / 'environments.toml').write_text(environments)
                (app_home / 'config.toml').write_text(
                    'model_provider = "offline-fixture"\nmodel = "gpt-5.4"\nweb_search = "disabled"\n'
                    '[model_providers.offline-fixture]\nname = "Offline fixture"\n'
                    f'base_url = "http://127.0.0.1:{model.server_port}/v1"\nwire_api = "responses"\n'
                    'requires_openai_auth = false\n[analytics]\nenabled = false\n'
                    '[features]\nhooks = false\napps = false\nplugins = false\nshell_snapshot = false\n')
                model_thread = threading.Thread(target=model.serve_forever, daemon=True)
                model_thread.start()
                try:
                    argv = [str(bundle / 'bin' / 'codex'), 'app-server', '--listen', 'stdio://']
                    env = {'HOME': str(app_home), 'CODEX_HOME': str(app_home), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
                    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=app_log,
                                          text=True, cwd=app_home, env=env, **app,
                                          pass_fds=(executor.stdout.fileno(), executor.stdin.fileno())) as app_process:
                        model.app_pid = app_process.pid
                        executor.stdin.close()
                        executor.stdout.close()
                        try:
                            evidence['turn_status'] = run_turn(app_process)
                        finally:
                            app_process.stdin.close()
                            try:
                                evidence['app_exit'] = app_process.wait(timeout=8)
                            except subprocess.TimeoutExpired:
                                app_process.kill()
                    evidence['executor_exit'] = executor.wait(timeout=8)
                finally:
                    if executor.poll() is None:
                        executor.kill()
                    model.shutdown()
                    model_thread.join(timeout=3)
        evidence['checkout_verified'] = ((project / 'fixture.txt').read_text() == 'after\n'
                                        and (project / 'proof.txt').read_text() == 'stock-stdio-test-ok\n')


if __name__ == '__main__':
    evidence = {'scope': 'externalSandbox prerequisite only', 'witnessed_stages': [], 'tool_results': {}}
    try:
        fixture(evidence)
        assert evidence['witnessed_stages'] == ['read', 'edit', 'test']
        assert evidence['separate_identities'] and evidence['private_home_unmounted']
        assert evidence['checkout_verified'] and evidence['turn_status'] == 'completed'
        assert evidence['app_exit'] == evidence['executor_exit'] == 0
    except Exception as error:
        evidence['failure'] = f'{type(error).__name__}: {error}'
    (out / 'evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence, indent=2))
    sys.exit(int('failure' in evidence))
