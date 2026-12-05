"""Deterministic HTTP fixture for a subset of llama.cpp's server contract."""

import argparse
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler
import json
from select import select
import signal
import socket
from socketserver import ThreadingTCPServer
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep


HOST = "127.0.0.1"
MODEL = "fixture-text-model"
CREATED = 1700000000
TEXT = ("Hello", " from the fixture.")
TOOL_NAME = "fixture_pick_color"
TOOL_ARGS = ('{"color":', '"blue"}')
TOOL_CALL = {
    "id": "call_fixture_1",
    "type": "function",
    "function": {"name": TOOL_NAME, "arguments": "".join(TOOL_ARGS)},
}
USAGE = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
QWEN_PATH = "qwen-fixture-note.txt"
QWEN_EDIT = "The synthetic Qwen edit was applied.\n"
QWEN_CREATE_PATH = "qwen-fixture-output.txt"
QWEN_CREATE = "The synthetic Qwen output was created.\n"
QWEN_SCENARIOS = ("qwen-read", "qwen-write", "qwen-late-write", "qwen-create", "qwen-late-create")
SCENARIOS = ("text", "tool", "malformed", "slow", "aborted", "project", "project-read",
             "late-project", "paced-text", "model-error", "unknown-health", "timeout", *QWEN_SCENARIOS)
MAX_BODY = 64 * 1024
IO_TIMEOUT = 1
MAX_SLOW_DELAY = 3


def _json(value):
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _completion(object_type, choice):
    return {
        "id": "chatcmpl-fixture",
        "object": object_type,
        "created": CREATED,
        "model": MODEL,
        "system_fingerprint": "fixture",
        "choices": [dict(index=0, **choice)],
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self):
        with suppress(ConnectionError):
            super().handle()

    def log_message(self, format, *args):
        pass

    def _headers(self, status, content_type, length=None):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Connection", "close")
        if length is None:
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def _reply(self, status, value):
        body = _json(value)
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _error(self, status, error_type, message):
        self._reply(status, {"error": {"code": status, "type": error_type, "message": message}})

    def _loading(self, *, health_check=False):
        if self.server.is_loading(health_check=health_check):
            self._error(503, "unavailable_error", "Loading model")
            return True
        return False

    def do_GET(self):
        path = self.path.partition("?")[0]
        health_check = path in ("/health", "/v1/health")
        if self._loading(health_check=health_check):
            return
        if health_check:
            if self.server.scenario == "unknown-health":
                self._reply(200, {"status": "unrecognized-fixture-state"})
                return
            self._reply(200, {"status": "ok"})
        elif path == "/v1/models":
            self._reply(200, {"object": "list", "data": [{
                "id": MODEL,
                "object": "model",
                "created": CREATED,
                "owned_by": "llamacpp",
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "meta": {"vocab_type": 2, "n_vocab": 32, "n_ctx_train": 128,
                         "n_embd": 16, "n_params": 1024, "size": 2048},
            }]})
        else:
            self._error(404, "not_found_error", "Unknown fixture route")

    def _read_chat(self):
        length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not length.isascii() or not length.isdecimal():
            self._error(400, "invalid_request_error", "Expected a Content-Length JSON body")
            return None
        length = length.lstrip("0") or "0"
        if len(length) > len(str(MAX_BODY)) or int(length) > MAX_BODY:
            self._error(413, "invalid_request_error", "Fixture request body is too large")
            return None
        try:
            size = int(length)
            body = self.rfile.read(size)
            if len(body) != size:
                self._error(400, "invalid_request_error", "Incomplete fixture request body")
                return None
            request = json.loads(body.decode("utf-8"))
        except socket.timeout:
            self._error(408, "invalid_request_error", "Timed out reading fixture request")
            return None
        except (ValueError, RecursionError):
            self._error(400, "invalid_request_error", "Malformed JSON")
            return None
        if (not isinstance(request, dict) or not isinstance(request.get("messages"), list)
                or not request["messages"] or not isinstance(request.get("stream", False), bool)):
            self._error(400, "invalid_request_error", "Expected messages and an optional boolean stream")
            return None
        if request.get("model", MODEL) != MODEL:
            self._error(404, "not_found_error", "Unknown fixture model")
            return None
        return request

    def do_POST(self):
        chat_path = self.path.partition("?")[0] == "/v1/chat/completions"
        if chat_path:
            self.server.chat_requested.set()
        if self._loading():
            return
        if not chat_path:
            self._error(404, "not_found_error", "Unknown fixture route")
            return
        request = self._read_chat()
        if request is None:
            return
        self.server.record_chat(request)
        scenario = self.headers.get("X-Fixture-Scenario", self.server.scenario)
        if scenario not in SCENARIOS:
            self._error(400, "invalid_request_error", "Unknown fixture scenario")
        elif scenario == "model-error":
            self._error(500, "server_error", "Synthetic model error")
        elif request.get("stream"):
            self._stream(scenario)
        elif scenario in ("text", "tool"):
            self._complete(scenario)
        else:
            self._error(400, "invalid_request_error", "Fixture scenario requires stream=true")

    def _complete(self, scenario):
        message = {"role": "assistant", "content": "".join(TEXT)}
        finish = "stop"
        if scenario == "tool":
            message.update(content="", tool_calls=[TOOL_CALL])
            finish = "tool_calls"
        self._reply(200, {
            **_completion("chat.completion", {"message": message, "finish_reason": finish}),
            "usage": USAGE,
        })

    def _chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")

    def _delta(self, delta, finish=None):
        value = _completion("chat.completion.chunk", {"delta": delta, "finish_reason": finish})
        self._chunk(b"data: " + _json(value) + b"\n\n")

    def _wait_for_slow_stream(self):
        deadline = monotonic() + self.server.slow_delay
        while not self.server.stopping.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0 or not select([self.connection], [], [], remaining)[0]:
                return True
            # Each response closes its connection, so discard any pipelined bytes.
            if not self.connection.recv(1024):
                raise ConnectionResetError("fixture stream peer closed")
        return False

    def _stream(self, scenario):
        try:
            self._headers(200, "text/event-stream")
            self._delta({"role": "assistant", "content": None})
            self.server.stream_started.set()
            if scenario == "paced-text":
                self._delta({"content": TEXT[0]})
                # Keep the stream live until the test releases it. The independent
                # timeout scenario intentionally stays idle.
                for _ in range(22):
                    if self.server.release_finish.wait(1):
                        break
                    self._chunk(b": waiting\n\n")
                self._delta({"content": TEXT[1]})
                self._delta({}, finish="stop")
                self._chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                return
            if scenario == "timeout":
                self.server.stopping.wait(7)
                return
            if scenario in ("project", "project-read", "late-project", *QWEN_SCENARIOS):
                if not self._project_tools(scenario):
                    return
                self._chunk(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                return
            if scenario == "aborted":
                self._delta({"content": TEXT[0]})
                return  # Close before the finish, [DONE], and HTTP chunk terminator.
            if scenario == "malformed":
                self._chunk(b"data: {\"choices\":\n\n")
                self.wfile.write(b"0\r\n\r\n")
                return
            if scenario == "slow" and not self._wait_for_slow_stream():
                return
            if scenario == "tool":
                self._delta({"tool_calls": [{
                    "index": 0, "id": TOOL_CALL["id"], "type": "function",
                    "function": {"name": TOOL_NAME},
                }]})
                for part in TOOL_ARGS:
                    self._delta({"tool_calls": [{"index": 0, "function": {"arguments": part}}]})
                self._delta({}, finish="tool_calls")
            else:
                for part in TEXT:
                    self._delta({"content": part})
                self._delta({}, finish="stop")
            self._chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
        except ConnectionError:
            if not self.server.stopping.is_set():
                self.server.disconnected.set()

    def _project_tools(self, scenario):
        path = "resources/css/ai-local.css"
        calls = [("project_read", {"path": "composer.json"})] if scenario == "project-read" else [
            ("project_write", {"path": path, "content": "/* Local AI fixture */\n"}),
            ("project_read", {"path": path}), ("project_build", {}), ("project_test", {"filter": "ProfileUpdateTest"}),
            ("project_browser", {}),
        ]
        if scenario in QWEN_SCENARIOS:
            if scenario == "qwen-read":
                calls = [("project_read", {"path": QWEN_PATH})]
            elif scenario in ("qwen-create", "qwen-late-create"):
                calls = [("project_write", {"path": QWEN_CREATE_PATH, "content": QWEN_CREATE})]
            else:
                calls = [("project_write", {"path": QWEN_PATH, "content": QWEN_EDIT})]
        for index, (name, args) in enumerate(calls):
            self._delta({"tool_calls": [{"index": index, "id": "fixture-project-" + str(index),
                         "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})
        self.server.tool_deltas.set()
        if scenario in ("late-project", "qwen-late-write", "qwen-late-create"):
            # Deliberately finish after the test has withdrawn the grant. A disconnected
            # client cannot undo the synthetic producer's work, or receive its late result.
            released = self.server.release_finish.wait(15)
            if scenario in ("qwen-late-write", "qwen-late-create") and not released:
                return False
            self.server.late_finish.set()
        self._delta({}, finish="tool_calls")
        return True


class _FixtureServer(ThreadingTCPServer):
    def __init__(self, loading_checks, scenario, slow_delay):
        self._loading_checks = loading_checks
        self.scenario = scenario
        self.slow_delay = slow_delay
        self.stopping = Event()
        self.disconnected = Event()
        self.tool_deltas = Event()
        self.chat_requested = Event()
        self.stream_started = Event()
        self.release_finish = Event()
        self.late_finish = Event()
        self._lock = Lock()
        self._connections = set()
        self._chat_count = 0
        self._offered_tools = ()
        super().__init__((HOST, 0), _Handler)
        self.base_url = f"http://{HOST}:{self.server_address[1]}"

    def record_chat(self, request):
        offered = request.get("tools")
        names = (
            item["function"]["name"] for item in offered
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
            and isinstance(item["function"].get("name"), str)
        ) if isinstance(offered, list) else ()
        with self._lock:
            self._chat_count += 1
            self._offered_tools = tuple(names)

    def chat_observation(self):
        with self._lock:
            return self._chat_count, self._offered_tools

    def is_loading(self, *, health_check):
        with self._lock:
            if self._loading_checks == 0:
                return False
            if health_check:
                self._loading_checks -= 1
            return True

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(IO_TIMEOUT)
        with self._lock:
            self._connections.add(conn)
        return conn, addr

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._lock:
                self._connections.discard(request)

    def stop(self):
        self.stopping.set()
        self.release_finish.set()
        self.shutdown()
        with self._lock:
            for conn in self._connections:
                with suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)


@contextmanager
def serve_fixture(*, loading_checks=0, scenario="text", slow_delay=0.5):
    """Start a fixture and yield its base_url, server_address, and disconnected Event."""
    if not isinstance(loading_checks, int) or loading_checks < 0:
        raise ValueError("loading_checks must be a nonnegative integer")
    if scenario not in SCENARIOS:
        raise ValueError("unknown fixture scenario")
    if not 0 < slow_delay <= MAX_SLOW_DELAY:
        raise ValueError(f"slow_delay must be greater than 0 and at most {MAX_SLOW_DELAY} seconds")
    server = _FixtureServer(loading_checks, scenario, slow_delay)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    with server:
        thread.start()
        try:
            yield server
        finally:
            server.stop()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loading-checks", type=int, default=0)
    parser.add_argument("--scenario", choices=SCENARIOS, default="text")
    parser.add_argument("--slow-delay", type=float, default=0.5, metavar="SECONDS")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with serve_fixture(**vars(args)) as server:
            print(server.base_url, flush=True)
            while not server.disconnected.wait(0.1):
                pass
            print("client-disconnected", file=sys.stderr, flush=True)
            while True:
                sleep(1)
    except KeyboardInterrupt:
        pass
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
