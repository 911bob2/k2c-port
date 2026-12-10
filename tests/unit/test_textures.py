# SPDX-License-Identifier: AGPL-3.0-or-later
import importlib.util
import struct
import unittest

from k2c.androidsdk import ToolError
from k2c.textures import block_bytes, decode_to_rgba, mip_sizes

HAVE_DECODER = importlib.util.find_spec("texture2ddecoder") is not None


def dxt1_block(color0: int, color1: int, indices: int = 0) -> bytes:
    """One 4x4 DXT1 block: two RGB565 colours and sixteen 2-bit indices."""
    return struct.pack("<HHI", color0, color1, indices)


class Sizes(unittest.TestCase):
    def test_mip_chain_halves_down_to_one_pixel(self):
        self.assertEqual(mip_sizes(8, 2, 4), [(8, 2), (4, 1), (2, 1), (1, 1)])

    def test_block_sizes_round_up_to_whole_blocks(self):
        self.assertEqual(block_bytes(4, 4, 8), 8)
        self.assertEqual(block_bytes(5, 4, 8), 16)
        self.assertEqual(block_bytes(1, 1, 16), 16)
        self.assertEqual(block_bytes(640, 188, 16), 160 * 47 * 16)


@unittest.skipUnless(HAVE_DECODER, "texture2ddecoder is not installed in this Python (the k2c test command provides it)")
class Decode(unittest.TestCase):
    RED, BLUE = 0xF800, 0x001F

    def test_solid_block_decodes_to_rgba_in_that_channel_order(self):
        pixels = decode_to_rgba(10, dxt1_block(self.RED, self.BLUE), 4, 4, 1)
        self.assertEqual(pixels, bytes([255, 0, 0, 255]) * 16)

    def test_indices_select_the_second_colour(self):
        pixels = decode_to_rgba(10, dxt1_block(self.RED, self.BLUE, 0x55555555), 4, 4, 1)
        self.assertEqual(pixels, bytes([0, 0, 255, 255]) * 16)

    def test_every_mip_level_is_decoded(self):
        data = dxt1_block(self.RED, self.BLUE) * 3              # 4x4, 2x2, 1x1: one block each
        pixels = decode_to_rgba(10, data, 4, 4, 3)
        self.assertEqual(len(pixels), (16 + 4 + 1) * 4)
        self.assertEqual(pixels[-4:], bytes([255, 0, 0, 255]))

    def test_wrong_data_length_is_refused(self):
        with self.assertRaises(ToolError):
            decode_to_rgba(10, dxt1_block(self.RED, self.BLUE) * 2, 4, 4, 1)
        with self.assertRaises(ToolError):
            decode_to_rgba(10, b"\0" * 4, 4, 4, 1)


if __name__ == "__main__":
    unittest.main()
