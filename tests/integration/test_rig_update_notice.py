# SPDX-License-Identifier: AGPL-3.0-or-later
"""The patch notice (port/mod/K2C.Mod/Net/UpdateCheck.cs) against a local stand-in for the
release file, on the desktop rig.

Test instances ask only when ``K2C_RELEASE_URL`` names an address (the other rig suites make no
request); here it points at a small HTTP server on loopback that serves a release file whose
patch for the game's version is newer than the build's. One headless instance at a time:

1. a new instance asks once at start; the request carries no identifier (no query, no cookie,
   no header but the engine's own); nothing is shown at the loader nor over play; the first time
   the game's menu is open the game's message box tells "Patch 9.9.9 is available. Update with
   the K2C Port patcher.", one tap closes it; the Mod page's last line is ``K2C Port GAME-PATCH``;
2. started again within the day it does not ask, and does not tell again;
3. a new instance whose built-in address does not answer asks ``/release.json`` on the host of
   its server address (``K2C_RELAY``) and tells from that answer;
4. a new instance that gets an answer that is not a release file says nothing and keeps no answer;
   its player then switches "Check for patches" off on the Mod page, and after a restart no request
   is made at all.

Boots the game five times (one to five minutes); runs through ``python -m k2c test rig``.
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.integration.test_rig import RUN, _prerequisites

PATCH = "9.9.9"
SETTING = "net.update_check"
NOTICE = f"Patch {PATCH} is available. Update with the K2C Port patcher."


class ReleaseServer:
    """Serves /release.json (a release file with an ETag), /garbage.json (an HTML page) and
    records every request: path, headers."""

    def __init__(self, game_version: str):
        self.requests: list[dict] = []
        body = json.dumps({"patcher": {"version": "1.0.0", "page": "https://example.org/k2c"},
                           "games": {game_version: {"patch": PATCH, "protocol": 1, "note": "Test."},
                                     "0.0.1": {"patch": "0.0.1", "protocol": 1}}}).encode()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                if self.path == "/release.json":
                    if self.headers.get("If-None-Match") == '"r1"':
                        self.send_response(304)
                        self.send_header("ETag", '"r1"')
                        self.end_headers()
                        return
                    self._send(200, "application/json", body, {"ETag": '"r1"'})
                elif self.path == "/garbage.json":
                    self._send(200, "text/html", b"<html><body>Not here</body></html>")
                else:
                    self._send(404, "text/plain", b"no")

            def _send(self, code, kind, data, extra=None):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def _dead_port() -> int:
    from k2c.rig import free_port
    return free_port()   # nothing listens there once the probe socket is closed


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test rig`")
class PatchNotice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        from k2c.steam import find_copy
        cls.rig_module = rig
        cls.game_version = find_copy().macos_version()
        cls.rig = rig.build_rig("macos")
        cls.server = ReleaseServer(cls.game_version)
        cls.r: dict = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.server.stop()

    @classmethod
    def _run(cls, name: str, fresh: bool, env: dict[str, str], steps=None) -> dict:
        """Starts one instance, waits until the notice has done what it does at the title, runs
        ``steps(game)``, quits. Returns the last update_check state and what the steps returned."""
        env = {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", **env}
        instance = cls.rig_module.launch(cls.rig, name, automation=True, fresh=fresh, extra_env=env)
        game = None
        try:
            game = instance.client(timeout=150)
            settled = cls._settled(game)
            out = {"check": settled, "extra": steps(game) if steps else None}
            out["exceptions"] = [e for e in game.events if e.get("event") == "log_error" and e.get("type") == "Exception"]
            return out
        finally:
            if game is not None:
                try:
                    game.quit()
                except Exception:
                    pass
                instance.wait(30)
                game.close()
            instance.kill()

    @staticmethod
    def _settled(game, timeout: float = 120) -> dict:
        deadline = time.monotonic() + timeout
        state = {}
        while time.monotonic() < deadline:
            state = game.request("update_check", action="state")
            if state.get("phase") == "Done":
                return state
            time.sleep(0.5)
        raise AssertionError(f"the patch notice did not settle within {timeout:.0f}s: {state}")

    @staticmethod
    def _menu(game, expect_box: bool) -> dict:
        """Starts a campaign, waits a little with the menu closed, then opens the game's menu (the
        multiplayer panel) and reports what the notice did; with a box, taps it away."""
        out = {"started": game.new_game()}
        time.sleep(2)
        out["in_play"] = game.request("update_check", action="state")
        out["opened"] = game.request("net_ui", action="open", check=False, timeout=90)
        deadline = time.monotonic() + (20 if expect_box else 4)
        state = {}
        while time.monotonic() < deadline:
            state = game.request("update_check", action="state")
            if state.get("dialog_open") and state.get("shown_patch"):
                break
            time.sleep(0.5)
        out["menu"] = state
        if state.get("dialog_open"):
            out["dismissed"] = game.request("net_ui", action="dismiss", check=False, timeout=60)
            out["after"] = game.request("update_check", action="state")
        out["page"] = game.request("mod_ui", action="state")
        out["game"] = game.state()
        return out

    @classmethod
    def _scenario(cls):
        r, server = cls.r, cls.server
        release = server.url("/release.json")

        # 1. A new instance: one request, the notice in the menu, the Mod page's version line.
        before = len(server.requests)
        r["first"] = cls._run("update-a", True, {"K2C_RELEASE_URL": release}, lambda g: cls._menu(g, True))
        r["first_requests"] = server.requests[before:]

        # 2. Again within the day: no request, no second notice.
        before = len(server.requests)
        r["again"] = cls._run("update-a", False, {"K2C_RELEASE_URL": release}, lambda g: cls._menu(g, False))
        r["again_requests"] = server.requests[before:]

        # 3. The built-in address is dead: the server address's host is asked.
        before = len(server.requests)
        dead = f"http://127.0.0.1:{_dead_port()}/release.json"
        relay = f"ws://127.0.0.1:{server.port}/v1/ws"
        r["fallback"] = cls._run("update-b", True, {"K2C_RELEASE_URL": dead, "K2C_RELAY": relay},
                                 lambda g: cls._menu(g, True))
        r["fallback_requests"] = server.requests[before:]
        r["fallback_dead"] = dead

        # 4. A bad answer is silent; the switch off means no request after a restart.
        before = len(server.requests)

        def bad_then_off(game):
            out = cls._menu(game, False)
            out["switched"] = game.request("mod_settings", action="set", key=SETTING, value="off")
            return out
        r["bad"] = cls._run("update-c", True, {"K2C_RELEASE_URL": server.url("/garbage.json")}, bad_then_off)
        r["bad_requests"] = server.requests[before:]
        before = len(server.requests)
        r["off"] = cls._run("update-c", False, {"K2C_RELEASE_URL": release})
        r["off_requests"] = server.requests[before:]

    def result(self, key: str):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_a_new_build_asks_once_and_tells_in_the_menu(self):
        extra = self.result("first")["extra"]
        self.assertEqual([q["path"] for q in self.result("first_requests")], ["/release.json"], self.result("first")["check"])
        self.assertEqual(self.result("first")["check"]["result"], "answered (200)")
        menu = extra["menu"]
        self.assertEqual(menu["shown_patch"], PATCH, menu)
        self.assertEqual(menu["shown_text"], NOTICE)
        self.assertEqual(menu["message_shown"], NOTICE)
        self.assertTrue(menu["dialog_open"], "the message box is up")
        self.assertEqual(menu["told"], PATCH)
        self.assertEqual(menu["etag"], '"r1"')
        self.assertTrue(extra["dismissed"].get("ok"), extra["dismissed"])
        self.assertFalse(extra["after"]["dialog_open"], "one tap and it is gone")
        self.assertEqual(extra["game"]["program_state"], "RunningGame", "told in the menu of a running campaign")

    def test_nothing_is_shown_over_play(self):
        in_play = self.result("first")["extra"]["in_play"]
        self.assertIsNone(in_play["shown_patch"], in_play)
        self.assertFalse(in_play["dialog_open"])
        self.assertEqual(in_play["pending"], NOTICE, "known, kept for the menu")

    def test_the_request_carries_no_identifier(self):
        headers = self.result("first_requests")[0]["headers"]
        self.assertNotIn("?", self.result("first_requests")[0]["path"])
        self.assertNotIn("cookie", headers)
        self.assertNotIn("authorization", headers)
        self.assertNotIn("if-none-match", headers, "the first request has no stored answer to revalidate")
        # Unity's own: the engine names itself (User-Agent, X-Unity-Version), the same for every
        # game made with that engine version; nothing of the player's or of this build.
        self.assertEqual([name for name in headers if (name.startswith("x-") and name != "x-unity-version") or "k2c" in name], [])
        self.assertTrue(headers.get("user-agent", "").startswith("UnityPlayer/"), headers)
        for value in headers.values():
            self.assertNotIn(self.result("first")["check"]["game_patch"], value, "the build's version is not sent")

    def test_the_mod_page_shows_game_dash_patch(self):
        from k2c import version
        page = self.result("first")["extra"]["page"]
        self.assertEqual(page["version"], f"K2C Port {self.game_version}-{version.PATCH_VERSION}".upper(), page)
        self.assertEqual(self.result("first")["check"]["game_patch"], f"{self.game_version}-{version.PATCH_VERSION}")
        keys = [row["key"] for row in page["rows"]]
        self.assertIn(SETTING, keys)

    def test_within_a_day_no_request_and_no_second_notice(self):
        check = self.result("again")["check"]
        menu = self.result("again")["extra"]["menu"]
        self.assertEqual(self.result("again_requests"), [])
        self.assertIn("less than a day", check["result"])
        self.assertIsNone(menu["shown_patch"], menu)
        self.assertFalse(menu["dialog_open"])
        self.assertIsNone(menu["pending"])

    def test_the_server_address_is_the_second_address(self):
        check = self.result("fallback")["check"]
        self.assertEqual(check["asked"], [self.result("fallback_dead"), self.server.url("/release.json")], check)
        self.assertEqual([q["path"] for q in self.result("fallback_requests")], ["/release.json"])
        self.assertEqual(self.result("fallback")["extra"]["menu"]["shown_patch"], PATCH, check)

    def test_a_bad_answer_is_silent(self):
        check = self.result("bad")["check"]
        self.assertEqual([q["path"] for q in self.result("bad_requests")], ["/garbage.json"])
        menu = self.result("bad")["extra"]["menu"]
        self.assertIsNone(menu["shown_patch"], menu)
        self.assertFalse(menu["dialog_open"])
        self.assertEqual(check["answered_at"], "", "a bad answer is not kept: the next start asks again")
        self.assertIn("no usable answer", check["result"])
        self.assertEqual(self.result("bad")["extra"]["switched"]["value"], 0, "switched off")

    def test_switched_off_no_request_is_made(self):
        check = self.result("off")["check"]
        self.assertEqual(self.result("off_requests"), [])
        self.assertFalse(check["enabled"])
        self.assertIn("off", check["result"])
        self.assertEqual(check["asked"], [])

    def test_no_exceptions(self):
        for key in ("first", "again", "fallback", "bad", "off"):
            self.assertEqual(self.result(key)["exceptions"], [], key)


if __name__ == "__main__":
    unittest.main()
