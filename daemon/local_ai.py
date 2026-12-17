"""One local llama.cpp adapter attached to the existing registered session controller."""
from collections import OrderedDict
from contextlib import closing, contextmanager
import fcntl
import json
import os
import pwd
import re
from pathlib import Path
import select
import secrets
import socket
import struct
import threading
import time

import ai_project_tools as tools
import llama_cpp_protocol as protocol
import llama_launchers as launchers
from llama_cpp_transport import LocalTransport, TransportError
from project_browser import available as browser_available
import project_executor_sessions as sessions
from project_isolation_preflight import REGISTRY, read_control_json
from project_pilot import registered
from project_registered_executor import grant_services, ready_laravel_checkout
from project_workspace import private_mail_files, receive, tools_release

AGENT = 'local-llama-cpp'
MANAGED_AGENTS = {AGENT: 'Lokalny llama.cpp'}
TOOL_SOURCE = Path(tools.__file__)
MODE = Path('/etc/devstack/auth.mode')
CHAT_TIMEOUT_FIELDS = {
    'chat_idle_timeout_seconds': 'io_timeout',
    'chat_total_timeout_seconds': 'deadline',
}


def admin_enabled():
    try:
        return MODE.read_text().strip() == 'required'
    except (OSError, UnicodeError):
        return False


def fields(data, *keys):
    if set(data) != set(keys):
        raise ValueError('Unexpected AI operation fields')


def managed_agent(data):
    agent = data.get('agent', AGENT)
    if not isinstance(agent, str) or agent not in MANAGED_AGENTS:
        raise ValueError('Unknown managed agent')
    return agent


def installed_developer_services():
    services = ['dependencies']
    try:
        with tools_release() as (release, _):
            if browser_available(release):
                services.append('browser')
    except (OSError, ValueError):
        return None
    try:
        if private_mail_files():
            services.append('private_mail')
    except (OSError, ValueError):
        pass
    return services


def project_services(installed, local_mail):
    return [service for service in installed if service != 'private_mail' or local_mail]


def scope(journal, sid, project, agent=AGENT):
    session = sessions.lookup(journal, sid)
    req = session.request()
    if req['project_id'] != project or req['agent_id'] != agent or req['profile'] not in sessions.AGENT_PROFILES:
        raise ValueError('No matching local agent session')
    return session


def tool_batch(complete, profile):
    if len(complete.tool_calls) > 8:
        raise ValueError('Too many tools in one response')
    batch = []
    for call in complete.tool_calls:
        args = json.loads(call.arguments)
        tools.validate(call.name, args, profile)
        batch.append((call.name, args))
    if len(json.dumps(batch).encode()) > 32768:
        raise ValueError('Tool batch too large')
    return batch


def discover(transport):
    for call, decode in ((transport.health(), protocol.decode_health), (transport.models(), protocol.decode_models)):
        with call.open() as reply:
            if reply.content_type != 'application/json':
                return {'state': 'unknown', 'models': []}
            result = decode(reply.status, b''.join(reply.chunks))
            if result.status != 'ready':
                return {'state': result.status, 'models': [], 'reason': result.issue}
    if len(result.model_ids) > 32 or any(len(m.encode()) > 256 for m in result.model_ids):
        return {'state': 'unknown', 'models': []}
    return {'state': 'ready', 'models': list(result.model_ids)}


def slots(transport):
    try:
        with transport.slots().open() as reply:
            if reply.content_type == 'application/json':
                return protocol.decode_slots(reply.status, b''.join(reply.chunks))
    except (OSError, TransportError, ValueError):
        pass
    return None


@contextmanager
def qwen_lock():
    # One physical slot. Refuse concurrent claims or shutdown without queuing.
    fd = os.open(Path(__file__).with_name('local_ai.py'), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def launcher_receipt(payload):
    value = payload.strip()
    if value in (b'stopped', b'exited', b'occupied'):
        return {'status': value.decode('ascii')}
    match = re.fullmatch(rb'started ([1-9][0-9]{0,8}) ([1-9][0-9]{16,18})', value)
    if match:
        return {'status': 'started', 'identity': tuple(int(part) for part in match.groups())}
    return {'status': 'unavailable'}


def invoke_tools(req, batch):
    sid, project = req['session_id'], req['project_id']
    readonly = req['profile'] == 'read-only'
    payload = json.dumps(batch) if readonly else json.dumps({
        'argv': ['/usr/bin/python3', '-I', '-S', '-c', TOOL_SOURCE.read_text(), json.dumps(batch)], 'tty': None,
    })
    wire = payload.encode()
    if len(wire) > 65536:
        raise ValueError('Tool batch exceeds session channel limit')
    with socket.socket(socket.AF_UNIX) as listener:
        with sessions.update_read_lock(), sessions.administrative_journal(sid=sid, project=project, agent=AGENT) as journal:
            session = scope(journal, sid, project)
            if not admin_enabled() or session.request() != req:
                raise ValueError('Local agent authorization changed')
            if not sessions.permitted(session):
                raise ValueError('Local agent authorization withdrawn')
            if ('browser' not in grant_services(req['profile'], session.entry['binding'].get('services')) and
                    any(name == 'project_browser' for name, _ in batch)):
                raise ValueError('Managed browser is disabled for this assignment')
            started = sessions.dispatch(journal, sid, project, req['generation'], AGENT, req['profile'],
                                        listener=listener, read_tools=readonly)
            if started['state'] != 'starting':
                raise ValueError('Session refused tool dispatch')
            identity = session.entry['identity']
            endpoint = session.record / 'terminal.sock'
            output_fd = sessions.private_file(session.output, 65536)
        completed = False
        try:
            deadline = time.monotonic() + 90
            while not select.select([listener], [], [], .2)[0]:
                if not endpoint.exists() or time.monotonic() >= deadline:
                    raise ValueError('Session ended before tool attachment')
            with listener.accept()[0] as channel:
                _, uid, gid = struct.unpack('3i', channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if [uid, gid] != identity:
                    raise ValueError('Tool channel identity changed')
                # One absolute deadline also covers trickling project output.
                with closing(channel.makefile('rb')) as stream:
                    timer = threading.Timer(240, shutdown, args=(channel,))
                    timer.start()
                    try:
                        with sessions.administrative_journal(sid=sid, project=project, agent=AGENT) as journal:
                            live = scope(journal, sid, project)
                            if (not admin_enabled() or live.request() != req or
                                    live.entry['state'] not in ('starting', 'running') or not sessions.permitted(live)):
                                raise ValueError('Tool session withdrawn before delivery')
                            # A single bounded request on a newly connected local socket.
                            channel.settimeout(1)
                            channel.sendall(struct.pack('!I', len(wire)) + wire)
                            channel.settimeout(None)
                        channel.shutdown(socket.SHUT_WR)
                        output = bytearray()
                        while length := int.from_bytes(receive(stream, 4), 'big'):
                            if length > 32768 or len(output) + length > 32768:
                                raise ValueError('Tool result too large')
                            output.extend(receive(stream, length))
                        status, = struct.unpack('!i', receive(stream, 4))
                        completed = True
                        if status:
                            name = next((tool for tool, code in tools.TOOL_EXIT.items() if code == status), None)
                            raise TransportError(name + '_failed' if name else 'tool_worker_failed')
                    finally:
                        timer.cancel()
                        timer.join()
            result = json.loads(output)
            if (not isinstance(result, list) or len(result) != len(batch) or
                    any(not isinstance(item, dict) or set(item) != {'tool', 'result'} or
                        item['tool'] != name or not isinstance(item['result'], str)
                        for item, (name, _) in zip(result, batch))):
                raise ValueError('Invalid managed tool result')
        finally:
            try:
                with sessions.administrative_journal(sid=sid, project=project, agent=AGENT) as journal:
                    session = scope(journal, sid, project)
                    ended = sessions.complete_channel(journal, session, output_fd, completed)
                    if ended['state'] not in ('authorized', 'starting', 'running'):
                        raise ValueError('Managed session stopped or requires recovery')
            finally:
                os.close(output_fd)
        return result


def shutdown(channel):
    try:
        channel.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def authorization_guard(journal, session):
    # Stop can still commit a durable stopping record when /run is read-only.
    # The controller atomically replaces this journal. Reading a new snapshot
    # must never wait on the registry lock held by the synchronous stopper.
    path, entry, sid = journal.path, session.entry, session.session_id
    confirmed = path.stat()

    def authorized():
        nonlocal confirmed
        latest = path.stat()
        if (not os.path.samestat(latest, confirmed) or latest.st_ctime_ns != confirmed.st_ctime_ns):
            if read_control_json(path)['records'].get(sid) != entry:
                return False
            confirmed = latest
        return True
    return authorized


class Response:
    """Bounded UI output and a cancellable transport handle. Grants always come from the controller."""
    def __init__(self, call, req):
        self.call = call
        self.req = req
        self.id = secrets.token_hex(16)
        self.lock = threading.Lock()
        self.state = 'streaming'
        self.text = ''
        self.results = []
        self.error = None
        self.finished = threading.Event()

    def view(self):
        with self.lock:
            return {'response_id': self.id, 'state': self.state, 'text': self.text, 'tools': self.results, 'error': self.error}

    def cancel(self):
        with self.lock:
            if self.state != 'streaming':
                raise ValueError('Response is no longer streaming')
            self.call.cancel()
            self.state = 'cancelled'
        if not self.finished.wait(3):
            raise ValueError('Response cleanup still pending')

    def run(self, lease, permit, authorized):
        done = threading.Event()

        def live():
            try:
                return os.path.samestat(os.fstat(lease), permit.stat()) and admin_enabled() and authorized()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return False

        def watch():
            while not done.wait(.05):
                if not live():
                    self.call.cancel()
                    return

        try:
            watcher = threading.Thread(target=watch, daemon=True)
            try:
                watcher.start()
                complete = None
                with self.call.open() as reply:
                    if reply.status != 200 or reply.content_type != 'text/event-stream':
                        raise TransportError('model_error')
                    for event in protocol.decode_chat_stream(reply.chunks):
                        if isinstance(event, protocol.TextDelta):
                            with self.lock:
                                self.text += event.text
                                if len(self.text.encode()) > 8192:
                                    self.text = ''
                                    raise TransportError('text_limit')
                        elif isinstance(event, protocol.StreamComplete):
                            complete = event
                if complete is None or complete.reason == 'length':
                    raise TransportError('incomplete_response')
                batch = tool_batch(complete, self.req['profile'])
                with self.lock:
                    if self.state == 'cancelled' or not live():
                        raise TransportError('cancelled')
                    self.state = 'executing' if batch else 'complete'
            finally:
                done.set()
                if watcher.ident is not None:
                    watcher.join()
                # Never wait for the project lock while holding the response lease.
                os.close(lease)
            if batch:
                results = invoke_tools(self.req, batch)
                with self.lock:
                    self.results = results
                    self.state = 'complete'
        except (OSError, ValueError, RuntimeError, EOFError, TransportError) as exc:
            with self.lock:
                self.error = exc.code if isinstance(exc, TransportError) else 'session_or_tool_refused'
                self.state = 'cancelled' if self.state == 'cancelled' or self.error == 'cancelled' else 'failed'
        except Exception:
            with self.lock:
                self.state, self.error = 'failed', 'model_operation_failed'
        finally:
            self.finished.set()


class LocalAI:
    def __init__(self, config):
        self.config = config
        self.responses = OrderedDict()
        self.discovery_lock = threading.Lock()
        self.last_ready = None
        self.windows_server = None
        self.launcher_id = None
        self.started_at = 0
        self.peer = None
        self.discovery = {'state': 'unknown', 'models': []}
        self.expires = 0
        self.discovering = False

    def transport(self):
        peer = self.config().get('llama_cpp')
        required = {'host', 'port'}
        if not isinstance(peer, dict) or not required <= peer.keys() <= required | CHAT_TIMEOUT_FIELDS.keys():
            raise ValueError('Configure a local llama.cpp endpoint')
        timeouts = {argument: peer[key] for key, argument in CHAT_TIMEOUT_FIELDS.items() if key in peer}
        return LocalTransport(peer['host'], peer['port'], max_response_bytes=262144, **timeouts)

    def availability(self, transport=None):
        try:
            if transport is None:
                transport = self.transport()
        except (OSError, RuntimeError, ValueError):
            return {'state': 'unknown', 'models': [], 'reason': 'unconfigured'}
        # Discovery keeps its default budgets and cache when only chat settings change.
        transport = LocalTransport(transport.host, transport.port, max_response_bytes=transport.max_response_bytes)
        with self.discovery_lock:
            if self.peer != transport:
                self.last_ready = None
                self.peer = transport
                self.expires = 0
                self.discovery = {'state': 'checking', 'models': []}
            if not self.discovering and time.monotonic() >= self.expires:
                self.discovering = True
                threading.Thread(target=self.probe, args=(transport, self.windows_server), daemon=True).start()
            return self.discovery.copy()

    def windows_control(self, operation):
        import windows_widgets_version as windows
        account = pwd.getpwnam(self.config()['dev_user'])
        return windows.windows_action(Path('/run/devstack'), account.pw_uid, account.pw_gid,
                                      windows.SCRIPT.with_name('qwen-launcher.ps1'), operation, launcher_receipt)

    def probe(self, transport, identity):
        result = {'state': 'unknown', 'models': []}
        exited = False
        try:
            try:
                result = discover(transport)
                if result['state'] == 'ready':
                    result['slots'] = slots(transport)
            except TransportError as exc:
                result = {'state': 'offline' if exc.code in ('unreachable', 'connect_timeout') else 'unknown',
                          'models': [], 'reason': exc.code}
            # Only check an outstanding Windows launch after a failed HTTP read.
            # Never run Interop on the request thread or while holding the cache lock.
            if (identity and (transport.host, transport.port) == ('127.0.0.1', 9931)
                    and result['state'] in ('offline', 'unknown')):
                status = self.windows_control('Test-DevStackLlamaExit')['status']
                if status == 'exited':
                    exited = True
                    result = {'state': 'offline', 'models': []}
                elif status == 'occupied' and result['state'] == 'offline':
                    result = {'state': 'unknown', 'models': [], 'reason': 'windows_busy'}
        finally:
            with self.discovery_lock:
                if transport == self.peer and identity == self.windows_server:
                    if exited:
                        self.windows_server = self.launcher_id = None
                        self.started_at = 0
                    if result['state'] == 'ready':
                        self.last_ready = int(time.time())
                        self.started_at = 0
                    self.discovery = result
                    self.expires = time.monotonic() + 2
                self.discovering = False

    def qwen(self, data):
        if not data:
            return self.server_control(data)
        try:
            with qwen_lock():
                return self.server_control(data)
        except BlockingIOError:
            raise ValueError('Trwa wykonanie Process lub zmiana stanu serwera.') from None

    def server_control(self, data):
        import windows_widgets_version as windows
        if data:
            if not admin_enabled():
                raise ValueError('Wymagane logowanie administratora.')
            if data.get('action') in ('add', 'remove'):
                return launchers.change(data)
            if not (data == {'action': 'stop'} or set(data) == {'action', 'id'} and data['action'] == 'start'):
                raise ValueError('Nieprawidłowa operacja llama.cpp.')
        status = self.availability()
        script = windows.SCRIPT.with_name('qwen-launcher.ps1')
        try:
            peer = self.transport()
            supported = (peer.host, peer.port) == ('127.0.0.1', 9931) and windows.POWERSHELL.is_file() and script.is_file()
        except (ValueError, OSError):
            supported = False
        loading = self.started_at and time.monotonic() - self.started_at < 120
        if not data:
            if loading and (status.get('state') == 'offline' or status.get('reason') == 'windows_busy'):
                status['state'] = 'loading'
            status['models'] = [launchers.model_id(name) for name in status['models']]
            status['last_ready'] = self.last_ready
            status['can_start'] = bool(supported and status['state'] == 'offline' and not loading)
            status['can_stop'] = bool(supported and self.windows_server and status.get('slots') == {'busy': 0, 'total': 1})
            status['launcher_id'] = self.launcher_id if loading or status['state'] != 'offline' else None
            try:
                status.update(launchers.inventory())
            except (OSError, ValueError):
                status.update(catalog_error=True, launchers=[], candidates=[])
            return status
        if not supported or not admin_enabled():
            raise ValueError('Niedostępny launcher Windows.')
        starting = data['action'] == 'start'
        if starting:
            if loading or status['state'] != 'offline':
                raise ValueError('Nie potwierdzono wyłączenia modelu.')
            operation = launchers.start_operation(data['id'])
        else:
            if not self.windows_server or slots(peer) != {'busy': 0, 'total': 1}:
                raise ValueError('Brak potwierdzenia wolnego slotu lub tożsamości serwera.')
            operation = 'Stop-DevStackQwen %d %d' % self.windows_server
        result = self.windows_control(operation)
        # A large Windows mapping may drain after WaitForExit's deadline.
        # Observe once, never repeat Kill or adopt a replacement process.
        if (not starting and result['status'] == 'unavailable'
                and self.windows_control('Test-DevStackLlamaExit')['status'] == 'exited'):
            result = {'status': 'stopped'}
        if result['status'] != ('started' if starting else 'stopped'):
            raise ValueError('Nie potwierdzono zmiany stanu serwera w Windows.')
        with self.discovery_lock:
            self.windows_server = result.get('identity')
            self.launcher_id = data.get('id')
            self.started_at = time.monotonic() if starting else 0
            self.discovery = {'state': 'checking', 'models': []}
            self.expires = 0
        return {'state': result['status']}

    def snapshot(self, data):
        fields(data)
        projects, receipts = [], []
        installed = installed_developer_services()
        with sessions.registry_lock():
            registry = read_control_json(REGISTRY)
            journal = sessions.Journal()
            for slug, item in registry.items():
                if not isinstance(item, dict) or not item.get('project_id'):
                    continue
                project = item['project_id']
                eligible = item.get('isolation_id') == project and ready_laravel_checkout(item)
                projects.append({'id': project, 'name': slug, 'eligible': eligible,
                                 'developer_available': installed is not None,
                                 'available_services': project_services(installed or [], item.get('local_mail') is True)})
            for sid, entry in journal.hot.items():
                if (entry['request']['agent_id'] in MANAGED_AGENTS and
                        entry['request']['profile'] in sessions.AGENT_PROFILES):
                    row = sessions.result(entry)
                    if row['state'] in ('authorized', 'starting', 'running') and not sessions.permitted(
                            sessions.DurableSession(journal.base, sid, entry)):
                        row = {**row, 'state': 'stopping'}
                    if row['state'] in ('authorized', 'starting', 'running'):
                        row['services'] = grant_services(row['profile'], entry['binding'].get('services'))
                    receipts.append(row)
        return {'agent': AGENT, 'agents': [{'id': agent, 'name': name} for agent, name in MANAGED_AGENTS.items()],
                'availability': self.availability(), 'projects': projects,
                'sessions': receipts, 'admin': admin_enabled()}

    def profile(self, data):
        fields({key: value for key, value in data.items() if key not in ('agent', 'services')},
               'project', 'profile', 'generation', 'previous')
        agent = managed_agent(data)
        project, profile = sessions.identifier(data['project']), data['profile']
        if 'services' in data and (profile != 'developer' or data['services'] is None):
            raise ValueError('Services require a Developer assignment')
        services = data.get('services')
        generation = sessions.identifier(data['generation'])
        previous = data['previous']
        if previous is not None:
            sessions.identifier(previous)
        with sessions.administrative_journal(project=project, agent=agent) as journal:
            current = next((row['request']['session_id'] for row in journal.hot.values()
                            if row['request']['project_id'] == project and row['request']['agent_id'] == agent
                            and row['state'] not in sessions.TERMINAL), None)
            if profile in sessions.AGENT_PROFILES:
                old = journal.generation(generation)
                if old is not None:
                    if profile == 'developer' and services is None and old['binding'] is not None:
                        services = grant_services(profile, old['binding'].get('services'))
                    replay = sessions.start(journal, project, generation, agent, profile=profile, services=services)
                    if replay['state'] not in ('authorized', 'starting', 'running'):
                        raise ValueError('This assignment request has already ended')
                    return replay
            if current != previous:
                raise ValueError('Assignment changed. Refresh the panel.')
            if profile == 'none':
                if current is None:
                    registered(None, project_id=project)
                with sessions.replacement(journal, project, agent) as receipt:
                    return receipt
            if profile not in sessions.AGENT_PROFILES:
                raise ValueError('Unknown access profile')
            spec, _, _ = registered(None, project_id=project)
            if profile == 'developer':
                installed = installed_developer_services()
                if installed is None:
                    raise ValueError('Developer workspace is unavailable. Check the DevStack Tools publication.')
                available = project_services(installed, spec['settings']['local_mail'])
                services = available if services is None else grant_services(profile, services)
                if any(service not in available for service in services):
                    raise ValueError('Selected Developer service is unavailable. Refresh the panel.')
            receipt = sessions.start(journal, project, generation, agent, profile=profile, services=services)
            if receipt['state'] != 'authorized':
                raise ValueError('Project authorization failed')
            return receipt

    def stop(self, data):
        fields({key: value for key, value in data.items() if key != 'agent'}, 'project', 'session')
        agent = managed_agent(data)
        project, sid = sessions.identifier(data['project']), sessions.identifier(data['session'])
        with sessions.administrative_journal(sid=sid, project=project, agent=agent) as journal:
            session = scope(journal, sid, project, agent)
            result = sessions.stop(journal, session)
            if result['state'] not in sessions.TERMINAL:
                raise ValueError('Session cleanup requires recovery')
            return result

    def response(self, data):
        fields(data, 'project', 'session')
        response = self.responses.get(sessions.identifier(data['session']))
        if response is None:
            return {'response_id': None, 'state': 'idle', 'text': '', 'tools': [], 'error': None}
        if response.req['project_id'] != data['project']:
            raise ValueError('Wrong response scope')
        return response.view()

    def cancel(self, data):
        fields(data, 'project', 'session', 'response')
        project, sid = sessions.identifier(data['project']), sessions.identifier(data['session'])
        target = sessions.identifier(data['response'])
        response = self.responses.get(sid)
        if response is None or response.req['project_id'] != project or response.id != target:
            raise ValueError('Selected response is no longer active')
        # Cancel only the observed transport. Reading its active grant must
        # never enter administrative withdrawal or repair a journal.
        with sessions.registry_lock():
            entry = read_control_json(sessions.SESSION_STATE / 'journal.json')['records'].get(sid)
            sessions.validate_record(sid, entry)
            live = sessions.DurableSession(sessions.SESSION_STATE, sid, entry)
            if live.request() != response.req or entry['state'] != 'authorized' or not sessions.permitted(live):
                raise ValueError('Response grant changed')
        response.cancel()
        return response.view()

    def chat(self, data):
        fields(data, 'project', 'session', 'model', 'prompt')
        project, sid = sessions.identifier(data['project']), sessions.identifier(data['session'])
        prompt, model = data['prompt'], data['model']
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 8192:
            raise ValueError('Expected a bounded nonempty prompt')
        transport = self.transport()
        availability = self.availability(transport)
        if availability['state'] != 'ready' or model not in availability['models']:
            raise ValueError('Selected model is unavailable')
        old = self.responses.get(sid)
        if old and not old.finished.is_set():
            raise ValueError('A response is already active for this session')
        retired = None
        if not old and len(self.responses) >= 16:
            retired = next((key for key, response in self.responses.items() if response.finished.is_set()), None)
            if retired is None:
                raise ValueError('Local model response capacity reached')
        with sessions.administrative_journal(sid=sid, project=project, agent=AGENT) as journal:
            session = scope(journal, sid, project)
            if sessions.refresh(journal, session)['state'] != 'authorized':
                raise ValueError('Local agent requires an authorized session')
            req = session.request()
            permit = sessions.permit_path(project, AGENT)
            lease = sessions.private_file(permit, sessions.MAX_JOURNAL)
            try:
                fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if not sessions.permitted(session) or not os.path.samestat(os.fstat(lease), permit.stat()):
                    raise ValueError('Agent permission withdrawn')
                body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}], 'stream': True,
                        'n': 1, 'tools': tools.definitions(req['profile'], grant_services(
                            req['profile'], session.entry['binding'].get('services')))}
                response = Response(transport.chat(json.dumps(body).encode()), req)
                allowed = authorization_guard(journal, session)
                threading.Thread(target=response.run, args=(lease, permit, allowed), daemon=True).start()
            except BaseException:
                os.close(lease)
                raise
            if retired is not None:
                del self.responses[retired]
            self.responses[sid] = response
            self.responses.move_to_end(sid)
        return {'state': 'accepted', 'session': sid, 'response_id': response.id}
