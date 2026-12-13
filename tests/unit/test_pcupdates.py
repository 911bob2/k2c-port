# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's version check (k2c/pcupdates.py): the addresses and their order, once a day,
the ETag, the off switch (no request), the version rules, answers that are not a release file, the
request itself against a local HTTP stand-in (nothing identifying sent), the console's line and the
notice reaching the window through the console program. No request leaves this computer."""
import http.server
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from k2c import pcengine, pcgui, pcpatcher, pcupdates
from k2c import version as versions

OWN, PATCH, GAME = "0.1.0", "0.1.0", "2.5.0"
NEWER = "0.3.0"                       # newer than this tree's patcher (pcpatcher.PATCHER_VERSION)


def release(patcher: str = NEWER, patch: str = PATCH, pc: bool = True, page: str | None = "https://example.org/r") -> dict:
    entry = {"version": patcher}
    if page:
        entry["page"] = page
    if pc:
        entry["pc"] = {"version": patcher, "file": "k2c-patcher.zip", "url": "https://example.org/k2c-patcher.zip",
                       "bytes": 1, "sha256": "0" * 64}
    return {"patcher": entry, "games": {GAME: {"patch": patch, "protocol": 1}}}


def body(value) -> bytes:
    return json.dumps(value).encode("utf-8")


class Fetcher:
    """A made-up network: each address answers what ``answers`` says, every call is recorded."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def __call__(self, address, etag):
        self.calls.append((address, etag))
        answer = self.answers.get(address)
        if answer is None or isinstance(answer, Exception):
            raise answer or OSError("no route")
        return answer(etag) if callable(answer) else answer


class Clock:
    def __init__(self, at: float = 1_800_000_000.0):
        self.at = at

    def __call__(self):
        return self.at


class Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="k2c-updates-"))
        self.addCleanup(shutil.rmtree, self.home, True)


class VersionTests(unittest.TestCase):
    def test_the_rules_of_the_other_readers(self):
        newer = pcupdates.is_newer
        self.assertTrue(newer("0.1.1", "0.1.0"))
        self.assertTrue(newer("v0.2", "0.1.9"))
        self.assertTrue(newer("0.1.1", "0.1.1-dev"))          # a suffixed build is older than its release
        self.assertFalse(newer("0.1.0", "0.1.0"))
        self.assertFalse(newer("0.1", "0.1.0"))               # a missing part is 0
        self.assertFalse(newer("0.1.0", "0.2.0"))
        self.assertFalse(newer("0.2.0-dev", "0.1.0"))         # a release with a suffix is not offered
        self.assertFalse(newer("latest", "0.1.0"))
        self.assertFalse(newer("0.2.0", "-x"))
        self.assertFalse(newer(None, "0.1.0"))
        self.assertTrue(newer("10.0.0", "9.99.99"))           # numbers, not text
        self.assertEqual(pcupdates.shown("v0.1.1"), "0.1.1")


class NoticeTests(unittest.TestCase):
    def notice(self, value):
        return pcupdates.notice(value, OWN, PATCH, GAME)

    def test_a_newer_patcher_with_its_page(self):
        told = self.notice(release())
        self.assertEqual((told["patcher"], told["patch"], told["page"]), (NEWER, "", "https://example.org/r"))
        self.assertEqual(told["text"], f"Patcher {NEWER} is available. You have {OWN}.")
        self.assertEqual(pcupdates.console_line(told), told["text"] + " Download: https://example.org/r")

    def test_the_pc_download_counts_and_the_link_falls_back_to_it(self):
        value = release(page=None)
        value["patcher"]["pc"]["version"] = "0.3.0"
        told = self.notice(value)
        self.assertEqual((told["patcher"], told["page"]), ("0.3.0", "https://example.org/k2c-patcher.zip"))
        self.assertIsNone(self.notice(release(pc=False)))     # a release with no PC download: nothing to tell
        value = release(page="javascript:alert(1)")
        value["patcher"]["pc"]["url"] = "file:///C:/x.exe"
        self.assertEqual(self.notice(value)["page"], "")      # no link that is not https://

    def test_a_newer_patch_for_this_game_says_to_get_the_new_patcher(self):
        told = self.notice(release(patcher=OWN, patch="0.1.1"))
        self.assertEqual((told["patcher"], told["patch"]), ("", "0.1.1"))
        # No bundles on the PC: the patch comes only with a newer PC patcher, and this release has none.
        self.assertEqual(told["text"], "Patch 0.1.1 is available for game 2.5.0. This PC patcher builds patch "
                                       "0.1.0; no newer PC patcher is out yet.")
        self.assertFalse(told["too_old"])
        both = self.notice(release(patch="0.1.1"))
        self.assertIn(f"Patcher {NEWER} is available, with patch 0.1.1", both["text"])
        other_game = release(patcher=OWN)
        other_game["games"] = {"2.6.0": {"patch": "9.0.0"}}
        self.assertIsNone(self.notice(other_game))
        self.assertIsNone(self.notice(release(patcher=OWN, patch="0.1.1-rc")))

    def test_nothing_newer_and_odd_files(self):
        self.assertIsNone(self.notice(release(patcher=OWN)))
        for odd in (None, [], {"games": []}, {"patcher": "x", "games": {GAME: "y"}}, {"patcher": {"pc": 3}, "games": {}}):
            self.assertIsNone(self.notice(odd))

    def test_what_is_not_a_release_file_is_ignored(self):
        self.assertIsNotNone(pcupdates.read_release(body(release())))
        for odd in (b"", b"not json", b"[]", b'{"patcher": {}}', b'{"games": []}', b"\xff\xfe{}",
                    b"[" * 50000 + b"]" * 50000, body({"games": {}, "pad": "x" * pcupdates.MAX_BYTES})):
            self.assertIsNone(pcupdates.read_release(odd))


class AddressTests(unittest.TestCase):
    def test_the_configured_address_first_then_the_servers(self):
        addresses = pcupdates.addresses
        self.assertEqual(addresses("", "k2c.911bob.dev"), ["https://k2c.911bob.dev/release.json"])
        self.assertEqual(addresses("https://mine.example/r.json", "k2c.911bob.dev"),
                         ["https://mine.example/r.json", "https://k2c.911bob.dev/release.json"])
        self.assertEqual(addresses("https://k2c.911bob.dev/release.json", "k2c.911bob.dev"),
                         ["https://k2c.911bob.dev/release.json"])
        key = "K" * 20
        self.assertEqual(addresses("", f"{key}@relay.example:8443"), ["https://relay.example:8443/release.json"])
        self.assertEqual(addresses("", "ws://127.0.0.1:9000/relay"), ["http://127.0.0.1:9000/release.json"])
        self.assertEqual(addresses("", "https://relay.example"), ["https://relay.example/release.json"])
        self.assertEqual(addresses("http://lan.example/release.json", "none"), ["http://lan.example/release.json"])
        self.assertEqual(addresses("", None), [])
        for refused in ("ftp://x/r.json", "file:///C:/r.json", "https://user:pw@x/r.json", "x/r.json",
                        "https://x/a b.json", "https://x:99999/r.json"):
            self.assertEqual(addresses(refused, "none"), [], refused)
        self.assertEqual(addresses("", "not a host!"), [])


class CheckTests(Home):
    SERVER = "https://k2c.911bob.dev/release.json"
    MINE = "https://mine.example/release.json"

    def check(self, answers: dict, clock: Clock | None = None):
        fetch = Fetcher(answers)
        return pcupdates.Check(self.home, fetch, clock or Clock()), fetch

    def test_once_a_day_and_the_etag(self):
        clock = Clock()
        answers = {self.SERVER: (200, body(release()), '"one"')}
        check, fetch = self.check(answers, clock)
        self.assertEqual(check.notice()["patcher"], NEWER)
        self.assertEqual(fetch.calls, [(self.SERVER, None)])
        clock.at += pcupdates.DAY - 1                         # within the day: the kept answer, no request
        self.assertEqual(check.notice()["patcher"], NEWER)
        self.assertEqual(len(fetch.calls), 1)
        clock.at += 1                                         # a day: asked again, with the ETag
        answers[self.SERVER] = (304, b"", None)
        self.assertEqual(check.notice()["patcher"], NEWER)
        self.assertEqual(fetch.calls[-1], (self.SERVER, '"one"'))
        self.assertEqual(json.loads((self.home / "updates.json").read_text(encoding="utf-8"))["at"], clock.at)
        clock.at += 60                                        # the 304 counts as an answer
        check.notice()
        self.assertEqual(len(fetch.calls), 2)
        clock.at -= 3600                                      # the clock set back past the answer: asked again
        check.notice()
        self.assertEqual(len(fetch.calls), 3)

    def test_off_asks_nobody(self):
        check, fetch = self.check({self.SERVER: (200, body(release()), None)})
        self.assertEqual(pcupdates.command("off", home=self.home, say=lambda *_: None, check=check), 0)
        self.assertFalse(check.enabled())
        self.assertIsNone(check.notice())
        self.assertIsNone(check.notice(force=True))
        said = []
        self.assertEqual(pcupdates.command("check", home=self.home, say=said.append, check=check), 1)
        pcupdates.at_start(home=self.home, say=said.append, check=check)
        self.assertEqual(fetch.calls, [])
        self.assertIn("off", said[0])
        pcupdates.command("on", home=self.home, say=lambda *_: None, check=check)
        self.assertEqual(check.notice()["patcher"], NEWER)
        self.assertEqual(len(fetch.calls), 1)

    def test_the_addresses_in_order_and_failures_are_silent(self):
        pcupdates.save_settings(self.home, release_url=self.MINE)
        check, fetch = self.check({self.MINE: OSError("offline"), self.SERVER: (200, body(release()), None)})
        self.assertEqual(check.notice()["patcher"], NEWER)
        self.assertEqual([address for address, _ in fetch.calls], [self.MINE, self.SERVER])
        nothing, fetch = self.check({})
        (self.home / "updates.json").unlink(missing_ok=True)
        self.assertIsNone(nothing.notice())                   # offline everywhere: nothing, nothing kept
        self.assertFalse((self.home / "updates.json").exists())
        self.assertEqual(len(fetch.calls), 2)

    def test_answers_that_are_not_a_release_file_are_passed_over(self):
        pcupdates.save_settings(self.home, release_url=self.MINE)
        for bad in ((200, b"<html>not json</html>", None), (200, b"x" * (pcupdates.MAX_BYTES + 1), None),
                    (200, body({"patcher": {"version": "9.0.0"}}), None), (500, b"", None), (404, b"", None),
                    (304, b"", None)):
            (self.home / "updates.json").unlink(missing_ok=True)
            check, fetch = self.check({self.MINE: bad, self.SERVER: (200, body(release()), None)})
            self.assertEqual(check.notice()["patcher"], NEWER, bad[:1])
            self.assertEqual(len(fetch.calls), 2)
            self.assertEqual(json.loads((self.home / "updates.json").read_text(encoding="utf-8"))["url"], self.SERVER)

    def test_another_server_is_asked_at_once_and_its_answer_alone_counts(self):
        check, fetch = self.check({self.SERVER: (200, body(release()), None),
                                   "https://own.example/release.json": (200, body(release(patcher=OWN)), None)})
        self.assertEqual(check.notice()["patcher"], NEWER)
        pcupdates.remember_server("own.example", self.home)  # a build for a self-hosted server
        self.assertIsNone(check.notice())                    # asked now, not in a day; its answer counts
        self.assertEqual(fetch.calls[-1][0], "https://own.example/release.json")
        pcupdates.remember_server(None, self.home)            # a build without a server: nobody to ask
        self.assertEqual(check.addresses(), [])
        self.assertIsNone(check.notice())
        self.assertEqual(len(fetch.calls), 2)


class StandInServer(http.server.BaseHTTPRequestHandler):
    """A local release file with an ETag; every request's line and headers are recorded."""

    seen: list = []
    payload = body(release())

    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers)))
        if self.path == "/big.json":
            data = b" " * (pcupdates.MAX_BYTES + 10) + b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):
        pass


class LocalServer(Home):
    def setUp(self):
        super().setUp()
        StandInServer.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandInServer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}/release.json"

    def test_the_request_against_a_local_stand_in(self):
        status, data, etag = pcupdates.http_get(self.address, None)
        self.assertEqual((status, etag), (200, '"v1"'))
        self.assertEqual(json.loads(data), release())
        status, data, etag = pcupdates.http_get(self.address, '"v1"')
        self.assertEqual((status, data), (304, b""))
        status, data, _ = pcupdates.http_get(self.address.replace("release.json", "big.json"), None)
        self.assertEqual(len(data), pcupdates.MAX_BYTES + 1)    # read no further than the limit
        self.assertIsNone(pcupdates.read_release(data))
        path, headers = StandInServer.seen[0]
        self.assertEqual(path, "/release.json")                   # no query
        names = {name.lower() for name in headers}
        self.assertLessEqual(names, {"host", "accept", "user-agent", "connection", "accept-encoding",
                                     "if-none-match"}, names)
        self.assertEqual(headers["User-Agent"], "K2C-Patcher")    # no version, nothing of this computer
        self.assertNotIn(pcpatcher.PATCHER_VERSION, json.dumps(StandInServer.seen))

    def test_the_console_says_one_line_at_start(self):
        pcupdates.save_settings(self.home, release_url=self.address, server="none")
        said = []
        pcupdates.at_start(home=self.home, say=said.append)
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith(f"Patcher {NEWER} is available. You have {pcpatcher.PATCHER_VERSION}."), said)
        self.assertTrue(said[0].endswith(" Download: https://example.org/r"), said)
        pcupdates.at_start(home=self.home, say=said.append)    # the same day: the kept answer, no request
        self.assertEqual(len(StandInServer.seen), 1)
        self.assertEqual(said[0], said[1])

    def test_the_commands(self):
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(self.home)}), \
                unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(pcpatcher.main(["updates", "url", self.address]), 0)
            self.assertEqual(pcpatcher.main(["updates", "off"]), 0)
            self.assertEqual(pcpatcher.main(["updates"]), 0)
            self.assertEqual(StandInServer.seen, [])           # off: not even the status asks
            self.assertEqual(pcpatcher.main(["updates", "on"]), 0)
            self.assertEqual(pcpatcher.main(["updates", "check"]), 0)
            self.assertEqual(pcpatcher.main(["updates", "url", "ftp://x"]), 1)
        text = out.getvalue()
        self.assertIn(f"It asks: {self.address}, then https://{pcpatcher.DEFAULT_SERVER}/release.json.", text)
        self.assertIn(f"Patcher {NEWER} is available", text)
        self.assertEqual(len(StandInServer.seen), 1)
        self.assertEqual(pcupdates.load_settings(self.home)["release_url"], self.address)

    def test_the_notice_reaches_the_window_through_the_console_program(self):
        pcupdates.save_settings(self.home, release_url=self.address, server="none")
        engine = pcgui.ChildEngine.real(storage=self.home, update_check=True)
        posted = []
        told = engine.updates(pcgui.GuiConsole(lambda kind, **fields: posted.append((kind, fields)), "updates"))
        self.assertEqual(told["patcher"], NEWER)
        self.assertEqual(len(StandInServer.seen), 1)
        update = [fields for kind, fields in posted if kind == "update"]
        self.assertEqual(len(update), 1)
        flow = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        flow.on_event("update", update[0])
        self.assertEqual(flow.update, {"text": told["text"], "page": "https://example.org/r", "too_old": False,
                                       "offer": False, "patch": ""})
        quiet = pcgui.ChildEngine.real(storage=self.home)        # the tests' real engine: asks nobody
        self.assertIsNone(quiet.updates(pcgui.GuiConsole(lambda *a, **k: None, "updates"), force=True))
        self.assertEqual(len(StandInServer.seen), 1)


class WindowSideTests(unittest.TestCase):
    def test_the_flow_keeps_only_a_safe_link(self):
        flow = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        flow.on_event("update", {"job": "updates", "notice": {"text": "Patcher 9 is available.",
                                                               "page": "file:///C:/Windows/notepad.exe"}})
        self.assertEqual(flow.update, {"text": "Patcher 9 is available.", "page": "", "too_old": False,
                                       "offer": False, "patch": ""})
        flow.on_event("update", {"notice": {"text": "  ", "page": "https://x"}})
        self.assertEqual(flow.update["text"], "Patcher 9 is available.")          # an empty notice changes nothing
        for bad in ("http://x/r", "https://user@x/r", "https://x/a b", "javascript:x", None, 3):
            self.assertEqual(pcgui.update_link(bad), "")
        self.assertEqual(pcgui.update_link("https://example.org/releases/1"), "https://example.org/releases/1")

    def test_the_stand_in_tells_of_a_newer_patcher_without_asking_anybody(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        engine = pcgui.ChildEngine.stand_in(state / "s.json")
        posted = []
        told = engine.updates(pcgui.GuiConsole(lambda kind, **fields: posted.append((kind, fields)), "updates"))
        self.assertTrue(pcupdates.is_newer(told["patcher"], pcpatcher.PATCHER_VERSION))
        self.assertEqual([kind for kind, _ in posted], ["update"])
        silent = pcgui.ChildEngine.stand_in(state / "s.json", release=None)
        self.assertIsNone(silent.updates(pcgui.GuiConsole(lambda *a, **k: None, "updates")))
        self.assertEqual(pcengine.PROTOCOL, 3)

    def test_the_game_version_and_patch_it_reads(self):
        self.assertEqual(pcpatcher.GAME_VERSION, "2.5.3")
        self.assertEqual(pcupdates.notice(pcgui.stand_in_release())["have_patch"], versions.PATCH_VERSION)


def least(value: dict, general: str | None = None, pc: str | None = None) -> dict:
    """``value`` with ``patcher.min_version`` and/or ``patcher.pc.min_version``."""
    value = json.loads(json.dumps(value))
    if general is not None:
        value["patcher"]["min_version"] = general
    if pc is not None:
        value["patcher"]["pc"]["min_version"] = pc
    return value


class TooOldTests(unittest.TestCase):
    """The forced update: a patcher older than the release's least one refuses to start a build;
    only an answer that came from the release file can say so."""

    def test_the_least_version_and_the_pc_override(self):
        self.assertEqual(pcupdates.min_version(least(release(), general="0.2.0")), "0.2.0")
        self.assertEqual(pcupdates.min_version(least(release(), general="0.2.0", pc="0.1.0")), "0.1.0")
        self.assertEqual(pcupdates.min_version(least(release(), pc="v0.3")), "0.3")
        self.assertEqual(pcupdates.min_version(least(release(pc=False), general="0.2.0")), "0.2.0")
        for odd in ("0.2.0-rc", "later", 2, None, ""):
            self.assertEqual(pcupdates.min_version(least(release(), general=odd)), "", odd)
        for odd in (None, [], {"patcher": 3}, {"games": {}}):
            self.assertEqual(pcupdates.min_version(odd), "")

    def test_the_refusal_and_its_words(self):
        refused = pcupdates.too_old(least(release(), general=NEWER), OWN)
        self.assertEqual(refused["text"], f"This patcher is too old. Get patcher {NEWER} to build; you have {OWN}.")
        self.assertEqual(refused["page"], "https://example.org/r")
        # The newest PC patcher is older than the least one (not out yet): "or newer".
        value = least(release(patcher="0.1.5"), general="0.1.5", pc="0.2.0")
        self.assertEqual(pcupdates.too_old(value, OWN)["text"],
                         f"This patcher is too old. Get patcher 0.2.0 or newer to build; you have {OWN}.")
        self.assertIn("0.3.0 or newer", pcupdates.too_old(least(release(pc=False), general="0.3.0"), OWN)["text"])
        told = pcupdates.notice(least(release(patch="0.1.1"), general=NEWER), OWN, PATCH, GAME)
        self.assertTrue(told["too_old"])
        self.assertEqual(told["text"], refused["text"])                     # the refusal says it, nothing else
        self.assertEqual(pcupdates.console_line(told), refused["text"] + " Download: https://example.org/r")
        # Nothing newer and only the refusal: still told.
        self.assertTrue(pcupdates.notice(least(release(patcher=OWN, pc=False), general="0.1.1"), OWN, PATCH, GAME)["too_old"])

    def test_not_too_old(self):
        for value in (least(release(), general=OWN), least(release(), general="0.0.9"),
                      least(release(), general=NEWER, pc=OWN), least(release(), general="0.1"), release()):
            self.assertIsNone(pcupdates.too_old(value, OWN))
            told = pcupdates.notice(value, OWN, PATCH, GAME)
            self.assertFalse(told and told["too_old"])
        # A build with a suffix is older than its release (the same rule as every other comparison).
        self.assertIsNotNone(pcupdates.too_old(least(release(), general=OWN), OWN + "-dev"))

    def test_the_console_refuses_and_names_the_page(self):
        pcupdates.refuse_if_too_old(None)
        pcupdates.refuse_if_too_old(pcupdates.notice(release(), OWN, PATCH, GAME))
        with self.assertRaises(pcupdates.ToolError) as caught:
            pcupdates.refuse_if_too_old(pcupdates.notice(least(release(), general=NEWER), OWN, PATCH, GAME))
        self.assertEqual(str(caught.exception), f"This patcher is too old. Get patcher {NEWER} to build; you have "
                                                f"{OWN}. Download: https://example.org/r")


class TooOldCheckTests(Home):
    """Where the refusal comes from: the check's answer, fresh or kept, from an address it asks now."""
    SERVER = CheckTests.SERVER

    def setUp(self):
        super().setUp()
        own = pcpatcher.PATCHER_VERSION
        numbers = [int(part) for part in own.split("-")[0].split(".")]
        self.need = f"{numbers[0]}.{numbers[1] + 1}.0"
        self.blocking = least(release(patcher=self.need), general=self.need)

    def keep(self, value, url=None, at=None):
        """An answer kept by the daily check, as if it had come a minute ago."""
        state = {"at": at if at is not None else __import__("time").time() - 60, "url": url or self.SERVER,
                 "etag": "", "body": json.dumps(value)}
        (self.home / "updates.json").write_text(json.dumps(state), encoding="utf-8")

    def test_offline_off_or_unreadable_never_refuses(self):
        said = []
        offline = pcupdates.Check(self.home, Fetcher({}), Clock())
        self.assertIsNone(pcupdates.at_start(home=self.home, say=said.append, check=offline))
        garbage = pcupdates.Check(self.home, Fetcher({self.SERVER: (200, b"{not json", None)}), Clock())
        self.assertIsNone(pcupdates.at_start(home=self.home, say=said.append, check=garbage))
        self.assertEqual(said, [])
        self.keep(self.blocking)
        self.assertIsNotNone(pcupdates.kept_refusal(home=self.home))
        pcupdates.save_settings(self.home, update_check=False)              # off: nothing refuses, nobody asked
        off = pcupdates.Check(self.home, Fetcher({self.SERVER: (200, body(self.blocking), None)}), Clock())
        self.assertIsNone(pcupdates.at_start(home=self.home, say=said.append, check=off))
        self.assertIsNone(pcupdates.kept_refusal(home=self.home))
        self.assertEqual(off.fetch.calls, [])

    def test_a_kept_answer_counts_only_from_an_address_asked_now(self):
        self.keep(self.blocking)
        self.assertEqual(pcupdates.kept_refusal(home=self.home)["need"], self.need)
        self.keep(self.blocking, url="https://elsewhere.example/release.json")
        self.assertIsNone(pcupdates.kept_refusal(home=self.home))

    def test_the_fresh_answer_refuses_at_start_without_printing_twice(self):
        check = pcupdates.Check(self.home, Fetcher({self.SERVER: (200, body(self.blocking), None)}), Clock())
        said = []
        told = pcupdates.at_start(home=self.home, say=said.append, check=check)
        self.assertTrue(told["too_old"])
        self.assertEqual(said, [])                       # the caller's refusal prints it, as the error
        with self.assertRaises(pcupdates.ToolError):
            pcupdates.refuse_if_too_old(told)

    def test_build_and_wizard_exit_with_the_reason_before_they_start(self):
        self.keep(self.blocking)
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(self.home)}), \
                unittest.mock.patch.object(pcpatcher, "build") as build, \
                unittest.mock.patch.object(pcpatcher, "wizard") as wizard, \
                unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(pcpatcher.main(["build", "--accept-terms"]), 1)
            self.assertEqual(pcpatcher.main(["wizard"]), 1)
            build.assert_not_called()
            wizard.assert_not_called()
            # --no-update-check: the check is off for this run, so nothing refuses (the build is mocked).
            self.assertEqual(pcpatcher.main(["build", "--accept-terms", "--no-update-check"]), 0)
            build.assert_called_once()
            # The other commands keep working: the updates command tells what the answer says.
            self.assertEqual(pcpatcher.main(["updates"]), 0)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 2, err.getvalue())
        want = (f"error: This patcher is too old. Get patcher {self.need} to build; you have "
                f"{pcpatcher.PATCHER_VERSION}. Download: https://example.org/r")
        self.assertEqual(lines, [want, want])
        self.assertIn("a new build is refused", out.getvalue())

    def test_the_windows_build_job_is_the_second_guard(self):
        self.keep(self.blocking)
        engine = pcengine.Engine(storage=self.home, update_check=True)
        with unittest.mock.patch.object(pcpatcher, "build") as build:
            with self.assertRaises(pcupdates.ToolError) as caught:
                engine.build({"server": pcpatcher.DEFAULT_SERVER}, None)
            build.assert_not_called()
            self.assertTrue(str(caught.exception).startswith("This patcher is too old."))
            pcengine.Engine(storage=self.home, update_check=False).build({"server": pcpatcher.DEFAULT_SERVER}, None)
            build.assert_called_once()


class WindowTooOldTests(unittest.TestCase):
    def flow(self, too_old: bool):
        flow = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        flow.on_event("update", {"job": "updates", "notice": {"text": "This patcher is too old.",
                                                               "page": "https://example.org/r", "too_old": too_old}})
        return flow

    def test_the_start_screen_and_the_build_are_refused(self):
        flow = self.flow(True)
        self.assertTrue(flow.too_old())
        self.assertEqual(flow.primary(), ("Start", False, None))
        with self.assertRaises(ValueError):
            flow.next()
        flow.screen = "build"
        self.assertEqual(flow.primary(), ("Start the build", False, "build"))
        flow.screen, flow.build_state = "failure", "failed"
        self.assertEqual(flow.primary(), ("Retry", False, "retry"))
        # What is not a new build stays: back, the result's Close.
        self.assertTrue(flow.can_go_back())
        flow.screen = "result"
        self.assertEqual(flow.primary(), ("Close", True, "close"))

    def test_other_news_refuses_nothing(self):
        flow = self.flow(False)
        self.assertFalse(flow.too_old())
        self.assertEqual(flow.primary(), ("Start", True, "next"))
        odd = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        odd.on_event("update", {"notice": {"text": "x", "too_old": "yes"}})      # only true is true
        self.assertFalse(odd.too_old())


if __name__ == "__main__":
    unittest.main()
