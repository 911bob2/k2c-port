# SPDX-License-Identifier: AGPL-3.0-or-later
import gzip
import importlib.util
import json
import os
import random
import tempfile
import unittest
from pathlib import Path

from k2c import webpack
from k2c.androidsdk import ToolError

HAVE_LZ4 = importlib.util.find_spec("lz4") is not None


@unittest.skipUnless(HAVE_LZ4, "lz4 is not installed in this Python (the k2c test command provides it)")
class PackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        source = self.dir / "source"
        source.mkdir()
        rng = random.Random(7)
        self.contents = {
            "level0": bytes(rng.randrange(4) for _ in range(5000)),              # compresses
            "noise.resS": rng.randbytes(3 * 1024 + 17),                          # does not
            "flat.resS": b"\x10\x20\x30\xff" * (6 * 1024),                       # pixel-art-like
            "empty": b"",
            "Resources/unity default resources": b"abc" * 700,
            "exact": b"\0" * 2048,                                               # a whole number of pieces
        }
        self.files = []
        for name, data in self.contents.items():
            path = source / name.replace("/", "_")
            path.write_bytes(data)
            self.files.append((name, path))

    def write(self, **options) -> webpack.Pack:
        return webpack.write_pack(self.files, self.dir / "out", piece=1024, part_limit=4096, **options)

    def test_every_file_reads_back_whole_and_in_ranges(self):
        pack = self.write()
        reader = webpack.PackReader(pack.index)
        for name, data in self.contents.items():
            self.assertEqual(reader.read(name), data, name)
        data = self.contents["flat.resS"]
        for offset, length in ((0, 1), (1023, 2), (1024, 1024), (5, 5000), (len(data) - 3, 99), (len(data), 10)):
            self.assertEqual(reader.read("flat.resS", offset, length), data[offset:offset + length])
        self.assertEqual(pack.raw_bytes, sum(len(data) for data in self.contents.values()))
        self.assertEqual(pack.stored_bytes, sum(part.stat().st_size for part in pack.parts))
        self.assertLess(pack.stored_bytes, pack.raw_bytes)

    def test_index_describes_pieces_and_parts(self):
        pack = self.write()
        meta = json.loads(pack.index.read_text(encoding="utf-8"))
        self.assertEqual((meta["format"], meta["piece"]), (1, 1024))
        self.assertEqual([part["bytes"] for part in meta["parts"]], [part.stat().st_size for part in pack.parts])
        self.assertGreater(len(pack.parts), 1, "the part limit splits the pack")
        self.assertTrue(all(part["bytes"] <= 4096 for part in meta["parts"]))
        by_path = {entry["path"]: entry for entry in meta["files"]}
        self.assertEqual(set(by_path), set(self.contents))
        for name, data in self.contents.items():
            entry = by_path[name]
            pieces = -(-len(data) // 1024)
            self.assertEqual((entry["size"], len(entry["part"]), len(entry["offset"]), len(entry["stored"])),
                             (len(data), pieces, pieces, pieces))
        self.assertEqual(by_path["noise.resS"]["stored"], [1024, 1024, 1024, 17], "noise is stored raw")
        self.assertTrue(all(stored < 1024 for stored in by_path["flat.resS"]["stored"]))
        tag = pack.index.name.split(".")[1]
        self.assertEqual(len(tag), 16)
        self.assertTrue(all(part.name.startswith(f"pack.{tag}.") for part in pack.parts))
        self.assertEqual(sorted(path.name for path in (self.dir / "out").iterdir()),
                         sorted([pack.index.name] + [part.name for part in pack.parts]), "no temporary file is left")

    def test_same_input_gives_the_same_names_and_bytes(self):
        first = self.write()
        snapshot = {path.name: path.read_bytes() for path in (self.dir / "out").iterdir()}
        second = webpack.write_pack(list(reversed(self.files)), self.dir / "again", piece=1024, part_limit=4096, jobs=1)
        self.assertEqual(first.index.name, second.index.name)
        self.assertEqual(snapshot, {path.name: path.read_bytes() for path in (self.dir / "again").iterdir()})
        self.files[0][1].write_bytes(self.contents["level0"] + b"!")
        third = webpack.write_pack(self.files, self.dir / "changed", piece=1024, part_limit=4096)
        self.assertNotEqual(first.index.name, third.index.name)

    def test_parts_may_exist_only_compressed(self):
        pack = self.write()
        for part in pack.parts:
            packed = webpack.precompress(part, keep_original=False)
            self.assertEqual(packed.name, part.name + ".gz")
            self.assertFalse(part.exists())
        again = webpack.precompress(pack.index)
        self.assertEqual(gzip.decompress(again.read_bytes()), pack.index.read_bytes())
        self.assertEqual(again.read_bytes()[4:8], b"\0\0\0\0", "no timestamp in the header")
        reader = webpack.PackReader(pack.index)
        self.assertEqual(reader.read("level0"), self.contents["level0"])

    def test_bad_paths_are_refused(self):
        good = self.files[0][1]
        for path in ("", "/abs", "a\\b", "../up", "a/../b"):
            with self.assertRaises(ToolError):
                webpack.write_pack([(path, good)], self.dir / "bad")
        with self.assertRaises(ToolError):
            webpack.write_pack([("same", good), ("same", good)], self.dir / "bad")

    def test_piece_codec(self):
        data = os.urandom(100) * 50
        stored = webpack.compress_piece(data)
        self.assertLess(len(stored), len(data))
        self.assertEqual(webpack.expand_piece(stored, len(data)), data)
        noise = os.urandom(500)
        self.assertIs(webpack.compress_piece(noise), noise)
        self.assertEqual(webpack.expand_piece(noise, 500), noise)


if __name__ == "__main__":
    unittest.main()
