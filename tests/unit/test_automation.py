# SPDX-License-Identifier: AGPL-3.0-or-later
"""The automation client (k2c/automation.py) against a fake game speaking protocol v1."""
import json
import socket
import threading
import time
import unittest

from k2c.automation import AutomationError, Client

TOKEN = "s3cret"


class FakeGame:
    """Loopback server that behaves like the mod's automation channel."""

    def __init__(self, start_delay: float = 0.0):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self.received: list[dict] = []
        self.connections = 0
        self._conns: list[socket.socket] = []
        self._listener = None
        self._stop = False
        self._thread = threading.Thread(target=self._serve, args=(start_delay,), daemon=True)
        self._thread.start()

    def _serve(self, start_delay: float) -> None:
        time.sleep(start_delay)
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", self.port))
        self._listener.listen()
        self._listener.settimeout(0.2)
        while not self._stop:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                continue
            self.connections += 1
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    @staticmethod
    def _send(conn, message: dict) -> None:
        conn.sendall((json.dumps(message) + "\n").encode())

    def _client(self, conn: socket.socket) -> None:
        self._conns.append(conn)
        reader = conn.makefile("rb")
        authenticated = False
        for raw in reader:
            message = json.loads(raw)
            self.received.append(message)
            if not authenticated:
                if message.get("token") != TOKEN:
                    self._send(conn, {"id": 0, "ok": False, "error": "bad token"})
                    conn.close()
                    return
                authenticated = True
                self._send(conn, {"event": "boot", "protocol": 1, "mod_version": "test"})
                continue
            rid, cmd = message.get("id"), message.get("cmd")
            if cmd == "ping":
                self._send(conn, {"id": rid, "ok": True, "protocol": 1, "frame": 7})
            elif cmd == "skip_time":
                # Deferred reply: events first, the reply some time later, out of order with others.
                self._send(conn, {"event": "day", "day": 2})
                threading.Timer(0.2, self._send, (conn, {"id": rid, "ok": True, "hours": message["hours"], "day": 2})).start()
            elif cmd == "state":
                self._send(conn, {"id": rid, "ok": True, "program_state": "RunningGame", "day": 1})
            elif cmd == "quit":
                self._send(conn, {"id": rid, "ok": True})
                conn.close()
                return
            elif cmd == "host":
                self._send(conn, {"event": "net_session", "previous": "Idle", "state": "Connecting"})
                self._send(conn, {"id": rid, "ok": True, "code": "K7MP3Q", "relay": message["relay"], "state": "Hosting"})
            elif cmd == "join":
                if message.get("code") == "K7MP3Q":
                    self._send(conn, {"id": rid, "ok": True, "state": "Connected", "game_state": "NetworkClientPlaying"})
                else:
                    self._send(conn, {"id": rid, "ok": False, "error": "room_not_found"})
            elif cmd == "silence":
                pass
            else:
                self._send(conn, {"id": rid, "ok": False, "error": f"unknown cmd '{cmd}'"})

    def stop(self) -> None:
        self._stop = True
        self._thread.join(2)
        if self._listener is not None:
            self._listener.close()
        for conn in self._conns:
            conn.close()


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.game = FakeGame()
        self.addCleanup(self.game.stop)

    def connect(self, token=TOKEN, **kwargs) -> Client:
        client = Client.connect("127.0.0.1", self.game.port, token, timeout=5, **kwargs)
        self.addCleanup(client.close)
        return client

    def test_token_is_sent_first_and_boot_event_awaited(self):
        client = self.connect()
        self.assertEqual(self.game.received[0], {"token": TOKEN})
        self.assertEqual(client.events[0]["event"], "boot")

    def test_wrong_token_is_reported(self):
        with self.assertRaises(AutomationError):
            self.connect(token="wrong")

    def test_requests_get_increasing_ids_and_matching_replies(self):
        client = self.connect()
        self.assertEqual(client.ping()["frame"], 7)
        self.assertEqual(client.state()["program_state"], "RunningGame")
        ids = [m["id"] for m in self.game.received if "cmd" in m]
        self.assertEqual(ids, [1, 2])

    def test_deferred_reply_and_event_ordering(self):
        client = self.connect()
        reply = client.skip_time(5)
        self.assertEqual(reply["day"], 2)
        self.assertEqual(client.wait_event("day")["day"], 2)

    def test_error_reply_raises(self):
        client = self.connect()
        with self.assertRaisesRegex(AutomationError, "unknown cmd"):
            client.request("explode")
        reply = client.request("explode", check=False)
        self.assertFalse(reply["ok"])

    def test_timeout_without_reply(self):
        client = self.connect()
        with self.assertRaisesRegex(AutomationError, "no reply"):
            client.request("silence", timeout=0.3)

    def test_closed_connection_fails_pending_waits(self):
        client = self.connect()
        client.quit()
        with self.assertRaises(AutomationError):
            client.wait_event("never", timeout=2)

    def test_multiplayer_commands_send_their_parameters(self):
        client = self.connect()
        hosted = client.host("ws://relay.test/v1/ws")
        self.assertEqual(hosted["code"], "K7MP3Q")
        self.assertEqual(client.events_named("net_session")[0]["state"], "Connecting")
        self.assertEqual(client.join("ws://relay.test/v1/ws", "K7MP3Q")["state"], "Connected")
        missing = client.join("ws://relay.test/v1/ws", "222222", check=False)
        self.assertEqual(missing["error"], "room_not_found")
        with self.assertRaisesRegex(AutomationError, "room_not_found"):
            client.join("ws://relay.test/v1/ws", "222222")
        sent = [m for m in self.game.received if m.get("cmd") in ("host", "join")]
        self.assertEqual(sent[0]["relay"], "ws://relay.test/v1/ws")
        self.assertEqual(sent[0]["wait"], 60.0)
        self.assertEqual(sent[1]["code"], "K7MP3Q")
        self.assertNotIn("timeout", sent[1])
        self.assertNotIn("check", sent[1])

    def test_wait_event_times_out(self):
        client = self.connect()
        with self.assertRaisesRegex(AutomationError, "no 'state' event"):
            client.wait_event("state", timeout=0.2)


class ConnectRetries(unittest.TestCase):
    def test_connect_waits_for_a_late_listener(self):
        game = FakeGame(start_delay=0.8)
        self.addCleanup(game.stop)
        client = Client.connect("127.0.0.1", game.port, TOKEN, timeout=10)
        self.addCleanup(client.close)
        self.assertTrue(client.ping()["ok"])

    def test_connect_gives_up_when_the_game_died(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with self.assertRaisesRegex(AutomationError, "exited"):
            Client.connect("127.0.0.1", port, TOKEN, timeout=5, alive=lambda: False)


if __name__ == "__main__":
    unittest.main()
