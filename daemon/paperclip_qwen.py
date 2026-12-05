"""Private Qwen inference stage for a controller-admitted Paperclip run."""
from dataclasses import dataclass
import json
import threading

import ai_project_tools as tools
from llama_cpp_transport import TransportError
from local_ai import read_model_reply, tool_batch


@dataclass(frozen=True)
class QwenBinding:
    run_id: str
    project_id: str
    agent_id: str
    session_id: str
    generation: str
    profile: str
    services: tuple[str, ...]


def authorized_binding(journal, *, run_id, project_id, agent_id):
    """Capture the trusted mapping's protected grant while holding the registry lock."""
    from project_executor_sessions import authorized_agent_session

    session = authorized_agent_session(journal, project_id=project_id, agent_id=agent_id)
    if session is None:
        return None
    request = session.request()
    return QwenBinding(run_id, project_id, agent_id, request['session_id'], request['generation'],
                       request['profile'], tuple(session.entry['binding'].get('services', ())))


def propose(transport, *, binding, model, prompt, is_current, allowed_tools=None):
    """Return a validated tool proposal. The controller must admit dispatch atomically.

    The controller supplies the binding after checking the Paperclip identity
    and task. Neither the model prompt nor the model response supplies it.
    is_current checks the exact binding against the controller's live authority.
    It must be nonblocking, safe to call from the reader and watcher, and
    permanently reject a stopped or revoked binding.
    """
    if binding is None or not is_current(binding):
        raise TransportError('cancelled')
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 8192:
        raise ValueError('Expected a bounded nonempty prompt')
    offered = tools.definitions(binding.profile, binding.services)
    if allowed_tools is not None:
        offered = [tool for tool in offered if tool['function']['name'] in allowed_tools]
    if not offered:
        raise ValueError('No tools for the admitted project profile')
    body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}],
            'stream': True, 'n': 1, 'tools': offered}
    call = transport.chat(json.dumps(body).encode())
    finished = threading.Event()
    cancelled = threading.Event()

    def watch():
        while not finished.wait(.05):
            try:
                if is_current(binding):
                    continue
            except (OSError, ValueError):
                pass
            cancelled.set()
            call.cancel()
            return

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        text_bytes = 0

        def count_text(text):
            nonlocal text_bytes
            text_bytes += len(text.encode())
            if text_bytes > 8192:
                raise TransportError('text_limit')

        if not is_current(binding):
            raise TransportError('cancelled')
        complete = read_model_reply(call, count_text)
        batch = tool_batch(complete, binding.profile)
        allowed = {item['function']['name'] for item in offered}
        if any(name not in allowed for name, _ in batch):
            raise ValueError('Tool unavailable for the admitted services')
    finally:
        finished.set()
        watcher.join()
    if cancelled.is_set() or not is_current(binding):
        raise TransportError('cancelled')
    return batch
