# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keyboard, touch and gamepad reach the game in Chrome (docs/port/android-input.md, "In a browser").

Each class takes one browser instance through a new campaign and checks the monarch's position
and purse through the automation channel (``player``) while the input arrives the way a player's
does, as DOM events in the page; the automation ``input`` command is not used here.

* ``KeyboardRides``, desktop Chrome: DevTools key events (``Input.dispatchKeyEvent``) to the
  focused canvas ride right, ride left, gallop and pay. The keys tried are the PC game's own
  (arrows or A/D, Shift or a double tap to gallop, Down or S to pay); the test reports which ones
  the game answered.
* ``TouchRides``, Chrome as a phone (touch emulation, a mobile viewport, ``K2C_TOUCH=1``):
  DevTools touch events (``Input.dispatchTouchEvent``) run the Android touch driver's own steps
  (``k2c.touch.Smoke``: held drags to ride and gallop, a drag down to pay, the top-left corner for
  the pause menu, Resume by tap), each judged by the mod's trace lines as on Android, through
  ``web_support.WebTouch``.
* ``GamepadRides``, desktop Chrome: Chrome has no DevTools command for a gamepad, so a stand-in
  replaces ``navigator.getGamepads`` before the page's scripts run (``k2c.webrun.GAMEPAD_STANDIN``):
  one standard-mapping pad, plugged in while the game runs, whose axes and buttons the test sets.
  The mod reads it through ``port/web-shell/lib/k2c_pad.jslib`` into a Rewired custom platform, as the game's
  Xbox 360 controller: stick and d-pad ride both ways, the right trigger gallops, A and d-pad down
  pay, Start opens the pause menu, d-pad and stick move its selection, A confirms, B goes back;
  then the pad is unplugged and a PlayStation pad plugged in. **This proves the game's side of the
  gamepad path (the mod reading the browser's Gamepad API, Rewired's custom platform, the game's
  maps, actions and prompts) against a stubbed browser API, not real hardware**: what a real pad
  reports through Chrome is not tested.
* ``InputHelpersInChrome``: the helpers above against a small page of the test's own (no build
  needed): the gamepad stand-in, the touch geometry, held keys, the trace collection.

Runs through ``python -m k2c test web-input`` (K2C_RUN_WEB=1) and needs a build in ``dist/web``;
the helper class also runs with K2C_RUN_WEB_BROWSER=1 (``web-tools``) and needs only Chrome.
"""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from tests.integration import web_support as web

HELPERS = web.RUN or os.environ.get("K2C_RUN_WEB_BROWSER") == "1"
PHONE = (915, 412)                      # CSS pixels of a landscape phone (Pixel 8 class)
PHONE_SCALE = 2.0

# The PC game's keys for each action (several where the game has several); the first that works counts.
RIGHT_KEYS = ("ArrowRight", "d")
LEFT_KEYS = ("ArrowLeft", "a")
PAY_KEYS = ("ArrowDown", "s")
# The pad, standard layout (https://w3c.github.io/gamepad/#remapping). The mod hands it to Rewired as
# the game's "Xbox 360 Controller" (a PlayStation pad as "Sony DualShock 4"), so the game's own maps
# apply: stick and d-pad ride, a trigger gallops, A (also B and d-pad down) pays, Start pauses, the
# d-pad and the stick move the menu selection, A confirms, B goes back (docs/port/android-input.md,
# "Gamepad in a browser"; the same checks on the desktop rig: tests/integration/test_pad_rig.py).
PAD_A, PAD_B, PAD_RT, PAD_START, PAD_UP, PAD_DOWN, PAD_LEFT, PAD_RIGHT = 0, 1, 7, 9, 12, 13, 14, 15
PAD_XBOX = "Xbox 360 Controller (XInput STANDARD GAMEPAD)"     # the stand-in's id (k2c.webrun.GAMEPAD_STANDIN)
PAD_SONY = "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)"
PAD_PAY = (("A (bottom face button)", {}, {PAD_A: 1}), ("d-pad down", {}, {PAD_DOWN: 1}))
MOVED = 1.0                              # world units a held direction must move the monarch within a few seconds


def x_of(game) -> float:
    return float(game.request("player")["x"])


def ride(game, hold, candidates, seconds: float = 3.0) -> list[dict]:
    """Holds each candidate input (``hold(candidate, seconds)``) until one moves the monarch."""
    tried = []
    for candidate in candidates:
        before = x_of(game)
        hold(candidate, seconds)
        time.sleep(0.6)
        after = x_of(game)
        tried.append({"input": candidate if isinstance(candidate, str) else candidate[0], "before": before,
                      "after": after, "moved": round(after - before, 2)})
        if abs(after - before) > MOVED:
            break
    return tried


def pay(game, hold, candidates, seconds: float = 2.5) -> list[dict]:
    """Holds each candidate until one takes coins out of the monarch's purse; the purse is read
    every 0.2 s while it is held (a coin on the ground may be picked up again later)."""
    tried = []
    for candidate in candidates:
        before = web.player_coins(game)
        samples = hold(candidate, seconds, lambda: web.player_coins(game))
        time.sleep(0.5)
        lowest = min([before, *samples])
        tried.append({"input": candidate if isinstance(candidate, str) else candidate[0], "before": before,
                      "lowest": lowest, "after": web.player_coins(game)})
        if lowest < before:
            break
    return tried


def worked(tried: list[dict], key: str, check) -> dict | None:
    return next((entry for entry in tried if check(entry[key])), None)


class _OneInstance(unittest.TestCase):
    """Shared plumbing: one instance, results in ``r``, an error in the set-up reported by every test."""

    instance = None

    @classmethod
    def tearDownClass(cls):
        if cls.instance is not None:
            cls.instance.kill()
            cls.instance = None

    def result(self, key):
        if key not in self.r:
            self.fail(f"the scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class KeyboardRides(_OneInstance):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.r = r = {}
        cls.instance, game = web.start("web-keys", "Kim", settings={"K2C_TOUCH": "0"})
        page = cls.instance.page
        try:
            r["new_game"] = game.new_game()
            game.rulers_invulnerable(True)
            r["purse"] = web.ensure_coins(game, 8)
            r["focus"] = cls.instance.focus_canvas()
            cls.instance.evaluate(web.KEY_RECORDER)
            time.sleep(1.0)

            def hold_key(key, seconds, sample=None):
                return web.hold_keys(page, (key,), seconds, sample)

            r["right"] = ride(game, hold_key, RIGHT_KEYS)
            r["left"] = ride(game, hold_key, LEFT_KEYS)
            right = (worked(r["right"], "moved", lambda d: d > MOVED) or {"input": RIGHT_KEYS[0]})["input"]
            # Gallop: the same time with the gallop input held, against walking.
            before = x_of(game)
            hold_key(right, 2.5)
            time.sleep(0.6)
            r["walk"] = x_of(game) - before
            r["gallop"] = []
            for name in ("Shift", "double tap"):
                before = x_of(game)
                if name == "Shift":
                    web.hold_keys(page, ("Shift", right), 2.5)
                else:
                    page.press(right, hold=0.06)
                    time.sleep(0.08)
                    hold_key(right, 2.5)
                time.sleep(0.6)
                r["gallop"].append({"input": name, "moved": round(x_of(game) - before, 2)})
                if r["gallop"][-1]["moved"] > 1.3 * r["walk"]:
                    break
            r["pay"] = pay(game, hold_key, PAY_KEYS)
            r["keys_seen"] = cls.instance.evaluate("window.__k2cKeys")
            r["state"] = game.state()
            r["fatal"] = cls.instance.fatal_lines()
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"

    def test_the_canvas_has_the_keyboard(self):
        self.assertEqual(self.result("focus"), "k2c-canvas")
        seen = self.result("keys_seen")
        self.assertTrue(seen, "no key event reached the page")
        self.assertTrue(all(event["target"] == "k2c-canvas" for event in seen), seen[:5])

    def test_a_held_key_rides_right(self):
        found = worked(self.result("right"), "moved", lambda moved: moved > MOVED)
        self.assertIsNotNone(found, f"no key of {RIGHT_KEYS} moved the monarch right: {self.result('right')}")
        print(f"\n  rides right with {found['input']!r}: x {found['before']:.2f} -> {found['after']:.2f}")

    def test_a_held_key_rides_left(self):
        found = worked(self.result("left"), "moved", lambda moved: moved < -MOVED)
        self.assertIsNotNone(found, f"no key of {LEFT_KEYS} moved the monarch left: {self.result('left')}")

    def test_the_gallop_input_is_faster_than_walking(self):
        walk, gallop = self.result("walk"), self.result("gallop")
        self.assertGreater(walk, MOVED / 2, "walking moved nothing, so the comparison says nothing")
        found = worked(gallop, "moved", lambda moved: moved > 1.3 * walk)
        self.assertIsNotNone(found, f"neither Shift nor a double tap galloped (walk {walk:.2f}): {gallop}")
        print(f"\n  gallops with {found['input']!r}: {found['moved']:.2f} against {walk:.2f} walking")

    def test_a_held_key_pays(self):
        paid = [entry for entry in self.result("pay") if entry["lowest"] < entry["before"]]
        self.assertTrue(paid, f"no key of {PAY_KEYS} took a coin from the purse: {self.result('pay')}")
        print(f"\n  pays with {paid[0]['input']!r}: purse {paid[0]['before']} -> {paid[0]['lowest']}"
              f" (purse before the test: {self.result('purse')})")

    def test_nothing_broke(self):
        self.assertEqual(self.result("fatal"), [])
        self.assertEqual(self.result("state")["exceptions_logged"], 0)


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class TouchRides(_OneInstance):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import touch
        cls.r = r = {}
        cls.steps = {}
        cls.instance, game = web.start("web-touch", "Tina", settings={"K2C_TOUCH": "1"}, mobile=True, window=PHONE,
                                       device_scale_factor=PHONE_SCALE)
        try:
            log = cls.instance.game_log()
            r["device"] = log.wait(r"\[k2c-web\] device: ", 60)
            r["touch_on"] = log.wait(r"touch: phone browser, touch paths on", 60)
            r["new_game"] = game.new_game()
            game.rulers_invulnerable(True)
            r["purse"] = web.ensure_coins(game, 8)
            r["geometry"] = cls.instance.canvas_geometry()
            finger = web.WebTouch(cls.instance.page, r["geometry"])
            smoke = touch.Smoke(None, client=game, log=log, touch=finger)
            if smoke.run_step("game_loaded_with_touch", smoke.game_loaded):
                finger.scale = web.touch_scale(log.lines)
                r["scale"] = finger.scale
                smoke.run_step("game_playing", smoke.game)
                time.sleep(2.0)
                inner, outer = smoke.info["inner"], smoke.info["outer"]
                for name, action in (
                        ("move_right", lambda s: smoke.drag(s, (inner + outer) / 2, 2500, False)),
                        ("move_left", lambda s: cls._ride_left(smoke, s, (inner + outer) / 2)),
                        ("gallop_right", lambda s: smoke.drag(s, outer * 1.8, 2500, True))):
                    before = x_of(game)
                    smoke.run_step(name, action)
                    r[name] = {"before": before, "after": x_of(game)}
                mark = log.mark()
                r["pay_before"] = web.player_coins(game)
                smoke.run_step("pay", smoke.pay)
                r["pay_samples"] = touch.handler_samples(log.poll()[mark:])
                r["pay_after"] = web.player_coins(game)
                if smoke.run_step("pause_menu_by_corner_tap", lambda s: cls._corner(smoke, s)):
                    smoke.run_step("resume_by_continue_tap", lambda s: smoke.resume_by_tap(s, smoke.info["menu_opened_at"]))
            cls.info = smoke.info
            cls.steps = {step.name: step for step in smoke.steps}
            r["state"] = game.state()
            r["fatal"] = cls.instance.fatal_lines()
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"

    @classmethod
    def _ride_left(cls, smoke, step, distance: float, hold_ms: int = 2500):
        """``Smoke.drag`` to the left (the Android run only rides right): h below 0, x going down."""
        from k2c import touch
        cx, cy = smoke.touch.width // 2, smoke.touch.height * 6 // 10
        mark = smoke.log.mark()
        smoke.touch.drag_hold_px(cx, cy, max(0, round(cx - distance)), cy, hold_ms)
        smoke.sleep(1.5)
        samples = touch.handler_samples(smoke.log.poll()[mark:])
        moving = [s for s in samples if s["h"] < 0]
        xs = [s["x"] for s in samples if s["x"] is not None]
        step.evidence.extend(smoke.log.lines[mark:][-8:])
        step.ok = bool(moving) and bool(xs) and xs[0] - min(xs) > 0.3
        step.detail = f"{len(moving)} moving samples, x {xs[0] if xs else '?'} -> {min(xs) if xs else '?'}"

    @classmethod
    def _corner(cls, smoke, step):
        """The game's own pause control, the top-left square of the screen. The page's menu button
        sits in the same corner, so the tap goes where the canvas, not the button, is on top."""
        corner = int(smoke.info.get("corner") or 120)
        finger = smoke.touch
        hits = []
        for fx, fy in ((0.5, 0.5), (0.75, 0.75), (0.9, 0.9), (0.9, 0.4), (0.4, 0.9)):
            x, y = corner * fx, corner * fy
            hits.append(((round(x), round(y)), cls.instance.element_at(*finger.css(x, y))))
        smoke.info["corner_hits"] = hits
        free = [point for point, hit in hits if hit == "k2c-canvas"]
        step.evidence.append({"corner": corner, "hits": [f"{p} -> {h}" for p, h in hits]})
        if not free:
            step.detail = f"the page covers the whole menu corner ({corner} px): {hits}"
            return
        mark = smoke.log.mark()
        finger.tap_px(*free[0])
        step.ok = smoke.expect(step, r"touch: menu open", 15, mark, "menu open") is not None
        smoke.info["menu_opened_at"] = mark

    def step(self, name: str):
        if name not in self.steps:
            self.fail(f"step '{name}' did not run: {self.r.get('scenario_error')}; ran {list(self.steps)}")
        step = self.steps[name]
        self.assertTrue(step.ok, f"{name}: {step.detail}\n" + "\n".join(map(str, step.evidence[-12:])))
        return step

    def test_the_page_is_a_phone_with_the_touch_paths_on(self):
        self.assertIsNotNone(self.result("device"), "no '[k2c-web] device:' line")
        self.assertIn("phone", self.result("device").string)
        self.assertIsNotNone(self.result("touch_on"), "the touch paths did not come on")

    def test_in_game_touch_is_enabled(self):
        self.step("game_loaded_with_touch")
        self.step("game_playing")

    def test_a_held_drag_rides_right(self):
        self.step("move_right")
        moved = self.result("move_right")
        self.assertGreater(moved["after"] - moved["before"], MOVED, moved)

    def test_a_held_drag_rides_left(self):
        self.step("move_left")
        moved = self.result("move_left")
        self.assertLess(moved["after"] - moved["before"], -MOVED, moved)

    def test_a_long_drag_gallops(self):
        self.step("gallop_right")

    def test_a_drag_down_pays(self):
        self.step("pay")
        coins = [s["coins"] for s in self.result("pay_samples") if s["coins"] is not None]
        self.assertTrue(coins, "the handler lines carried no purse")
        self.assertLess(min(coins), self.result("pay_before"), f"no coin left the purse: {coins}")

    def test_the_corner_opens_the_pause_menu_and_resume_closes_it(self):
        self.step("pause_menu_by_corner_tap")
        self.step("resume_by_continue_tap")
        covered = [point for point, hit in self.info.get("corner_hits", []) if hit != "k2c-canvas"]
        if covered:
            print(f"\n  note: the page's own element covers part of the game's menu corner at {covered}")

    def test_nothing_broke(self):
        self.assertEqual(self.result("fatal"), [])
        self.assertEqual(self.result("state")["exceptions_logged"], 0)


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class GamepadRides(_OneInstance):
    """The gamepad path against the stand-in pad (not real hardware; see the module text): the mod's
    Rewired custom platform reads the page's Gamepad API (port/web-shell/lib/k2c_pad.jslib) and Rewired sees
    the pad as the game's own Xbox 360 controller; the automation command ``pad_report`` says what
    Rewired sees (joysticks, player one's maps, the game's actions, prompts, menu selection)."""

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import webrun
        cls.r = r = {}
        cls.instance, game = web.start("web-pad", "Pat", settings={"K2C_TOUCH": "0"},
                                       init_scripts=(webrun.GAMEPAD_STANDIN,))
        pad = cls.instance
        try:
            r["before_connect"] = pad.gamepad()
            r["report_before"] = game.request("pad_report")
            r["new_game"] = game.new_game()
            game.rulers_invulnerable(True)
            r["purse"] = web.ensure_coins(game, 8)
            r["scheme_before"] = game.request("pad_report")["control_scheme"]
            r["connected"] = pad.gamepad_connect()
            # The mod polls the pads in every Rewired update; Rewired then has a joystick.
            r["after_connect_report"] = web.wait_until(
                lambda: (lambda rep: rep if cls.joysticks(rep) else None)(game.request("pad_report", maps=True)), 15,
                what="Rewired has the pad as a joystick")
            r["after_connect"] = pad.gamepad()

            def hold(candidate, seconds, sample=None):
                _, axes, buttons = candidate
                pad.gamepad_release()
                pad.gamepad(axes, buttons)
                samples = []
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    if sample is not None:
                        samples.append(sample())
                    time.sleep(0.2)
                pad.gamepad_release()
                return samples

            def press(axes=None, buttons=None, settle=1.0):
                hold(("press", axes or {}, buttons or {}), 0.3)
                time.sleep(settle)
                report = game.request("pad_report")
                return {key: report.get(key) for key in ("menu_shown", "menu_depth", "selected", "control_scheme")}

            r["right"] = ride(game, hold, (("left stick right", {0: 1.0}, {}),))
            r["left"] = ride(game, hold, (("left stick left", {0: -1.0}, {}),))
            r["dpad_right"] = ride(game, hold, (("d-pad right", {}, {PAD_RIGHT: 1}),))
            r["dpad_left"] = ride(game, hold, (("d-pad left", {}, {PAD_LEFT: 1}),))
            r["scheme_after"] = game.request("pad_report")["control_scheme"]
            r["walk"] = ride(game, hold, (("walk", {0: 1.0}, {}),), 2.5)[0]["moved"]
            time.sleep(1.0)
            r["gallop"] = ride(game, hold, (("left stick right and right trigger", {0: 1.0}, {PAD_RT: 1}),), 2.5)[0]["moved"]
            time.sleep(1.0)
            r["pay"] = pay(game, hold, PAD_PAY[:1])
            time.sleep(1.0)
            r["pay_dpad"] = pay(game, hold, PAD_PAY[1:])
            time.sleep(1.0)

            # Pause menu: Start; d-pad and stick move the selection; A on OPTIONS, B back, B closes.
            r["pause"] = press(buttons={PAD_START: 1}, settle=2.0)
            r["nav"] = [{"input": name, **press(**state)} for name, state in (
                ("d-pad down", {"buttons": {PAD_DOWN: 1}}), ("stick down", {"axes": {1: 1.0}}),
                ("stick up", {"axes": {1: -1.0}}), ("d-pad up", {"buttons": {PAD_UP: 1}}))]
            for _ in range(8):
                if (game.request("pad_report").get("selected") or "").lower() == "options":
                    break
                press(buttons={PAD_UP: 1})
            r["options"] = press(buttons={PAD_A: 1}, settle=2.0)
            r["back"] = press(buttons={PAD_B: 1}, settle=2.0)
            r["closed"] = press(buttons={PAD_B: 1}, settle=2.0)

            # Unplugged, then a PlayStation pad.
            r["unplugged_pad"] = pad.evaluate("window.__k2cPad.disconnect()")
            r["unplugged"] = web.wait_until(
                lambda: (lambda rep: rep if not cls.joysticks(rep) else None)(game.request("pad_report")), 15,
                what="Rewired lost the joystick")
            pad.gamepad_connect(PAD_SONY)
            r["sony"] = web.wait_until(
                lambda: (lambda rep: rep if cls.joysticks(rep) else None)(game.request("pad_report")), 15,
                what="Rewired has the PlayStation pad")
            r["sony_right"] = ride(game, hold, (("left stick right", {0: 1.0}, {}),))
            r["sony_scheme"] = game.request("pad_report")["control_scheme"]
            r["final_pad"] = pad.gamepad()
            r["state"] = game.state()
            r["fatal"] = cls.instance.fatal_lines()
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"

    @staticmethod
    def joysticks(report: dict) -> list[dict]:
        return [joystick for joystick in report.get("joysticks", []) if joystick["connected"]]

    def test_rewired_runs_the_mods_custom_platform(self):
        before = self.result("report_before")
        self.assertTrue(before["active"] and before["custom_platform"], before)
        self.assertFalse(before["test_mode"])
        self.assertEqual(before["joysticks"], [])
        self.assertTrue(before["player_keyboard"])
        self.assertEqual([t["name"] for t in before["targets"]], ["Xbox 360 Controller", "Sony DualShock 4"])

    def test_the_stand_in_is_plugged_in_and_the_page_reads_it(self):
        self.assertFalse(self.result("before_connect")["connected"])
        connected, later = self.result("connected"), self.result("after_connect")
        self.assertTrue(connected["connected"])
        self.assertIn("gamepadconnected", connected["events"])
        self.assertGreater(later["polls"], connected["polls"], "the page never read navigator.getGamepads after the pad came")

    def test_rewired_sees_the_games_xbox_controller_for_player_one(self):
        joystick = self.joysticks(self.result("after_connect_report"))[0]
        self.assertEqual(joystick["name"], "Xbox 360 Controller")
        self.assertEqual(joystick["hardware_name"], PAD_XBOX)
        self.assertEqual(joystick["players"], [0])
        maps = {m["category"]: m for m in joystick["maps"]}
        self.assertIn("0 Left Stick X", maps["Default"]["elements"])
        self.assertIn("Menu", maps)

    def test_the_left_stick_rides_right(self):
        entry = self.result("right")[0]
        self.assertGreater(entry["moved"], MOVED, entry)

    def test_the_left_stick_rides_left(self):
        entry = self.result("left")[0]
        self.assertLess(entry["moved"], -MOVED, entry)

    def test_the_dpad_rides_both_ways(self):
        self.assertGreater(self.result("dpad_right")[0]["moved"], MOVED, self.result("dpad_right"))
        self.assertLess(self.result("dpad_left")[0]["moved"], -MOVED, self.result("dpad_left"))

    def test_the_right_trigger_gallops(self):
        walk, gallop = self.result("walk"), self.result("gallop")
        self.assertGreater(walk, MOVED / 2, "walking moved nothing, so the comparison says nothing")
        self.assertGreater(gallop, 1.3 * walk, f"gallop {gallop} against walk {walk}")

    def test_a_and_dpad_down_pay(self):
        for key in ("pay", "pay_dpad"):
            entry = self.result(key)[0]
            self.assertLess(entry["lowest"], entry["before"], f"{entry['input']} took no coin: {entry}")

    def test_the_prompts_follow_the_pad(self):
        self.assertEqual(self.result("scheme_before"), "Keyboard")
        self.assertEqual(self.result("scheme_after"), "Xbox")

    def test_the_pause_menu_by_pad(self):
        self.assertEqual({k: self.result("pause")[k] for k in ("menu_shown", "selected")},
                         {"menu_shown": True, "selected": "Resume Game"})
        names = [step["selected"] for step in self.result("nav")]
        self.assertEqual(names, ["Campaign", "Game Events", "Campaign", "Resume Game"], self.result("nav"))
        self.assertEqual(self.result("options")["menu_depth"], 2, self.result("options"))
        self.assertEqual(self.result("back")["menu_depth"], 1, self.result("back"))
        self.assertFalse(self.result("closed")["menu_shown"], self.result("closed"))

    def test_unplug_and_a_playstation_pad(self):
        self.assertFalse(self.result("unplugged_pad")["connected"])
        self.assertEqual(self.result("unplugged")["player_joysticks"], 0)
        sony = self.joysticks(self.result("sony"))[0]
        self.assertEqual((sony["name"], sony["players"]), ("Sony DualShock 4", [0]))
        self.assertGreater(self.result("sony_right")[0]["moved"], MOVED)
        self.assertEqual(self.result("sony_scheme"), "PS")

    def test_nothing_broke(self):
        self.assertEqual(self.result("fatal"), [])
        self.assertEqual(self.result("state")["exceptions_logged"], 0)


HELPER_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>html, body { margin: 0; height: 100%; overflow: hidden; }
#k2c-canvas { position: fixed; inset: 0; width: 100vw; height: 100vh; display: block; touch-action: none; }
#k2c-menu-button { position: fixed; top: 6px; left: 6px; width: 32px; height: 28px; z-index: 5; }</style></head>
<body>
<canvas id="k2c-canvas" tabindex="0"></canvas>
<button id="k2c-menu-button" type="button">=</button>
<script>
const canvas = document.getElementById('k2c-canvas');
canvas.width = Math.round(innerWidth * 2); canvas.height = Math.round(innerHeight * 2);   // a drawing buffer at twice the CSS size
window.__events = [];
for (const type of ['touchstart', 'touchmove', 'touchend']) {
  canvas.addEventListener(type, (e) => {
    const t = e.changedTouches[0];
    window.__events.push({type, x: t.clientX, y: t.clientY, at: performance.now()});
  }, {passive: true});
}
window.__pad = {connected: [], seen: []};
window.addEventListener('gamepadconnected', (e) => window.__pad.connected.push(e.gamepad.id));
function poll() {
  const pad = navigator.getGamepads()[0];
  if (pad) window.__pad.seen.push({axis0: pad.axes[0], down: pad.buttons[13].pressed, mapping: pad.mapping});
  requestAnimationFrame(poll);
}
requestAnimationFrame(poll);
</script>
</body></html>
"""


@unittest.skipUnless(HELPERS, "starts Chrome; run with K2C_RUN_WEB_BROWSER=1 or K2C_RUN_WEB=1")
class InputHelpersInChrome(unittest.TestCase):
    """The input helpers against a page of this test's own in headless Chrome, as a phone."""

    @classmethod
    def setUpClass(cls):
        from k2c import cdp, webrun, webserve
        from k2c.androidsdk import ToolError
        try:
            cdp.find_chrome()
        except ToolError as error:
            raise unittest.SkipTest(str(error).splitlines()[0])
        cls.temp = Path(tempfile.mkdtemp(prefix="k2c-web-input-"))
        (cls.temp / "site").mkdir()
        (cls.temp / "site" / "index.html").write_text(HELPER_PAGE, encoding="utf-8")
        cls.server = webserve.serve(cls.temp / "site", port=0)
        cls.instance = None
        try:
            cls.instance = webrun.launch(cls.server.url, "input-helpers", with_automation=False, mobile=True,
                                         window=(800, 400), profiles=cls.temp / "profiles",
                                         init_scripts=(webrun.GAMEPAD_STANDIN,))
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.instance is not None:
            cls.instance.kill()
        cls.server.close()
        shutil.rmtree(cls.temp, ignore_errors=True)

    def events(self, kind: str | None = None) -> list[dict]:
        found = self.instance.evaluate("window.__events")
        return [e for e in found if kind is None or e["type"] == kind]

    def test_the_gamepad_stand_in(self):
        page = self.instance
        self.assertIsNone(page.evaluate("navigator.getGamepads()[0]"), "a pad before it was plugged in")
        connected = page.gamepad_connect()
        self.assertTrue(connected["connected"])
        self.assertGreaterEqual(connected["listeners"], 1, "the page's gamepadconnected listener was not counted")
        self.assertEqual(page.evaluate("window.__pad.connected"), ["Xbox 360 Controller (XInput STANDARD GAMEPAD)"])
        state = page.gamepad({0: 1.0}, {13: 1})
        self.assertEqual((state["axes"][0], state["pressed"]), (1.0, [13]))
        seen = web.wait_until(lambda: [s for s in page.evaluate("window.__pad.seen") if s["axis0"] == 1 and s["down"]],
                              5, what="the page's own poll sees the stick and the button")
        self.assertEqual(seen[0]["mapping"], "standard")
        self.assertEqual(page.gamepad({0: 5}, {1: True})["axes"][0], 1.0, "axes are clamped to -1..1")
        released = page.gamepad_release()
        self.assertEqual((released["axes"], released["pressed"]), ([0, 0, 0, 0], []))
        self.assertGreater(page.gamepad()["polls"], connected["polls"])
        before = page.evaluate("navigator.getGamepads()[0].timestamp")
        time.sleep(0.05)
        page.gamepad({1: 0.5})
        self.assertGreater(page.evaluate("navigator.getGamepads()[0].timestamp"), before, "a change moves the timestamp")
        self.assertFalse(page.evaluate("window.__k2cPad.disconnect()")["connected"])
        self.assertIsNone(page.evaluate("navigator.getGamepads()[0]"))

    def test_touch_positions_map_from_game_pixels_to_the_page(self):
        page = self.instance
        geometry = page.canvas_geometry()
        self.assertEqual(geometry["buffer"], [round(geometry["css"][0] * 2), round(geometry["css"][1] * 2)])
        finger = web.WebTouch(page.page, geometry, scale=1.5)       # touch-target pixels = game pixels x 1.5
        self.assertEqual((finger.width, finger.height), (round(geometry["buffer"][0] * 1.5), round(geometry["buffer"][1] * 1.5)))
        page.evaluate("window.__events.length = 0")
        finger.tap_px(600, 300)                                     # game pixel (400, 200) = CSS (200, 100)
        start = self.events("touchstart")[0]
        self.assertAlmostEqual(start["x"], 200, delta=1)
        self.assertAlmostEqual(start["y"], 100, delta=1)
        page.evaluate("window.__events.length = 0")
        finger.drag_hold_px(600, 300, 900, 300, hold_ms=400)
        moves, end = self.events("touchmove"), self.events("touchend")[0]
        self.assertAlmostEqual(moves[-1]["x"], 300, delta=1)
        self.assertGreaterEqual(end["at"] - moves[-1]["at"], 350, "the finger was not held before it was lifted")
        self.assertEqual(page.element_at(*finger.css(45, 45)), "k2c-menu-button")    # CSS (15, 15)
        self.assertEqual(page.element_at(*finger.css(600, 300)), "k2c-canvas")
        self.assertEqual(web.touch_scale(["touch: in-game touch enabled, ..., game screen 1830x824 (x1.5 to device), coop False"]), 1.5)
        self.assertEqual(web.touch_scale(["no such line"]), 1.0)

    def test_held_keys_reach_the_focused_canvas(self):
        page = self.instance
        self.assertEqual(page.focus_canvas(), "k2c-canvas")
        page.evaluate(web.KEY_RECORDER)
        page.evaluate("window.__k2cKeys.length = 0")
        samples = web.hold_keys(page.page, ("Shift", "ArrowRight"), 0.5, sample=lambda: 1, every=0.1)
        self.assertGreaterEqual(len(samples), 3)
        keys = [(e["type"], e["key"], e["target"]) for e in page.evaluate("window.__k2cKeys")]
        self.assertEqual(keys, [("keydown", "Shift", "k2c-canvas"), ("keydown", "ArrowRight", "k2c-canvas"),
                                ("keyup", "ArrowRight", "k2c-canvas"), ("keyup", "Shift", "k2c-canvas")])

    def test_the_trace_is_kept_beyond_the_console_buffer(self):
        from k2c import cdp, touch
        page = self.instance
        count = cdp.CONSOLE_BUFFER + 500
        page.evaluate(f"for (let i = 0; i < {count}; i++) console.log('[K2C] touch: handler h=1 gallop=False pay=False "
                      f"ability=False touches=1 monarch x=' + i + '.00 coins=7 speed=Walk'); console.log('not the mod')")
        lines = web.wait_until(lambda: (lambda got: got if len(got) >= count else None)(page.trace_lines()), 30,
                               what="every trace line collected")
        self.assertEqual(len(lines), count)
        log = page.game_log()
        samples = touch.handler_samples(log.poll())
        self.assertEqual((samples[0]["x"], samples[-1]["x"], samples[-1]["coins"]), (0.0, count - 1.0, 7))
        self.assertEqual(log.mark(), count)

    def test_wait_without_a_game_times_out(self):
        self.assertIsNone(self.instance.wait(0.3))


if __name__ == "__main__":
    unittest.main()
