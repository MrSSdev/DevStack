"""Hosted synthetic adapter from the reviewed Core/SDK test to the installed worker."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from queue import Empty, Queue
import runpy
import socket
import sys
from threading import Event, Thread
import time


HERE = Path(__file__).resolve().parent
INSTALLED = Path('/opt/devstack')
PROOF = 'Codex read, edit, application test and stock output stream verified'


class CoreLeaseDenied(ValueError):
    pass


def send(kind, **fields):
    print(json.dumps({'kind': kind, **fields}), flush=True)


def assignment(pilot, row):
    return pilot.NativeTaskAssignment(*(row[key] for key in (
        'companyId', 'environmentId', 'leaseId', 'taskId', 'runId', 'issueId', 'agentId', 'projectId')))


def read_authority_reply(pilot, replies, deadline):
    try:
        reply = replies.get(timeout=max(0, deadline - time.monotonic()))
    except Empty:
        raise pilot.Refused('Core authority deadline elapsed') from None
    if not isinstance(reply, dict) or set(reply) != {'authority'} or time.monotonic() >= deadline:
        raise pilot.Refused('Current Core authority unavailable')
    authority = reply['authority']
    if authority is None:
        raise CoreLeaseDenied('Core denied the exact fixture lease')
    return assignment(pilot, authority['assignment']), authority['issue']


def prepare_grant(pilot, sessions, controller, task, project):
    from paperclip_project_cap import read

    policy_path = pilot.CONFIG
    if policy_path.exists():
        return
    policy = {'api_port': 3443, 'api_cert_sha256': '0' * 64, 'company_id': task.company_id,
              'agent_id': task.agent_id, 'projects': {task.project_id: project},
              'late_write_issue_ids': [], 'codex_issue_id': task.issue_id}
    try:
        sessions.replace_private(policy_path, sessions.encoded(policy))
        controller('grant', 'developer', project, os.urandom(16).hex(), pilot.AGENT, '--services', '')
        with sessions.registry_lock():
            revision = read(project)['revision']
        controller('set-paperclip-project-cap', project, revision, 'developer')
    except BaseException:
        try:
            controller('grant', 'none', project, pilot.AGENT)
        finally:
            policy_path.unlink(missing_ok=True)
        raise


def run(root):
    if (root != Path('/run/devstack-native-runner-ci') or os.geteuid() != 0
            or not sys.flags.isolated or not sys.flags.no_site):
        raise ValueError('Expected the hosted synthetic worker launcher')
    sys.path.insert(0, str(INSTALLED / 'daemon'))
    import paperclip_pc01 as pilot
    import project_executor_sessions as sessions

    context = pilot.json_object(pilot.protected_bytes(root / 'installed.json', 4096))
    release = json.loads((INSTALLED / 'core-release.json').read_bytes())
    assert release['revision'] == context['revision']
    assert context['scenario'] in ('completed', 'stopped', 'revoked')
    os.environ['PC01_CODEX_PRIVATE_STATE'] = '1'
    support = runpy.run_path(str(HERE / 'installed-smoke.py'))
    controller = support['SUPPORT']['session_command']
    checkout = Path(context['developer_home']) / 'projects' / support['A']
    local_project = sessions.identifier(context['project'])
    assert checkout.is_dir() and not checkout.is_symlink()

    control = os.fdopen(0, 'rb', buffering=0, closefd=False)
    initial = pilot.json_object(control.readline(65_536))
    task = assignment(pilot, initial['assignment'])
    prepare_grant(pilot, sessions, controller, task, local_project)
    with sessions.registry_lock():
        permit_path = sessions.permit_path(local_project, pilot.AGENT)
        permit = sessions.read_permit(permit_path)
        assert permit is not None
        sid = permit['request']['session_id']
        session = sessions.lookup(sessions.Journal(), sid)
        assert Path(session.entry['binding']['path']) == checkout

    ledger = pilot.ledger_path(task.run_id)
    assert not ledger.exists(), 'Expected an unclaimed fixture run before admission'
    permit_before = permit_path.read_bytes()
    cursor = support['worker_journal_cursor']()
    replies = Queue()
    finished = Event()
    group = '/system.slice/' + support['SUPPORT']['executor_unit'](sid)
    server, provider = socket.socketpair()

    def consume_control():
        try:
            while line := control.readline(65_536):
                if line == b'S\n':
                    return
                replies.put(json.loads(line))
        finally:
            replies.put(None)
            try:
                provider.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def read_current(*, deadline):
        send('read-current', remainingMs=max(1, int((deadline - time.monotonic()) * 1000)))
        return read_authority_reply(pilot, replies, deadline)

    def observe_worker():
        while not finished.is_set():
            marker = sessions.paperclip_run(session)
            if marker and support['live_codex_pair'](sid, project_root=checkout):
                with sessions.registry_lock():
                    current = sessions.lookup(sessions.Journal(), sid)
                    state, invocation = current.observe()
                    assert marker == sessions.paperclip_run(current)
                    assert (marker['run_id'], marker['mode']) == (task.run_id, pilot.CODEX_MODE)
                    assert state == 'active' and invocation and current.entry['invocation'] == invocation
                    assert 'populated 1' in (Path('/sys/fs/cgroup' + group) / 'cgroup.events').read_text().splitlines()
                send('worker-released')
                if context['scenario'] == 'revoked':
                    controller('grant', 'none', local_project, pilot.AGENT)
                return True
            finished.wait(0.05)
        return False

    with server, provider, ThreadPoolExecutor(max_workers=1) as observers:
        Thread(target=consume_control, daemon=True).start()
        observation = observers.submit(observe_worker)
        try:
            result = pilot.run_native_task_fixture(server, task, read_current)
        except CoreLeaseDenied:
            finished.set()
            assert not observation.result()
            assert not support['worker_starts_since'](cursor)
            assert not ledger.exists()
            assert not session.output.exists() and permit_path.read_bytes() == permit_before
            send('denied', reason='core-lease-denied', enqueues=0, claimed=False, permitPreserved=True)
            return
        finally:
            finished.set()
        assert observation.result()
        expected = 'passed' if context['scenario'] == 'completed' else context['scenario']
        receipt = pilot.read_settlement(task.run_id, sid)
        assert result['outcome'] == expected and receipt['outcome'] == expected and receipt['settlement'] == 'confirmed'
        assert (receipt.get('operation') == PROOF) == (expected == 'passed')
        assert set(support['worker_starts_since'](cursor)) == {support['SUPPORT']['executor_unit'](sid)}
        support['verify_drain'](sid, group)
        preserved = expected != 'revoked'
        assert permit_path.exists() == preserved
        if preserved:
            with sessions.registry_lock():
                current = sessions.lookup(sessions.Journal(), sid)
                assert current.request() == session.request() and current.entry['state'] == 'authorized'
                assert sessions.permitted(current) and sessions.paperclip_run(current) is None
        send('settled', worker='systemd', enqueues=1, cgroupObserved=True, cgroupDrained=True,
             outcome=expected, settlement='confirmed', permitPreserved=preserved)


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve())
