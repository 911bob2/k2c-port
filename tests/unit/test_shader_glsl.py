# SPDX-License-Identifier: AGPL-3.0-or-later
"""MSL to GLSL ES translation, GL parameter entries and convention rewrites, on synthetic programs."""
import unittest

from k2c.shaders import conventions, convert, glparams, glsl, msl, validate

try:
    from .test_shader_samples import (FOG_LINES, FRAGMENT, FRAGMENT_FOG, SHADOW_LINES, VERTEX, fragment_with,
                                      vertex_with_body)
except ImportError:                      # discovered with tests/unit as the top-level folder
    from test_shader_samples import (FOG_LINES, FRAGMENT, FRAGMENT_FOG, SHADOW_LINES, VERTEX, fragment_with,
                                     vertex_with_body)

GLSLANG = validate.find_glslang()


def program(vs: str, fs: str):
    return convert._Cache().program(vs, fs)


class Parsing(unittest.TestCase):
    def test_parses_the_samples(self):
        for source, stage in ((VERTEX, "vertex"), (FRAGMENT, "fragment"), (FRAGMENT_FOG, "fragment")):
            parsed = msl.parse(source)
            self.assertEqual(parsed.entry.stage, stage)
            self.assertEqual(parsed.entry.name, "xlatMtlMain")
        self.assertIn("FGlobals_Type", msl.parse(FRAGMENT).structs)

    def test_unknown_preprocessor_lines_are_rejected(self):
        with self.assertRaises(msl.MslError):
            msl.parse("#define X 1\n" + VERTEX)


class Translation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text, cls.notes, cls.found = program(VERTEX, FRAGMENT)
        cls.stages = glparams.stages(cls.text)

    def test_layout_of_a_unity_gles3_program(self):
        self.assertTrue(self.text.startswith("#ifdef VERTEX\n#version 300 es\n"))
        self.assertIn("#endif\n#ifdef FRAGMENT\n#version 300 es\n", self.text)
        self.assertTrue(self.text.endswith("#endif\n"))
        self.assertIn("precision highp float;", self.stages["FRAGMENT"])

    def test_interface(self):
        vs, fs = self.stages["VERTEX"], self.stages["FRAGMENT"]
        self.assertIn("in highp vec4 in_POSITION0;", vs)
        self.assertIn("in highp vec2 in_TEXCOORD0;", vs)
        self.assertIn("out highp vec2 vs_TEXCOORD0;", vs)
        self.assertIn("in highp vec2 vs_TEXCOORD0;", fs)
        self.assertIn("uniform \tvec4 hlslcc_mtx4x4unity_MatrixVP[4];", vs)
        self.assertIn("UNITY_LOCATION(0) uniform highp sampler2D _MainTex;", fs)
        self.assertIn("layout(location = 0) out highp vec4 SV_Target0;", fs)
        self.assertIn("uniform \tint _Mode;", fs)

    def test_a_varying_the_fragment_stage_never_reads_is_not_an_output(self):
        self.assertIn("\nhighp vec3 vs_TEXCOORD1;", self.stages["VERTEX"])
        self.assertNotIn("vs_TEXCOORD1", self.stages["FRAGMENT"])

    def test_expressions(self):
        vs, fs = self.stages["VERTEX"], self.stages["FRAGMENT"]
        self.assertIn("gl_Position = hlslcc_mtx4x4unity_MatrixVP[0] * u_xlat0.xxxx + u_xlat1;", vs)
        self.assertNotIn("fma", vs)
        self.assertIn("texture(_MainTex, vs_TEXCOORD0.xy)", fs)
        self.assertIn("discard;", fs)
        self.assertIn("lessThan(u_xlat0, _Glow)", fs)
        self.assertIn("mix(u_xlat0, _Glow, u_xlatb2)", fs)
        self.assertIn("floatBitsToUint(u_xlat0.x)", fs)
        self.assertIn("clamp(u_xlat0.x, 0.0, 1.0)", fs)

    def test_parameter_entry(self):
        params = glparams.gl_parameters(self.text)
        names = [cb.name for cb in params.cbuffers]
        self.assertEqual(names, ["", "$Globals"])
        members = {p.name: p for p in params.cbuffers[1].params}
        self.assertEqual(members["_Mode"].type, 5)
        self.assertEqual(members["unity_MatrixVP"].is_matrix, 1)
        bindings = [(b.name, b.kind, b.index) for b in params.bindings]
        self.assertEqual(bindings, [("_MainTex", 0, 0), ("$Globals", 1, 0)])

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_compiles_and_links(self):
        self.assertIsNone(validate.check_program(self.text, GLSLANG))


VERTEX_TEXTURE = VERTEX.replace(
    "    Mtl_VertexIn input [[ stage_in ]])",
    "    sampler sampler_HeightTex [[ sampler (0) ]],\n"
    "    texture2d<float, access::sample > _HeightTex [[ texture(0) ]] ,\n"
    "    Mtl_VertexIn input [[ stage_in ]])").replace(
    "    output.COLOR0 = input.COLOR0 * VGlobals._Tint;",
    "    output.COLOR0 = input.COLOR0 * _HeightTex.sample(sampler_HeightTex, float2(0.5, 0.5), level(0.0));")


class TextureUnits(unittest.TestCase):
    def test_a_vertex_texture_does_not_share_a_fragment_textures_unit(self):
        # Metal numbers each stage's textures from 0; GL units are per program.
        text, _, _ = program(VERTEX_TEXTURE, FRAGMENT)
        stages = glparams.stages(text)
        self.assertIn("UNITY_LOCATION(1) uniform highp sampler2D _HeightTex;", stages["VERTEX"])
        self.assertIn("UNITY_LOCATION(0) uniform highp sampler2D _MainTex;", stages["FRAGMENT"])
        units = {b.name: b.index for b in glparams.gl_parameters(text).bindings if b.kind == 0}
        self.assertEqual(units, {"_MainTex": 0, "_HeightTex": 1})

    def test_a_texture_both_stages_sample_keeps_one_unit(self):
        vertex = glsl.translate_stage(VERTEX_TEXTURE.replace("_HeightTex", "_MainTex"))
        fragment = glsl.translate_stage(FRAGMENT)
        self.assertEqual(glsl.vertex_units(vertex, fragment), {"_MainTex": 0})

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_compiles_and_links(self):
        self.assertIsNone(validate.check_program(program(VERTEX_TEXTURE, FRAGMENT)[0], GLSLANG))


class FilledOutputs(unittest.TestCase):
    """The browser build: WebGL 2 drops a draw into a framebuffer with a draw buffer the fragment
    shader has no output for, so every fragment stage gets outputs up to convert.WEBGL_OUTPUTS."""

    @classmethod
    def setUpClass(cls):
        cls.plain = program(VERTEX, FRAGMENT)[0]
        cls.text = convert._Cache(convert.WEBGL_OUTPUTS).program(VERTEX, FRAGMENT)[0]
        cls.fragment = glparams.stages(cls.text)["FRAGMENT"]

    def test_the_missing_outputs_are_declared_and_written_transparent_black(self):
        fs = self.fragment
        self.assertIn("layout(location = 0) out highp vec4 SV_Target0;", fs)
        self.assertNotIn("k2c_Target0", fs)
        for location in (1, 2, 3):
            self.assertIn(f"layout(location = {location}) out highp vec4 k2c_Target{location};", fs)
            self.assertIn(f"    k2c_Target{location} = vec4(0.0);", fs)
        # at the start of main, so a discard or an early return cannot skip them
        self.assertLess(fs.index("void main()"), fs.index("k2c_Target1 = vec4(0.0);"))
        self.assertLess(fs.index("k2c_Target3 = vec4(0.0);"), fs.index("discard;"))
        self.assertNotIn("k2c_Target", glparams.stages(self.text)["VERTEX"])

    def test_the_parameter_entry_is_unchanged(self):
        filled, plain = glparams.gl_parameters(self.text), glparams.gl_parameters(self.plain)
        self.assertEqual([(b.name, b.kind, b.index) for b in filled.bindings],
                         [(b.name, b.kind, b.index) for b in plain.bindings])
        self.assertEqual([[p.name for p in cb.params] for cb in filled.cbuffers],
                         [[p.name for p in cb.params] for cb in plain.cbuffers])

    def test_other_builds_keep_their_programs(self):
        self.assertNotIn("k2c_Target", self.plain)
        self.assertEqual(convert._Cache(0).program(VERTEX, FRAGMENT)[0], self.plain)

    def test_only_the_missing_locations_of_a_fragment_stage_that_writes_colour(self):
        ty = glsl.Ty("float", 4)
        self.assertEqual(glsl.missing_outputs(glsl.Stage("fragment", outputs={0: ("a", ty), 2: ("b", ty)}), 4),
                         [1, 3])
        self.assertEqual(glsl.missing_outputs(glsl.Stage("fragment", outputs={0: ("a", ty)}), 0), [])
        self.assertEqual(glsl.missing_outputs(glsl.Stage("fragment"), 4), [])       # depth only
        self.assertEqual(glsl.missing_outputs(glsl.Stage("vertex"), 4), [])

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_compiles_and_links(self):
        self.assertIsNone(validate.check_program(self.text, GLSLANG))


class Unsupported(unittest.TestCase):
    def assertFails(self, fs: str, *fragments: str):
        with self.assertRaises(glsl.TranslationError) as caught:
            program(VERTEX, fs)
        for fragment in fragments:
            self.assertIn(fragment, str(caught.exception))

    def test_multisampled_texture(self):
        self.assertFails(fragment_with("texture2d_ms<float, access::read > _MainTex [[ texture(0) ]]", ""),
                         "fragment stage", "_MainTex", "GLSL ES 3.10")

    def test_cube_map_array(self):
        self.assertFails(fragment_with("texturecube_array<float, access::sample > _MainTex [[ texture(0) ]]", ""),
                         "cube map arrays")

    def test_gather(self):
        self.assertFails(fragment_with("texture2d<float, access::sample > _MainTex [[ texture(0) ]]",
                                       "u_xlat0 = _MainTex.gather(sampler_MainTex, float2(0.5, 0.5));"),
                         "line", "gather")


class Conventions(unittest.TestCase):
    def test_reversed_z_fog_distance_becomes_the_gl_form(self):
        text, _, found = program(vertex_with_body(FOG_LINES), FRAGMENT_FOG)
        vs = glparams.stages(text)["VERTEX"]
        self.assertIn("u_xlat1.x = u_xlat0.z;", vs)
        self.assertNotIn("_ProjectionParams", vs)          # the uniform goes with its last use
        self.assertTrue(any("fog distance" in item for item in found))

    def test_shadow_caster_bias_becomes_the_gl_form(self):
        text, _, found = program(vertex_with_body(SHADOW_LINES), FRAGMENT_FOG)
        vs = glparams.stages(text)["VERTEX"]
        self.assertIn("u_xlat1.x = clamp(u_xlat1.x, 0.0, 1.0);", vs)
        self.assertIn("u_xlat1.x = max(u_xlat2, -u_xlat0.w);", vs)
        self.assertNotIn("min(", vs)
        self.assertEqual(sum(item.startswith("rewritten:") for item in found), 2)
        self.assertFalse(any(item.startswith("check:") for item in found))

    def test_unrecognised_near_plane_math_is_reported(self):
        lines = """    output.mtl_Position = u_xlat0;
    output.TEXCOORD1 = u_xlat0.z * VGlobals._ProjectionParams.z;"""
        _, _, found = program(vertex_with_body(lines), FRAGMENT_FOG)
        self.assertTrue(any(item.startswith("check:") and "_ProjectionParams" in item for item in found))

    def test_rewrite_leaves_other_code_alone(self):
        stage = glsl.translate_stage(VERTEX)
        body = list(stage.body)
        self.assertEqual(conventions.rewrite(stage), [])
        self.assertEqual(stage.body, body)

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found")
    def test_rewritten_programs_compile(self):
        for lines in (FOG_LINES, SHADOW_LINES):
            text, _, _ = program(vertex_with_body(lines), FRAGMENT_FOG)
            self.assertIsNone(validate.check_program(text, GLSLANG))


if __name__ == "__main__":
    unittest.main()
