# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser WebSocket library of the mod (port/web-shell/lib/k2c_ws.jslib) under Node, against a server.

Node's global WebSocket stands in for the browser's; the server is ``k2c.websocket.Server``, the
one the test runner uses for the browser build's automation channel. tests/js/k2c_ws.test.js
plays the C# side (poll, take into a heap buffer) and this file plays the server: text and binary
both ways, 1 MiB messages, a close from each side with code and reason, a port nobody listens on
and the bound on what a socket queues. Skipped when Node is missing.
"""
import json
import shutil
import socket
import subprocess
import threading
import unittest
from pathlib import Path

from k2c import layout
from k2c import websocket

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def pattern(n: int) -> bytes:
    return bytes((i * 7 + 3) & 255 for i in range(n))


def checksum(data: bytes) -> int:
    value = 0
    for byte in data:
        value = (value * 31 + byte) & 0xFFFFFFFF
    return value


class EchoServer:
    """Answers the commands tests/js/k2c_ws.test.js sends; records how each connection closed."""

    def __init__(self):
        self.server = websocket.Server(path="/echo")
        self.closes: list[tuple[int, str, bool]] = []
        self.errors: list[str] = []
        self._stop = False
        self._threads: list[threading.Thread] = []
        self._acceptor = threading.Thread(target=self._accept, daemon=True)
        self._acceptor.start()

    def _accept(self) -> None:
        while not self._stop:
            conn = self.server.accept(timeout=0.2)
            if conn is None:
                continue
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            thread.start()
            self._threads.append(thread)

    def _serve(self, conn: websocket.Connection) -> None:
        try:
            while True:
                try:
                    message = conn.recv(timeout=30)
                except websocket.ConnectionClosed as closed:
                    self.closes.append((closed.code, closed.reason, closed.by_peer))
                    return
                if message is None:
                    self.errors.append("idle connection")
                    conn.close(timeout=1)
                    return
                kind, data = message
                if kind == "binary":
                    conn.send_text(f"got {len(data)} {checksum(data)}")
                    conn.send_binary(data)
                    continue
                command, _, argument = data.partition(":")
                if command == "echo":
                    conn.send_text(argument)
                elif command == "bin":
                    conn.send_binary(pattern(int(argument)))
                elif command == "close":
                    code, _, reason = argument.partition(":")
                    conn.close(int(code), reason, timeout=2)
                    self.closes.append((int(code), reason, False))
                    return
                elif command == "flood":
                    count, _, size = argument.partition(":")
                    for _ in range(int(count)):
                        conn.send_binary(b"\x01" * int(size))
                else:
                    self.errors.append(f"unknown command {data!r}")
        except Exception as error:  # noqa: BLE001 - reported to the test
            self.errors.append(repr(error))

    def close(self) -> None:
        self._stop = True
        self._acceptor.join(2)
        for thread in self._threads:
            thread.join(5)
        self.server.close()


def dead_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(NODE, "needs node")
class WebSocketLibraryTest(unittest.TestCase):
    def test_against_a_server(self):
        echo = EchoServer()
        try:
            done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_ws.test.js"),
                                   str(layout.WEB_SHELL / "lib" / "k2c_ws.jslib"), echo.server.url,
                                   f"ws://127.0.0.1:{dead_port()}/nobody"],
                                  capture_output=True, text=True, timeout=120)
        finally:
            echo.close()
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-3000:])
        report = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertTrue(report["ok"])
        self.assertEqual(echo.errors, [])
        codes = sorted(code for code, _, _ in echo.closes)
        # 4001 from the page, 4321 from the server, 1005 for a code the browser may not send,
        # 4009 for the overflow, 1000 from Free.
        self.assertEqual(codes, sorted([4001, 4321, 1005, 4009, 1000]), echo.closes)
        self.assertIn((4001, "bye from js", True), echo.closes)
        self.assertEqual(report["closeThere"], [4321, "server says bye"])
        self.assertEqual(report["refusedCode"], 1005)


if __name__ == "__main__":
    unittest.main()
