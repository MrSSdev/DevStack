"""Root-side fixture for a GitHub-hosted installed worker test. No listener."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


AGENT = 'native-codex-ci'
SLUG = 'executor-accept-native-codex'
PIN = '5ae95f1dc1f7bcb905fa897dbf6872fc8dbfd709'
DAEMON = Path('/opt/devstack/daemon')
CALL_ID = re.compile(r'[A-Za-z0-9._:-]{1,160}')
TOOLS = {'read': 'read-drained', 'write': 'written-drained', 'test': 'tested-drained', 'hold': 'cancelled-drained'}
# This source runs inside the installed Programmer worker. Only one fixed
# generated test from the checkout and one fixed marker are allowed.
FIXTURE = {
    'read': "assert file_action('project_read', {'path': 'fixture.txt'}) == 'before\\n'",
    'write': "assert file_action('project_write', {'path': 'fixture.txt', 'content': 'before\\nafter\\n'}) == 'saved'",
    'test': "assert execute_one('project_test', {'filter': 'Pc100NativeSmokeTest'}) == 'passed'",
    'hold': "import signal\nprint('fixture-held', flush=True)\nsignal.pause()",
}
CHECK_NAMESPACE = """
assert os.getuid() != 0 and Path.cwd() == Path('/workspace')
assert not os.path.lexists('/opt/devstack') and not os.path.lexists('/run/devstack/control.sock')
assert not any(key.startswith(('PAPERCLIP_', 'OPENAI_', 'CODEX_')) for key in os.environ)
assert set(os.listdir('/sys/class/net')) <= {'lo'} if Path('/sys/class/net').exists() else True
"""


def send(peer, **frame):
    peer.sendall(json.dumps(frame, separators=(',', ':')).encode('ascii') + b'\n')


def read_frame(stream):
    raw = stream.readline(4097)
    if not raw:
        raise EOFError('Fixture control peer closed')
    if len(raw) > 4096 or not raw.endswith(b'\n'):
        raise ValueError('Invalid fixture frame')
    return json.loads(raw)


def call_key(binding, turn, call):
    if not all(isinstance(value, str) and CALL_ID.fullmatch(value) for value in (turn, call)):
        raise ValueError('Invalid native turn or call')
    raw = json.dumps([binding['runId'], turn, call], separators=(',', ':')).encode('ascii')
    return sha256(raw).hexdigest()


class Cancelled(Exception):
    pass


def require_control(stream, key, phase):
    frame = read_frame(stream)
    if frame == {'phase': 'cancel', 'key': key}:
        raise Cancelled
    if frame != {'phase': phase, 'key': key}:
        raise ValueError('Unmatched live call control')


def receive_worker(peer, stream, channel, key, length, deadline):
    data = bytearray()
    while len(data) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Installed call deadline elapsed')
        ready = select.select([peer, channel], [], [], remaining)[0]
        if peer in ready:
            require_control(stream, key, 'cancel')
        if channel in ready:
            chunk = channel.recv(length - len(data))
            if not chunk:
                raise EOFError('Installed worker disconnected')
            data.extend(chunk)
    return bytes(data)


def prepare_worker(sessions, request, listener):
    with sessions.update_read_lock(), sessions.registry_lock():
        journal = sessions.Journal()
        session = sessions.authorized_agent_session(journal, project_id=request['project_id'], agent_id=AGENT)
        if (session is None or session.request() != request or Path(session.entry['binding']['path']).name != SLUG
                or session.entry['binding'].get('services') not in (None, [])
                or request['profile'] == 'developer' and session.entry['binding'].get('services') != []):
            raise ValueError('Installed grant changed')
        if sessions.writer_conflict(journal, session, session.entry['binding'], paperclip=True):
            raise ValueError('Checkout already has a worker')
        result = sessions.dispatch(journal, request['session_id'], request['project_id'], request['generation'],
                                   AGENT, request['profile'], listener=listener, read_tools=request['profile'] == 'read-only')
        if result['state'] != 'starting':
            raise ValueError('Installed worker did not start')
        return session, sessions.private_file(session.output, 65536)


def exact_session(sessions, journal, request, fd):
    session = sessions.lookup(journal, request['session_id'])
    if (session.request() != request or not os.path.samestat(session.output.stat(), os.fstat(fd))
            or session.entry['state'] not in {'starting', 'running'}):
        raise ValueError('Installed invocation changed')
    return session


def prove_drained(current, path):
    drained_by = time.monotonic() + 4
    while path.exists() and time.monotonic() < drained_by:
        time.sleep(.05)
    if path.exists() or current.output.exists() or current.observe()[0] != 'absent':
        raise ValueError('Installed worker resources remain')


def run_installed(sessions, request, peer, stream, key, action, source, scenario):
    deadline = time.monotonic() + 20
    cancelled = False
    completed = False
    revoked = False
    cgroup = None
    readonly = request['profile'] == 'read-only'
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        initial, output_fd = prepare_worker(sessions, request, listener)
        try:
            ready = select.select([peer, listener], [], [], max(0, deadline - time.monotonic()))[0]
            if peer in ready:
                require_control(stream, key, 'cancel')
            if listener not in ready:
                raise TimeoutError('Installed worker did not attach')
            with listener.accept()[0] as worker:
                _, uid, gid = struct.unpack('3i', worker.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if [uid, gid] != initial.entry['identity']:
                    raise ValueError('Installed worker peer was not the reserved UID')
                # Give the trusted Paperclip callback a last opportunity to
                # revalidate the live PRP and issue ownership before delivery.
                send(peer, key=key, state='attached')
                if not select.select([peer], [], [], max(0, deadline - time.monotonic()))[0]:
                    raise TimeoutError('Native release did not arrive')
                require_control(stream, key, 'release')
                with sessions.registry_lock():
                    current = exact_session(sessions, sessions.Journal(), request, output_fd)
                    unit_state, invocation = current.observe()
                    if (unit_state != 'active' or not invocation or invocation != current.entry['invocation']
                            or not sessions.permitted(current) or time.monotonic() >= deadline):
                        raise ValueError('Installed grant or invocation changed before delivery')
                    cgroup = Path('/sys/fs/cgroup' + current.cgroup)
                    if not (cgroup / 'cgroup.procs').read_text().strip():
                        raise ValueError('Installed unit lacks a populated cgroup')

                if scenario == '--installed-revoke' and action == 'write':
                    print(f'Pending write attached to populated {cgroup.name} before revoke', flush=True)
                    subprocess.run(['/usr/bin/python3', '-I', '-S', str(DAEMON / 'project_executor_sessions.py'),
                                    'grant', 'none', request['project_id'], AGENT], check=True,
                                   stdout=subprocess.DEVNULL, timeout=15)
                    with sessions.registry_lock():
                        journal = sessions.Journal()
                        if sessions.authorized_agent_session(journal, project_id=request['project_id'], agent_id=AGENT) is not None:
                            raise ValueError('Revocation left an authorized grant')
                        current = sessions.lookup(journal, request['session_id'])
                        if (current.request() != request or current.entry['state'] not in ('finished', 'failed')
                                or current.entry['reason'] != 'revoked'):
                            raise ValueError('Revocation did not settle the exact original session')
                        prove_drained(current, cgroup)
                    revoked = True
                    return 'revoked-drained', cgroup.name

                if readonly:
                    name, params = {'read': ('project_read', {'path': 'fixture.txt'}),
                                    'write': ('project_write', {'path': 'fixture.txt', 'content': 'after'})}[action]
                    payload = json.dumps([[name, params]]).encode()
                else:
                    program = source + CHECK_NAMESPACE + FIXTURE[action] + '\n'
                    payload = json.dumps({'argv': ['/usr/bin/python3', '-I', '-S', '-c', program], 'tty': None}).encode()
                with sessions.registry_lock():
                    current = exact_session(sessions, sessions.Journal(), request, output_fd)
                    if not sessions.permitted(current) or time.monotonic() >= deadline:
                        raise ValueError('Installed grant changed at delivery')
                    worker.settimeout(1)
                    worker.sendall(struct.pack('!I', len(payload)) + payload)
                    worker.shutdown(socket.SHUT_WR)

                output = bytearray()
                while size := struct.unpack('!I', receive_worker(peer, stream, worker, key, 4, deadline))[0]:
                    if size > 4096 or len(output) + size > 4096:
                        raise ValueError('Installed fixture output exceeds the limit')
                    output.extend(receive_worker(peer, stream, worker, key, size, deadline))
                    if action == 'hold' and output == b'fixture-held\n':
                        send(peer, key=key, state='running', cgroup=cgroup.name)
                status, = struct.unpack('!i', receive_worker(peer, stream, worker, key, 4, deadline))
                if readonly and action == 'read':
                    if status or json.loads(output) != [{'tool': 'project_read', 'result': 'before\n'}]:
                        raise ValueError('Read-only worker did not return the marker')
                elif readonly and action == 'write':
                    if status != 1 or output:
                        raise ValueError('Read-only worker did not deny the edit')
                elif status or action == 'hold' or output:
                    raise ValueError('Installed fixture did not establish its proof')
                completed = True
        except Cancelled:
            cancelled = True
        finally:
            try:
                if not revoked:
                    with sessions.registry_lock():
                        collect_worker(sessions, request, output_fd, completed)
            finally:
                os.close(output_fd)
    if not (completed or cancelled and action == 'hold' and cgroup is not None):
        raise ValueError('Installed call did not reach a verified outcome')
    return ('edit-denied-drained' if readonly and action == 'write' else TOOLS[action]), cgroup.name


def collect_worker(sessions, request, output_fd, completed):
    journal = sessions.Journal()
    current = sessions.lookup(journal, request['session_id'])
    if current.request() != request:
        raise ValueError('A different grant replaced the installed session')
    # Closing the channel fences its worker. Collection stays scoped to the
    # same output inode under the registry lock.
    expected = ('authorized',) if completed else ('finished', 'failed')
    try:
        current.output.lstat()
    except FileNotFoundError:
        ending = current.entry
    else:
        exact_session(sessions, journal, request, output_fd)
        ending = sessions.complete_channel(journal, current, output_fd, completed)
    if ending['state'] not in expected:
        raise ValueError('Installed settlement is unconfirmed')
    prove_drained(current, Path('/sys/fs/cgroup' + current.cgroup))


def serve(sessions, request, peer, binding, ledger, scenario):
    source = (DAEMON / 'ai_project_tools.py').read_text()
    with peer.makefile('rb') as stream:
        send(peer, binding=binding)
        while True:
            try:
                frame = read_frame(stream)
            except EOFError:
                return
            if (not isinstance(frame, dict) or set(frame) != {'phase', 'binding', 'turn', 'call', 'action'}
                    or frame['phase'] != 'begin' or frame['binding'] != binding
                    or not isinstance(frame['action'], str) or frame['action'] not in TOOLS):
                raise ValueError('Unauthorized native fixture call')
            key = call_key(binding, frame['turn'], frame['call'])
            action = frame['action']
            marker = ledger / key
            try:
                fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                result = subprocess.run(['/usr/bin/python3', '-I', '-S', __file__, '--recover-receipt',
                                         str(ledger), key, action], check=True, capture_output=True, timeout=5)
                recovered = json.loads(result.stdout)
                if recovered['recoveryPid'] == os.getpid():
                    raise ValueError('Recovery did not use a new process')
                print(f"Fresh broker process {recovered['recoveryPid']} recovered {recovered['state']} receipt {key[:12]}", flush=True)
                send(peer, key=key, brokerPid=os.getpid(), **recovered)
                continue
            os.close(fd)
            sessions.sync_directory(ledger)
            outcome, cgroup = run_installed(sessions, request, peer, stream, key, action, source, scenario)
            terminal = {'action': action, 'terminal': outcome, 'cgroup': cgroup}
            sessions.replace_private(marker, sessions.encoded(terminal))
            send(peer, key=key, state=outcome, cgroup=cgroup)


def main():
    os_release = platform.freedesktop_os_release()
    if (os.getuid() != 0 or not sys.flags.isolated or not sys.flags.no_site
            or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or Path('/proc/1/comm').read_text().strip() != 'systemd'
            or (os_release['ID'], os_release['VERSION_ID']) != ('ubuntu', '26.04')):
        raise SystemExit('Expected a disposable Ubuntu 26.04 hosted runner')
    if Path(__file__).stat().st_uid != 0 or Path(__file__).stat().st_mode & 0o022:
        raise SystemExit('Expected a protected fixture broker')
    if json.loads(Path('/opt/devstack/core-release.json').read_text())['revision'] != PIN:
        raise SystemExit('Unexpected installed DevStack version')
    if sys.argv[1:2] == ['--recover-receipt']:
        ledger, key, action = sys.argv[2:]
        private = Path(ledger)
        if (private.parent != Path('/tmp') or not private.name.startswith('pc100-installed-root-')
                or private.stat().st_uid != 0 or private.stat().st_mode & 0o077
                or not re.fullmatch(r'[a-f0-9]{64}', key) or action not in TOOLS):
            raise ValueError('Invalid protected fixture receipt')
        directory = os.open(private, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(fd, 'rb') as stream:
                data = stream.read(4097)
        finally:
            os.close(directory)
        if len(data) > 4096:
            raise ValueError('Oversized fixture receipt')
        terminal = json.loads(data) if data else None
        if terminal and terminal['action'] != action:
            raise ValueError('Native call reused for a different operation')
        print(json.dumps({'state': 'replayed' if terminal else 'outcome-unknown',
                          'terminal': terminal, 'recoveryPid': os.getpid()}))
        return
    sys.path.insert(0, str(DAEMON))
    import project_executor_sessions as sessions

    sessions.check_installation()
    project, sid, generation, uid, gid, path, isolate, node, *args = sys.argv[1:]
    scenario = args[-1]
    request = {'schema': 1, 'project_id': sessions.identifier(project), 'session_id': sessions.identifier(sid),
               'generation': sessions.identifier(generation), 'agent_id': AGENT,
               'profile': 'read-only' if scenario == '--installed-ro' else 'developer'}
    binding = {name: str(uuid4()) for name in ('companyId', 'agentId', 'issueId', 'projectId', 'runId')}
    binding['normalizedSessionId'] = 'pc100-session'

    with tempfile.TemporaryDirectory(prefix='pc100-installed-root-') as tmp:
        root = Path(tmp)
        probe = root / 'socket'
        with socket.socket(socket.AF_UNIX) as hidden:
            hidden.bind(str(probe))
        inventory = bytearray()
        for line in Path('/proc/net/unix').read_bytes().splitlines()[1:]:
            fields = line.split(None, 7)
            if len(fields) == 8 and fields[7].startswith(b'/'):
                inventory.extend(fields[7] + b'\0')
        parent, child = socket.socketpair()
        with parent, child, tempfile.TemporaryFile() as endpoints:
            endpoints.write(inventory)
            endpoints.seek(0)
            launch = ['/usr/bin/unshare', '--mount', '--propagation', 'private', '--net', '--pid', '--fork',
                      '--kill-child', '--mount-proc', '/usr/bin/bash', isolate, '--inside', uid, gid, path,
                      str(probe), node, *args, str(child.fileno())]
            fixture = subprocess.Popen(launch, stdin=endpoints, pass_fds=(child.fileno(),), start_new_session=True)
            child.close()
            parent.settimeout(90)
            try:
                serve(sessions, request, parent, binding, root, scenario)
                parent.close()
                if fixture.wait(timeout=15):
                    raise ValueError('Installed callback fixture failed')
                print(f'PASS installed native callback {args[-1]} against DevStack {PIN}', flush=True)
            finally:
                if fixture.poll() is None:
                    fixture.terminate()
                    fixture.wait(timeout=10)


if __name__ == '__main__':
    main()
