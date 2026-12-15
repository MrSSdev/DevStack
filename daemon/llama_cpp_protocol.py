"""Pure decoding for the llama.cpp b12584 discovery and chat streaming APIs."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
import json
import re
from typing import Literal

_MAX_BODY_BYTES = 256 * 1024
_MAX_SSE_BYTES = 256 * 1024
_MAX_TOOL_CALLS = 16
_MAX_TOOL_LABEL_BYTES = 256
_MAX_TOOL_ARGUMENT_BYTES = 64 * 1024
_MAX_TOTAL_TOOL_ARGUMENT_BYTES = 256 * 1024
_LINE_END = re.compile(rb'[\r\n]')

DiscoveryStatus = Literal['ready', 'loading', 'unknown', 'offline']
DiscoveryIssue = Literal[
    'invalid_payload', 'ambiguous_payload', 'server_error', 'http_error', 'empty_models'
]
FinishReason = Literal['stop', 'length', 'tool_calls']


@dataclass(frozen=True)
class Discovery:
    status: DiscoveryStatus
    model_ids: tuple[str, ...] = ()
    issue: DiscoveryIssue | None = None


class ProtocolError(ValueError):
    """The byte stream could not be decoded as a complete chat response."""


class _DuplicateKey(ProtocolError):
    pass


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey('duplicate JSON field')
        result[key] = value
    return result


def _reject_json_constant(_):
    raise ProtocolError('invalid JSON constant')


def _json_object(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_unique_object,
                           parse_constant=_reject_json_constant)
    except ProtocolError:
        raise
    except (ValueError, RecursionError):
        raise ProtocolError('invalid JSON') from None
    if not isinstance(value, dict):
        raise ProtocolError('expected a JSON object')
    return value


def _decode_utf8(data: bytes | bytearray) -> str:
    try:
        return data.decode('utf-8')
    except UnicodeError:
        raise ProtocolError('invalid UTF-8') from None


def _encode_utf8(text: str) -> bytes:
    try:
        return text.encode('utf-8')
    except UnicodeError:
        raise ProtocolError('invalid Unicode string') from None


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _response(status_code: int, body: bytes, success_fields: set[str]) -> Discovery | dict:
    if type(status_code) is not int or not 100 <= status_code <= 599:
        return Discovery('unknown', issue='invalid_payload')
    if len(body) > _MAX_BODY_BYTES:
        return Discovery('unknown', issue='invalid_payload')
    try:
        value = _json_object(_decode_utf8(body))
    except _DuplicateKey:
        return Discovery('unknown', issue='ambiguous_payload')
    except ProtocolError:
        return Discovery('unknown', issue='invalid_payload')

    if 'error' in value:
        if success_fields.intersection(value):
            return Discovery('unknown', issue='ambiguous_payload')
        error = value['error']
        if (not isinstance(error, dict) or type(error.get('code')) is not int
                or error['code'] != status_code or not _identifier(error.get('type'))
                or not isinstance(error.get('message'), str)):
            return Discovery('unknown', issue='invalid_payload')
        if (status_code == 503 and error['type'] == 'unavailable_error'
                and error['message'] == 'Loading model'):
            return Discovery('loading')
        return Discovery('unknown', issue='server_error')
    if status_code != 200:
        return Discovery('unknown', issue='http_error')
    return value


def decode_health(status_code: int, body: bytes) -> Discovery:
    """Decode the response to GET /health or /v1/health."""
    response = _response(status_code, body, {'status'})
    if isinstance(response, Discovery):
        return response
    if response.get('status') == 'ok':
        return Discovery('ready')
    return Discovery('unknown', issue='invalid_payload')


def decode_slots(status_code: int, body: bytes):
    """Return only the confirmed occupancy, never slot prompts or generated text."""
    if status_code != 200:
        return None
    try:
        rows = json.loads(_decode_utf8(body), object_pairs_hook=_unique_object, parse_constant=_reject_json_constant)
        if (not isinstance(rows, list) or not 1 <= len(rows) <= 64
                or any(not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] < 0
                       or type(row.get('is_processing')) is not bool for row in rows)
                or len({row['id'] for row in rows}) != len(rows)):
            return None
        return {'total': len(rows), 'busy': sum(row['is_processing'] for row in rows)}
    except (ValueError, RecursionError):
        return None


def decode_models(status_code: int, body: bytes) -> Discovery:
    """Decode the OpenAI-style list from GET /v1/models."""
    response = _response(status_code, body, {'object', 'data', 'models'})
    if isinstance(response, Discovery):
        return response
    models = response.get('data')
    if response.get('object') != 'list' or not isinstance(models, list):
        return Discovery('unknown', issue='invalid_payload')
    if not models:
        return Discovery('unknown', issue='empty_models')

    model_ids = []
    for model in models:
        if (not isinstance(model, dict) or model.get('object') != 'model'
                or not _identifier(model.get('id'))
                or (model.get('meta') is not None and not isinstance(model['meta'], dict))):
            return Discovery('unknown', issue='invalid_payload')
        try:
            _encode_utf8(model['id'])
        except ProtocolError:
            return Discovery('unknown', issue='invalid_payload')
        model_ids.append(model['id'])
    if len(set(model_ids)) != len(model_ids):
        return Discovery('unknown', issue='ambiguous_payload')
    return Discovery('ready', tuple(model_ids))


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCallDelta:
    index: int
    id: str | None = None
    name: str | None = None
    arguments: str | None = None


@dataclass(frozen=True)
class Finish:
    reason: FinishReason


@dataclass(frozen=True)
class ToolCall:
    index: int
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class StreamComplete:
    reason: FinishReason
    tool_calls: tuple[ToolCall, ...] = ()


StreamEvent = TextDelta | ToolCallDelta | Finish | StreamComplete


def _sse_lines(chunks: Iterable[bytes]) -> Iterator[tuple[str, int]]:
    # A UTF-8 code point cannot include CR or LF bytes. Decode only complete lines.
    pending = bytearray()
    skip_lf = False
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise TypeError('chat stream chunks must be bytes')
        start = 0
        view = memoryview(chunk)
        for match in _LINE_END.finditer(chunk):
            end = match.start()
            if end != start or not (skip_lf and chunk[end] == 10):
                if len(pending) + end - start > _MAX_SSE_BYTES:
                    raise ProtocolError('SSE line exceeds byte limit')
                pending.extend(view[start:end])
                yield _decode_utf8(pending), len(pending)
                pending.clear()
            skip_lf = chunk[end] == 13
            start = end + 1
        if start < len(chunk):
            if len(pending) + len(chunk) - start > _MAX_SSE_BYTES:
                raise ProtocolError('SSE line exceeds byte limit')
            pending.extend(view[start:])
            skip_lf = False
    if pending:
        raise ProtocolError('premature EOF in SSE line')


def _sse_data(chunks: Iterable[bytes]) -> Iterator[str]:
    data = []
    data_bytes = 0
    event_type = ''
    for index, (line, line_bytes) in enumerate(_sse_lines(chunks)):
        if index == 0:
            line = line.removeprefix('\ufeff')
        if not line:
            if data:
                if event_type not in ('', 'message'):
                    raise ProtocolError('unexpected SSE event type')
                yield '\n'.join(data)
                data.clear()
                data_bytes = 0
            event_type = ''
            continue
        field_name, _, value = line.partition(':')
        value = value.removeprefix(' ')
        if field_name == 'event':
            event_type = value
        elif field_name == 'data':
            data_bytes += line_bytes + 1
            if data_bytes > _MAX_SSE_BYTES:
                raise ProtocolError('SSE record exceeds byte limit')
            data.append(value)
    if data:
        raise ProtocolError('premature EOF in SSE record')


@dataclass
class _PendingToolCall:
    id: str | None = None
    name: str | None = None
    arguments: bytearray = field(default_factory=bytearray)


def _optional_string(value: dict, key: str) -> str | None:
    if key not in value:
        return None
    text = value[key]
    if not isinstance(text, str):
        raise ProtocolError('expected a string in chat delta')
    return text


def _tool_label(old: str | None, new: str | None) -> str | None:
    if new is None:
        return old
    if not _identifier(new) or len(_encode_utf8(new)) > _MAX_TOOL_LABEL_BYTES:
        raise ProtocolError('invalid tool ID or name')
    if old is not None and old != new:
        raise ProtocolError('conflicting tool ID or name')
    return new


class _ToolCalls:
    def __init__(self):
        self.pending: dict[int, _PendingToolCall] = {}
        self.argument_bytes = 0

    def add(self, tool_calls: object) -> Iterator[ToolCallDelta]:
        if not isinstance(tool_calls, list) or len(tool_calls) > _MAX_TOOL_CALLS:
            raise ProtocolError('invalid tool call deltas')
        for value in tool_calls:
            yield self._add_delta(value)

    def _add_delta(self, value: object) -> ToolCallDelta:
        if not isinstance(value, dict):
            raise ProtocolError('invalid tool call delta')
        index = value.get('index')
        if type(index) is not int or not 0 <= index < _MAX_TOOL_CALLS:
            raise ProtocolError('invalid tool call index')
        if value.get('type', 'function') != 'function':
            raise ProtocolError('unsupported tool call type')
        function = value.get('function', {})
        if not isinstance(function, dict):
            raise ProtocolError('invalid tool function delta')

        call_id = _optional_string(value, 'id')
        name = _optional_string(function, 'name')
        arguments = _optional_string(function, 'arguments')
        call = self.pending.setdefault(index, _PendingToolCall())
        call.id = _tool_label(call.id, call_id)
        call.name = _tool_label(call.name, name)
        if arguments:
            fragment = _encode_utf8(arguments)
            if (len(call.arguments) + len(fragment) > _MAX_TOOL_ARGUMENT_BYTES
                    or self.argument_bytes + len(fragment) > _MAX_TOTAL_TOOL_ARGUMENT_BYTES):
                raise ProtocolError('tool arguments exceed byte limit')
            call.arguments.extend(fragment)
            self.argument_bytes += len(fragment)
        return ToolCallDelta(index, call_id, name, arguments)

    def complete(self, reason: FinishReason) -> tuple[ToolCall, ...]:
        indices = range(len(self.pending))
        if any(index not in self.pending for index in indices):
            raise ProtocolError('tool call indices must be contiguous from zero')
        if reason == 'length':
            return ()
        if (reason == 'tool_calls') != bool(self.pending):
            raise ProtocolError('finish reason conflicts with tool call deltas')
        calls = []
        seen_ids = set()
        for index in indices:
            call = self.pending[index]
            if call.id is None or call.name is None or call.id in seen_ids:
                raise ProtocolError('missing or duplicate tool ID or missing tool name')
            arguments = _decode_utf8(call.arguments)
            _json_object(arguments)
            calls.append(ToolCall(index, call.id, call.name, arguments))
            seen_ids.add(call.id)
        return tuple(calls)


def _chat_delta(delta: dict, tool_calls: _ToolCalls) -> Iterator[TextDelta | ToolCallDelta]:
    if delta.get('role', 'assistant') != 'assistant':
        raise ProtocolError('unexpected role in chat delta')
    reasoning = delta.get('reasoning_content')
    if reasoning is not None and not isinstance(reasoning, str):
        raise ProtocolError('invalid reasoning delta')
    content = delta.get('content')
    if content is not None:
        if not isinstance(content, str):
            raise ProtocolError('invalid text delta')
        _encode_utf8(content)
        if content:
            yield TextDelta(content)
    if 'tool_calls' in delta:
        yield from tool_calls.add(delta['tool_calls'])


def decode_chat_stream(chunks: Iterable[bytes]) -> Iterator[StreamEvent]:
    """Decode one streamed chat choice. Completion requires finish, [DONE] and EOF."""
    tool_calls = _ToolCalls()
    stream_identity = None
    finish = None
    saw_metadata = saw_done = False

    for data in _sse_data(chunks):
        if saw_done:
            raise ProtocolError('unexpected data after [DONE]')
        if data == '[DONE]':
            if finish is None:
                raise ProtocolError('[DONE] before finish reason')
            saw_done = True
            continue

        chunk = _json_object(data)
        if 'error' in chunk:
            raise ProtocolError('server returned an error in the chat stream')
        identity = (chunk.get('id'), chunk.get('model'))
        choices = chunk.get('choices')
        if (chunk.get('object') != 'chat.completion.chunk'
                or not all(_identifier(item) for item in identity)
                or not isinstance(choices, list)):
            raise ProtocolError('invalid chat completion chunk')
        if stream_identity is not None and identity != stream_identity:
            raise ProtocolError('chat completion ID or model changed')
        stream_identity = identity

        if not choices:
            metadata = [chunk[key] for key in ('usage', 'timings') if key in chunk]
            if (finish is None or saw_metadata or not metadata
                    or not all(isinstance(item, dict) for item in metadata)):
                raise ProtocolError('unexpected empty chat choices')
            saw_metadata = True
            continue
        if finish is not None or len(choices) != 1:
            raise ProtocolError('unexpected chat choice count or data after finish')

        choice = choices[0]
        if (not isinstance(choice, dict) or type(choice.get('index')) is not int
                or choice['index'] != 0 or not isinstance(choice.get('delta'), dict)
                or 'finish_reason' not in choice):
            raise ProtocolError('invalid chat completion choice')
        reason = choice['finish_reason']
        if reason is not None and reason not in ('stop', 'length', 'tool_calls'):
            raise ProtocolError('unexpected chat finish reason')

        yield from _chat_delta(choice['delta'], tool_calls)
        if reason is not None:
            finish = reason
            yield Finish(finish)

    if not saw_done or finish is None:
        raise ProtocolError('premature EOF before chat completion')
    yield StreamComplete(finish, tool_calls.complete(finish))
