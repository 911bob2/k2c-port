# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Android parts of the browser runner, without a device: how Chrome is started on the
device (``k2c.cdp.Browser.start_android_chrome``), when the ``web-android`` tests skip
(``k2c.webrun.android_chrome_problem``), which device log lines count as a Chrome process dying
(``android_chrome_deaths``), and the version read from the package manager. adb is replaced by a
stand-in that answers from a table. The same code against Chrome on the emulator:
``K2C_DEVICE=emulator-5554 python -m k2c test web-android``.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import cdp, webrun
from k2c.androidsdk import ToolError


class FakeAdb:
    """``webrun._adb_text`` from a table: (serial, first argument, rest joined) -> (code, text)."""

    def __init__(self, devices=("emulator-5554",), packages="package:com.android.chrome\n", disabled="",
                 logcat="", dumpsys=""):
        self.devices, self.packages, self.disabled, self.logcat, self.dumpsys = devices, packages, disabled, logcat, dumpsys
        self.calls = []

    def __call__(self, adb, serial, *arguments, timeout=30.0):
        self.calls.append((serial, arguments))
        if arguments[0] == "devices":
            return 0, "List of devices attached\n" + "".join(f"{s}\tdevice\n" for s in self.devices)
        if arguments[0] == "logcat":
            return 0, self.logcat
        command = " ".join(arguments[1:])
        if command.startswith("pm list packages -d"):
            return 0, self.disabled
        if command.startswith("pm list packages"):
            return 0, self.packages
        if command.startswith("dumpsys package"):
            return 0, self.dumpsys
        return 0, ""


class ChromeProblem(unittest.TestCase):
    def setUp(self):
        self.adb = Path(tempfile.mkdtemp()) / "adb.exe"
        self.adb.write_bytes(b"")

    def problem(self, serial, fake):
        with mock.patch.object(webrun, "_adb_text", fake):
            return webrun.android_chrome_problem(self.adb, serial)

    def test_no_serial_skips_without_asking_adb(self):
        fake = FakeAdb()
        self.assertIn("K2C_DEVICE names no device", self.problem(None, fake))
        self.assertEqual(fake.calls, [])

    def test_a_device_that_is_not_connected(self):
        found = self.problem("none-for-web-port", FakeAdb(devices=("emulator-5554",)))
        self.assertEqual(found, "device none-for-web-port is not connected (connected: emulator-5554)")

    def test_no_chrome_and_chrome_switched_off(self):
        self.assertIn("is not installed", self.problem("emulator-5554", FakeAdb(packages="package:com.android.chromex\n")))
        self.assertIn("switched off", self.problem("emulator-5554", FakeAdb(disabled="package:com.android.chrome\n")))

    def test_a_device_with_chrome_and_every_query_names_it(self):
        fake = FakeAdb(devices=("emulator-5554", "emulator-5554"))
        self.assertIsNone(self.problem("emulator-5554", fake))
        self.assertEqual([serial for serial, arguments in fake.calls if arguments[0] != "devices"],
                         ["emulator-5554", "emulator-5554"])
        self.assertEqual([arguments for serial, arguments in fake.calls if serial is None], [("devices",)])

    def test_no_adb(self):
        self.assertIn("adb not found", webrun.android_chrome_problem(None, "emulator-5554"))


class ChromeFacts(unittest.TestCase):
    def test_version_is_the_first_version_name(self):
        dump = "Packages:\n  Package [com.android.chrome] (abc):\n    versionCode=1 minSdk=29\n    versionName=133.0.6943.137\n" \
               "Hidden system packages:\n    versionName=120.0.1\n"
        with mock.patch.object(webrun, "_adb_text", FakeAdb(dumpsys=dump)):
            self.assertEqual(webrun.android_chrome_version(Path("adb"), "emulator-5554"), "133.0.6943.137")

    def test_deaths_are_chrome_processes_that_were_killed_or_crashed(self):
        log = "\n".join([
            # Chrome's normal turnover of renderers (lines as the emulator's Android 16 writes them): not counted.
            "12-05 22:58:14.458 I/ActivityManager(  749): Process com.android.chrome:sandboxed_process0:"
            "org.chromium.content.app.SandboxedProcessService0:8 (pid 3677) has died: vis BTOP",
            "12-05 22:58:32.832 I/ActivityManager(  749): Killing 4011:com.android.chrome:sandboxed_process0:"
            "org.chromium.content.app.SandboxedProcessService0:10/u0a150i-8990 (adj 0): isolated not needed",
            "12-05 23:01:02.000 I/lowmemorykiller(  301): Kill 'com.android.chrome:privileged_process0' (4300), uid 10123,"
            " oom_score_adj 0 to free 523000kB rss",
            "12-05 23:01:03.000 I/ActivityManager(  612): Process com.google.android.gms (pid 1000) has died: cch",
            "12-05 23:01:04.000 I/chromium( 4100): [INFO:CONSOLE(1)] \"zoom level 2\", source: http://127.0.0.1/",
            "12-05 23:01:05.000 I/cr_ChildProcessConn( 4100): onServiceDisconnected (crash or killed by oom): "
            "pid=4242 renderer",
        ])
        with mock.patch.object(webrun, "_adb_text", FakeAdb(logcat=log)) as fake:
            deaths = webrun.android_chrome_deaths(Path("adb"), "emulator-5554", "1764972000.000")
        self.assertEqual(len(deaths), 2, deaths)
        self.assertIn("Kill 'com.android.chrome", deaths[0])
        self.assertIn("onServiceDisconnected", deaths[1])
        self.assertEqual(fake.calls[-1][1][-2:], ("-T", "1764972000.000"))


class FakePhonePage:
    """A page held upright that turns to landscape once its full-screen button was tapped."""

    def __init__(self, turns: bool = True):
        self.turns = turns
        self.taps = []
        self.page = self

    def tap(self, x, y, hold=0.05):
        self.taps.append((x, y))

    def evaluate(self, expression):
        if "innerWidth" in expression:
            landscape = self.turns and len(self.taps) >= 2
            return {"width": 915 if landscape else 412, "height": 412 if landscape else 784,
                    "fullscreen": len(self.taps) >= 2, "orientation": "landscape-primary" if landscape else "portrait-primary"}
        if "k2c-menu-button" in expression:
            return [391.0, 21.0]
        if "k2c-fullscreen" in expression:
            return [206.0, 282.0] if self.taps else None
        raise AssertionError(expression)


class Landscape(unittest.TestCase):
    def test_menu_then_full_screen_by_touch(self):
        page = FakePhonePage()
        with mock.patch.object(webrun.time, "sleep"):
            done = webrun.landscape_by_touch(page, timeout=1)
        self.assertEqual(page.taps, [(391.0, 21.0), (206.0, 282.0)])
        self.assertEqual((done["before"]["width"], done["after"]["width"]), (412, 915))
        self.assertNotIn("error", done)

    def test_a_page_that_stays_upright_says_so(self):
        page = FakePhonePage(turns=False)
        with mock.patch.object(webrun.time, "sleep"):
            done = webrun.landscape_by_touch(page, timeout=0)
        self.assertIn("still upright", done["error"])


class StartChrome(unittest.TestCase):
    def run_start(self, url):
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Starting: Intent", "")) as run:
            cdp.Browser.start_android_chrome("emulator-5554", Path("adb"), url)
        return run.call_args.args[0]

    def test_the_address_is_one_quoted_word_for_the_device_shell(self):
        command = self.run_start("http://127.0.0.1:8000/?K2C_AUTOSTART=1&K2C_PLAYER_NAME=O'Neil")
        self.assertEqual(command[:4], ["adb", "-s", "emulator-5554", "shell"])
        self.assertEqual(len(command), 5)
        self.assertIn("-d 'http://127.0.0.1:8000/?K2C_AUTOSTART=1&K2C_PLAYER_NAME=O'\\''Neil'", command[4])

    def test_without_an_address_chrome_is_only_brought_forward(self):
        command = self.run_start(None)
        self.assertEqual(command[4], "am start -n com.android.chrome/com.google.android.apps.chrome.Main")

    def test_an_error_from_the_activity_manager_raises(self):
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, "Error: Activity class {com.android.chrome/...} does not exist.", "")):
            with self.assertRaises(ToolError):
                cdp.Browser.start_android_chrome("emulator-5554", Path("adb"), None)


if __name__ == "__main__":
    unittest.main()
