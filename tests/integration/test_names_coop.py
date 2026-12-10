# SPDX-License-Identifier: AGPL-3.0-or-later
"""Player names in co-op on the desktop rig (docs/port/player-names.md).

One scenario with a local relay, a host H, a client C and (when the PC has the memory) a watcher
W, all started without the K2C_PLAYER_NAME test knob, so that the Mod page's Name entry decides:

* H types its name into the Mod page's own field (``mod_ui type``); C and W store theirs with
  ``mod_settings set``;
* each side's network panel lists the other with its role ("BEN IS PLAYING", "PLAYING WITH
  ANNA, THE HOST", "WALT IS WATCHING") and each peer's patch version arrived (INFO);
* the join notices name the peer ("BEN JOINED", "ANNA" / "HOSTS THIS GAME. YOU PLAY TOO.");
* a name changed mid-session reaches the peer, with a notice, both ways;
* a hostile, over-long name (markup, a direction override, 40 letters) is cut to 16 plain letters
  before it is stored and arrives as stored;
* the game's pause-screen name box: whether it is shown, and that it carries the names when it is;
* the leave notices name the peer ("WALT LEFT", "BEN LEFT").

Runs with K2C_RUN_MULTIPLAYER=1 (``python -m unittest tests.integration.test_names_coop``).
"""
from __future__ import annotations

import ctypes
import json
import re
import unittest
from pathlib import Path

from tests.integration import mp_support as mp

REPORTS = Path(__file__).resolve().parents[2] / "work" / "multiplayer"

NAME_KEY = "player.name"
HOSTILE = "<color=red>Mallory</color>" + chr(0x202E) + "x" * 40
HOSTILE_CLEAN = "Mallory" + "x" * 9
ADDRESS = re.compile(r"\d+\.\d+\.\d+\.\d+|[0-9a-fA-F]+:[0-9a-fA-F:]+")


def _ui(game, action: str, timeout: float = 60, **params) -> dict:
    return game.request("net_ui", action=action, check=False, timeout=timeout, **params)


def free_memory_gb() -> float:
    """Free physical memory in GB (Windows); a large number elsewhere."""
    try:
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                        ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                        ("avail_extended", ctypes.c_ulonglong)]
        status = Status()
        status.length = ctypes.sizeof(Status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.avail / 2 ** 30
    except Exception:
        return 99.0


def _peer(state: dict, role: str) -> dict | None:
    for peer in state.get("peers", []):
        if peer.get("role") == role:
            return peer
    return None


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class NamesCoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="names")
        cls.r = {}
        cls.games = {}
        cls.instances = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.games.items()}
            for game in cls.games.values():
                try:
                    game.quit()
                except Exception:
                    pass
            for instance in cls.instances.values():
                instance.wait(30)
            for game in cls.games.values():
                game.close()
            for instance in cls.instances.values():
                instance.kill()
            cls.relay.stop()
            REPORTS.mkdir(parents=True, exist_ok=True)
            (REPORTS / "names_coop.json").write_text(json.dumps(cls.r, indent=1, default=str), encoding="utf-8")

    @classmethod
    def _start(cls, name: str):
        # An empty knob: the Mod page's Name entry decides (PlayerNameSetting.LocalName).
        instance = mp.launch(name, "")
        cls.instances[name] = instance
        cls.games[name] = instance.client(timeout=150)
        return cls.games[name]

    @staticmethod
    def _until(game, predicate, timeout: float, what: str) -> dict:
        seen = {}

        def check():
            state = _ui(game, "state")
            seen["last"] = {k: state.get(k) for k in ("status_line", "peers", "notices", "session_state", "local_name")}
            return state if predicate(state) else None
        try:
            return mp.wait_until(check, timeout, what=what)
        except AssertionError as error:
            raise AssertionError(f"{error}; last: {seen.get('last')}") from None

    @staticmethod
    def _notice(game, text: str, timeout: float = 30) -> dict:
        return mp.wait_until(lambda: (lambda s: s if text in s.get("notices", []) else None)(_ui(game, "state")),
                             timeout, what=f"the notice {text!r}")

    @classmethod
    def _scenario(cls):
        r = cls.r
        url = cls.relay.url
        H = cls._start("names-H")
        C = cls._start("names-C")
        for game in (H, C):
            game.new_game()
        C.save()

        # H types its name into the Mod page's field; C stores its name.
        r["h_page"] = H.request("mod_ui", action="open", timeout=90)
        r["h_typed"] = H.request("mod_ui", action="type", key=NAME_KEY, value="  Anna  ")
        r["h_page_state"] = H.request("mod_ui", action="state")
        H.request("mod_ui", action="close", check=False)
        r["h_entry"] = H.request("mod_settings", action="get", key=NAME_KEY)
        r["c_set"] = C.request("mod_settings", action="set", key=NAME_KEY, value="Ben")
        r["c_local"] = _ui(C, "state")["local_name"]

        r["host"] = H.host(url)
        r["join"] = C.join(url, r["host"]["code"])
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        mp.wait_until(lambda: C.net_state()["state"] == "Connected", 60, what="client Connected")

        # The panel and the notices on both sides.
        r["h_connected"] = cls._until(H, lambda s: _peer(s, "Client") and _peer(s, "Client")["has_info"]
                                      and "BEN IS PLAYING" in s["status_line"], 30, "the host's panel naming Ben")
        r["h_join_notice"] = cls._notice(H, "BEN JOINED\nAS THE SECOND PLAYER.")
        r["c_connected"] = cls._until(C, lambda s: _peer(s, "Host") and _peer(s, "Host")["has_info"]
                                      and "PLAYING WITH ANNA, THE HOST" in s["status_line"], 30, "the client's panel naming Anna")
        r["c_join_notice"] = cls._notice(C, "ANNA\nHOSTS THIS GAME. YOU PLAY TOO.")
        r["h_net"] = H.net_state()
        r["c_net"] = C.net_state()

        # The game's pause-screen name box, with the menu open on each side.
        _ui(H, "open")
        r["h_box"] = mp.wait_until(lambda: (lambda s: s if s["user_box"]["remote"] != "--" or not s["user_box"]["active"] else None)(
            _ui(H, "state")), 15, what="the host's name box")
        _ui(H, "close")
        _ui(C, "open")
        r["c_box"] = mp.wait_until(lambda: (lambda s: s if s["user_box"]["remote"] != "--" or not s["user_box"]["active"] else None)(
            _ui(C, "state")), 15, what="the client's name box")
        _ui(C, "close")

        # Renames mid-session, both ways.
        C.request("mod_settings", action="set", key=NAME_KEY, value="Bea")
        r["h_renamed"] = cls._until(H, lambda s: (_peer(s, "Client") or {}).get("name") == "Bea" and "BEA IS PLAYING" in s["status_line"],
                                    20, "the host to see the new name")
        r["h_rename_notice"] = cls._notice(H, "BEA\nIS THE NEW NAME OF BEN.")
        H.request("mod_settings", action="set", key=NAME_KEY, value="Anya")
        r["c_renamed"] = cls._until(C, lambda s: (_peer(s, "Host") or {}).get("name") == "Anya", 20, "the client to see the new name")
        r["c_rename_notice"] = cls._notice(C, "ANYA\nIS THE NEW NAME OF ANNA.")

        # A hostile, over-long name: cleaned before it is stored, and arrives as stored.
        r["c_hostile"] = C.request("mod_settings", action="set", key=NAME_KEY, value=HOSTILE)
        r["c_hostile_entry"] = C.request("mod_settings", action="get", key=NAME_KEY)
        # The rename notice is limited to one per peer in 5 s; the name itself goes at once.
        r["h_hostile"] = cls._until(H, lambda s: (_peer(s, "Client") or {}).get("name") == HOSTILE_CLEAN, 20,
                                    "the host to see the cut name")
        r["h_hostile_net"] = H.net_state()

        # A watcher, when the PC has the memory for a third instance.
        r["free_gb"] = round(free_memory_gb(), 1)
        if r["free_gb"] >= 2.5:
            W = cls._start("names-W")
            W.request("mod_settings", action="set", key=NAME_KEY, value="Walt")
            r["watch"] = mp.watch(W, url, r["host"]["code"])
            mp.wait_until(lambda: W.net_state()["state"] == "Connected", 180, what="the watcher watching")
            r["h_watcher"] = cls._until(H, lambda s: (_peer(s, "Watcher") or {}).get("name") == "Walt"
                                        and "WALT IS WATCHING" in s["status_line"], 30, "the host to list Walt")
            r["h_watch_notice"] = cls._notice(H, "WALT JOINED\nTO WATCH YOUR GAME.")
            r["w_state"] = cls._until(W, lambda s: s["status_line"].startswith("WATCHING ANYA, THE HOST")
                                      and (_peer(s, "Host") or {}).get("has_info"), 30, "the watcher naming Anya")
            r["w_join_notice"] = cls._notice(W, "ANYA\nHOSTS THIS GAME. YOU WATCH.")
            # The host's rename reaches the watcher too.
            H.request("mod_settings", action="set", key=NAME_KEY, value="Annie")
            r["w_renamed"] = cls._until(W, lambda s: (_peer(s, "Host") or {}).get("name") == "Annie", 20, "the watcher to see the new name")
            W.leave()
            r["h_watch_left"] = cls._notice(H, "WALT LEFT\nSTOPPED WATCHING YOUR GAME.", 60)

        # The client leaves: the host's notice names it.
        C.leave()
        # The first line keeps to 20 letters: the 16-letter name is cut to 12 and "...".
        r["h_left"] = cls._notice(H, HOSTILE_CLEAN.upper()[:12] + "... LEFT\n" + HOSTILE_CLEAN.upper() + " LEFT YOUR GAME.", 60)
        r["errors"] = {name: mp.exceptions(list(game.events)) for name, game in cls.games.items()}

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_the_name_is_typed_on_the_mod_page_and_stored_clean(self):
        self.assertTrue(self.result("h_typed").get("ok", True), self.result("h_typed"))
        self.assertEqual(self.result("h_entry")["text"], "Anna")
        self.assertEqual(self.result("c_local"), "Ben")

    def test_each_side_lists_the_other_with_its_role_and_patch(self):
        host_view = _peer(self.result("h_connected"), "Client")
        self.assertEqual(host_view["name"], "Ben")
        self.assertTrue(host_view["has_info"])
        self.assertTrue(host_view["patch"], host_view)
        self.assertEqual(host_view["platform"], "PC")
        client_view = _peer(self.result("c_connected"), "Host")
        self.assertEqual(client_view["name"], "Anna")
        self.assertTrue(client_view["has_info"])
        self.assertEqual(self.result("h_net")["remote_name"], "Ben")
        self.assertEqual(self.result("c_net")["remote_name"], "Anna")

    def test_the_join_notices_name_the_peer(self):
        self.result("h_join_notice")
        self.result("c_join_notice")

    def test_a_name_changed_mid_session_reaches_the_peer(self):
        self.assertIn("BEA IS PLAYING", self.result("h_renamed")["status_line"])
        self.result("h_rename_notice")
        self.assertIn("PLAYING WITH ANYA, THE HOST", self.result("c_renamed")["status_line"])
        self.result("c_rename_notice")

    def test_a_hostile_name_is_cut_down(self):
        self.assertEqual(self.result("c_hostile_entry")["text"], HOSTILE_CLEAN)
        self.assertEqual(_peer(self.result("h_hostile"), "Client")["name"], HOSTILE_CLEAN)
        self.assertEqual(self.result("h_hostile_net")["remote_name"], HOSTILE_CLEAN)

    def test_the_pause_screen_box_carries_the_names_when_shown(self):
        for key, local, remote in (("h_box", "Anna", "Ben"), ("c_box", "Ben", "Anna")):
            box = self.result(key)["user_box"]
            self.assertTrue(box["exists"], key)
            if box["active"]:
                self.assertEqual(box["local"], local, f"{key}: {box}")
                self.assertEqual(box["remote"], remote, f"{key}: {box}")

    def test_the_watcher_is_named_both_ways(self):
        if self.result("free_gb") < 2.5:
            self.skipTest(f"only {self.r['free_gb']} GB free: no third instance")
        self.result("h_watcher")
        self.result("h_watch_notice")
        self.result("w_state")
        self.result("w_join_notice")
        self.result("w_renamed")
        self.result("h_watch_left")

    def test_the_leave_notice_names_the_player(self):
        self.result("h_left")

    def test_no_address_and_no_exception(self):
        for key in ("h_connected", "c_connected", "h_renamed", "c_renamed"):
            for notice in self.result(key)["notices"]:
                self.assertIsNone(ADDRESS.search(notice), notice)
        for name, errors in self.result("errors").items():
            self.assertEqual(errors, [], f"{name}: {errors[:3]}")


if __name__ == "__main__":
    unittest.main()
