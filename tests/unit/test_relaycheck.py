# SPDX-License-Identifier: AGPL-3.0-or-later
"""k2c.relaycheck against small stand-ins: an HTTP server that answers like the public relay
(services/relay, with a web root) behind a proxy that passes everything on, with switches that
imitate the usual mistakes of a proxy host or of the server's settings; a STUN responder; and, when
``openssl`` is installed, TLS with certificates made for the test. The real relay is checked in
tests/integration/test_relaycheck.py."""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

from k2c import layout, relaycheck
from k2c.androidsdk import ToolError
from k2c.relaycheck import FAIL, INFO, OK, SKIP

ROOT = Path(__file__).resolve().parents[2]
KEY = "relay-key-for-the-test-0123456789"
NGINX_502 = (b"<html><head><title>502 Bad Gateway</title></head><body><center><h1>502 Bad Gateway</h1></center>"
             b"<hr><center>openresty</center></body></html>")
INDEX = b"<!doctype html><html><head><title>K2C</title></head><body>K2C</body></html>"
RELEASE = b'{"version":"1.0.0"}\n'
CSP = "default-src 'self'; frame-ancestors 'none'"


def quiet(*args, **kwargs) -> None:
    pass


class FakeRelay(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Answers like the public relay with a web root. Keyword switches imitate one mistake each."""

    daemon_threads = True

    def __init__(self, tls: ssl.SSLContext | None = None, **faults):
        super().__init__(("127.0.0.1", 0), Handler)
        self.faults = faults
        self.https = tls is not None
        if tls is not None:
            self.socket = tls.wrap_socket(self.socket, server_side=True)
        self.rooms: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str, dict]] = []
        self.hellos: list[dict] = []
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"{'wss' if self.https else 'ws'}://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address) -> None:
        pass

    def key_ok(self, message: dict) -> bool:
        return not self.faults.get("closed") or message.get("key") == KEY

    def relay(self, ws: relaycheck.WebSocket) -> None:
        room, me = None, None
        try:
            while True:
                opcode, data = ws.recv()
                if opcode == relaycheck.OP_CLOSE:
                    break
                if opcode == relaycheck.OP_TEXT:
                    message = json.loads(data)
                    if message["op"] in ("host", "join"):
                        self.hellos.append(message)
                        if not self.key_ok(message):
                            ws.send_text({"op": "error", "code": "key_required", "message": "this server needs its key"})
                            break
                    if message["op"] == "host":
                        with self.lock:
                            code = f"ROOM{len(self.rooms) + 10}"
                            room = self.rooms[code] = {"host": ws, "clients": {}, "next": 1}
                        me = 0
                        ws.send_text({"op": "hosted", "code": code, "peer": 0, "max_peers": 3})
                        if self.faults.get("drop_idle"):
                            threading.Timer(self.faults["drop_idle"], lambda: ws.sock.shutdown(socket.SHUT_RDWR)).start()
                    elif message["op"] == "join":
                        room = self.rooms.get(message["code"])
                        if room is None:
                            ws.send_text({"op": "error", "code": "room_not_found", "message": "no room"})
                            break
                        me = room["next"]
                        room["next"] += 1
                        room["clients"][me] = ws
                        ws.send_text({"op": "joined", "peer": me, "host": 0, "peers": [0, *room["clients"]]})
                        room["host"].send_text({"op": "peer_joined", "peer": me})
                    elif message["op"] == "ping":
                        ws.send_text({"op": "pong", "t": message.get("t")})
                elif opcode == relaycheck.OP_BINARY and room is not None:
                    target = room["host"] if me and data[0] == 0 else room["clients"].get(data[0]) if me == 0 else None
                    if target is not None and not (self.faults.get("lose_frames") and data[1:5] == b"\0\0\0\x05"):
                        target.send(relaycheck.OP_BINARY, bytes([me]) + data[1:])
        except (OSError, ValueError):
            pass


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: FakeRelay

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self.close_connection = True
        self.server.requests.append((self.command, self.path, dict(self.headers)))
        try:
            self.route(urllib.parse.urlsplit(self.path).path)
        except (OSError, ValueError):
            pass

    do_POST = do_PUT = do_DELETE = do_OPTIONS = do_HEAD = do_GET

    @property
    def faults(self) -> dict:
        return self.server.faults

    def reply(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
              headers: dict | None = None) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.wfile.flush()

    def file(self, body: bytes, ctype: str, extra: dict | None = None) -> None:
        tag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
        headers = {key: value for key, value in relaycheck.FILE_HEADERS.items() if key != self.faults.get("drop_header")}
        headers.update({"Content-Security-Policy": CSP, "X-Frame-Options": "DENY", "ETag": tag,
                        "Cache-Control": "public, no-cache"})
        if self.faults.get("cache_assets"):
            headers.update({"Cache-Control": "max-age=3600", "X-Cache-Status": "HIT"})
        headers.update(extra or {})
        if self.headers.get("If-None-Match") == tag and not self.faults.get("no_304"):
            return self.reply(304, b"", ctype, headers)
        self.reply(200, body, ctype, headers)

    def route(self, path: str) -> None:
        if self.faults.get("bad_gateway"):
            return self.reply(502, NGINX_502, "text/html")
        if path == "/healthz":
            health = {"status": "ok", "service": "k2c-relay", "version": "test", "protocol": 1,
                      "open": not self.faults.get("closed"), "uptime_s": 3, "rooms": 0, "peers": 0}
            if self.faults.get("old_server"):
                health = {"status": "ok", "version": "test", "uptime_s": 3, "rooms": 0, "peers": 0}
            return self.reply(200, json.dumps(health).encode() + b"\n", "application/json",
                              {"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"})
        if path == "/v1/ws":
            return self.websocket()
        if path == "/metrics":
            if self.faults.get("metrics_public"):
                return self.reply(200, b"k2c_relay_rooms 0\n")
            return self.reply(404, b"404 page not found\n")
        if path.startswith("/api/") and self.faults.get("other_build"):
            return self.reply(401, b'{"error":"unauthorized"}', "application/json")
        if path == "/api/v1/config" and "accounts" in self.faults:
            config = {"accounts": True, "registration": "closed"} if self.faults["accounts"] else {"accounts": False}
            return self.reply(200, json.dumps(config).encode(), "application/json", {"Cache-Control": "no-store"})
        if path.startswith("/api/") and self.faults.get("accounts"):
            return self.reply(401, b'{"error":"signed_out"}', "application/json")
        if path == "/":
            if self.faults.get("no_web_root"):
                return self.reply(200, b"k2c-relay test protocol=1 websocket=/v1/ws\n")
            return self.file(INDEX, "text/html; charset=utf-8")
        if path == "/release.json":
            if self.faults.get("no_release"):
                return self.reply(404, b"404 page not found\n")
            extra = {} if self.faults.get("release_no_cors") else {
                "Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "ETag"}
            return self.file(RELEASE, "application/json", extra)
        return self.reply(404, b"404 page not found\n")

    def websocket(self) -> None:
        if self.faults.get("ws_off") or "upgrade" not in self.headers.get("Connection", "").lower():
            return self.reply(426, b'WebSocket protocol violation: Connection header "close" does not contain Upgrade\n',
                              headers={"Upgrade": "websocket"})
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", relaycheck.WebSocket.accept_key(self.headers["Sec-WebSocket-Key"]))
        self.end_headers()
        self.wfile.flush()
        self.connection.settimeout(None)
        self.server.relay(relaycheck.WebSocket(self.connection, self.rfile, client=False))


class FakeStun:
    """Answers Binding Requests (or, with ``answer_all``, every datagram) with XOR-MAPPED-ADDRESS."""

    def __init__(self, answer_all: bool = False):
        self.answer_all = answer_all
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        while True:
            try:
                packet, (host, port) = self.sock.recvfrom(2048)
            except OSError:
                return
            if len(packet) < 20 or (not self.answer_all and packet[:2] != b"\x00\x01"):
                continue
            cookie = packet[4:8]
            address = bytes(a ^ b for a, b in zip(socket.inet_aton(host), cookie))
            value = struct.pack(">BBH", 0, 1, port ^ 0x2112) + address
            body = struct.pack(">HH", 0x0020, len(value)) + value
            self.sock.sendto(struct.pack(">HH", 0x0101, len(body)) + cookie + packet[8:20] + body, (host, port))

    def stop(self) -> None:
        self.sock.close()


def run_check(relay: FakeRelay, **options) -> dict:
    options.setdefault("idle_seconds", 1)
    options.setdefault("timeout", 5)
    return relaycheck.RelayCheck(relay.url, say=quiet, **options).run()


def steps(result: dict) -> dict[str, dict]:
    return {step["name"]: step for step in result["steps"]}


class Base(unittest.TestCase):
    def relay(self, **faults) -> FakeRelay:
        relay = FakeRelay(**faults)
        self.addCleanup(relay.stop)
        return relay


class GoodRelayTest(Base):
    def test_every_step_passes_and_the_report_is_marked_local(self):
        stun = FakeStun()
        self.addCleanup(stun.stop)
        result = run_check(self.relay(), stun=("127.0.0.1", stun.port))
        by_name = steps(result)
        self.assertTrue(result["ok"], relaycheck.render(result))
        self.assertFalse(result["public"])
        self.assertEqual({name for name, s in by_name.items() if s["status"] == SKIP}, {"tls", "http-to-https"})
        self.assertEqual({name: s for name, s in by_name.items() if s["status"] not in (OK, SKIP)}, {})
        self.assertIn("80 numbered frames", by_name["relay"]["detail"])
        self.assertEqual(result["relay"]["frames"], 80)
        self.assertIn("IPv4", by_name["stun"]["detail"])
        self.assertNotIn("127.0.0.1", json.dumps(result["stun"]))
        self.assertTrue(result["open"])
        self.assertIn("Not checked from outside", relaycheck.render(result))

    def test_the_fields_the_verification_report_reads(self):
        result = run_check(self.relay(), idle_seconds=2)
        self.assertRegex(result["url"], r"^ws://127\.0\.0\.1:\d+/v1/ws$")
        self.assertEqual(result["health"]["service"], "k2c-relay")
        self.assertEqual(result["frames_received"], 80)
        self.assertEqual(result["idle_seconds"], 2)
        self.assertNotIn("\n", result["summary"])

    def test_an_old_client_hello_carries_no_key_on_an_open_server(self):
        relay = self.relay()
        run_check(relay)
        self.assertEqual(len(relay.hellos), 3)
        for hello in relay.hellos:
            self.assertNotIn("key", hello)
            self.assertEqual(hello["proto"], 1)

    def test_no_web_root_and_no_release_are_notes(self):
        result = run_check(self.relay(no_web_root=True, no_release=True))
        by_name = steps(result)
        self.assertTrue(result["ok"], relaycheck.render(result))
        self.assertEqual(by_name["web-root"]["status"], INFO)
        self.assertEqual(by_name["release"]["status"], INFO)

    def test_only_safe_requests(self):
        relay = self.relay()
        run_check(relay)
        for method, path, headers in relay.requests:
            self.assertIn(method, ("GET", "HEAD"), path)
            self.assertNotIn("Authorization", headers)
            self.assertNotIn("Cookie", headers)
            self.assertNotIn("?", path)


class ProxyMistakesTest(Base):
    def test_websocket_support_off(self):
        result = run_check(self.relay(ws_off=True))
        by_name = steps(result)
        self.assertFalse(result["ok"])
        self.assertEqual(by_name["websocket"]["status"], FAIL)
        self.assertEqual(by_name["websocket"]["fix"], relaycheck.PROXY)
        self.assertIn("Websockets Support", by_name["websocket"]["detail"])
        self.assertEqual(by_name["relay"]["status"], SKIP)
        self.assertIn("websocket (proxy setting)", result["summary"])

    def test_forward_port_wrong_502(self):
        result = run_check(self.relay(bad_gateway=True))
        by_name = steps(result)
        self.assertFalse(result["ok"])
        self.assertEqual(by_name["health"]["status"], FAIL)
        self.assertEqual(by_name["health"]["fix"], relaycheck.PROXY)
        self.assertIn("502 Bad Gateway", by_name["health"]["detail"])
        self.assertIn("Forward Port", by_name["health"]["detail"])
        for name in ("web-root", "websocket", "relay"):
            self.assertEqual(by_name[name]["status"], SKIP, name)

    def test_cache_assets_on(self):
        step = steps(run_check(self.relay(cache_assets=True)))["web-root"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("Cache Assets", step["detail"])
        self.assertIn("X-Cache-Status", step["detail"])

    def test_header_dropped(self):
        step = steps(run_check(self.relay(drop_header="Referrer-Policy")))["web-root"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("Referrer-Policy is missing", step["detail"])

    def test_release_without_cors_or_304(self):
        step = steps(run_check(self.relay(release_no_cors=True)))["release"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("Access-Control-Allow-Origin", step["detail"])
        step = steps(run_check(self.relay(no_304=True)))["release"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("not 304", step["detail"])

    def test_idle_connection_dropped(self):
        step = steps(run_check(self.relay(drop_idle=0.5), idle_seconds=2))["relay"]
        self.assertEqual(step["status"], FAIL)
        self.assertEqual(step["fix"], relaycheck.PROXY)
        self.assertIn("idle host connection ended", step["detail"])

    def test_lost_frames(self):
        step = steps(run_check(self.relay(lose_frames=True)))["relay"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("or not in order", step["detail"])

    def test_metrics_public(self):
        step = steps(run_check(self.relay(metrics_public=True)))["metrics"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("/metrics is public", step["detail"])

    def test_nothing_listening(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        result = relaycheck.RelayCheck(f"ws://127.0.0.1:{port}", say=quiet, timeout=3).run()
        by_name = steps(result)
        self.assertFalse(result["ok"])
        self.assertEqual(by_name["health"]["status"], FAIL)
        self.assertEqual(by_name["health"]["fix"], relaycheck.NETWORK)
        self.assertEqual(by_name["relay"]["status"], SKIP)


class ServerMistakesTest(Base):
    def test_an_old_relay(self):
        step = steps(run_check(self.relay(old_server=True)))["health"]
        self.assertEqual(step["status"], FAIL)
        self.assertEqual(step["fix"], relaycheck.SERVER)
        self.assertIn("older relay", step["detail"])

    def test_another_build_answers_the_account_api(self):
        step = steps(run_check(self.relay(other_build=True)))["accounts"]
        self.assertEqual(step["status"], FAIL)
        self.assertEqual(step["fix"], relaycheck.SERVER)
        self.assertIn("/api/v1/me (401)", step["detail"])

    def test_optional_accounts_are_reported(self):
        step = steps(run_check(self.relay(accounts=True)))["accounts"]
        self.assertEqual(step["status"], OK)
        self.assertIn("optional accounts for cloud saves (registration closed)", step["detail"])
        step = steps(run_check(self.relay(accounts=False)))["accounts"]
        self.assertEqual(step["status"], OK)
        self.assertIn("no accounts", step["detail"])


class ClosedRelayTest(Base):
    def test_without_a_key_nothing_fails_but_nothing_is_proven(self):
        result = run_check(self.relay(closed=True))
        by_name = steps(result)
        self.assertFalse(result["ok"], "no exchange ran")
        self.assertFalse(result["open"])
        self.assertEqual(by_name["relay"]["status"], INFO)
        self.assertNotIn(FAIL, {s["status"] for s in by_name.values()})
        self.assertIn("no relay exchange ran", result["summary"])

    def test_with_the_key_as_typed_and_never_written(self):
        relay = self.relay(closed=True)
        result = relaycheck.RelayCheck(f"ws://{KEY}@127.0.0.1:{relay.port}", say=quiet, timeout=5,
                                       idle_seconds=1).run()
        by_name = steps(result)
        self.assertTrue(result["ok"], relaycheck.render(result))
        self.assertIn("with the key", by_name["relay"]["detail"])
        self.assertTrue(all(hello.get("key") == KEY for hello in relay.hellos))
        self.assertNotIn(KEY, json.dumps(result) + relaycheck.render(result))
        for _, path, headers in relay.requests:
            self.assertNotIn(KEY, path + json.dumps(headers))

    def test_a_wrong_key(self):
        step = steps(run_check(self.relay(closed=True), key="not-the-key"))["relay"]
        self.assertEqual(step["status"], FAIL)
        self.assertEqual(step["fix"], relaycheck.SERVER)
        self.assertIn("key_required", step["detail"])
        self.assertIn("not the server's", step["detail"])


class StunTest(Base):
    def check_stun(self, port: int) -> dict:
        check = relaycheck.RelayCheck("ws://127.0.0.1:1", say=quiet, stun=("127.0.0.1", port))
        check.step_stun()
        return dataclasses.asdict(check.steps[-1])

    def test_answer_and_no_answer_to_other_datagrams(self):
        stun = FakeStun()
        self.addCleanup(stun.stop)
        step = self.check_stun(stun.port)
        self.assertEqual(step["status"], OK, step["detail"])
        self.assertIn("address family IPv4", step["detail"])

    def test_no_server(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        step = self.check_stun(port)
        self.assertEqual(step["status"], FAIL)
        self.assertIn("no answer to a Binding Request", step["detail"])

    def test_answers_everything(self):
        stun = FakeStun(answer_all=True)
        self.addCleanup(stun.stop)
        step = self.check_stun(stun.port)
        self.assertEqual(step["status"], FAIL)
        self.assertIn("not a Binding Request", step["detail"])


def find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files\Git\mingw64\bin\openssl.exe"):
        if os.path.isfile(candidate):
            return candidate
    return None


class Certificates:
    """A test CA and leaf certificates from it, made with the openssl command."""

    def __init__(self, folder: Path, openssl: str):
        self.folder, self.openssl = folder, openssl
        self.ca_key, self.ca = folder / "ca.key", folder / "ca.crt"
        self.run("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                 "-keyout", self.ca_key, "-out", self.ca, "-days", "400", "-subj", "/CN=k2c relaycheck test CA",
                 "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")

    def run(self, *args) -> None:
        proc = subprocess.run([self.openssl, *map(str, args)], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"openssl {args[0]}: {proc.stderr[-500:]}")

    def leaf(self, name: str, days: int) -> ssl.SSLContext:
        key, csr, crt, ext = (self.folder / f"{name}-{days}.{suffix}" for suffix in ("key", "csr", "crt", "ext"))
        ext.write_text(f"subjectAltName=DNS:{name}\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                       f"extendedKeyUsage=serverAuth\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n")
        self.run("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                 "-keyout", key, "-out", csr, "-subj", f"/CN={name}")
        self.run("x509", "-req", "-in", csr, "-CA", self.ca, "-CAkey", self.ca_key, "-CAcreateserial",
                 "-out", crt, "-days", days, "-extfile", ext)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(crt, key)
        return context


class PlainHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Port 80 of the proxy: a redirect to https, or the relay itself (Force SSL off)."""

    daemon_threads = True

    def __init__(self, status: int, location: str = ""):
        status_, location_ = status, location

        class Answer(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(status_)
                if location_:
                    self.send_header("Location", location_ + self.path)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()

        super().__init__(("127.0.0.1", 0), Answer)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


@unittest.skipIf(find_openssl() is None, "openssl not installed")
class TlsTest(Base):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="k2c-relaycheck-")
        cls.certs = Certificates(Path(cls.tmp.name), find_openssl())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def https_relay(self, name: str = "localhost", days: int = 90, **faults) -> FakeRelay:
        relay = FakeRelay(tls=self.certs.leaf(name, days), **faults)
        self.addCleanup(relay.stop)
        return relay

    def plain(self, status: int, location: str = "") -> int:
        server = PlainHTTP(status, location)
        self.addCleanup(server.stop)
        return server.server_address[1]

    def check(self, relay: FakeRelay, cafile=True, **options) -> dict:
        options.setdefault("http_port", self.plain(301, "https://localhost"))
        return relaycheck.RelayCheck(relay.url, host_header="localhost", say=quiet, timeout=5, idle_seconds=1,
                                     cafile=str(self.certs.ca) if cafile else None, **options).run()

    def test_valid_certificate(self):
        result = self.check(self.https_relay())
        by_name = steps(result)
        self.assertTrue(result["ok"], relaycheck.render(result))
        self.assertEqual(by_name["tls"]["status"], OK)
        self.assertRegex(by_name["tls"]["detail"], r"valid for localhost until \d{4}-\d\d-\d\d \(\d+ days\); TLSv1\.[23]")
        self.assertEqual(by_name["http-to-https"]["status"], OK)
        self.assertFalse(result["public"], "a Host header of one's own never counts as the deployment")
        self.assertEqual(result["host_header"], "localhost")
        self.assertIn("certificate valid until", result["summary"])

    def test_certificate_near_expiry(self):
        step = steps(self.check(self.https_relay(days=5)))["tls"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("expires on", step["detail"])
        self.assertEqual(step["fix"], relaycheck.PROXY)

    def test_certificate_for_another_name(self):
        result = self.check(self.https_relay(name="other.example.org"))
        by_name = steps(result)
        self.assertEqual(by_name["tls"]["status"], FAIL)
        self.assertIn("not valid for localhost", by_name["tls"]["detail"])
        self.assertEqual(by_name["health"]["status"], OK, "the other steps run without verification")

    def test_key_not_sent_when_the_certificate_fails(self):
        relay = self.https_relay(closed=True)
        by_name = steps(self.check(relay, cafile=False, key=KEY))
        self.assertEqual(by_name["tls"]["status"], FAIL)
        self.assertEqual(by_name["relay"]["status"], INFO)
        self.assertIn("not sent", by_name["relay"]["detail"])
        self.assertEqual(relay.hellos, [])

    def test_port_80_closed_or_serving(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed = probe.getsockname()[1]
        step = steps(self.check(self.https_relay(), http_port=closed))["http-to-https"]
        self.assertEqual(step["status"], INFO)
        self.assertIn("renewal", step["detail"])
        step = steps(self.check(self.https_relay(), http_port=self.plain(200)))["http-to-https"]
        self.assertEqual(step["status"], FAIL)
        self.assertIn("Force SSL", step["detail"])


class AddressTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(relaycheck.normalize("relay.example.org"),
                         ("wss://relay.example.org/v1/ws", "https://relay.example.org/healthz"))
        self.assertEqual(relaycheck.normalize("ws://127.0.0.1:8080"),
                         ("ws://127.0.0.1:8080/v1/ws", "http://127.0.0.1:8080/healthz"))
        self.assertEqual(relaycheck.normalize("https://relay.example.org/"),
                         ("wss://relay.example.org/v1/ws", "https://relay.example.org/healthz"))
        self.assertEqual(relaycheck.normalize("secret@relay.example.org"),
                         ("wss://secret@relay.example.org/v1/ws", "https://relay.example.org/healthz"))
        with self.assertRaises(ToolError):
            relaycheck.normalize("ftp://relay.example.org")

    def test_target_parsing(self):
        target, key = relaycheck.Target.parse("relay.example.org")
        self.assertEqual((target.scheme, target.host, target.port, target.host_header, key),
                         ("https", "relay.example.org", 443, "relay.example.org", None))
        self.assertEqual(target.ws_url, "wss://relay.example.org/v1/ws")
        target, key = relaycheck.Target.parse("wss://the%40key@relay.example.org/v1/ws")
        self.assertEqual((target.host_header, key), ("relay.example.org", "the@key"))
        target, _ = relaycheck.Target.parse("ws://127.0.0.1:8080", "k2c.test")
        self.assertEqual((target.name, target.host_header, target.url), ("k2c.test", "k2c.test", "http://127.0.0.1:8080"))
        for bad in ("ftp://relay.example.org", "wss://relay.example.org/play/", "wss://relay.example.org/?x=1"):
            with self.assertRaises(relaycheck.CheckError):
                relaycheck.Target.parse(bad)
        self.assertEqual(relaycheck.parse_stun("stun.example.org"), ("stun.example.org", 3478))
        self.assertEqual(relaycheck.parse_stun("127.0.0.1:5000"), ("127.0.0.1", 5000))

    def test_is_public(self):
        self.assertTrue(relaycheck.is_public("wss://relay.example.org/v1/ws"))
        for url in ("ws://127.0.0.1:8080", "ws://192.168.1.5", "ws://localhost:1", "ws://relay.local"):
            self.assertFalse(relaycheck.is_public(url), url)


class CommandTest(Base):
    def test_key_from_file_or_environment_and_never_written(self):
        relay = self.relay(closed=True)
        with tempfile.TemporaryDirectory(prefix="k2c-relaycheck-") as tmp:
            key_file = Path(tmp) / "key"
            key_file.write_text(KEY + "\n")
            out = Path(tmp) / "report"
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                code = relaycheck.main([relay.url, "--idle-seconds", "1", "--key-file", str(key_file), "--out", str(out)])
            self.assertNotIn(KEY, printed.getvalue())
            self.assertEqual(code, 0)
            written = (out / "report.json").read_text() + (out / "report.txt").read_text()
            self.assertNotIn(KEY, written)
            result = json.loads((out / "report.json").read_text())
            self.assertEqual(steps(result)["relay"]["status"], OK)
            self.assertFalse(result["public"])
        os.environ[relaycheck.KEY_ENV] = KEY
        try:
            self.assertEqual(relaycheck.read_key(None), KEY)
        finally:
            del os.environ[relaycheck.KEY_ENV]
        self.assertIsNone(relaycheck.read_key(None))

    def test_local_target_report_goes_elsewhere(self):
        self.assertNotEqual(relaycheck.REPORT_DIR, relaycheck.LOCAL_REPORT_DIR)
        self.assertEqual(relaycheck.REPORT_DIR.relative_to(ROOT).as_posix(), "work/reports/relay-deployment")
        self.assertEqual(relaycheck.REPORT, relaycheck.REPORT_DIR / "report.json")


class ServerDesignTest(unittest.TestCase):
    """What the tool expects is what the relay's code sends."""

    def test_file_headers_match_the_web_root(self):
        source = (layout.RELAY / "internal" / "web" / "web.go").read_text(encoding="utf-8")
        sets = dict(re.findall(r'h\.Set\("([^"]+)", "([^"]+)"\)', source))
        for key, value in relaycheck.FILE_HEADERS.items():
            self.assertEqual(sets.get(key), value, key)
        self.assertIn('h.Set("Cache-Control", "public, no-cache")', source)

    def test_health_and_protocol_match_the_relay(self):
        server = (layout.RELAY / "internal" / "relay" / "server.go").read_text(encoding="utf-8")
        protocol = (layout.RELAY / "internal" / "relay" / "protocol.go").read_text(encoding="utf-8")
        self.assertIn(f'const ServiceName = "{relaycheck.SERVICE}"', server)
        self.assertIn(f"const ProtoVersion = {relaycheck.PROTOCOL}", protocol)
        self.assertIn(f'"{relaycheck.WS_PATH}"', server.replace("GET /v1/ws", '"/v1/ws"'))


if __name__ == "__main__":
    unittest.main()
