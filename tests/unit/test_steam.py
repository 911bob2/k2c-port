# SPDX-License-Identifier: AGPL-3.0-or-later
import tempfile
import unittest
from pathlib import Path

from k2c import steam, vdf

MANIFEST = '''
"AppState"
{
	"appid"		"701160"
	"name"		"Kingdom Two Crowns"
	"buildid"		"27149263"
	"InstalledDepots"
	{
		"701161"
		{
			"manifest"		"2160126189401634602"
			"size"		"2917354372"
		}
		"228990"
		{
			"manifest"		"1"
			"size"		"0"
		}
		%s
	}
}
'''

DLC_DEPOT = '''"988810"
		{
			"manifest"		"7"
			"size"		"2243000000"
			"dlcappid"		"988810"
		}'''


class VdfParsing(unittest.TestCase):
    def test_nested_objects_and_escapes(self):
        data = vdf.loads('"a" { "b" "c\\\\d" "e" { "f" "g" } } // trailing comment')
        self.assertEqual(data, {"a": {"b": "c\\d", "e": {"f": "g"}}})

    def test_unbalanced_input_is_an_error(self):
        for text in ('"a" {', '}', '"a"', '"a" { "b" }'):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    vdf.loads(text)


class SteamCopyDetection(unittest.TestCase):
    def make_library(self, root: Path, dlc: bool, with_mac_depot: bool = True) -> None:
        apps = root / "steamapps"
        (apps / "common" / "Kingdom Two Crowns" / "KingdomTwoCrowns_Data").mkdir(parents=True)
        (apps / "common" / "Kingdom Two Crowns" / "KingdomTwoCrowns.exe").write_bytes(b"")
        (apps / f"appmanifest_{steam.APP_ID}.acf").write_text(MANIFEST % (DLC_DEPOT if dlc else ""), encoding="utf-8")
        if with_mac_depot:
            managed = (apps / "content" / f"app_{steam.APP_ID}" / f"depot_{steam.DEPOT_MACOS}"
                       / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data" / "Managed")
            managed.mkdir(parents=True)

    def test_base_game_only_owns_no_dlc(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_library(Path(tmp), dlc=False)
            copy = steam.find_copy([Path(tmp)], include_default=False)
            self.assertIsNotNone(copy)
            self.assertEqual(copy.build_id, "27149263")
            self.assertEqual(copy.owned_dlc_app_ids, [])
            self.assertTrue(str(copy.windows_data).endswith("KingdomTwoCrowns_Data"))
            self.assertIsNotNone(copy.macos_managed)

    def test_installed_dlc_depot_counts_as_owned(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_library(Path(tmp), dlc=True)
            copy = steam.find_copy([Path(tmp)], include_default=False)
            self.assertEqual(copy.owned_dlc_app_ids, [988810])

    def test_shared_and_base_depots_are_never_dlc(self):
        copy = steam.SteamCopy(library=Path("."), installed_depots={
            steam.DEPOT_WINDOWS: {"dlcappid": "1"}, 228990: {"dlcappid": "2"}, 5: {"manifest": "x"}})
        self.assertEqual(copy.owned_dlc_app_ids, [])

    def test_missing_macos_depot_is_reported_as_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_library(Path(tmp), dlc=False, with_mac_depot=False)
            copy = steam.find_copy([Path(tmp)], include_default=False)
            self.assertIsNone(copy.macos_app)
            self.assertIsNone(copy.macos_managed)


if __name__ == "__main__":
    unittest.main()
