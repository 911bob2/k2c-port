# SPDX-License-Identifier: AGPL-3.0-or-later
"""The automation client over the browser transport: the game dials a WebSocket server.

The fake game below plays the browser build's side: it connects to the runner's
``k2c.websocket.Server`` and speaks protocol v1 with one text message per line, as the TCP fake
game in test_automation.py does with one line per message.
"""
import json
import threading
import time
import unittest

from k2c import websocket
from k2c.automation import AutomationError, Client

TOKEN = "s3cret"


class FakeWebGame:
    """A thread that dials ``url`` like the browser build and answers a few commands."""

    def __init__(self, url: str, *, delay: float = 0.0):
        self.url = url
        self.received: list[dict] = []
        self.kinds: list[str] = []
        self.conn: websocket.Connection | None = None
        self.close_code: int | None = None
        self._thread = threading.Thread(target=self._run, args=(delay,), daemon=True)
        self._thread.start()

    def _send(self, message: dict) -> None:
        self.conn.send_text(json.dumps(message))

    def _run(self, delay: float) -> None:
        time.sleep(delay)
        self.conn = websocket.connect(self.url, timeout=5, origin="http://127.0.0.1:8000")
        authenticated = False
        while True:
            try:
                message = self.conn.recv()
            except websocket.ConnectionClosed as closed:
                self.close_code = closed.code
                return
            kind, data = message
            self.kinds.append(kind)
            message = json.loads(data)
            self.received.append(message)
            if not authenticated:
                if message.get("token") != TOKEN:
                    self._send({"id": 0, "ok": False, "error": "bad token"})
                    self.conn.close(1008, "bad token", timeout=1)
                    return
                authenticated = True
                self._send({"event": "boot", "protocol": 1, "platform": "WebGLPlayer"})
                continue
            rid, cmd = message.get("id"), message.get("cmd")
            if cmd == "ping":
                self._send({"id": rid, "ok": True, "protocol": 1, "frame": 7})
            elif cmd == "skip_time":
                self._send({"event": "day", "day": 2})
                reply = {"id": rid, "ok": True, "hours": message["hours"], "day": 2}
                threading.Timer(0.2, self._send, (reply,)).start()
            elif cmd == "state":
                self._send({"id": rid, "ok": True, "program_state": "RunningGame", "day": 1})
            elif cmd == "quit":
                self._send({"id": rid, "ok": True})
                self.conn.close(1001, "quit", timeout=1)
                return
            else:
                self._send({"id": rid, "ok": False, "error": f"unknown cmd '{cmd}'"})

    def join(self) -> None:
        self._thread.join(5)


class WebSocketClientTests(unittest.TestCase):
    def setUp(self):
        self.server = websocket.Server()
        self.addCleanup(self.server.close)

    def accept(self, token=TOKEN, **kwargs) -> tuple[Client, FakeWebGame]:
        game = FakeWebGame(self.server.url)
        self.addCleanup(game.join)
        client = Client.accept(self.server, token, timeout=5, **kwargs)
        self.addCleanup(client.close)
        return client, game

    def test_token_first_then_boot(self):
        client, game = self.accept()
        self.assertEqual(game.received[0], {"token": TOKEN})
        self.assertEqual(client.events[0], {**client.events[0], "event": "boot", "platform": "WebGLPlayer"})

    def test_request_reply_and_event_round_trip(self):
        client, game = self.accept()
        self.assertEqual(client.ping()["frame"], 7)
        self.assertEqual(client.state()["program_state"], "RunningGame")
        self.assertEqual(client.skip_time(5)["day"], 2)
        self.assertEqual(client.wait_event("day")["day"], 2)
        self.assertEqual([m["id"] for m in game.received if "cmd" in m], [1, 2, 3])
        self.assertEqual(set(game.kinds), {"text"})
        with self.assertRaisesRegex(AutomationError, "unknown cmd"):
            client.request("explode")

    def test_wrong_token_is_reported(self):
        game = FakeWebGame(self.server.url)
        self.addCleanup(game.join)
        with self.assertRaises(AutomationError):
            Client.accept(self.server, "wrong", timeout=5)

    def test_game_closing_ends_waits(self):
        client, game = self.accept()
        client.quit()
        with self.assertRaises(AutomationError):
            client.wait_event("never", timeout=2)
        self.assertTrue(client.closed)

    def test_client_close_does_the_close_handshake(self):
        client, game = self.accept()
        client.close()
        game.join()
        self.assertEqual(game.close_code, 1000)

    def test_accept_waits_for_a_late_game(self):
        game = FakeWebGame(self.server.url, delay=0.5)
        self.addCleanup(game.join)
        client = Client.accept(self.server, TOKEN, timeout=5)
        self.addCleanup(client.close)
        self.assertTrue(client.ping()["ok"])

    def test_accept_passes_over_connections_the_game_gave_up_on(self):
        # The game hangs up when no token line comes within ten seconds and dials again; a runner
        # that answers late finds the abandoned connections first.
        for _ in range(2):
            websocket.connect(self.server.url, timeout=5).close(1000, "gave up", timeout=1)
        game = FakeWebGame(self.server.url, delay=0.3)
        self.addCleanup(game.join)
        client = Client.accept(self.server, TOKEN, timeout=10)
        self.addCleanup(client.close)
        self.assertTrue(client.ping()["ok"])

    def test_accept_says_how_the_last_connection_ended(self):
        game = FakeWebGame(self.server.url)
        self.addCleanup(game.join)
        with self.assertRaisesRegex(AutomationError, "no game dialled .*the last connection ended"):
            Client.accept(self.server, "wrong", timeout=2)

    def test_accept_times_out_and_notices_a_dead_game(self):
        with self.assertRaisesRegex(AutomationError, "no game dialled"):
            Client.accept(self.server, TOKEN, timeout=0.3)
        with self.assertRaisesRegex(AutomationError, "exited"):
            Client.accept(self.server, TOKEN, timeout=5, alive=lambda: False)


if __name__ == "__main__":
    unittest.main()
