# SPDX-License-Identifier: AGPL-3.0-or-later
"""SMOL-V encoding of SPIR-V modules (k2c.shaders.smolv).

The modules are written here (a hand-assembled one, and GLSL compiled with glslangValidator
when it is available). Unity's own SMOL-V programs are checked in
tests/integration/test_shader_vulkan.py.
"""
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c.shaders import smolv, validate

GLSLANG = validate.find_glslang()


def module(*instructions, bound=40) -> bytes:
    words = [smolv.SPIRV_MAGIC, 0x00010000, 0x0008000B, bound, 0]
    for opcode, *operands in instructions:
        words.append(((len(operands) + 1) << 16) | opcode)
        words.extend(operands)
    return struct.pack(f"<{len(words)}I", *words)


def text(s: str) -> list[int]:
    raw = s.encode() + b"\0" * (4 - len(s) % 4)
    return list(struct.unpack(f"<{len(raw) // 4}I", raw))


# A fragment shader that writes a constant colour, with a uniform block, a swizzle and a few
# decorations, assembled by hand.
HAND = module(
    (17, 1),                                         # OpCapability Shader
    (11, 1, *text("GLSL.std.450")),                  # OpExtInstImport
    (14, 0, 1),                                      # OpMemoryModel Logical GLSL450
    (15, 4, 4, *text("main"), 9),                    # OpEntryPoint Fragment %4 "main" %9
    (16, 4, 7),                                      # OpExecutionMode OriginUpperLeft
    (5, 4, *text("main")),                           # OpName
    (71, 9, 30, 0),                                  # OpDecorate %9 Location 0
    (72, 12, 0, 35, 0),                              # OpMemberDecorate %12 0 Offset 0
    (72, 12, 1, 35, 16),                             # OpMemberDecorate %12 1 Offset 16
    (72, 12, 1, 7, 16),                              # OpMemberDecorate %12 1 MatrixStride 16
    (72, 12, 1, 5),                                  # OpMemberDecorate %12 1 ColMajor
    (71, 12, 2),                                     # OpDecorate %12 Block
    (71, 14, 34, 1),                                 # OpDecorate %14 DescriptorSet 1
    (71, 14, 33, 0),                                 # OpDecorate %14 Binding 0
    (19, 2),                                         # %2 = OpTypeVoid
    (33, 3, 2),                                      # %3 = OpTypeFunction %2
    (22, 6, 32),                                     # %6 = OpTypeFloat 32
    (23, 7, 6, 4),                                   # %7 = OpTypeVector %6 4
    (32, 8, 3, 7),                                   # %8 = OpTypePointer Output %7
    (59, 8, 9, 3),                                   # %9 = OpVariable %8 Output
    (24, 11, 7, 4),                                  # %11 = OpTypeMatrix %7 4
    (30, 12, 7, 11),                                 # %12 = OpTypeStruct %7 %11
    (32, 13, 2, 12),                                 # %13 = OpTypePointer Uniform %12
    (59, 13, 14, 2),                                 # %14 = OpVariable %13 Uniform
    (21, 15, 32, 1),                                 # %15 = OpTypeInt 32 1
    (43, 15, 16, 0),                                 # %16 = OpConstant %15 0
    (32, 17, 2, 7),                                  # %17 = OpTypePointer Uniform %7
    (43, 6, 18, 0x3F800000),                         # %18 = OpConstant %6 1.0
    (54, 2, 4, 0, 3),                                # %4 = OpFunction %2 None %3
    (248, 5),                                        # %5 = OpLabel
    (65, 17, 19, 14, 16),                            # %19 = OpAccessChain %17 %14 %16
    (61, 7, 20, 19),                                 # %20 = OpLoad %7 %19
    (79, 7, 21, 20, 20, 2, 1, 0, 3),                 # %21 = OpVectorShuffle %7 %20 %20 2 1 0 3
    (79, 7, 22, 21, 20, 0, 5, 1, 7),                 # %22 = OpVectorShuffle (components > 3)
    (142, 7, 23, 22, 18),                            # %23 = OpVectorTimesScalar %7 %22 %18
    (62, 9, 23),                                     # OpStore %9 %23
    (253,),                                          # OpReturn
    (56,),                                           # OpFunctionEnd
)

VERTEX = """#version 450
layout(set = 1, binding = 0) uniform VGlobals { mat4 unity_ObjectToWorld; mat4 unity_MatrixVP; vec4 _MainTex_ST; };
layout(location = 0) in vec4 in_POSITION0;
layout(location = 1) in vec2 in_TEXCOORD0;
layout(location = 2) in vec4 in_COLOR0;
layout(location = 0) out vec2 vs_TEXCOORD0;
layout(location = 1) out vec4 vs_COLOR0;
void main() {
    vec4 world = unity_ObjectToWorld * vec4(in_POSITION0.xyz, 1.0);
    gl_Position = unity_MatrixVP * world;
    vs_TEXCOORD0 = in_TEXCOORD0 * _MainTex_ST.xy + _MainTex_ST.zw;
    vs_COLOR0 = in_COLOR0.zyxw;
}
"""

FRAGMENT = """#version 450
layout(set = 0, binding = 0) uniform sampler2D _MainTex;
layout(set = 1, binding = 0) uniform FGlobals { vec4 _Color; float _Cutoff; };
layout(location = 0) in vec2 vs_TEXCOORD0;
layout(location = 1) in vec4 vs_COLOR0;
layout(location = 0) out vec4 SV_Target0;
void main() {
    vec4 c = texture(_MainTex, vs_TEXCOORD0) * vs_COLOR0 * _Color;
    for (int i = 0; i < 3; ++i) { if (c[i] < _Cutoff) discard; }
    SV_Target0 = vec4(c.rgb * c.a, c.a);
}
"""


class Smolv(unittest.TestCase):
    def test_hand_assembled_module_round_trips(self):
        encoded = smolv.encode(HAND)
        self.assertTrue(smolv.is_smolv(encoded))
        self.assertEqual(smolv.decoded_size(encoded), len(HAND))
        self.assertEqual(smolv.decode(encoded), HAND)
        self.assertLess(len(encoded), len(HAND))

    def test_header(self):
        encoded = smolv.encode(HAND)
        magic, version, generator, bound, schema, size = struct.unpack_from("<6I", encoded)
        self.assertEqual(encoded[:4], b"LOMS")
        self.assertEqual(version, 0x01010000)      # SMOL-V 1, SPIR-V 1.0: what Unity's programs carry
        self.assertEqual((generator, bound, schema, size), (0x0008000B, 40, 0, len(HAND)))

    def test_rejects_what_is_not_spirv_or_smolv(self):
        with self.assertRaises(smolv.SmolvError):
            smolv.encode(b"\0" * 20)
        with self.assertRaises(smolv.SmolvError):
            smolv.decode(HAND)
        with self.assertRaises(smolv.SmolvError):
            smolv.decode(smolv.encode(HAND)[:-3])

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_glslang_modules_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            for stage, source in (("vert", VERTEX), ("frag", FRAGMENT)):
                src = Path(tmp) / f"s.{stage}"
                src.write_text(source, encoding="utf-8")
                out = Path(tmp) / f"{stage}.spv"
                proc = subprocess.run([str(GLSLANG), "-V", "-o", str(out), str(src)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                spirv = out.read_bytes()
                encoded = smolv.encode(spirv)
                self.assertEqual(smolv.decode(encoded), spirv, stage)
                self.assertLess(len(encoded), len(spirv) * 0.6, stage)


if __name__ == "__main__":
    unittest.main()
