"""Qwen cases for the disposable installed PC-01/Paperclip test bootstrap.

The bootstrap owns package installation, the loopback listeners, test login,
project registration and cleanup. It passes the installed Qwen policy identity
and the receipt decoder for the controller revision under test.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paperclip_qwen_scratch_probe import report_worker_mounts
from server import MODEL, QWEN_CREATE, QWEN_CREATE_PATH, QWEN_EDIT, QWEN_PATH, serve_fixture

PAPERCLIP_PIN = '1ffe1fecb0d2dab06987d89069fe502842f75d9b'
STATE = Path('/var/lib/devstack/executor-sessions')
LEDGER = STATE.with_name('paperclip-pc01-runs')
PRIMARY = 'executor-accept-paperclip-a'
SIBLING = 'executor-accept-paperclip-b'
DRAIN_SECONDS = 12
LOOKUP = '''
import dataclasses, json, sys
sys.path.append('/opt/devstack/daemon')
import paperclip_qwen
import project_executor_sessions as sessions
with sessions.registry_lock():
    grant = paperclip_qwen.authorized_binding(
        sessions.Journal(), run_id=sys.argv[1], project_id=sys.argv[2], agent_id=sys.argv[3])
print(json.dumps(None if grant is None else dataclasses.asdict(grant)))
'''


@dataclass(frozen=True)
class Result:
    run_id: str
    outcome: str
    session_id: str | None = None
    generation: str | None = None
    operation: str | None = None


@dataclass(frozen=True)
class InstalledQwen:
    grant_agent: str
    parse_result: Callable[[str], Result]


def wait_for(check, deadline, label):
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError('Timed out waiting for ' + label)


def unit_processes(run_command, *patterns):
    service_list = run_command('systemctl', 'list-units', '--all', '--no-legend', '--plain',
                               '--state=active,activating,deactivating', *patterns).stdout
    observed = {}
    for line in service_list.splitlines():
        unit = line.split()[0]
        group = run_command('systemctl', 'show', '--property=ControlGroup', '--value', unit).stdout.strip()
        assert group.startswith('/system.slice/') and Path(group).name == unit
        processes = Path('/sys/fs/cgroup' + group) / 'cgroup.procs'
        try:
            if processes.read_text().split():
                observed[unit] = processes.parent
        except FileNotFoundError:
            continue
    return observed


class QwenCases:
    def __init__(self, *, support, board, panel, company, agent, projects, local, fixture, contract):
        self.support = support
        self.session = support['session_command']
        self.board = board
        self.panel = panel
        self.company = company
        self.agent = agent
        self.projects = projects
        self.local = local
        self.fixture = fixture
        self.contract = contract
        self.a = support['PROJECTS'] / PRIMARY / QWEN_PATH
        self.b = support['PROJECTS'] / SIBLING / QWEN_PATH

    def report(self, case, issue, run, **facts):
        print(json.dumps({'suite': 'installed-paperclip-qwen', 'case': case, 'issue': issue,
                          'run': run, **facts}, sort_keys=True), flush=True)

    def start(self, case, scenario, project=PRIMARY):
        self.fixture.scenario = scenario
        for flag in (self.fixture.tool_deltas, self.fixture.stream_started, self.fixture.release_finish,
                     self.fixture.late_finish, self.fixture.disconnected):
            flag.clear()
        before, _ = self.fixture.chat_observation()
        if case == 'revoke':
            issue = self.board.request(f'companies/{self.company}/issues', {
                'title': case, 'status': 'todo', 'projectId': self.projects[project],
            }, status=201)['id']
            return issue, self.board.start_unassigned_task(self.agent, issue), before
        issue = self.board.issue(self.company, self.projects[project], self.agent, case)
        return issue, self.board.wake(self.agent, issue), before

    def binding(self, project):
        sample_run = '10110101-0606-4060-8060-060606060606'
        lookup = self.support['run']('sudo', '/usr/bin/python3', '-I', '-S', '-c',
                                     LOOKUP, sample_run, self.local[project], self.contract.grant_agent)
        return sample_run, json.loads(lookup.stdout)

    def grant(self, profile):
        services = ('--services', '') if profile == 'developer' else ()
        generation = secrets.token_hex(16)
        grant = self.session('grant', profile, self.local[PRIMARY], generation,
                             self.contract.grant_agent, *services)
        assert grant['state'] == 'authorized'
        sample_run, binding = self.binding(PRIMARY)
        assert binding == {'run_id': sample_run, 'project_id': self.local[PRIMARY],
                           'agent_id': self.contract.grant_agent, 'session_id': grant['session_id'],
                           'generation': generation, 'profile': profile, 'services': []}
        return grant['session_id'], generation

    def result(self, issue, run, *, status, expected, optional_comment=False):
        row = self.board.settled(issue, run)
        assert (row['status'], row['agentId']) == (status, self.agent)
        receipts = self.board.receipts(issue, run, self.agent)
        if optional_comment and not receipts:
            return None
        receipt, = receipts
        assert self.contract.parse_result(receipt['body']) == expected
        assert receipt['issueId'] == issue and receipt['createdByRunId'] == run
        return receipt['id']

    def direct_chat_denied(self, sid):
        before = self.fixture.chat_observation()[0]
        data = {'project': self.local[PRIMARY], 'session': sid}
        chat = {**data, 'model': MODEL, 'prompt': 'Synthetic withdrawn chat entry point.'}
        cancel = {**data, 'response': secrets.token_hex(16)}
        for method, path, body, payload in (
            ('ai_chat', '/api/ai/chat', chat, chat),
            ('ai_cancel', '/api/ai/cancel', cancel, cancel),
            ('ai_response', f"/api/ai/response/{data['project']}/{sid}", None, data),
        ):
            assert self.panel.request(path, body, status=404) == {'ok': False, 'error': 'Nieznana operacja API.'}
            assert self.support['rpc'](method, success=False, **payload) == 'Nieobslugiwana operacja.'
        assert self.fixture.chat_observation()[0] == before
        assert self.session('status', sid)['state'] == 'authorized'
        print(json.dumps({'suite': 'installed-paperclip-qwen', 'case': 'direct-chat-denied',
                          'session': sid, 'inference_requests': 0}), flush=True)

    def denied(self, case, project=PRIMARY, scenario='qwen-write'):
        assert self.binding(project)[1] is None
        snapshot = self.a.read_bytes(), self.b.read_bytes()
        issue, run, before = self.start(case, scenario, project)
        comment = self.result(issue, run, status='failed', expected=Result(run, 'denied'))
        self.denial_claim(run)
        assert self.fixture.chat_observation()[0] == before
        assert (self.a.read_bytes(), self.b.read_bytes()) == snapshot
        self.report(case, issue, run, comment=comment, inference_requests=0, durable_denial=True)

    def denial_claim(self, run):
        path = str(LEDGER / run)
        run_command = self.support['run']
        assert run_command('sudo', 'stat', '-c', '%u:%a:%F', path).stdout.strip() == '0:600:regular file'
        payload = json.loads(run_command('sudo', 'cat', path).stdout)
        assert payload == {'schema': 1, 'run_id': run, 'outcome': 'denied'}

    def retry_denial(self, issue, previous_run, grant):
        old, _ = grant
        before, _ = self.fixture.chat_observation()
        snapshot = self.a.read_bytes(), self.b.read_bytes()
        self.fixture.scenario = 'qwen-write'
        run, retry = self.board.retry_task(self.agent, issue, previous_run)
        assert run != previous_run
        comment = self.result(issue, run, status='failed', expected=Result(run, 'denied'))
        self.denial_claim(run)
        old_receipt = self.session('stop-paperclip', old, previous_run)
        assert (old_receipt['settlement'], old_receipt['session_id'], old_receipt['run_id'],
                old_receipt['outcome']) == ('confirmed', old, previous_run, 'revoked')
        assert self.binding(PRIMARY)[1] is None
        assert self.fixture.chat_observation()[0] == before
        assert (self.a.read_bytes(), self.b.read_bytes()) == snapshot
        self.board.close_test_issue(issue, [previous_run, run])
        self.report('retry-after-revoke', issue, run, comment=comment, previous_run=previous_run,
                    retry=retry, durable_denial=True, inference_requests=0)

    def tool(self, case, scenario, grant, operation, before_bytes, after_bytes, *, denied=False):
        sid, generation = grant
        assert self.a.read_bytes() == before_bytes
        issue, run, before = self.start(case, scenario)
        if scenario == 'qwen-late-write':
            try:
                assert self.fixture.tool_deltas.wait(10)
                assert self.a.read_bytes() == before_bytes and not self.fixture.late_finish.is_set()
            finally:
                self.fixture.release_finish.set()
        comment = self.result(issue, run, status='failed' if denied else 'succeeded',
                              expected=Result(run, 'denied' if denied else 'passed', sid, generation, operation))
        count, offered = self.fixture.chat_observation()
        assert count == before + 1
        if case.startswith('ro-'):
            assert offered == ('project_read',)
        else:
            assert 'project_write' in offered and 'project_browser' not in offered
        assert self.a.read_bytes() == after_bytes
        assert self.b.read_bytes() == b'Isolated sibling.\n'
        assert self.session('status', sid)['state'] == 'authorized'
        self.support['session_cleanup'](sid)
        self.report(case, issue, run, session=sid, comment=comment)

    def interrupt(self, case, grant, before_bytes, scenario='qwen-late-write'):
        sid, generation = grant
        run_command = self.support['run']
        baseline = unit_processes(run_command, 'devstack-paperclip@*.service', 'devstack-executor-session-*.service')
        issue, run, before = self.start(case, scenario)
        deadline = time.monotonic() + 10
        marker = STATE / ('session-' + sid) / 'paperclip-pc01.json'
        successor = None

        def exact_run():
            receipt = run_command('sudo', 'cat', str(marker), check=False)
            if receipt.returncode == 0 and json.loads(receipt.stdout).get('run_id') == run:
                return True

        try:
            wait_for(self.fixture.tool_deltas.is_set, deadline, 'the withheld write tool frame')
            wait_for(exact_run, deadline, 'the exact installed run marker')
            live = unit_processes(run_command, 'devstack-paperclip@*.service', self.support['executor_unit'](sid))
            exact = {unit: group for unit, group in live.items() if unit not in baseline}
            assert len([name for name in exact if name.startswith('devstack-paperclip@')]) == 1
            assert self.support['executor_unit'](sid) in exact
            assert self.a.read_bytes() == before_bytes
            assert not self.fixture.late_finish.is_set()
            started = time.monotonic()
            deadline = started + DRAIN_SECONDS
            if case == 'stop':
                settled = self.session('stop-paperclip', sid, run)
                assert (settled['session_id'], settled['run_id'], settled['settlement']) == (sid, run, 'confirmed')
            elif case == 'stale':
                successor = self.grant('developer')
                assert successor != grant and successor[0] != sid
            else:
                revoked = self.session('grant', 'none', self.local[PRIMARY], self.contract.grant_agent)
                assert revoked['state'] == 'revoked'
            wait_for(lambda: all(not group.exists() for group in exact.values()), deadline, 'owned cgroups to drain')
            elapsed_ms = round((time.monotonic() - started) * 1000)
            assert elapsed_ms <= DRAIN_SECONDS * 1000
        finally:
            self.fixture.release_finish.set()
        assert self.fixture.late_finish.wait(3) and self.fixture.disconnected.wait(3)
        assert self.fixture.chat_observation()[0] == before + 1
        assert (self.a.read_bytes(), self.b.read_bytes()) == (before_bytes, b'Isolated sibling.\n')
        self.support['session_cleanup'](sid)
        expected_state, outcome = ('authorized', 'stopped') if case == 'stop' else ('finished', 'revoked')
        assert self.session('status', sid)['state'] == expected_state
        run_command('sudo', 'test', '-f', str(LEDGER / run))
        settled = self.session('stop-paperclip', sid, run)
        assert (settled['settlement'], settled['session_id'], settled['run_id'], settled['state'],
                settled['outcome']) == ('confirmed', sid, run, expected_state, outcome)
        comment = self.result(issue, run, status='failed', expected=Result(run, outcome, sid, generation),
                              optional_comment=(case == 'revoke'))
        self.report(case, issue, run, session=sid, comment=comment,
                    drained_units=sorted(exact), elapsed_ms=elapsed_ms,
                    replacement_session=successor[0] if successor else None)
        if case == 'revoke':
            self.retry_denial(issue, run, grant)
        return successor

    def released_worker(self, executor, sid, run, deadline):
        run_command = self.support['run']
        wait_for(self.fixture.tool_deltas.is_set, deadline, 'the staged tool proposal')
        marker = STATE / ('session-' + sid) / 'paperclip-pc01.json'
        recorded = run_command('sudo', 'cat', str(marker))
        assert json.loads(recorded.stdout)['run_id'] == run
        live = unit_processes(run_command, 'devstack-paperclip@*.service', executor)
        assert executor in live and sum(name.startswith('devstack-paperclip@') for name in live) == 1
        candidates = []
        for pid in (live[executor] / 'cgroup.procs').read_text().split():
            try:
                argv = Path('/proc', pid, 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
            except (FileNotFoundError, ProcessLookupError):
                continue
            if argv[1:4] == [b'-I', b'-S', b'-c'] and argv[5:7] == [b'qwen', b'rw']:
                assert argv[-4:] == [value.encode() for value in (QWEN_PATH, QWEN_EDIT, QWEN_CREATE_PATH, QWEN_CREATE)]
                candidates.append(pid)
        tracee, = candidates
        return tracee, live

    def interrupt_released_write(self, grant, before_bytes):
        sid, generation = grant
        run_command = self.support['run']
        executor = self.support['executor_unit'](sid)
        self.a.write_bytes(before_bytes)
        assert not list(self.a.parent.glob('.ai-edit-*'))
        issue, run, before = self.start('stop-after-release', 'qwen-late-write')
        deadline = time.monotonic() + 10
        tracee = None
        tracer = None
        staged = None
        staging_identity = None
        product_drained = False
        cleanup_state = 'unconfirmed'
        try:
            tracee, live = self.released_worker(executor, sid, run, deadline)
            proc = Path('/proc') / tracee
            start_time = (proc / 'stat').read_text().rpartition(') ')[2].split()[19]
            report_worker_mounts(run_command('sudo', 'cat', str(proc / 'mountinfo')).stdout)
            with (Path(os.environ['PC01_EVIDENCE_DIR']) / 'released-write-trace.txt').open('x') as log:
                # Delay the exact worker's commit long enough to see the
                # staging file, while staying within the controller drain budget.
                tracer = subprocess.Popen(['sudo', '/usr/bin/strace', '-e', 'trace=renameat,renameat2',
                                           '-e', 'inject=renameat,renameat2:delay_enter=3s', '-p', tracee],
                                          stdout=log, stderr=log)
                wait_for(lambda: bool(re.search(r'^TracerPid:\s+[1-9][0-9]*$', (proc / 'status').read_text(), re.M)),
                         deadline, 'the exact worker syscall tracer')
                self.fixture.release_finish.set()

                def complete_stage():
                    candidates = list(self.a.parent.glob('.ai-edit-*'))
                    assert len(candidates) <= 1
                    if candidates and candidates[0].read_bytes() == QWEN_EDIT.encode():
                        return candidates[0]

                staged = wait_for(complete_stage, deadline, 'the released worker to write the staging file')
                staging_identity = staged.lstat()
                assert self.a.read_bytes() == before_bytes and self.fixture.late_finish.is_set()
                started = time.monotonic()
                settled = self.session('stop-paperclip', sid, run)
                assert (settled['settlement'], settled['session_id'], settled['run_id'], settled['state'],
                        settled['outcome']) == ('confirmed', sid, run, 'authorized', 'stopped')
                wait_for(lambda: all(not group.exists() for group in live.values()),
                         started + DRAIN_SECONDS, 'the released worker and broker cgroups to drain')
                elapsed_ms = round((time.monotonic() - started) * 1000)
                assert elapsed_ms <= DRAIN_SECONDS * 1000
                try:
                    remaining = (proc / 'stat').read_text()
                except (FileNotFoundError, ProcessLookupError):
                    remaining = ''
                assert not remaining or remaining.rpartition(') ')[2].split()[19] != start_time
                tracer.wait(timeout=3)
            self.support['session_cleanup'](sid)
            product_drained = True
            assert self.fixture.chat_observation()[0] == before + 1
            assert (self.a.read_bytes(), self.b.read_bytes()) == (before_bytes, b'Isolated sibling.\n')
            comment = self.result(issue, run, status='failed', expected=Result(run, 'stopped', sid, generation))
            self.report('stop-after-release', issue, run, session=sid, comment=comment, worker_pid=int(tracee),
                        destination_unchanged=True, drained_units=sorted(live),
                        product_process_cleanup='confirmed', elapsed_ms=elapsed_ms)
        finally:
            self.fixture.release_finish.set()
            if staged is not None:
                try:
                    remaining = staged.lstat()
                except FileNotFoundError:
                    staging_state = 'absent'
                else:
                    staging_state = 'same-inode-present' if os.path.samestat(remaining, staging_identity) else 'different-inode-present'
                cleanup_state = ('confirmed' if staging_state == 'absent' else 'residue-present') if product_drained else 'unconfirmed'
                self.report('post-release-staging', issue, run, session=sid, staging_state=staging_state,
                            product_staging_cleanup=cleanup_state, harness_unlinked_staging=False)
            if tracer is not None and tracer.poll() is None:
                try:
                    self.session('grant', 'none', self.local[PRIMARY], self.contract.grant_agent)
                finally:
                    tracer.terminate()
                    tracer.wait(timeout=5)
        return cleanup_state

    def create_with_trace(self, case, grant, target, inject):
        sid, generation = grant
        issue, run, before = self.start(case, 'qwen-late-create')
        deadline = time.monotonic() + 10
        executor = self.support['executor_unit'](sid)
        tracee, live = self.released_worker(executor, sid, run, deadline)
        proc = Path('/proc') / tracee
        start_time = (proc / 'stat').read_text().rpartition(') ')[2].split()[19]
        trace = Path(os.environ['PC01_EVIDENCE_DIR']) / (case + '.txt')
        names = set(os.listdir(target.parent))
        assert target.name not in names
        elapsed_ms = None
        competitor = None
        unsupported = case == 'create-unsupported-publication'
        race = case == 'create-concurrent-target'
        published = case == 'create-stop-after-publication'
        with trace.open('x') as log:
            tracer = subprocess.Popen(['sudo', '/usr/bin/strace', '-s', '80', '-e', 'trace=write,linkat',
                                       '-e', 'inject=linkat:' + inject, '-p', tracee], stdout=log, stderr=log)
            try:
                wait_for(lambda: bool(re.search(r'^TracerPid:\s+[1-9][0-9]*$', (proc / 'status').read_text(), re.M)),
                         deadline, 'the exact create syscall tracer')
                self.fixture.release_finish.set()
                if not unsupported:
                    wait_for(lambda: QWEN_CREATE.strip() in trace.read_text(), deadline, 'write into anonymous staging')
                if race:
                    with target.open('xb') as stream:
                        stream.write(b'Competing fixture output.\n')
                    competitor = target.stat()
                elif not unsupported:
                    if published:
                        wait_for(target.exists, deadline, 'publication of the final output')
                    expected_names = names | ({target.name} if published else set())
                    assert set(os.listdir(target.parent)) == expected_names
                    started = time.monotonic()
                    settled = self.session('stop-paperclip', sid, run)
                    assert (settled['settlement'], settled['session_id'], settled['run_id'], settled['state'],
                            settled['outcome']) == ('confirmed', sid, run, 'authorized', 'stopped')
                    wait_for(lambda: all(not group.exists() for group in live.values()), started + DRAIN_SECONDS,
                             'the create worker and broker to drain')
                    elapsed_ms = round((time.monotonic() - started) * 1000)
                    assert elapsed_ms <= DRAIN_SECONDS * 1000
                tracer.wait(timeout=6)
            finally:
                self.fixture.release_finish.set()
                if tracer.poll() is None:
                    try:
                        self.session('grant', 'none', self.local[PRIMARY], self.contract.grant_agent)
                    finally:
                        tracer.terminate()
                        tracer.wait(timeout=5)
        proof = 'EOPNOTSUPP' if unsupported else 'EEXIST' if race else None
        if proof:
            assert proof in trace.read_text()
        if (proc / 'stat').exists():
            assert (proc / 'stat').read_text().rpartition(') ')[2].split()[19] != start_time
        outcome = 'probe-failed' if race or unsupported else 'stopped'
        comment = self.result(issue, run, status='failed', expected=Result(run, outcome, sid, generation))
        assert self.fixture.chat_observation()[0] == before + 1
        self.support['session_cleanup'](sid)
        assert set(os.listdir(target.parent)) == names | ({target.name} if race or published else set())
        if race:
            assert os.path.samestat(target.stat(), competitor) and target.read_bytes() == b'Competing fixture output.\n'
        if published:
            self.check_created_output(target)
        self.report(case, issue, run, session=sid, comment=comment, worker_pid=int(tracee),
                    named_residue=False, final_present=target.exists(), elapsed_ms=elapsed_ms, link_error=proof)

    def check_created_output(self, target):
        info = target.lstat()
        checkout = target.parent.stat()
        assert (info.st_uid, info.st_gid) == (checkout.st_uid, checkout.st_gid)
        assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
        assert target.read_text() == QWEN_CREATE
        return info

    def create_only(self, initial, sibling):
        target = self.a.with_name(QWEN_CREATE_PATH)
        sibling_target = self.b.with_name(QWEN_CREATE_PATH)
        assert not os.path.lexists(target) and not os.path.lexists(sibling_target)
        self.denied('create-no-grant', scenario='qwen-create')
        self.tool('ro-create-denied', 'qwen-create', self.grant('read-only'), None, initial, initial, denied=True)
        self.interrupt('revoke', self.grant('developer'), initial, 'qwen-late-create')
        assert not os.path.lexists(target) and not os.path.lexists(sibling_target)
        grant = self.grant('developer')
        self.create_with_trace('create-stop-before-publication', grant, target, 'delay_enter=3s')
        self.create_with_trace('create-unsupported-publication', grant, target, 'error=EOPNOTSUPP')
        self.create_with_trace('create-concurrent-target', grant, target, 'delay_enter=3s')
        existing = target.stat()
        issue, run, _ = self.start('create-pre-existing-target', 'qwen-create')
        comment = self.result(issue, run, status='failed', expected=Result(run, 'probe-failed', *grant))
        assert os.path.samestat(target.stat(), existing) and target.read_bytes() == b'Competing fixture output.\n'
        self.report('create-pre-existing-target', issue, run, comment=comment, existing_inode_preserved=True)
        target.unlink()  # The unprivileged harness removes only its own disposable fixture output.
        self.create_with_trace('create-stop-after-publication', grant, target, 'delay_exit=3s')
        target.unlink()
        issue, run, _ = self.start('create-passed', 'qwen-create')
        comment = self.result(issue, run, status='succeeded', expected=Result(run, 'passed', *grant, 'project_create'))
        info = self.check_created_output(target)
        assert self.a.read_bytes() == initial and self.b.read_bytes() == sibling and not os.path.lexists(sibling_target)
        self.report('create-passed', issue, run, comment=comment, mode='0600', owner=info.st_uid, group=info.st_gid)

    def run(self):
        initial = b'Authorized Qwen fixture.\n'
        sibling = b'Isolated sibling.\n'
        for path, contents in ((self.a, initial), (self.b, sibling)):
            with path.open('xb') as stream:
                stream.write(contents)
        try:
            self.denied('no-grant')
            ro = self.grant('read-only')
            self.tool('ro-read', 'qwen-read', ro, 'project_read', initial, initial)
            self.tool('ro-edit-denied', 'qwen-write', ro, None, initial, initial, denied=True)
            rw = self.grant('developer')
            self.direct_chat_denied(rw[0])
            self.denied('sibling-no-grant', SIBLING)
            self.tool('rw-edit', 'qwen-late-write', rw, 'project_write', initial, QWEN_EDIT.encode())
            self.a.write_bytes(initial)
            self.interrupt('stop', rw, initial)
            self.tool('rw-after-exact-stop', 'qwen-write', rw, 'project_write', initial, QWEN_EDIT.encode())
            self.a.write_bytes(initial)
            rw = self.interrupt('stale', rw, initial)
            self.tool('rw-replacement', 'qwen-write', rw, 'project_write', initial, QWEN_EDIT.encode())
            self.a.write_bytes(initial)
            self.interrupt('revoke', rw, initial)
            self.denied('fresh-run-after-revoke')
            staging_cleanup = self.interrupt_released_write(self.grant('developer'), initial)
            assert self.b.read_bytes() == sibling
            self.session('grant', 'none', self.local[PRIMARY], self.contract.grant_agent)
            self.create_only(initial, sibling)
        finally:
            self.fixture.release_finish.set()
            self.session('grant', 'none', self.local[PRIMARY], self.contract.grant_agent)
        return staging_cleanup


def require_installed_runner():
    release = Path('/etc/os-release').read_text().splitlines()
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.geteuid() == 0 or Path('/proc/1/comm').read_text().strip() != 'systemd'
            or 'ID=ubuntu' not in release or not any(line in ('VERSION_ID=26.04', 'VERSION_ID="26.04"') for line in release)):
        raise RuntimeError('Installed Qwen cases require a disposable Ubuntu 26.04 GitHub runner')


def installed_fixture():
    require_installed_runner()
    return serve_fixture(scenario='qwen-read')


def run_installed(*, support, board, panel, company, agent, projects, local, fixture, contract, installed_sha):
    require_installed_runner()
    assert re.fullmatch(r'[0-9a-f]{40}', installed_sha)
    release = json.loads(Path('/opt/devstack/core-release.json').read_text())
    assert release['revision'] == installed_sha and Path('/opt/devstack/daemon/paperclip_qwen.py').is_file()
    health = board.request('health')
    assert (health['status'], health['commit'], health['deploymentMode'], health['deploymentExposure']) == (
        'ok', PAPERCLIP_PIN, 'authenticated', 'private')
    assert set(local) == {PRIMARY, SIBLING} and local[PRIMARY] != local[SIBLING]
    assert projects[PRIMARY] != projects[SIBLING]
    checkouts = [support['PROJECTS'] / slug for slug in (PRIMARY, SIBLING)]
    assert all(path.is_dir() and not path.is_symlink() and path.resolve().parent == support['PROJECTS'].resolve()
               for path in checkouts)
    assert not os.path.samefile(*checkouts)
    staging = QwenCases(support=support, board=board, panel=panel, company=company, agent=agent,
                        projects=projects, local=local, fixture=fixture, contract=contract).run()
    print(json.dumps({'suite': 'installed-paperclip-qwen', 'status': 'functional-checks-passed',
                      'product_staging_cleanup': staging, 'devstack_sha': installed_sha,
                      'paperclip_commit': PAPERCLIP_PIN}, sort_keys=True), flush=True)
