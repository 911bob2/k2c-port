# SPDX-License-Identifier: AGPL-3.0-or-later
"""Save archives made to hurt: bombs, crafted JSON, misleading names, failures half way through."""
import gzip
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import saves
from k2c.saves import SaveError


def global_save(marker: str = "", **members) -> bytes:
    return gzip.compress(json.dumps({"serializedSaveDataVersion": 16, "campaigns": [], "marker": marker, **members}).encode())


def manifest_for(files: dict[str, bytes], **changes) -> bytes:
    manifest = {"format": 1, "files": [{"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                                       for name, raw in files.items()]}
    manifest.update(changes)
    return json.dumps(manifest).encode()


def archive(entries: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> io.BytesIO:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as packed:
        for name, raw in entries.items():
            packed.writestr(name, raw)
    out.seek(0)
    return out


def good_archive(files: dict[str, bytes], **manifest_changes) -> io.BytesIO:
    return archive({saves.MANIFEST: manifest_for(files, **manifest_changes),
                    **{f"Release/{name}": raw for name, raw in files.items()}})


class HostileFiles(unittest.TestCase):
    def refused(self, name: str, raw: bytes, reason: str):
        with self.assertRaisesRegex(SaveError, reason):
            saves.inspect_file(name, raw)

    def test_a_gzip_bomb_is_refused_without_unpacking_it_all(self):
        with mock.patch.object(saves, "MAX_UNPACKED_BYTES", 1024 * 1024):
            bomb = gzip.compress(b" " * (8 * 1024 * 1024) + b"{}")
            self.assertLess(len(bomb), 16 * 1024)
            self.refused("global-v35", bomb, "unpacks to more than")

    def test_deep_nesting_is_refused_not_crashed_on(self):
        for depth in (300, 5000, 200000):
            self.refused("global-v35", gzip.compress(b"[" * depth + b"]" * depth), "not a save file")
            self.refused("global-v35", gzip.compress(b'{"a":' * depth + b"1" + b"}" * depth), "nested too deeply")

    def test_nesting_up_to_the_limit_is_fine(self):
        depth = saves.MAX_JSON_DEPTH - 1
        body = b'{"serializedSaveDataVersion": 3, "a":' + b"[" * depth + b"]" * depth + b"}"
        self.assertEqual(saves.inspect_file("global-v35", gzip.compress(body))["save_version"], 3)

    def test_json_that_only_some_readers_accept_is_refused(self):
        for body in (b'{"a": NaN}', b'{"a": Infinity}', b'{"a": -Infinity}', b'{"a": +1}', b'{"a": 01}',
                     b'{"a": "tab\there"}', b'{"a": "\\u+041"}', b"{'a': 1}", b'{"a": 1,}', b'{"a": 1} x',
                     b'\xef\xbb\xbf{"a": 1}', b'{"a": "\xff"}', b'[]', b'"text"', b'1'):
            self.refused("global-v35", gzip.compress(body), "not a save file")

    def test_a_version_named_twice_is_refused(self):
        body = b'{"serializedSaveDataVersion": 99, "serializedSaveDataVersion": 1}'
        self.refused("global-v35", gzip.compress(body), "appears twice")

    def test_a_version_that_is_not_a_whole_number_is_refused(self):
        for value in (b"1.5", b"1e1", b'"3"', b"true", b"null", b"[1]"):
            self.refused("global-v35", gzip.compress(b'{"serializedSaveDataVersion": ' + value + b"}"), "no usable save version")

    def test_only_the_file_the_game_loads_carries_the_version_rule(self):
        future = gzip.compress(b'{"serializedSaveDataVersion": 99}')
        self.refused("global-v35", future, "newer game version")
        self.assertNotIn("save_version", saves.inspect_file("global-v34", future))

    def test_overlong_names_are_not_save_names(self):
        for name in ("global-v" + "9" * 5, "island-v35-c" + "1" * 5 + "-l0", "global-v35 ", " global-v35", "GLOBAL-V35",
                     "global-v٣٥"):
            self.assertFalse(saves.is_save_name(name), repr(name))


class HostileArchives(unittest.TestCase):
    def refused(self, source, reason: str):
        with self.assertRaisesRegex(SaveError, reason):
            saves.read_archive(source)

    def test_a_save_set_the_game_would_not_load_is_refused(self):
        for name in ("demo-global-v35", "global-v34", "global-v035", "global-v36"):
            self.refused(good_archive({name: global_save()}), "there is no global-v35")

    def test_a_zip_bomb_is_refused_by_its_declared_sizes(self):
        files = {"global-v35": global_save()}
        entries = {saves.MANIFEST: manifest_for(files), "Release/global-v35": b"\0" * (saves.MAX_FILE_BYTES + 1)}
        packed = archive(entries)
        self.assertLess(len(packed.getvalue()), 64 * 1024)
        self.refused(packed, "too large")

    def test_many_large_entries_are_refused_before_any_is_unpacked(self):
        files = {f"island-v35-c{i}-l0": b"x" for i in range(8)}
        files["global-v35"] = global_save()
        entries = {saves.MANIFEST: manifest_for(files)}
        entries.update({f"Release/{name}": b"\0" * (12 * 1024 * 1024) for name in files})
        with mock.patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("an entry was unpacked")) as opened:
            with self.assertRaises((SaveError, AssertionError)) as caught:
                saves.read_archive(archive(entries))
        # The manifest may be opened; the oversized save entries must not be.
        self.assertIsInstance(caught.exception, (SaveError, AssertionError))
        self.assertLessEqual(opened.call_count, 1)

    def test_an_entry_that_lies_about_its_size_is_refused(self):
        files = {"global-v35": global_save()}
        packed = good_archive(files).getvalue()
        # Patch the uncompressed size of the save entry in the central directory to 1 byte.
        position = packed.rindex(b"PK\x01\x02", 0, packed.rindex(b"PK\x05\x06"))
        patched = bytearray(packed)
        struct.pack_into("<I", patched, position + 24, 1)
        with self.assertRaises(SaveError):
            saves.read_archive(io.BytesIO(bytes(patched)))

    def test_too_many_files_are_refused(self):
        files = {f"island-v35-c{i}-l0": gzip.compress(b"{}") for i in range(saves.MAX_FILES + 1)}
        files["global-v35"] = global_save()
        self.refused(good_archive(files), "too many files")

    def test_an_oversized_manifest_is_refused(self):
        files = {"global-v35": global_save()}
        padded = manifest_for(files, padding="x" * (saves.MAX_MANIFEST_BYTES + 1))
        self.refused(archive({saves.MANIFEST: padded, "Release/global-v35": files["global-v35"]}), "too large")

    def test_a_manifest_format_that_only_looks_like_one_is_refused(self):
        files = {"global-v35": global_save()}
        for value in (1.0, True, "1", [1], None):
            self.refused(good_archive(files, format=value), "unsupported archive format")

    def test_a_deeply_nested_manifest_is_refused_not_crashed_on(self):
        files = {"global-v35": global_save()}
        manifest = b'{"format": 1, "x": ' + b"[" * 100000 + b"]" * 100000 + b', "files": []}'
        self.refused(archive({saves.MANIFEST: manifest, "Release/global-v35": files["global-v35"]}), "not readable")

    def test_names_are_compared_as_the_archive_stores_them(self):
        raw = global_save()
        for stored in ("Release\\global-v35", "Release/global-v35\0.txt", "release/global-v35", "Release//global-v35",
                       "./Release/global-v35", "Release/global-v35/"):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as packed:
                packed.writestr(saves.MANIFEST, manifest_for({"global-v35": raw}))
                info = zipfile.ZipInfo("placeholder")
                info.filename = info.orig_filename = stored
                packed.writestr(info, raw)
            out.seek(0)
            self.refused(out, "do not match its manifest")

    def test_packing_methods_the_app_cannot_read_are_refused(self):
        files = {"global-v35": global_save()}
        entries = {saves.MANIFEST: manifest_for(files), "Release/global-v35": files["global-v35"]}
        for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            self.refused(archive(entries, method), "not a save archive")

    def test_a_file_too_large_to_be_an_archive_is_refused_unread(self):
        class Huge(io.BytesIO):
            def seek(self, offset, whence=0):
                return saves.MAX_ARCHIVE_BYTES + 1 if whence == io.SEEK_END else 0
        self.refused(Huge(b""), "too large to be a save archive")


class InstallKeepsWhatItCan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.release = Path(self.tmp.name) / "data" / "Release"
        self.addCleanup(self.tmp.cleanup)

    def put(self, folder: Path, files: dict[str, bytes]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for name, raw in files.items():
            (folder / name).write_bytes(raw)

    def contents(self, folder: Path) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in folder.iterdir()} if folder.is_dir() else {}

    def test_no_staging_folder_is_left_behind(self):
        saves.install({"global-v35": global_save("new")}, self.release)
        self.assertEqual(sorted(path.name for path in self.release.parent.iterdir()), ["Release"])

    def test_saves_the_game_cannot_load_do_not_replace_a_good_backup(self):
        original = {"global-v35": global_save("the player's real progress")}
        self.put(self.release, original)
        # A first import replaces it with something the game ignores (possible only by hand now,
        # since archives without the loaded file are refused); the game then has nothing to load.
        saves.install({"global-v35": global_save("first import")}, self.release)
        backup = self.release.with_name("Release.backup")
        self.assertEqual(self.contents(backup), original)
        (self.release / "global-v35").unlink()
        self.put(self.release, {"island-v35-c0-l0": gzip.compress(b"{}")})
        kept = saves.install({"global-v35": global_save("second import")}, self.release)
        self.assertEqual(kept, self.release.with_name("Release.backup-2"))
        self.assertEqual(self.contents(backup), original, "the good backup was replaced")

    def test_a_loadable_save_does_replace_the_backup(self):
        self.put(self.release, {"global-v35": global_save("one")})
        saves.install({"global-v35": global_save("two")}, self.release)
        saves.install({"global-v35": global_save("three")}, self.release)
        self.assertEqual(self.contents(self.release.with_name("Release.backup")), {"global-v35": global_save("two")})

    def test_a_failure_while_moving_in_puts_the_old_saves_back(self):
        original = {"global-v35": global_save("mine"), "island-v35-c0-l0": gzip.compress(b'{"mine": true}')}
        self.put(self.release, original)
        real_replace = Path.replace
        calls = {"moved_in": 0}

        def failing(path, target):
            if Path(path).parent.name == "Release.incoming":
                calls["moved_in"] += 1
                if calls["moved_in"] == 2:
                    raise OSError(28, "No space left on device")
            return real_replace(path, target)

        new = {"global-v35": global_save("theirs"), "island-v35-c1-l0": gzip.compress(b'{"theirs": true}')}
        with mock.patch.object(Path, "replace", failing):
            with self.assertRaisesRegex(SaveError, "have been put back"):
                saves.install(new, self.release)
        self.assertEqual(self.contents(self.release), original)
        self.assertFalse(self.release.with_name("Release.incoming").exists())

    def test_a_failure_while_staging_touches_nothing(self):
        original = {"global-v35": global_save("mine")}
        self.put(self.release, original)
        with mock.patch("os.fsync", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                saves.install({"global-v35": global_save("theirs")}, self.release)
        self.assertEqual(self.contents(self.release), original)
        self.assertFalse(self.release.with_name("Release.backup").exists())
        self.assertFalse(self.release.with_name("Release.incoming").exists())


if __name__ == "__main__":
    unittest.main()
