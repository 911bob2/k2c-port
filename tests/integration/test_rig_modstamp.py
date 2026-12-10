# SPDX-License-Identifier: AGPL-3.0-or-later
"""A prebuilt mod stamped by port/phone-patch is the mod a PC build compiles with the same values.

The phone patcher does not compile the mod: it takes the bundle's prebuilt ``K2C.Mod.dll`` and
writes the per-player build values into its assembly metadata (``k2c-phonepatch stamp``). This
test compiles the mod twice from the same sources against the user's game copy (the same
reference assemblies the rig uses): once with every build value empty, once with the values a
patcher would give (DLC list, relay, game version, release file, patch and protocol version).
It stamps the first with those values and compares the two with ``k2c-phonepatch dump`` (types,
members, code, attributes; not the module id). It also checks that the stamp tool refuses to
give the mod another co-op protocol number than the one it was built with.

Needs the .NET SDK, the game's macOS depot and the Unity editor (like the rig); runs through
``python -m k2c test rig`` (K2C_RUN_RIG=1). No game instance is started.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

from k2c import layout
from tests.integration.test_rig import RUN, _prerequisites

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "work" / "modstamp-test"
PROJECT = layout.PHONE_PATCH / "K2C.PhonePatch" / "K2C.PhonePatch.csproj"

VALUES = {
    "K2C.OwnedDlc": "1708680+2736340",
    "K2C.RelayUrl": "wss://relay.example.org",
    "K2C.GameVersion": "2.5.0",
    "K2C.ReleaseUrl": "https://example.org/k2c/release.json",
}


def _run(cmd: list[str], what: str) -> str:
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        raise AssertionError(f"{what} failed:\n{(proc.stdout + proc.stderr)[-3000:]}")
    return proc.stdout + proc.stderr


@unittest.skipUnless(RUN, "needs the game copy; run with `python -m k2c test rig`")
class StampedModEqualsCompiledMod(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import mod as k2c_mod, version
        from k2c.steam import find_copy
        from k2c.unity import UnityEditor, data_unity_version

        copy = find_copy()
        editor = UnityEditor.locate(data_unity_version(copy.macos_data))
        engine = k2c_mod.windows_mono_player(editor) / "Data" / "Managed"
        shutil.rmtree(WORK, ignore_errors=True)
        WORK.mkdir(parents=True)
        cls.values = dict(VALUES, **{"K2C.ModVersion": version.PATCH_VERSION,
                                     "K2C.ProtocolVersion": str(version.PROTOCOL_VERSION)})
        with k2c_mod.one_build_at_a_time(k2c_mod.WORK):
            patcher = k2c_mod.build_patcher(k2c_mod.WORK)
            refs = k2c_mod.write_references(patcher, copy.macos_managed, engine, k2c_mod.WORK / "ref")
            # Every value empty: the form of a bundle's prebuilt mod before a player's values.
            cls.blank = k2c_mod.build_mod(refs, engine, [], WORK / "blank", intermediate=WORK / "obj-blank",
                                          extra_properties={"K2CRelayUrl": "", "K2CGameVersion": "",
                                                            "K2CReleaseUrl": "", "K2CProtocolVersion": ""})
            cls.compiled = k2c_mod.build_mod(refs, engine, [1708680, 2736340], WORK / "compiled",
                                             intermediate=WORK / "obj-compiled",
                                             extra_properties={"K2CRelayUrl": VALUES["K2C.RelayUrl"],
                                                               "K2CGameVersion": VALUES["K2C.GameVersion"],
                                                               "K2CReleaseUrl": VALUES["K2C.ReleaseUrl"]})
        _run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(WORK / "tool")],
             "building k2c-phonepatch")
        cls.tool = WORK / "tool" / "k2c-phonepatch.dll"
        cls.stamped = WORK / "stamped" / "K2C.Mod.dll"
        sets = [argument for key, value in cls.values.items() for argument in ("--set", f"{key}={value}")]
        cls.stamp_output = _run(["dotnet", str(cls.tool), "stamp", "--in", str(cls.blank), "--out", str(cls.stamped), *sets],
                                "stamping the blank mod")
        for name, path in (("compiled", cls.compiled), ("stamped", cls.stamped)):
            _run(["dotnet", str(cls.tool), "dump", "--in", str(path), "--out", str(WORK / f"{name}.txt")], f"dumping the {name} mod")
        cls.dumps = {name: (WORK / f"{name}.txt").read_text(encoding="utf-8") for name in ("compiled", "stamped")}
        other = str(version.PROTOCOL_VERSION + 1)
        cls.refusal = subprocess.run(["dotnet", str(cls.tool), "stamp", "--in", str(cls.compiled), "--out",
                                      str(WORK / "refused" / "K2C.Mod.dll"), "--set", f"K2C.ProtocolVersion={other}"],
                                     cwd=ROOT, capture_output=True, text=True, timeout=300)

    @classmethod
    def tearDownClass(cls):
        if os.environ.get("K2C_KEEP_TEST_WORK") != "1":
            shutil.rmtree(WORK, ignore_errors=True)

    def test_the_stamped_mod_equals_the_compiled_one(self):
        compiled, stamped = self.dumps["compiled"].splitlines(), self.dumps["stamped"].splitlines()
        differing = [(a, b) for a, b in zip(compiled, stamped) if a != b][:10]
        self.assertEqual(len(compiled), len(stamped), "the listings differ in length")
        self.assertEqual(differing, [], "lines that differ (compiled, stamped)")
        self.assertGreater(len(compiled), 10000, "a listing of the whole mod")

    def test_every_build_value_is_in_the_listing(self):
        for key, value in self.values.items():
            self.assertIn(value, self.dumps["stamped"], key)

    def test_another_protocol_number_is_refused(self):
        self.assertNotEqual(self.refusal.returncode, 0, self.refusal.stdout + self.refusal.stderr)
        self.assertIn("co-op protocol", self.refusal.stdout + self.refusal.stderr)


if __name__ == "__main__":
    unittest.main()
