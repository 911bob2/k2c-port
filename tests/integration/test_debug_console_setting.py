# SPDX-License-Identifier: AGPL-3.0-or-later
"""The debug console's switch on the Mod page (docs/port/debug-console.md, docs/port/mod-settings.md).

The switch is the policy's own value, shown as a live toggle: not stored, visible only where it
can be turned (alone or hosting, in a campaign), and the page follows the policy when the policy
changes by itself. Checked on the desktop rig: alone through the page's own row, and online
(host and a client through a local relay) for who sees the entry.

Boots game instances; runs only with K2C_RUN_CHEATS=1:
``K2C_RUN_CHEATS=1 python -m unittest -v tests.integration.test_debug_console_setting``.
"""
from __future__ import annotations

import os
import unittest

from tests.integration import mp_support as mp

RUN = os.environ.get("K2C_RUN_CHEATS") == "1"
SKIP_REASON = "boots several game instances; run with K2C_RUN_CHEATS=1"

KEY = "debug.console"


def entry(game) -> dict:
    return game.request("mod_settings", action="get", key=KEY)


def row(reply: dict) -> dict | None:
    return {item["key"]: item for item in reply["rows"]}.get(KEY)


@unittest.skipUnless(RUN, SKIP_REASON)
class SwitchAlone(unittest.TestCase):
    """One instance: before a campaign, on the page, changed from outside, after a lost crown and
    after sailing (both keep it on), after a restart."""

    @classmethod
    def setUpClass(cls):
        from tests.integration.test_rig import _prerequisites
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.r = {}
        cls.instance = rig.launch(mp.rig(), "debug-console-setting", automation=True, fresh=True)
        cls.game = cls.instance.client(timeout=150)
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = list(cls.game.events)
            try:
                cls.game.quit()
            except Exception:
                pass
            cls.instance.wait(30)
            cls.game.close()
            cls.instance.kill()

    @classmethod
    def _scenario(cls):
        r, g = cls.r, cls.game
        r["before_campaign"] = entry(g)
        g.new_game()
        r["in_campaign"] = entry(g)
        r["policy_start"] = g.request("cheats")
        r["open"] = g.request("mod_ui", action="open", timeout=60)
        r["pressed_on"] = g.request("mod_ui", action="press", key=KEY)
        r["policy_on"] = g.request("cheats")
        # The policy is turned off from outside the page (as it does itself when the campaign changes).
        g.request("cheats", value=0)
        r["polled_off"] = mp.wait_until(lambda: (lambda s: s if not row(s)["toggle_on"] else None)(g.request("mod_ui")),
                                        10, what="the open page shows the switch off")
        r["pressed_on_again"] = g.request("mod_ui", action="press", key=KEY)
        r["pressed_off"] = g.request("mod_ui", action="press", key=KEY)
        r["policy_off"] = g.request("cheats")
        r["set_on"] = g.request("mod_settings", action="set", key=KEY, value="on")
        r["policy_set_on"] = g.request("cheats")
        g.request("mod_ui", action="close")
        r["console_button"] = g.request("cheat_console", action="open", wait=10, timeout=40, check=False)
        g.request("cheat_console", action="close", check=False)
        # The switch belongs to the campaign, not to a reign or a land: after the crown is lost
        # and after sailing it is still on, and the page says so.
        from tests.integration.test_cheats import _through
        for key, what, value in (("lose", "lose", None), ("sail", "sail", 1)):
            r[f"through_{key}"] = _through(g, what, value)
            r[f"entry_after_{key}"] = entry(g)
            r[f"page_after_{key}"] = g.request("mod_ui", action="open", timeout=60)
            g.request("mod_ui", action="close")
        # A stored setting, so that the preference file is known to be the one the mod writes to.
        g.request("mod_settings", action="set", key="hud.coins", value="on")
        g.request("mod_settings", action="set", key="hud.coins", value="off")
        r["prefs"] = "\n".join(path.read_text(encoding="utf-8", errors="replace")
                               for path in cls.instance.root.rglob("prefs.json"))
        r["final"] = g.state()

    def result(self, key: str):
        if key not in self.r:
            self.fail(self.r.get("scenario_error", f"the scenario did not reach '{key}'"))
        return self.r[key]

    def test_the_entry_is_a_live_toggle_hidden_outside_a_campaign(self):
        before = self.result("before_campaign")
        self.assertEqual((before["kind"], before["stored"], before["value"]), ("live_toggle", False, 0))
        self.assertFalse(before["visible"], "the switch belongs to a campaign; none is being played yet")
        self.assertEqual(before["label"], "Debug console")

    def test_in_a_campaign_it_shows_and_is_off(self):
        shown = self.result("in_campaign")
        self.assertTrue(shown["visible"])
        self.assertEqual(shown["value"], 0)
        self.assertFalse(self.result("policy_start")["allowed"])
        opened = row(self.result("open"))
        self.assertIsNotNone(opened, "no row for the switch on the open page")
        self.assertTrue(opened["visible"])
        self.assertFalse(opened["toggle_on"])

    def test_its_row_turns_the_policy(self):
        self.assertTrue(row(self.result("pressed_on"))["toggle_on"])
        self.assertTrue(self.result("policy_on")["allowed"])
        self.assertTrue(row(self.result("pressed_on_again"))["toggle_on"])
        self.assertFalse(row(self.result("pressed_off"))["toggle_on"])
        self.assertFalse(self.result("policy_off")["allowed"])

    def test_the_open_page_follows_a_change_made_elsewhere(self):
        self.assertFalse(row(self.result("polled_off"))["toggle_on"])

    def test_setting_it_by_key_turns_the_policy_and_the_pause_menu_gets_the_console(self):
        self.assertEqual(self.result("set_on")["value"], 1)
        self.assertTrue(self.result("policy_set_on")["allowed"])
        console = self.result("console_button")
        self.assertTrue(console.get("console_open"), console)

    def test_a_lost_crown_and_sailing_leave_it_on(self):
        for key in ("lose", "sail"):
            self.assertTrue(self.result(f"through_{key}")["after"]["allowed"], key)
            shown = self.result(f"entry_after_{key}")
            self.assertEqual((shown["visible"], shown["value"]), (True, 1), key)
            opened = row(self.result(f"page_after_{key}"))
            self.assertIsNotNone(opened, key)
            self.assertTrue(opened["toggle_on"], key)
        self.assertEqual(self.result("through_lose")["after"]["reign"], self.result("policy_set_on")["reign"] + 1)
        self.assertEqual(self.result("through_sail")["after"]["land"], 1)

    def test_nothing_is_stored_for_it(self):
        prefs = self.result("prefs")
        self.assertIn("K2C.Mod.hud.coins", prefs, "the instance's preference file was not found")
        self.assertNotIn("debug.console", prefs)

    def test_no_exceptions(self):
        self.result("final")
        self.assertEqual(mp.exceptions(self.events), [])


@unittest.skipUnless(RUN, SKIP_REASON)
class SwitchOnline(unittest.TestCase):
    """Host and client through a local relay: only the host has the entry."""

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        from tests.integration.test_multiplayer import _Instances
        cls.relay = LocalRelay.start(name="debug-console-setting")
        cls.pool = _Instances()
        cls.r = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _scenario(cls):
        r = cls.r
        host = cls.pool.start("dcs-H", "Hosty")
        client = cls.pool.start("dcs-C", "Cleo")
        for game in (host, client):
            game.new_game()
        client.save()
        code = host.host(cls.relay.url)["code"]
        client.join(cls.relay.url, code)
        mp.wait_until(lambda: host.net_state()["state"] == "Connected", 60, what="host connected")
        mp.wait_until(lambda: client.request("cheats")["follows_host"], 60, what="the client follows the host")
        r["host_entry"] = entry(host)
        r["client_entry"] = entry(client)
        r["client_set"] = client.request("mod_settings", action="set", key=KEY, value="on")
        r["host_after_client_set"] = host.request("cheats")
        r["host_set"] = host.request("mod_settings", action="set", key=KEY, value="on")
        r["client_policy"] = mp.wait_until(lambda: (lambda s: s if s["allowed"] else None)(client.request("cheats")),
                                           30, what="the client hears that the console is on")
        r["client_entry_on"] = entry(client)
        host.request("mod_settings", action="set", key=KEY, value="off")
        r["client_policy_off"] = mp.wait_until(
            lambda: (lambda s: s if not s["allowed"] else None)(client.request("cheats")),
            30, what="the client hears that the console is off")

    def result(self, key: str):
        if key not in self.r:
            self.fail(self.r.get("scenario_error", f"the scenario did not reach '{key}'"))
        return self.r[key]

    def test_the_host_has_the_entry_and_a_joined_player_does_not(self):
        self.assertTrue(self.result("host_entry")["visible"])
        self.assertFalse(self.result("client_entry")["visible"])

    def test_a_joined_player_cannot_turn_it(self):
        self.assertEqual(self.result("client_set")["value"], 0, "the client's attempt must leave the switch off")
        self.assertFalse(self.result("host_after_client_set")["allowed"])

    def test_the_hosts_switch_reaches_the_joined_player(self):
        self.assertEqual(self.result("host_set")["value"], 1)
        self.assertTrue(self.result("client_policy")["allowed"])
        # The joined player's page still has no entry to turn, though the value it would show is the host's.
        shown = self.result("client_entry_on")
        self.assertFalse(shown["visible"])
        self.assertEqual(shown["value"], 1)
        self.assertFalse(self.result("client_policy_off")["allowed"])


if __name__ == "__main__":
    unittest.main()
