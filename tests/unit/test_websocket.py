# SPDX-License-Identifier: AGPL-3.0-or-later
"""The standard-library WebSocket (k2c/websocket.py): client against server on loopback."""
import base64
import os
import socket
import struct
import threading
import time
import unittest

from k2c import websocket
from k2c.websocket import ConnectionClosed, LineSocket, Server, connect


class EchoServer:
    """A ``Server`` whose accepted connections echo every message back from their own thread."""

    def __init__(self, **kwargs):
        self.server = Server(**kwargs)
        self.connections: list[websocket.Connection] = []
        self.closes: list[ConnectionClosed] = []
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop:
            conn = self.server.accept(timeout=0.1)
            if conn is not None:
                self.connections.append(conn)
                threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    def _echo(self, conn: websocket.Connection) -> None:
        while True:
            try:
                message = conn.recv()
            except ConnectionClosed as closed:
                self.closes.append(closed)
                return
            kind, data = message
            try:
                (conn.send_text if kind == "text" else conn.send_binary)(data)
            except ConnectionClosed:
                return

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.server.port}/echo"

    def stop(self) -> None:
        self._stop = True
        self._thread.join(2)
        self.server.close()
        for conn in self.connections:
            conn.close(timeout=0)


def raw_client(port: int) -> tuple[socket.socket, bytes]:
    """A plain TCP socket that did the handshake by hand; returns it and any bytes after the head."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    data = b""
    while b"\r\n\r\n" not in data:
        data += sock.recv(4096)
    head, rest = data.split(b"\r\n\r\n", 1)
    assert websocket.accept_key(key).encode() in head, head
    return sock, rest


def raw_frame(opcode: int, payload: bytes, *, fin: bool = True, masked: bool = True) -> bytes:
    n = len(payload)
    first = (0x80 if fin else 0) | opcode
    bit = 0x80 if masked else 0
    if n < 126:
        header = struct.pack("!BB", first, bit | n)
    elif n < 65536:
        header = struct.pack("!BBH", first, bit | 126, n)
    else:
        header = struct.pack("!BBQ", first, bit | 127, n)
    if not masked:
        return header + payload
    key = os.urandom(4)
    return header + key + websocket.mask(payload, key)


def read_frame(sock: socket.socket, buffered: bytes = b"") -> tuple[int, bytes, bytes]:
    """One unmasked server frame: (opcode, payload, leftover)."""
    data = buffered

    def need(count: int) -> None:
        nonlocal data
        while len(data) < count:
            chunk = sock.recv(65536)
            if not chunk:
                raise EOFError
            data += chunk

    need(2)
    opcode, length, offset = data[0] & 0x0F, data[1] & 0x7F, 2
    if length == 126:
        need(4)
        length, offset = struct.unpack_from("!H", data, 2)[0], 4
    elif length == 127:
        need(10)
        length, offset = struct.unpack_from("!Q", data, 2)[0], 10
    need(offset + length)
    return opcode, data[offset:offset + length], data[offset + length:]


class EchoTests(unittest.TestCase):
    def setUp(self):
        self.echo = EchoServer()
        self.addCleanup(self.echo.stop)

    def client(self, **kwargs) -> websocket.Connection:
        conn = connect(self.echo.url, timeout=5, **kwargs)
        self.addCleanup(conn.close, timeout=0.5)
        return conn

    def test_text_and_binary_echo(self):
        conn = self.client()
        conn.send_text("hello, wörld")
        self.assertEqual(conn.recv(timeout=5), ("text", "hello, wörld"))
        conn.send_binary(b"\x00\x01\xff")
        self.assertEqual(conn.recv(timeout=5), ("binary", b"\x00\x01\xff"))
        conn.send_text("")
        self.assertEqual(conn.recv(timeout=5), ("text", ""))

    def test_length_boundaries(self):
        conn = self.client()
        for size in (125, 126, 127, 65535, 65536, 70000):
            payload = os.urandom(size)
            conn.send_binary(payload)
            self.assertEqual(conn.recv(timeout=5), ("binary", payload), size)

    def test_large_binary_message(self):
        conn = self.client()
        payload = os.urandom(20 * 1024 * 1024)
        start = time.monotonic()
        conn.send_binary(payload)
        kind, data = conn.recv(timeout=30)
        elapsed = time.monotonic() - start
        self.assertEqual(kind, "binary")
        self.assertEqual(len(data), len(payload))
        self.assertTrue(data == payload)
        self.assertLess(elapsed, 10.0)

    def test_masking_is_fast(self):
        data = os.urandom(16 * 1024 * 1024)
        start = time.monotonic()
        masked = websocket.mask(data, b"\x01\x02\x03\x04")
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(masked[:4], bytes(b ^ k for b, k in zip(data[:4], b"\x01\x02\x03\x04")))
        self.assertEqual(websocket.mask(masked, b"\x01\x02\x03\x04"), data)

    def test_recv_timeout_returns_none(self):
        conn = self.client()
        start = time.monotonic()
        self.assertIsNone(conn.recv(timeout=0.2))
        self.assertGreaterEqual(time.monotonic() - start, 0.15)
        conn.send_text("still there")
        self.assertEqual(conn.recv(timeout=5), ("text", "still there"))

    def test_ping_gets_pong(self):
        conn = self.client()
        conn.ping(b"abc")
        conn.send_text("after ping")
        self.assertEqual(conn.recv(timeout=5), ("text", "after ping"))
        self.assertEqual(conn.last_pong, b"abc")

    def test_close_handshake_with_code_and_reason(self):
        conn = connect(self.echo.url, timeout=5)
        conn.close(4001, "done here")
        self.assertTrue(conn.closed)
        for _ in range(50):
            if self.echo.closes:
                break
            time.sleep(0.05)
        self.assertEqual((self.echo.closes[0].code, self.echo.closes[0].reason), (4001, "done here"))
        self.assertTrue(self.echo.closes[0].by_peer)
        with self.assertRaises(ConnectionClosed):
            conn.recv(timeout=1)
        with self.assertRaises(ConnectionClosed):
            conn.send_text("too late")

    def test_two_clients_at_once(self):
        first, second = self.client(), self.client()
        first.send_text("one")
        second.send_text("two")
        self.assertEqual(second.recv(timeout=5), ("text", "two"))
        self.assertEqual(first.recv(timeout=5), ("text", "one"))

    def test_concurrent_senders(self):
        conn = self.client()
        def send(tag):
            for i in range(50):
                conn.send_text(f"{tag}{i}")
        threads = [threading.Thread(target=send, args=(t,)) for t in "ab"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        got = {conn.recv(timeout=5)[1] for _ in range(100)}
        self.assertEqual(got, {f"{t}{i}" for t in "ab" for i in range(50)})


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.close)

    def test_server_closes_and_client_sees_code(self):
        result = {}

        def run():
            conn = self.server.accept(timeout=5)
            conn.send_text("bye soon")
            conn.close(1001, "going")
            result["closed"] = conn.closed

        thread = threading.Thread(target=run)
        thread.start()
        conn = connect(f"ws://127.0.0.1:{self.server.port}/", timeout=5)
        self.assertEqual(conn.recv(timeout=5), ("text", "bye soon"))
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual((caught.exception.code, caught.exception.reason), (1001, "going"))
        thread.join(5)
        self.assertTrue(result["closed"])

    def test_fragmented_message_with_ping_between(self):
        sock, rest = raw_client(self.server.port)
        self.addCleanup(sock.close)
        conn = self.server.accept(timeout=5)
        self.addCleanup(conn.close, timeout=0)
        sock.sendall(raw_frame(websocket.OP_TEXT, "frag".encode(), fin=False)
                     + raw_frame(websocket.OP_PING, b"p")
                     + raw_frame(websocket.OP_CONTINUATION, "men".encode(), fin=False)
                     + raw_frame(websocket.OP_CONTINUATION, "ted ü".encode()))
        self.assertEqual(conn.recv(timeout=5), ("text", "fragmented ü"))
        opcode, payload, _ = read_frame(sock, rest)
        self.assertEqual((opcode, payload), (websocket.OP_PONG, b"p"))

    def test_fragment_split_inside_a_utf8_sequence(self):
        sock, _ = raw_client(self.server.port)
        self.addCleanup(sock.close)
        conn = self.server.accept(timeout=5)
        self.addCleanup(conn.close, timeout=0)
        encoded = "ü".encode()
        sock.sendall(raw_frame(websocket.OP_TEXT, encoded[:1], fin=False)
                     + raw_frame(websocket.OP_CONTINUATION, encoded[1:]))
        self.assertEqual(conn.recv(timeout=5), ("text", "ü"))

    def test_byte_at_a_time_delivery(self):
        sock, _ = raw_client(self.server.port)
        self.addCleanup(sock.close)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn = self.server.accept(timeout=5)
        self.addCleanup(conn.close, timeout=0)
        frame = raw_frame(websocket.OP_BINARY, b"x" * 300)
        pieces = [frame[i:i + 97] for i in range(0, len(frame), 97)]
        for piece in pieces[:-1]:
            sock.sendall(piece)
            self.assertIsNone(conn.recv(timeout=0.01))
        sock.sendall(pieces[-1])
        self.assertEqual(conn.recv(timeout=5), ("binary", b"x" * 300))

    def test_unmasked_client_frame_is_refused(self):
        sock, rest = raw_client(self.server.port)
        self.addCleanup(sock.close)
        conn = self.server.accept(timeout=5)
        sock.sendall(raw_frame(websocket.OP_TEXT, b"plain", masked=False))
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1002)
        self.assertFalse(caught.exception.by_peer)
        opcode, payload, _ = read_frame(sock, rest)
        self.assertEqual(opcode, websocket.OP_CLOSE)
        self.assertEqual(struct.unpack("!H", payload[:2])[0], 1002)

    def test_invalid_utf8_is_refused(self):
        sock, rest = raw_client(self.server.port)
        self.addCleanup(sock.close)
        conn = self.server.accept(timeout=5)
        sock.sendall(raw_frame(websocket.OP_TEXT, b"\xff\xfe"))
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1007)
        opcode, payload, _ = read_frame(sock, rest)
        self.assertEqual(struct.unpack("!H", payload[:2])[0], 1007)

    def test_too_large_message_is_refused(self):
        server = Server(max_message_size=1000)
        self.addCleanup(server.close)
        client = connect(f"ws://127.0.0.1:{server.port}/", timeout=5)
        self.addCleanup(client.close, timeout=0)
        conn = server.accept(timeout=5)
        client.send_binary(b"y" * 1000)
        self.assertEqual(conn.recv(timeout=5), ("binary", b"y" * 1000))
        client.send_binary(b"z" * 1001)
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1009)
        with self.assertRaises(ConnectionClosed) as seen:
            client.recv(timeout=5)
        self.assertEqual(seen.exception.code, 1009)

    def test_too_large_fragmented_message_is_refused(self):
        server = Server(max_message_size=100)
        self.addCleanup(server.close)
        client = connect(f"ws://127.0.0.1:{server.port}/", timeout=5)
        self.addCleanup(client.close, timeout=0)
        conn = server.accept(timeout=5)
        client.send_fragments([b"a" * 60, b"b" * 60])
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1009)

    def test_continuation_without_start_is_refused(self):
        sock, _ = raw_client(self.server.port)
        self.addCleanup(sock.close)
        conn = self.server.accept(timeout=5)
        sock.sendall(raw_frame(websocket.OP_CONTINUATION, b"x"))
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1002)

    def test_peer_vanishing_gives_1006(self):
        sock, _ = raw_client(self.server.port)
        conn = self.server.accept(timeout=5)
        sock.close()
        with self.assertRaises(ConnectionClosed) as caught:
            conn.recv(timeout=5)
        self.assertEqual(caught.exception.code, 1006)

    def test_browser_style_handshake_is_tolerated(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(sock.close)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /game?x=1 HTTP/1.1\r\nHost: 127.0.0.1:{self.server.port}\r\n"
                      "Connection: keep-alive, Upgrade\r\n"
                      "Pragma: no-cache\r\nUpgrade: websocket\r\nOrigin: http://127.0.0.1:8000\r\n"
                      f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n"
                      "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits\r\n"
                      "Sec-WebSocket-Protocol: chat, superchat\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(4096)
        text = head.decode().lower()
        self.assertTrue(text.startswith("http/1.1 101"))
        self.assertNotIn("sec-websocket-extensions", text)
        self.assertNotIn("sec-websocket-protocol", text)
        conn = self.server.accept(timeout=5)
        self.addCleanup(conn.close, timeout=0)
        self.assertEqual(conn.path, "/game?x=1")
        self.assertEqual(conn.headers["origin"], "http://127.0.0.1:8000")

    def test_subprotocol_is_chosen_when_named(self):
        server = Server(subprotocols=["k2c"])
        self.addCleanup(server.close)
        client = connect(f"ws://127.0.0.1:{server.port}/", timeout=5, subprotocols=["other", "k2c"])
        self.addCleanup(client.close, timeout=0)
        self.assertEqual(client.subprotocol, "k2c")
        conn = server.accept(timeout=5)
        self.addCleanup(conn.close, timeout=0)
        self.assertEqual(conn.subprotocol, "k2c")

    def test_path_check(self):
        server = Server(path="/automation")
        self.addCleanup(server.close)
        with self.assertRaisesRegex(websocket.HandshakeError, "404"):
            connect(f"ws://127.0.0.1:{server.port}/elsewhere", timeout=5)
        client = connect(f"ws://127.0.0.1:{server.port}/automation", timeout=5)
        self.addCleanup(client.close, timeout=0)
        conn = server.accept(timeout=5)
        self.assertIsNotNone(conn)
        conn.close(timeout=0)

    def test_plain_http_request_is_refused(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertIn(b"426", sock.recv(4096))
        self.assertIsNone(self.server.accept(timeout=0.2))

    def test_accept_times_out(self):
        start = time.monotonic()
        self.assertIsNone(self.server.accept(timeout=0.2))
        self.assertLess(time.monotonic() - start, 2)

    def test_many_clients_dial_at_once(self):
        clients = []
        threads = [threading.Thread(target=lambda: clients.append(connect(self.server.url, timeout=5)))
                   for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        accepted = [self.server.accept(timeout=5) for _ in range(6)]
        self.assertTrue(all(accepted))
        for conn in clients + accepted:
            conn.close(timeout=0)


class LineSocketTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.close)
        self.remote = connect(self.server.url, timeout=5)
        self.lines = LineSocket(self.server.accept(timeout=5))
        # Cleanups run last-in first-out: the remote starts the close, the line socket answers it.
        self.addCleanup(self.lines.close)
        self.addCleanup(self.remote.close, timeout=0)

    def test_several_lines_in_one_sendall_are_separate_messages(self):
        self.lines.sendall(b'{"a":1}\n{"b":2}\n{"c"')
        self.assertEqual(self.remote.recv(timeout=5), ("text", '{"a":1}'))
        self.assertEqual(self.remote.recv(timeout=5), ("text", '{"b":2}'))
        self.assertIsNone(self.remote.recv(timeout=0.1))
        self.lines.sendall(b':3}\n')
        self.assertEqual(self.remote.recv(timeout=5), ("text", '{"c":3}'))

    def test_messages_come_back_as_lines_with_partial_reads(self):
        self.remote.send_text('{"event":"boot"}')
        self.remote.send_text("ü")
        self.assertEqual(self.lines.recv(5), b'{"eve')
        self.assertEqual(self.lines.recv(100), b'nt":"boot"}\n')
        self.assertEqual(self.lines.recv(100), "ü\n".encode())

    def test_timeout_and_normal_close(self):
        self.lines.settimeout(0.1)
        with self.assertRaises(TimeoutError):
            self.lines.recv(100)
        self.lines.settimeout(None)
        self.remote.close(1000, timeout=0)
        self.assertEqual(self.lines.recv(100), b"")

    def test_abnormal_close_raises_oserror(self):
        self.remote.close(4000, "broken", timeout=0)
        with self.assertRaises(OSError):
            self.lines.recv(100)

    def test_shutdown_from_another_thread_ends_a_blocked_recv(self):
        result = []
        reader = threading.Thread(target=lambda: result.append(self.lines.recv(100)))
        reader.start()
        time.sleep(0.1)

        def answer():
            try:
                self.remote.recv(timeout=5)
            except ConnectionClosed:
                pass

        peer = threading.Thread(target=answer)
        peer.start()
        self.lines.shutdown(socket.SHUT_RDWR)
        self.lines.close()
        reader.join(5)
        peer.join(5)
        self.assertEqual(result, [b""])


if __name__ == "__main__":
    unittest.main()
