"""Authenticated Paperclip Process adapter for the single local llama.cpp slot."""
from contextlib import contextmanager
import fcntl
import json
import os
import re
import select
import socket
import threading
import time

import local_ai as ai
import paperclip_pc01 as pc
import paperclip_project_cap as caps
from paperclip_projects import Board
import project_executor_sessions as sessions

IDLE = {'busy': 0, 'total': 1}
RUNTIME = 900


class ProcessAPI(pc.PaperclipAPI):
    arguments = [*pc.ARGS, 'qwen']

    def __init__(self, request):
        request = dict(request)
        self.model_key = None
        if 'model_key' in request:
            self.model_key = request.pop('model_key')
            if not isinstance(self.model_key, str) or not pc.SCOPE.fullmatch(self.model_key):
                raise pc.Refused('Invalid model binding')
            # active_issue compares this entire vector against agents/me on each check.
            self.arguments = [*self.arguments, self.model_key]
        self.policy = pc.load_policy()
        self.company, self.agent, self.run = pc.token_shape(request, self.policy, team=True)
        self.client = Board()
        self.commit = self.client.route.commit
        # The Process child only receives Paperclip's run-scoped JWT. Never
        # load the board credential into the model, worker or Process path.
        self.client.token = request['token']

    def call(self, path, payload=None, *, deadline=None):
        if deadline is not None:
            pc.admission_time_left(deadline)
        reply = self.client.request(path, payload, run_id=self.run)
        if path == 'heartbeat-runs/' + self.run:
            # A legacy repair or recovery has its own run ID. It carries the
            # *old* task text, not an instruction to repeat project edits.
            context = reply.get('contextSnapshot') or {}
            source = reply.get('invocationSource')
            reason = context.get('wakeReason')
            assigned = source == 'assignment' and reason == 'issue_assigned'
            resumed = (source == 'automation' and context.get('source') == 'issue.status_change'
                       and reason == 'issue_status_changed')
            if (not (assigned or resumed or source == 'on_demand')
                    or context.get('retryOfRunId') or context.get('recoveryActionId') or context.get('legacyDispositionEpisode')
                    or reason in ('issue_disposition_repair', 'issue_recovery_action_restored', 'execution_changes_requested')):
                raise pc.Refused('Expected a new Paperclip assignment or explicit invocation')
        if deadline is not None:
            pc.admission_time_left(deadline)
        return reply

    def assignment(self, *, initial=False):
        issue = self.active_issue(max_age=pc.RUN_ADMISSION_SECONDS if initial else RUNTIME + 120)
        remote = issue['projectId']
        if (issue.get('status') not in ('todo', 'in_progress') or issue.get('assigneeUserId') is not None
                or remote not in self.policy['projects'] or pc.project_company(self.policy, remote) != self.company):
            raise pc.Refused('Inactive or unmapped Paperclip task')
        return (issue['id'], remote), issue

    def active_context(self, *, deadline=None):
        issue = self.active_issue(deadline=deadline, max_age=RUNTIME + 120)
        return issue['id'], issue['projectId']

    def same_project(self, remote):
        # A scoped edit preserves every unaffected registration's binding.
        # The whole policy stamp also changes on unrelated mapping updates.
        current = pc.load_policy()
        project = self.policy['projects'][remote]
        return (current['projects'].get(remote) == project
                and 'native_environment_id' in current and caps.native_workspace_policy(current)
                and pc.project_company(current, remote) == self.company
                and caps.project_binding(project, current) == caps.project_binding(project, self.policy))

    def deliver(self, conn, binding, text):
        current, issue = self.assignment()
        if current != binding or not self.same_project(binding[1]) or pc.peer_gone(conn):
            raise pc.Refused('Task changed before delivery')
        # A comment alone leaves an in-progress legacy task eligible for
        # disposition repair. Never infer task success from model prose.
        creator = issue.get('createdByUserId')
        workflow = (issue.get('executionPolicy') or {}).get('stages')
        # A real line break prevents Paperclip from decoding literal backslash
        # escapes (notably code examples) in single-line answers a second time.
        text = ('llama.cpp' if self.model_key else 'Qwen') + ' · DevStack\n\n' + text.strip()
        if creator or workflow:
            fields = {'status': 'in_review', 'comment': text}
            if not workflow:
                # Only a self-handoff to the author. Configured review
                # participants are selected exclusively by Paperclip.
                fields.update(assigneeAgentId=None, assigneeUserId=creator)
            updated = self.client.request('issues/' + binding[0], fields, run_id=self.run, patch_issue=True)
            if (updated.get('id'), updated.get('companyId'), updated.get('projectId'), updated.get('status')) != (
                    binding[0], self.company, binding[1], 'in_review'):
                raise pc.Refused('Task transition unconfirmed')
            if not workflow and (updated.get('assigneeUserId') != creator or updated.get('assigneeAgentId')):
                raise pc.Refused('Task handoff unconfirmed')
            saved = updated.get('comment')
        else:
            # Agent-originated work without a review path stays with Paperclip.
            # Never synthesize a reviewer, close the issue or wake another agent.
            saved = self.call('issues/' + binding[0] + '/comments', {'body': text})
        if not isinstance(saved, dict) or (
                saved.get('issueId'), saved.get('authorAgentId'), saved.get('createdByRunId'), saved.get('body')) != (
                binding[0], self.agent, self.run, text):
            raise pc.Refused('Unconfirmed task result')
        return pc.uuid(saved['id'])


def model_transport():
    return ai.LocalAI(sessions.installed_core().config).transport()


def slot_idle(transport, timeout=4):
    # A closed HTTP stream proves nothing about completion on Windows.
    probe = ai.LocalTransport(transport.host, transport.port, connect_timeout=.25, io_timeout=.5,
                              deadline=.8, max_response_bytes=262144)
    until = time.monotonic() + timeout
    while True:
        if ai.slots(probe) == IDLE:
            return True
        if time.monotonic() >= until:
            return False
        time.sleep(.1)


def publication_clean(root, pending):
    """A crash can leave an exact name to investigate. Never unlink from the host."""
    from project_isolation_preflight import directory_chain
    from project_mounts import mount_id
    parts, name, device, directory, inode = json.loads(pending)
    if (not isinstance(parts, list) or len(parts) > 23 or not re.fullmatch(r'\.ai-edit-[a-f0-9]{32}', name)
            or not all(type(value) is int for value in (device, directory, inode))):
        raise sessions.SessionError('Invalid edit receipt')
    with directory_chain(root, parts, mount_id(root)) as parent:
        info = os.fstat(parent)
        if (info.st_dev, info.st_ino) != (device, directory):
            return False
        try:
            file = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return True
        if (file.st_dev, file.st_ino) != (device, inode):
            raise sessions.SessionError('Unexpected file in place of unfinished edit')
        return False


def drain_worker(session):
    try:
        fd = sessions.private_file(session.output, 65536)
    except FileNotFoundError:
        return session.observe()[0] in sessions.STOPPED
    with os.fdopen(fd, 'rb') as stream:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(.025)
        sessions.drain_known(session)
        stream.seek(4096)
        pending = stream.read()
        if not pending:
            return True
        from project_registered_executor import checkout_binding
        with checkout_binding(session, session.entry['binding']) as (root, _, _):
            return publication_clean(root, pending)


def fence(session, marker):
    # Called under the registry lock. Removing this exact endpoint prevents
    # further model or tool dispatch and wakes the HTTP cancellation watcher.
    sessions.remove_channel(session)
    if not drain_worker(session):
        return False
    fd = sessions.private_file(session.record / 'paperclip-pc01.json', 1024)
    with os.fdopen(fd, 'rb') as stream:
        if json.load(stream) != marker:
            raise sessions.SessionError('Qwen invocation changed')
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return slot_idle(model_transport(), timeout=1)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(.05)


@contextmanager
def inference(record, live):
    fd = sessions.private_file(record / 'paperclip-pc01.json', 1024)
    with os.fdopen(fd, 'rb'):
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if not live():
            raise pc.Refused('Qwen lease expired')
        yield


def completion(transport, payload, live):
    call = transport.chat(json.dumps(payload, ensure_ascii=False).encode())
    done = threading.Event()

    def cancel():
        while not done.wait(.05):
            if not live():
                call.cancel()
                return

    watcher = threading.Thread(target=cancel, daemon=True)
    watcher.start()
    try:
        if not live():
            raise pc.Refused('Qwen lease withdrawn')
        text, complete = '', None
        with call.open() as reply:
            if reply.status != 200 or reply.content_type != 'text/event-stream':
                raise pc.Refused('Qwen unavailable')
            for event in ai.protocol.decode_chat_stream(reply.chunks):
                if isinstance(event, ai.protocol.TextDelta):
                    text += event.text
                    if len(text.encode()) > 8192:
                        raise pc.Refused('Response too large')
                if isinstance(event, ai.protocol.StreamComplete):
                    complete = event
        if not complete or complete.reason == 'length' or not live():
            raise pc.Refused('Incomplete Qwen response')
        return text, complete
    finally:
        done.set()
        watcher.join()


def run_task(transport, model, issue, profile, services, ask, execute):
    definitions = ai.tools.definitions(profile, services)
    allowed = {tool['function']['name'] for tool in definitions}
    messages = [{'role': 'user', 'content': issue['title'] + '\n' + (issue.get('description') or '')}]
    for _ in range(16):
        payload = {'model': model, 'stream': True, 'messages': messages, 'tools': definitions}
        text, complete = ask(transport, payload)
        batch = ai.tool_batch(complete, profile)
        if not batch:
            if not text.strip():
                raise pc.Refused('Empty Qwen response')
            return text
        if any(name not in allowed for name, _ in batch):
            raise pc.Refused('Tool outside the project grant')
        results = execute(batch)
        calls = complete.tool_calls
        messages.append({'role': 'assistant', 'content': text, 'tool_calls': [
            {'id': c.id, 'type': 'function', 'function': {'name': c.name, 'arguments': c.arguments}} for c in calls]})
        for call, result in zip(calls, results, strict=True):
            if (not isinstance(result, dict) or result.get('tool') != call.name
                    or not isinstance(result.get('result'), str)):
                raise pc.Refused('Unconfirmed tool result')
            messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': result['result']})
    raise pc.Refused('Qwen response limit')


def reserve(conn, api, binding, listener, revision):
    project = api.policy['projects'][binding[1]]
    with pc.admission_locks(conn, api, binding, revision) as deadline:
        sessions.require_current_installation()
        if not api.same_project(binding[1]):
            raise pc.Refused('Paperclip mapping changed')
        bound = caps.project_binding(project, api.policy)
        cap = caps.read(project)
        permit = sessions.read_permit(sessions.permit_path(project, pc.AGENT))
        if not permit or permit.get('paperclip_binding') != bound:
            raise pc.Refused('No Paperclip project grant')
        req = permit['request']
        journal = sessions.Journal()
        session = sessions.lookup(journal, req['session_id'])
        profile = req['profile']
        services = session.entry['binding'].get('services', [] if profile == 'read-only' else None)
        if (session.request() != req or req['project_id'] != project or req['agent_id'] != pc.AGENT
                or profile != cap['profile'] or services != caps.native_services(cap)
                or not caps.allows(cap, profile, binding=bound) or not sessions.permitted(session)):
            raise pc.Refused('Paperclip project grant changed')
        pc.claim_run(api.run, deadline=deadline)
        marker = {'mode': pc.QWEN_MODE, 'run_id': api.run, 'paperclip_binding': bound, 'cap_revision': cap['revision'],
                  'deadline': time.clock_gettime_ns(time.CLOCK_BOOTTIME) + RUNTIME * 1_000_000_000}
        result = sessions.dispatch(journal, req['session_id'], project, req['generation'], pc.AGENT, profile,
                                   listener=listener, paperclip=marker)
        if result['state'] != 'starting':
            raise pc.Refused('Qwen checkout unavailable')
        return session, req, services, marker


def tool_response(worker, lease):
    """Keep cancellation effective even during a long test or a partial reply."""
    deadline = time.monotonic() + 210
    data = bytearray()
    while lease() and time.monotonic() < deadline:
        if not select.select([worker], [], [], .1)[0]:
            continue
        chunk = worker.recv(16386 - len(data))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > 16385:
            break
        if b'\n' in data:
            if not data.endswith(b'\n') or data.count(b'\n') != 1 or not lease():
                break
            results = json.loads(data)
            if not isinstance(results, list):
                raise pc.Refused('Project tool failed')
            return results
    raise pc.Refused('Project tool interrupted or unconfirmed')


def process(conn, api, binding, revision, transport, model):
    with socket.socket(socket.AF_UNIX) as listener:
        session, req, services, marker = reserve(conn, api, binding, listener, revision)
        sid = req['session_id']
        outcome = 'stopped'
        try:
            ready, _, _ = select.select([listener, conn], [], [], 45)
            if listener not in ready or conn in ready:
                raise pc.Refused('No Qwen worker')
            with listener.accept()[0] as worker:
                worker.settimeout(10)
                if pc.peer_uid(worker) != 0 or worker.recv(1) != b'+':
                    raise pc.Refused('Unexpected worker')
                endpoint = session.record / 'paperclip-lease.sock'
                original = endpoint.stat()

                def lease():
                    try:
                        return (pc.seconds_left(marker['deadline']) > 0 and not pc.peer_gone(conn)
                                and os.path.samestat(original, endpoint.stat()))
                    except OSError:
                        return False

                def live():
                    return lease() and not pc.peer_gone(worker)

                def recheck():
                    if not live() or api.assignment()[0] != binding:
                        raise pc.Refused('Paperclip task changed')
                    with pc.admission_locks(conn, api, binding, revision):
                        current = sessions.lookup(sessions.Journal(), sid)
                        cap = caps.read(req['project_id'])
                        if (not live() or not api.same_project(binding[1]) or current.request() != req
                                or current.entry['state'] not in ('starting', 'running') or not sessions.permitted(current)
                                or sessions.paperclip_run(current) != marker or current.proof() != 'ready'
                                or cap['revision'] != marker['cap_revision'] or cap['binding'] != marker['paperclip_binding']
                                or caps.native_services(cap) != services):
                            raise pc.Refused('Paperclip authority changed')

                def ask(peer, payload):
                    recheck()
                    with inference(session.record, live):
                        if ai.slots(peer) != IDLE or ai.discover(peer)['models'] != [model]:
                            raise pc.Refused('Local model changed')
                        reply = completion(peer, payload, live)
                    if not slot_idle(peer):
                        raise pc.Refused('Qwen inference unconfirmed')
                    return reply

                def execute(batch):
                    recheck()
                    worker.sendall(json.dumps(batch).encode() + b'\n')
                    return tool_response(worker, lease)

                current, issue = api.assignment()
                if current != binding:
                    raise pc.Refused('Paperclip task changed')
                text = run_task(transport, model, issue, req['profile'], services, ask, execute)
                recheck()
                outcome = 'passed'
        finally:
            ended = sessions.stop_paperclip_run(sid, api.run, expected_marker=marker, outcome=outcome,
                                                proof=pc.QWEN_PROOF if outcome == 'passed' else None)
        if ended.get('settlement') != 'confirmed' or ended['outcome'] != 'passed':
            raise pc.Refused('No confirmed settlement')
        return text


def serve_run(conn, request, revision):
    api = ProcessAPI(request)
    binding, _ = api.assignment(initial=True)
    started = False
    try:
        with ai.qwen_lock():
            peer = model_transport()
            models = ai.discover(peer)['models']
            # Legacy Qwen agents retain their original family check. New agents
            # must match the specific selected ID before any project reservation.
            matches = len(models) == 1 and (ai.launchers.model_key(models[0]) == api.model_key if api.model_key
                                           else 'qwen' in models[0].replace(chr(92), '/').rsplit('/', 1)[-1].lower())
            if not matches or ai.slots(peer) != IDLE:
                conn.sendall(b'{"outcome":"unavailable"}\n')
                return
            started = True
            text = process(conn, api, binding, revision, peer, models[0])
    except (ai.TransportError, BlockingIOError):
        conn.sendall(sessions.encoded({'outcome': 'interrupted' if started else 'unavailable'}))
        return
    comment = api.deliver(conn, binding, text)
    conn.sendall(sessions.encoded({'outcome': 'passed', 'comment_id': comment}))
