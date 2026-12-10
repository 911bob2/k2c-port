# SPDX-License-Identifier: AGPL-3.0-or-later
"""Desktop rig: the direct path's native library inside the game process (experiment E3).

The patched game on Unity's Windows Mono player loads ``k2c_rtc.dll`` from the rig's
``KingdomTwoCrowns_Data/Plugins/x86_64/`` (``k2c/rig.py`` puts it there) through the mod's binding
(``port/native/rtc/cs/RtcNative.cs``), opens a data channel to the PC's side (``tests/rtc``, mode
``remote``) through the automation commands ``rtc_*`` and echoes 10 MiB, once with the PC
offering and once with the game offering. Loopback only, no STUN server.

Skips when the library has not been built (``python -m k2c rtc build --target windows-x64``) or
the rig's prerequisites are missing. Runs only through ``python -m k2c test rig``. The report goes
to ``work/reports/rig-rtc.json``.
"""
import json
import os
import unittest
from pathlib import Path

RUN = os.environ.get("K2C_RUN_RIG") == "1"
ROOT = Path(__file__).resolve().parents[2]
MIB = 10


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test rig`")
class RigRtc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from k2c import rig, rtc
        from tests.integration.test_rig import _prerequisites
        if rtc.built_library("windows-x64") is None:
            raise unittest.SkipTest("k2c_rtc.dll has not been built (python -m k2c rtc build --target windows-x64)")
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.rig = rig.build_rig("macos")
        cls.plugin = cls.rig.data / "Plugins" / "x86_64" / "k2c_rtc.dll"
        cls.instance = rig.launch(cls.rig, "test-rtc", automation=True)
        cls.game = None
        cls.reports = {}
        try:
            cls.game = cls.instance.client(timeout=120)
            cls.boot = cls.game.events[0]
            for pc_role in ("offer", "answer"):
                cls.reports[pc_role] = rtc.echo_with_game(cls.game, pc_role=pc_role, mib=MIB, bind="127.0.0.1",
                                                          cpu_window=5.0 if pc_role == "offer" else 0.0,
                                                          say=lambda *_: None)
            cls.log = cls.instance.read_log()
        finally:
            out = ROOT / "work" / "reports" / "rig-rtc.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(cls.reports, indent=2) + "\n", encoding="utf-8")
            if cls.game is not None:
                cls.game.close()
            cls.instance.kill()

    def test_the_rig_carries_the_library(self):
        self.assertTrue(self.plugin.is_file(), self.plugin)

    def _check(self, pc_role: str):
        report = self.reports[pc_role]
        self.assertTrue(report["passed"], json.dumps({k: report.get(k) for k in ("error", "lines", "status_at_failure")})[:3000])
        status = report["status"]
        self.assertTrue(status["loaded"])
        self.assertEqual(status["abi"], 1)
        self.assertEqual(status["bytes_in"], MIB * 1024 * 1024)
        self.assertEqual(status["bytes_out"], MIB * 1024 * 1024)
        self.assertEqual(status["errors"], [])
        self.assertEqual(report["closed_status"]["closed_code"], 3)  # local
        self.assertTrue(any(line.startswith("ok remote-echo") for line in report["lines"]), report["lines"])

    def test_echo_with_the_pc_offering(self):
        self._check("offer")

    def test_echo_with_the_game_offering(self):
        self._check("answer")

    def test_no_loader_errors_in_the_log(self):
        for marker in ("DllNotFoundException", "EntryPointNotFoundException", "rtc: the native library did not load"):
            self.assertNotIn(marker, self.log)


if __name__ == "__main__":
    unittest.main()
