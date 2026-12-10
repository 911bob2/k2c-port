# SPDX-License-Identifier: AGPL-3.0-or-later
"""Misbehaving peers against a hosting game on the desktop rig (docs/port/multiplayer.md, "Hardening").

A local relay, a headless host H (its wait for a player's hello shortened to 10 s through
``K2C_NET_PENDING_TIMEOUT``) and a normal client C. The misbehaving peer is the network test
program (tests/unit/net, mode ``hostile``), which speaks the relay protocol and the mod's frames
directly:

- a watcher that asks to play is not answered (it keeps its place, the player's stays free);
- a watcher sending broken framing is sent home after three errors;
- a player-to-be flooding data before its hello loses the place once more than 1 MiB is held;
- a player name with tags, a line break, a direction override and 3000 more bytes arrives cut
  and cleaned;
- a player-to-be that never says hello loses the place after the timeout; until then a real
  client gets ``room_full``;
- a refused player-to-be and a refused watcher that both stay connected are removed from the room
  by the relay (op ``kick``), so their places are free: the real client then joins and plays.

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1).
"""
from __future__ import annotations

import subprocess
import threading
import time
import unittest

from tests.integration import mp_support as mp
from tests.integration.test_multiplayer import _Instances
from tests.unit.test_net_framing import ROOT, build_net_tests

PENDING_TIMEOUT = 10


class _Hostile:
    """One run of the hostile peer; collects its output lines."""

    def __init__(self, dll, relay, code, net, scenario):
        self.lines = []
        self.proc = subprocess.Popen(["dotnet", str(dll), "hostile", relay, code, net, scenario], cwd=ROOT,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     encoding="utf-8", errors="replace")
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        with self.proc.stdout:
            for line in self.proc.stdout:
                self.lines.append(line.rstrip())

    def wait_line(self, prefix, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in list(self.lines):
                if line.startswith(prefix):
                    return line
            if self.proc.poll() is not None and not self._reader.is_alive():
                break
            time.sleep(0.2)
        raise AssertionError(f"no '{prefix}' line; output: {self.lines[-20:]}")

    def result(self, timeout=240):
        try:
            self.proc.wait(timeout)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
        self._reader.join(10)
        return self.wait_line("RESULT", 1)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class HostilePeers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.dll = build_net_tests()
        cls.relay = LocalRelay.start(name="hostile")
        cls.pool = _Instances()
        cls.results = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.results["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _start(cls, name, player, env=None):
        instance = mp.launch(name, player, env)
        cls.pool.instances[name] = instance
        cls.pool.games[name] = instance.client(timeout=150)
        return cls.pool.games[name]

    @classmethod
    def _scenario(cls):
        r = cls.results
        url = cls.relay.url
        H = cls._start("mp-hH", "Hosty", {"K2C_NET_PENDING_TIMEOUT": str(PENDING_TIMEOUT)})
        C = cls._start("mp-hC", "Clienty")
        for game in (H, C):
            game.new_game()
        C.save()
        code = H.host(url)["code"]
        net = H.net_state()["net"]

        def run(scenario):
            return _Hostile(cls.dll, url, code, net, scenario)

        def settled():
            s = H.net_state()
            return s if s["state"] == "Hosting" and s["watchers"] == 0 and s["peers"] == 0 else None

        r["watcher_asks_play"] = run("watcher-asks-play").result()
        mp.wait_until(settled, 30, what="host alone")
        r["framing_watcher"] = run("framing-watcher").result()
        mp.wait_until(settled, 30, what="host alone")
        r["flood_player"] = run("flood-player").result()
        mp.wait_until(settled, 30, what="host alone")

        nasty = run("nasty-name")
        nasty.wait_line("STEP hello", 60)
        r["nasty_remote_name"] = mp.wait_until(lambda: H.net_state()["remote_name"] or None, 6, what="the name arrives")
        r["nasty"] = nasty.result()
        mp.wait_until(settled, 60, what="host alone")

        silent = run("silent-player")
        silent.wait_line("STEP player", 60)
        r["join_while_place_held"] = C.join(url, code, check=False)
        r["silent"] = silent.result()
        mp.wait_until(settled, 30, what="host alone")

        # Two refused peers that do not go would fill the room (three places) but for the kick.
        flood = run("flood-player-stays")
        flood.wait_line("STEP refused", 60)
        framing = run("framing-watcher-stays")
        framing.wait_line("STEP refused", 60)
        r["join_after"] = C.join(url, code, check=False)
        r["flood_stays"] = flood.result()
        r["framing_stays"] = framing.result()
        r["c_connected"] = mp.wait_until(lambda: (lambda s: s if s["state"] == "Connected" else None)(C.net_state()), 240,
                                         what="client connected")
        r["h_connected"] = mp.wait_until(lambda: (lambda s: s if s["state"] == "Connected" else None)(H.net_state()), 60,
                                         what="host connected")
        r["games"] = {name: game.state() for name, game in (("H", H), ("C", C))}

    def result(self, key):
        if key not in self.results:
            self.fail(f"scenario did not reach '{key}': {self.results.get('scenario_error')}")
        return self.results[key]

    def test_a_watcher_asking_to_play_is_not_answered(self):
        self.assertTrue(self.result("watcher_asks_play").startswith("RESULT ok"), self.result("watcher_asks_play"))

    def test_broken_framing_sends_a_watcher_home(self):
        self.assertTrue(self.result("framing_watcher").startswith("RESULT ok"), self.result("framing_watcher"))

    def test_flooding_before_hello_loses_the_place(self):
        self.assertTrue(self.result("flood_player").startswith("RESULT ok"), self.result("flood_player"))

    def test_names_are_cut_and_cleaned(self):
        name = self.result("nasty_remote_name")
        # Markup tags go whole and a name keeps 16 visible characters (docs/port/player-names.md).
        self.assertEqual(name, "BadName" + "x" * 9, name)
        for bad in "<>\n‮":
            self.assertNotIn(bad, name)
        self.assertLessEqual(len(name.encode("utf-8")), 64)
        self.assertTrue(self.result("nasty").startswith("RESULT ok"))

    def test_a_silent_player_loses_the_place_after_the_timeout(self):
        held = self.result("join_while_place_held")
        self.assertEqual((held.get("ok"), held.get("error")), (False, "room_full"), held)
        silent = self.result("silent")
        self.assertTrue(silent.startswith("RESULT ok refused after"), silent)
        seconds = float(silent.split("after ")[1].split(" s")[0])
        self.assertGreaterEqual(seconds, PENDING_TIMEOUT - 1)
        self.assertLess(seconds, PENDING_TIMEOUT + 30)

    def test_refused_peers_that_stay_are_removed_by_the_relay(self):
        for key in ("flood_stays", "framing_stays"):
            self.assertTrue(self.result(key).startswith("RESULT ok") and "removed by the relay" in self.result(key),
                            self.result(key))

    def test_a_real_client_plays_afterwards(self):
        self.assertEqual(self.result("join_after").get("state"), "Connected", self.result("join_after"))
        self.assertEqual(self.result("h_connected")["remote_name"], "Clienty")

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.results, self.results.get("scenario_error"))
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


if __name__ == "__main__":
    unittest.main()
