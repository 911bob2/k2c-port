# SPDX-License-Identifier: AGPL-3.0-or-later
"""Online co-op through the game's own network panel on the desktop rig (port/mod/K2C.Mod/Net/Ui).

One scripted scenario with a local relay and two headless instances (host H, client C). Every
step goes through the ``net_ui`` automation command, which drives the panel's own controls (the
"allow joining" toggle, the address field and its connect button, the message box's OK button)
and reports what the panel shows:

* no relay known: switching "allow joining" on reports it and leaves the toggle off;
* a relay address typed into the field and confirmed with connect is stored;
* hosting by toggle shows the code in the field, equal to the session's code; the relay has
  the room; switching the toggle off closes it (the relay reports no room);
* a wrong code gives a message and the client keeps playing its own game;
* the code typed in lower case with a dash joins; host and client hash pairs match;
* while hosting the code shows once, in the field, and CONNECT cannot be pressed; a client in
  the game cannot press CONNECT nor type into the field; the host is told when the client leaves;
* the stored relay address survives a restart of the instance;
* the compatibility tag has the ``2.5.0/p9/m1`` shape and comes from the build, not from
  Application.version.

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1).
"""
from __future__ import annotations

import re
import unittest

from tests.integration import mp_support as mp

TAG = re.compile(r"^[0-9A-Za-z._+-]{1,24}/p\d+/m\d+$")


def _ui(game, action: str, timeout: float = 60, **params) -> dict:
    return game.request("net_ui", action=action, check=False, timeout=timeout, **params)


def _dismiss(game):
    state = _ui(game, "state")
    if state.get("dialog_open"):
        _ui(game, "dismiss")


def _rooms(relay) -> int:
    return int(relay.health().get("rooms", -1))


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class MultiplayerPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        from k2c.steam import find_copy
        cls.game_version = find_copy().macos_version()
        cls.relay = LocalRelay.start(name="panel")
        cls.instances = {}
        cls.games = {}
        cls.results = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.results["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.games.items()}
            cls._close_all()
            cls.relay.stop()

    @classmethod
    def _start(cls, name: str, player: str, fresh: bool = True):
        from k2c import rig as rig_module
        instance = rig_module.launch(mp.rig(), name, automation=True, fresh=fresh,
                                     extra_env={"K2C_PLAYER_NAME": player})
        cls.instances[name] = instance
        cls.games[name] = instance.client(timeout=150)
        return cls.games[name]

    @classmethod
    def _stop(cls, name: str):
        game, instance = cls.games.pop(name), cls.instances.pop(name)
        try:
            game.quit()
        except Exception:
            pass
        instance.wait(30)
        game.close()
        instance.kill()

    @classmethod
    def _close_all(cls):
        for name in list(cls.games):
            cls._stop(name)

    @classmethod
    def _scenario(cls):
        r = cls.results
        url = cls.relay.url
        H = cls._start("mp-ui-H", "Hosty")
        C = cls._start("mp-ui-C", "Carla")
        for game in (H, C):
            game.new_game()
        C.save()  # a client whose join fails stays in (or returns to) its own campaign

        # The host: the panel's online part, the tag, no relay known.
        r["h_open"] = _ui(H, "open")
        r["h_initial"] = _ui(H, "state")
        r["no_relay_toggle"] = _ui(H, "toggle_host", value=1)
        r["no_relay"] = mp.wait_until(lambda: (lambda s: s if s["message_count"] and not s["toggle_on"] else None)(
            _ui(H, "state")), 30, what="the no-relay message")
        _dismiss(H)

        # The relay address, typed and confirmed with connect.
        r["relay_typed"] = _ui(H, "connect", text=f"  {url}  ")
        r["relay_saved"] = _ui(H, "state")
        r["relay_dismissed"] = _ui(H, "dismiss")  # right away: the press waits for the box's fade-in

        # Hosting by toggle: the code shows in the field.
        r["host_toggle"] = _ui(H, "toggle_host", value=1)
        r["hosting"] = mp.wait_until(lambda: (lambda s: s if s["session_state"] == "Hosting" and s["field_text"] else None)(
            _ui(H, "state")), 60, what="hosting with the code in the field")
        r["hosting_net"] = H.net_state()
        r["rooms_hosting"] = _rooms(cls.relay)

        # Switching it off closes the room.
        r["host_off"] = _ui(H, "toggle_host", value=0)
        r["after_off"] = mp.wait_until(lambda: (lambda s: s if s["session_state"] in ("Idle", "Failed") else None)(
            _ui(H, "state")), 30, what="hosting switched off")
        try:
            mp.wait_until(lambda: _rooms(cls.relay) == 0, 15, what="the relay to drop the room")
        except AssertionError:
            pass
        r["rooms_after_off"] = _rooms(cls.relay)
        r["old_code"] = r["hosting"]["code"]

        # Hosting again for the client.
        _ui(H, "toggle_host", value=1)
        r["hosting2"] = mp.wait_until(lambda: (lambda s: s if s["session_state"] == "Hosting" and s["field_text"] else None)(
            _ui(H, "state")), 60, what="hosting again")
        code = r["hosting2"]["code"]

        # The client: relay address, then the old (closed) code, then the code in lower case.
        r["c_open"] = _ui(C, "open")
        _ui(C, "connect", text=url)
        _dismiss(C)
        r["wrong_code"] = _ui(C, "connect", text=r["old_code"].lower())
        r["wrong"] = mp.wait_until(lambda: (lambda s: s if s["message_count"] and s["session_state"] in ("Failed", "Idle") else None)(
            _ui(C, "state")), 60, what="the wrong-code message")
        _dismiss(C)
        r["wrong_close"] = _ui(C, "close")
        r["wrong_game"] = C.state()
        r["wrong_ping"] = C.ping()

        typed = (code[:3] + "-" + code[3:]).lower()
        r["typed_code"] = typed
        r["c_open2"] = _ui(C, "open")
        r["join_pressed"] = _ui(C, "connect", text=typed)
        # The game's join flow ends with the appearance choice, which the player confirms.
        r["skin"] = _ui(C, "confirm_skin", wait=240, timeout=300)
        r["c_connected"] = mp.wait_until(lambda: (lambda s: s if s["state"] == "Connected" else None)(C.net_state()),
                                         30, what="the client connected")
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        r["h_connected"] = H.net_state()
        mp.wait_until(lambda: C.state()["game_state"] == "NetworkClientPlaying", 120, what="client playing")
        r["c_game"] = C.state()
        H.hash_stream(0.5)
        mp.wait_until(lambda: len(mp.pair_samples(H.events, C.events)) >= 4, 60, what="4 hash pairs")
        r["pairs"] = [(h["seq"], h["hash"], c["hash"]) for h, c in mp.pair_samples(H.events, C.events)]
        H.hash_stream(0)
        r["h_panel_connected"] = _ui(H, "state")
        _ui(C, "open")
        r["c_panel_connected"] = _ui(C, "state")
        _ui(C, "close")

        # The stored relay address survives a restart (the client's data folder is kept).
        cls.events_before_restart = {name: list(game.events) for name, game in cls.games.items()}
        notices = r["h_panel_connected"].get("notice_count", 0)
        cls._stop("mp-ui-C")
        # The host is told that the other player left.
        r["h_client_left"] = mp.wait_until(lambda: (lambda s: s if s.get("notice_count", 0) > notices else None)(
            _ui(H, "state")), 60, what="the host's notice that the client left")
        C = cls._start("mp-ui-C", "Carla", fresh=False)
        r["c_restarted"] = _ui(C, "state")
        r["games"] = {"H": H.state(), "C": C.state()}

    def result(self, key):
        if key not in self.results:
            self.fail(f"scenario did not reach '{key}': {self.results.get('scenario_error')}")
        return self.results[key]

    def test_panel_shows_the_online_part(self):
        state = self.result("h_open")
        self.assertTrue(state["ok"], state.get("error"))
        self.assertTrue(state["panel_open"])
        self.assertTrue(state["online_section"])
        self.assertTrue(state["join_allowed_visible"])
        self.assertTrue(state["direct_visible"])
        self.assertTrue(state["field_hint"])

    def test_tag_comes_from_the_build(self):
        state = self.result("h_initial")
        self.assertRegex(state["net"], TAG)
        self.assertTrue(state["game_version_baked"], "K2C.GameVersion metadata missing from the rig's mod")
        self.assertEqual(state["game_version"], self.game_version)
        self.assertTrue(state["net"].startswith(self.game_version + "/p"), state["net"])

    def test_no_relay_known_hosting_reports_it(self):
        initial = self.result("h_initial")
        self.assertEqual(initial["relay_source"], "none")
        self.assertEqual(initial["relay"], "")
        state = self.result("no_relay")
        self.assertIn("No server is set", state["message"])
        self.assertFalse(state["toggle_on"])
        self.assertEqual(state["session_state"], "Idle")

    def test_typed_relay_address_is_stored(self):
        state = self.result("relay_saved")
        self.assertEqual(state["relay_source"], "player")
        self.assertEqual(state["relay"], self.relay.url)
        self.assertIn("Server saved", state["message"])
        self.assertTrue(state["dialog_open"], "the message box is the game's own dialog")
        self.assertEqual(state["field_text"], "")
        dismissed = self.result("relay_dismissed")
        self.assertTrue(dismissed["ok"], dismissed.get("error"))
        self.assertFalse(dismissed["dialog_open"])
        self.assertTrue(dismissed["panel_open"], "the panel stays open after the message")

    def test_hosting_by_toggle_shows_the_code(self):
        state = self.result("hosting")
        net = self.result("hosting_net")
        self.assertTrue(state["toggle_on"])
        self.assertEqual(net["state"], "Hosting")
        self.assertEqual(state["code"], net["code"])
        self.assertEqual(state["field_text"].replace("-", ""), net["code"])
        # the code shows once, in the field; the status line points at it
        self.assertNotIn(state["field_text"], state["status"])
        self.assertIn("CODE ABOVE", state["status"])
        self.assertTrue(state["field_read_only"])
        self.assertFalse(state["connect_interactable"], "CONNECT can be pressed while hosting")
        self.assertEqual(self.result("rooms_hosting"), 1)

    def test_toggle_off_closes_the_room(self):
        state = self.result("after_off")
        self.assertFalse(state["toggle_on"])
        self.assertEqual(self.result("rooms_after_off"), 0)
        self.assertEqual(state["field_text"], "")
        self.assertEqual(state["message_count"], self.result("relay_saved")["message_count"],
                         "switching hosting off must not show an error")

    def test_wrong_code_gives_a_message_and_the_client_keeps_playing(self):
        state = self.result("wrong")
        self.assertIn("no game with that code", state["message"])
        self.assertEqual(self.result("wrong_game")["game_state"], "Playing")
        self.assertTrue(self.result("wrong_ping")["ok"])

    def test_code_typed_in_lower_case_with_a_dash_joins(self):
        self.assertRegex(self.result("typed_code"), r"^[a-z0-9]{3}-[a-z0-9]{3}$")
        self.assertEqual(self.result("join_pressed")["session_state"], "Connecting")
        self.assertTrue(self.result("skin")["ok"], self.result("skin").get("error"))
        self.assertEqual(self.result("c_connected")["state"], "Connected")
        self.assertEqual(self.result("c_game")["game_state"], "NetworkClientPlaying")
        self.assertEqual(self.result("h_connected")["remote_name"], "Carla")
        self.assertIn("CARLA IS PLAYING", self.result("h_panel_connected")["status"])
        client = self.result("c_panel_connected")
        self.assertIn("PLAYING WITH HOSTY", client["status"])
        self.assertFalse(client["connect_interactable"], "CONNECT can be pressed while playing in a game")
        self.assertFalse(client["field_interactable"], "the field can be typed in while playing in a game")

    def test_the_host_is_told_when_the_other_player_leaves(self):
        state = self.result("h_client_left")
        self.assertIn("CARLA LEFT YOUR GAME", state["notice"])
        self.assertEqual(state["session_state"], "Hosting")

    def test_hash_pairs_match(self):
        pairs = self.result("pairs")
        self.assertGreaterEqual(len(pairs), 4)
        for seq, host, client in pairs:
            self.assertEqual(host, client, f"sample {seq}")

    def test_relay_address_survives_a_restart(self):
        state = self.result("c_restarted")
        self.assertEqual(state["relay_source"], "player")
        self.assertEqual(state["relay"], self.relay.url)

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.results, self.results.get("scenario_error"))
        for name, events in {**getattr(self, "events_before_restart", {}), **self.events}.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


if __name__ == "__main__":
    unittest.main()
