# SPDX-License-Identifier: AGPL-3.0-or-later
"""Client for the game-side automation channel, protocol v1 (see docs/port/automation.md).

    from k2c.automation import Client
    with Client.connect("127.0.0.1", port, token) as game:
        game.wait_event("boot")
        print(game.state())
        game.new_game()
        game.timescale(20)
        game.skip_time(24)
        game.save()
        game.quit()

The same client drives a desktop rig instance directly and an Android build through
``adb forward tcp:<port> tcp:<port>``. Transport: TCP, newline-delimited UTF-8 JSON. The first
line the client sends is ``{"token": ...}``; requests are ``{"id": N, "cmd": ...}``; replies
carry the same id and ``ok``; anything with an ``event`` key is an unsolicited event.

The browser build cannot listen, so it dials out instead: ``Client.accept(server, token)`` waits
on a ``k2c.websocket.Server`` and speaks the same protocol with one WebSocket text message per
line (``k2c.websocket.LineSocket``).
"""
from __future__ import annotations

import hashlib
import json
import socket
import threading
import time
from typing import Any, Callable

from k2c import websocket

PROTOCOL = 1
GATE_PROPERTY = "debug.k2c.automation"


def gate_value(port: int, token: str) -> str:
    """The value that switches automation on, with the token given as its SHA-256.

    This is the form a device takes: the value goes into a system property that every app on the
    device can read, so it must not hold the token itself. ``port`` 0 means "no listener" (only
    the saves screen's test actions are wanted).
    """
    return f"{port}:sha256={hashlib.sha256(token.encode('utf-8')).hexdigest()}"


class AutomationError(RuntimeError):
    """The game refused a request, or the channel failed."""


class Client:
    def __init__(self, sock: socket.socket | websocket.LineSocket):
        self._sock = sock
        self._lock = threading.Condition()
        self._replies: dict[int, dict] = {}
        self._events: list[dict] = []
        self._next_id = 0
        self._closed = False
        self._error: str | None = None
        self._reader = threading.Thread(target=self._read_loop, name="k2c-automation-reader", daemon=True)
        self._reader.start()

    # ---- connection -------------------------------------------------------------------------

    @classmethod
    def connect(cls, host: str, port: int, token: str, *, timeout: float = 60.0,
                alive: Callable[[], bool] | None = None, wait_boot: bool = True) -> "Client":
        """Connect, retrying until the game listens (or ``alive()`` turns false), and authenticate.

        With ``wait_boot`` the call returns only after the game's ``boot`` event arrived, which
        the game sends to each client right after a correct token.
        """
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if alive is not None and not alive():
                raise AutomationError("the game exited before its automation channel came up")
            try:
                sock = socket.create_connection((host, port), timeout=2.0)
                break
            except OSError as error:
                last_error = error
                time.sleep(0.25)
        else:
            raise AutomationError(f"could not connect to {host}:{port} within {timeout:.0f}s: {last_error}")
        sock.settimeout(None)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return cls._authenticate(sock, token, deadline=deadline, wait_boot=wait_boot)

    @classmethod
    def accept(cls, server: "websocket.Server", token: str, *, timeout: float = 60.0,
               alive: Callable[[], bool] | None = None, wait_boot: bool = True) -> "Client":
        """Wait for a game that dials out (the browser build) and authenticate it.

        In a browser the game cannot listen, so it opens a WebSocket to ``server`` (a
        ``k2c.websocket.Server`` the runner listens on); one text message is one protocol line.
        From here on everything is as with ``connect``: the token line goes first, then the
        ``boot`` event is awaited when ``wait_boot``.
        """
        deadline = time.monotonic() + timeout
        given_up: Exception | None = None
        while True:
            if alive is not None and not alive():
                raise AutomationError("the game exited before it dialled the automation server")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AutomationError(f"no game dialled {server.url} within {timeout:.0f}s"
                                      + (f" (the last connection ended: {given_up})" if given_up else ""))
            connection = server.accept(timeout=min(0.5, remaining))
            if connection is None:
                continue
            # The game waits ten seconds for the token line and then hangs up and dials again, so
            # a runner that answers late finds connections the game has already given up on in
            # the queue. Those are passed over; the game's next call is the one to take.
            try:
                return cls._authenticate(websocket.LineSocket(connection), token, deadline=deadline, wait_boot=wait_boot)
            except (AutomationError, OSError) as error:
                given_up = error

    @classmethod
    def _authenticate(cls, sock, token: str, *, deadline: float, wait_boot: bool) -> "Client":
        """The part of connecting shared by both transports: token line first, then ``boot``."""
        client = cls(sock)
        try:
            client._send({"token": token})
            if wait_boot:
                client.wait_event("boot", timeout=max(5.0, deadline - time.monotonic()))
        except BaseException:
            client.close()
            raise
        return client

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._lock.notify_all()
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def closed(self) -> bool:
        return self._closed

    # ---- wire -------------------------------------------------------------------------------

    def _send(self, message: dict) -> None:
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self._sock.sendall(data)
        except OSError as error:
            raise AutomationError(f"send failed: {error}") from error

    def _read_loop(self) -> None:
        buffer = b""
        try:
            while True:
                chunk = self._sock.recv(65536)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.strip():
                        self._dispatch(line)
        except OSError as error:
            self._error = str(error)
        with self._lock:
            self._closed = True
            self._lock.notify_all()

    def _dispatch(self, line: bytes) -> None:
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(message, dict):
            return
        with self._lock:
            if "event" in message:
                message["_received"] = time.monotonic()
                self._events.append(message)
            elif "id" in message:
                self._replies[message["id"]] = message
            self._lock.notify_all()

    # ---- requests and events ----------------------------------------------------------------

    def request(self, cmd: str, *, timeout: float = 30.0, check: bool = True, **params: Any) -> dict:
        """Send one command and wait for its reply. Raises AutomationError on ``ok: false``."""
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        self._send({"id": request_id, "cmd": cmd, **params})
        deadline = time.monotonic() + timeout
        with self._lock:
            while request_id not in self._replies:
                if self._closed:
                    raise AutomationError(f"connection closed while waiting for '{cmd}'"
                                          + (f" ({self._error})" if self._error else ""))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AutomationError(f"no reply to '{cmd}' within {timeout:.0f}s")
                self._lock.wait(remaining)
            reply = self._replies.pop(request_id)
        if check and not reply.get("ok", False):
            raise AutomationError(f"{cmd}: {reply.get('error', 'failed')}")
        return reply

    @property
    def events(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def wait_event(self, name: str, predicate: Callable[[dict], bool] | None = None, *,
                   timeout: float = 30.0, since: int = 0) -> dict:
        """First event called ``name`` (from index ``since`` on) that satisfies ``predicate``."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while True:
                for event in self._events[since:]:
                    if event.get("event") == name and (predicate is None or predicate(event)):
                        return event
                if self._closed:
                    raise AutomationError(f"connection closed while waiting for event '{name}'")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AutomationError(f"no '{name}' event within {timeout:.0f}s")
                self._lock.wait(remaining)

    # ---- commands ---------------------------------------------------------------------------

    def ping(self) -> dict:
        return self.request("ping")

    def state(self) -> dict:
        return self.request("state")

    def new_game(self, timeout: float = 200.0) -> dict:
        return self.request("new_game", timeout=timeout)

    def timescale(self, value: float) -> dict:
        return self.request("timescale", value=value)

    def skip_time(self, hours: float, timeout: float | None = None) -> dict:
        return self.request("skip_time", hours=hours, timeout=timeout or 60.0 + hours * 2)

    def save(self, timeout: float = 30.0) -> dict:
        return self.request("save", timeout=timeout)

    def quit(self) -> dict:
        return self.request("quit")

    # ---- multiplayer (docs/port/multiplayer.md) --------------------------------------------------

    def host(self, relay: str, *, wait: float = 60.0, timeout: float = 150.0) -> dict:
        """Opens a relay room and makes the running game host it; the reply carries ``code``."""
        return self.request("host", relay=relay, wait=wait, timeout=timeout)

    def join(self, relay: str, code: str, *, wait: float = 120.0, timeout: float = 420.0, check: bool = True) -> dict:
        """Joins a room; replies once the game plays in the host's world (or with the mapped error)."""
        return self.request("join", relay=relay, code=code, wait=wait, timeout=timeout, check=check)

    def leave(self) -> dict:
        return self.request("leave")

    def net_state(self) -> dict:
        return self.request("net_state")

    def hash(self) -> dict:
        return self.request("hash")

    def hash_stream(self, interval: float) -> dict:
        """Host in a session: paired samples every ``interval`` s (0 stops); clients answer by themselves."""
        return self.request("hash_stream", interval=interval)

    def perturb(self, what: str = "days") -> dict:
        """Test hook: makes this side's state diverge (see docs/port/multiplayer.md)."""
        return self.request("perturb", what=what)

    def rulers_invulnerable(self, on: bool = True) -> dict:
        """Test hook: the monarchs cannot be hurt (call it on the host; long unattended runs)."""
        return self.request("rulers_invulnerable", value=1 if on else 0)

    def events_named(self, name: str, since: int = 0) -> list[dict]:
        with self._lock:
            return [event for event in self._events[since:] if event.get("event") == name]
