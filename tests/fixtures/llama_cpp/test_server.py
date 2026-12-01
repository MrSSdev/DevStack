from contextlib import closing, contextmanager
from http.client import HTTPConnection, IncompleteRead
import json
from pathlib import Path
from queue import Queue
import socket
import subprocess
import sys
from threading import Thread
from time import monotonic
import unittest
from urllib.parse import urlsplit

from server import serve_fixture


CHAT = "/v1/chat/completions"
REQUEST = {
    "model": "fixture-text-model",
    "messages": [{"role": "user", "content": "Name a color."}],
    "stream": True,
}
LOADING = {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}}


@contextmanager
def request(address, path, *, method="GET", body=None, scenario=None, timeout=2):
    headers = {"Content-Type": "application/json"}
    if scenario is not None:
        headers["X-Fixture-Scenario"] = scenario
    with closing(HTTPConnection(*address, timeout=timeout)) as conn:
        conn.request(method, path, body, headers)
        with conn.getresponse() as response:
            yield response


def chat(address, *, body=REQUEST, **options):
    return request(address, CHAT, method="POST", body=json.dumps(body), **options)


def event(response):
    """Read exactly one SSE record from the actual HTTP response."""
    line = response.readline()
    if not line:
        return None
    if not line.startswith(b"data: ") or not line.endswith(b"\n") or response.readline() != b"\n":
        raise AssertionError(f"Invalid SSE record: {line!r}")
    data = line[6:-1]
    return "[DONE]" if data == b"[DONE]" else json.loads(data)


def read_line(pipe):
    result = Queue()
    Thread(target=lambda: result.put(pipe.readline()), daemon=True).start()
    return result.get(timeout=2).strip()


class FixtureContractTests(unittest.TestCase):
    def test_loading_ready_and_model_discovery(self):
        with serve_fixture(loading_checks=2) as fixture, serve_fixture() as other:
            address = fixture.server_address
            self.assertEqual(address[0], "127.0.0.1")
            self.assertGreater(address[1], 0)
            self.assertNotEqual(address[1], other.server_address[1])
            with request(address, "/v1/models") as response:
                self.assertEqual((response.status, json.load(response)), (503, LOADING))
            with chat(address) as response:
                self.assertEqual((response.status, json.load(response)), (503, LOADING))
            with request(other.server_address, "/health") as response:
                self.assertEqual((response.status, json.load(response)), (200, {"status": "ok"}))
            for path in ("/health", "/v1/health"):
                with request(address, path) as response:
                    self.assertEqual((response.status, json.load(response)), (503, LOADING))
            with request(address, "/health") as response:
                self.assertEqual((response.status, json.load(response)), (200, {"status": "ok"}))
            with request(address, "/v1/models") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "application/json")
                models = json.load(response)
            self.assertEqual(models["object"], "list")
            model, = models["data"]
            self.assertEqual(model["id"], "fixture-text-model")
            self.assertEqual(model["object"], "model")
            self.assertEqual(model["owned_by"], "llamacpp")
            self.assertEqual(model["architecture"], {
                "input_modalities": ["text"], "output_modalities": ["text"],
            })
            self.assertGreater(model["meta"]["n_ctx_train"], 0)

    def test_text_stream_finishes_and_reaches_eof(self):
        with serve_fixture() as fixture, chat(fixture.server_address) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            self.assertEqual(response.headers["Transfer-Encoding"], "chunked")
            chunks = [event(response) for _ in range(4)]
            self.assertEqual(event(response), "[DONE]")
            self.assertIsNone(event(response))
            self.assertTrue(response.isclosed())
            self.assertFalse(fixture.disconnected.is_set())
        for chunk in chunks:
            self.assertEqual(chunk["object"], "chat.completion.chunk")
            self.assertEqual(chunk["model"], "fixture-text-model")
            self.assertEqual(chunk["id"], "chatcmpl-fixture")
            self.assertEqual(chunk["created"], 1700000000)
        choices = [chunk["choices"][0] for chunk in chunks]
        self.assertEqual(choices, [
            {"index": 0, "delta": {"role": "assistant", "content": None}, "finish_reason": None},
            {"index": 0, "delta": {"content": "Hello"}, "finish_reason": None},
            {"index": 0, "delta": {"content": " from the fixture."}, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ])

    def test_tool_metadata_and_argument_fragments_are_separate(self):
        body = dict(REQUEST, tools=[{"type": "function", "function": {
            "name": "fixture_pick_color",
            "parameters": {
                "type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"],
            },
        }}])
        with serve_fixture(scenario="tool") as fixture, chat(fixture.server_address, body=body) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
            parts = []
            for _ in range(3):
                choice = event(response)["choices"][0]
                self.assertIsNone(choice["finish_reason"])
                delta, = choice["delta"]["tool_calls"]
                parts.append(delta)
            self.assertEqual(event(response)["choices"][0], {
                "delta": {}, "index": 0, "finish_reason": "tool_calls",
            })
            self.assertEqual(event(response), "[DONE]")
            self.assertIsNone(event(response))
        self.assertEqual(parts[0], {
            "index": 0, "id": "call_fixture_1", "type": "function",
            "function": {"name": "fixture_pick_color"},
        })
        for part in parts[1:]:
            self.assertEqual(set(part), {"index", "function"})
            self.assertEqual(part["index"], 0)
            self.assertEqual(set(part["function"]), {"arguments"})
            with self.assertRaises(json.JSONDecodeError):
                json.loads(part["function"]["arguments"])
        arguments = "".join(part["function"]["arguments"] for part in parts[1:])
        self.assertEqual(json.loads(arguments), {"color": "blue"})

    def test_nonstreaming_json_text_and_tools(self):
        with serve_fixture() as fixture:
            for scenario, finish_reason, message in (
                ("text", "stop", {"role": "assistant", "content": "Hello from the fixture."}),
                ("tool", "tool_calls", {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_fixture_1", "type": "function",
                    "function": {"name": "fixture_pick_color", "arguments": '{"color":"blue"}'},
                }]}),
            ):
                with self.subTest(scenario=scenario), chat(
                    fixture.server_address, body=dict(REQUEST, stream=False), scenario=scenario,
                ) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get_content_type(), "application/json")
                    result = json.load(response)
                    self.assertEqual(result["object"], "chat.completion")
                    self.assertEqual(result["choices"], [{
                        "index": 0, "message": message, "finish_reason": finish_reason,
                    }])

    def test_unknown_route_model_and_invalid_requests(self):
        with serve_fixture() as fixture:
            address = fixture.server_address
            with request(address, "/unknown") as response:
                self.assertEqual((response.status, json.load(response)["error"]["code"]), (404, 404))
            for status, error_type, body, scenario in (
                (404, "not_found_error", json.dumps(dict(REQUEST, model="unknown")), None),
                (400, "invalid_request_error", "{", None),
                (400, "invalid_request_error", json.dumps(dict(REQUEST, stream="true")), None),
                (400, "invalid_request_error", json.dumps(REQUEST), "unknown"),
                (413, "invalid_request_error", " " * (64 * 1024 + 1), None),
            ):
                with self.subTest(status=status, scenario=scenario), request(
                    address, CHAT, method="POST", body=body, scenario=scenario,
                ) as response:
                    self.assertEqual(response.status, status)
                    error = json.load(response)["error"]
                    self.assertEqual((error["code"], error["type"]), (status, error_type))

    def test_malformed_sse_has_invalid_json_and_clean_http_eof(self):
        with serve_fixture() as fixture, chat(fixture.server_address, scenario="malformed") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
            with self.assertRaises(json.JSONDecodeError):
                event(response)
            self.assertIsNone(event(response))
            self.assertFalse(fixture.disconnected.is_set())

    def test_stalled_request_body_has_a_bounded_read_timeout(self):
        with serve_fixture() as fixture, closing(HTTPConnection(*fixture.server_address, timeout=2)) as conn:
            conn.putrequest("POST", CHAT)
            conn.putheader("Content-Length", "40")
            conn.endheaders(b"{")
            started = monotonic()
            with conn.getresponse() as response:
                self.assertEqual(response.status, 408)
                self.assertEqual(json.load(response)["error"]["message"], "Timed out reading fixture request")
            self.assertLess(monotonic() - started, 2)
            with request(fixture.server_address, "/health") as response:
                self.assertEqual((response.status, json.load(response)), (200, {"status": "ok"}))

    def test_aborted_stream_has_partial_text_and_incomplete_http_body(self):
        with serve_fixture() as fixture, chat(fixture.server_address, scenario="aborted") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
            choice = event(response)["choices"][0]
            self.assertEqual(choice["delta"], {"content": "Hello"})
            self.assertIsNone(choice["finish_reason"])
            with self.assertRaises(IncompleteRead):
                response.read()  # A buffered line read can report a truncated chunk as EOF.
            self.assertFalse(fixture.disconnected.is_set())

    def test_slow_stream_survives_with_a_longer_client_timeout(self):
        with serve_fixture(slow_delay=0.25) as fixture:
            started = monotonic()
            with chat(fixture.server_address, scenario="slow") as response:
                self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
                self.assertEqual(event(response)["choices"][0]["delta"]["content"], "Hello")
                self.assertGreaterEqual(monotonic() - started, 0.25)
                self.assertEqual(event(response)["choices"][0]["delta"]["content"], " from the fixture.")
                self.assertEqual(event(response)["choices"][0]["finish_reason"], "stop")
                self.assertEqual(event(response), "[DONE]")
                self.assertIsNone(event(response))
                self.assertLess(monotonic() - started, 2)

    def test_short_timeout_then_client_close_is_observed_and_server_stays_healthy(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            with chat(fixture.server_address, timeout=0.25) as response:
                self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
                with self.assertRaises(TimeoutError):
                    event(response)
                self.assertFalse(fixture.disconnected.is_set())
            self.assertTrue(fixture.disconnected.wait(1))
            with chat(fixture.server_address, scenario="text") as response:
                self.assertEqual(response.status, 200)
                self.assertTrue(response.read().endswith(b"data: [DONE]\n\n"))

    def test_teardown_interrupts_live_stream_and_leaves_no_listener(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            address = fixture.server_address
            connection = HTTPConnection(*address, timeout=2)
            self.addCleanup(connection.close)
            connection.request("POST", CHAT, json.dumps(REQUEST))
            response = connection.getresponse()
            self.addCleanup(response.close)
            self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
            started = monotonic()
        self.assertLess(monotonic() - started, 1)
        with self.assertRaises(IncompleteRead):
            response.read()
        self.assertFalse(fixture.disconnected.is_set())
        with self.assertRaises(ConnectionRefusedError), socket.create_connection(address, timeout=1):
            self.fail("fixture port still has a listener")

    def test_command_line_reports_url_and_disconnect(self):
        script = Path(__file__).with_name("server.py")
        with subprocess.Popen(
            [sys.executable, str(script), "--loading-checks", "1",
             "--scenario", "slow", "--slow-delay", "3"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                url = urlsplit(read_line(process.stdout))
                self.assertEqual((url.scheme, url.hostname), ("http", "127.0.0.1"))
                self.assertGreater(url.port, 0)
                address = (url.hostname, url.port)
                with request(address, "/health") as response:
                    self.assertEqual((response.status, json.load(response)), (503, LOADING))
                with request(address, "/health") as response:
                    self.assertEqual(response.status, 200)
                with chat(address) as response:
                    self.assertEqual(event(response)["choices"][0]["delta"]["role"], "assistant")
                self.assertEqual(read_line(process.stderr), "client-disconnected")
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
            if sys.platform != "win32":
                self.assertEqual(process.returncode, 0)
            with self.assertRaises(ConnectionRefusedError), socket.create_connection(address, timeout=1):
                self.fail("fixture process left a listener")


if __name__ == "__main__":
    unittest.main()
