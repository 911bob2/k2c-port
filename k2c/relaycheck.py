# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check a deployed relay from the outside, through whatever proxy stands in front of it.

    python -m k2c relaycheck wss://relay.example.org
    python -m k2c relaycheck KEY@relay.example.org        # a closed server (or the key in K2C_RELAYCHECK_KEY)
    python -m k2c relaycheck ws://127.0.0.1:8080          # a local server: checks the tool, not the deployment

Each step is named and ends ``ok``, ``FAIL``, ``info`` (worth knowing, not a fault) or ``skipped``,
with a sentence that says what is wrong and where to fix it: a setting of the proxy host (Nginx Proxy
Manager), a setting of the server (its ``K2C_RELAY_*`` variables) or the network (DNS, firewall, router).

The steps: the certificate (name, expiry, TLS version), port 80 redirecting to https, ``/healthz``
(a K2C relay, its protocol, open or closed), the web root's first page and ``release.json`` with
their headers (when the server has a web root), that no account API answers on a server without accounts,
that ``/metrics`` is not public, the WebSocket upgrade on ``/v1/ws``, a host and two clients
exchanging frames after the host's connection was idle longer than a proxy's usual 60 s timeout,
and the STUN server on UDP 3478.

Only requests that are safe against a live server are made; the rooms it opens close when it
disconnects. A key is sent only inside the handshake, never in a URL or a header, and is written
nowhere. The outcome goes to ``work/reports/relay-deployment/report.json`` and ``report.txt`` for the
verification report; a target that is not public (plain ws/http, a loopback or private address) goes
to ``work/reports/relay-deployment-local/`` instead, so a test run never replaces the deployment's
evidence.
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import hashlib
import http.client
import json
import os
import queue
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from .androidsdk import ToolError
from . import version

ROOT = Path(__file__).resolve().parents[1]
REPORT_DIR = ROOT / "work" / "reports" / "relay-deployment"
LOCAL_REPORT_DIR = ROOT / "work" / "reports" / "relay-deployment-local"
REPORT = REPORT_DIR / "report.json"
KEY_ENV = "K2C_RELAYCHECK_KEY"
USER_AGENT = "k2c-relaycheck"
WS_PATH = "/v1/ws"
SERVICE = "k2c-relay"
PROTOCOL = version.RELAY_PROTOCOL
STUN_PORT = 3478
CERT_FAIL_DAYS = 14
CERT_WARN_DAYS = 30

OK, FAIL, INFO, SKIP = "ok", "FAIL", "info", "skipped"
PROXY, SERVER, NETWORK = "proxy setting", "server setting", "network"
PROXY_OR_SERVER = "proxy or server setting"

#: What the relay's web root puts on every file (services/relay/internal/web, ``fileHeaders``).
FILE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}
#: Headers a caching proxy adds; the relay sends none of them.
CACHE_MARKS = ("X-Cache-Status", "X-Proxy-Cache", "X-Cache", "Cache-Status", "Age", "Expires")
#: Account API paths, which a relay without accounts must not answer. A public relay with its optional
#: accounts (docs/services/accounts.md) answers them, so they are asked only of a server whose
#: ``/api/v1/config`` does not say whether it has accounts.
PRIVATE_PATHS = ("/api/v1/me", "/api/v1/saves/current", "/api/v1/devices")
#: The public relay's account settings: ``{"accounts": false}``, or ``true`` with the registration state.
CONFIG_PATH = "/api/v1/config"

NOT_CHECKED = [
    "that the server counts each client's own address and not the proxy's (K2C_RELAY_TRUST_PROXY, "
    "K2C_RELAY_TRUSTED_PROXIES): the server's log must show real client prefixes, not the proxy's address",
    "the limits themselves (connection, room and byte rates): tripping them from outside would lock this machine "
    "out of the server for a while",
]


class CheckError(RuntimeError):
    """A target the tool cannot check (a malformed address)."""


# ---- addresses -------------------------------------------------------------------------------

def _split_key(address: str) -> tuple[str, str | None]:
    """The address without a ``KEY@`` user part, and the key (None without one)."""
    text = address.strip()
    scheme, sep, rest = text.partition("://")
    if not sep:
        scheme, rest = "", text
    netloc, slash, path = rest.partition("/")
    key = None
    if "@" in netloc:
        key, netloc = netloc.rsplit("@", 1)
        key = urllib.parse.unquote(key) or None
    joined = netloc + slash + path
    return (f"{scheme}://{joined}" if sep else joined), key


def normalize(address: str) -> tuple[str, str]:
    """``(websocket url, health url)`` for an address given as ws(s)://host[/path], http(s)://host, a bare
    host name, or any of these with a ``KEY@`` in front of the host. The WebSocket URL keeps the key as
    typed (the game takes it out itself); the health URL never carries it."""
    bare, key = _split_key(address)
    parsed = urllib.parse.urlsplit(bare if "://" in bare else "wss://" + bare)
    scheme = {"http": "ws", "https": "wss"}.get(parsed.scheme, parsed.scheme)
    if scheme not in ("ws", "wss") or not parsed.netloc:
        raise ToolError(f"'{address}' is not a relay address (expected wss://host or ws://host:port)")
    path = parsed.path if parsed.path not in ("", "/") else WS_PATH
    http = "https" if scheme == "wss" else "http"
    user = f"{key}@" if key else ""
    return f"{scheme}://{user}{parsed.netloc}{path}", f"{http}://{parsed.netloc}/healthz"


def is_public(url: str) -> bool:
    """False for addresses that only this machine or this network can reach."""
    import ipaddress
    host = urllib.parse.urlsplit(url).hostname or ""
    if host in ("localhost", "") or host.endswith(".local") or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return not (address.is_private or address.is_loopback or address.is_link_local)


@dataclasses.dataclass
class Step:
    name: str
    status: str
    detail: str
    fix: str = ""

    def line(self) -> str:
        where = f"{self.fix}: " if self.status == FAIL and self.fix else ""
        return f"[{self.status:7s}] {self.name:16s} {where}{self.detail}"


@dataclasses.dataclass
class Response:
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    def header(self, name: str) -> str:
        return self.headers.get(name, "") or ""

    def values(self, name: str) -> list[str]:
        return self.headers.get_all(name) or []

    @property
    def ctype(self) -> str:
        return self.header("Content-Type")

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None


# ---- what an answer says about where it came from -------------------------------------------

def from_relay(response: Response) -> bool:
    """True when the K2C relay itself made this answer (its health JSON, its one-line text, a file of
    its web root, or Go's plain 404)."""
    data = response.json()
    if isinstance(data, dict) and data.get("service") == SERVICE:
        return True
    body = response.body[:200]
    return (body.startswith(b"k2c-relay ") or body in (b"404 page not found\n", b"not found\n")
            or "frame-ancestors" in response.header("Content-Security-Policy"))


def proxy_page(response: Response) -> bool:
    """An error page of nginx (or OpenResty, which Nginx Proxy Manager runs)."""
    text = response.body[:4000].lower()
    server = response.header("Server").lower()
    return not from_relay(response) and (b"nginx" in text or b"openresty" in text
                                         or server.startswith(("nginx", "openresty")))


def snippet(response: Response, size: int = 120) -> str:
    import re
    text = response.body[:2000].decode("utf-8", "replace")
    text = re.sub(r"<[^>]*>", " ", text)
    text = " ".join(text.split())
    return repr(text[:size]) if text else "with an empty body"


def explain(response: Response) -> tuple[str, str]:
    """Where an unexpected answer came from and what to change, as (fix, sentence)."""
    status = response.status
    if from_relay(response):
        if status == 429:
            return NETWORK, "the relay limits connections from this address (429); wait a minute and check again"
        return SERVER, f"the relay answered {status} {snippet(response)}"
    if status == 502:
        return PROXY, ("the proxy answered 502 Bad Gateway, so it cannot reach the relay: check the proxy host's "
                       "Forward Hostname / IP and Forward Port (8080, the relay's port inside its container), that "
                       "the relay runs, and that its container is on the proxy's Docker network")
    if status == 504:
        return PROXY, ("the proxy answered 504 Gateway Timeout: the forward address does not answer (a wrong "
                       "Forward Hostname / IP, or a firewall between the proxy and the relay)")
    if proxy_page(response):
        return PROXY, (f"the proxy answered {status} itself and the request never reached the relay "
                       f"{snippet(response)}: check that a proxy host exists for this name and forwards everything "
                       f"(no custom locations)")
    return PROXY_OR_SERVER, (f"the answer ({status}, {response.ctype or 'no Content-Type'}) did not come from a K2C Port "
                             f"relay: the proxy host forwards to another service (check the Forward Port)")


# ---- the target and its connections ----------------------------------------------------------

@dataclasses.dataclass
class Target:
    scheme: str        # http or https (the WebSocket is ws or wss over it)
    host: str          # where to connect
    port: int
    name: str          # the host name: TLS name, and the Host header without a port
    host_header: str   # the Host header as sent

    @property
    def https(self) -> bool:
        return self.scheme == "https"

    @property
    def url(self) -> str:
        default = 443 if self.https else 80
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}" + ("" if self.port == default else f":{self.port}")

    @property
    def ws_url(self) -> str:
        return ("wss" if self.https else "ws") + self.url[len(self.scheme):] + WS_PATH

    @classmethod
    def parse(cls, address: str, host_header: str | None = None) -> tuple["Target", str | None]:
        """The target and the key of a ``KEY@host`` address."""
        bare, key = _split_key(address)
        parsed = urllib.parse.urlsplit(bare if "://" in bare else "https://" + bare)
        scheme = {"wss": "https", "ws": "http"}.get(parsed.scheme, parsed.scheme)
        if scheme not in ("http", "https") or not parsed.hostname:
            raise CheckError(f"'{address}' is not a relay address (expected wss://host, a host name, or "
                             f"ws://127.0.0.1:port for a local test)")
        if parsed.path not in ("", "/", WS_PATH) or parsed.query or parsed.fragment:
            raise CheckError(f"'{address}': give the server's address only, without another path or a query")
        try:
            port = parsed.port or (443 if scheme == "https" else 80)
        except ValueError as error:
            raise CheckError(f"'{address}': {error}") from None
        header = host_header or parsed.netloc
        name = urllib.parse.urlsplit("//" + header).hostname or parsed.hostname
        return cls(scheme, parsed.hostname, port, name, header), key


def _read_response(sock: socket.socket, method: str, limit: int = 1 << 20) -> Response:
    response = http.client.HTTPResponse(sock, method=method)
    try:
        response.begin()
        body = b"" if method == "HEAD" else response.read(limit)
        return Response(response.status, response.headers, body)
    finally:
        response.close()


# ---- a WebSocket client (RFC 6455), enough for the relay ------------------------------------

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocket:
    """One WebSocket over a connected socket. ``client`` masks what it sends (a client must; the
    tests use the same class unmasked as a stand-in server). Pings are answered while reading."""

    def __init__(self, sock: socket.socket, reader, client: bool = True):
        self.sock, self.reader, self.client = sock, reader, client
        self.lock = threading.Lock()

    @staticmethod
    def accept_key(key: str) -> str:
        return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()

    def send(self, opcode: int, payload: bytes = b"") -> None:
        size = len(payload)
        mask_bit = 0x80 if self.client else 0
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([mask_bit | size])
        elif size < 1 << 16:
            head += bytes([mask_bit | 126]) + struct.pack(">H", size)
        else:
            head += bytes([mask_bit | 127]) + struct.pack(">Q", size)
        if self.client:
            mask = os.urandom(4)
            payload = mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        with self.lock:
            self.sock.sendall(head + payload)

    def send_text(self, message: dict) -> None:
        self.send(OP_TEXT, json.dumps(message).encode())

    def _read(self, size: int) -> bytes:
        data = self.reader.read(size) if size else b""
        if len(data) < size:
            raise ConnectionError("the connection was closed")
        return data

    def recv(self) -> tuple[int, bytes]:
        """The next message (text, binary, close or pong); fragments are joined, pings answered."""
        message, kind = b"", None
        while True:
            first, second = self._read(2)
            opcode, size = first & 0x0F, second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            if size > 1 << 20:
                raise ValueError("a WebSocket frame over 1 MiB")
            mask = self._read(4) if second & 0x80 else None
            data = self._read(size)
            if mask:
                data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
            if opcode == OP_PING:
                self.send(OP_PONG, data)
                continue
            if opcode in (OP_PONG, OP_CLOSE):
                return opcode, data
            if opcode != 0:
                kind, message = opcode, data
            else:
                message += data
            if first & 0x80:
                return kind or OP_BINARY, message

    def close(self, code: int = 1000) -> None:
        try:
            self.send(OP_CLOSE, struct.pack(">H", code))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class RelayRefused(RuntimeError):
    def __init__(self, response: Response):
        super().__init__(f"the upgrade was answered {response.status}")
        self.response = response


class RelayError(RuntimeError):
    pass


class Peer:
    """One relay connection with a reader thread: control messages go to a queue, binary frames to a list."""

    def __init__(self, check: "RelayCheck", name: str):
        self.name = name
        self.id = 0
        self.ws, response = check.websocket()
        if self.ws is None:
            raise RelayRefused(response)
        self.events: queue.Queue = queue.Queue()
        self.frames: list[bytes] = []
        self.ended: str | None = None
        self.ended_at: float | None = None
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name=f"relaycheck-{name}", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            while True:
                opcode, data = self.ws.recv()
                if opcode == OP_TEXT:
                    try:
                        self.events.put(json.loads(data.decode("utf-8")))
                    except (UnicodeDecodeError, ValueError):
                        pass
                elif opcode == OP_BINARY:
                    with self.lock:
                        self.frames.append(data)
                elif opcode == OP_CLOSE:
                    code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                    reason = data[2:].decode("utf-8", "replace")
                    self.ended = f"closed by the other side with code {code}" + (f" ({reason})" if reason else "")
                    break
        except (OSError, ValueError) as error:
            self.ended = self.ended or f"the connection ended: {error}"
        finally:
            self.ended_at = self.ended_at or time.monotonic()

    def expect(self, op: str, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RelayError(f"the {self.name} got no '{op}' within {timeout:.0f} s"
                                 + (f"; {self.ended}" if self.ended else ""))
            try:
                event = self.events.get(timeout=min(left, 0.5))
            except queue.Empty:
                if self.ended and self.events.empty():
                    raise RelayError(f"the {self.name}'s connection ended before '{op}': {self.ended}") from None
                continue
            if event.get("op") == op:
                return event
            if event.get("op") == "error":
                raise RelayError(f"the relay refused the {self.name}: {event.get('code')} ({event.get('message')})")

    def received(self) -> list[bytes]:
        with self.lock:
            return list(self.frames)

    def close(self) -> None:
        self.ws.close()


def frame(destination: int, sequence: int) -> bytes:
    return bytes([destination]) + struct.pack(">I", sequence) + b"k2c-relaycheck"


def in_order(frames: list[bytes], source: int, count: int) -> bool:
    """The frames from ``source`` are exactly 0..count-1, in order and intact."""
    got = [struct.unpack(">I", f[1:5])[0] for f in frames if f[:1] == bytes([source]) and len(f) >= 5
           and f[5:] == b"k2c-relaycheck"]
    return got == list(range(count))


# ---- STUN ------------------------------------------------------------------------------------

STUN_COOKIE = 0x2112A442


def stun_family(packet: bytes, transaction: bytes) -> str | None:
    """The address family of the XOR-MAPPED-ADDRESS (or MAPPED-ADDRESS) in a Binding Success
    Response to ``transaction``, or None. The address itself is not read out."""
    if len(packet) < 20 or packet[8:20] != transaction:
        return None
    kind, length, cookie = struct.unpack(">HHI", packet[:8])
    if kind != 0x0101 or cookie != STUN_COOKIE or 20 + length != len(packet):
        return None
    rest = packet[20:]
    while len(rest) >= 4:
        attribute, size = struct.unpack(">HH", rest[:4])
        value = rest[4:4 + size]
        rest = rest[4 + ((size + 3) & ~3):]
        if attribute in (0x0020, 0x0001) and len(value) >= 8:
            return {1: "IPv4", 2: "IPv6"}.get(value[1])
    return None


# ---- the checks ------------------------------------------------------------------------------

class RelayCheck:
    def __init__(self, address: str, *, host_header: str | None = None, key: str | None = None,
                 stun: tuple[str, int] | None = None, idle_seconds: int = 75, timeout: float = 15.0,
                 cafile: str | None = None, http_port: int = 80, say=print):
        self.target, typed_key = Target.parse(address, host_header)
        self.key = key or typed_key
        self.host_header_given = host_header is not None
        self.stun = stun
        self.idle_seconds = idle_seconds
        self.timeout = timeout
        self.cafile = cafile
        self.http_port = http_port
        self.say = say
        self.verify = True
        self.steps: list[Step] = []
        self.facts: dict = {}
        self.open: bool | None = None

    # transport

    def context(self, alpn: tuple[str, ...] = ("http/1.1",)) -> ssl.SSLContext:
        context = ssl.create_default_context(cafile=self.cafile)
        if not self.verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        context.set_alpn_protocols(list(alpn))
        return context

    def connect(self) -> socket.socket:
        raw = socket.create_connection((self.target.host, self.target.port), timeout=self.timeout)
        if not self.target.https:
            return raw
        try:
            return self.context().wrap_socket(raw, server_hostname=self.target.name)
        except BaseException:
            raw.close()
            raise

    def _head(self, method: str, path: str, headers: dict | None) -> list[str]:
        lines = [f"{method} {path} HTTP/1.1", f"Host: {self.target.host_header}", f"User-Agent: {USER_AGENT}",
                 "Accept: */*"]
        lines += [f"{key}: {value}" for key, value in (headers or {}).items()]
        return lines

    def request(self, method: str, path: str, headers: dict | None = None) -> Response:
        lines = self._head(method, path, headers) + ["Connection: close"]
        sock = self.connect()
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            return _read_response(sock, method)
        finally:
            sock.close()

    @property
    def use_key(self) -> bool:
        """The key is sent only where it is safe: never over TLS whose certificate failed."""
        return bool(self.key) and (self.verify or not self.target.https)

    def key_withheld(self) -> str:
        return " (a key was given, but not sent: the certificate failed, see tls)" if self.key and not self.use_key else ""

    def hello(self, message: dict) -> dict:
        """A handshake message, with the key when there is one to send."""
        if self.use_key:
            message = dict(message, key=self.key)
        return message

    def websocket(self, path: str = WS_PATH) -> tuple[WebSocket | None, Response]:
        """Open a WebSocket: the socket on 101, else None and the answer."""
        key = base64.b64encode(os.urandom(16)).decode()
        lines = self._head("GET", path, None) + [
            "Upgrade: websocket", "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        sock = self.connect()
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            reader = sock.makefile("rb")
            status_line = reader.readline(65537).decode("latin-1")
            parts = status_line.split(" ", 2)
            if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
                raise ConnectionError(f"not an HTTP answer to the upgrade: {status_line[:80]!r}")
            status = int(parts[1])
            headers = http.client.parse_headers(reader)
            if status == 101:
                if headers.get("Sec-WebSocket-Accept", "") != WebSocket.accept_key(key):
                    raise ConnectionError("101 without the right Sec-WebSocket-Accept: something between rewrote the upgrade")
                sock.settimeout(None)
                return WebSocket(sock, reader), Response(101, headers, b"")
            body = b""
            try:
                length = int(headers.get("Content-Length", "-1"))
                sock.settimeout(3)
                body = reader.read(min(length, 65536)) if length >= 0 else reader.read1(65536)
            except (OSError, ValueError):
                pass
            sock.close()
            return None, Response(status, headers, body)
        except BaseException:
            sock.close()
            raise

    def add(self, name: str, status: str, detail: str, fix: str = "") -> bool:
        self.steps.append(Step(name, status, detail, fix if status == FAIL else ""))
        self.say(self.steps[-1].line())
        return status in (OK, INFO)

    def fail_with(self, name: str, response: Response, what: str) -> bool:
        fix, sentence = explain(response)
        return self.add(name, FAIL, f"{what}: {sentence}", fix)

    # 1. TLS

    def step_tls(self) -> None:
        target = self.target
        if not target.https:
            self.add("tls", SKIP, "plain ws/http target (a local test): no TLS to check; this cannot count as the deployed relay")
            return
        try:
            raw = socket.create_connection((target.host, target.port), timeout=self.timeout)
        except socket.gaierror as error:
            self.add("tls", FAIL, f"the name {target.host} does not resolve ({error}): its DNS record is missing or "
                                  f"not visible yet", NETWORK)
            return
        except OSError as error:
            self.add("tls", FAIL, f"nothing answers on {target.host}:{target.port} ({error}): the proxy does not run "
                                  f"there, or a firewall or the router does not let port {target.port} through", NETWORK)
            return
        context = ssl.create_default_context(cafile=self.cafile)
        context.set_alpn_protocols(["h2", "http/1.1"])
        try:
            tls = context.wrap_socket(raw, server_hostname=target.name)
        except ssl.SSLCertVerificationError as error:
            raw.close()
            self.verify = False
            self.add("tls", FAIL, f"the certificate is not valid for {target.name}: {error.verify_message}. In the "
                                  f"proxy host's SSL tab, request a Let's Encrypt certificate for exactly this name (and "
                                  f"check that the DNS record points here). The other steps ran without checking the "
                                  f"certificate", PROXY)
            return
        except (ssl.SSLError, OSError) as error:
            raw.close()
            self.verify = False
            self.add("tls", FAIL, f"the TLS handshake failed ({error}): the proxy host has no certificate for this "
                                  f"name, or port {target.port} does not speak TLS", PROXY)
            return
        with tls:
            cert, version, alpn = tls.getpeercert(), tls.version(), tls.selected_alpn_protocol()
        expires = ssl.cert_time_to_seconds(cert["notAfter"])
        days = (expires - time.time()) / 86400
        date = time.strftime("%Y-%m-%d", time.gmtime(expires))
        http2 = alpn == "h2"
        self.facts["tls"] = {"expires": date, "days_left": int(days), "version": version, "http2": http2}
        offered = "HTTP/2 offered" if http2 else "HTTP/2 not offered (fine: WebSocket clients use HTTP/1.1 anyway)"
        if version not in ("TLSv1.2", "TLSv1.3"):
            self.add("tls", FAIL, f"the proxy negotiated {version}; only TLS 1.2 and 1.3 are safe", PROXY)
        elif days < CERT_FAIL_DAYS:
            self.add("tls", FAIL, f"the certificate for {target.name} expires on {date}, in {days:.0f} days: Nginx "
                                  f"Proxy Manager renews Let's Encrypt certificates {CERT_WARN_DAYS} days ahead, so the "
                                  f"renewal is failing (port 80 must be open for it); renew it under SSL Certificates",
                     PROXY)
        else:
            due = "; renewal due (Nginx Proxy Manager renews it by itself)" if days < CERT_WARN_DAYS else ""
            self.add("tls", OK, f"valid for {target.name} until {date} ({days:.0f} days{due}); {version}; {offered}")

    # 2. port 80

    def step_http_redirect(self) -> None:
        target = self.target
        if not target.https:
            self.add("http-to-https", SKIP, "plain ws/http target: nothing to redirect")
            return
        try:
            sock = socket.create_connection((target.host, self.http_port), timeout=min(self.timeout, 8))
        except OSError as error:
            self.add("http-to-https", INFO, f"port {self.http_port} does not answer ({error}). The relay works without "
                                            f"it, but Let's Encrypt's renewal in Nginx Proxy Manager needs port 80 open")
            return
        try:
            sock.sendall((f"GET /healthz HTTP/1.1\r\nHost: {target.name}\r\nUser-Agent: {USER_AGENT}\r\n"
                          f"Connection: close\r\n\r\n").encode("latin-1"))
            response = _read_response(sock, "GET")
        except (OSError, http.client.HTTPException) as error:
            self.add("http-to-https", INFO, f"port {self.http_port} accepts connections but gave no HTTP answer ({error})")
            return
        finally:
            sock.close()
        location = response.header("Location")
        if response.status in (301, 302, 307, 308) and location.startswith(f"https://{target.name}"):
            self.add("http-to-https", OK, f"plain http on port {self.http_port} redirects to https ({response.status})")
        elif 200 <= response.status < 300:
            self.add("http-to-https", FAIL, f"plain http on port {self.http_port} serves the relay ({response.status}) "
                                            f"instead of redirecting: turn on Force SSL in the proxy host's SSL tab", PROXY)
        else:
            self.add("http-to-https", INFO, f"plain http on port {self.http_port} answered {response.status} "
                                            f"{('to ' + location) if location else snippet(response)}, not a redirect to "
                                            f"https://{target.name}; Force SSL in the proxy host's SSL tab does that")

    # 3. health

    def step_health(self) -> str | None:
        """None when the relay is reached, else why the later HTTP steps are skipped."""
        try:
            response = self.request("GET", "/healthz")
        except socket.gaierror as error:
            self.add("health", FAIL, f"the name {self.target.host} does not resolve ({error})", NETWORK)
            return "the relay does not answer (see health)"
        except (OSError, http.client.HTTPException) as error:
            self.add("health", FAIL, f"no answer from {self.target.url} ({error}): the proxy does not run there, or "
                                     f"a firewall blocks port {self.target.port}", NETWORK)
            return "the relay does not answer (see health)"
        data = response.json()
        if isinstance(data, dict) and data.get("status") == "shutting_down":
            self.add("health", FAIL, "the relay is shutting down (503); check again once it has restarted", SERVER)
            return "the relay is shutting down"
        if response.status == 200 and isinstance(data, dict) and data.get("status") == "ok":
            self.facts["health"] = data
            self.facts["server_version"] = str(data.get("version", ""))
            if data.get("service") != SERVICE:
                self.add("health", FAIL, f"/healthz answers ok but not as the public K2C Port relay ({data}): the server runs "
                                         f"an older relay or another server; update it", SERVER)
                return None
            if data.get("protocol") != PROTOCOL:
                self.add("health", FAIL, f"the relay speaks protocol {data.get('protocol')}, the games of this version "
                                         f"speak {PROTOCOL}", SERVER)
                return "the relay speaks another protocol"
            self.open = data.get("open") is not False
            closed = "" if self.open else (", closed (needs a key)" + ("" if self.key else "; no key given"))
            self.add("health", OK, f"/healthz: {SERVICE} version {data.get('version')!r}, protocol {PROTOCOL}"
                                   f"{', open' if self.open else closed}, up {data.get('uptime_s')} s")
            return None
        if response.status == 200:
            self.add("health", FAIL, f"/healthz answered 200 but not the relay's JSON {snippet(response)}: the proxy "
                                     f"host forwards to another service; check its Forward Port (8080)", PROXY)
            return "something other than the K2C Port relay answers"
        self.fail_with("health", response, "/healthz")
        return None if from_relay(response) else "the relay cannot be reached through the proxy (see health)"

    # 4. the web root

    def step_web_root(self) -> None:
        response = self.request("GET", "/")
        if response.status == 200 and response.body.startswith(b"k2c-relay "):
            self.add("web-root", INFO, "no web root: / answers the relay's one-line text (K2C_RELAY_WEB_ROOT is empty, "
                                       "or its folder has no index.html)")
            return
        if response.status != 200 or not response.ctype.startswith("text/html"):
            self.fail_with("web-root", response, "/")
            return
        problems = []
        for key, value in FILE_HEADERS.items():
            got = response.values(key)
            if len(got) > 1:
                problems.append(f"{key} twice ({got!r}): the proxy adds its own; remove that add_header from the "
                                f"Advanced tab")
            elif got != [value]:
                problems.append(f"{key} is {', '.join(got) or 'missing'}, the relay sends {value!r}")
        csp = response.values("Content-Security-Policy")
        if len(csp) != 1:
            problems.append(f"Content-Security-Policy {'missing' if not csp else 'twice'}: the relay sends one "
                            f"(K2C_RELAY_WEB_CSP), the proxy removes it or adds its own")
        cache = response.values("Cache-Control")
        marks = sorted(name for name in CACHE_MARKS if response.header(name))
        if cache != ["public, no-cache"] or marks:
            problems.append(f"Cache-Control {cache!r}" + (f" and {', '.join(marks)}" if marks else "") +
                            ": the proxy caches or rewrites caching; turn off Cache Assets in the proxy host's Details tab")
        if problems:
            self.add("web-root", FAIL, "the first page: " + "; ".join(problems[:4]), PROXY)
        else:
            self.add("web-root", OK, "the first page carries the relay's headers unchanged (CSP, nosniff, "
                                     "Referrer-Policy, COOP, Cache-Control public, no-cache), no caching proxy")

    def step_release(self) -> None:
        response = self.request("GET", "/release.json")
        if response.status == 404:
            self.add("release", INFO, "no /release.json here: games fall back to their built-in release address")
            return
        data = response.json()
        if response.status != 200 or not isinstance(data, dict):
            self.fail_with("release", response, "/release.json")
            return
        problems = []
        if response.header("Access-Control-Allow-Origin") != "*":
            problems.append("no Access-Control-Allow-Origin: * (browser builds on other origins cannot read it)")
        tag = response.header("ETag")
        if not tag:
            problems.append("no ETag")
        else:
            again = self.request("GET", "/release.json", {"If-None-Match": tag})
            if again.status != 304:
                problems.append(f"If-None-Match with its ETag answered {again.status}, not 304")
        if problems:
            self.add("release", FAIL, "/release.json: " + "; ".join(problems) + " (the relay sends them; the proxy "
                                      "removes or caches them)", PROXY)
        else:
            self.add("release", OK, "/release.json is readable from any origin and revalidates with its ETag (304)")

    def step_private_paths(self) -> None:
        config = self.request("GET", CONFIG_PATH)
        data = config.json() if config.status == 200 else None
        if isinstance(data, dict) and isinstance(data.get("accounts"), bool):
            if data["accounts"]:
                registration = data.get("registration")
                state = f"registration {registration}" if registration in ("open", "closed") else "registration unknown"
                self.add("accounts", OK, f"optional accounts for cloud saves ({state}); the relay needs none")
            else:
                self.add("accounts", OK, "no accounts: the server keeps nothing for players")
            return
        answered = []
        for path in PRIVATE_PATHS:
            response = self.request("GET", path)
            if response.status != 404:
                answered.append(f"{path} ({response.status})")
        if answered:
            self.add("accounts", FAIL, f"account API paths answer: {', '.join(answered)}; the server "
                                           f"runs another build, not the public relay", SERVER)
        else:
            self.add("accounts", OK, "no account API answers (accounts, saves, devices: 404)")

    def step_metrics(self) -> None:
        response = self.request("GET", "/metrics")
        if response.status == 200 and b"k2c_relay_" in response.body:
            self.add("metrics", FAIL, "/metrics is public: turn K2C_RELAY_METRICS off, or block it in the proxy host's "
                                      "Advanced tab with 'location = /metrics { return 404; }'", PROXY_OR_SERVER)
        else:
            self.add("metrics", OK, f"/metrics is not public ({response.status})")

    # 5. the relay

    def step_websocket(self) -> None:
        try:
            ws, response = self.websocket()
        except (OSError, http.client.HTTPException) as error:
            self.add("websocket", FAIL, f"the upgrade on {WS_PATH} failed ({error})", PROXY)
            return
        if ws is not None:
            try:
                ws.sock.settimeout(10)
                ws.send(OP_PING, b"relaycheck")
                while True:
                    opcode, data = ws.recv()
                    if opcode == OP_PONG:
                        break
                    if opcode == OP_CLOSE:
                        raise ConnectionError("the relay closed the connection")
            except (OSError, ValueError) as error:
                self.add("websocket", FAIL, f"the upgrade answered 101, but a WebSocket ping got no pong ({error}): "
                                            f"something between buffers or drops WebSocket frames", PROXY)
                return
            finally:
                ws.close()
            self.add("websocket", OK, f"the upgrade on {WS_PATH} answers 101 Switching Protocols through the proxy, and "
                                      f"a WebSocket ping comes back")
            return
        text = response.body.decode("utf-8", "replace")
        if response.status == 426 or "WebSocket protocol violation" in text:
            self.add("websocket", FAIL, "the relay got the upgrade request without its Upgrade header (it answered "
                                        f"{response.status}): turn on Websockets Support in the proxy host's Details tab",
                     PROXY)
        elif response.status in (400, 404) and not from_relay(response):
            self.add("websocket", FAIL, f"the proxy answered the upgrade with {response.status} itself: turn on "
                                        f"Websockets Support in the proxy host's Details tab, and check that no custom "
                                        f"location catches {WS_PATH}", PROXY)
        elif response.status == 429:
            self.add("websocket", FAIL, "the relay limits connections from this address (429): wait a minute and "
                                        "check again", NETWORK)
        else:
            self.fail_with("websocket", response, f"the upgrade on {WS_PATH}")

    def step_relay(self) -> None:
        websocket = next((s for s in self.steps if s.name == "websocket"), None)
        if websocket and websocket.status == FAIL:
            self.add("relay", SKIP, "needs the WebSocket upgrade (see websocket)")
            return
        if self.open is False and not self.use_key:
            self.add("relay", INFO, "the relay is closed and no key was given (KEY@host, or the key in "
                                    f"{KEY_ENV}); the exchange and the idle test need one" + self.key_withheld())
            return
        peers: list[Peer] = []
        try:
            host = Peer(self, "host")
            peers.append(host)
            host.ws.send_text(self.hello({"op": "host", "proto": PROTOCOL, "app": "k2c", "net": "k2c-relaycheck",
                                          "max_peers": 3}))
            code = host.expect("hosted")["code"]
            if self.idle_seconds:
                self.say(f"relaycheck: the relay gave a join code; leaving the host connection idle for "
                         f"{self.idle_seconds} s")
                started = time.monotonic()
                while time.monotonic() - started < self.idle_seconds and not host.ended:
                    time.sleep(0.5)
                if host.ended:
                    after = (host.ended_at or time.monotonic()) - started
                    raise RelayError(f"the idle host connection ended after {after:.0f} s ({host.ended}): the proxy's "
                                     f"read timeout is shorter than the relay's pings (every 20 s), or something "
                                     f"between closes quiet connections")
            host.ws.send_text({"op": "ping", "t": 1})
            host.expect("pong")
            clients = []
            for number in (1, 2):
                client = Peer(self, f"client {number}")
                peers.append(client)
                client.ws.send_text(self.hello({"op": "join", "proto": PROTOCOL, "app": "k2c", "net": "k2c-relaycheck",
                                                "code": code}))
                client.id = client.expect("joined")["peer"]
                host.expect("peer_joined")
                clients.append(client)
            count = 20
            for sequence in range(count):
                for client in clients:
                    host.ws.send(OP_BINARY, frame(client.id, sequence))
                    client.ws.send(OP_BINARY, frame(0, sequence))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                done = all(len(client.received()) >= count for client in clients) and \
                    len(host.received()) >= count * len(clients)
                if done or any(peer.ended for peer in peers):
                    break
                time.sleep(0.1)
            for client in clients:
                if not in_order(client.received(), 0, count):
                    raise RelayError(f"the {client.name} got {len(client.received())} of {count} frames from the host, "
                                     f"or not in order" + (f"; {client.ended}" if client.ended else ""))
                if not in_order(host.received(), client.id, count):
                    raise RelayError(f"the host got {sum(1 for f in host.received() if f[:1] == bytes([client.id]))} of "
                                     f"{count} frames from the {client.name}, or not in order")
            frames = len(host.received()) + sum(len(client.received()) for client in clients)
            self.facts["relay"] = {"frames": frames, "idle_seconds": self.idle_seconds, "peers": 3,
                                   "with_key": self.use_key}
            idle = (f" after the host's connection was idle for {self.idle_seconds} s"
                    + (" (longer than a proxy's usual 60 s timeout)" if self.idle_seconds > 60 else "")
                    if self.idle_seconds else "")
            self.add("relay", OK, f"a host and two clients exchanged {frames} numbered frames through the proxy, none "
                                  f"lost or out of order{idle}" + (" (with the key)" if self.use_key else ""))
        except RelayRefused as refused:
            self.fail_with("relay", refused.response, "a relay connection")
        except RelayError as error:
            text = str(error)
            if "key_required" in text:
                self.add("relay", FAIL, f"{text}: the key given is not the server's (K2C_RELAY_KEY)"
                         if self.use_key else f"{text}: the relay is closed; give its key", SERVER)
                return
            fix = NETWORK if "rate_limited" in text else (PROXY if "idle" in text else PROXY_OR_SERVER)
            self.add("relay", FAIL, text, fix)
        except (OSError, http.client.HTTPException, KeyError, ValueError) as error:
            self.add("relay", FAIL, f"the exchange through the proxy broke off: {error}", PROXY_OR_SERVER)
        finally:
            for peer in peers:
                peer.close()

    # 6. STUN

    def step_stun(self) -> None:
        if self.stun is None:
            self.add("stun", SKIP, "no STUN server to ask (a local target checks one only with --stun HOST:PORT)")
            return
        host, port = self.stun
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
        except socket.gaierror:
            try:
                infos = socket.getaddrinfo(host, port, 0, socket.SOCK_DGRAM)
            except socket.gaierror as error:
                self.add("stun", FAIL, f"the name {host} does not resolve ({error})", NETWORK)
                return
        family, address = infos[0][0], infos[0][4]
        transaction = os.urandom(12)
        request = struct.pack(">HHI", 0x0001, 0, STUN_COOKIE) + transaction
        answered = None
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            for _ in range(3):
                try:
                    sock.sendto(request, address)
                    deadline = time.monotonic() + 2
                    while answered is None and time.monotonic() < deadline:
                        packet, _ = sock.recvfrom(2048)
                        answered = stun_family(packet, transaction)
                except (socket.timeout, ConnectionResetError):
                    pass
                if answered:
                    break
            if not answered:
                self.add("stun", FAIL, f"no answer to a Binding Request from udp {host}:{port} in 3 tries: the STUN "
                                       f"server (services/stun/) is not running, or UDP {port} is closed in the host's "
                                       f"firewall or not forwarded by the router (it cannot go through the proxy)",
                         "server or network")
                return
            # What is not a Binding Request gets no answer: a Binding Success Response and a Binding Indication.
            other = os.urandom(12)
            for kind in (0x0101, 0x0011):
                sock.sendto(struct.pack(">HHI", kind, 0, STUN_COOKIE) + other, address)
            reply = None
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    packet, _ = sock.recvfrom(2048)
                except (socket.timeout, ConnectionResetError):
                    break
                if packet[8:20] != transaction:   # a late answer to a repeated request does not count
                    reply = packet
                    break
        self.facts["stun"] = {"answered": True, "family": answered}
        if reply is not None:
            self.add("stun", FAIL, f"udp {host}:{port} answered a datagram that is not a Binding Request: whatever runs "
                                   f"there is not the project's STUN server (services/stun/), which answers requests only",
                     SERVER)
        else:
            self.add("stun", OK, f"udp {host}:{port} answered a Binding Request with this machine's public address "
                                 f"(address family {answered}); datagrams that are not Binding Requests got no answer")

    # all of it

    def run(self) -> dict:
        checked = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.say(f"relaycheck: {self.target.url}" + (f" (Host: {self.target.host_header})" if self.host_header_given else ""))
        self.step_tls()
        self.step_http_redirect()
        blocked = self.step_health()
        http_steps = [("web-root", self.step_web_root), ("release", self.step_release),
                      ("accounts", self.step_private_paths), ("metrics", self.step_metrics),
                      ("websocket", self.step_websocket), ("relay", self.step_relay)]
        for name, step in http_steps:
            if blocked:
                self.add(name, SKIP, blocked)
                continue
            try:
                step()
            except (OSError, http.client.HTTPException) as error:
                self.add(name, FAIL, f"the request failed: {error}", NETWORK)
        self.step_stun()
        return self.result(checked)

    def summary(self) -> str:
        failed = [s for s in self.steps if s.status == FAIL]
        counted = [s for s in self.steps if s.status in (OK, FAIL)]
        if failed:
            return (f"{len(failed)} of {len(counted)} checks failed: "
                    + ", ".join(f"{s.name} ({s.fix})" if s.fix else s.name for s in failed))
        parts = [f"all {len(counted)} checks ok"]
        if "relay" not in self.facts:
            parts = [f"no check failed, but no relay exchange ran, so the relay is not proven"]
        if "tls" in self.facts:
            tls = self.facts["tls"]
            parts.append(f"certificate valid until {tls['expires']}, {tls['version']}")
        if "relay" in self.facts:
            relay = self.facts["relay"]
            parts.append(f"relay: host and two clients, {relay['frames']} frames after {relay['idle_seconds']} s idle")
        if "stun" in self.facts:
            parts.append(f"STUN answered ({self.facts['stun']['family']})")
        for label, status in (("notes", INFO), ("skipped", SKIP)):
            names = [s.name for s in self.steps if s.status == status]
            if names:
                parts.append(f"{label}: " + ", ".join(names))
        return "; ".join(parts)

    def result(self, checked: str) -> dict:
        public = self.target.https and is_public(self.target.url) and not self.host_header_given
        relay = self.facts.get("relay") or {}
        result = {
            "ok": not any(step.status == FAIL for step in self.steps) and "relay" in self.facts,
            "url": self.target.ws_url,
            "health_url": self.target.url + "/healthz",
            "public": public,
            "checked": checked,
            "summary": self.summary(),
            "steps": [dataclasses.asdict(step) for step in self.steps],
            "not_checked": list(NOT_CHECKED),
            "open": self.open,
            # The fields the verification report reads (k2c/report.py, item_backend).
            "health": self.facts.get("health"),
            "frames_received": relay.get("frames"),
            "idle_seconds": self.idle_seconds,
        }
        if self.host_header_given:
            result["host_header"] = self.target.host_header
        for key in ("server_version", "tls", "relay", "stun"):
            if key in self.facts:
                result[key] = self.facts[key]
        return result


def render(result: dict) -> str:
    lines = [f"relaycheck {result['url']}  {result['checked']}"
             + ("" if result["public"] else "  (not public: a local or test target, not the deployed relay)")]
    if result.get("host_header"):
        lines.append(f"Host header sent: {result['host_header']}")
    lines.append("")
    lines += [Step(**step).line() for step in result["steps"]]
    lines += ["", "Not checked from outside:"]
    lines += [f"  - {item}" for item in result["not_checked"]]
    lines += ["", ("OK: " if result["ok"] else "NOT OK: ") + result["summary"]]
    return "\n".join(lines) + "\n"


def read_key(path: str | None) -> str | None:
    """The key from --key-file or the environment; on the command line only as KEY@host."""
    if path:
        key = Path(path).read_text(encoding="utf-8").strip().splitlines()[0:1]
        return (key[0].strip() if key else "") or None
    return os.environ.get(KEY_ENV, "").strip() or None


def parse_stun(value: str) -> tuple[str, int]:
    parsed = urllib.parse.urlsplit("//" + value)
    if not parsed.hostname:
        raise argparse.ArgumentTypeError(f"'{value}' is not HOST[:PORT]")
    return parsed.hostname, parsed.port or STUN_PORT


def write(result: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (folder / "report.txt").write_text(render(result), encoding="utf-8")
    return folder / "report.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c relaycheck", description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the relay's public address, e.g. wss://relay.example.org (KEY@host for a "
                                        "closed server)")
    parser.add_argument("--host", dest="host_header", help="Host header (and TLS name) to send, for a test proxy that "
                                                           "serves a name not in DNS; the report then does not count "
                                                           "as the deployment")
    parser.add_argument("--key-file", help=f"file holding the server's key (else {KEY_ENV}, or KEY@host)")
    parser.add_argument("--stun", type=parse_stun, help="STUN server HOST[:PORT] (default: the relay's host, port 3478, "
                                                        "for a wss target)")
    parser.add_argument("--no-stun", action="store_true", help="do not ask a STUN server")
    parser.add_argument("--idle-seconds", type=int, default=75, help="how long the relay host stays idle (default 75)")
    parser.add_argument("--out", type=Path, help="report folder (default work/reports/relay-deployment/, or "
                                                 "relay-deployment-local/ for a target that is not public)")
    args = parser.parse_args(argv)
    try:
        key = read_key(args.key_file)
    except OSError as error:
        print(f"error: the key file: {error}", file=sys.stderr)
        return 2
    try:
        target, _ = Target.parse(args.address, args.host_header)
        stun = None if args.no_stun else (args.stun or ((target.host, STUN_PORT) if target.https else None))
        check = RelayCheck(args.address, host_header=args.host_header, key=key, stun=stun,
                           idle_seconds=args.idle_seconds)
    except CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    result = check.run()
    folder = args.out or (REPORT_DIR if result["public"] else LOCAL_REPORT_DIR)
    path = write(result, folder)
    print()
    print(("relaycheck: OK: " if result["ok"] else "relaycheck: NOT OK: ") + result["summary"])
    print(f"relaycheck: report {path} (and report.txt)"
          + ("" if result["public"] else "; not public, so it does not count as the deployed relay"))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
