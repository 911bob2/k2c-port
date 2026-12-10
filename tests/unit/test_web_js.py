# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page's JavaScript against the Python that writes its data, run under Node.

The browser build's data pack is written by ``k2c.webpack`` and read by ``port/web-shell/lib/k2c_fs.jspre``.
The two are tested against each other here: Python writes packs from files made up for the
test, and the JavaScript reads them back under Node (skipped when Node or lz4 is missing).
"""
import importlib.util
import json
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c import layout
from k2c import webpack

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
HAVE_LZ4 = importlib.util.find_spec("lz4") is not None


def pixel_art(rng: random.Random, size: int) -> bytes:
    """Bytes shaped like the game's textures: runs of one RGBA colour, a few palettes, some noise."""
    palette = [bytes((rng.randrange(256), rng.randrange(256), rng.randrange(256), 255)) for _ in range(24)]
    out = bytearray()
    while len(out) < size:
        kind = rng.randrange(10)
        if kind < 6:
            out += rng.choice(palette) * rng.randrange(1, 400)
        elif kind < 9:
            out += b"".join(rng.choice(palette) for _ in range(rng.randrange(1, 64)))
        else:
            out += rng.randbytes(rng.randrange(1, 48))
    return bytes(out[:size])


@unittest.skipUnless(NODE and HAVE_LZ4, "needs node and the lz4 package")
class PackReaderTest(unittest.TestCase):
    def run_node(self, piece: int, part_limit: int, files: dict[str, bytes], gzip_parts: bool = False) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            listing = []
            for name, data in files.items():
                path = source / name.replace("/", "_")
                path.write_bytes(data)
                listing.append((name, path))
            pack = webpack.write_pack(listing, root / "pack", piece=piece, part_limit=part_limit)
            if gzip_parts:
                for part in pack.parts:
                    webpack.precompress(part, keep_original=False)
            done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_fs.test.js"),
                                   str(layout.WEB_SHELL / "lib" / "k2c_fs.jspre"), str(pack.index), str(source)],
                                  capture_output=True, text=True, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr[-3000:])
            return json.loads(done.stdout.strip().splitlines()[-1])

    def test_small_pieces_and_every_kind_of_content(self):
        rng = random.Random(3)
        report = self.run_node(1024, 8192, {
            "level0": pixel_art(rng, 70_000),
            "noise.resS": rng.randbytes(9_000),
            "runs.resS": b"\x01\x02\x03\xff" * 5_000 + b"\0" * 7_777 + b"ab" * 3_333 + b"z" * 4_097,
            "empty": b"",
            "one": b"x",
            "exact": bytes(rng.randrange(3) for _ in range(4096)),
            "Resources/unity default resources": pixel_art(rng, 20_000),
            "Il2CppData/Metadata/global-metadata.dat": rng.randbytes(1500) + b"\0" * 3000,
        })
        self.assertEqual(report["files"], 8)
        self.assertGreater(report["ranges"], 300)

    def test_default_piece_size_with_compressed_parts(self):
        rng = random.Random(5)
        report = self.run_node(webpack.PIECE, 4 << 20, {
            "sharedassets0.assets.resS": pixel_art(rng, 9 << 20),
            "resources.assets": pixel_art(rng, 700_000) + rng.randbytes(300_000),
        }, gzip_parts=True)
        self.assertEqual(report["files"], 2)
        self.assertIn("decode_mib_per_second", report)


@unittest.skipUnless(NODE, "needs node")
class AudioLoaderTest(unittest.TestCase):
    def test_markers_are_resolved_to_files_and_long_clips_streamed(self):
        done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_audio.test.js"),
                               str(layout.WEB_SHELL / "lib" / "k2c_audio.jslib")], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.assertEqual(json.loads(done.stdout.strip().splitlines()[-1])["streamed"], 1)


if __name__ == "__main__":
    unittest.main()
