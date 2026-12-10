# SPDX-License-Identifier: AGPL-3.0-or-later
"""The protocol check at join (docs/port/multiplayer.md, "Versions"), with two game instances on
the desktop rig that say different protocol numbers, through a local relay.

A test instance may say another protocol number than its build (``K2C_NET_VERSION``, automation
only); that changes the ``m`` part of its compatibility tag and nothing else. The host H says 2:

1. a joiner C that says 1 types the host's code into the panel: the relay refuses the join; C's
   message box says that C has to update and names the host's patch; the host is told in passing
   that a player with an older patch could not join; C keeps playing its own campaign;
2. C started again saying 3: the message now says the host has to update; the host's line says
   its own patch is older;
3. no room was joined and the host's room is still open.

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1).
"""
from __future__ import annotations

import time
import unittest

from tests.integration import mp_support as mp


def _ui(game, action: str, timeout: float = 60, **params) -> dict:
    return game.request("net_ui", action=action, check=False, timeout=timeout, **params)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class VersionRefusal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import version
        from k2c.relaydev import LocalRelay
        cls.patch = version.PATCH_VERSION
        cls.relay = LocalRelay.start(name="versions")
        cls.instances, cls.games, cls.r, cls.events = {}, {}, {}, {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            for name in list(cls.games):
                cls._stop(name)
            cls.relay.stop()

    @classmethod
    def _start(cls, name: str, player: str, net_version: int, fresh: bool = True):
        from k2c import rig as rig_module
        instance = rig_module.launch(mp.rig(), name, automation=True, fresh=fresh,
                                     extra_env={"K2C_PLAYER_NAME": player, "K2C_NET_VERSION": str(net_version)})
        cls.instances[name] = instance
        cls.games[name] = instance.client(timeout=150)
        return cls.games[name]

    @classmethod
    def _stop(cls, name: str):
        game, instance = cls.games.pop(name), cls.instances.pop(name)
        cls.events[f"{name}#{len(cls.events)}"] = list(game.events)
        try:
            game.quit()
        except Exception:
            pass
        instance.wait(30)
        game.close()
        instance.kill()

    @classmethod
    def _try_join(cls, C, code: str) -> dict:
        _ui(C, "open")
        _ui(C, "connect", text=cls.relay.url)
        if _ui(C, "state").get("dialog_open"):
            _ui(C, "dismiss")
        before = _ui(C, "state")["message_count"]
        _ui(C, "connect", text=code)
        state = mp.wait_until(lambda: (lambda s: s if s["message_count"] > before and s["session_state"] in ("Failed", "Idle")
                                       else None)(_ui(C, "state")), 60, what="the refusal message")
        _ui(C, "dismiss")
        _ui(C, "close")
        return state

    @classmethod
    def _scenario(cls):
        r = cls.r
        H = cls._start("mp-ver-H", "Hosty", 2)
        C = cls._start("mp-ver-C", "Carla", 1)
        for game in (H, C):
            game.new_game()
        r["host"] = H.host(cls.relay.url)
        code = r["host"]["code"]
        r["h_net"] = _ui(H, "state")["net"]
        r["c_net"] = _ui(C, "state")["net"]
        notices = _ui(H, "state").get("notice_count", 0)

        # 1. The joiner is behind.
        r["older_joiner"] = cls._try_join(C, code)
        r["host_told_1"] = mp.wait_until(lambda: (lambda s: s if s.get("notice_count", 0) > notices else None)(_ui(H, "state")),
                                         30, what="the host's notice")
        r["c_game"] = C.state()
        r["h_after_1"] = H.net_state()

        # 2. The joiner is ahead (the host's notices come at most once in ten seconds).
        cls._stop("mp-ver-C")
        C = cls._start("mp-ver-C", "Carla", 3)
        C.new_game()
        r["c_net_3"] = _ui(C, "state")["net"]
        time.sleep(11.0)
        notices = _ui(H, "state").get("notice_count", 0)
        r["newer_joiner"] = cls._try_join(C, code)
        r["host_told_2"] = mp.wait_until(lambda: (lambda s: s if s.get("notice_count", 0) > notices else None)(_ui(H, "state")),
                                         30, what="the host's second notice")
        r["h_after_2"] = H.net_state()
        r["health"] = cls.relay.health()
        r["games"] = {"H": H.state(), "C": C.state()}

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_the_override_changes_only_the_protocol_part_of_the_tag(self):
        h, c, c3 = self.result("h_net"), self.result("c_net"), self.result("c_net_3")
        self.assertTrue(h.endswith("/m2") and c.endswith("/m1") and c3.endswith("/m3"), (h, c, c3))
        self.assertEqual(h.rsplit("/", 1)[0], c.rsplit("/", 1)[0], "same game version and game protocol")

    def test_an_older_joiner_is_told_to_update(self):
        state = self.result("older_joiner")
        self.assertEqual(state["message"],
                         f"Your version of the port is older than the one of the host (patch {self.patch}). "
                         "Update with the K2C Port patcher.", state)
        self.assertNotEqual(state["session_state"], "Connected")

    def test_a_newer_joiner_is_told_the_host_has_to_update(self):
        state = self.result("newer_joiner")
        self.assertEqual(state["message"],
                         f"The host has an older version of the port (patch {self.patch}). "
                         "The host has to update with the K2C Port patcher.", state)

    def test_the_host_hears_who_could_not_join(self):
        self.assertEqual(self.result("host_told_1")["notice"], "JOIN REFUSED\nTHEIR PATCH IS OLDER THAN YOURS")
        self.assertEqual(self.result("host_told_2")["notice"], "JOIN REFUSED\nYOUR PATCH IS OLDER THAN THEIRS")

    def test_the_host_keeps_its_room_and_the_joiner_its_game(self):
        for key in ("h_after_1", "h_after_2"):
            self.assertEqual(self.result(key)["state"], "Hosting", key)
        self.assertEqual(self.result("health").get("rooms"), 1)
        self.assertTrue(self.result("c_game")["game_running"] or self.result("c_game")["program_state"] == "RunningGame")

    def test_no_exceptions(self):
        for name, events in self.events.items():
            self.assertEqual(mp.exceptions(events), [], name)


if __name__ == "__main__":
    unittest.main()
