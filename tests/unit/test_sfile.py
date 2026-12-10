# SPDX-License-Identifier: AGPL-3.0-or-later
import struct
import tempfile
import unittest
from pathlib import Path

from k2c.sfile import (SerializedFile, SerializedFileError, is_serialized_file, set_platform_in_place)


def build_file(objects: list[tuple[int, int, bytes]], platform: int = 2, version: str = "6000.3.8f1",
               externals: tuple[str, ...] = ("library/unity default resources",)) -> bytes:
    """A small format-22 SerializedFile without type trees. ``objects`` are (path id, class id, bytes)."""
    classes = sorted({class_id for _, class_id, _ in objects})
    meta = bytearray(version.encode() + b"\0")
    meta += struct.pack("<iB", platform, 0)
    meta += struct.pack("<i", len(classes))
    for class_id in classes:
        meta += struct.pack("<iBh", class_id, 0, -1)
        if class_id == 114:
            meta += b"\x11" * 16
        meta += b"\x22" * 16
    meta += struct.pack("<i", len(objects))
    table_at = []
    for path_id, class_id, _ in objects:
        while (48 + len(meta)) % 4:
            meta += b"\0"
        table_at.append(len(meta))
        meta += struct.pack("<qqIi", path_id, 0, 0, classes.index(class_id))
    meta += struct.pack("<i", 0)                               # script references
    meta += struct.pack("<i", len(externals))
    for path in externals:
        meta += b"\0" + b"\0" * 16 + struct.pack("<i", 0) + path.encode() + b"\0"
    meta += struct.pack("<i", 0) + b"\0"                       # ref types, user information
    data_offset = (48 + len(meta) + 15) & ~15
    body = bytearray()
    for index, (_, _, content) in enumerate(objects):
        while len(body) % 16:
            body += b"\0"
        struct.pack_into("<qI", meta, table_at[index] + 8, len(body), len(content))
        body += content
    total = data_offset + len(body)
    header = struct.pack(">IIIIB3x", 0, 0, 22, 0, 0) + struct.pack(">IQQQ", len(meta), total, data_offset, 0)
    return bytes(header + meta + b"\0" * (data_offset - 48 - len(meta)) + body)


OBJECTS = [(1, 141, b"A" * 37), (2, 114, b"B" * 16), (-5, 48, b"C" * 5), (9, 28, b"D" * 64)]


class SerializedFileTest(unittest.TestCase):
    def test_header_and_object_table_are_read(self):
        file = SerializedFile(build_file(OBJECTS))
        self.assertEqual((file.format, file.unity_version, file.platform), (22, "6000.3.8f1", 2))
        self.assertEqual([(e.path_id, e.class_id, e.size) for e in file.objects],
                         [(1, 141, 37), (2, 114, 16), (-5, 48, 5), (9, 28, 64)])
        self.assertEqual(file.object_bytes(file.by_path_id(-5)), b"C" * 5)
        self.assertEqual([e.path_id for e in file.by_class(114)], [2])
        self.assertEqual(file.externals, ["library/unity default resources"])

    def test_unmodified_rewrite_is_byte_identical(self):
        raw = build_file(OBJECTS)
        file = SerializedFile(raw)
        self.assertEqual(file.rewrite(), raw)
        self.assertEqual(file.rewrite({e.path_id: file.object_bytes(e) for e in file.objects}), raw)

    def test_objects_can_grow_and_shrink(self):
        file = SerializedFile(build_file(OBJECTS))
        rewritten = SerializedFile(file.rewrite({1: b"x" * 300, -5: b"", 9: b"y" * 3}))
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(1)), b"x" * 300)
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(2)), b"B" * 16)
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(-5)), b"")
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(9)), b"y" * 3)
        self.assertTrue(all(e.start % 16 == 0 for e in rewritten.objects))
        self.assertEqual(rewritten.file_size, len(rewritten.data))
        self.assertEqual([e.class_id for e in rewritten.objects], [e.class_id for e in file.objects])

    def test_platform_can_be_changed_in_memory_and_on_disk(self):
        raw = build_file(OBJECTS)
        retargeted = SerializedFile(SerializedFile(raw).rewrite(platform=13))
        self.assertEqual(retargeted.platform, 13)
        self.assertEqual(len(retargeted.data), len(raw))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "level0"
            path.write_bytes(raw)
            self.assertTrue(is_serialized_file(path))
            self.assertEqual(set_platform_in_place(path, 13), 2)
            self.assertEqual(SerializedFile.load(path).platform, 13)
            self.assertEqual(path.read_bytes(), retargeted.data)
            other = Path(directory) / "resources.resource"
            other.write_bytes(b"FSB5" + b"\0" * 100)
            self.assertFalse(is_serialized_file(other))

    def test_unknown_objects_and_formats_are_refused(self):
        file = SerializedFile(build_file(OBJECTS))
        with self.assertRaises(SerializedFileError):
            file.rewrite({12345: b""})
        raw = bytearray(build_file(OBJECTS))
        struct.pack_into(">I", raw, 8, 17)
        with self.assertRaises(SerializedFileError):
            SerializedFile(bytes(raw))
        with self.assertRaises(SerializedFileError):
            SerializedFile(build_file(OBJECTS)[:-1])


if __name__ == "__main__":
    unittest.main()
