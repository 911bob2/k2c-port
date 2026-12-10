# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Android app's save archive code against the PC tool's, both directions.

``SaveArchive.java``, ``MiniJson.java`` and ``JsonScan.java`` have no Android dependency; they are compiled with
the JDK and driven on the desktop through ``tests/java/.../SaveArchiveCheck.java``.
"""
import gzip
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c import layout
from k2c import saves
from tests.integration import saves_corpus
from tests.integration.saves_corpus import global_save, verdicts

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port" / "SaveArchive.java",
           layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port" / "MiniJson.java",
           layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port" / "JsonScan.java",
           layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port" / "AutomationGate.java",
           ROOT / "tests" / "java" / "org" / "k2c" / "port" / "SaveArchiveCheck.java",
           ROOT / "tests" / "java" / "org" / "k2c" / "port" / "AutomationGateCheck.java",
           layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port" / "NoticeText.java",
           ROOT / "tests" / "java" / "org" / "k2c" / "port" / "NoticeTextCheck.java"]


_COMPILED = None


def compiled_classes() -> Path:
    """The app's plain-Java sources and their test drivers, compiled once per test run with the JDK's javac."""
    global _COMPILED
    if _COMPILED is None:
        folder = Path(tempfile.mkdtemp(prefix="k2c-saves-java-"))
        subprocess.run(["javac", "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-nowarn",
                        "-d", str(folder), *map(str, SOURCES)], check=True, capture_output=True, text=True)
        _COMPILED = folder
    return _COMPILED


def tearDownModule():
    if _COMPILED is not None:
        shutil.rmtree(_COMPILED, ignore_errors=True)


def run_java(*arguments: str, main: str = "org.k2c.port.SaveArchiveCheck") -> subprocess.CompletedProcess:
    return subprocess.run(["java", "-Xmx256m", "-cp", str(compiled_classes()), main, *arguments],
                          capture_output=True, text=True, timeout=300)


NO_JDK = shutil.which("javac") is None or shutil.which("java") is None


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class JavaAndPythonAgree(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.dir = Path(self.work.name)
        self.addCleanup(self.work.cleanup)
        self.files = {"global-v35": global_save(marker="round trip"),
                      "island-v35-ch3-l0": gzip.compress(b'{"legacy": true}')}

    def java(self, *arguments: str) -> subprocess.CompletedProcess:
        return run_java(*arguments)

    def release(self, name: str, files: dict[str, bytes]) -> Path:
        folder = self.dir / name / "Release"
        folder.mkdir(parents=True)
        for file_name, raw in files.items():
            (folder / file_name).write_bytes(raw)
        return folder

    def contents(self, folder: Path) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}

    def test_an_archive_packed_on_the_pc_installs_on_the_android_side(self):
        archive = self.dir / "pc.k2csave"
        saves.pack(self.release("pc", self.files), archive, origin="pc", game_version="2.5.0")
        target = self.release("phone", {"global-v35": global_save(marker="old"), "purchaseStatuses.data": b"iap"})
        done = self.java("install", str(archive), str(target))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("OK global-v35 island-v35-ch3-l0", done.stdout)
        self.assertIn("BACKUP Release.backup", done.stdout)
        self.assertEqual(self.contents(target), {**self.files, "purchaseStatuses.data": b"iap"})
        self.assertEqual(self.contents(target.with_name("Release.backup")), {"global-v35": global_save(marker="old")})

    def test_an_archive_written_on_the_android_side_reads_on_the_pc(self):
        source = self.release("phone", {**self.files, "global-v35-temp": b"half written"})
        archive = self.dir / "phone.k2csave"
        done = self.java("write", str(source), str(archive))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        manifest, files = saves.read_archive(archive)
        self.assertEqual(files, self.files)
        self.assertEqual((manifest["format"], manifest["origin"], manifest["game_version"]), (1, "android", "2.5.0"))
        target = self.dir / "pc" / "Release"
        saves.unpack(archive, target)
        self.assertEqual(self.contents(target), self.files)

    def test_a_full_trip_through_both_keeps_every_byte(self):
        first = self.dir / "one.k2csave"
        saves.pack(self.release("pc", self.files), first)
        phone = self.dir / "phone" / "Release"
        self.assertEqual(self.java("install", str(first), str(phone)).returncode, 0)
        second = self.dir / "two.k2csave"
        self.assertEqual(self.java("write", str(phone), str(second)).returncode, 0)
        back = self.dir / "pc2" / "Release"
        saves.unpack(second, back)
        self.assertEqual({name: hashlib.sha256(raw).hexdigest() for name, raw in self.contents(back).items()},
                         {name: hashlib.sha256(raw).hexdigest() for name, raw in self.files.items()})

    def test_a_campaign_marked_as_cheated_keeps_its_mark_both_ways(self):
        # The mark is inside the campaign (docs/port/debug-console.md), so it travels with the bytes; no reader
        # may drop or refuse it.
        body = {"serializedSaveDataVersion": 16, "campaigns": [{"shownOracleHints": ["hint_1", saves.CHEAT_MARK]}],
                "challenges": [{"challengeId": 4, "shownOracleHints": [saves.CHEAT_MARK]}]}
        marked = {"global-v35": gzip.compress(json.dumps(body).encode("utf-8"))}
        first = self.dir / "marked.k2csave"
        saves.pack(self.release("pc", marked), first)
        phone = self.release("phone", {"global-v35": global_save(marker="clean")})
        self.assertEqual(self.java("install", str(first), str(phone)).returncode, 0)
        self.assertEqual(self.contents(phone), marked)
        second = self.dir / "marked-back.k2csave"
        self.assertEqual(self.java("write", str(phone), str(second)).returncode, 0)
        _, files = saves.read_archive(second)
        described = saves.inspect_file("global-v35", files["global-v35"])
        self.assertEqual((described["cheated_campaigns"], described["cheated_challenges"]), ([0], [4]))

    def refused_by_java(self, entries: dict[str, bytes], reason: str):
        archive = self.dir / f"bad-{len(list(self.dir.iterdir()))}.k2csave"
        with zipfile.ZipFile(archive, "w") as opened:
            for name, raw in entries.items():
                opened.writestr(name, raw)
        target = self.release(f"untouched-{archive.stem}", {"global-v35": global_save(marker="mine")})
        done = self.java("install", str(archive), str(target))
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertRegex(done.stdout, reason)
        self.assertEqual(self.contents(target), {"global-v35": global_save(marker="mine")}, "saves were touched")
        self.assertFalse(target.with_name("Release.backup").exists())
        # The PC tool refuses the same archive.
        with self.assertRaises(saves.SaveError):
            saves.read_archive(archive)

    def manifest(self, files: dict[str, bytes], **changes) -> bytes:
        manifest = {"format": 1, "files": [{"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                                           for name, raw in files.items()]}
        manifest.update(changes)
        return json.dumps(manifest).encode()

    def test_the_android_side_refuses_what_the_pc_tool_refuses(self):
        good = {"global-v35": global_save()}
        packed = {f"Release/{name}": raw for name, raw in good.items()}
        self.refused_by_java(packed, "no k2c-save.json")
        self.refused_by_java({saves.MANIFEST: self.manifest(good, format=7), **packed}, "unsupported archive format")
        self.refused_by_java({saves.MANIFEST: self.manifest(good), **packed, "Release/extra": b"x"},
                             "do not match its manifest")
        self.refused_by_java({saves.MANIFEST: self.manifest(good), "Release/global-v35": global_save(marker="x")},
                             "does not match its checksum")
        too_new = {"global-v35": global_save(version=17)}
        self.refused_by_java({saves.MANIFEST: self.manifest(too_new), "Release/global-v35": too_new["global-v35"]},
                             "newer game version")
        raw = global_save()
        for name in ("../global-v35", "sub/global-v35", "classes.dex"):
            self.refused_by_java({saves.MANIFEST: self.manifest({name: raw}), f"Release/{name}": raw},
                                 "not one of the game's save files")
        not_json = {"global-v35": gzip.compress(b"\x00\x01 not json")}
        self.refused_by_java({saves.MANIFEST: self.manifest(not_json), "Release/global-v35": not_json["global-v35"]},
                             "not a save file of this game")

    def test_a_file_that_is_not_an_archive_is_refused(self):
        junk = self.dir / "junk.k2csave"
        junk.write_bytes(b"this is not a zip file at all")
        done = self.java("install", str(junk), str(self.dir / "nowhere" / "Release"))
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertIn("REFUSED not a save archive", done.stdout)
        with self.assertRaises(saves.SaveError):
            saves.read_archive(io.BytesIO(junk.read_bytes()))


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class BothReadersJudgeAlike(unittest.TestCase):
    """Crafted inputs: the app's reader and the PC tool must give the same verdict on each."""

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.dir = Path(self.work.name)
        self.addCleanup(self.work.cleanup)

    def test_save_file_bodies(self):
        folder = self.dir / "bodies"
        saves_corpus.write_bodies(folder)
        done = run_java("files", str(folder), "global-v35")
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-2000:])
        java = verdicts(done.stdout)
        python = saves_corpus.python_verdicts(folder, "global-v35")
        self.assertEqual(set(java), set(python))
        different = {name: (java[name], python[name]) for name in java if java[name] != python[name]}
        self.assertEqual(different, {}, "(java accepts, python accepts) differ")
        accepted = {name for name, ok in python.items() if ok}
        self.assertEqual({name.removesuffix(".plain") for name in accepted}, saves_corpus.ACCEPTED_BODIES)

    def manifest(self, files: dict[str, bytes], **changes) -> bytes:
        return saves_corpus.manifest(files, **changes)

    def test_archives(self):
        folder = self.dir / "archives"
        saves_corpus.write_archives(folder)
        done = run_java("judge", str(folder))
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-2000:])
        java = verdicts(done.stdout)
        python = saves_corpus.python_verdicts(folder)
        self.assertEqual(set(java), set(python))
        different = {name: (java[name], python[name]) for name in java if java[name] != python[name]}
        self.assertEqual(different, {}, "(java accepts, python accepts) differ")
        self.assertEqual({name for name, ok in python.items() if ok},
                         {name + saves.EXTENSION for name in saves_corpus.ACCEPTED_ARCHIVES})

    def test_a_bomb_does_not_exhaust_the_app(self):
        """Small archives that unpack to a great deal: refused within a 256 MiB heap."""
        folder = self.dir / "bombs"
        folder.mkdir()
        # Twelve entries of 64 MiB of zeros and no manifest (784 KB on disk).
        with zipfile.ZipFile(folder / ("many-large-entries" + saves.EXTENSION), "w", zipfile.ZIP_DEFLATED) as archive:
            for index in range(12):
                archive.writestr(f"Release/island-v35-c{index}-l0", b"\0" * (64 * 1024 * 1024))
        # One valid entry whose gzip unpacks to 500 MiB of whitespace and then "{}".
        body = io.BytesIO()
        with gzip.GzipFile(fileobj=body, mode="wb", compresslevel=9) as stream:
            chunk = b" " * (1024 * 1024)
            for _ in range(500):
                stream.write(chunk)
            stream.write(b"{}")
        bomb = {"global-v35": body.getvalue()}
        with zipfile.ZipFile(folder / ("gzip-bomb" + saves.EXTENSION), "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(saves.MANIFEST, self.manifest(bomb))
            archive.writestr("Release/global-v35", bomb["global-v35"])
        done = run_java("judge", str(folder))
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-2000:])
        self.assertEqual(verdicts(done.stdout), {"gzip-bomb" + saves.EXTENSION: False,
                                                  "many-large-entries" + saves.EXTENSION: False})
        self.assertNotIn("OutOfMemory", done.stderr)
        for path in folder.iterdir():
            with self.assertRaises(saves.SaveError):
                saves.read_archive(path)


if __name__ == "__main__":
    unittest.main()
