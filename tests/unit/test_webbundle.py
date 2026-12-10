# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser file writer and checker (k2c/webbundle.py), on a made-up build folder: no game files.

Python's own ``zipfile`` reads every bundle back, so the format stays a plain zip any tool opens;
the page's reader (apps/site/play/k2c-bundle.js) is tested against the same writer in
tests/integration/test_web_bundle.py.
"""
import contextlib
import gzip
import hashlib
import io
import json
import random
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import webbundle


def make_build(root: Path, rng: random.Random) -> dict:
    """A folder shaped like dist/web: page files, code with .gz/.br, packs stored as .bin.gz only,
    audio clips, StreamingAssets. Returns name -> the bytes the page must get for that name."""
    served = {}

    def put(name: str, data: bytes, gz: bool = False, br: bool = False, plain: bool = True):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if plain:
            path.write_bytes(data)
        if gz:
            Path(str(path) + ".gz").write_bytes(gzip.compress(data, mtime=0))
        if br:
            Path(str(path) + ".br").write_bytes(b"not really brotli")
        served[name] = data

    put("index.html", b"<!doctype html>", gz=True, br=True)
    put("k2c-loader.js", b"// loader", gz=True, br=True)
    framework = b"function unityFramework(m) {}\n" * 20      # under GZ_MIN as the tests set it
    wasm = bytes(rng.randrange(8) for _ in range(6000))
    put("code/k2c.0123456789abcdef.framework.js", framework, gz=True, br=True)
    put("code/k2c.0123456789abcdef.wasm", wasm, gz=True, br=True)
    parts = []
    for number in range(3):
        data = bytes(rng.randrange(4) for _ in range(3000 + number))
        name = f"pack.fedcba9876543210.{number:03d}.bin"
        put("data/" + name, data, gz=True, plain=False)
        parts.append({"name": name, "bytes": len(data)})
    put("data/pack.fedcba9876543210.json", json.dumps({"format": 1, "piece": 262144, "parts": parts,
                                                       "files": []}).encode())
    astc = {"format": 1, "piece": 262144, "parts": [], "files": []}
    put("data/pack-astc.1111111111111111.json", json.dumps(astc).encode())
    clips = []
    for number in range(5):
        data = b"OggS" + rng.randbytes(200 + number)
        name = f"{number:02x}/{number:016x}.ogg"
        put("audio/" + name, data)
        clips.append({"file": name, "bytes": len(data)})
    put("audio/audio.2222222222222222.json", json.dumps({"format": 1, "clips": clips}).encode())
    put("StreamingAssets/UnityServicesProjectConfiguration.json", b"{}")
    build = {"format": 1, "game_version": "2.5.0", "port_version": "0.1.0", "unity": "6000.3.8f1",
             "framework": "code/k2c.0123456789abcdef.framework.js", "wasm": "code/k2c.0123456789abcdef.wasm",
             "wasm_bytes": len(wasm), "pack": "data/pack.fedcba9876543210.json",
             "packs": {"astc": "data/pack-astc.1111111111111111.json"},
             "audio": "audio/audio.2222222222222222.json",
             "config": {"K2C_RELAY_DEFAULT": "wss://relay.example.org/v1/ws"}}
    put("k2c-build.json", json.dumps(build, indent=2).encode())
    return served


class BundleCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.build = self.base / "web"
        self.served = make_build(self.build, random.Random(7))
        patch = mock.patch.object(webbundle, "GZ_MIN", 1000)
        patch.start()
        self.addCleanup(patch.stop)
        self.lines = []

    def progress(self, done, total, text):
        self.lines.append((done, total, text))

    def make(self, name="game.k2cweb", **options):
        out = self.base / "out" / name
        manifest = webbundle.make(self.build, out, progress=self.progress, **options)
        return out, manifest


class MakeTest(BundleCase):
    def test_a_plain_zip_of_stored_entries_with_the_manifest_first(self):
        out, manifest = self.make()
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())
            infos = archive.infolist()
            self.assertEqual(infos[0].filename, webbundle.MANIFEST)
            self.assertEqual(infos[0].header_offset, 0)
            self.assertEqual({i.compress_type for i in infos}, {zipfile.ZIP_STORED})
            names = [i.filename for i in infos]
            self.assertEqual(json.loads(archive.read(webbundle.MANIFEST)), manifest)
            stored = {n: archive.read(n) for n in names}
        self.assertEqual(names[1], "k2c-build.json")
        self.assertNotIn("index.html", names, "the page is the site's, not the bundle's")
        self.assertNotIn("k2c-loader.js", names)
        self.assertFalse([n for n in names if n.endswith(".br")])
        # Large files the build has gzipped stay gzipped; small ones are taken plain.
        self.assertIn("code/k2c.0123456789abcdef.wasm.gz", names)
        self.assertNotIn("code/k2c.0123456789abcdef.wasm", names)
        self.assertIn("code/k2c.0123456789abcdef.framework.js", names)
        self.assertIn("data/pack.fedcba9876543210.000.bin.gz", names)
        for name, data in self.served.items():
            if name in ("index.html", "k2c-loader.js"):
                continue
            got = stored.get(name)
            if got is None:
                got = gzip.decompress(stored[name + ".gz"])
            self.assertEqual(got, data, name)
        self.assertEqual(out.stat().st_size, manifest["file_bytes"])

    def test_the_manifest_says_what_the_file_is(self):
        out, manifest = self.make()
        self.assertEqual(manifest["format"], webbundle.MAGIC)
        self.assertEqual(manifest["bundle"], webbundle.FORMAT)
        self.assertEqual((manifest["game_version"], manifest["patch_version"], manifest["build_format"]),
                         ("2.5.0", "0.1.0", 1))
        self.assertEqual(manifest["server"], "wss://relay.example.org/v1/ws")
        self.assertEqual(manifest["textures"], ["plain", "astc"])
        self.assertIsInstance(manifest["protocol"], int)
        with zipfile.ZipFile(out) as archive:
            for row in manifest["entries"]:
                data = archive.read(row["path"])
                self.assertEqual(row["bytes"], len(data))
                self.assertEqual(row["sha256"], hashlib.sha256(data).hexdigest())
                if row["path"].endswith(".gz"):
                    self.assertEqual(row["decoded"], len(gzip.decompress(data)))
        self.assertEqual(webbundle.describe(manifest, 1_770_000_000),
                         f"Kingdom Two Crowns 2.5.0, patch 0.1.0, protocol {manifest['protocol']}, "
                         "server relay.example.org, 1.77 GB")

    def test_plain_stores_everything_decompressed(self):
        out, manifest = self.make(plain=True)
        self.assertEqual(manifest["compressed"], "none")
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
            self.assertFalse([n for n in names if n.endswith((".gz", ".br"))])
            for name, data in self.served.items():
                if name not in ("index.html", "k2c-loader.js"):
                    self.assertEqual(archive.read(name), data, name)
        webbundle.verify(out, progress=None)

    def test_the_same_build_gives_the_same_bytes(self):
        first, _ = self.make("a.k2cweb")
        second, _ = self.make("b.k2cweb")
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_zip64_records_where_needed(self):
        # The limit is lowered so that every offset and size "needs" Zip64; zipfile reads it all.
        out, manifest = self.make(zip64_limit=0)
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.infolist()[0].filename, webbundle.MANIFEST)
            self.assertEqual(len(archive.infolist()), len(manifest["entries"]) + 1)
        raw = out.read_bytes()
        self.assertIn(webbundle.SIG_END64, raw)
        self.assertIn(webbundle.SIG_LOCATOR64, raw)
        self.assertEqual(webbundle.verify(out, progress=None)["file_bytes"], len(raw))
        with open(out, "rb") as handle:
            entries = webbundle.read_directory(handle, len(raw))
            self.assertEqual(webbundle.read_manifest(handle, len(raw)), manifest)
            self.assertGreater(entries[-1].offset, 0)

    def test_progress_counts_up_to_its_total(self):
        self.make()
        self.assertGreaterEqual(len(self.lines), 2)
        done, total, text = self.lines[-1]
        self.assertEqual((done, text), (total, "Done"))
        self.assertTrue(all(d <= t for d, t, _ in self.lines))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            webbundle.print_progress(5, 10, "Reading the build")
        self.assertEqual(printed.getvalue(), "@progress 5 10 Reading the build\n")

    def test_refusals(self):
        with self.assertRaisesRegex(webbundle.BundleError, r"\.k2cweb"):
            webbundle.make(self.build, self.base / "game.zip", progress=None)
        with self.assertRaisesRegex(webbundle.BundleError, "inside the build folder"):
            webbundle.make(self.build, self.build / "game.k2cweb", progress=None)
        (self.build / "data" / "pack.fedcba9876543210.001.bin.gz").unlink()
        with self.assertRaisesRegex(webbundle.BundleError, "missing: data/pack.fedcba9876543210.001.bin"):
            webbundle.make(self.build, self.base / "game.k2cweb", progress=None)
        self.assertFalse((self.base / "game.k2cweb").exists())
        self.assertFalse((self.base / "game.k2cweb.part").exists())
        with self.assertRaisesRegex(webbundle.BundleError, "not a browser build"):
            webbundle.make(self.base / "out", self.base / "x.k2cweb", progress=None)


class VerifyTest(BundleCase):
    def test_a_good_file_passes(self):
        out, manifest = self.make()
        self.assertEqual(webbundle.verify(out, progress=self.progress), manifest)
        self.assertEqual(self.lines[-1][2], "Done")

    def test_a_cut_short_file(self):
        out, _ = self.make()
        data = out.read_bytes()
        out.write_bytes(data[:len(data) // 2])
        with self.assertRaisesRegex(webbundle.BundleError, "cut short"):
            webbundle.verify(out, progress=None)

    def test_a_changed_byte(self):
        out, manifest = self.make()
        data = bytearray(out.read_bytes())
        with zipfile.ZipFile(out) as archive:
            info = archive.getinfo("audio/02/0000000000000002.ogg")
        data[info.header_offset + 30 + len(info.filename) + 10] ^= 0xFF
        out.write_bytes(bytes(data))
        with self.assertRaisesRegex(webbundle.BundleError, "audio/02/0000000000000002.ogg: CRC-32"):
            webbundle.verify(out, progress=None)

    def test_not_a_bundle(self):
        other = self.base / "other.k2cweb"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("readme.txt", "hello")
        with self.assertRaisesRegex(webbundle.BundleError, "not a K2C Port browser file"):
            webbundle.verify(other, progress=None)
        other.write_bytes(b"\x89PNG not a zip at all" * 10)
        with self.assertRaisesRegex(webbundle.BundleError, "not a K2C Port browser file"):
            webbundle.verify(other, progress=None)

    def test_a_newer_format(self):
        out, manifest = self.make()
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
            data = {n: archive.read(n) for n in names}
        manifest["bundle"] = webbundle.FORMAT + 1
        newer = self.base / "newer.k2cweb"
        with zipfile.ZipFile(newer, "w") as archive:
            archive.writestr(webbundle.MANIFEST, json.dumps(manifest))
            for name in names[1:]:
                archive.writestr(name, data[name])
        with self.assertRaisesRegex(webbundle.BundleError, "bundle format 2"):
            webbundle.verify(newer, progress=None)

    def test_the_command_line(self):
        out = self.base / "cli.k2cweb"
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(webbundle.main(["make", str(self.build), str(out)]), 0)
            self.assertEqual(webbundle.main(["verify", str(out)]), 0)
            self.assertEqual(webbundle.main(["info", str(out)]), 0)
        text = printed.getvalue()
        self.assertIn("@progress", text)
        self.assertIn("ok: Kingdom Two Crowns 2.5.0, patch 0.1.0", text)
        out.write_bytes(out.read_bytes()[:-100])
        with contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(webbundle.main(["verify", str(out)]), 1)
        self.assertIn("error:", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
