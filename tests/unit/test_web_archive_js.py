# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page's save archive code (``port/web-shell/page/k2c-archive.js``) against the PC tool's, under Node.

The same crafted files the Android app's reader is judged on (``tests/integration/saves_corpus.py``):
the page's reader must give the verdict of ``k2c/saves.py`` on every one, archives written by
one must read on the other, byte for byte, and its SHA-256 must be the real one.
"""
import gzip
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c import saves
from tests.integration import saves_corpus

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
DRIVER = ROOT / "tests" / "js" / "k2c_archive.test.js"


def run_node(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(DRIVER), *arguments], capture_output=True, text=True, timeout=300)


@unittest.skipUnless(NODE, "needs node")
class PageAndPythonAgree(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.dir = Path(self.work.name)
        self.addCleanup(self.work.cleanup)

    def judged(self, *arguments: str) -> dict[str, bool]:
        done = run_node(*arguments)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-3000:])
        return saves_corpus.verdicts(done.stdout)

    def test_save_file_bodies(self):
        folder = self.dir / "bodies"
        saves_corpus.write_bodies(folder)
        page = self.judged("files", str(folder), "global-v35")
        python = saves_corpus.python_verdicts(folder, "global-v35")
        self.assertEqual(set(page), set(python))
        self.assertEqual({name: (page[name], python[name]) for name in page if page[name] != python[name]}, {},
                         "(page accepts, python accepts) differ")
        self.assertEqual({name.removesuffix(".plain") for name, ok in page.items() if ok}, saves_corpus.ACCEPTED_BODIES)

    def test_the_version_rule_is_for_the_file_the_game_loads(self):
        folder = self.dir / "island"
        folder.mkdir()
        (folder / "too-new").write_bytes(gzip.compress(b'{"serializedSaveDataVersion": 17}'))
        (folder / "twice").write_bytes(b'{"serializedSaveDataVersion": 1, "serializedSaveDataVersion": 2}')
        (folder / "escaped-twice").write_bytes(b'{"serializedSaveDataVersion": 1, "\\u0073erializedSaveDataVersion": 2}')
        (folder / "string-with-braces").write_bytes(b'{"a": "} , \\" {", "serializedSaveDataVersion": 3, "b": [{"c": "]"}]}')
        page = self.judged("files", str(folder), "island-v35-c0-l1")
        self.assertEqual(page, saves_corpus.python_verdicts(folder, "island-v35-c0-l1"))
        self.assertEqual(page, {"too-new": True, "twice": False, "escaped-twice": False, "string-with-braces": True})
        self.assertEqual(self.judged("files", str(folder), "not-a-save-name"), dict.fromkeys(page, False))

    def test_archives(self):
        folder = self.dir / "archives"
        saves_corpus.write_archives(folder)
        page = self.judged("judge", str(folder))
        python = saves_corpus.python_verdicts(folder)
        self.assertEqual(set(page), set(python))
        self.assertEqual({name: (page[name], python[name]) for name in page if page[name] != python[name]}, {},
                         "(page accepts, python accepts) differ")
        self.assertEqual({name for name, ok in page.items() if ok},
                         {name + saves.EXTENSION for name in saves_corpus.ACCEPTED_ARCHIVES})

    def test_bombs_are_refused(self):
        folder = self.dir / "bombs"
        folder.mkdir()
        import zipfile
        with zipfile.ZipFile(folder / "many-large-entries.k2csave", "w", zipfile.ZIP_DEFLATED) as archive:
            for index in range(12):
                archive.writestr(f"Release/island-v35-c{index}-l0", b"\0" * (64 * 1024 * 1024))
        body = gzip.compress(b" " * (200 * 1024 * 1024) + b"{}", compresslevel=1)
        bomb = {"global-v35": body}
        with zipfile.ZipFile(folder / "gzip-bomb.k2csave", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(saves.MANIFEST, saves_corpus.manifest(bomb))
            archive.writestr("Release/global-v35", body)
        self.assertEqual(self.judged("judge", str(folder)), {"gzip-bomb.k2csave": False, "many-large-entries.k2csave": False})

    def test_an_archive_packed_on_the_pc_reads_in_the_page(self):
        files = {"global-v35": saves_corpus.global_save(marker="from the pc"), "island-v35-c0-l1": gzip.compress(b"{}"),
                 "island-v35-ch12-l3": b'{"plain": true}'}
        packed = self.dir / "pc.k2csave"
        written = saves.write_archive(files, packed, origin="pc", game_version="2.5.0", port_version="0.1.0")
        done = run_node("read", str(packed), str(self.dir / "out"))
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.assertEqual(json.loads(done.stdout), written)
        self.assertEqual({path.name: path.read_bytes() for path in (self.dir / "out").iterdir()}, files)

    def test_an_archive_written_by_the_page_reads_on_the_pc(self):
        files = {"global-v35": saves_corpus.global_save(marker="from the page"), "island-v35-c1-l0": gzip.compress(b'{"a": 1}')}
        source = self.dir / "release"
        source.mkdir()
        for name, raw in files.items():
            (source / name).write_bytes(raw)
        packed = self.dir / "page.k2csave"
        done = run_node("write", str(source), str(packed))
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        manifest, read = saves.read_archive(packed)
        self.assertEqual(read, files)
        self.assertEqual((manifest["format"], manifest["origin"], manifest["game_version"]), (1, "web", "2.5.0"))
        self.assertEqual({item["name"]: item["sha256"] for item in manifest["files"]},
                         {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()})
        self.assertRegex(manifest["created"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        again = run_node("read", str(packed), str(self.dir / "again"))
        self.assertEqual(again.returncode, 0, again.stderr[-3000:])
        self.assertEqual({path.name: path.read_bytes() for path in (self.dir / "again").iterdir()}, files)

    def test_the_page_refuses_to_pack_what_the_game_could_not_load(self):
        source = self.dir / "release"
        source.mkdir()
        (source / "island-v35-c1-l0").write_bytes(gzip.compress(b"{}"))
        done = run_node("write", str(source), str(self.dir / "no-global.k2csave"))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("global-v35", done.stderr)


if __name__ == "__main__":
    unittest.main()
