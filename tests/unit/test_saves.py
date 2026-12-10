# SPDX-License-Identifier: AGPL-3.0-or-later
"""The save archive format (k2c/saves.py), on synthetic save files."""
import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c import saves
from k2c.saves import SaveError


def global_save(version: int = 16, campaigns: int = 1, compress: bool = True, marker: str = "") -> bytes:
    body = json.dumps({"serializedSaveDataVersion": version, "campaigns": [{"n": i} for i in range(campaigns)],
                       "marker": marker}).encode("utf-8")
    return gzip.compress(body) if compress else body


def archive_bytes(entries: dict[str, bytes]) -> io.BytesIO:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, raw in entries.items():
            archive.writestr(name, raw)
    out.seek(0)
    return out


def manifest_for(files: dict[str, bytes], **changes) -> bytes:
    manifest = {"format": saves.FORMAT, "origin": "test", "files": [
        {"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in files.items()]}
    manifest.update(changes)
    return json.dumps(manifest).encode("utf-8")


class SaveNames(unittest.TestCase):
    def test_the_games_save_files_are_recognised(self):
        for name in ("global-v35", "demo-global-v35", "island-v35-c0-l2", "island-v35-ch12-l0", "global-v36"):
            self.assertTrue(saves.is_save_name(name), name)

    def test_everything_else_is_not(self):
        for name in ("global-v35-temp", "purchaseStatuses.data", "../global-v35", "Release/global-v35", "global-v",
                     "prefs.json", "", "global-v35\n", "island-v35-c0"):
            self.assertFalse(saves.is_save_name(name), repr(name))


class InspectFile(unittest.TestCase):
    def test_a_compressed_global_save_is_described(self):
        raw = global_save(version=12, campaigns=3)
        described = saves.inspect_file("global-v35", raw)
        self.assertEqual((described["save_version"], described["campaigns"], described["compressed"]), (12, 3, True))
        self.assertEqual(described["sha256"], hashlib.sha256(raw).hexdigest())

    def test_an_uncompressed_save_is_accepted_like_the_game_does(self):
        self.assertFalse(saves.inspect_file("global-v35", global_save(compress=False))["compressed"])

    def test_a_missing_version_counts_as_zero(self):
        raw = gzip.compress(json.dumps({"campaigns": []}).encode())
        self.assertEqual(saves.inspect_file("global-v35", raw)["save_version"], 0)

    def test_a_save_from_a_newer_game_is_refused(self):
        with self.assertRaisesRegex(SaveError, "newer game version"):
            saves.inspect_file("global-v35", global_save(version=saves.MAX_SAVE_VERSION + 1))

    def test_garbage_is_refused(self):
        for raw in (b"", b"not json", b"\x1f\x8bbroken", gzip.compress(b"[1, 2]"), gzip.compress(b"\xff\xfe")):
            with self.assertRaises(SaveError, msg=repr(raw)):
                saves.inspect_file("global-v35", raw)

    def test_a_foreign_file_name_is_refused(self):
        with self.assertRaisesRegex(SaveError, "not one of the game's save files"):
            saves.inspect_file("libmain.so", global_save())


class CheatMark(unittest.TestCase):
    """The cheat console's mark (docs/port/debug-console.md) is part of the campaign and shown by ``saves info``."""

    @staticmethod
    def save_with(campaigns: list, challenges: list | None = None) -> bytes:
        return gzip.compress(json.dumps({"serializedSaveDataVersion": 16, "campaigns": campaigns,
                                         "challenges": challenges or []}).encode("utf-8"))

    def test_marked_campaigns_and_challenges_are_listed(self):
        raw = self.save_with([{"shownOracleHints": ["oracle_hint_3"]}, {"shownOracleHints": ["a", saves.CHEAT_MARK]}, {}],
                             [{"challengeId": 7, "shownOracleHints": [saves.CHEAT_MARK]}, {"challengeId": 8}])
        described = saves.inspect_file("global-v35", raw)
        self.assertEqual(described["cheated_campaigns"], [1])
        self.assertEqual(described["cheated_challenges"], [7])

    def test_an_unmarked_save_lists_nothing(self):
        described = saves.inspect_file("global-v35", global_save())
        self.assertEqual((described["cheated_campaigns"], described["cheated_challenges"]), ([], []))

    def test_odd_shapes_are_not_marks(self):
        raw = self.save_with([{"shownOracleHints": saves.CHEAT_MARK}, {"shownOracleHints": None}, [saves.CHEAT_MARK],
                              {"other": [saves.CHEAT_MARK]}])
        self.assertEqual(saves.inspect_file("global-v35", raw)["cheated_campaigns"], [])

    def test_the_mark_travels_through_an_archive_and_info_names_it(self):
        raw = self.save_with([{"shownOracleHints": [saves.CHEAT_MARK]}])
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "Release"
            source.mkdir()
            (source / "global-v35").write_bytes(raw)
            archive = Path(tmp) / "marked.k2csave"
            saves.pack(source, archive)
            target = Path(tmp) / "other" / "Release"
            saves.unpack(archive, target)
            self.assertEqual((target / "global-v35").read_bytes(), raw)
            out, err = io.StringIO(), io.StringIO()
            from contextlib import redirect_stderr, redirect_stdout
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(saves.main(["info", str(archive)]), 0)
            info = json.loads(out.getvalue())
            self.assertEqual(info["cheated"], ["global-v35: campaign slot 0"])
            self.assertEqual(info["files"][0]["cheated_campaigns"], [0])
            self.assertIn("marked as cheated", err.getvalue())


class Archives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.files = {"global-v35": global_save(marker="one"), "island-v35-c0-l1": gzip.compress(b'{"island": 1}')}

    def release(self, name: str, files: dict[str, bytes]) -> Path:
        folder = self.dir / name / "Release"
        folder.mkdir(parents=True)
        for file_name, raw in files.items():
            (folder / file_name).write_bytes(raw)
        return folder

    def test_pack_then_unpack_gives_the_same_bytes(self):
        source = self.release("pc", {**self.files, "global-v35-temp": b"x", "purchaseStatuses.data": b"y"})
        archive = self.dir / "out" / "saves.k2csave"
        manifest = saves.pack(source, archive, origin="pc", game_version="2.5.0", port_version="0.1.0")
        self.assertEqual([item["name"] for item in manifest["files"]], sorted(self.files))
        target = self.dir / "phone" / "Release"
        result = saves.unpack(archive, target)
        self.assertEqual(result["installed"], sorted(self.files))
        self.assertIsNone(result["backup"])
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, self.files)

    def test_unpack_keeps_the_previous_saves_as_one_backup(self):
        archive = self.dir / "saves.k2csave"
        saves.write_archive(self.files, archive, origin="test")
        old = {"global-v35": global_save(marker="old"), "island-v35-c1-l0": gzip.compress(b'{"old": true}')}
        target = self.release("phone", {**old, "purchaseStatuses.data": b"keep me"})
        backup = Path(saves.unpack(archive, target)["backup"])
        self.assertEqual(backup, target.with_name("Release.backup"))
        self.assertEqual({path.name: path.read_bytes() for path in backup.iterdir()}, old)
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()},
                         {**self.files, "purchaseStatuses.data": b"keep me"})
        # A second import replaces the backup rather than piling up.
        saves.unpack(archive, target)
        self.assertEqual({path.name for path in backup.iterdir()}, set(self.files))

    def test_the_archive_layout_is_the_documented_one(self):
        archive = self.dir / "saves.k2csave"
        saves.write_archive(self.files, archive, origin="test")
        with zipfile.ZipFile(archive) as opened:
            self.assertEqual(sorted(opened.namelist()),
                             sorted([saves.MANIFEST] + [f"Release/{name}" for name in self.files]))
            self.assertEqual(json.loads(opened.read(saves.MANIFEST))["format"], 1)
            self.assertEqual(opened.read("Release/global-v35"), self.files["global-v35"])

    def test_an_archive_without_a_global_save_cannot_be_written(self):
        with self.assertRaisesRegex(SaveError, "there is no global-v35"):
            saves.write_archive({"island-v35-c0-l1": gzip.compress(b"{}")}, self.dir / "x.k2csave", origin="test")

    def test_an_empty_folder_cannot_be_packed(self):
        with self.assertRaisesRegex(SaveError, "no save files"):
            saves.pack(self.release("empty", {"notes.txt": b"x"}), self.dir / "x.k2csave")

    def refused(self, entries: dict[str, bytes], reason: str):
        with self.assertRaisesRegex(SaveError, reason):
            saves.read_archive(archive_bytes(entries))

    def test_bad_archives_are_refused(self):
        good = {"global-v35": global_save()}
        self.refused({"Release/global-v35": good["global-v35"]}, "no k2c-save.json")
        self.refused({saves.MANIFEST: manifest_for(good, format=2), "Release/global-v35": good["global-v35"]},
                     "unsupported archive format")
        self.refused({saves.MANIFEST: manifest_for(good)}, "do not match its manifest")
        self.refused({saves.MANIFEST: manifest_for(good), "Release/global-v35": good["global-v35"],
                      "Release/extra.bin": b"x"}, "do not match its manifest")
        self.refused({saves.MANIFEST: manifest_for(good), "Release/global-v35": global_save(marker="swapped")},
                     "does not match its checksum")
        self.refused({saves.MANIFEST: b"{", "Release/global-v35": good["global-v35"]}, "not readable")
        too_new = {"global-v35": global_save(version=99)}
        self.refused({saves.MANIFEST: manifest_for(too_new), "Release/global-v35": too_new["global-v35"]},
                     "newer game version")
        only_island = {"island-v35-c0-l1": gzip.compress(b"{}")}
        self.refused({saves.MANIFEST: manifest_for(only_island),
                      "Release/island-v35-c0-l1": only_island["island-v35-c0-l1"]}, "there is no global-v35")

    def test_names_that_would_leave_the_save_folder_are_refused(self):
        raw = global_save()
        for name in ("../global-v35", "/sdcard/global-v35", "sub/global-v35", "global-v35/../../x", "libil2cpp.so"):
            manifest = json.dumps({"format": 1, "files": [
                {"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}]}).encode()
            self.refused({saves.MANIFEST: manifest, f"Release/{name}": raw}, "not one of the game's save files")

    def test_something_that_is_not_a_zip_is_refused(self):
        with self.assertRaisesRegex(SaveError, "not a save archive"):
            saves.read_archive(io.BytesIO(b"hello"))

    def test_install_checks_before_it_touches_anything(self):
        target = self.release("phone", {"global-v35": global_save(marker="mine")})
        with self.assertRaises(SaveError):
            saves.install({"global-v35": global_save(marker="new"), "evil.sh": b"#!"}, target)
        self.assertEqual((target / "global-v35").read_bytes(), global_save(marker="mine"))
        self.assertFalse(target.with_name("Release.backup").exists())


class FakeDevice:
    """Records what the tools ask of a device; the app's answer comes from ``answer``."""

    def __init__(self, gate: str = "", answer=None):
        self.gate, self.answer = gate, answer
        self.shells: list[str] = []
        self.gate_at_start: str | None = None
        self.started: str | None = None

    def prop(self, name: str) -> str:
        return self.gate

    def shell(self, command: str, **_) -> str:
        self.shells.append(command)
        if command.startswith("setprop debug.k2c.automation "):
            self.gate = command.split(" ", 2)[2].strip("'")
        elif command.startswith("am start"):
            self.started, self.gate_at_start = command, self.gate
        return ""

    def adb(self, *arguments, **_) -> str:
        if arguments[:2] == ("logcat", "-d") and self.started and self.answer:
            marker = self.started.split("--es marker ")[1].split()[0]
            return "I K2CSaves: " + json.dumps(dict(self.answer, marker=marker))
        return ""


class DeviceTestActions(unittest.TestCase):
    """The saves screen's test actions want the token whose hash the device's property holds."""

    def run_action(self, device):
        return saves._run_saves_action(device, "org.k2c.port", saves.ACTION_EXPORT, "x.k2csave", timeout=2)

    def test_a_fresh_token_goes_to_the_app_and_only_its_hash_to_the_property(self):
        device = FakeDevice(answer={"ok": True, "action": "export"})
        self.assertTrue(self.run_action(device)["ok"])
        token = device.started.split("--es token ")[1].split()[0]
        self.assertEqual(len(token), 32)
        self.assertEqual(device.gate_at_start, "0:sha256=" + hashlib.sha256(token.encode()).hexdigest())
        self.assertFalse(any(token in command for command in device.shells if command.startswith("setprop")))
        other = FakeDevice(answer={"ok": True, "action": "export"})
        self.run_action(other)
        self.assertNotEqual(other.started.split("--es token ")[1].split()[0], token)

    def test_the_property_gets_its_previous_value_back(self):
        before = "47001:sha256=" + "ab" * 32
        for answer in ({"ok": True, "action": "export"}, {"ok": False, "action": "export", "error": "no saves yet"}, None):
            device = FakeDevice(gate=before, answer=answer)
            try:
                self.run_action(device)
            except SaveError:
                pass
            self.assertEqual(device.gate, before, answer)
        device = FakeDevice(answer={"ok": True, "action": "export"})
        self.run_action(device)
        self.assertEqual(device.gate, "")

    def test_a_property_value_that_is_not_ours_never_reaches_a_shell(self):
        device = FakeDevice(gate="1:x'; reboot; '", answer={"ok": True, "action": "export"})
        self.run_action(device)
        self.assertEqual(device.shells[-1], "setprop debug.k2c.automation ''")
        self.assertFalse(any("reboot" in command for command in device.shells))


class PcFolder(unittest.TestCase):
    def test_the_pc_save_folder_ends_in_company_product_release(self):
        self.assertEqual(saves.pc_release_dir().parts[-3:], ("noio", "KingdomTwoCrowns", "Release"))


if __name__ == "__main__":
    unittest.main()
