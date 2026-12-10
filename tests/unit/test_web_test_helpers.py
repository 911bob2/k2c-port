# SPDX-License-Identifier: AGPL-3.0-or-later
"""The helpers of the browser build's game tests, without a browser.

``k2c/webrun.py``: the gamepad stand-in (run under Node), the client's longer waits for slow
commands, ``WebInstance.wait``. ``tests/integration/web_support.py``: touch geometry, held keys,
the in-game touch line's scale. The same helpers are checked in Chrome by the helper classes of
``test_web_input.py`` and ``test_web_saves.py`` (``python -m k2c test web-tools``).
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import automation, webrun
from tests.integration import web_support as web

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node")
class GamepadStandIn(unittest.TestCase):
    def test_under_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "standin.js"
            script.write_text(webrun.GAMEPAD_STANDIN, encoding="utf-8")
            done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_gamepad.test.js"), str(script)],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        report = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertTrue(report["ok"])
        self.assertEqual(report["events"], ["gamepadconnected", "gamepaddisconnected", "gamepadconnected"])


class FakePage:
    def __init__(self):
        self.calls = []
        self.closed = False

    def tap(self, x, y, hold=0.05):
        self.calls.append(("tap", round(x, 3), round(y, 3)))

    def drag(self, x0, y0, x1, y1, duration=0.3, steps=None, hold=0.0):
        self.calls.append(("drag", round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3), steps, hold))

    def key(self, key, code=None, kind="down", *, modifiers=0, **_):
        self.calls.append((kind, key, modifiers))


class WebTouchGeometry(unittest.TestCase):
    # A canvas at (10, 20) of 400x200 CSS pixels with a drawing buffer of 800x400.
    GEOMETRY = {"left": 10, "top": 20, "css": [400, 200], "buffer": [800, 400]}

    def test_touch_target_pixels_become_css_pixels(self):
        page = FakePage()
        finger = web.WebTouch(page, self.GEOMETRY, scale=2.0)          # target px = buffer px x 2
        self.assertEqual((finger.width, finger.height), (1600, 800))
        self.assertEqual(finger.css(0, 0), (10, 20))
        self.assertEqual(finger.css(1600, 800), (410, 220))
        finger.tap_px(800, 400)
        finger.tap_rect((0, 0, 400, 200))
        finger.drag_hold_px(800, 480, 1000, 480, hold_ms=2500)
        finger.hold_px(400, 400, ms=700)
        self.assertEqual(page.calls, [("tap", 210, 120), ("tap", 60, 45),
                                      ("drag", 210, 140, 260, 140, 6, 2.5), ("drag", 110, 120, 110, 120, 1, 0.7)])
        self.assertEqual(finger.px(0.5, 0.6), (800, 480))
        self.assertEqual(finger.px(2, -1), (1599, 0))
        with self.assertRaises(NotImplementedError):
            finger.back()

    def test_scale_from_the_in_game_touch_line(self):
        lines = ["touch: in-game touch enabled, Rewired touch controller 'Touch' id 0, handler controller set, deadzone 32-96 px, "
                 "menu corner 156 px, tap max 0.2 s, game screen 1830x824 (x1.25 to device), coop False", "later"]
        self.assertEqual(web.touch_scale(lines), 1.25)
        self.assertEqual(web.touch_scale(["game screen 800x400 (x2 to device)", "game screen 800x400 (x1 to device)"]), 1.0)
        self.assertEqual(web.touch_scale([]), 1.0)

    def test_the_android_drivers_parser_reads_the_line(self):
        from k2c import touch
        line = ("touch: in-game touch enabled, Rewired touch controller 'Custom Controller for Touch' id 0, handler "
                "controller set, deadzone 40-120 px, menu corner 195 px, tap max 0.2 s, game screen 1830x824 "
                "(x1 to device), coop False")
        match = touch.GAME_INFO.search(line)
        self.assertEqual(match.groups(), ("enabled", "40", "120", "195"))


class HeldKeys(unittest.TestCase):
    def test_order_modifiers_and_samples(self):
        page = FakePage()
        with mock.patch.object(web.time, "sleep"):
            clock = iter(float(n) for n in range(100))
            with mock.patch.object(web.time, "monotonic", lambda: next(clock)):
                samples = web.hold_keys(page, ("Shift", "ArrowRight"), 3.0, sample=lambda: "x")
        self.assertEqual(page.calls, [("down", "Shift", 0), ("down", "ArrowRight", 8),
                                      ("up", "ArrowRight", 8), ("up", "Shift", 0)])
        # The fake clock ticks a second per read: the end is set at 0+3, then reads 1 and 2 sample.
        self.assertEqual(samples, ["x", "x"])

    def test_keys_are_let_go_when_sampling_fails(self):
        page = FakePage()

        def broken():
            raise RuntimeError("the game went away")

        with self.assertRaises(RuntimeError):
            web.hold_keys(page, ("ArrowDown",), 1.0, sample=broken)
        self.assertEqual(page.calls, [("down", "ArrowDown", 0), ("up", "ArrowDown", 0)])


class WebClientWaits(unittest.TestCase):
    def test_slow_commands_get_at_least_the_browser_time(self):
        seen = []

        def request(self, cmd, *, timeout=30.0, check=True, **params):
            seen.append((cmd, timeout))
            return {"ok": True}

        client = object.__new__(webrun.WebClient)
        with mock.patch.object(automation.Client, "request", request):
            client.request("new_game", timeout=200)
            client.request("continue_game", timeout=900)
            client.request("state")
            client.new_game()
        self.assertEqual(seen, [("new_game", 600.0), ("continue_game", 900), ("state", 30.0), ("new_game", 600.0)])


class FakeClient:
    closed = False


class InstanceWait(unittest.TestCase):
    def instance(self):
        return webrun.WebInstance("w", "http://127.0.0.1/", browser=None, page=FakePage())

    def test_wait_ends_when_the_connection_closes(self):
        instance = self.instance()
        instance._client = FakeClient()
        self.assertIsNone(instance.wait(0.3))
        instance._client.closed = True
        self.assertEqual(instance.wait(5), 0)

    def test_wait_ends_when_the_page_is_gone(self):
        instance = self.instance()
        instance.page.closed = True
        self.assertEqual(instance.wait(5), 0)

    def test_a_closed_client_is_not_handed_out_again(self):
        instance = self.instance()
        instance._client = FakeClient()
        instance._client.closed = True
        instance.listener, instance.token = object(), "t"
        with mock.patch.object(webrun.WebClient, "accept", return_value="fresh") as accept:
            self.assertEqual(instance.client(timeout=1), "fresh")
        accept.assert_called_once()

    def test_the_trace_feeds_the_android_drivers_log_reader(self):
        instance = self.instance()
        instance.trace.extend(["[K2C] touch: handler h=1 gallop=True pay=False ability=False touches=1 monarch x=-40.00 "
                               "coins=7 speed=Run", "Game: [K2C] touch: menu open (game state Playing, time scale 0)"])
        from k2c import touch
        log = instance.game_log()
        self.assertEqual(log.mark(), 2)
        self.assertEqual(log.lines[1], "touch: menu open (game state Playing, time scale 0)")
        self.assertEqual(touch.handler_samples(log.lines)[0]["coins"], 7)


if __name__ == "__main__":
    unittest.main()
