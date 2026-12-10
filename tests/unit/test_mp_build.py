# SPDX-License-Identifier: AGPL-3.0-or-later
"""Multiplayer build inputs: the relay address and the game version that go into the mod
(k2c/mod.py net_properties, `k2c build --relay`) and the compatibility tag they produce."""
import re
import unittest
from pathlib import Path
from unittest import mock

from k2c import layout
from k2c import build, mod
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]
TAG = re.compile(r"[0-9A-Za-z._+-]{1,32}/p\d+/m\d+")


class NetProperties(unittest.TestCase):
    def test_nothing_is_baked_in_without_values(self):
        self.assertIsNone(mod.net_properties(None, None, None))
        self.assertEqual(mod.net_properties({"K2CModVersion": "x"}, None, None), {"K2CModVersion": "x"})

    def test_relay_url(self):
        self.assertEqual(mod.net_properties(None, "wss://relay.example.org/k2c", None),
                         {"K2CRelayUrl": "wss://relay.example.org/k2c"})
        self.assertEqual(mod.net_properties(None, "ws://127.0.0.1:8080/", None)["K2CRelayUrl"], "ws://127.0.0.1:8080/")
        for bad in ("http://relay.example.org/", "relay.example.org", "ws://a b/", "ws://x/;rm", "ws://x/$(y)"):
            with self.subTest(bad=bad), self.assertRaises(ToolError):
                mod.net_properties(None, bad, None)

    def test_game_version(self):
        self.assertEqual(mod.net_properties(None, None, "2.5.0"), {"K2CGameVersion": "2.5.0"})
        for bad in ("", "2.5.0 beta", "2.4/7", "x" * 33):
            with self.subTest(bad=bad), self.assertRaises(ToolError):
                mod.net_properties(None, None, bad)

    def test_the_tag_format_a_baked_version_gives(self):
        # RelayProtocol.NetTag keeps printable characters except '/', so every version that
        # net_properties accepts yields a tag of this shape (tests/unit/net pins NetTag itself).
        for version in ("2.5.0", "2.5.0-b1", "1.0+x"):
            self.assertRegex(f"{version}/p9/m1", TAG)

    def test_csproj_turns_the_properties_into_assembly_metadata(self):
        text = (layout.MOD / "K2C.Mod" / "K2C.Mod.csproj").read_text(encoding="utf-8")
        self.assertIn('<AssemblyMetadata Include="K2C.GameVersion" Value="$(K2CGameVersion)" />', text)
        self.assertIn('<AssemblyMetadata Include="K2C.RelayUrl" Value="$(K2CRelayUrl)" />', text)
        env = (layout.MOD / "K2C.Mod" / "ModEnv.cs").read_text(encoding="utf-8")
        self.assertIn('Metadata("K2C.GameVersion")', env)


class BuildRelayOption(unittest.TestCase):
    def run_main(self, *argv):
        with mock.patch.object(build, "ensure_python_packages"), mock.patch.object(build, "build") as run:
            self.assertEqual(build.main(list(argv)), 0)
        return run.call_args.kwargs

    def test_relay_option_reaches_the_build(self):
        self.assertEqual(self.run_main("--relay", "wss://relay.example.org/")["relay"], "wss://relay.example.org/")

    def test_no_option_bakes_nothing(self):
        self.assertIsNone(self.run_main()["relay"])


if __name__ == "__main__":
    unittest.main()
