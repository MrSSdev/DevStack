import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
from llama_cpp_protocol import (
    Discovery,
    Finish,
    ProtocolError,
    StreamComplete,
    TextDelta,
    ToolCall,
    ToolCallDelta,
    decode_chat_stream,
    decode_health,
    decode_models,
)


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


# Synthetic records transcribed from the pinned server README and serializers.
LOADING = b'{"error":{"code":503,"message":"Loading model","type":"unavailable_error"}}'
MODEL = {
    'id': 'fixture.gguf',
    'object': 'model',
    'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']},
    'created': 1735142223,
    'owned_by': 'llamacpp',
    'meta': {'n_vocab': 128256, 'n_ctx_train': 131072},
}
CHUNK_FIELDS = {
    'id': 'chatcmpl-fixture',
    'object': 'chat.completion.chunk',
    'model': 'fixture.gguf',
    'created': 1757141666,
    'system_fingerprint': 'b12584-8e7862411',
}
DONE = b'data: [DONE]\n\n'


def sse(value):
    return b'data: ' + json_bytes(value) + b'\n\n'


def chat(delta, reason=None, index=0, **fields):
    chunk = dict(CHUNK_FIELDS, **fields)
    chunk['choices'] = [{'index': index, 'delta': delta, 'finish_reason': reason}]
    return sse(chunk)


def models(*entries):
    return json_bytes({'object': 'list', 'data': entries})


def tool(index=0, *, call_id=None, name=None, arguments=None):
    delta = {'index': index}
    if call_id is not None:
        delta.update(id=call_id, type='function')
    function = {}
    if name is not None:
        function['name'] = name
    if arguments is not None:
        function['arguments'] = arguments
    if function:
        delta['function'] = function
    return delta


def tools(*calls):
    return chat({'tool_calls': calls})


class DiscoveryTests(unittest.TestCase):
    def test_health_and_loading_from_both_endpoints(self):
        self.assertEqual(decode_health(200, b'{"status":"ok"}'), Discovery('ready'))
        for decoder in (decode_health, decode_models):
            with self.subTest(decoder=decoder):
                self.assertEqual(decoder(503, LOADING), Discovery('loading'))
                self.assertEqual(decoder(502, b'{}'), Discovery('unknown', issue='http_error'))

    def test_model_discovery_preserves_ids_and_allows_nullable_meta(self):
        first = dict(MODEL, id='../models/fixture.gguf')
        second = dict(MODEL, id='fixture-alias', meta=None)
        direct = dict(json.loads(models(first)), models=[{'name': first['id']}])
        self.assertEqual(decode_models(200, json_bytes(direct)),
                         Discovery('ready', ('../models/fixture.gguf',)))
        self.assertEqual(decode_models(200, models(second)), Discovery('ready', ('fixture-alias',)))
        self.assertEqual(decode_models(200, models(first, second)),
                         Discovery('ready', ('../models/fixture.gguf', 'fixture-alias')))

    def test_errors_and_inconsistent_status(self):
        unavailable = b'{"error":{"code":503,"message":"Other","type":"unavailable_error"}}'
        auth = b'{"error":{"code":401,"message":"Invalid API Key","type":"authentication_error"}}'
        self.assertEqual(decode_health(503, unavailable), Discovery('unknown', issue='server_error'))
        self.assertEqual(decode_models(401, auth), Discovery('unknown', issue='server_error'))
        self.assertEqual(decode_health(503, b'{"status":"ok"}'),
                         Discovery('unknown', issue='http_error'))
        self.assertEqual(decode_health(200, LOADING), Discovery('unknown', issue='invalid_payload'))
        self.assertEqual(decode_health(503, b'<html>unavailable</html>'),
                         Discovery('unknown', issue='invalid_payload'))

    def test_empty_ambiguous_and_invalid_discovery_have_distinct_results(self):
        self.assertEqual(decode_models(200, models()), Discovery('unknown', issue='empty_models'))
        for decoder, body in (
            (decode_models, models(MODEL, MODEL)),
            (decode_models, b'{"object":"list","data":[],"error":null}'),
            (decode_health, b'{"status":"ok","error":null}'),
            (decode_health, b'{"status":"idle","status":"ok"}'),
        ):
            with self.subTest(body=body):
                self.assertEqual(decoder(200, body), Discovery('unknown', issue='ambiguous_payload'))

        for body in (b'[]', b'{"status":true}', b'{"status":"ok", "extra":NaN}',
                     b'{"status":"\xff"}', b'x' * (256 * 1024 + 1)):
            with self.subTest(sample=body[:40]):
                self.assertEqual(decode_health(200, body),
                                 Discovery('unknown', issue='invalid_payload'))

        for entry in (None, {'id': 'fixture'}, dict(MODEL, id='  '), dict(MODEL, id=True),
                      dict(MODEL, meta=1)):
            with self.subTest(entry=entry):
                self.assertEqual(decode_models(200, models(entry)),
                                 Discovery('unknown', issue='invalid_payload'))
        self.assertEqual(decode_models(200, b'{"object":"list","data":[{"object":"model",'
                                            b'"id":"\\ud800"}]}'),
                         Discovery('unknown', issue='invalid_payload'))


class StreamTests(unittest.TestCase):
    def test_documented_text_and_usage_shapes_at_every_split(self):
        wire = (
            b'\xef\xbb\xbf:\n\n'
            + chat({'role': 'assistant', 'content': None})
            + chat({'reasoning_content': 'ignored private reasoning'})
            + chat({'content': 'Zażółć 🌦'})
            + chat({'content': ' i dalej'})
            + chat({}, 'stop')
            + sse(dict(CHUNK_FIELDS, choices=[],
                       usage={'prompt_tokens': 44, 'completion_tokens': 48, 'total_tokens': 92},
                       timings={'cache_n': 0, 'predicted_n': 48}))
            + DONE
        ).replace(b'\n', b'\r\n')
        expected = [TextDelta('Zażółć 🌦'), TextDelta(' i dalej'), Finish('stop'),
                    StreamComplete('stop')]
        self.assertEqual(list(decode_chat_stream(bytes([byte]) for byte in wire)), expected)
        for offset in range(len(wire) + 1):
            with self.subTest(offset=offset):
                self.assertEqual(list(decode_chat_stream([wire[:offset], b'', wire[offset:]])),
                                 expected)

    def test_multiline_data_lone_cr_and_comment_only_records(self):
        line = chat({'content': 'a\u2028b'}).replace(b', "object": ', b',\rdata: "object": ', 1)
        wire = b': ping\r\r' + line + chat({}, 'stop').replace(b'\n', b'\r') + DONE
        self.assertEqual(list(decode_chat_stream([wire])),
                         [TextDelta('a\u2028b'), Finish('stop'), StreamComplete('stop')])

    def test_final_sse_event_type_wins_at_dispatch(self):
        for final_type in (b'event: message\n', b'event:\n'):
            with self.subTest(final_type=final_type):
                record = b'event: custom\n' + chat({'content': 'hello'})[:-1]
                wire = record + final_type + b'\n' + chat({}, 'stop') + DONE
                self.assertEqual(list(decode_chat_stream([wire])),
                                 [TextDelta('hello'), Finish('stop'), StreamComplete('stop')])

    def test_sse_discards_and_resets_named_records_without_data(self):
        wire = b'event: heartbeat\r\n\r\n' + chat({'content': 'hello'})
        wire += chat({}, 'stop') + b'event: heartbeat\n\n' + DONE
        self.assertEqual(list(decode_chat_stream(bytes([byte]) for byte in wire)),
                         [TextDelta('hello'), Finish('stop'), StreamComplete('stop')])

    def test_unsupported_sse_event_with_data_is_rejected_at_dispatch(self):
        for data in (chat({'content': 'hello'})[:-1], b'data:\n'):
            with self.subTest(data=data):
                record = b'event: message\n' + data + b'event: custom\n'
                with self.assertRaisesRegex(ProtocolError, 'premature EOF in SSE record'):
                    next(decode_chat_stream([record]))
                with self.assertRaisesRegex(ProtocolError, 'unexpected SSE event type'):
                    next(decode_chat_stream([record, b'\n']))

    def test_interleaved_tool_deltas_and_utf8_arguments(self):
        wire = (
            tools(tool(1, call_id='call_b', name='describe', arguments='{"day":'))
            + tools(tool(0, call_id='call_a', name='look_up'))
            + tools(tool(0, arguments='{"place":"Łódź'))
            + tools(tool(1, arguments='2}'), tool(0, arguments='"}'))
            + chat({}, 'tool_calls') + DONE
        )
        expected = [
            ToolCallDelta(1, 'call_b', 'describe', '{"day":'),
            ToolCallDelta(0, 'call_a', 'look_up'),
            ToolCallDelta(0, arguments='{"place":"Łódź'),
            ToolCallDelta(1, arguments='2}'),
            ToolCallDelta(0, arguments='"}'),
            Finish('tool_calls'),
            StreamComplete('tool_calls', (
                ToolCall(0, 'call_a', 'look_up', '{"place":"Łódź"}'),
                ToolCall(1, 'call_b', 'describe', '{"day":2}'),
            )),
        ]
        self.assertEqual(list(decode_chat_stream(wire[i:i + 7] for i in range(0, len(wire), 7))),
                         expected)

    def test_missing_tool_indices_are_rejected_at_completion(self):
        for indices in ((1,), (0, 2)):
            for reason in ('tool_calls', 'length'):
                with self.subTest(indices=indices, reason=reason):
                    deltas = tools(*(tool(index, call_id=f'call_{index}', name='look_up',
                                          arguments='{}') for index in indices))
                    stream = decode_chat_stream([deltas, chat({}, reason), DONE])
                    for index in indices:
                        self.assertEqual(next(stream).index, index)
                    self.assertEqual(next(stream), Finish(reason))
                    with self.assertRaisesRegex(ProtocolError, 'tool call indices'):
                        next(stream)

    def test_length_finish_never_exposes_assembled_tool_calls(self):
        wire = tools(tool(call_id='call_a', name='look_up', arguments='{"place":'))
        wire += chat({}, 'length') + DONE
        self.assertEqual(list(decode_chat_stream([wire]))[-2:],
                         [Finish('length'), StreamComplete('length')])

    def test_finish_is_provisional_until_done_and_clean_eof(self):
        valid = chat({'content': 'begin'}) + chat({}, 'stop') + DONE
        for offset in range(len(valid)):
            with self.subTest(offset=offset), self.assertRaises(ProtocolError):
                list(decode_chat_stream([valid[:offset]]))
        for tail in (DONE, chat({'content': 'late'}), b'data: {', b'\xff\n'):
            with self.subTest(tail=tail), self.assertRaises(ProtocolError):
                list(decode_chat_stream([valid, tail]))
        stream = decode_chat_stream([chat({'content': 'begin'}), chat({}, 'stop')])
        self.assertEqual(next(stream), TextDelta('begin'))
        self.assertEqual(next(stream), Finish('stop'))
        with self.assertRaises(ProtocolError):
            next(stream)

    def test_malformed_records_never_yield_a_complete_event(self):
        metadata = sse(dict(CHUNK_FIELDS, choices=[], usage={'total_tokens': 3}))
        for record in (
            b'data: {bad json}\n\n',
            b'data: {"x":"\xff"}\n\n',
            b'data: {"choices":[],"choices":[]}\n\n',
            b'data: {"x":Infinity}\n\n',
            b'event: error\ndata: {}\n\n',
            sse({'error': {'code': 500, 'message': 'not copied', 'type': 'server_error'}}),
            sse({'object': 'chat.completion', 'choices': []}),
            metadata,
            chat({}, 'cancelled'),
            chat({'content': 42}),
            chat({'role': 'user'}),
            chat({}, index=True),
            chat({}, index=1),
            b'data: [DONE]\n\n',
        ):
            with self.subTest(record=record), self.assertRaises(ProtocolError):
                list(decode_chat_stream([record, chat({}, 'stop'), DONE]))

        for late in (chat({}, 'stop'), metadata + metadata, sse(dict(CHUNK_FIELDS, choices=[])),
                     chat({}, id='another')):
            with self.subTest(late=late), self.assertRaises(ProtocolError):
                list(decode_chat_stream([chat({}, 'stop'), late, DONE]))

    def test_malformed_tool_calls_and_incomplete_arguments(self):
        invalid = (
            {'index': 0, 'type': 'other', 'function': {}},
            {'index': True, 'function': {}},
            {'index': 0, 'id': None},
            {'index': 0, 'function': []},
            {'index': 0, 'function': {'arguments': {}}},
            tool(call_id='call_a', name='look_up', arguments='{"place":'),
            tool(call_id='call_a', name='look_up', arguments='[]'),
            tool(call_id='call_a', name='look_up', arguments='{"x":1,"x":2}'),
            tool(name='look_up', arguments='{}'),
            tool(call_id='call_a', arguments='{}'),
        )
        for call in invalid:
            with self.subTest(call=call), self.assertRaises(ProtocolError):
                list(decode_chat_stream([tools(call), chat({}, 'tool_calls'), DONE]))

        call = tool(call_id='call_a', name='look_up', arguments='{}')
        for second, reason in (
            (tools(tool(call_id='another')), 'tool_calls'),
            (tools(tool(name='another')), 'tool_calls'),
            (tools(tool(1, call_id='call_a', name='describe', arguments='{}')), 'tool_calls'),
            (b'', 'stop'),
        ):
            with self.subTest(second=second, reason=reason), self.assertRaises(ProtocolError):
                list(decode_chat_stream([tools(call), second, chat({}, reason), DONE]))
        with self.assertRaises(ProtocolError):
            list(decode_chat_stream([chat({}, 'tool_calls'), DONE]))

    def test_limits_on_partial_lines_records_and_tool_data(self):
        for wire, message in (
            (b'x' * (256 * 1024 + 1), 'line exceeds'),
            ((b'data: ' + b'x' * (128 * 1024) + b'\n') * 2 + b'\n', 'record exceeds'),
            (tools(tool(16, call_id='call_a')), 'call index'),
            (tools(*(tool(i) for i in range(17))), 'call deltas'),
            (tools(tool(call_id='é' * 129)), 'tool ID or name'),
            (tools(tool(arguments='é' * (32 * 1024))) + tools(tool(arguments='!')),
             'arguments exceed'),
            (b''.join(tools(tool(i, arguments='x' * (64 * 1024))) for i in range(5)),
             'arguments exceed'),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ProtocolError, message):
                list(decode_chat_stream([wire[:100], wire[100:]]))

    def test_iterator_yields_text_before_reading_more_chunks(self):
        def input_chunks():
            yield chat({'content': 'early'})
            self.fail('decoder read ahead before yielding text')

        self.assertEqual(next(decode_chat_stream(input_chunks())), TextDelta('early'))

    def test_input_iterator_failure_is_propagated_even_after_done(self):
        def input_chunks():
            yield chat({}, 'stop') + DONE
            raise OSError('body read failed')

        stream = decode_chat_stream(input_chunks())
        self.assertEqual(next(stream), Finish('stop'))
        with self.assertRaises(OSError):
            next(stream)


if __name__ == '__main__':
    unittest.main()
