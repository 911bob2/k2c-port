# SPDX-License-Identifier: AGPL-3.0-or-later
"""WebSocket (RFC 6455) client and server on the standard library.

Why it exists: the browser build of the game cannot listen on a socket, so it dials out to the
test runner over a WebSocket (one text message is one automation protocol line, see
docs/port/automation.md), and the tests drive Chrome through the DevTools Protocol, which is also a
WebSocket. The project keeps to the standard library (docs/decisions.md, D5), so this module
implements the protocol itself:

    server = Server()                       # 127.0.0.1, a free port
    conn = server.accept(timeout=30)        # a browser or game dialled ws://127.0.0.1:<port>/
    conn.send_text("hello")
    kind, data = conn.recv(timeout=5)       # ("text", str) or ("binary", bytes); None on timeout

    conn = connect("ws://127.0.0.1:9222/devtools/page/...")

What is covered: the opening handshake both ways (extensions and subprotocols offered by a
browser are declined unless the server names a subprotocol it takes), masking (client frames
masked, server frames not, unmasked client frames refused), 7/16/64-bit lengths, fragmented
messages with control frames between the fragments, automatic pong replies, the close
handshake, a message size limit (close code 1009) and UTF-8 checks on text (1007). No
extensions (permessage-deflate is declined). ``LineSocket`` turns a connection into the
socket-like object ``k2c.automation.Client`` reads newline-delimited lines from.
"""
from __future__ import annotations

import base64
import hashlib
import os
import queue
import select
import socket
import ssl
import struct
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DEFAULT_MAX_MESSAGE = 64 * 1024 * 1024
MAX_HANDSHAKE = 64 * 1024

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_UNSUPPORTED = 1003
CLOSE_NO_STATUS = 1005
CLOSE_ABNORMAL = 1006
CLOSE_INVALID_DATA = 1007
CLOSE_POLICY = 1008
CLOSE_TOO_BIG = 1009
CLOSE_INTERNAL_ERROR = 1011

_RECV_CHUNK = 256 * 1024


class WebSocketError(OSError):
    """The handshake or the protocol failed. An ``OSError`` so socket-level callers catch it too."""


class HandshakeError(WebSocketError):
    """The opening handshake was refused or malformed."""


class ConnectionClosed(WebSocketError):
    """The connection is closed. ``code`` and ``reason`` come from the close frame (1006: no frame).

    ``by_peer`` is false when this side ended the connection (a ``close()`` call, or a protocol
    error found in what the peer sent).
    """

    def __init__(self, code: int, reason: str = "", *, by_peer: bool = True):
        super().__init__(f"websocket closed ({code}{': ' + reason if reason else ''})")
        self.code = code
        self.reason = reason
        self.by_peer = by_peer


class _ProtocolViolation(Exception):
    def __init__(self, code: int, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def accept_key(key: str) -> str:
    """The ``Sec-WebSocket-Accept`` value for a ``Sec-WebSocket-Key``."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def mask(data: bytes, key: bytes) -> bytes:
    """XOR ``data`` with the repeated 4-byte ``key``, on big integers rather than a byte loop."""
    n = len(data)
    if n == 0:
        return b""
    pad = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(pad, "little")).to_bytes(n, "little")


def _valid_close_code(code: int) -> bool:
    return code in (1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014) or 3000 <= code <= 4999


def _read_http_head(sock: socket.socket, deadline: float) -> tuple[bytes, bytes]:
    """Reads up to the blank line; returns (head, bytes received after it)."""
    data = b""
    while b"\r\n\r\n" not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HandshakeError("handshake timed out")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            raise HandshakeError("handshake timed out") from None
        if not chunk:
            raise HandshakeError("connection closed during the handshake")
        data += chunk
        if len(data) > MAX_HANDSHAKE and b"\r\n\r\n" not in data:
            raise HandshakeError("handshake header too large")
    head, rest = data.split(b"\r\n\r\n", 1)
    return head, rest


def _parse_head(head: bytes) -> tuple[str, dict[str, str]]:
    """First line and the headers (lower-case names; repeated headers joined with ", ")."""
    lines = head.decode("iso-8859-1").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep:
            raise HandshakeError(f"malformed header line: {line!r}")
        name = name.strip().lower()
        value = value.strip()
        headers[name] = f"{headers[name]}, {value}" if name in headers else value
    return lines[0], headers


def _tokens(value: str) -> list[str]:
    return [part.strip().lower() for part in value.split(",") if part.strip()]


class Connection:
    """One open WebSocket, client or server side.

    ``recv`` may run on one thread while others send: sends are serialized by a lock, receiving
    by another. Frames are parsed from an internal buffer, so a ``recv`` that times out half-way
    through a message loses nothing; the next call continues where it stopped.
    """

    def __init__(self, sock: socket.socket, *, client: bool, buffered: bytes = b"",
                 max_message_size: int = DEFAULT_MAX_MESSAGE, path: str = "/",
                 headers: dict[str, str] | None = None, subprotocol: str | None = None):
        self._sock = sock
        self._client = client
        self._buf = bytearray(buffered)
        self.max_message_size = max_message_size
        self.path = path
        self.headers = headers or {}
        self.subprotocol = subprotocol
        try:
            self.remote_address = sock.getpeername()
        except OSError:
            self.remote_address = None
        self._send_lock = threading.Lock()
        self._recv_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._fragments: list[bytes] = []
        self._fragment_opcode: int | None = None
        self._fragment_size = 0
        self._close_sent = False
        self._close_received = threading.Event()
        self._closed_error: ConnectionClosed | None = None
        self._socket_closed = False
        self.last_pong: bytes | None = None
        try:
            sock.settimeout(None)
        except OSError:
            pass

    # ---- sending ---------------------------------------------------------------------------

    def _frame(self, opcode: int, payload: bytes, fin: bool = True) -> bytes:
        n = len(payload)
        first = (0x80 if fin else 0) | opcode
        mask_bit = 0x80 if self._client else 0
        if n < 126:
            header = struct.pack("!BB", first, mask_bit | n)
        elif n < 65536:
            header = struct.pack("!BBH", first, mask_bit | 126, n)
        else:
            header = struct.pack("!BBQ", first, mask_bit | 127, n)
        if self._client:
            key = os.urandom(4)
            return header + key + mask(payload, key)
        return header + payload

    def _send_frame(self, opcode: int, payload: bytes, fin: bool = True) -> None:
        frame = self._frame(opcode, payload, fin)
        with self._send_lock:
            if self._socket_closed or (opcode != OP_CLOSE and self._close_sent):
                raise self._closed_exception(CLOSE_NORMAL, "the connection is closing")
            try:
                self._sock.sendall(frame)
            except OSError as error:
                raise ConnectionClosed(CLOSE_ABNORMAL, f"send failed: {error}", by_peer=False) from error

    def send_text(self, text: str) -> None:
        self._send_frame(OP_TEXT, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self._send_frame(OP_BINARY, bytes(data))

    def send_fragments(self, parts: list[bytes], *, text: bool = False) -> None:
        """Sends one message as several frames (for tests of peers' reassembly)."""
        if not parts:
            parts = [b""]
        frames = []
        for index, part in enumerate(parts):
            opcode = (OP_TEXT if text else OP_BINARY) if index == 0 else OP_CONTINUATION
            frames.append(self._frame(opcode, bytes(part), fin=index == len(parts) - 1))
        with self._send_lock:
            try:
                self._sock.sendall(b"".join(frames))
            except OSError as error:
                raise ConnectionClosed(CLOSE_ABNORMAL, f"send failed: {error}", by_peer=False) from error

    def ping(self, payload: bytes = b"") -> None:
        if len(payload) > 125:
            raise ValueError("a ping payload is at most 125 bytes")
        self._send_frame(OP_PING, payload)

    # ---- receiving -------------------------------------------------------------------------

    def recv(self, timeout: float | None = None) -> tuple[str, str | bytes] | None:
        """The next message: ``("text", str)`` or ``("binary", bytes)``; None when ``timeout`` ran out.

        Raises ``ConnectionClosed`` once the connection is closed (by the peer's close frame, a
        protocol error, or the socket ending).
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._recv_lock:
            while True:
                if self._closed_error is not None:
                    raise self._closed_exception()
                try:
                    message = self._next_message()
                except _ProtocolViolation as violation:
                    self._fail(violation.code, violation.reason)
                    continue
                if message is not None:
                    return message
                if not self._fill(deadline):
                    return None

    def _fill(self, deadline: float | None) -> bool:
        """Reads more bytes into the buffer; False on timeout."""
        while True:
            pending = getattr(self._sock, "pending", None)
            if not (pending and pending()):
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                try:
                    ready, _, _ = select.select([self._sock], [], [], remaining)
                except (OSError, ValueError):
                    self._lost("socket closed")
                    return True
                if not ready:
                    if deadline is not None and time.monotonic() >= deadline:
                        return False
                    continue
            try:
                chunk = self._sock.recv(_RECV_CHUNK)
            except ssl.SSLWantReadError:
                continue
            except (BlockingIOError, InterruptedError):
                continue
            except OSError as error:
                self._lost(f"receive failed: {error}")
                return True
            if not chunk:
                self._lost("connection lost without a close frame")
                return True
            self._buf += chunk
            return True

    def _closed_exception(self, code: int = CLOSE_ABNORMAL, reason: str = "socket closed") -> ConnectionClosed:
        """A fresh exception for the recorded close (raising one instance repeatedly grows its traceback)."""
        known = self._closed_error
        if known is None:
            return ConnectionClosed(code, reason, by_peer=False)
        return ConnectionClosed(known.code, known.reason, by_peer=known.by_peer)

    def _lost(self, reason: str) -> None:
        with self._state_lock:
            if self._closed_error is None:
                self._closed_error = ConnectionClosed(CLOSE_ABNORMAL, reason, by_peer=not self._close_sent)
        self._close_received.set()
        self._close_socket()

    def _next_message(self) -> tuple[str, str | bytes] | None:
        """Parses frames from the buffer until a whole data message is there (or the buffer runs out)."""
        while True:
            frame = self._parse_frame()
            if frame is None:
                return None
            fin, opcode, payload = frame
            if opcode >= 0x8:
                self._control(opcode, payload)
                if self._closed_error is not None:
                    raise self._closed_exception()
                continue
            if opcode == OP_CONTINUATION:
                if self._fragment_opcode is None:
                    raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "continuation frame without a message")
                self._fragments.append(payload)
                if not fin:
                    continue
                opcode = self._fragment_opcode
                payload = b"".join(self._fragments)
                self._fragments = []
                self._fragment_opcode = None
                self._fragment_size = 0
            elif self._fragment_opcode is not None:
                raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "new message inside a fragmented message")
            elif not fin:
                self._fragment_opcode = opcode
                self._fragments = [payload]
                continue
            if opcode == OP_TEXT:
                try:
                    return "text", payload.decode("utf-8")
                except UnicodeDecodeError:
                    raise _ProtocolViolation(CLOSE_INVALID_DATA, "text message is not valid UTF-8") from None
            return "binary", payload

    def _parse_frame(self) -> tuple[bool, int, bytes] | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        b0, b1 = buf[0], buf[1]
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "reserved bits set (no extension was agreed)")
        opcode = b0 & 0x0F
        if opcode not in (OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG):
            raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, f"unknown opcode {opcode:#x}")
        masked = bool(b1 & 0x80)
        if not self._client and not masked:
            raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "client frame is not masked")
        if self._client and masked:
            raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "server frame is masked")
        length = b1 & 0x7F
        offset = 2
        if length == 126:
            if len(buf) < 4:
                return None
            length = struct.unpack_from("!H", buf, 2)[0]
            offset = 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length = struct.unpack_from("!Q", buf, 2)[0]
            if length >> 63:
                raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "frame length has the high bit set")
            offset = 10
        if opcode >= 0x8:
            if not fin:
                raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "fragmented control frame")
            if length > 125:
                raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "control frame longer than 125 bytes")
        else:
            already = self._fragment_size if opcode == OP_CONTINUATION else 0
            if already + length > self.max_message_size:
                raise _ProtocolViolation(CLOSE_TOO_BIG, f"message larger than {self.max_message_size} bytes")
        key = b""
        if masked:
            if len(buf) < offset + 4:
                return None
            key = bytes(buf[offset:offset + 4])
            offset += 4
        end = offset + length
        if len(buf) < end:
            return None
        payload = bytes(buf[offset:end])
        del buf[:end]
        if masked:
            payload = mask(payload, key)
        if opcode < 0x8 and (opcode == OP_CONTINUATION or not fin):
            self._fragment_size += length
        return fin, opcode, payload

    def _control(self, opcode: int, payload: bytes) -> None:
        if opcode == OP_PING:
            try:
                self._send_frame(OP_PONG, payload)
            except ConnectionClosed:
                pass
        elif opcode == OP_PONG:
            self.last_pong = payload
        elif opcode == OP_CLOSE:
            if len(payload) == 1:
                raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, "close frame with a 1-byte payload")
            code, reason = CLOSE_NO_STATUS, ""
            if len(payload) >= 2:
                code = struct.unpack("!H", payload[:2])[0]
                if not _valid_close_code(code):
                    raise _ProtocolViolation(CLOSE_PROTOCOL_ERROR, f"invalid close code {code}")
                try:
                    reason = payload[2:].decode("utf-8")
                except UnicodeDecodeError:
                    raise _ProtocolViolation(CLOSE_INVALID_DATA, "close reason is not valid UTF-8") from None
            with self._state_lock:
                answer = not self._close_sent
                self._close_sent = True
                if self._closed_error is None:
                    self._closed_error = ConnectionClosed(code, reason, by_peer=answer)
            if answer:
                try:
                    self._sock.sendall(self._frame(OP_CLOSE, payload[:2]))
                except OSError:
                    pass
            self._close_received.set()
            self._close_socket()

    def _fail(self, code: int, reason: str) -> None:
        """Fails the connection after a protocol error: close frame with ``code``, then the socket."""
        with self._state_lock:
            send = not self._close_sent
            self._close_sent = True
            if self._closed_error is None:
                self._closed_error = ConnectionClosed(code, reason, by_peer=False)
        if send:
            try:
                with self._send_lock:
                    self._sock.sendall(self._frame(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:120]))
            except OSError:
                pass
        self._close_received.set()
        self._close_socket()

    # ---- closing ---------------------------------------------------------------------------

    def close(self, code: int = CLOSE_NORMAL, reason: str = "", *, timeout: float = 2.0) -> None:
        """Starts the close handshake and waits up to ``timeout`` for the peer's close frame.

        If another thread is in ``recv``, that thread receives the answer and this call only
        waits for it; the socket is closed either way when the call returns.
        """
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
        with self._state_lock:
            send = not self._close_sent and not self._socket_closed
            self._close_sent = True
        if send:
            try:
                with self._send_lock:
                    self._sock.sendall(self._frame(OP_CLOSE, payload))
            except OSError:
                pass
        if not self._socket_closed and timeout > 0:
            deadline = time.monotonic() + timeout
            if self._recv_lock.acquire(timeout=0.05):
                try:
                    while self._closed_error is None and not self._close_received.is_set():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        try:
                            self._next_message()
                        except _ProtocolViolation:
                            break
                        except ConnectionClosed:
                            break
                        if self._closed_error is None and not self._fill(deadline):
                            break
                finally:
                    self._recv_lock.release()
            else:
                self._close_received.wait(max(0.0, deadline - time.monotonic()))
        with self._state_lock:
            if self._closed_error is None:
                self._closed_error = ConnectionClosed(code, reason, by_peer=False)
        self._close_socket()

    def _close_socket(self) -> None:
        with self._state_lock:
            if self._socket_closed:
                return
            self._socket_closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    @property
    def closed(self) -> bool:
        return self._close_sent or self._socket_closed or self._closed_error is not None

    @property
    def close_code(self) -> int | None:
        return None if self._closed_error is None else self._closed_error.code

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---- client ---------------------------------------------------------------------------------

def connect(url: str, *, timeout: float = 10.0, headers: dict[str, str] | None = None, origin: str | None = None,
            subprotocols: list[str] | None = None, max_message_size: int = DEFAULT_MAX_MESSAGE,
            ssl_context: ssl.SSLContext | None = None) -> Connection:
    """Opens a client connection to a ``ws://`` or ``wss://`` URL.

    No ``Origin`` header is sent unless ``origin`` is given (Chrome's DevTools endpoint accepts
    connections without one).
    """
    parts = urlsplit(url)
    if parts.scheme not in ("ws", "wss"):
        raise ValueError(f"not a ws:// or wss:// URL: {url}")
    host = parts.hostname
    if not host:
        raise ValueError(f"no host in {url}")
    secure = parts.scheme == "wss"
    port = parts.port or (443 if secure else 80)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    deadline = time.monotonic() + timeout
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as error:
        raise HandshakeError(f"could not connect to {host}:{port}: {error}") from error
    try:
        if secure:
            context = ssl_context or ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = f"[{host}]" if ":" in host else host
        if parts.port and parts.port != (443 if secure else 80):
            host_header += f":{parts.port}"
        lines = [f"GET {path} HTTP/1.1", f"Host: {host_header}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if origin:
            lines.append(f"Origin: {origin}")
        if subprotocols:
            lines.append(f"Sec-WebSocket-Protocol: {', '.join(subprotocols)}")
        for name, value in (headers or {}).items():
            lines.append(f"{name}: {value}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1"))
        head, rest = _read_http_head(sock, deadline)
        status_line, response = _parse_head(head)
        status = status_line.split(" ", 2)
        if len(status) < 2 or status[1] != "101":
            raise HandshakeError(f"server refused the upgrade: {status_line}")
        upgrade_ok = response.get("upgrade", "").lower() == "websocket"
        if not upgrade_ok or "upgrade" not in _tokens(response.get("connection", "")):
            raise HandshakeError("server response lacks the Upgrade/Connection headers")
        if response.get("sec-websocket-accept") != accept_key(key):
            raise HandshakeError("server answered with a wrong Sec-WebSocket-Accept")
        if response.get("sec-websocket-extensions"):
            raise HandshakeError("server chose an extension that was not offered: "
                                 + response["sec-websocket-extensions"])
        chosen = response.get("sec-websocket-protocol") or None
        if chosen and chosen not in (subprotocols or []):
            raise HandshakeError(f"server chose a subprotocol that was not offered: {chosen}")
    except BaseException:
        sock.close()
        raise
    return Connection(sock, client=True, buffered=rest, max_message_size=max_message_size, path=path,
                      headers=response, subprotocol=chosen)


# ---- server ---------------------------------------------------------------------------------

class Server:
    """Listens for WebSocket clients; ``accept()`` hands out connections whose handshake is done.

    A background thread accepts TCP connections and runs each handshake on its own short-lived
    thread, so several clients (two browser instances, say) can dial in at once; finished
    connections wait in a queue for ``accept``. ``path``, when given, is the only request path
    taken (others get 404). ``subprotocols`` lists the subprotocols this side speaks; the first
    one the client offers is chosen, others are ignored. Extensions are never accepted.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, path: str | None = None,
                 subprotocols: list[str] | None = None, max_message_size: int = DEFAULT_MAX_MESSAGE,
                 handshake_timeout: float = 10.0, backlog: int = 16,
                 origin_check: Callable[[str | None], bool] | None = None):
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self._listener = socket.socket(family, socket.SOCK_STREAM)
        if os.name == "nt":
            self._listener.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        else:
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind((host, port))
        self._listener.listen(backlog)
        self.host = host
        self.port: int = self._listener.getsockname()[1]
        self.path = path
        self.subprotocols = list(subprotocols or [])
        self.max_message_size = max_message_size
        self.handshake_timeout = handshake_timeout
        self.origin_check = origin_check
        self.refused: list[str] = []
        self._queue: queue.Queue[Connection] = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(target=self._accept_loop, name="k2c-websocket-accept", daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else ("::1" if self.host == "::" else self.host)
        host = f"[{host}]" if ":" in host else host
        return f"ws://{host}:{self.port}{self.path or '/'}"

    def _accept_loop(self) -> None:
        while not self._closed:
            try:
                ready, _, _ = select.select([self._listener], [], [], 0.2)
                if not ready:
                    continue
                sock, _ = self._listener.accept()
            except (OSError, ValueError):
                if self._closed:
                    return
                time.sleep(0.05)
                continue
            threading.Thread(target=self._handshake, args=(sock,), name="k2c-websocket-handshake",
                             daemon=True).start()

    def _reject(self, sock: socket.socket, status: str, why: str, extra: str = "") -> None:
        self.refused.append(why)
        body = why.encode("utf-8")
        try:
            sock.sendall(f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n{extra}"
                         f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("iso-8859-1") + body)
        except OSError:
            pass
        sock.close()

    def _handshake(self, sock: socket.socket) -> None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            head, rest = _read_http_head(sock, time.monotonic() + self.handshake_timeout)
            request_line, headers = _parse_head(head)
        except (HandshakeError, OSError, UnicodeDecodeError) as error:
            self.refused.append(str(error))
            sock.close()
            return
        parts = request_line.split(" ")
        if len(parts) != 3 or parts[0] != "GET" or not parts[2].startswith("HTTP/1."):
            return self._reject(sock, "400 Bad Request", f"not a WebSocket upgrade request: {request_line!r}")
        target = parts[1]
        path = target.split("?", 1)[0]
        if self.path is not None and path != self.path:
            return self._reject(sock, "404 Not Found", f"no WebSocket endpoint at {path}")
        if headers.get("upgrade", "").lower() != "websocket" or "upgrade" not in _tokens(headers.get("connection", "")):
            return self._reject(sock, "426 Upgrade Required", "missing Upgrade: websocket", "Upgrade: websocket\r\n")
        if headers.get("sec-websocket-version") != "13":
            return self._reject(sock, "426 Upgrade Required", "only WebSocket version 13 is supported",
                                "Sec-WebSocket-Version: 13\r\n")
        key = headers.get("sec-websocket-key", "")
        try:
            valid_key = len(base64.b64decode(key, validate=True)) == 16
        except (ValueError, TypeError):
            valid_key = False
        if not valid_key:
            return self._reject(sock, "400 Bad Request", "bad Sec-WebSocket-Key")
        if self.origin_check is not None and not self.origin_check(headers.get("origin")):
            return self._reject(sock, "403 Forbidden", f"origin refused: {headers.get('origin')}")
        offered = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        chosen = next((p for p in offered if p in self.subprotocols), None)
        lines = ["HTTP/1.1 101 Switching Protocols", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Accept: {accept_key(key)}"]
        if chosen:
            lines.append(f"Sec-WebSocket-Protocol: {chosen}")
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1"))
        except OSError as error:
            self.refused.append(str(error))
            sock.close()
            return
        connection = Connection(sock, client=False, buffered=rest, max_message_size=self.max_message_size,
                                path=target, headers=headers, subprotocol=chosen)
        if self._closed:
            connection.close(CLOSE_GOING_AWAY, timeout=0)
            return
        self._queue.put(connection)

    def accept(self, timeout: float | None = None) -> Connection | None:
        """The next connection whose handshake is complete; None when ``timeout`` runs out."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        """Stops listening and closes connections nobody accepted yet (accepted ones stay open)."""
        self._closed = True
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(2)
        while True:
            try:
                self._queue.get_nowait().close(CLOSE_GOING_AWAY, timeout=0)
            except queue.Empty:
                break

    def __enter__(self) -> "Server":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---- line adapter ---------------------------------------------------------------------------

class LineSocket:
    """A ``Connection`` seen as the socket ``k2c.automation.Client`` reads lines from.

    Each line written (bytes up to ``\\n``) goes out as one text message without the newline;
    each message received comes back as its UTF-8 bytes plus ``\\n`` (binary messages are taken
    as one line too). ``recv`` returns ``b""`` once the connection closed normally (codes 1000,
    1001, 1005, or a close this side started) and raises the ``ConnectionClosed`` (an ``OSError``)
    otherwise. Timeouts follow socket semantics: ``settimeout(None)`` blocks, a number raises
    ``TimeoutError`` from ``recv`` when nothing arrived in time.
    """

    def __init__(self, connection: Connection):
        self.connection = connection
        self._timeout: float | None = None
        self._read = bytearray()
        self._write = bytearray()
        self._write_lock = threading.Lock()

    def settimeout(self, value: float | None) -> None:
        self._timeout = value

    def gettimeout(self) -> float | None:
        return self._timeout

    def setblocking(self, flag: bool) -> None:
        self._timeout = None if flag else 0.0

    def setsockopt(self, *args) -> None:
        """Accepted and ignored (the WebSocket's own TCP socket already has TCP_NODELAY)."""

    def getpeername(self):
        return self.connection.remote_address

    def sendall(self, data: bytes) -> None:
        with self._write_lock:
            self._write += data
            while True:
                end = self._write.find(b"\n")
                if end < 0:
                    break
                line = bytes(self._write[:end])
                del self._write[:end + 1]
                self.connection.send_text(line.decode("utf-8"))

    def send(self, data: bytes) -> int:
        self.sendall(data)
        return len(data)

    def recv(self, bufsize: int) -> bytes:
        if not self._read:
            try:
                message = self.connection.recv(self._timeout)
            except ConnectionClosed as closed:
                if closed.code in (CLOSE_NORMAL, CLOSE_GOING_AWAY, CLOSE_NO_STATUS) or not closed.by_peer:
                    return b""
                raise
            if message is None:
                raise TimeoutError("timed out")
            kind, data = message
            self._read += (data.encode("utf-8") if kind == "text" else data) + b"\n"
        chunk = bytes(self._read[:bufsize])
        del self._read[:bufsize]
        return chunk

    def shutdown(self, how: int = socket.SHUT_RDWR) -> None:
        if not self.connection.closed:
            self.connection.close(timeout=1.0)

    def close(self) -> None:
        if not self.connection.closed:
            self.connection.close(timeout=1.0)
        else:
            self.connection._close_socket()

    def fileno(self) -> int:
        return -1
