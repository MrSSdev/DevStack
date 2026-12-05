# llama.cpp HTTP fixture

Run from the DevStack root with Python 3.8 or later and its standard library.

```sh
python3 -m unittest discover -s tests/fixtures/llama_cpp -v
python3 tests/fixtures/llama_cpp/server.py --loading-checks 1
```

The server prints its base URL on stdout. It binds only to IPv4 loopback
(`127.0.0.1`) and asks the OS for a free port. In another terminal, set
`FIXTURE_URL` to the printed URL.

```sh
curl --noproxy '*' --max-time 2 "$FIXTURE_URL/health"
curl --noproxy '*' --max-time 2 "$FIXTURE_URL/health"
curl --noproxy '*' --max-time 2 "$FIXTURE_URL/v1/models"
curl --noproxy '*' --max-time 2 --no-buffer "$FIXTURE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' -H 'X-Fixture-Scenario: tool' \
  --data '{"model":"fixture-text-model","messages":[{"role":"user","content":"Name a color."}],"stream":true}'
```

`/health` and `/v1/health` return the upstream-shaped 503 loading error for the
first `--loading-checks N` health requests, then return 200 with
`{"status":"ok"}`. During loading the model and chat endpoints also return 503.
Only health requests advance that count. The default count is zero. Once ready,
`/v1/models` advertises the single synthetic ID `fixture-text-model`.

Choose a chat scenario with `--scenario` at startup or override it with the
`X-Fixture-Scenario` request header.

| Scenario | Behavior with `stream: true` |
| --- | --- |
| `text` (default) | Assistant role, two content deltas, `finish_reason: "stop"`, then `[DONE]` and clean HTTP EOF. |
| `tool` | Assistant role, metadata for `fixture_pick_color`, two indexed argument fragments joining to `{"color":"blue"}`, `finish_reason: "tool_calls"`, then `[DONE]` and clean HTTP EOF. |
| `malformed` | Assistant role, one SSE record with invalid JSON, then clean HTTP EOF. |
| `slow` | Assistant role immediately, then a bounded pause before the remaining text stream. Use `--slow-delay SECONDS` (default 0.5, maximum 3) to choose a delay above or below the client read timeout. |
| `aborted` | Assistant role and one content delta, then a truncated chunked response before the finish, `[DONE]`, and HTTP terminator. |
| `qwen-read` | One `project_read` for `qwen-fixture-note.txt`. |
| `qwen-write` | One `project_write` for the same disposable file. |
| `qwen-late-write` | The same edit with its finish held until the test releases it. |

`text` and `tool` also return JSON completions when streaming is off. A
tool-only completion has an empty `message.content` string. Unknown routes or
a different model ID return 404. Invalid chat JSON and unknown
scenarios return 400. Chat requests use a Content-Length body of at most 64 KiB.
The server uses a one-second socket idle timeout for request I/O.

Close the client during the `slow` pause to observe a peer disconnect. The CLI
prints `client-disconnected` once on stderr. In Python tests, use the
`serve_fixture(...)` context manager from `server.py` and wait with a timeout
on the yielded fixture's `disconnected` event. Ctrl+C or SIGTERM shuts down the
CLI on POSIX. Context exit closes the listener and active connections. The old
loopback address then serves the connection-refused case.

The response shapes follow the [pinned llama.cpp server README](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/README.md),
its [SSE implementation](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/server-context.cpp#L5429-L5488)
and its [tool delta format](https://github.com/ggml-org/llama.cpp/blob/8e7862411/tools/server/server-chat.cpp#L690-L718).
The scripted transition and failure scenarios are fixture controls. Prompts and
tool definitions are inert data. The fixture performs no inference, tool
execution, or outbound requests. The tests establish local HTTP transport
behavior only. Real inference cancellation and Windows/WSL transport require
separate verification.

## Installed Paperclip Qwen cases

`paperclip_qwen_installed.py` is called from the disposable installed PC-01
bootstrap. Open its `installed_fixture()` before the bootstrap configures the
private Qwen provider. Call `run_installed()` with the existing project support,
authenticated synthetic Paperclip board and panel, mapped primary and sibling
projects, and exact installed SHA. The fixed runtime registration supplies
`InstalledQwen` with its controller grant identity and a decoder for the
run-attributed task receipt.

The installed revision must include the protected lookup from #109, the
direct-chat rejection from #103, and a fixed private Qwen Process registration.
That registration must package the Qwen adapter, associate the ordinary
Paperclip run with the exact controller session, and use the existing exact
stop and settlement path. The cases verify real RO/RW effects, the withheld edit
after stop and revocation, cgroup drain, a fresh denial after revoke, the
sibling marker, and both retired chat surfaces.

The Qwen component workflow runs the pinned stock Process smoke and exercises
the shared lookup function with substituted protected-file reads. A component
PASS gives evidence for those two checks. The installed cases require the
composed installed revision to produce their own PASS.
