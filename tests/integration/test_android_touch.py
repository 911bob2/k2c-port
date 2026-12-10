# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device runs of k2c/touch.py: the touch-only smoke, the save on leaving the app, and online
co-op through the network panel by touch.

Opt-in, because each clears the port's data on the device: pick the device with K2C_DEVICE (an
emulator or phone with the port installed) and switch on the runs wanted:

    K2C_TOUCH_SMOKE=1        first-run screens to a running game, by touch alone
    K2C_BACKGROUND_SAVE=1    HOME saves; a kill without goodbye loses nothing; a held save is not forced
    K2C_TOUCH_COOP=1         a relay on this PC (adb reverse) and a desktop-rig instance as the other player
    K2C_TOUCH_MOD=1          the options menu's Mod page by touch, the HUD numbers and two zoom steps
    K2C_TOUCH_CONSOLE=1      the debug console by touch: its switch, button, sheet, keyboard, mark

    K2C_TOUCH_SMOKE=1 K2C_DEVICE=emulator-5554 python -m unittest tests.integration.test_android_touch -v

Without them, or without a device or an installed port, the tests skip. K2C_TOUCH_REPORT=<file>
writes the touch smoke's whole report (each step's evidence) there as JSON; the co-op run writes
its report and screenshots to work/reports/touch-coop-<serial>/.
"""
import json
import os
import unittest

from k2c.androidsdk import ToolError
from k2c.device import PORT_PACKAGE, Device


def pick_device(switch: str, what: str):
    if os.environ.get(switch) != "1":
        return None, f"set {switch}=1 (and K2C_DEVICE) to run {what} on a device; it clears the port's data"
    if not os.environ.get("K2C_DEVICE"):
        return None, "K2C_DEVICE names no device"
    try:
        device = Device.pick()
    except ToolError as error:
        return None, f"no device: {error}"
    if device.installed(PORT_PACKAGE) is None:
        return None, f"{PORT_PACKAGE} is not installed on {device.serial}"
    return device, ""


def failed_steps(report: dict) -> str:
    failed = [step for step in report["steps"] if not step["ok"]]
    return json.dumps(failed or report, indent=1)[:4000]


SMOKE_DEVICE, SMOKE_REASON = pick_device("K2C_TOUCH_SMOKE", "the touch smoke")
SAVE_DEVICE, SAVE_REASON = pick_device("K2C_BACKGROUND_SAVE", "the background-save check")
COOP_DEVICE, COOP_REASON = pick_device("K2C_TOUCH_COOP", "co-op by touch")
MOD_DEVICE, MOD_REASON = pick_device("K2C_TOUCH_MOD", "the Mod page by touch")
CONSOLE_DEVICE, CONSOLE_REASON = pick_device("K2C_TOUCH_CONSOLE", "the debug console by touch")


@unittest.skipIf(SMOKE_DEVICE is None, SMOKE_REASON)
class TouchSmoke(unittest.TestCase):
    def test_touch_alone_reaches_a_running_game_and_its_pause_menu(self):
        from k2c.touch import touch_smoke
        report = touch_smoke(SMOKE_DEVICE)
        if os.environ.get("K2C_TOUCH_REPORT"):  # keep the whole report (evidence per step)
            with open(os.environ["K2C_TOUCH_REPORT"], "w", encoding="utf-8") as out:
                json.dump(report, out, indent=1)
        self.assertTrue(report["ok"], failed_steps(report))


@unittest.skipIf(SAVE_DEVICE is None, SAVE_REASON)
class BackgroundSave(unittest.TestCase):
    def test_leaving_the_app_saves_and_a_kill_loses_nothing(self):
        from k2c.touch import background_save_check
        report = background_save_check(SAVE_DEVICE)
        self.assertTrue(report["ok"] and len(report["steps"]) == 5, failed_steps(report))


@unittest.skipIf(COOP_DEVICE is None, COOP_REASON)
class TouchCoop(unittest.TestCase):
    def test_network_panel_by_touch_and_soft_keyboard(self):
        from k2c.touch import touch_coop
        report = touch_coop(COOP_DEVICE)
        self.assertTrue(report["ok"] and any(s["name"] == "c_device_joins_by_typed_code" for s in report["steps"]),
                        failed_steps(report))


@unittest.skipIf(MOD_DEVICE is None, MOD_REASON)
class TouchModSettings(unittest.TestCase):
    def test_mod_page_by_touch_hud_numbers_and_zoom(self):
        from k2c.touch import touch_mod_settings
        report = touch_mod_settings(MOD_DEVICE)
        self.assertTrue(report["ok"] and any(s["name"] == "zoom_steps_camera_and_touch" for s in report["steps"]),
                        failed_steps(report))


@unittest.skipIf(CONSOLE_DEVICE is None, CONSOLE_REASON)
class TouchDebugConsole(unittest.TestCase):
    def test_debug_console_by_touch(self):
        from k2c.touch import touch_debug_console
        report = touch_debug_console(CONSOLE_DEVICE)
        self.assertTrue(report["ok"] and any(s["name"] == "switch_off_by_tap_removes_the_button" for s in report["steps"]),
                        failed_steps(report))


if __name__ == "__main__":
    unittest.main()
