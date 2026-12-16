# llama.cpp protocol decoder

`daemon/llama_cpp_protocol.py` decodes response bytes for [Qwen Process](LOCAL-AI.md#paperclip-process-adapter). The contract is pinned to llama.cpp build 12584, commit `8e7862411`. [Server README](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/README.md), [chat chunk serializer](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/server-task.cpp#L430-L489), [tool delta serializer](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/server-chat.cpp#L639-L667).

- Pass the HTTP status and UTF-8 body bytes to `decode_health` for `/health` or `decode_models` for `/v1/models`. The result records a status and, for a valid nonempty model list, the ordered model IDs. The model result describes discovery only. Use the health result separately to determine server readiness. The documented 503 loading response can come from either endpoint.
- `unknown` results distinguish invalid payloads, ambiguous payloads such as duplicate model IDs, server error envelopes, other HTTP failures with a JSON body, and empty lists. The transport can report `Discovery('offline')` when it fails to get a response.
- For a successful SSE response to `/v1/chat/completions`, pass an iterable of byte chunks to `decode_chat_stream`. Request one choice and consume its events in order. `TextDelta`, `ToolCallDelta` and `Finish` are provisional. `StreamComplete` is yielded only after a finish reason, a complete `[DONE]` record and clean body exhaustion. `ProtocolError` signals malformed or truncated wire data. Exceptions raised by the input iterator propagate to the caller.
- `StreamComplete.tool_calls` contains immutable records sorted by index on a `tool_calls` finish. Each has a stable ID and name and separate verbatim JSON object text for its arguments. A `length` finish can carry partial tool deltas and yields no assembled calls. The adapter validates tool requests and the controller enforces project access. This module treats all model output as data.
- Discovery bodies, SSE lines and retained SSE data per record are capped at 256 KiB. Each stream supports 16 indexed tool calls, with 256 UTF-8 bytes per ID or name, 64 KiB of arguments per call, and 256 KiB of arguments in total. The decoder emits text incrementally. The transport owns body read limits, deadlines and cancellation.

The unit tests feed synthetic response bytes through the same import and iterator the adapter uses. Their record shapes come from the pinned README and serializers.

```sh
python3 -m unittest discover -s tests -p test_llama_cpp_protocol.py -v
```
