from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
from io import StringIO
import json
import os
from pathlib import Path
import socket
from socketserver import TCPServer
import sys
from threading import Event, Thread
from time import monotonic, sleep
import traceback
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "daemon"))
from llama_cpp_transport import LocalTransport, TransportError
from fixtures.llama_cpp.server import serve_fixture


CHAT = b'{"model":"fixture-text-model","messages":[{"role":"user","content":"hello"}]}'
STREAM = json.dumps(dict(json.loads(CHAT), stream=True)).encode()


def collect(call):
    with call.open() as response:
        return response.status, response.content_type, b"".join(response.chunks)


@contextmanager
def local_reply(respond, *, ipv6=False):
    """Tiny wire peer for framing/timing cases outside the shared fixture."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.connection.settimeout(2)
            length = int(self.headers.get("Content-Length", "0"))
            requests.append((self.command, self.path, self.headers, self.rfile.read(length)))
            try:
                respond(self.connection)
            except ConnectionError:
                pass  # Expected when the client cancels or its deadline expires.

        do_POST = do_GET

        def log_message(self, *args):
            pass

    class Server(TCPServer):
        address_family = socket.AF_INET6 if ipv6 else socket.AF_INET

    with Server(("::1" if ipv6 else "127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield server.server_address[:2], requests
        finally:
            server.shutdown()
            worker.join()


class TransportTests(unittest.TestCase):
    def assert_code(self, code, fn, *args):
        with self.assertRaises(TransportError) as result:
            fn(*args)
        self.assertEqual(result.exception.code, code)

    def test_configuration_and_request_validation_precede_socket_creation(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected socket")):
            for host in ("localhost", "https://127.0.0.1:1234", "127.1", "0.0.0.0",
                         "192.168.0.1", "::", "::1%lo", "[::1]", "::ffff:127.0.0.1", 1):
                with self.subTest(host=host), self.assertRaises(ValueError):
                    LocalTransport(host, 1234)
            for port in (None, "1234", True, 0, -1, 65536):
                with self.subTest(port=port), self.assertRaises(ValueError):
                    LocalTransport("127.0.0.1", port)
            for key, value in (("connect_timeout", 0), ("io_timeout", float("nan")),
                               ("deadline", float("inf")), ("deadline", True),
                               ("max_request_bytes", -1), ("max_response_bytes", 17 * 1024 * 1024)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    LocalTransport("127.0.0.1", 1234, **{key: value})
            client = LocalTransport("127.0.0.1", 1234, max_request_bytes=16)
            for body in (None, {}, b"", b"[]", b"{", b"\xff", b'{"x":NaN}'):
                with self.subTest(body=body):
                    self.assert_code("invalid_request", client.chat, body)
            self.assert_code("request_too_large", client.chat, b" " * 17)
            for make_call in (client.health, client.models):
                with self.assertRaises(TypeError):
                    make_call(b"{}")
            call = client.chat(b"{}")
            call.cancel()
            self.assert_code("cancelled", collect, call)

    def test_only_fixed_methods_paths_and_headers_on_the_wire(self):
        def ok(sock):
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")

        with local_reply(ok) as (address, requests):
            proxy = f"http://{address[0]}:{address[1]}"
            env = {name: proxy for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")}
            with patch.dict(os.environ, dict(env, no_proxy="", NO_PROXY="")), patch(
                "socket.getaddrinfo", side_effect=AssertionError("unexpected name resolution"),
            ):
                client = LocalTransport(*address)
                self.assertEqual(collect(client.health())[2], b"{}")
                collect(client.models())
                collect(client.chat(CHAT))
            self.assertEqual([(m, p, b) for m, p, _, b in requests], [
                ("GET", "/health", b""), ("GET", "/v1/models", b""),
                ("POST", "/v1/chat/completions", CHAT),
            ])
            for method, _, headers, body in requests:
                self.assertEqual(headers["Host"], f"{address[0]}:{address[1]}")
                self.assertEqual(headers["Connection"], "close")
                self.assertEqual(headers["Accept-Encoding"], "identity")
                self.assertIsNone(headers["Authorization"])
                self.assertIsNone(headers["Proxy-Authorization"])
                if method == "POST":
                    self.assertEqual(headers["Content-Length"], str(len(body)))
                    self.assertEqual(headers["Content-Type"], "application/json")

    def test_ipv6_loopback_host_header(self):
        def ok(sock):
            sock.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")

        if not socket.has_ipv6:
            self.skipTest("IPv6 loopback unavailable")
        with socket.socket(socket.AF_INET6) as probe:
            try:
                probe.bind(("::1", 0))
            except OSError:
                self.skipTest("IPv6 loopback unavailable")
        with local_reply(ok, ipv6=True) as (address, requests):
            self.assertEqual(collect(LocalTransport(*address).health())[0], 204)
            self.assertEqual(requests[0][2]["Host"], f"[::1]:{address[1]}")

    def test_fixture_loading_ready_models_then_offline(self):
        with serve_fixture(loading_checks=1) as fixture:
            client = LocalTransport(*fixture.server_address)
            status, media, body = collect(client.health())
            self.assertEqual((status, media, json.loads(body)["error"]["code"]),
                             (503, "application/json", 503))
            self.assertEqual(json.loads(collect(client.health())[2]), {"status": "ok"})
            self.assertEqual(json.loads(collect(client.models())[2])["data"][0]["id"], "fixture-text-model")
            self.assertEqual(collect(client.chat(b'{"messages":[{}],"model":"unknown"}'))[0], 404)
        self.assert_code("unreachable", collect, client.health())

    def test_fixture_tool_shapes_and_sse_arrive_as_bytes(self):
        with serve_fixture(scenario="tool") as fixture:
            client = LocalTransport(*fixture.server_address)
            status, media, body = collect(client.chat(CHAT))
            self.assertEqual((status, media), (200, "application/json"))
            self.assertIn(b'"name":"fixture_pick_color"', body)
            status, media, body = collect(client.chat(STREAM))
            self.assertEqual((status, media), (200, "text/event-stream"))
            self.assertIn(b'"arguments"', body)
            self.assertTrue(body.endswith(b"data: [DONE]\n\n"))
        with serve_fixture(scenario="malformed") as fixture:
            body = collect(LocalTransport(*fixture.server_address).chat(STREAM))[2]
            self.assertIn(b'data: {"choices":\n\n', body)

    def test_fixture_aborted_chunk_stream_is_an_error_after_partial_delivery(self):
        with serve_fixture(scenario="aborted") as fixture:
            with LocalTransport(*fixture.server_address).chat(STREAM).open() as response:
                seen = bytearray()
                with self.assertRaises(TransportError) as result:
                    for chunk in response.chunks:
                        seen.extend(chunk)
                self.assertEqual(result.exception.code, "incomplete_response")
                self.assertIn(b'"content":"Hello"', seen)

    def test_cancellation_wakes_reader_and_fixture_observes_disconnect(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            client = LocalTransport(*fixture.server_address)
            call = client.chat(STREAM)
            first = Event()

            def read():
                with call.open() as response:
                    self.assertTrue(next(response.chunks))
                    first.set()
                    return b"".join(response.chunks)

            with ThreadPoolExecutor(1) as worker:
                reader = worker.submit(read)
                self.assertTrue(first.wait(1))
                call.cancel()
                self.assert_code("cancelled", reader.result, 1)
                self.assertTrue(fixture.disconnected.wait(1))
            call.cancel()
            self.assert_code("already_opened", collect, call)
            self.assertEqual(collect(client.health())[0], 200)

    def test_context_exit_closes_partial_stream_and_preserves_caller_exception(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            client = LocalTransport(*fixture.server_address)
            with self.assertRaisesRegex(ValueError, "caller"):
                with client.chat(STREAM).open() as response:
                    self.assertTrue(next(response.chunks))
                    raise ValueError("caller")
            self.assertTrue(fixture.disconnected.wait(1))
            self.assertEqual(list(response.chunks), [])

    def test_cancelling_one_call_leaves_a_concurrent_call_running(self):
        with serve_fixture(scenario="slow", slow_delay=0.25) as fixture:
            client = LocalTransport(*fixture.server_address)
            first, second = client.chat(STREAM), client.chat(STREAM)
            with first.open() as cancelled, second.open() as continuing:
                self.assertTrue(next(cancelled.chunks))
                self.assertTrue(next(continuing.chunks))
                first.cancel()
                self.assert_code("cancelled", next, cancelled.chunks)
                self.assertTrue(b"".join(continuing.chunks).endswith(b"data: [DONE]\n\n"))

    def test_fixture_read_timeout_closes_the_peer(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            client = LocalTransport(*fixture.server_address, io_timeout=0.1, deadline=2)
            with client.chat(STREAM).open() as response:
                self.assertTrue(next(response.chunks))
                self.assert_code("io_timeout", list, response.chunks)
            self.assertTrue(fixture.disconnected.wait(1))

    def test_cancel_before_headers(self):
        waiting, disconnected = Event(), Event()

        def wait_for_close(sock):
            waiting.set()
            if sock.recv(1) == b"":
                disconnected.set()

        with local_reply(wait_for_close) as (address, _), ThreadPoolExecutor(1) as worker:
            call = LocalTransport(*address).models()
            future = worker.submit(collect, call)
            self.assertTrue(waiting.wait(1))
            call.cancel()
            self.assert_code("cancelled", future.result, 1)
            self.assertTrue(disconnected.wait(1))

    def test_wall_deadline_interrupts_trickling_headers_despite_continuous_progress(self):
        def trickle(sock):
            sock.sendall(b"HTTP/1.1 200 OK\r\nX-Padding: ")
            for _ in range(80):
                sock.sendall(b".")
                sleep(0.025)
            sock.sendall(b"\r\nContent-Length: 0\r\n\r\n")

        with local_reply(trickle) as (address, _):
            client = LocalTransport(*address, io_timeout=0.5, deadline=0.25)
            started = monotonic()
            self.assert_code("deadline", collect, client.health())
            self.assertLess(monotonic() - started, 1.5)

    def test_deadline_disconnects_while_consumer_is_paused(self):
        with serve_fixture(scenario="slow", slow_delay=3) as fixture:
            client = LocalTransport(*fixture.server_address, deadline=0.25)
            with client.chat(STREAM).open() as response:
                self.assertTrue(next(response.chunks))
                self.assertTrue(fixture.disconnected.wait(1.5))
                self.assert_code("deadline", next, response.chunks)

    def test_redirect_does_not_issue_a_second_request(self):
        def redirect(sock):
            host, port = sock.getsockname()
            location = f"http://{host}:{port}/unused"
            sock.sendall(f"HTTP/1.1 307 Temporary Redirect\r\nLocation: {location}\r\n\r\n".encode())

        with local_reply(redirect) as (address, requests):
            self.assert_code("redirect", collect, LocalTransport(*address).chat(CHAT))
            self.assertEqual([p for _, p, _, _ in requests], ["/v1/chat/completions"])

    def test_informational_responses_lead_to_one_final_response(self):
        hints = b"HTTP/1.1 103 Early Hints\r\nLink: </fixture>\r\n\r\n"
        proceed = b"HTTP/1.1 100 Continue\r\n\r\n"
        final = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
        for prefix in (hints, proceed, (hints + proceed) * 4):
            with self.subTest(prefix=prefix), local_reply(lambda s: s.sendall(prefix + final)) as (address, sent):
                self.assertEqual(collect(LocalTransport(*address).health()), (200, "application/json", b"{}"))
                self.assertEqual(len(sent), 1)

    def test_switch_framed_and_excessive_informational_responses_are_errors(self):
        proceed = b"HTTP/1.1 100 Continue\r\n\r\n"
        hints = b"HTTP/1.1 103 Early Hints\r\n\r\n"
        final = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
        for prefix in (b"HTTP/1.1 101 Switching Protocols\r\n\r\n",
                       b"HTTP/1.1 100 Continue\r\nContent-Length: 0\r\n\r\n",
                       b"HTTP/1.1 103 Early Hints\r\nTransfer-Encoding: chunked\r\n\r\n",
                       proceed * 9, (proceed + hints) * 4 + hints):
            with self.subTest(prefix=prefix), local_reply(lambda s: s.sendall(prefix + final)) as (address, _):
                self.assert_code("invalid_response", collect, LocalTransport(*address).health())

    def test_informational_responses_do_not_restart_the_deadline(self):
        def delayed_final(sock):
            for _ in range(4):
                sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
                sleep(0.1)
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

        with local_reply(delayed_final) as (address, _):
            client = LocalTransport(*address, io_timeout=1, deadline=0.25)
            self.assert_code("deadline", collect, client.health())

    def test_fixed_chunked_and_eof_framed_limits(self):
        def check(headers_and_body, code=None, expected=b"12345"):
            def reply(sock):
                sock.sendall(b"HTTP/1.1 200 OK\r\n" + headers_and_body)

            with local_reply(reply) as (address, _):
                call = LocalTransport(*address, max_response_bytes=5).health()
                if code:
                    self.assert_code(code, collect, call)
                else:
                    self.assertEqual(collect(call)[2], expected)

        check(b"Content-Length: 5\r\n\r\n12345")
        check(b"Content-Length:\t 5 \t\r\n\r\n12345")
        for length in (b"+5", b"5, 5", b"5\t0", b"5\x0b", b"5\xa0"):
            with self.subTest(length=length):
                check(b"Content-Length: " + length + b"\r\n\r\n12345", "invalid_response")
        check(b"Content-Length: 5\r\nContent-Length: 5 \t\r\n\r\n12345", "invalid_response")
        check(b"Content-Length: 6\r\n\r\n", "response_too_large")
        check(b"Content-Length: 5\r\n\r\n12", "incomplete_response")
        check(b"Transfer-Encoding: chunked\r\n\r\n2\r\n12\r\n3\r\n345\r\n0\r\n\r\n")
        check(b"Transfer-Encoding: chunked\r\n\r\n3\r\n123\r\n3\r\n456\r\n0\r\n\r\n", "response_too_large")
        check(b"Connection: close\r\n\r\n12345")
        check(b"Connection: close\r\n\r\n123456", "response_too_large")

    def test_large_http_chunk_is_delivered_in_bounded_pieces(self):
        payload = b"m" * 100_000
        wire = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                + f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n\r\n")
        with local_reply(lambda sock: sock.sendall(wire)) as (address, _):
            with LocalTransport(*address).models().open() as response:
                pieces = list(response.chunks)
        self.assertEqual(b"".join(pieces), payload)
        self.assertLessEqual(max(map(len, pieces)), 16 * 1024)

    def test_malformed_http_diagnostics_omit_peer_data(self):
        stream = StringIO()
        for wire in (b"private-marker\r\n",
                     b"HTTP/1.1 200 OK\r\nContent-Length: private-marker\r\n\r\n",
                     b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n"):
            with self.subTest(wire=wire), local_reply(lambda sock: sock.sendall(wire)) as (address, _):
                with redirect_stderr(stream), redirect_stdout(stream):
                    try:
                        collect(LocalTransport(*address).health())
                    except TransportError as error:
                        self.assertEqual(error.code, "invalid_response")
                        self.assertNotIn("private-marker", traceback.format_exc())
                    else:
                        self.fail("expected a protocol error")
        self.assertEqual(stream.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
