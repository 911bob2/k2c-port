# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Android app's optional cloud saves (CloudLink, TokenStore, CloudSync, CloudApi, SaveSummary;
docs/port/cloud-saves.md) on a desktop JVM, against the real server: the relay built from
services/relay with accounts on (a data folder of its own, deleted afterwards), started on a
loopback port through ``k2c.relaydev``. Accounts and link codes are made through the API as the
site's pages make them; every account is made up.

The Java classes have no Android dependency; ``tests/java/.../CloudCheck.java`` drives them. The
Android Keystore is replaced by a stand-in that keeps its key in a file (the sealing format is the
same). Two conditions the real server cannot be made to produce on demand, a 503 with Retry-After and
a 422, and a server that never answers, come from small stand-ins in this file. Skips without a
JDK or Go.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from k2c import saves

ROOT = Path(__file__).resolve().parents[2]
PORT = ROOT / "port" / "android-shell" / "java" / "org" / "k2c" / "port"
SOURCES = [PORT / name for name in ("SaveArchive.java", "MiniJson.java", "JsonScan.java", "CloudApi.java",
                                    "TokenStore.java", "CloudSync.java", "CloudLink.java", "SaveSummary.java")] + \
          [ROOT / "tests" / "java" / "org" / "k2c" / "port" / "CloudCheck.java"]

NO_JDK = shutil.which("javac") is None or shutil.which("java") is None


def _no_server() -> str | None:
    from k2c import relaydev
    if shutil.which("go") is None and not relaydev.BINARY.is_file():
        return "Go toolchain not installed (needed to build the server in services/relay/)"
    return None


_COMPILED = None


def compiled() -> Path:
    global _COMPILED
    if _COMPILED is None:
        folder = Path(tempfile.mkdtemp(prefix="k2c-cloud-java-"))
        subprocess.run(["javac", "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-nowarn",
                        "-d", str(folder), *map(str, SOURCES)], check=True, capture_output=True, text=True)
        _COMPILED = folder
    return _COMPILED


def tearDownModule():
    if _COMPILED is not None:
        shutil.rmtree(_COMPILED, ignore_errors=True)


def java(*arguments: str, connect: int = 4000, read: int = 8000) -> str:
    proc = subprocess.run(["java", "-Xmx256m", f"-Dk2c.connect={connect}", f"-Dk2c.read={read}", "-cp", str(compiled()),
                           "org.k2c.port.CloudCheck", *arguments], capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(f"CloudCheck {arguments[0]} failed: {proc.stdout[-1500:]}{proc.stderr[-1500:]}")
    return proc.stdout


def global_save(marker: str, days: tuple[int, ...] = (41,), cheated: tuple[int, ...] = (), pad: int = 0) -> bytes:
    # As the game writes them: the days passed (the day shown is one more) and the play time; the
    # campaign list ends with an empty slot, and a kingdom on its first day has none passed.
    campaigns = [{"totalGameDays": day - 1, "playTimeDays": day - 0.5, "currentLand": 2,
                  "shownOracleHints": ["k2c.cheated"] if slot in cheated else []} for slot, day in enumerate(days)]
    body = {"serializedSaveDataVersion": 16, "campaigns": campaigns + [{"totalGameDays": 0, "playTimeDays": 0.0}],
            "challenges": [{"challengeId": 4, "totalGameDays": 2, "playTimeDays": 2.5, "shownOracleHints": []}],
            "marker": marker,
            "pad": os.urandom(pad).hex() if pad else ""}
    return gzip.compress(json.dumps(body).encode("utf-8"))


def archive_of(files: dict[str, bytes], folder: Path) -> bytes:
    release = folder / "Release"
    shutil.rmtree(release, ignore_errors=True)
    release.mkdir(parents=True)
    for name, raw in files.items():
        (release / name).write_bytes(raw)
    out = folder / "pc.k2csave"
    saves.pack(release, out, origin="pc", game_version="2.4.7")
    return out.read_bytes()


class Phone:
    """One device: its private cloud folder and its game's save folder, driven through CloudCheck."""

    def __init__(self, root: Path, name: str):
        self.dir = root / name / "cloud"
        self.release = root / name / "Release"
        self.release.mkdir(parents=True)

    def write(self, marker: str, **kwargs) -> dict[str, bytes]:
        files = {"global-v35": global_save(marker, **kwargs)}
        for name, raw in files.items():
            (self.release / name).write_bytes(raw)
        return files

    def files(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.release.iterdir() if p.is_file()}

    def backup(self) -> dict[str, bytes]:
        folder = self.release.with_name("Release.backup")
        return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} if folder.is_dir() else {}

    def link(self, relay: str, code: str, name: str = "JVM test", **timeouts) -> dict:
        return json.loads(java("link", str(self.dir), relay, code, name, **timeouts))

    def token(self) -> str:
        return java("token", str(self.dir)).strip().removeprefix("TOKEN ")

    def sync(self, mode: str = "start", **timeouts) -> dict:
        return json.loads(java("sync", str(self.dir), str(self.release), mode, **timeouts))

    def saved(self, **timeouts) -> dict:
        return json.loads(java("saved", str(self.dir), str(self.release), **timeouts))

    def resolve(self, choice: str) -> dict:
        return json.loads(java("resolve", str(self.dir), str(self.release), choice))

    def describe(self) -> tuple[str, str]:
        lines = dict(line.split(" ", 1) for line in java("describe", str(self.dir), str(self.release)).splitlines())
        return lines["LINK"], lines["SYNC"]


def marker_of(archive_or_files) -> str:
    files = archive_or_files
    if isinstance(archive_or_files, bytes):
        folder = Path(tempfile.mkdtemp(prefix="k2c-cloud-read-"))
        try:
            (folder / "a.k2csave").write_bytes(archive_or_files)
            _, files = saves.read_archive(folder / "a.k2csave")
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    return json.loads(gzip.decompress(files["global-v35"]))["marker"]


def typed_like_a_person(code: str) -> str:
    """Lower case, a space, no dash, and the letters a reader mistakes for the code's digits."""
    look_alike = {"8": "b", "5": "s", "2": "z", "6": "g"}
    plain = code.replace("-", "")
    return " ".join([plain[:4], "".join(look_alike.get(c, c.lower()) for c in plain[4:])])


class Player:
    """One made-up account, signed in as the site's pages are (the session cookie, the site's Origin)."""

    def __init__(self, server: "LocalAccounts", name: str):
        self.server = server
        self.cookie = ""
        status, headers, body = server.request("POST", "/api/v1/register", {"name": name, "password": PASSWORD})
        assert status == 201, (status, body)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]

    def api(self, method: str, path: str, json_body=None, headers: dict | None = None, raw: bytes | None = None,
            content_type: str = "application/json"):
        all_headers = {"Cookie": self.cookie, **(headers or {})}
        return self.server.request(method, "/api/v1" + path, json_body, all_headers, raw, content_type)

    def link_code(self) -> str:
        status, _, body = self.api("POST", "/link-codes")
        assert status == 201, (status, body)
        return json.loads(body)["code"]

    def devices(self) -> list[dict]:
        return json.loads(self.api("GET", "/devices")[2])["devices"]

    def unlink_device(self, device_id: int) -> int:
        return self.api("DELETE", f"/devices/{device_id}")[0]

    def saves(self) -> dict:
        return json.loads(self.api("GET", "/saves")[2])

    def current(self) -> int | None:
        current = self.saves()["current"]
        return current["revision"] if current else None

    def download(self) -> bytes:
        status, _, body = self.api("GET", "/saves/current")
        assert status == 200, status
        return body

    def upload(self, archive: bytes, base: int | None, summary: dict | None = None) -> tuple[int, dict]:
        headers = {"If-Match": f'"{base}"'} if base else {"If-None-Match": "*"}
        if summary is not None:
            headers["K2C-Save-Summary"] = base64.urlsafe_b64encode(json.dumps(summary).encode()).decode().rstrip("=")
        status, _, body = self.api("PUT", "/saves/current", headers=headers, raw=archive,
                                   content_type="application/octet-stream")
        return status, json.loads(body)


class LocalAccounts:
    """The relay with accounts on, on a loopback port, with a data folder of its own."""

    def __init__(self, name: str, **settings: str):
        from k2c.relaydev import LocalRelay, _free_port
        self.port = _free_port()
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-cloud-server-"))
        self.data, web = self.folder / "data", self.folder / "web"
        self.data.mkdir()
        web.mkdir()
        (web / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")   # no Play page
        env = {"K2C_RELAY_DATA": str(self.data), "K2C_RELAY_WEB_ROOT": str(web),
               "K2C_RELAY_ORIGIN": f"http://127.0.0.1:{self.port}",
               "K2C_RELAY_DEV": "1", **settings}
        self.relay = LocalRelay.start(port=self.port, env=env, name=name)
        self.relay_url = self.relay.url
        self.api_base = f"http://127.0.0.1:{self.port}/api/v1"

    def request(self, method: str, path: str, json_body=None, headers: dict | None = None, raw: bytes | None = None,
                content_type: str = "application/json"):
        """(status, headers, body bytes). Requests that change something carry the site's Origin and a body type."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            all_headers = dict(headers or {})
            body = raw if raw is not None else (json.dumps(json_body).encode() if json_body is not None else b"")
            if method not in ("GET", "HEAD"):
                all_headers.setdefault("Origin", f"http://127.0.0.1:{self.port}")
                all_headers.setdefault("Content-Type", content_type)
            connection.request(method, path, body=body if method not in ("GET", "HEAD") else None, headers=all_headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def account(self, name: str) -> Player:
        return Player(self, name)

    def stop(self):
        self.relay.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()


PASSWORD = "made up for this test only"


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class TheRule(unittest.TestCase):
    def test_every_combination_of_section_5(self):
        table = {}
        for line in java("decide").splitlines():
            if line.startswith("DECIDE "):
                case, action = line[7:].split(" -> ")
                table[case] = action
        expected = {
            # cloud none
            "cloud=null base=null local=false dirty=false": "NOTHING",
            "cloud=null base=null local=true dirty=true": "UPLOAD_NEW",
            "cloud=null base=5 local=false dirty=false": "NOTHING",
            "cloud=null base=5 local=true dirty=false": "UPLOAD_NEW",   # deleted on the site: see docs/cloud-saves.md
            "cloud=null base=5 local=true dirty=true": "UPLOAD_NEW",
            # cloud = base
            "cloud=5 base=5 local=true dirty=false": "NOTHING",
            "cloud=5 base=5 local=true dirty=true": "UPLOAD",
            "cloud=5 base=5 local=false dirty=false": "NOTHING",
            # cloud != base (or no base yet)
            "cloud=7 base=5 local=true dirty=false": "DOWNLOAD",
            "cloud=7 base=5 local=false dirty=false": "DOWNLOAD",
            "cloud=7 base=5 local=true dirty=true": "CONFLICT",
            "cloud=5 base=null local=false dirty=false": "DOWNLOAD",
            "cloud=5 base=null local=true dirty=true": "CONFLICT",
            "cloud=7 base=null local=true dirty=true": "CONFLICT",
            "cloud=7 base=null local=false dirty=false": "DOWNLOAD",
        }
        for case, action in expected.items():
            self.assertEqual(table.get(case), action, case)
        # (cloud=5, base=null, local without changes) cannot happen: a local copy with no base is a change.

    def test_relay_address_to_api_base(self):
        cases = {
            "wss://k2c.example.com/v1/ws": "BASE https://k2c.example.com/api/v1",
            "ws://127.0.0.1:8080/v1/ws": "BASE http://127.0.0.1:8080/api/v1",
            "k2c.example.com": "BASE https://k2c.example.com/api/v1",
            "wss://K2C.Example.com:8443": "BASE https://k2c.example.com:8443/api/v1",
            "https://k2c.example.com/v1/ws": "BASE https://k2c.example.com/api/v1",
            "wss://host.example/relay/v1/ws": "BASE https://host.example/relay/api/v1",
            "ws://192.168.1.5:8080/v1/ws": "REFUSED insecure",
            "ws://localhost:8080/v1/ws": "REFUSED insecure",
            "wss://host.example/other": "REFUSED bad_relay",
            "ftp://host.example/v1/ws": "REFUSED bad_relay",
            " ": "REFUSED no_relay",
        }
        for relay, expected in cases.items():
            self.assertEqual(java("base", relay).strip(), expected, relay)

    def test_the_server_field_offers_the_games_relay_as_a_host(self):
        # The saves screen's server field is prefilled with the relay the game uses, as a host the
        # player recognises; read back, it names the same API.
        cases = {
            "wss://k2c.example.com/v1/ws": "k2c.example.com",
            "wss://k2c.example.com:8443/v1/ws": "k2c.example.com:8443",
            "ws://127.0.0.1:8080/v1/ws": "http://127.0.0.1:8080",
            "k2c.example.com": "k2c.example.com",
            "wss://host.example/relay/v1/ws": "host.example/relay/v1/ws",
            "wss://user@host.example/v1/ws": "",
            "": "",
        }
        for relay, host in cases.items():
            self.assertEqual(java("host", relay or " ").strip().removeprefix("HOST").strip(), host, relay)
            if host:
                self.assertEqual(java("base", host).strip(), java("base", relay).strip(), relay)

    def test_summary_from_the_save_itself(self):
        work = Path(tempfile.mkdtemp(prefix="k2c-cloud-sum-"))
        self.addCleanup(shutil.rmtree, work, True)
        phone = Phone(work, "p")
        phone.write("x", days=(41, 7, 1), cheated=(1,))
        out = java("summary", str(phone.release))
        summary = json.loads(out.split("SUMMARY ", 1)[1].splitlines()[0])
        self.assertEqual(summary, {"kingdoms": [
            {"slot": 0, "kind": "campaign", "day": 41, "island": 2, "cheated": False},
            {"slot": 1, "kind": "campaign", "day": 7, "island": 2, "cheated": True},
            {"slot": 2, "kind": "campaign", "day": 1, "island": 2, "cheated": False},
            {"slot": 4, "kind": "challenge", "day": 3, "cheated": False}]})
        header = out.split("HEADER ", 1)[1].strip()
        import base64
        self.assertEqual(json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4))), summary)
        self.assertNotIn("=", header)


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class AgainstTheServer(unittest.TestCase):
    """Link codes and the sync rule against the relay with accounts on."""

    @classmethod
    def setUpClass(cls):
        reason = _no_server()
        if reason:
            raise unittest.SkipTest(reason)
        cls.site = LocalAccounts("cloud-java")
        cls.work = Path(tempfile.mkdtemp(prefix="k2c-cloud-"))

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()
        shutil.rmtree(cls.work, ignore_errors=True)

    def account(self, name: str):
        return self.site.account(name)

    def phone(self, name: str) -> Phone:
        return Phone(self.work, name)

    def test_link_by_code_and_the_token_kept_sealed(self):
        player = self.account("linker")
        phone = self.phone("linker-phone")
        self.assertEqual(phone.link(self.site.relay_url, "2222-2222")["result"], "invalid_code")
        self.assertEqual(phone.link(self.site.relay_url, "K7MP3Q")["result"], "bad_code")   # a join code: not sent
        self.assertEqual(phone.link(self.site.relay_url, "IOIO-1010")["result"], "bad_code")  # never in a code
        code = player.link_code()
        linked = phone.link(self.site.relay_url, typed_like_a_person(code), name="Pixel 8\u0007 Pro")
        self.assertEqual(linked, {"result": "linked", "account": "linker"})
        devices = player.devices()
        self.assertEqual([d["name"] for d in devices], ["Pixel 8 Pro"])
        # The code is used once.
        self.assertEqual(self.phone("linker-second").link(self.site.relay_url, code)["result"], "invalid_code")
        # The token: sealed on disk, never in the plain file; it reaches the saves and nothing else.
        token = phone.token()
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        header = "Bearer " + token
        status, _, body = self.site.request("GET", "/api/v1/me", headers={"Authorization": header})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["auth"], "device")
        for path in ("/api/v1/sessions", "/api/v1/devices", "/api/v1/admin/users"):
            status, _, _ = self.site.request("GET", path, headers={"Authorization": header})
            self.assertEqual(status, 403, path)
        for path in phone.dir.parent.rglob("*"):
            if path.is_file():
                self.assertNotIn(token.encode(), path.read_bytes(), f"the token in plain text in {path.name}")
        link = json.loads((phone.dir / "link.json").read_text())
        self.assertEqual((link["account"], link["server"]), ("linker", self.site.api_base))
        self.assertEqual(phone.describe()[0], f"Linked to linker on 127.0.0.1:{self.site.port}")

    def test_sync_rule_against_the_server(self):
        player = self.account("syncer")
        phone = self.phone("syncer-phone")
        pc = self.work / "syncer-pc"
        pc.mkdir()

        def put_from_pc(marker: str) -> int:
            status, body = player.upload(archive_of({"global-v35": global_save(marker, days=(99,))}, pc), player.current(),
                                         {"kingdoms": [{"slot": 0, "kind": "campaign", "day": 99, "island": 2}]})
            self.assertEqual(status, 201, body)
            return body["revision"]

        self.assertEqual(phone.sync()["result"], "not_linked")
        self.assertEqual(phone.link(self.site.relay_url, player.link_code())["result"], "linked")
        # cloud none, local none: nothing
        self.assertEqual(phone.sync()["result"], "up_to_date")
        self.assertIsNone(player.current())
        # cloud none, local exists: PUT If-None-Match, with the summary
        phone.write("A")
        done = phone.sync()
        self.assertEqual((done["result"], done["cloud"], done["base"]), ("uploaded", 1, 1))
        current = player.saves()["current"]
        self.assertEqual(current["label"], "device: JVM test")
        self.assertEqual(current["summary"], {"kingdoms": [
            {"slot": 0, "kind": "campaign", "day": 41, "island": 2},
            {"slot": 4, "kind": "challenge", "day": 3}]})
        self.assertEqual(current["archive"]["origin"], "android")
        self.assertEqual(marker_of(player.download()), "A")
        self.assertRegex(phone.describe()[1], r"^Saved to the cloud Today \d\d:\d\d$")
        # cloud = base, unchanged: nothing (no new revision), also after the game saved
        self.assertEqual(phone.sync()["result"], "up_to_date")
        self.assertEqual(phone.saved()["result"], "up_to_date")
        self.assertEqual(player.current(), 1)
        # cloud = base, changed: PUT If-Match
        phone.write("B")
        self.assertEqual(phone.saved()["result"], "uploaded")
        self.assertEqual((player.current(), marker_of(player.download())), (2, "B"))
        # cloud moved on, local unchanged: without a gate only noted, at the start downloaded and installed
        self.assertEqual(put_from_pc("C"), 3)
        waiting = phone.sync("background")
        self.assertEqual((waiting["result"], waiting["cloud"]), ("cloud_newer", 3))
        self.assertEqual(marker_of(phone.files()), "B")
        self.assertEqual(phone.describe()[1], "A newer cloud copy is loaded at the next start.")
        done = phone.sync("start")
        self.assertEqual((done["result"], done["base"]), ("downloaded", 3))
        self.assertEqual(marker_of(phone.files()), "C")
        self.assertEqual(marker_of(phone.backup()), "B")   # the safety copy
        self.assertRegex(phone.describe()[1], r"^Loaded from the cloud Today")
        self.assertEqual(phone.sync()["result"], "up_to_date")
        # both changed: the player chooses; nothing is touched until then
        self.assertEqual(put_from_pc("D"), 4)
        phone.write("E")
        conflict = phone.sync("start")
        self.assertEqual((conflict["result"], conflict["cloud"], conflict["base"]), ("conflict", 4, 3))
        self.assertEqual(marker_of(phone.files()), "E")
        self.assertEqual(player.current(), 4)
        self.assertIn("both changed", phone.describe()[1])
        text = json.loads(java("conflict", str(phone.dir), str(phone.release)).split("TEXT ", 1)[1])
        self.assertIn("Cloud copy, from browser", text)   # uploaded by the PC side's browser session
        self.assertIn("Campaign 1: day 99, island 3", text)
        self.assertIn("This device", text)
        self.assertIn("Campaign 1: day 41, island 3", text)
        # "Keep this device's copy": PUT If-Match the cloud's current revision
        kept = phone.resolve("keep")
        self.assertEqual((kept["result"], kept["base"]), ("uploaded", 5))
        self.assertEqual(marker_of(player.download()), "E")
        self.assertEqual(marker_of(self._revision(player, 4)), "D")  # the cloud keeps the other copy
        # both changed again, "Use the cloud copy": installed, this device's copy kept as the safety copy
        self.assertEqual(put_from_pc("F"), 6)
        phone.write("G")
        self.assertEqual(phone.sync("start")["result"], "conflict")
        used = phone.resolve("cloud")
        self.assertEqual((used["result"], used["base"]), ("downloaded", 6))
        self.assertEqual(marker_of(phone.files()), "F")
        self.assertEqual(marker_of(phone.backup()), "G")
        # 412 after the game saved: becomes the choice at the next start, never an overwrite
        self.assertEqual(put_from_pc("H"), 7)
        phone.write("I")
        refused = phone.saved()
        self.assertEqual((refused["result"], refused["cloud"]), ("conflict", 7))
        self.assertEqual((player.current(), marker_of(player.download()), marker_of(phone.files())), (7, "H", "I"))
        self.assertEqual(phone.saved()["result"], "conflict")   # no second try while the choice waits
        self.assertEqual(phone.sync("start")["result"], "conflict")
        self.assertEqual(phone.resolve("keep")["result"], "uploaded")
        self.assertEqual((player.current(), marker_of(player.download())), (8, "I"))
        # deleted on the site while this device is in step: uploaded again (If-None-Match)
        status, _, body = player.api("DELETE", "/saves/current", headers={"If-Match": '"8"'})
        self.assertEqual(status, 204, body)
        again = phone.sync()
        self.assertEqual((again["result"], again["cloud"]), ("uploaded", 9))

    def _revision(self, player, number: int) -> bytes:
        status, _, body = player.api("GET", f"/saves/revisions/{number}")
        self.assertEqual(status, 200)
        return body

    def test_a_device_unlinked_on_the_site_keeps_its_saves(self):
        player = self.account("unlinked")
        phone = self.phone("unlinked-phone")
        self.assertEqual(phone.link(self.site.relay_url, player.link_code())["result"], "linked")
        phone.write("mine")
        self.assertEqual(phone.sync()["result"], "uploaded")
        [device] = player.devices()
        self.assertEqual(player.unlink_device(device["id"]), 204)
        phone.write("mine, later")
        ended = phone.saved()
        self.assertEqual(ended["result"], "unlinked")
        self.assertIn("no longer linked", ended["message"])
        self.assertEqual(marker_of(phone.files()), "mine, later")
        self.assertFalse((phone.dir / "device-token.sealed").exists())
        self.assertEqual(phone.describe()[0], "Not linked")
        self.assertIn("no longer linked", phone.describe()[1])
        self.assertEqual(phone.sync()["result"], "not_linked")
        self.assertEqual(phone.token(), "none")
        # Linked again (same account): the old base still holds, nothing is uploaded twice.
        self.assertEqual(phone.link(self.site.relay_url, player.link_code())["result"], "linked")
        self.assertEqual(phone.sync()["result"], "uploaded")
        self.assertEqual(player.current(), 2)

    def test_a_save_larger_than_the_server_takes(self):
        with LocalAccounts("cloud-java-small", K2C_RELAY_SAVE_MAX_BYTES="1024") as small:
            player = small.account("big")
            phone = self.phone("big-phone")
            self.assertEqual(phone.link(small.relay_url, player.link_code())["result"], "linked")
            phone.write("big", pad=3000)
            refused = phone.sync()
            self.assertEqual(refused["result"], "too_large")
            self.assertIn("larger than this server takes", refused["message"])
            self.assertEqual(marker_of(phone.files()), "big")
            self.assertIsNone(player.current())
            self.assertIn("larger than this server takes", phone.describe()[1])

    def test_a_full_server_keeps_the_saves_on_the_device(self):
        # K2C_RELAY_SAVE_TOTAL_BYTES: every account's saves together; past it 507. The first
        # account's save fits, the second account's does not fit beside it.
        limits = {"K2C_RELAY_SAVE_MAX_BYTES": "4096", "K2C_RELAY_SAVE_QUOTA_BYTES": "4096",
                  "K2C_RELAY_SAVE_TOTAL_BYTES": "4096"}
        with LocalAccounts("cloud-java-full", **limits) as full:
            first = full.account("first")
            phone = self.phone("first-phone")
            self.assertEqual(phone.link(full.relay_url, first.link_code())["result"], "linked")
            phone.write("first", pad=2000)
            self.assertEqual(phone.sync()["result"], "uploaded")
            player = full.account("full")
            phone = self.phone("full-phone")
            self.assertEqual(phone.link(full.relay_url, player.link_code())["result"], "linked")
            phone.write("kept", pad=2000)
            refused = phone.sync()
            self.assertEqual(refused["result"], "refused")
            self.assertIn("no room for more saves", refused["message"])
            self.assertEqual(marker_of(phone.files()), "kept")
            self.assertIsNone(player.current())


class _StandIn(BaseHTTPRequestHandler):
    """A server that links any code and then answers what the test asks for."""
    scenario = "busy"
    requests: list[str] = []

    def log_message(self, *args):
        pass

    def _send(self, status: int, body: dict, headers: dict | None = None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self._send(200, {"token": "stand-in-token-" + "x" * 32, "account": "standin", "device": {"id": 1, "name": "x"}})

    def do_GET(self):
        type(self).requests.append("GET " + self.path)
        if self.scenario == "busy":
            self._send(503, {"error": "busy", "message": "busy"}, {"Retry-After": "3"})
        else:
            self._send(200, {"current": None, "revisions": []})

    def do_PUT(self):
        type(self).requests.append("PUT " + self.path)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(422, {"error": "invalid_archive", "message": "a manifest field is missing"})


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class AgainstStandIns(unittest.TestCase):
    """What the real server does only under load or never: 503 with Retry-After, 422, no answer."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="k2c-cloud-standin-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        _StandIn.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _StandIn)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.relay = f"ws://127.0.0.1:{self.server.server_address[1]}/v1/ws"

    def test_503_waits_as_long_as_retry_after_says(self):
        _StandIn.scenario = "busy"
        phone = Phone(self.work, "busy")
        self.assertEqual(phone.link(self.relay, "2222-3333")["result"], "linked")
        phone.write("kept")
        self.assertEqual(phone.sync()["result"], "busy")
        self.assertEqual(len(_StandIn.requests), 1)
        self.assertEqual(phone.sync()["result"], "busy")      # within Retry-After: no request at all
        self.assertEqual(phone.saved()["result"], "busy")
        self.assertEqual(len(_StandIn.requests), 1)
        self.assertRegex(phone.describe()[1], r"^The server is busy; trying again after \d\d:\d\d\.$")
        time.sleep(3.2)
        self.assertEqual(phone.sync()["result"], "busy")
        self.assertEqual(len(_StandIn.requests), 2)
        self.assertEqual(marker_of(phone.files()), "kept")

    def test_422_is_shown_and_not_sent_again_until_the_saves_change(self):
        _StandIn.scenario = "refuse"
        phone = Phone(self.work, "refused")
        self.assertEqual(phone.link(self.relay, "2222-3333")["result"], "linked")
        phone.write("odd")
        refused = phone.sync()
        self.assertEqual(refused["result"], "refused")
        self.assertIn("a manifest field is missing", refused["message"])
        puts = [r for r in _StandIn.requests if r.startswith("PUT")]
        self.assertEqual(len(puts), 1)
        self.assertEqual(phone.saved()["result"], "refused")
        self.assertEqual(len([r for r in _StandIn.requests if r.startswith("PUT")]), 1)
        self.assertIn("refused the saves", phone.describe()[1])
        phone.write("odd, changed")
        self.assertEqual(phone.saved()["result"], "refused")
        self.assertEqual(len([r for r in _StandIn.requests if r.startswith("PUT")]), 2)
        self.assertEqual(marker_of(phone.files()), "odd, changed")

    def test_a_server_that_never_answers_does_not_hold_the_start(self):
        _StandIn.scenario = "fine"
        phone = Phone(self.work, "silent")
        self.assertEqual(phone.link(self.relay, "2222-3333")["result"], "linked")
        phone.write("mine")
        # The link now points at a port that accepts and never answers.
        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        self.addCleanup(silent.close)
        link = json.loads((phone.dir / "link.json").read_text())
        link["server"] = f"http://127.0.0.1:{silent.getsockname()[1]}/api/v1"
        (phone.dir / "link.json").write_text(json.dumps(link))
        started = time.monotonic()
        outcome = phone.sync(connect=1000, read=1500)
        self.assertEqual(outcome["result"], "offline")
        self.assertLess(outcome["ms"], 4000)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(marker_of(phone.files()), "mine")
        self.assertEqual(phone.describe()[1], "Waiting for a connection")
        # A port with nothing behind it: refused at once, the same answer.
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        link["server"] = f"http://127.0.0.1:{port}/api/v1"
        (phone.dir / "link.json").write_text(json.dumps(link))
        self.assertEqual(phone.sync(connect=1000, read=1500)["result"], "offline")

    def test_link_messages_without_accounts_or_network(self):
        reason = _no_server()
        if reason:
            self.skipTest(reason)
        from k2c.relaydev import LocalRelay
        phone = Phone(self.work, "relay-only")
        with LocalRelay.start(name="cloud-java-relay-only") as relay:
            self.assertEqual(phone.link(relay.url, "2222-3333")["result"], "no_accounts")
        self.assertEqual(phone.link(relay.url, "2222-3333", connect=1000, read=1500)["result"], "offline")
        self.assertEqual(phone.link("ws://192.168.1.9:8080/v1/ws", "2222-3333")["result"], "insecure")
        self.assertEqual(phone.link("", "2222-3333")["result"], "no_relay")
        self.assertFalse((phone.dir / "link.json").exists())


if __name__ == "__main__":
    unittest.main()
