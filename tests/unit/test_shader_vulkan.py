# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vulkan programs (k2c.shaders.vulkan) from the synthetic Metal samples written for these tests.

Unity's own Vulkan programs are checked against the same layout in
tests/integration/test_shader_vulkan.py.
"""
import struct
import unittest

from k2c.shaders import convert_shader, glsl, smolv, vulkan
from k2c.shaders.blob import GPU_GLES3, KIND_CBUFFER, KIND_TEXTURE, ParamEntry, ProgramEntry, ShaderBlob

try:
    from .test_shader_convert import BAR, FOO, KEYWORDS, synthetic_shader
    from .test_shader_samples import FRAGMENT, VERTEX
    from .test_shader_smolv import HAND, module
except ImportError:
    from test_shader_convert import BAR, FOO, KEYWORDS, synthetic_shader
    from test_shader_samples import FRAGMENT, VERTEX
    from test_shader_smolv import HAND, module

COMPILER = vulkan.find_compiler()


def spirv_words(spirv: bytes) -> list[tuple[int, tuple[int, ...]]]:
    words = struct.unpack(f"<{len(spirv) // 4}I", spirv)
    out, at = [], 5
    while at < len(words):
        length = words[at] >> 16
        out.append((words[at] & 0xFFFF, words[at + 1:at + length]))
        at += length
    return out


def decorations(spirv: bytes) -> dict[int, dict[int, int]]:
    out: dict[int, dict[int, int]] = {}
    for op, operands in spirv_words(spirv):
        if op == 71 and len(operands) >= 3:
            out.setdefault(operands[0], {})[operands[1]] = operands[2]
    return out


class Header(unittest.TestCase):
    def test_layout(self):
        code = vulkan.program_code(HAND, HAND)
        flags, v_off, v_size, f_off, f_size = struct.unpack_from("<5I", code)
        self.assertEqual(f_off, vulkan.HEADER_SIZE)
        self.assertEqual(v_off, f_off + f_size)
        self.assertEqual(v_off + v_size, len(code))
        self.assertEqual(struct.unpack_from("<I", code, 76)[0], 1)
        self.assertEqual(code[4 + 16:76], bytes(76 - 20))
        self.assertEqual(code[112:176], bytes(64))
        stages = vulkan.stages_of(code)
        self.assertEqual(smolv.decode(stages["vertex"]), HAND)
        self.assertEqual(smolv.decode(stages["fragment"]), HAND)

    def test_flags(self):
        plain = vulkan.header_flags(HAND, HAND)
        self.assertEqual(plain, 0x02000060)
        discard = HAND.replace(struct.pack("<I", (1 << 16) | 253), struct.pack("<I", (1 << 16) | 252))
        self.assertEqual(vulkan.header_flags(HAND, discard), 0x02000061)
        depth = module((71, 9, 11, 22), (19, 2))                  # OpDecorate %9 BuiltIn FragDepth
        self.assertEqual(vulkan.header_flags(HAND, depth), 0x02000062)
        layer = module((71, 9, 11, 9), (19, 2))                   # OpDecorate %9 BuiltIn Layer
        self.assertEqual(vulkan.header_flags(layer, HAND), 0x02000070)
        sampler = module((26, 3), (19, 2))                        # %3 = OpTypeSampler
        self.assertEqual(vulkan.header_flags(HAND, sampler), 0x02000020)

    def test_output_mask(self):
        self.assertEqual(struct.unpack_from("<I", vulkan.program_code(HAND, HAND), 76)[0], 1)
        outputs = ((22, 6, 32), (23, 7, 6, 4), (32, 8, 3, 7))     # float, vec4, Output pointer
        two = module(*outputs, (59, 8, 9, 3), (59, 8, 10, 3), (71, 9, 30, 0), (71, 10, 30, 1))
        self.assertEqual(vulkan.output_mask(two), 0b11)
        self.assertEqual(struct.unpack_from("<I", vulkan.program_code(HAND, two), 76)[0], 0b11)
        third = module(*outputs, (59, 8, 9, 3), (71, 9, 30, 2))
        self.assertEqual(vulkan.output_mask(third), 0b100)
        # an input at a location is not an output
        self.assertEqual(vulkan.output_mask(module(*outputs, (59, 8, 9, 1), (71, 9, 30, 1))), 0)

    def test_stage_hashes_tell_programs_apart(self):
        a = vulkan.program_code(HAND, HAND)
        b = vulkan.program_code(HAND, module((19, 2)))
        self.assertEqual(a[80:96], b[80:96])
        self.assertNotEqual(a[96:112], b[96:112])


class WriteProgram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.program, cls.resize = vulkan.write_program(glsl.translate_stage(VERTEX), glsl.translate_stage(FRAGMENT))

    def test_vertex_text(self):
        text = self.program.vertex
        self.assertTrue(text.startswith("#version 450\n"))
        self.assertIn("layout(set = 1, binding = 1, std140) uniform VGlobals {", text)
        self.assertIn("layout(offset = 16) vec4 hlslcc_mtx4x4unity_ObjectToWorld[4];", text)
        for location, name in ((0, "POSITION0"), (1, "TEXCOORD0"), (2, "COLOR0")):
            self.assertIn(f"layout(location = {location}) in highp", text.split(f"in_{name};")[0].splitlines()[-1])
        self.assertIn("highp vec3 vs_TEXCOORD1;", text)            # the fragment stage never reads it
        self.assertTrue(text.rstrip().endswith("xlat_main();\n    gl_Position.y = -gl_Position.y;\n}"))

    def test_fragment_text(self):
        text = self.program.fragment
        self.assertIn("layout(set = 1, binding = 0, std140) uniform PGlobals {", text)
        self.assertIn("layout(set = 0, binding = 0) uniform highp sampler2D _MainTex;", text)
        self.assertIn("layout(location = 0) out highp vec4 SV_Target0;", text)
        self.assertNotIn("gl_Position", text)

    def test_varyings_share_locations(self):
        vs, fs = self.program.vertex, self.program.fragment
        for name in ("vs_TEXCOORD0", "vs_COLOR0"):
            out_line = next(line for line in vs.splitlines() if line.endswith(f" {name};"))
            in_line = next(line for line in fs.splitlines() if line.endswith(f" {name};"))
            self.assertEqual(out_line.split(")")[0], in_line.split(")")[0])

    def test_parameters(self):
        params = self.program.params
        self.assertEqual(params.cbuffers[0].name, "")
        names = [cb.name for cb in params.cbuffers[1:]]
        self.assertTrue(names[0].startswith("PGlobals") and names[1].startswith("VGlobals"))
        self.assertEqual(names[0][len("PGlobals"):], names[1][len("VGlobals"):])
        vglobals = {p.name: p for p in params.cbuffers[2].params}
        self.assertEqual((vglobals["unity_ObjectToWorld"].is_matrix, vglobals["unity_ObjectToWorld"].offset), (1, 16))
        pglobals = {p.name: p for p in params.cbuffers[1].params}
        self.assertEqual([(p.offset, p.type) for p in (pglobals["_Cutoff"], pglobals["_Glow"], pglobals["_Mode"])],
                         [(0, 0), (16, 0), (32, 1)])
        self.assertEqual(params.cbuffers[1].size, 48)
        kinds = [(b.kind, b.index, b.extra) for b in params.bindings]
        self.assertEqual(kinds, [(KIND_TEXTURE, 8 << 24 | 0 << 16 | 0, [-1, 4]),
                                 (KIND_CBUFFER, 8 << 24 | 1 << 16 | 0, [0]),
                                 (KIND_CBUFFER, 4 << 24 | 1 << 16 | 1, [0])])


@unittest.skipIf(COMPILER is None, "no SPIR-V compiler (glslangValidator or the NDK's glslc)")
class ConvertWithVulkan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = convert_shader(synthetic_shader(), "6000.3.8f1", strict=False, vulkan_compiler=COMPILER)
        cls.pass_ = cls.out["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0]
        cls.blob = ShaderBlob.read(cls.out)

    def test_platforms(self):
        self.assertEqual(self.out["platforms"], [9, 18])
        self.assertEqual(self.out["stageCounts"], [1, 1])

    def test_vulkan_programs_follow_the_gl_ones_with_the_same_keywords(self):
        subs = self.pass_["progVertex"]["m_PlayerSubPrograms"][3]
        params = self.pass_["progVertex"]["m_ParameterBlobIndices"][3]
        gl = [s for s in subs if s["m_GpuProgramType"] == GPU_GLES3]
        vk = [s for s in subs if s["m_GpuProgramType"] == vulkan.GPU_VULKAN]
        self.assertEqual(subs, gl + vk)
        self.assertEqual([s["m_KeywordIndices"] for s in gl], [s["m_KeywordIndices"] for s in vk])
        self.assertEqual({tuple(sorted(KEYWORDS[k] for k in s["m_KeywordIndices"])) for s in vk},
                         {(), ("BAR",), ("FOO",), ("BAR", "FOO")})
        platform = self.blob.platforms[18]
        for s, p in zip(vk, params[len(gl):]):
            entry = ProgramEntry.parse(platform.entries[s["m_BlobIndex"]])
            self.assertEqual(entry.gpu_type, vulkan.GPU_VULKAN)
            self.assertEqual(entry.keywords, sorted(KEYWORDS[k] for k in s["m_KeywordIndices"]))
            self.assertEqual(entry.channel_mask, 0x1d)
            stages = vulkan.stages_of(entry.code)
            vertex, fragment = smolv.decode(stages["vertex"]), smolv.decode(stages["fragment"])
            self.assertEqual([o for op, o in spirv_words(vertex) if op == 15][0][0], 0)     # Vertex
            self.assertEqual([o for op, o in spirv_words(fragment) if op == 15][0][0], 4)   # Fragment
            self.assertEqual(struct.unpack_from("<I", entry.code)[0], 0x02000061)          # discards
            # Every resource binding the parameter entry names is where the SPIR-V puts it.
            entry_params = ParamEntry.parse(platform.entries[p]).params
            found = {}
            for stage_bit, spirv in ((4, vertex), (8, fragment)):
                for target, decos in decorations(spirv).items():
                    if 33 in decos:
                        found[(decos[34], decos[33])] = found.get((decos[34], decos[33]), 0) | stage_bit
            self.assertEqual({(b.index >> 16 & 0xFF, b.index & 0xFFFF): b.index >> 24 for b in entry_params.bindings},
                             found)

    def test_fragment_lists_stay_empty(self):
        self.assertEqual(self.pass_["progFragment"]["m_PlayerSubPrograms"], [[], [], [], []])


if __name__ == "__main__":
    unittest.main()
