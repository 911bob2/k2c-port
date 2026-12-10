# SPDX-License-Identifier: AGPL-3.0-or-later
"""The emulator helpers of k2c/device.py that work without a device."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import device

CONFIG = """PlayStore.enabled=no
hw.gltransport=pipe
hw.gltransport.asg.dataRingSize=32768
 hw.gpu.mode = host
"""


class FakeEmulator:
    def __init__(self, answer: str):
        self.answer = answer

    def adb(self, *arguments, check=True, **_):
        assert arguments == ("emu", "avd", "name")
        return self.answer


class AvdSettings(unittest.TestCase):
    def test_a_setting_is_read_by_its_exact_name(self):
        self.assertEqual(device.avd_setting(CONFIG, "hw.gltransport"), "pipe")
        self.assertEqual(device.avd_setting(CONFIG, "hw.gpu.mode"), "host")
        self.assertIsNone(device.avd_setting(CONFIG, "hw.gltransport.asg"))

    def test_the_slow_gl_transport_is_pointed_out(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": home}):
            folder = Path(home) / "slow.avd"
            folder.mkdir()
            (folder / "config.ini").write_text(CONFIG, encoding="utf-8")
            note = device.slow_gl_transport_note("slow")
            self.assertIn("hw.gltransport=asg", note)
            self.assertIn(str(folder / "config.ini"), note)
            (folder / "config.ini").write_text(CONFIG.replace("=pipe", "=asg"), encoding="utf-8")
            self.assertIsNone(device.slow_gl_transport_note("slow"))
            self.assertIsNone(device.slow_gl_transport_note("no-such-avd"))

    def test_a_running_emulator_names_its_avd(self):
        self.assertEqual(device.running_avd(FakeEmulator("test_avd\r\nOK\r\n")), "test_avd")
        self.assertIsNone(device.running_avd(FakeEmulator("KO: unknown command\r\n")))
        self.assertIsNone(device.running_avd(FakeEmulator("OK\r\n")))
        self.assertIsNone(device.running_avd(FakeEmulator("")))


ANR_LAYOUT = ('<node text="System UI isn\'t responding" resource-id="android:id/alertTitle" bounds="[591,386][1939,445]" />'
              '<node text="Close app" resource-id="android:id/aerr_close" bounds="[528,487][2003,613]" />'
              '<node text="Wait" resource-id="android:id/aerr_wait" bounds="[528,613][2003,739]" />')


class DialogDevice(device.Device):
    """A device whose shell answers from a script and records what it was asked."""

    def __init__(self, focus: str, layout: str = ANR_LAYOUT):
        super().__init__(sdk=None, serial="fake")
        self.focus, self.layout, self.asked = focus, layout, []

    GAME = "  mCurrentFocus=Window{2 u0 org.k2c.port/org.k2c.port.PortActivity}\n"

    def shell(self, command: str, **_) -> str:
        self.asked.append(command)
        if "mCurrentFocus" in command:
            return self.focus
        if command.startswith("cat "):
            return self.layout
        if command.startswith("input tap"):
            self.focus = self.GAME          # the answered dialog goes, the game is in front again
        return ""


class ForeignDialogs(unittest.TestCase):
    ANR = "  mCurrentFocus=Window{239ca4d u0 Application Not Responding: com.android.systemui}\n"

    def test_another_app_s_dialog_is_answered_with_wait_and_noted(self):
        dev = DialogDevice(self.ANR)
        self.assertEqual(dev.not_responding(), "com.android.systemui")
        self.assertEqual(dev.wait_out_foreign_dialog("org.k2c.port"), "com.android.systemui")
        self.assertIn("input tap 1265 676", dev.asked)
        self.assertEqual(dev.dialogs, ["com.android.systemui"])
        self.assertEqual(dev.asked[-1], "dumpsys window | grep mCurrentFocus", "it looks again after the tap")
        self.assertIsNone(dev.not_responding())

    def test_a_dialog_that_stays_is_waited_for_a_few_seconds_only(self):
        from unittest import mock
        dev = DialogDevice(self.ANR)
        dev.GAME = self.ANR                 # the tap changes nothing
        with mock.patch.object(device.time, "sleep") as sleep:
            self.assertEqual(dev.wait_out_foreign_dialog("org.k2c.port"), "com.android.systemui")
        self.assertEqual(sleep.call_count, 10)

    def test_a_dialog_about_the_port_itself_is_left_as_a_finding(self):
        dev = DialogDevice("  mCurrentFocus=Window{1 u0 Application Not Responding: org.k2c.port}\n")
        self.assertIsNone(dev.wait_out_foreign_dialog("org.k2c.port"))
        self.assertFalse(any(command.startswith("input tap") for command in dev.asked))
        self.assertEqual(dev.dialogs, [])

    def test_no_dialog_no_tap(self):
        dev = DialogDevice("  mCurrentFocus=Window{2 u0 org.k2c.port/org.k2c.port.PortActivity}\n")
        self.assertIsNone(dev.not_responding())
        self.assertIsNone(dev.wait_out_foreign_dialog())
        self.assertEqual(set(dev.asked), {"dumpsys window | grep mCurrentFocus"})

    def test_a_dialog_without_a_wait_button_is_not_tapped_blindly(self):
        dev = DialogDevice(self.ANR, layout='<node text="Close app" resource-id="android:id/aerr_close" bounds="[0,0][10,10]" />')
        self.assertIsNone(dev.wait_out_foreign_dialog())
        self.assertEqual(dev.dialogs, [])


if __name__ == "__main__":
    unittest.main()
