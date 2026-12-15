"""Bounded HTTP/1.1 client for one administrator-selected llama.cpp loopback peer."""

from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPResponse, IncompleteRead, RemoteDisconnected, parse_headers
from ipaddress import ip_address
import json
import socket
from threading import Lock, Timer
from time import monotonic
from typing import Iterator


_MAX_INFORMATIONAL = 8


class _LocalHTTPResponse(HTTPResponse):
    def _read_status(self):
        # begin() normally consumes 100 and discards its headers. Handle all 1xx
        # here so they share a count and the same buffered reader as the final reply.
        for received in range(_MAX_INFORMATIONAL + 1):
            version, status, reason = super()._read_status()
            if status >= 200:
                return version, status, reason
            if received == _MAX_INFORMATIONAL or status == 101 or version != "HTTP/1.1":
                raise HTTPException("unsupported informational response")
            headers = parse_headers(self.fp)
            if headers.defects or "Content-Length" in headers or "Transfer-Encoding" in headers:
                raise HTTPException("invalid informational headers")


class TransportError(Exception):
    """A stable diagnostic code. Peer text and request data are never included."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _invalid_json_constant(_token):
    raise ValueError("invalid JSON constant")


@dataclass(frozen=True)
class Response:
    status: int
    content_type: str = field(repr=False)
    chunks: Iterator[bytes]


@dataclass(frozen=True)
class LocalTransport:
    host: str
    port: int
    connect_timeout: float = 2
    io_timeout: float = 5
    deadline: float = 30
    max_request_bytes: int = 64 * 1024
    max_response_bytes: int = 4 * 1024 * 1024

    def __post_init__(self):
        if type(self.host) is not str or "%" in self.host:
            raise ValueError("expected an unscoped loopback literal")
        try:
            address = ip_address(self.host)
        except ValueError:
            raise ValueError("expected a loopback literal") from None
        if not address.is_loopback or (address.version == 6 and str(address) != "::1"):
            raise ValueError("expected a loopback literal")
        # Use the canonical numeric spelling for both connect() and Host.
        object.__setattr__(self, "host", str(address))
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("expected an explicit TCP port")
        for seconds in (self.connect_timeout, self.io_timeout, self.deadline):
            if type(seconds) not in (int, float) or not 0 < seconds <= 300:
                raise ValueError("timeouts must be greater than zero and at most 300 seconds")
        for size in (self.max_request_bytes, self.max_response_bytes):
            if type(size) is not int or not 1 <= size <= 16 * 1024 * 1024:
                raise ValueError("body limits must be between one byte and 16 MiB")

    def health(self):
        return _Call(self, "GET", "/health")

    def slots(self):
        return _Call(self, "GET", "/slots")

    def models(self):
        return _Call(self, "GET", "/v1/models")

    def chat(self, body: bytes):
        if type(body) is not bytes or not body:
            raise TransportError("invalid_request")
        if len(body) > self.max_request_bytes:
            raise TransportError("request_too_large")
        try:
            value = json.loads(body.decode("utf-8"), parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            raise TransportError("invalid_request") from None
        if not isinstance(value, dict):
            raise TransportError("invalid_request")
        return _Call(self, "POST", "/v1/chat/completions", body)


class _Call:
    def __init__(self, transport, method, path, body=None):
        self._transport = transport
        self._method = method
        self._path = path
        self._body = body
        self._lock = Lock()
        self._socket = None
        self._expires = None
        self._stop_reason = None

    def cancel(self):
        """May be called before open or from another thread during network I/O."""
        self._stop("cancelled")

    def _stop(self, reason):
        with self._lock:
            if self._stop_reason is None:
                self._stop_reason = reason
                if self._socket is not None:
                    # Wake the reader even when HTTPResponse owns a buffered makefile.
                    with suppress(OSError):
                        self._socket.shutdown(socket.SHUT_RDWR)

    def _check(self):
        with self._lock:
            if self._stop_reason is not None:
                raise TransportError(self._stop_reason) from None
            if monotonic() >= self._expires:
                raise TransportError("deadline") from None

    @contextmanager
    def _io(self, *, connecting=False):
        self._check()
        try:
            yield
        except socket.timeout:
            code = "connect_timeout" if connecting else "io_timeout"
        except (IncompleteRead, RemoteDisconnected):
            code = "incomplete_response"
        except (HTTPException, ValueError, OverflowError):
            code = "invalid_response"
        except OSError:
            code = "unreachable" if connecting else "connection_lost"
        else:
            code = None
        # shutdown() can surface as EOF or a platform-specific socket error.
        self._check()
        if code:
            raise TransportError(code) from None

    @contextmanager
    def open(self):
        """One owning context and reader per call. Exit releases all I/O resources."""
        target = self._transport
        ipv6 = ":" in target.host
        with self._lock:
            if self._expires is not None:
                raise TransportError("already_opened")
            self._expires = monotonic() + target.deadline
        self._check()
        try:
            sock = socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET, socket.SOCK_STREAM)
        except OSError:
            raise TransportError("unreachable") from None
        with sock:
            with self._lock:
                self._socket = sock
            # A socket idle timeout alone would let a trickling header run forever.
            timer = Timer(max(0, self._expires - monotonic()), self._stop, args=("deadline",))
            timer.daemon = True
            try:
                timer.start()
                with self._io(connecting=True):
                    sock.settimeout(min(target.connect_timeout, target.deadline))
                    sock.connect((target.host, target.port))
                host = f"[{target.host}]" if ipv6 else target.host
                headers = [
                    f"{self._method} {self._path} HTTP/1.1",
                    f"Host: {host}:{target.port}",
                    "Connection: close",
                    "Accept-Encoding: identity",
                ]
                if self._body is not None:
                    headers.extend(("Content-Type: application/json", f"Content-Length: {len(self._body)}"))
                with self._io():
                    sock.settimeout(target.io_timeout)
                    sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
                    if self._body is not None:
                        sock.sendall(self._body)
                with _LocalHTTPResponse(sock, method=self._method) as reply:
                    with self._io():
                        reply.begin()
                    self._validate_headers(reply)
                    with closing(self._chunks(reply)) as chunks:
                        yield Response(reply.status, reply.headers.get_content_type(), chunks)
            finally:
                timer.cancel()
                if timer.ident is not None:
                    timer.join()
                with self._lock:
                    self._socket = None

    def _validate_headers(self, reply):
        if 300 <= reply.status < 400:
            raise TransportError("redirect")
        if not 200 <= reply.status < 600:
            raise TransportError("invalid_response")
        lengths = reply.headers.get_all("Content-Length", [])
        transfers = reply.headers.get_all("Transfer-Encoding", [])
        encodings = reply.headers.get_all("Content-Encoding", [])
        if encodings and (len(encodings) != 1 or encodings[0].lower() != "identity"):
            raise TransportError("invalid_response")
        if transfers and (len(transfers) != 1 or not reply.chunked or lengths):
            raise TransportError("invalid_response")
        if lengths:
            length = lengths[0].strip(" \t")
            if len(lengths) != 1 or not length.isascii() or not length.isdecimal() or reply.length is None:
                raise TransportError("invalid_response")
        if reply.length is not None and reply.length > self._transport.max_response_bytes:
            raise TransportError("response_too_large")

    def _chunks(self, reply):
        remaining = self._transport.max_response_bytes
        while True:
            with self._io():
                data = reply.read1(min(16 * 1024, remaining + 1))
            if not data:
                if reply.length or (reply.chunked and not reply.isclosed()):
                    raise TransportError("incomplete_response")
                return
            if len(data) > remaining:
                raise TransportError("response_too_large")
            remaining -= len(data)
            yield data
