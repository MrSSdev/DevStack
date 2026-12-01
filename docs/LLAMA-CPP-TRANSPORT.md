# Local llama.cpp HTTP transport

`daemon/llama_cpp_transport.py` exposes three operations on an administrator-configured
`LocalTransport(host, port)`. Supply a numeric IPv4 loopback address or unscoped
`::1` and an explicit TCP port. Each call connects directly to that address over
HTTP/1.1. There is no URL, proxy, credential, custom-header or redirect option.

| Operation | Request |
| --- | --- |
| `health()` | `GET /health` |
| `models()` | `GET /v1/models` |
| `chat(body)` | `POST /v1/chat/completions` with a UTF-8 JSON object supplied as bytes |

From the repository root, start `python3 tests/fixtures/llama_cpp/server.py`.
In another terminal, set `FIXTURE_PORT` to the port it printed and run this example.

```sh
PYTHONPATH=daemon python3 - "$FIXTURE_PORT" <<'PY'
import sys
from llama_cpp_transport import LocalTransport

client = LocalTransport("127.0.0.1", int(sys.argv[1]))
call = client.chat(b'{"messages":[{"role":"user","content":"hello"}],"stream":true}')
with call.open() as response:
    print(response.status, response.content_type)
    print(sum(len(chunk) for chunk in response.chunks), "fixture bytes received")
PY
```

One reader owns the context and consumes `response.chunks` once. Each successful read
yields at most 16 KiB of raw entity bytes. A chunk can split or span SSE records and
UTF-8 characters. HTTP status and media type accompany the stream, including bounded
4xx/5xx bodies such as loading (503). The client accepts up to eight informational
responses (including 100 and 103) before the final response, all within the same
deadline. A protocol switch (101), informational Content-Length or Transfer-Encoding,
and redirects are errors. A final Content-Length must be one ASCII decimal value
with optional surrounding spaces or horizontal tabs. JSON/SSE interpretation,
including finish markers and tool-shaped data, belongs to the decoder.

The defaults are 2 seconds to connect, 5 seconds of idle I/O, 30 seconds total from
`open()`, 64 KiB per request and 4 MiB per response. The constructor accepts positive
`connect_timeout`, `io_timeout` and `deadline` values up to 300 seconds, and
`max_request_bytes` and `max_response_bytes` up to 16 MiB. The transport checks the
declared length before delivering a body and enforces the same total on incremental
reads. It requests identity encoding. An absolute timer shuts down the socket even
while the reader waits for headers or pauses between reads.

Keep the call handle so another thread can invoke its idempotent `cancel()` before
or during I/O. Socket shutdown wakes a blocked reader. Context exit closes the
response and socket and joins the timer, including on an early break or caller
exception. Create a fresh call for each request. Invalid configuration raises
`ValueError`. `TransportError.code` identifies request validation/size
(`invalid_request`, `request_too_large`), connection failures (`unreachable`,
`connection_lost`), timing (`connect_timeout`, `io_timeout`, `deadline`), response
failures (`redirect`, `invalid_response`, `incomplete_response`, `response_too_large`),
or lifecycle (`cancelled`, `already_opened`). The module emits no logs. Diagnostics
exclude request and peer text.

Run the focused suite with
`python3 -m unittest discover -s tests -p test_llama_cpp_transport.py -v`.
It exercises synthetic loopback peers in the same OS. Actual Windows↔WSL reachability
to the administrator-selected native llama.cpp endpoint, real inference and its
cancellation still require workstation verification. Production integration must
authenticate the caller, check project grants, bind the request to its session, and
prove that revocation terminates the correct in-flight call and denies later use.
This module supplies no route, grant, session or tool executor.
