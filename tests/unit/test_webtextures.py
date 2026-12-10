# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ASTC 4x4 conversion and its rule (k2c.webtextures) on made-up textures."""
import importlib.util
import random
import tempfile
import unittest
from pathlib import Path

from k2c.androidsdk import ToolError

HAVE_TOOLS = all(importlib.util.find_spec(name) is not None for name in ("astc_encoder", "PIL", "UnityPy"))
SKIP = "astc-encoder-py, pillow or UnityPy is not installed in this Python (the k2c test command provides them)"
VERSION = "6000.3.8f1"


def texture(name: str, width: int, height: int, data: bytes, *, texture_format: int = 4, mips: int = 1,
            readable: bool = False, filter_mode: int = 0, colour_space: int = 1, dimension: int = 2) -> dict:
    """A Texture2D value of this Unity version's layout."""
    return {"m_Name": name, "m_IsAlphaChannelOptional": False, "m_Width": width, "m_Height": height,
            "m_CompleteImageSize": len(data), "m_MipsStripped": 0, "m_TextureFormat": texture_format,
            "m_MipCount": mips, "m_IsReadable": readable, "m_IsPreProcessed": False, "m_IgnoreMipmapLimit": False,
            "m_MipmapLimitGroupName": "", "m_StreamingMipmaps": False, "m_StreamingMipmapsPriority": 0,
            "m_ImageCount": 1, "m_TextureDimension": dimension,
            "m_TextureSettings": {"m_FilterMode": filter_mode, "m_Aniso": 1, "m_MipBias": 0.0, "m_WrapU": 1,
                                  "m_WrapV": 1, "m_WrapW": 1},
            "m_LightmapFormat": 0, "m_ColorSpace": colour_space, "m_PlatformBlob": [], "image data": data,
            "m_StreamData": {"offset": 0, "size": 0, "path": ""}}


def pixel_art(width: int, height: int, seed: int = 1, cell: int = 8, clear: bytes = b"\0\0\0\0") -> bytes:
    """Flat-coloured shapes on a clear background, edges on the 4-texel grid: what ASTC keeps exactly."""
    rng = random.Random(seed)
    palette = [bytes((rng.randrange(256), rng.randrange(256), rng.randrange(256), 255)) for _ in range(6)]
    out = bytearray()
    for y in range(height):
        for x in range(width):
            index = ((x // cell) * 7 + (y // cell) * 3) % 9
            out += palette[index] if index < len(palette) else clear
    return bytes(out)


def noise(width: int, height: int, seed: int = 2) -> bytes:
    rng = random.Random(seed)
    return bytes(rng.randrange(256) if i % 4 != 3 else 255 for i in range(width * height * 4))


def with_patch(base: bytes, width: int, patch: bytes, size: int, at: tuple[int, int]) -> bytes:
    out = bytearray(base)
    for y in range(size):
        row = (at[1] + y) * width + at[0]
        out[row * 4:(row + size) * 4] = patch[y * size * 4:(y + 1) * size * 4]
    return bytes(out)


@unittest.skipUnless(HAVE_TOOLS, SKIP)
class LevelsAndSizes(unittest.TestCase):
    def test_astc_sizes_round_up_to_blocks_per_level(self):
        from k2c.webtextures import astc_bytes
        self.assertEqual(astc_bytes(4, 4), 16)
        self.assertEqual(astc_bytes(5, 3), 2 * 16)
        self.assertEqual(astc_bytes(8, 8, 4), (4 + 1 + 1 + 1) * 16)

    def test_raw_formats_become_rgba(self):
        from k2c.webtextures import raw_levels
        self.assertEqual(raw_levels(3, bytes([1, 2, 3, 4, 5, 6]), 2, 1, 1), [bytes([1, 2, 3, 255, 4, 5, 6, 255])])
        self.assertEqual(raw_levels(5, bytes([9, 1, 2, 3]), 1, 1, 1), [bytes([1, 2, 3, 9])])
        self.assertEqual(raw_levels(14, bytes([3, 2, 1, 9]), 1, 1, 1), [bytes([1, 2, 3, 9])])
        chain = raw_levels(4, bytes(range(4 * 4 * 4)) + bytes(16) + bytes(4), 4, 4, 3)
        self.assertEqual([len(level) for level in chain], [64, 16, 4])

    def test_wrong_lengths_and_other_formats_are_refused(self):
        from k2c.webtextures import raw_levels
        with self.assertRaises(ToolError):
            raw_levels(4, bytes(60), 4, 4, 1)
        with self.assertRaises(ToolError):
            raw_levels(4, bytes(68), 4, 4, 1)
        with self.assertRaises(ToolError):
            raw_levels(1, bytes(16), 4, 4, 1)          # Alpha8: not read here


@unittest.skipUnless(HAVE_TOOLS, SKIP)
class Rule(unittest.TestCase):
    def judge(self, value, **options):
        from k2c import webtextures
        return webtextures.judge(value, "test.assets", 1, **options)

    def test_flat_pixel_art_converts_without_a_visible_change(self):
        from k2c import webtextures
        data = pixel_art(256, 128)
        verdict, blocks = self.judge(texture("flat", 256, 128, data))
        self.assertTrue(verdict.converted, verdict.reason)
        self.assertEqual(len(blocks), 64 * 32 * 16)
        self.assertEqual((verdict.bytes_before, verdict.bytes_after), (len(data), len(blocks)))
        self.assertEqual(verdict.measures["seen"].over, 0)
        self.assertLess(verdict.measures["seen"].rms, 1.0)
        self.assertEqual(set(verdict.measures), {"seen"}, "point filtering, nothing under clear texels")
        back = webtextures.decode(blocks, 256, 128)[0]
        self.assertEqual(len(back), len(data))

    def test_noise_is_rejected_by_its_measures(self):
        verdict, blocks = self.judge(texture("noise", 128, 128, noise(128, 128)))
        self.assertIsNone(blocks)
        self.assertFalse(verdict.converted)
        self.assertGreater(verdict.measures["seen"].share, 0.5)
        self.assertIn("seen:", verdict.reason)
        self.assertEqual(verdict.bytes_after, verdict.bytes_before)

    def test_a_small_damaged_sprite_on_a_big_clean_atlas_is_found_by_its_tile(self):
        from k2c.webtextures import RULE
        width = 512
        data = with_patch(pixel_art(width, width, cell=16), width, noise(32, 32, seed=5), 32, (64, 96))
        verdict, blocks = self.judge(texture("atlas", width, width, data))
        seen = verdict.measures["seen"]
        self.assertLess(seen.share, RULE.max_share, "the whole atlas would pass on its average")
        self.assertGreater(seen.worst_tile, RULE.max_tile_share)
        self.assertIsNone(blocks)
        self.assertIn("tile", verdict.reason)

    def test_colour_counts_where_nothing_is_drawn_at_all(self):
        rng = random.Random(7)
        data = bytes(rng.randrange(256) if i % 4 != 3 else 0 for i in range(128 * 128 * 4))
        verdict, blocks = self.judge(texture("data in colour, alpha 0", 128, 128, data))
        self.assertIn("straight", verdict.measures)
        self.assertEqual(verdict.measures["seen"].counted, 0, "nothing is drawn")
        self.assertIsNone(blocks, "the colour is data here and ASTC changes it")

    def test_colour_under_the_clear_texels_of_a_sprite_does_not_count(self):
        rng = random.Random(7)
        sprite = bytearray(pixel_art(128, 128))
        for at in range(0, len(sprite), 4):
            if sprite[at + 3] == 0:
                sprite[at:at + 3] = bytes(rng.randrange(256) for _ in range(3))
        verdict, blocks = self.judge(texture("sprite with colour under alpha", 128, 128, bytes(sprite)))
        self.assertNotIn("straight", verdict.measures)
        self.assertTrue(verdict.converted, verdict.reason)

    def test_bilinear_textures_are_measured_as_sampled_too(self):
        verdict, _ = self.judge(texture("soft", 128, 128, pixel_art(128, 128), filter_mode=1))
        self.assertIn("filtered", verdict.measures)
        self.assertTrue(verdict.converted, verdict.reason)

    def test_mip_chains_are_encoded_whole(self):
        from k2c.webtextures import astc_bytes, raw_levels
        top = pixel_art(64, 64)
        chain = top + pixel_art(32, 32, cell=4) + pixel_art(16, 16, cell=4) + pixel_art(8, 8, cell=4) \
            + pixel_art(4, 4, cell=4) + pixel_art(2, 2, cell=4) + pixel_art(1, 1, cell=4)
        self.assertEqual(len(raw_levels(4, chain, 64, 64, 7)), 7)
        verdict, blocks = self.judge(texture("mipped", 64, 64, chain, mips=7), rule=_small_rule())
        self.assertTrue(verdict.converted, verdict.reason)
        self.assertEqual(len(blocks), astc_bytes(64, 64, 7))

    def test_what_is_never_converted(self):
        data = pixel_art(128, 128)
        cases = {
            "readable from scripts": texture("readable", 128, 128, data, readable=True),
            "not a plain 2D texture": texture("cube", 128, 128, data, dimension=4),
            "format Alpha8": texture("alpha", 128, 128, bytes(128 * 128), texture_format=1),
            "under 32 KiB": texture("tiny", 32, 32, pixel_art(32, 32)),
        }
        for reason, value in cases.items():
            verdict, blocks = self.judge(value)
            self.assertIsNone(blocks, reason)
            self.assertTrue(verdict.reason.startswith(reason), (reason, verdict.reason))
            self.assertEqual(verdict.measures, {}, "refused before any encoding")
        streamed = texture("streamed", 128, 128, b"")
        streamed["m_StreamData"] = {"offset": 0, "size": len(data), "path": "a.resS"}
        self.assertEqual(self.judge(streamed)[0].reason, "pixels in a stream file")

    def test_encoding_is_the_same_on_every_run_and_thread_count(self):
        from k2c import webtextures
        levels = [pixel_art(128, 64, seed=3)]
        first, _ = webtextures.encode(levels, 128, 64)
        second, _ = webtextures.encode(levels, 128, 64)
        self.assertEqual(first, second)


def _small_rule():
    from k2c.webtextures import Rule as TextureRule
    return TextureRule(min_bytes=1024)


@unittest.skipUnless(HAVE_TOOLS, SKIP)
class Files(unittest.TestCase):
    def build(self) -> bytes:
        from k2c import unitytypes
        from tests.unit.test_sfile import build_file
        objects = [
            (10, 28, unitytypes.encode(28, VERSION, texture("atlas-a", 256, 128, pixel_art(256, 128, seed=1)))),
            (11, 28, unitytypes.encode(28, VERSION, texture("noise", 128, 128, noise(128, 128)))),
            (12, 28, unitytypes.encode(28, VERSION, texture("atlas-b", 128, 256, pixel_art(128, 256, seed=4),
                                                            colour_space=0, filter_mode=1))),
            (13, 141, b"X" * 40),
        ]
        return build_file(objects)

    def test_converted_objects_keep_every_other_field(self):
        from k2c import unitytypes, webtextures
        from k2c.sfile import SerializedFile
        file = SerializedFile(self.build(), "test.assets")
        result = webtextures.Converted()
        replacements = webtextures.convert_file(file, jobs=2, result=result)
        self.assertEqual(sorted(replacements), [10, 12])
        self.assertEqual([(v.name, v.converted) for v in result.verdicts],
                         [("atlas-a", True), ("noise", False), ("atlas-b", True)])
        rewritten = SerializedFile(file.rewrite(replacements), "test.assets")
        for path_id in (10, 12):
            before = unitytypes.decode(28, VERSION, file.object_bytes(file.by_path_id(path_id)))
            after = unitytypes.decode(28, VERSION, rewritten.object_bytes(rewritten.by_path_id(path_id)))
            self.assertEqual(after["m_TextureFormat"], webtextures.FORMAT_ASTC_4X4)
            self.assertEqual(after["m_CompleteImageSize"], len(after["image data"]))
            self.assertEqual(len(after["image data"]), webtextures.astc_bytes(before["m_Width"], before["m_Height"]))
            for name in before:
                if name not in ("m_TextureFormat", "m_CompleteImageSize", "image data"):
                    self.assertEqual(after[name], before[name], name)
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(11)), file.object_bytes(file.by_path_id(11)))
        self.assertEqual(rewritten.object_bytes(rewritten.by_path_id(13)), b"X" * 40)

    def test_threads_cache_and_trees_give_the_same_bytes(self):
        from k2c import webtextures
        from k2c.sfile import SerializedFile
        raw = self.build()
        alone = webtextures.convert_file(SerializedFile(raw, "a"), jobs=1)
        together = webtextures.convert_file(SerializedFile(raw, "a"), jobs=4)
        self.assertEqual(alone, together)
        with tempfile.TemporaryDirectory() as tmp:
            tree, out, cache = Path(tmp) / "tree", Path(tmp) / "out", Path(tmp) / "cache"
            (tree / "Il2CppData").mkdir(parents=True)
            (tree / "sharedassets0.assets").write_bytes(raw)
            (tree / "boot.config").write_bytes(b"a=b\n")
            first = webtextures.convert_tree(tree, out, cache=cache, say=lambda line: None)
            self.assertEqual(list(first.files), ["sharedassets0.assets"])
            self.assertEqual(len(first.used_cache), 3, "every measured texture is cached")
            written = first.files["sharedassets0.assets"].read_bytes()
            self.assertEqual(written, SerializedFile(raw, "a").rewrite(alone))
            second = webtextures.convert_tree(tree, out, cache=cache, say=lambda line: None)
            self.assertEqual(second.files["sharedassets0.assets"].read_bytes(), written)
            self.assertEqual(second.used_cache, first.used_cache)
            report = second.report()
            self.assertEqual((report["converted"], report["rejected"]), (2, 1))
            self.assertEqual(report["rejected_textures"][0]["name"], "noise")
            (cache / "stale.astc").write_bytes(b"x")
            self.assertEqual(webtextures.prune_cache(cache, second.used_cache), 1)


if __name__ == "__main__":
    unittest.main()
