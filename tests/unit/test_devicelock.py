# SPDX-License-Identifier: AGPL-3.0-or-later
"""One test run per device at a time (k2c/devicelock.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import devicelock
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]


class OneRunPerDevice(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = folder.name
        patch = mock.patch.dict(os.environ, {"K2C_HOME": self.home})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(devicelock.HELD, None)

    def other_run(self, serial, wait_seconds=0, held=None):
        """A second test run (its own process) asking for the device; how it ended and what it said."""
        code = ("import sys\n"
                "from k2c import devicelock\n"
                "from k2c.androidsdk import ToolError\n"
                "try:\n"
                f"    with devicelock.one_run_at_a_time({serial!r}, 'the other run', wait_seconds={wait_seconds}):\n"
                "        print('got it')\n"
                "except ToolError as error:\n"
                "    print('refused:', error)\n")
        env = dict(os.environ, K2C_HOME=self.home)
        env.pop(devicelock.HELD, None)
        if held:
            env[devicelock.HELD] = held
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        return done.stdout.strip() + done.stderr.strip()

    def test_a_free_device_is_taken_and_given_back(self):
        with devicelock.one_run_at_a_time("emulator-0000", "a soak"):
            self.assertIn("a soak, from ", devicelock.holder("emulator-0000"))
            self.assertEqual(os.environ[devicelock.HELD], "emulator-0000")
        self.assertNotIn(devicelock.HELD, os.environ)
        self.assertEqual(devicelock.holder("emulator-0000"), "")
        self.assertEqual(self.other_run("emulator-0000"), "got it")

    def test_a_second_run_is_kept_off_and_told_who_has_it(self):
        with devicelock.one_run_at_a_time("emulator-0000", "a 30-minute soak"):
            said = self.other_run("emulator-0000")
        self.assertIn("refused: emulator-0000 has been in use by another test run", said)
        self.assertIn("a 30-minute soak, from ", said)
        self.assertIn("K2C_DEVICE picks another device", said)

    def test_another_device_is_free(self):
        with devicelock.one_run_at_a_time("emulator-0000"):
            self.assertEqual(self.other_run("PHONE0001"), "got it")

    def test_a_process_started_by_the_holder_passes(self):
        with devicelock.one_run_at_a_time("emulator-0000"):
            self.assertEqual(self.other_run("emulator-0000", held=os.environ[devicelock.HELD]), "got it")

    def test_the_holder_itself_may_ask_again(self):
        with devicelock.one_run_at_a_time("emulator-0000"):
            with devicelock.one_run_at_a_time("emulator-0000"):
                pass
            self.assertEqual(os.environ[devicelock.HELD], "emulator-0000", "the inner block gives nothing back")
            self.assertIn("refused", self.other_run("emulator-0000"))

    def test_a_serial_with_odd_characters_makes_a_plain_file_name(self):
        self.assertEqual(devicelock.lock_path("192.168.1.20:5555").name, "device-192.168.1.20_5555.lock")

    def test_two_devices_held_at_once(self):
        with devicelock.one_run_at_a_time("a"), devicelock.one_run_at_a_time("b"):
            self.assertEqual(os.environ[devicelock.HELD], "a,b")
        self.assertNotIn(devicelock.HELD, os.environ)


class ThePickedDevice(unittest.TestCase):
    def test_no_device_nothing_to_hold(self):
        with mock.patch("k2c.device.Device.pick", side_effect=ToolError("no device connected")):
            with devicelock.the_picked_device("bench") as serial:
                self.assertIsNone(serial)

    def test_the_device_that_would_be_picked_is_held(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"K2C_HOME": home}), \
                mock.patch("k2c.device.Device.pick", return_value=mock.Mock(serial="emulator-0000")):
            os.environ.pop(devicelock.HELD, None)
            with devicelock.the_picked_device("bench") as serial:
                self.assertEqual(serial, "emulator-0000")
                self.assertIn("bench, from ", devicelock.holder("emulator-0000"))


if __name__ == "__main__":
    unittest.main()
