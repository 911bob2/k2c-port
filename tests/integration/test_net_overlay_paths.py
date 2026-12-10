# SPDX-License-Identifier: AGPL-3.0-or-later
"""The network overlay on the desktop rig (docs/port/network-overlay.md), read through ``mod_netinfo``.

A host H (overlay Compact) and a client C (overlay Detailed) on loopback direct paths
(``K2C_DIRECT_LOOPBACK=1``, no STUN), with a local relay:

* C starts with "Connect directly" off: H's compact line says RELAY with the relay mark;
* C switches it on: the line turns to P2P with the direct mark once the path is up;
* H closes the direct path (``net_path close``): the line follows back to RELAY;
* C's detailed view lists the host with its name, its patch version and its platform, the
  connection in words and the relay by host name; H's lists the client the same way;
* no text the overlay shows or reports holds an address or a port;
* the overlay sits inside the screen, in its top right part.

Runs with K2C_RUN_MULTIPLAYER=1 (``python -m unittest tests.integration.test_net_overlay_paths``).
"""
from __future__ import annotations

import json
import re
import time
import unittest
from pathlib import Path

from tests.integration import mp_support as mp

REPORTS = Path(__file__).resolve().parents[2] / "work" / "multiplayer"

LOOPBACK = {"K2C_DIRECT_LOOPBACK": "1", "K2C_STUN": "none"}
#: An IPv4 address, a run of IPv6 groups or a ":port" (a version such as 0.1.0 has three parts, not four).
ADDRESS = re.compile(r"\d{1,3}(?:\s*\.\s*\d{1,3}){3}|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}|[0-9A-Za-z.\]]:\d{1,5}")


def netinfo(game) -> dict:
    return game.request("mod_netinfo", check=False)


def links_peer(game) -> int | None:
    peers = (game.request("net_path", what="status").get("links") or {}).get("peers", [])
    return peers[0]["peer"] if peers else None


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class NetOverlayPaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="overlay")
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
            (REPORTS / "net_overlay_paths.json").write_text(json.dumps(cls.r, indent=1, default=str), encoding="utf-8")

    @classmethod
    def _start(cls, name: str, player: str):
        instance = mp.launch(name, player, LOOPBACK)
        cls.instances[name] = instance
        cls.games[name] = instance.client(timeout=150)
        return cls.games[name]

    @staticmethod
    def _compact(game, predicate, timeout: float, what: str) -> dict:
        seen = {}

        def check():
            state = netinfo(game)
            seen["last"] = {k: state.get(k) for k in ("shown", "hidden_why", "compact", "compact_direct", "compact_now")}
            return state if state.get("shown") and predicate(state) else None
        try:
            return mp.wait_until(check, timeout, what=what)
        except AssertionError as error:
            raise AssertionError(f"{error}; last: {seen.get('last')}") from None

    @classmethod
    def _scenario(cls):
        r = cls.r
        url = cls.relay.url
        H = cls._start("overlay-H", "Hosty")
        C = cls._start("overlay-C", "Cleo")
        for game in (H, C):
            game.new_game()
        C.save()
        r["c_direct_off"] = C.request("mod_settings", action="set", key="net.direct", value="off")
        r["h_level"] = H.request("mod_settings", action="set", key="net.overlay", value="Compact")
        r["c_level"] = C.request("mod_settings", action="set", key="net.overlay", value="Detailed")
        r["h_before"] = netinfo(H)  # no session: nothing shown

        r["host"] = H.host(url)
        r["join"] = C.join(url, r["host"]["code"])
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        mp.wait_until(lambda: C.net_state()["state"] == "Connected", 60, what="client Connected")

        # The relay first: the client does not go direct.
        r["relay"] = cls._compact(H, lambda s: s["compact"].startswith("RELAY ") and not s["compact_direct"], 30, "RELAY on the host")
        time.sleep(4)
        r["relay_still"] = netinfo(H)
        r["c_relay"] = cls._compact(C, lambda s: any(l.startswith("HOST HOSTY  RELAY") for l in s["lines"]), 30,
                                    "the client's detailed view naming the host on the relay")

        # The client allows direct connections: P2P once the path is up (the label holds a switch 3 s).
        C.request("mod_settings", action="set", key="net.direct", value="on")
        peer = mp.wait_until(lambda: links_peer(H), 30, what="the host's link to the client")
        r["peer"] = peer
        try:
            r["direct"] = cls._compact(H, lambda s: s["compact"].startswith("P2P ") and s["compact_direct"], 30, "P2P on the host")
        except AssertionError:
            H.request("net_path", what="retry", peer=peer)  # a loaded machine can miss the first attempt
            r["direct"] = cls._compact(H, lambda s: s["compact"].startswith("P2P ") and s["compact_direct"], 60, "P2P on the host (retried)")
        r["c_direct"] = cls._compact(C, lambda s: any(l.startswith("HOST HOSTY  P2P") for l in s["lines"]), 30,
                                     "the client's detailed view on the direct path")
        r["h_detailed_direct"] = netinfo(H)["detailed_now"]

        # A forced switch back to the relay.
        H.request("net_path", what="close", peer=peer)
        r["back"] = cls._compact(H, lambda s: s["compact"].startswith("RELAY ") and not s["compact_direct"], 30, "RELAY after the close")
        r["c_back"] = cls._compact(C, lambda s: any(l.startswith("HOST HOSTY  RELAY") for l in s["lines"]), 30,
                                   "the client's detailed view back on the relay")
        r["h_state"] = H.request("mod_hud")
        r["c_patch"] = C.net_state()
        r["errors"] = {name: mp.exceptions(list(game.events)) for name, game in cls.games.items()}

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_nothing_shows_without_a_session(self):
        before = self.result("h_before")
        self.assertEqual(before["level"], "compact")
        self.assertFalse(before["shown"])
        self.assertEqual(before["hidden_why"], "no session")

    def test_compact_shows_the_relay_then_the_direct_path_then_the_relay_again(self):
        self.assertRegex(self.result("relay")["compact"], r"^RELAY (\d+|---) MS$")
        self.assertTrue(self.result("relay_still")["compact"].startswith("RELAY "), self.result("relay_still"))
        self.assertRegex(self.result("direct")["compact"], r"^P2P (\d+|---) MS$")
        self.assertRegex(self.result("back")["compact"], r"^RELAY (\d+|---) MS$")

    def test_detailed_lists_the_peer_with_name_and_patch(self):
        for key in ("c_relay", "c_direct", "c_back"):
            lines = self.result(key)["lines"]
            self.assertTrue(any(l.startswith("PLAYER  1 PEER") for l in lines), lines)
            self.assertTrue(any(l.startswith("SERVER IPV4 SERVER") for l in lines), lines)  # a loopback relay: no address
            self.assertTrue(any(re.match(r"^  MOD \S+  NET M\d+  PC$", l) for l in lines), lines)
            self.assertIn("[graph", " ".join(lines))
        self.assertIn("  DIRECT, IPV4, ON THIS DEVICE", self.result("c_direct")["lines"])
        self.assertIn("  THROUGH THE RELAY", self.result("c_back")["lines"])
        host_view = self.result("h_detailed_direct")
        self.assertTrue(any(l.startswith("PLAYER CLEO  P2P") for l in host_view), host_view)

    def test_no_address_anywhere(self):
        for key in ("relay", "relay_still", "c_relay", "direct", "c_direct", "back", "c_back"):
            state = self.result(key)
            for text in [state["compact"], state["compact_now"], *state["lines"], *state["detailed_now"]]:
                self.assertIsNone(ADDRESS.search(text), f"{key}: {text!r}")
            self.assertEqual(state["scrubbed"], 0, key)

    def test_the_overlay_sits_in_the_top_right(self):
        for key in ("direct", "c_direct"):
            state = self.result(key)
            x, y, w, h = state["rect"]
            width, height = state["screen"]
            self.assertGreater(w, 0, key)
            self.assertGreater(h, 0, key)
            self.assertGreaterEqual(x, 0, key)
            self.assertGreaterEqual(y, 0, key)
            self.assertLessEqual(x + w, width, key)
            self.assertLessEqual(y + h, height, key)
            self.assertGreater(x + w, width * 0.9, f"{key}: not at the right edge: {state['rect']} on {state['screen']}")
            self.assertGreater(y + h, height * 0.6, f"{key}: not in the top part: {state['rect']} on {state['screen']}")
        x, y, w, h = self.result("c_direct")["rect"]
        width, height = self.result("c_direct")["screen"]
        self.assertLessEqual(w, width / 3 + 1, "Detailed is wider than a third of the screen")
        self.assertLessEqual(h, height / 2 + 1, "Detailed is higher than half the screen")

    def test_no_exception(self):
        for name, errors in self.result("errors").items():
            self.assertEqual(errors, [], f"{name}: {errors[:3]}")


if __name__ == "__main__":
    unittest.main()
