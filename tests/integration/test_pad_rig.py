# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser gamepad path on the desktop rig (docs/port/android-input.md, "Gamepad in a browser").

In a browser the mod gives Rewired a custom platform whose input source is the page's Gamepad
API (``port/mod/K2C.Mod/Browser/WebGamepad*.cs``, ``port/web-shell/lib/k2c_pad.jslib``). The rig runs the same
patched game and the same Rewired on Unity's Windows player; with ``K2C_PAD_TEST=1`` the mod
installs the same custom platform there, and the pads are stand-ins set by the automation
command ``pad`` (``connect``, ``set``, ``release``, ``disconnect``; values in the browser's
standard layout) instead of the page's. ``pad_report`` says what Rewired sees: the joysticks with
their names, templates and owners, player one's maps, the game's actions, the prompts (the game's
control scheme) and the pause menu's selection.

One instance goes through a new campaign: the left stick and the d-pad ride both ways, a stick
inside the dead zone does nothing, a trigger gallops, A pays, Start opens the pause menu, the
d-pad and the stick move the selection, A opens a panel, B goes back and closes the menu; the
pad is unplugged and a PlayStation pad plugged in (PlayStation prompts, rides again); a pad
without the standard layout is left out; the game's own touch device (the ``input`` command)
still works.

Boots one game instance; runs only with K2C_RUN_PAD=1:
``K2C_RUN_PAD=1 K2C_DEVICE=none python -m unittest -v tests.integration.test_pad_rig``.
"""
from __future__ import annotations

import os
import time
import unittest

from tests.integration import mp_support as mp
from tests.integration import web_support as web

RUN = os.environ.get("K2C_RUN_PAD") == "1"
SKIP_REASON = "boots a game instance; run with K2C_RUN_PAD=1"

XBOX_ID = "Xbox 360 Controller (XInput STANDARD GAMEPAD)"
SONY_ID = "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)"
# Standard layout (https://w3c.github.io/gamepad/#remapping).
A, B, RT, START, UP, DOWN, LEFT, RIGHT = 0, 1, 7, 9, 12, 13, 14, 15
MOVED = 1.0                                   # world units a held direction must move the monarch


def x_of(game) -> float:
    return float(game.request("player")["x"])


class Pad:
    """The stand-in pad of slot 0 through the automation command ``pad``."""

    def __init__(self, game):
        self.game = game

    def command(self, action: str, **fields) -> dict:
        return self.game.request("pad", action=action, **fields)

    def hold(self, seconds: float, *, axes=(), pressed=(), values=None, sample=None) -> tuple[dict, list]:
        """Holds the state for ``seconds`` (sampling every 0.2 s), then releases; returns the
        report while held and the samples."""
        fields = {"axes": list(axes), "pressed": list(pressed)}
        if values is not None:
            fields["values"] = list(values)
        held = self.command("set", **fields)
        samples = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if sample is not None:
                samples.append(sample())
            time.sleep(0.2)
        self.command("release")
        return held, samples

    def press(self, *, axes=(), pressed=(), settle: float = 0.6) -> dict:
        """A short press (held for a few frames), then the report once the game has reacted."""
        held, _ = self.hold(0.12, axes=axes, pressed=pressed)
        time.sleep(settle)
        after = self.game.request("pad_report")
        after["held"] = {key: held.get(key) for key in ("actions", "selected", "menu_shown", "menu_depth")}
        return after

    def ride(self, seconds: float = 2.5, **state) -> float:
        before = x_of(self.game)
        self.hold(seconds, **state)
        time.sleep(0.6)
        return round(x_of(self.game) - before, 2)


def menu(report: dict) -> dict:
    return {key: report.get(key) for key in ("menu_shown", "menu_depth", "selected")}


def actions(report: dict) -> dict:
    return {int(key): value for key, value in report.get("actions", {}).items()}


@unittest.skipUnless(RUN, SKIP_REASON)
class PadOnTheRig(unittest.TestCase):
    instance = None

    @classmethod
    def setUpClass(cls):
        from tests.integration.test_rig import _prerequisites
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.r = {}
        cls.instance = rig.launch(mp.rig(), "pad-rig", automation=True, fresh=True,
                                  extra_env={"K2C_PAD_TEST": "1", "K2C_PLAYER_NAME": "Pat"})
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
            cls.log = (cls.instance.root / "player.log").read_text(encoding="utf-8", errors="replace")

    @classmethod
    def _scenario(cls):
        r, g = cls.r, cls.game
        pad = Pad(g)
        r["before"] = g.request("pad_report")
        r["new_game"] = g.new_game()
        g.rulers_invulnerable(True)
        r["purse"] = web.ensure_coins(g, 8)
        r["scheme_before"] = g.request("pad_report")["control_scheme"]

        r["connected"] = pad.command("connect", name=XBOX_ID, maps=True)
        time.sleep(0.5)

        # Riding: the left stick, a stick inside the dead zone, the d-pad.
        r["stick_right"] = pad.ride(axes=[1, 0])
        r["stick_left"] = pad.ride(axes=[-1, 0])
        r["dead_zone"] = {"held": actions(pad.hold(0.4, axes=[0.2, 0.1])[0]),
                          "moved": pad.ride(1.5, axes=[0.2, 0.1])}
        r["dpad_right"] = pad.ride(pressed=[RIGHT])
        r["dpad_left"] = pad.ride(pressed=[LEFT])
        r["scheme_after_pad"] = g.request("pad_report")["control_scheme"]

        # Gallop: the same time with the right trigger held, against walking.
        r["walk"] = pad.ride(axes=[1, 0])
        values = [0.0] * 17
        values[RT] = 1.0
        r["gallop_held"] = actions(pad.hold(0.3, axes=[1, 0], values=values)[0])
        time.sleep(1.0)
        r["gallop"] = pad.ride(axes=[1, 0], values=values)

        # Pay: A held, the purse read while it is held.
        time.sleep(1.0)
        before = web.player_coins(g)
        held, samples = pad.hold(2.5, pressed=[A], sample=lambda: web.player_coins(g))
        r["pay"] = {"before": before, "lowest": min([before, *samples]), "held": actions(held)}
        time.sleep(1.0)

        # Pause menu: Start opens it; d-pad and stick move the selection; A on OPTIONS opens the
        # options panel; B goes back to the main page, B again closes the menu.
        r["pause"] = menu(pad.press(pressed=[START], settle=1.5))
        r["nav"] = []
        for name, state in (("dpad down", {"pressed": [DOWN]}), ("stick down", {"axes": [0, 1]}),
                            ("stick up", {"axes": [0, -1]}), ("dpad up", {"pressed": [UP]})):
            r["nav"].append({"input": name, **menu(pad.press(**state))})
        r["to_options"] = []
        for _ in range(8):
            current = g.request("pad_report")
            if (current.get("selected") or "").lower() == "options":
                break
            r["to_options"].append(menu(pad.press(pressed=[UP])))
        r["options"] = menu(pad.press(pressed=[A], settle=1.5))
        r["back"] = menu(pad.press(pressed=[B], settle=1.5))
        r["closed"] = menu(pad.press(pressed=[B], settle=1.5))
        r["start_again"] = menu(pad.press(pressed=[START], settle=1.5))
        r["start_closes"] = menu(pad.press(pressed=[START], settle=1.5))
        time.sleep(1.0)

        # Unplugged: Rewired loses the joystick; nothing moves. Then a PlayStation pad.
        r["unplugged"] = pad.command("disconnect")
        before = x_of(g)
        time.sleep(1.5)
        r["unplugged_drift"] = round(x_of(g) - before, 2)
        r["sony"] = pad.command("connect", name=SONY_ID)
        r["sony_right"] = pad.ride(axes=[1, 0])
        r["sony_report"] = g.request("pad_report")

        # A second pad without the standard layout is left out.
        r["odd_pad"] = g.request("pad", action="connect", slot=1, name="Some Odd Pad (Vendor: 1234 Product: 5678)",
                                 standard=False)
        g.request("pad", action="disconnect", slot=1)

        # The game's touch device (Rewired custom controller) still drives the monarch.
        before = x_of(g)
        g.request("input", move=-1, seconds=2.5)
        time.sleep(3.0)
        r["touch_device"] = round(x_of(g) - before, 2)
        r["final"] = g.request("pad_report")
        r["state"] = g.state()

    def result(self, key):
        if key not in self.r:
            self.fail(f"the scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def joystick(self, report: dict) -> dict:
        joysticks = [j for j in report["joysticks"] if j["connected"]]
        self.assertEqual(len(joysticks), 1, report["joysticks"])
        return joysticks[0]

    def test_rewired_runs_the_custom_platform_with_keyboard_and_touch_device(self):
        before = self.result("before")
        self.assertTrue(before["active"] and before["test_mode"] and before["custom_platform"], before)
        self.assertEqual(before["joysticks"], [])
        self.assertTrue(before["player_keyboard"], "player one lost the keyboard")
        self.assertIn("Xbox 360 Controller", [t["name"] for t in before["targets"]])
        self.assertIn("Sony DualShock 4", [t["name"] for t in before["targets"]])
        self.assertTrue(all(not t["missing"] for t in before["targets"]), before["targets"])
        self.assertIn("browser gamepad: Rewired custom platform installed", self.log)

    def test_the_pad_is_a_recognised_xbox_pad_of_player_one_with_the_games_maps(self):
        connected = self.result("connected")
        joystick = self.joystick(connected)
        self.assertEqual(joystick["name"], "Xbox 360 Controller")
        self.assertEqual(joystick["hardware_name"], XBOX_ID)
        self.assertEqual(joystick["players"], [0])
        self.assertIn("DualAnalogGamepad", joystick["templates"])
        maps = {m["category"]: m for m in joystick["maps"]}
        self.assertTrue(maps["Default"]["enabled"])
        self.assertIn("0 Left Stick X", maps["Default"]["elements"])
        self.assertIn("1 A", maps["Default"]["elements"])
        self.assertIn("Menu", maps)
        print(f"\n  joystick: {joystick['name']} ({joystick['axes']} axes, {joystick['buttons']} buttons), "
              f"maps {sorted(maps)}")

    def test_the_left_stick_rides_both_ways(self):
        self.assertGreater(self.result("stick_right"), MOVED)
        self.assertLess(self.result("stick_left"), -MOVED)

    def test_a_stick_inside_the_dead_zone_does_nothing(self):
        dead = self.result("dead_zone")
        self.assertEqual(dead["held"][0]["axis"], 0, dead)
        self.assertLess(abs(dead["moved"]), 0.1, dead)

    def test_the_dpad_rides_both_ways(self):
        self.assertGreater(self.result("dpad_right"), MOVED)
        self.assertLess(self.result("dpad_left"), -MOVED)

    def test_the_right_trigger_gallops(self):
        self.assertTrue(self.result("gallop_held")[2]["button"], self.result("gallop_held"))
        walk, gallop = self.result("walk"), self.result("gallop")
        self.assertGreater(walk, MOVED)
        self.assertGreater(gallop, 1.3 * walk, f"gallop {gallop} against walk {walk}")
        print(f"\n  2.5 s: walk {walk}, gallop {gallop}")

    def test_a_pays(self):
        paid = self.result("pay")
        self.assertTrue(paid["held"][1]["button"], paid)
        self.assertLess(paid["lowest"], paid["before"], paid)

    def test_the_prompts_follow_the_pad(self):
        self.assertEqual(self.result("scheme_before"), "Keyboard")
        self.assertEqual(self.result("scheme_after_pad"), "Xbox")

    def test_start_opens_the_pause_menu(self):
        self.assertEqual(self.result("pause"), {"menu_shown": True, "menu_depth": 1, "selected": "Resume Game"})

    def test_dpad_and_stick_move_the_selection(self):
        nav = self.result("nav")
        names = ["Resume Game"] + [step["selected"] for step in nav]
        self.assertEqual(names, ["Resume Game", "Campaign", "Game Events", "Campaign", "Resume Game"], nav)

    def test_a_confirms_b_goes_back_and_closes(self):
        self.assertEqual(self.result("options")["menu_depth"], 2, self.result("options"))
        self.assertEqual(self.result("back"), {"menu_shown": True, "menu_depth": 1, "selected": "Resume Game"})
        self.assertFalse(self.result("closed")["menu_shown"], self.result("closed"))

    def test_start_toggles_the_menu(self):
        self.assertTrue(self.result("start_again")["menu_shown"])
        self.assertFalse(self.result("start_closes")["menu_shown"])

    def test_unplug_and_plug_in_another_pad(self):
        unplugged = self.result("unplugged")
        self.assertEqual([j for j in unplugged["joysticks"] if j["connected"]], [], unplugged["joysticks"])
        self.assertEqual(unplugged["player_joysticks"], 0)
        self.assertEqual(self.result("unplugged_drift"), 0)
        sony = self.joystick(self.result("sony"))
        self.assertEqual(sony["name"], "Sony DualShock 4")
        self.assertEqual(sony["players"], [0])
        self.assertGreater(self.result("sony_right"), MOVED)
        self.assertEqual(self.result("sony_report")["control_scheme"], "PS")
        self.assertIn("browser gamepad: pad '" + XBOX_ID + "' removed (slot 0)", self.log)

    def test_a_pad_without_the_standard_layout_is_left_out(self):
        odd = self.result("odd_pad")
        self.assertEqual(odd["ignored_pads"], 1)
        self.assertEqual(len([j for j in odd["joysticks"] if j["connected"]]), 1, odd["joysticks"])

    def test_the_touch_device_still_drives(self):
        self.assertLess(self.result("touch_device"), -MOVED)

    def test_nothing_broke(self):
        self.assertEqual(self.result("state")["exceptions_logged"], 0, mp.exceptions(self.events)[:3])


@unittest.skipUnless(RUN, SKIP_REASON)
class PadPathOffOnTheRig(unittest.TestCase):
    """Without K2C_PAD_TEST the rig is the desktop game as before: no custom platform, Rewired on
    Unity's input, the ``pad`` command refused, the touch device (``input``) rides."""

    @classmethod
    def setUpClass(cls):
        from tests.integration.test_rig import _prerequisites
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.r = r = {}
        instance = rig.launch(mp.rig(), "pad-rig-off", automation=True, fresh=True, extra_env={"K2C_PLAYER_NAME": "Pat"})
        game = instance.client(timeout=150)
        try:
            r["report"] = game.request("pad_report")
            r["pad"] = game.request("pad", action="connect", check=False)
            game.new_game()
            before = x_of(game)
            game.request("input", move=1, seconds=2.5)
            time.sleep(3.0)
            r["touch_device"] = round(x_of(game) - before, 2)
            r["state"] = game.state()
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            try:
                game.quit()
            except Exception:
                pass
            instance.wait(30)
            game.close()
            instance.kill()
            cls.log = (instance.root / "player.log").read_text(encoding="utf-8", errors="replace")

    def result(self, key):
        if key not in self.r:
            self.fail(f"the scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_no_custom_platform(self):
        report = self.result("report")
        self.assertFalse(report["active"] or report["test_mode"] or report["custom_platform"], report)
        self.assertTrue(report["player_keyboard"])
        self.assertNotIn("browser gamepad:", self.log)
        self.assertIn("Rewired platform set to Windows", self.log)

    def test_the_pad_command_is_refused(self):
        answer = self.result("pad")
        self.assertFalse(answer.get("ok"), answer)
        self.assertIn("K2C_PAD_TEST", answer.get("error", ""))

    def test_the_touch_device_rides(self):
        self.assertGreater(self.result("touch_device"), MOVED)
        self.assertEqual(self.result("state")["exceptions_logged"], 0)


if __name__ == "__main__":
    unittest.main()
