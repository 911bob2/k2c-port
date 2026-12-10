# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shader-object conversion on a synthetic decoded Shader, and the built-in define sets."""
import copy
import unittest

from k2c.shaders import ShaderConversionError, ShaderResult, convert_shader, defines, is_gl_program
from k2c.shaders.blob import (GPU_GLES3, GPU_METAL_FS, GPU_METAL_VS, SERIALIZER, ParamEntry, Parameters, PlatformBlob,
                              ProgramEntry, ShaderBlob)

try:
    from .test_shader_blob import metal_code
    from .test_shader_samples import FRAGMENT, VERTEX, fragment_with
except ImportError:
    from test_shader_blob import metal_code
    from test_shader_samples import FRAGMENT, VERTEX, fragment_with

KEYWORDS = ["FOO", "BAR", "INSTANCING_ON", "STEREO_INSTANCING_ON", "BROKEN"]
FOO, BAR, INST, STEREO, BROKEN = range(5)
MS_FRAGMENT = fragment_with("texture2d_ms<float, access::read > _MainTex [[ texture(0) ]]", "")


def sub(index, keywords, gpu):
    return {"m_BlobIndex": index, "m_KeywordIndices": list(keywords), "m_ShaderRequirements": 33,
            "m_GpuProgramType": gpu}


def prog(subs, params, mask):
    return {"m_PlayerSubPrograms": [[], [], [], subs], "m_ParameterBlobIndices": [[], [], [], params],
            "m_SerializedKeywordStateMask": mask,
            "m_CommonParameters": {"m_VectorParams": [{"m_Name": "_Tint"}], "m_TextureParams": []}}


def blend(src, dst):
    return {"srcBlend": {"val": src, "name": "<noninit>"}, "destBlend": {"val": dst, "name": "<noninit>"},
            "colMask": {"val": 15.0, "name": "<noninit>"}}


def pass_state(*targets):
    """A pass state blending target i with ``targets[i]`` (the rest like the last), per target if they differ."""
    targets = list(targets) + [targets[-1]] * (8 - len(targets))
    state = {f"rtBlend{i}": blend(*target) for i, target in enumerate(targets)}
    state["rtSeparateBlend"] = len(set(targets)) > 1
    return state


def synthetic_shader(fragment_variants=None, state=None):
    """A Metal-only Shader: vertex variants {}, {FOO}, {INSTANCING_ON} (untranslatable), {STEREO};
    fragment variants {}, {BAR}, unless ``fragment_variants`` lists (keywords, source) pairs.
    Its pass blends SrcAlpha/OneMinusSrcAlpha unless ``state`` says otherwise."""
    entries = [ParamEntry(SERIALIZER, Parameters()).serialize()]

    def add(source, gpu, keywords):
        entries.append(ProgramEntry(SERIALIZER, gpu, [1, 2, 3, 4], sorted(KEYWORDS[k] for k in keywords),
                                    metal_code(source), 0x1d if gpu == GPU_METAL_VS else 0).serialize())
        return len(entries) - 1

    vertex = [sub(add(VERTEX, GPU_METAL_VS, k), k, GPU_METAL_VS) for k in ([], [FOO], [STEREO])]
    vertex.append(sub(add(VERTEX.replace("float4 _Tint;", "float4 _Tint;\n    float4 _Extra;").replace(
        "constant VGlobals_Type& VGlobals [[ buffer(0) ]],",
        "constant VGlobals_Type& VGlobals [[ buffer(0) ]],\n    texture2d_ms<float, access::read > _T [[ texture(0) ]],"),
        GPU_METAL_VS, [INST]), [INST], GPU_METAL_VS))
    fragment_variants = fragment_variants or [([], FRAGMENT), ([BAR], FRAGMENT.replace("_Glow", "_Glow2"))]
    fragment = [sub(add(source, GPU_METAL_FS, k), k, GPU_METAL_FS) for k, source in fragment_variants]
    shader = {
        "m_ParsedForm": {"m_Name": "Test/Synthetic", "m_KeywordNames": KEYWORDS,
                         "m_SubShaders": [{"m_Passes": [{
                             "progVertex": prog(vertex, [0] * len(vertex), [FOO, INST, STEREO]),
                             "progFragment": prog(fragment, [0] * len(fragment),
                                                  sorted({k for ks, _ in fragment_variants for k in ks})),
                             "m_HasInstancingVariant": True, "m_HasProceduralInstancingVariant": False,
                             "m_State": state or pass_state((5.0, 10.0))}]}]},
        "platforms": [], "offsets": [], "compressedLengths": [], "decompressedLengths": [], "compressedBlob": b"",
        "stageCounts": [],
    }
    ShaderBlob({14: PlatformBlob(entries, [0] * len(entries))}, {14: 2}).store(shader)
    return shader


class ConvertShader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = synthetic_shader()
        cls.before = copy.deepcopy(cls.source)
        cls.result = ShaderResult("test", 1, "Test/Synthetic")
        cls.out = convert_shader(cls.source, "6000.3.8f1", result=cls.result)
        cls.pass_ = cls.out["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0]
        cls.blob = ShaderBlob.read(cls.out).platforms[9]

    def test_input_is_left_alone(self):
        self.assertEqual(self.source, self.before)

    def test_platform_and_stage_count(self):
        self.assertEqual(self.out["platforms"], [9])
        self.assertEqual(self.out["stageCounts"], [1])

    def test_variants_pair_stages_by_the_keywords_they_use(self):
        subs = self.pass_["progVertex"]["m_PlayerSubPrograms"][3]
        names = sorted(tuple(sorted(KEYWORDS[k] for k in s["m_KeywordIndices"])) for s in subs)
        self.assertEqual(names, [(), ("BAR",), ("BAR", "FOO"), ("FOO",)])
        for s in subs:
            self.assertEqual(s["m_GpuProgramType"], GPU_GLES3)
            entry = ProgramEntry.parse(self.blob.entries[s["m_BlobIndex"]])
            self.assertEqual(entry.keywords, sorted(KEYWORDS[k] for k in s["m_KeywordIndices"]))
            self.assertEqual(entry.channel_mask, 0x1d)
            self.assertTrue(is_gl_program(self.blob.entries[s["m_BlobIndex"]]))
        params = self.pass_["progVertex"]["m_ParameterBlobIndices"][3]
        self.assertEqual(len(params), len(subs))
        for index in params:
            self.assertFalse(is_gl_program(self.blob.entries[index]))
            ParamEntry.parse(self.blob.entries[index])

    def test_fragment_lists_emptied_and_masks_merged(self):
        self.assertEqual(self.pass_["progFragment"]["m_PlayerSubPrograms"], [[], [], [], []])
        self.assertEqual(self.pass_["progVertex"]["m_SerializedKeywordStateMask"], [FOO, BAR, INST, STEREO])
        self.assertEqual(self.pass_["progVertex"]["m_CommonParameters"]["m_VectorParams"], [])

    def test_untranslatable_instancing_and_stereo_variants_are_dropped(self):
        self.assertFalse(self.pass_["m_HasInstancingVariant"])
        dropped = " | ".join(self.result.dropped)
        self.assertIn("INSTANCING_ON", dropped)
        self.assertIn("stereo", dropped)
        self.assertEqual(self.result.status, "converted")
        self.assertEqual(self.result.variants, 4)

    def test_writes_back_equal(self):
        again = copy.deepcopy(self.out)
        ShaderBlob.read(again).store(again)
        self.assertEqual(again, self.out)

    def test_all_tiers(self):
        out = convert_shader(synthetic_shader(), "6000.3.8f1", all_tiers=True)
        lists = out["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0]["progVertex"]["m_PlayerSubPrograms"]
        self.assertEqual([len(x) for x in lists], [4, 4, 4, 4])

    def test_failure_names_shader_pass_keywords_and_construct(self):
        shader = synthetic_shader([([], FRAGMENT), ([BROKEN], MS_FRAGMENT)])
        with self.assertRaises(ShaderConversionError) as caught:
            convert_shader(shader, "6000.3.8f1")
        message = str(caught.exception)
        for part in ("Test/Synthetic", "SubShader 0 pass 0", "BROKEN", "multisampled"):
            self.assertIn(part, message)

    def test_lenient_failure_empties_the_subshader(self):
        shader = synthetic_shader([([], FRAGMENT), ([BROKEN], MS_FRAGMENT)])
        result = ShaderResult("test", 1, "Test/Synthetic")
        out = convert_shader(shader, "6000.3.8f1", strict=False, result=result)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.failures)
        self.assertEqual(out["platforms"], [9])
        self.assertEqual(out["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0]["progVertex"]["m_PlayerSubPrograms"],
                         [[], [], [], []])

    def test_needs_metal_programs(self):
        with self.assertRaises(ShaderConversionError):
            convert_shader(self.out, "6000.3.8f1")


class PerTargetBlend(unittest.TestCase):
    """A SubShader blending render targets separately gets a single-blend copy after it."""

    @classmethod
    def setUpClass(cls):
        cls.result = ShaderResult("test", 1, "Test/Synthetic")
        cls.out = convert_shader(synthetic_shader(state=pass_state((5.0, 10.0), (1.0, 0.0))), "6000.3.8f1",
                                 result=cls.result)
        cls.subshaders = cls.out["m_ParsedForm"]["m_SubShaders"]

    def test_the_original_comes_first_and_is_unchanged(self):
        self.assertEqual(len(self.subshaders), 2)
        state = self.subshaders[0]["m_Passes"][0]["m_State"]
        self.assertTrue(state["rtSeparateBlend"])
        self.assertEqual(state["rtBlend1"], blend(1.0, 0.0))

    def test_the_copy_blends_every_target_like_the_first(self):
        state = self.subshaders[1]["m_Passes"][0]["m_State"]
        self.assertFalse(state["rtSeparateBlend"])
        for i in range(8):
            self.assertEqual(state[f"rtBlend{i}"], blend(5.0, 10.0))
        self.assertTrue(any("SubShader 1 is a copy" in note for note in self.result.notes))

    def test_the_copy_shares_the_gl_programs(self):
        original, single = (s["m_Passes"][0]["progVertex"] for s in self.subshaders)
        self.assertEqual(single["m_PlayerSubPrograms"], original["m_PlayerSubPrograms"])
        self.assertEqual(single["m_ParameterBlobIndices"], original["m_ParameterBlobIndices"])
        self.assertTrue(all(s["m_GpuProgramType"] == GPU_GLES3 for s in single["m_PlayerSubPrograms"][3]))

    def test_one_blend_for_all_targets_adds_nothing(self):
        out = convert_shader(synthetic_shader(), "6000.3.8f1")
        self.assertEqual(len(out["m_ParsedForm"]["m_SubShaders"]), 1)

    def test_a_following_subshader_keeps_its_place_after_the_copy(self):
        from k2c.shaders.convert import add_single_blend_subshaders
        separate = {"m_Passes": [{"m_State": pass_state((5.0, 10.0), (1.0, 0.0))}], "m_LOD": 300}
        plain = {"m_Passes": [{"m_State": pass_state((1.0, 0.0))}], "m_LOD": 100}
        parsed = {"m_SubShaders": [separate, plain]}
        notes = add_single_blend_subshaders(parsed)
        self.assertEqual([s["m_LOD"] for s in parsed["m_SubShaders"]], [300, 300, 100])
        self.assertEqual([s["m_Passes"][0]["m_State"]["rtSeparateBlend"] for s in parsed["m_SubShaders"]],
                         [True, False, False])
        self.assertEqual(len(notes), 1)


class Defines(unittest.TestCase):
    def test_names_and_bits(self):
        words = defines.encode(["UNITY_NO_DXT5nm", "SHADER_API_DESKTOP", "UNITY_PLATFORM_SUPPORTS_DEPTH_FETCH"])
        self.assertEqual(words, [1 | 1 << 18, 1 << 6])
        self.assertEqual(defines.decode(words),
                         ["UNITY_NO_DXT5nm", "SHADER_API_DESKTOP", "UNITY_PLATFORM_SUPPORTS_DEPTH_FETCH"])
        self.assertEqual(defines.decode([0, 1 << 20]), ["bit52"])

    def test_gles3_set_is_the_metal_set(self):
        words = defines.encode(["UNITY_COLORSPACE_GAMMA", "UNITY_LIGHTMAP_RGBM_ENCODING"])
        self.assertEqual(defines.gles3_defines(words), words)


if __name__ == "__main__":
    unittest.main()
