# SPDX-License-Identifier: AGPL-3.0-or-later
"""A slow host on the desktop rig (docs/port/multiplayer.md, "Slow games").

A local relay, a host H and a client C (headless rig instances). H is held to a few frames per
second through the automation test command ``net_test_fps``, like a phone that renders slowly:

- C joins H's game and plays: the join does not depend on H's frame rate (the game's own client
  gives up 60 s after asking for the world unless the catch-up keeps arriving);
- C joins again and leaves while H is still sending the catch-up; H keeps hosting;
- H then stops hosting and, more than a minute after its last client went, joins a game C hosts:
  nothing from the broken session is left behind (the router's heartbeat clock was, and made the
  next join fail at once).

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1).
"""
from __future__ import annotations

import os
import threading
import time
import unittest

from tests.integration import mp_support as mp
from tests.integration.test_multiplayer import _Instances, _home

#: The host's frame rate. On the rig a fresh campaign's catch-up is short, so the host is held lower
#: than the phone was (about 5 fps with a longer campaign) to make the catch-up outlast the game's
#: own 60 s limit.
SLOW_FPS = float(os.environ.get("K2C_MP_SLOW_FPS", "1"))

#: The game's heartbeat limit (seconds without an answer before its router disconnects).
HEARTBEAT_LIMIT = 60


def _in_state(game, *states):
    s = game.net_state()
    return s if s["state"] in states else None


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class SlowHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="slowhost")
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
    def _scenario(cls):
        r = cls.results
        url = cls.relay.url
        H = cls.pool.start("mp-sH", "Slowy")
        C = cls.pool.start("mp-sC", "Quicky")
        for game in (H, C):
            game.new_game()
        C.save()
        code = H.host(url)["code"]
        r["fps_on"] = H.request("net_test_fps", value=SLOW_FPS)

        # 1. A join into the slow host's game.
        started = time.monotonic()
        r["slow_join"] = C.join(url, code, check=False, wait=600.0, timeout=660.0)
        r["slow_join_seconds"] = round(time.monotonic() - started, 1)
        cls.client_gone = time.monotonic()
        joined = r["slow_join"].get("ok")
        if joined:
            r["slow_host_connected"] = mp.wait_until(lambda: _in_state(H, "Connected"), 60, what="host connected")
            C.leave()
        r["after_slow_join_host"] = mp.wait_until(lambda: _in_state(H, "Hosting"), 120, what="host hosting alone")
        mp.wait_until(lambda: _home(C), 180, what="client back in its own game")
        if joined:
            cls._abort_join(C, H, url, code)
        # Otherwise the failed join above already broke a host session, as on the phone.

        # 3. The former host joins a game the other side hosts.
        H.request("net_test_fps", value=0)
        H.leave()
        r["host_left"] = mp.wait_until(lambda: _in_state(H, "Idle"), 60, what="former host idle")
        if C.state()["program_state"] != "RunningGame":
            C.request("continue_game", timeout=200)  # back on the title screen after the failed join
        code2 = C.host(url)["code"]
        # On the phone everything after the broken session took long; the router's heartbeat clock
        # from that session is older than its 60 s limit by the time the next join starts.
        time.sleep(max(0.0, cls.client_gone + HEARTBEAT_LIMIT + 10 - time.monotonic()))
        r["former_host_join"] = H.join(url, code2, check=False, wait=300.0, timeout=360.0)
        if r["former_host_join"].get("ok"):
            r["new_host_connected"] = mp.wait_until(lambda: _in_state(C, "Connected"), 60, what="new host connected")
        r["games"] = {name: game.state() for name, game in (("H", H), ("C", C))}

    @classmethod
    def _abort_join(cls, C, H, url, code):
        """2. A joiner that leaves while the slow host is sending the catch-up."""
        r = cls.results
        aborted = {}
        joiner = threading.Thread(target=lambda: aborted.update(C.join(url, code, check=False, wait=600.0, timeout=660.0)),
                                  daemon=True)
        joiner.start()
        mp.wait_until(lambda: _in_state(C, "Joining"), 60, what="client joining")
        time.sleep(20)  # well inside the catch-up at this frame rate
        r["abort_state"] = C.net_state()
        C.leave()
        cls.client_gone = time.monotonic()
        joiner.join(120)
        r["aborted_join"] = dict(aborted)
        r["after_abort_host"] = mp.wait_until(lambda: (lambda s: s if s["state"] == "Hosting" and s["peers"] == 0 else None)(
            H.net_state()), 120, what="host hosting alone after the aborted join")
        mp.wait_until(lambda: _home(C), 180, what="client back in its own game")

    def result(self, key):
        if key not in self.results:
            self.fail(f"scenario did not reach '{key}': {self.results.get('scenario_error')}")
        return self.results[key]

    def test_a_join_into_a_slow_host_succeeds(self):
        join = self.result("slow_join")
        self.assertTrue(join.get("ok"), f"{join} after {self.results.get('slow_join_seconds')} s")
        self.assertEqual(join["state"], "Connected")
        self.assertEqual(self.result("slow_host_connected")["remote_name"], "Quicky")

    def test_the_slow_join_took_longer_than_the_games_own_limit(self):
        # Shows the host really was slow: the game's client alone would have given up at 60 s.
        self.assertGreater(self.result("slow_join_seconds"), 60, self.results.get("slow_join"))

    def test_a_joiner_leaving_during_catch_up_leaves_the_host_hosting(self):
        if not self.result("slow_join").get("ok"):
            self.skipTest("the slow join failed; it broke the host session instead")
        self.assertEqual(self.result("abort_state")["state"], "Joining", self.results.get("abort_state"))
        self.assertFalse(self.result("aborted_join").get("ok"), self.results.get("aborted_join"))
        self.assertEqual(self.result("after_abort_host")["state"], "Hosting")

    def test_the_former_host_can_join_another_game(self):
        join = self.result("former_host_join")
        self.assertTrue(join.get("ok"), join)
        self.assertEqual(join["state"], "Connected")
        self.assertEqual(self.result("new_host_connected")["remote_name"], "Slowy")

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.results, self.results.get("scenario_error"))
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


if __name__ == "__main__":
    unittest.main()
