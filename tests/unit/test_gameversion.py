# SPDX-License-Identifier: AGPL-3.0-or-later
"""The game's version is read from the constant in its assembly; the Info.plist is the fallback.

The reader is tried on an assembly of this repository (the network test program, which holds the
mod's ``RelayProtocol`` constants), since no file of the game is in the tree. Needs the .NET SDK
for that part; skips it without."""
import plistlib
import shutil
import tempfile
import unittest
from pathlib import Path

from k2c import gameversion
from tests.unit.test_net_framing import build_net_tests


def plist(folder: Path, version: str) -> Path:
    path = folder / "Info.plist"
    path.write_bytes(plistlib.dumps({"CFBundleShortVersionString": version}))
    return path


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class ConstantsOfAnAssembly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.assembly = build_net_tests().read_bytes()

    def test_string_constants_are_read(self):
        self.assertEqual(gameversion.constant_string(self.assembly, "RelayProtocol", "App"), "k2c")
        self.assertEqual(gameversion.constant_string(self.assembly, "RelayProtocol", "CodeAlphabet"),
                         "23456789ACDEFHJKMNPQRTVWXY")
        # A nested type is found by its own name, and a field of the same name elsewhere is not taken.
        self.assertEqual(gameversion.constant_string(self.assembly, "Errors", "RoomFull"), "room_full")

    def test_what_is_not_there_is_none(self):
        self.assertIsNone(gameversion.constant_string(self.assembly, "RelayProtocol", "NoSuchField"))
        self.assertIsNone(gameversion.constant_string(self.assembly, "NoSuchType", "App"))
        self.assertIsNone(gameversion.constant_string(self.assembly, "RelayProtocol", "MaxPayload"))   # a number, not a string

    def test_a_copy_takes_the_assemblys_constant_before_the_plist(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "Game.app" / "Contents" / "Resources" / "Data"
            (data / "Managed").mkdir(parents=True)
            plist(data.parent.parent, "1.0.0")
            self.assertEqual(gameversion.of_data(data), "1.0.0")            # no assembly: the plist
            (data / "Managed" / gameversion.ASSEMBLY).write_bytes(self.assembly)
            self.assertEqual(gameversion.of_data(data), "1.0.0")            # an assembly without the constant
            real_type, real_field = gameversion.TYPE, gameversion.FIELD
            gameversion.TYPE, gameversion.FIELD = "RelayProtocol", "App"
            try:
                self.assertEqual(gameversion.of_data(data), "k2c")          # the constant wins
            finally:
                gameversion.TYPE, gameversion.FIELD = real_type, real_field


class DamagedFiles(unittest.TestCase):
    def test_other_files_are_refused_not_misread(self):
        for data in (b"", b"MZ", b"MZ" + b"\0" * 300, b"not an assembly at all" * 40):
            with self.assertRaises(gameversion.NotAnAssembly):
                gameversion.constant_string(data, "BuildInfo", "version")

    def test_a_copy_with_a_damaged_assembly_falls_back_to_the_plist(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "Game.app" / "Contents" / "Resources" / "Data"
            (data / "Managed").mkdir(parents=True)
            (data / "Managed" / gameversion.ASSEMBLY).write_bytes(b"MZ" + b"\0" * 300)
            self.assertIsNone(gameversion.of_data(data))
            plist(data.parent.parent, "3.2.1")
            self.assertEqual(gameversion.of_data(data), "3.2.1")
            plist(data.parent.parent, "")
            self.assertIsNone(gameversion.of_data(data))


if __name__ == "__main__":
    unittest.main()
