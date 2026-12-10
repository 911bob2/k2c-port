# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c.zipwriter import LOCAL_HEADER, ApkZipWriter, ZipError, check_alignment


def data_offset(archive_path: Path, name: str) -> int:
    with zipfile.ZipFile(archive_path) as archive, open(archive_path, "rb") as raw:
        info = archive.getinfo(name)
        raw.seek(info.header_offset)
        header = LOCAL_HEADER.unpack(raw.read(LOCAL_HEADER.size))
        return info.header_offset + LOCAL_HEADER.size + header[9] + header[10]


class ZipWriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name: str, content: bytes) -> Path:
        path = self.dir / name
        path.write_bytes(content)
        return path

    def test_entries_read_back_with_the_standard_library(self):
        text = self.write("a.json", b'{"k": "v"}' * 500)
        blob = self.write("b.bin", os.urandom(70_000))
        out = self.dir / "out.apk"
        with ApkZipWriter(out) as archive:
            archive.add_file(text, "assets/a.json", compress=True)
            archive.add_file(blob, "assets/b.bin")
            archive.add_bytes(b"hello", "assets/c.txt")
            archive.add_bytes(b"x" * 4000, "assets/d.txt", compress=True)
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), ["assets/a.json", "assets/b.bin", "assets/c.txt", "assets/d.txt"])
            self.assertEqual(archive.read("assets/a.json"), text.read_bytes())
            self.assertEqual(archive.read("assets/b.bin"), blob.read_bytes())
            self.assertEqual(archive.read("assets/c.txt"), b"hello")
            self.assertEqual(archive.getinfo("assets/a.json").compress_type, zipfile.ZIP_DEFLATED)
            self.assertLess(archive.getinfo("assets/a.json").compress_size, 500)
            self.assertEqual(archive.getinfo("assets/b.bin").compress_type, zipfile.ZIP_STORED)

    def test_stored_entries_are_aligned_and_native_libraries_to_16k(self):
        out = self.dir / "out.apk"
        with ApkZipWriter(out) as archive:
            for index in range(9):                       # names of varying length shift the offsets
                archive.add_bytes(bytes([index]) * (index + 1), "assets/" + "n" * index + ".dat")
            archive.add_file(self.write("libx.so", os.urandom(5000)), "lib/arm64-v8a/libx.so", alignment=16384)
            archive.add_file(self.write("liby.so", os.urandom(100)), "lib/arm64-v8a/liby.so", alignment=16384)
        self.assertEqual(check_alignment(out), [])
        self.assertEqual(data_offset(out, "lib/arm64-v8a/libx.so") % 16384, 0)
        self.assertEqual(data_offset(out, "lib/arm64-v8a/liby.so") % 16384, 0)
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())

    def test_misalignment_is_reported(self):
        out = self.dir / "plain.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("a", b"1")
            archive.writestr("lib/arm64-v8a/libz.so", b"\x7fELF")
        self.assertTrue(any("libz.so" in problem for problem in check_alignment(out)))

    def test_existing_archive_is_copied_without_recompression(self):
        source = self.dir / "shell.apk"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("AndroidManifest.xml", b"<binary manifest>" * 40, compress_type=zipfile.ZIP_DEFLATED)
            archive.writestr("resources.arsc", os.urandom(333), compress_type=zipfile.ZIP_STORED)
        out = self.dir / "out.apk"
        with ApkZipWriter(out) as archive:
            archive.add_archive(source)
            archive.add_bytes(b"dex", "classes.dex")
        with zipfile.ZipFile(source) as before, zipfile.ZipFile(out) as after:
            self.assertIsNone(after.testzip())
            for name in before.namelist():
                self.assertEqual(after.read(name), before.read(name))
                self.assertEqual(after.getinfo(name).compress_size, before.getinfo(name).compress_size)
            self.assertEqual(after.namelist()[-1], "classes.dex")
        self.assertEqual(check_alignment(out), [])

    def test_duplicate_names_are_refused(self):
        with self.assertRaises(ZipError):
            with ApkZipWriter(self.dir / "out.apk") as archive:
                archive.add_bytes(b"1", "a")
                archive.add_bytes(b"2", "a")
        self.assertFalse((self.dir / "out.apk").exists(), "a failed archive must not be left behind")

    def test_archive_has_no_zip64_records(self):
        out = self.dir / "out.apk"
        with ApkZipWriter(out) as archive:
            archive.add_bytes(b"1", "a")
        raw = out.read_bytes()
        self.assertNotIn(b"PK\x06\x06", raw)
        signature, _, _, entries, total, _, directory_at, _ = struct.unpack("<4s4H2LH", raw[-22:])
        self.assertEqual((signature, entries, total), (b"PK\x05\x06", 1, 1))
        self.assertEqual(raw[directory_at:directory_at + 4], b"PK\x01\x02")


if __name__ == "__main__":
    unittest.main()
