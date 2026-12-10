# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Shader program blob: entries, parameter entries and the per-platform LZ4 segments."""
import struct
import unittest

from k2c.shaders.blob import (GPU_GLES3, GPU_METAL_VS, METAL_MAGIC, SERIALIZER, Binding, BlobError, ConstantBuffer,
                              Param, ParamEntry, Parameters, PlatformBlob, ProgramEntry, ShaderBlob)


def metal_code(source: str) -> bytes:
    name = b"xlatMtlMain\0"
    start = 16 + len(name)
    return METAL_MAGIC + bytes(8) + struct.pack("<i", start) + name + source.encode() + b"\0"


def sample_parameters() -> Parameters:
    return Parameters(
        [ConstantBuffer("", 0),
         ConstantBuffer("$Globals", 96, [Param("_Color", 0, 1, 4, 0, 0, 0),
                                         Param("unity_MatrixVP", 0, 4, 4, 1, 0, 16),
                                         Param("_Count", 5, 1, 1, 0, 0, 80)])],
        [Binding("_MainTex", 0, 0, [0, 4]), Binding("$Globals", 1, 0, [0]), Binding("sampler_Point", 4, 1, [0x41])])


class ProgramEntries(unittest.TestCase):
    def test_program_entry_round_trips(self):
        entry = ProgramEntry(SERIALIZER, GPU_GLES3, [0, 0, 0, 0], ["BAR", "FOO"],
                             b"#ifdef VERTEX\nvoid main(){}\n#endif\n", 0x1d, [(0, 3), (1, 5)])
        data = entry.serialize()
        self.assertEqual(len(data) % 4, 0)
        self.assertEqual(ProgramEntry.parse(data), entry)

    def test_metal_source_and_entry_point(self):
        entry = ProgramEntry(SERIALIZER, GPU_METAL_VS, [1, 2, 3, 4], [], metal_code("using namespace metal;\n"))
        parsed = ProgramEntry.parse(entry.serialize())
        self.assertEqual(parsed.metal_source(), "using namespace metal;\n")
        self.assertEqual(parsed.metal_entry_point(), "xlatMtlMain")

    def test_trailing_bytes_are_rejected(self):
        data = ProgramEntry(SERIALIZER, GPU_GLES3, [0] * 4, [], b"x").serialize()
        with self.assertRaises(BlobError):
            ProgramEntry.parse(data + bytes(4))

    def test_parameter_entry_round_trips(self):
        entry = ParamEntry(SERIALIZER, sample_parameters())
        self.assertEqual(ParamEntry.parse(entry.serialize()), entry)


class Blobs(unittest.TestCase):
    def entries(self):
        return [ParamEntry(SERIALIZER, sample_parameters()).serialize(),
                ProgramEntry(SERIALIZER, GPU_GLES3, [0] * 4, ["FOO"], b"#ifdef VERTEX\n#endif\n").serialize(),
                ProgramEntry(SERIALIZER, GPU_GLES3, [0] * 4, [], b"#ifdef FRAGMENT\n#endif\n" * 50).serialize()]

    def test_segments_round_trip(self):
        blob = PlatformBlob(self.entries(), [0, 0, 1])
        again = PlatformBlob.from_segments(blob.to_segments())
        self.assertEqual(again, blob)

    def test_shader_blob_store_and_read(self):
        shader = {"platforms": [], "offsets": [], "compressedLengths": [], "decompressedLengths": [],
                  "compressedBlob": b"", "stageCounts": []}
        ShaderBlob({14: PlatformBlob(self.entries(), [0, 0, 0]), 9: PlatformBlob(self.entries()[:2], [0, 1])},
                   {14: 2, 9: 1}).store(shader)
        self.assertEqual(shader["platforms"], [9, 14])
        self.assertEqual(shader["stageCounts"], [1, 2])
        read = ShaderBlob.read(shader)
        self.assertEqual(read.platforms[14].entries, self.entries())
        self.assertEqual(read.platforms[9].segments, [0, 1])
        self.assertEqual(read.stage_counts, {9: 1, 14: 2})
        # Writing back what was read gives the same object.
        copy = dict(shader)
        read.store(copy)
        self.assertEqual(copy, shader)

    def test_stage_counts_only_where_the_shader_has_them(self):
        shader = {"platforms": [], "offsets": [], "compressedLengths": [], "decompressedLengths": [],
                  "compressedBlob": b""}
        ShaderBlob({9: PlatformBlob(self.entries(), [0, 0, 0])}, {9: 1}).store(shader)
        self.assertNotIn("stageCounts", shader)

    def test_corrupt_segment_is_reported(self):
        shader = {"platforms": [], "offsets": [], "compressedLengths": [], "decompressedLengths": [],
                  "compressedBlob": b""}
        ShaderBlob({9: PlatformBlob(self.entries(), [0, 0, 0])}, {}).store(shader)
        shader["offsets"] = [[len(shader["compressedBlob"])]]
        with self.assertRaises(BlobError):
            ShaderBlob.read(shader)


if __name__ == "__main__":
    unittest.main()
