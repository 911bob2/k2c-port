# SPDX-License-Identifier: AGPL-3.0-or-later
"""The translator checked against Unity's own GLES3 programs (skipped without the Unity editor).

The editor's resource files (``Editor/Data/Resources/unity default resources`` and ``unity
editor resources``) hold about a hundred shaders compiled for several platforms, Metal and
OpenGL ES 3 among them. Each shader is reduced to its Metal programs, converted, and the result
compared with Unity's GLES3 programs for the same keyword sets: the variants, the uniforms,
attributes, varyings, outputs and samplers each stage declares, and the parameter entries. The
programs are also compiled and linked with glslangValidator when it is available. Nothing from
the editor is stored in the repository; the files are read in place.
"""
import collections
import copy
import importlib.util
import os
import re
import unittest

from k2c import steam
from k2c.androidsdk import ToolError
from k2c.shaders import convert, glparams, validate
from k2c.shaders.blob import GPU_GLES3, GPU_METAL_FS, GPU_METAL_VS, PLATFORM_METAL, ShaderBlob, ProgramEntry
from k2c.unity import UnityEditor, data_unity_version

HAVE_UNITYPY = importlib.util.find_spec("UnityPy") is not None
GLSLANG = validate.find_glslang()
_BEYOND_ES30 = re.compile(r"sampler2DMS|samplerCubeArray|\bbuffer\s+\w+\s*\{|#version 3[12]0 es")
VR = {"STEREO_INSTANCING_ON", "STEREO_MULTIVIEW_ON", "UNITY_SINGLE_PASS_STEREO", "STEREO_CUBEMAP_RENDER_ON"}


def _editor():
    copy_ = steam.find_copy()
    version = os.environ.get("K2C_UNITY_VERSION") or (data_unity_version(copy_.macos_data) if copy_ else "6000.3.8f1")
    try:
        return UnityEditor.locate(version)
    except ToolError:
        return None


EDITOR = _editor()
RESOURCES = [EDITOR.data / "Resources" / name for name in ("unity default resources", "unity editor resources")] \
    if EDITOR else []


def editor_shaders():
    """(file name, decoded Shader) for every Shader in the editor resources with Metal and GLES3 programs."""
    import UnityPy                       # these files carry type trees, which k2c.sfile does not read
    for path in RESOURCES:
        env = UnityPy.load(str(path))
        for obj in env.objects:
            if obj.type.name == "Shader":
                value = obj.read_typetree()
                if PLATFORM_METAL in value["platforms"] and 9 in value["platforms"]:
                    yield path.name, value


def metal_only(shader: dict) -> dict:
    shader = copy.deepcopy(shader)
    blob = ShaderBlob.read(shader)
    for platform in list(blob.platforms):
        if platform != PLATFORM_METAL:
            del blob.platforms[platform]
            blob.stage_counts.pop(platform, None)
    blob.store(shader)
    for subshader in shader["m_ParsedForm"]["m_SubShaders"]:
        for pass_ in subshader["m_Passes"]:
            for stage in ("progVertex", "progFragment"):
                prog = pass_[stage]
                for tier, subs in enumerate(prog["m_PlayerSubPrograms"]):
                    keep = [(s, i) for s, i in zip(subs, prog["m_ParameterBlobIndices"][tier])
                            if s["m_GpuProgramType"] in (GPU_METAL_VS, GPU_METAL_FS)]
                    prog["m_PlayerSubPrograms"][tier] = [s for s, _ in keep]
                    prog["m_ParameterBlobIndices"][tier] = [i for _, i in keep]
    return shader


_DECL = re.compile(r"^(?:UNITY_LOCATION\((\d+)\)\s*)?(?:(?:flat|centroid)\s+)*(uniform|in|out|inout)\s+"
                   r"(?:(?:highp|mediump|lowp)\s+)*(\w+)\s+(\w+)(\[\w+\])?\s*;", re.M)
_MEMBER = re.compile(r"^\s*UNITY_UNIFORM\s+(\w+)\s+(\w+)(\[\w+\])?\s*;", re.M)
_FETCH = re.compile(r"#ifdef GL_EXT_shader_framebuffer_fetch\n(?:(?!#endif).)*?#else\n(.*?)#endif", re.S)


def interface(code: str) -> dict[str, set]:
    """What each stage declares: (qualifier, name, type, array or sampler unit), precision aside."""
    out = {}
    for stage, text in glparams.stages(code).items():
        text = _FETCH.sub(r"\1", text)
        items = set()
        for unit, qualifier, ty, name, array in _DECL.findall(text):
            if qualifier == "uniform" and "sampler" in ty:
                items.add(("sampler", name.replace("hlslcc_zcmp", ""), ty, unit))
            else:
                items.add((qualifier, name, ty, array))
        for ty, name, array in _MEMBER.findall(text):      # uniform block members count as uniforms
            if not name.startswith("Xhlslcc_UnusedX"):
                items.add(("uniform", name, ty, array))
        out[stage] = items
    return out


def gl_variants(shader: dict):
    """{(subshader, pass, tier, keyword indices): (program entry bytes, parameter entry bytes)}."""
    blob = ShaderBlob.read(shader).platforms[9]
    out = {}
    names = shader["m_ParsedForm"]["m_KeywordNames"]
    for s, subshader in enumerate(shader["m_ParsedForm"]["m_SubShaders"]):
        for p, pass_ in enumerate(subshader["m_Passes"]):
            prog = pass_["progVertex"]
            for tier, subs in enumerate(prog["m_PlayerSubPrograms"]):
                for sub, param in zip(subs, prog["m_ParameterBlobIndices"][tier]):
                    if sub["m_GpuProgramType"] != GPU_GLES3:
                        continue
                    keywords = tuple(sorted(sub["m_KeywordIndices"]))
                    if {names[k] for k in keywords} & VR:
                        continue
                    out[(s, p, tier, keywords)] = (blob.entries[sub["m_BlobIndex"]], blob.entries[param])
    return out


@unittest.skipIf(EDITOR is None, "no Unity editor install found (see k2c.unity.UnityEditor.locate)")
@unittest.skipUnless(HAVE_UNITYPY, "UnityPy is not installed in this Python (the k2c test command provides it)")
class AgainstUnitysGles3Programs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stats = collections.Counter()
        cls.mismatches = []
        cls.ours_programs, cls.unity_programs = [], []
        cls.unity_params = []           # (Unity's GL text, Unity's parameter entry)
        cache = convert._Cache()
        for file, shader in editor_shaders():
            name = shader["m_ParsedForm"]["m_Name"]
            result = convert.ShaderResult(file, 0, name)
            ours = convert.convert_shader(metal_only(shader), EDITOR.version, strict=False, result=result, cache=cache)
            cls.stats["shaders"] += 1
            unity_v, ours_v = gl_variants(shader), gl_variants(ours)
            for key, (u_prog, u_param) in unity_v.items():
                cls.unity_programs.append(ProgramEntry.parse(u_prog).code.decode())
                cls.unity_params.append((cls.unity_programs[-1], u_param))
                if key not in ours_v:
                    cls.stats["missing"] += 1
                    if not (result.failures or result.dropped):
                        cls.mismatches.append(f"{name} {key}: variant missing without a recorded reason")
                    continue
                o_prog, o_param = ours_v[key]
                unity_entry, ours_entry = ProgramEntry.parse(u_prog), ProgramEntry.parse(o_prog)
                cls.ours_programs.append(ours_entry.code.decode())
                cls.stats["variants"] += 1
                cls.stats["keywords same"] += unity_entry.keywords == ours_entry.keywords
                cls.stats["channels same"] += (unity_entry.channel_mask, unity_entry.channels) == \
                    (ours_entry.channel_mask, ours_entry.channels)
                cls.stats["params same"] += u_param == o_param
                a, b = interface(unity_entry.code.decode()), interface(ours_entry.code.decode())
                if a == b:
                    cls.stats["interface same"] += 1
                else:
                    cls.mismatches.append(f"{name} {key}: unity-only {sorted(set().union(*a.values()) - set().union(*b.values()))}"
                                          f" ours-only {sorted(set().union(*b.values()) - set().union(*a.values()))}")
        print(f"\n[shader oracle] {dict(cls.stats)}")
        for line in cls.mismatches[:10]:
            print("  ", line)

    def test_enough_was_compared(self):
        self.assertGreaterEqual(self.stats["shaders"], 50)
        self.assertGreaterEqual(self.stats["variants"], 150)
        self.assertLessEqual(self.stats["missing"], self.stats["variants"] // 10)

    def test_variant_keywords_and_vertex_channels(self):
        self.assertEqual(self.stats["keywords same"], self.stats["variants"])
        self.assertEqual(self.stats["channels same"], self.stats["variants"])

    def test_stage_interfaces_match(self):
        self.assertGreaterEqual(self.stats["interface same"], 0.98 * self.stats["variants"], self.mismatches[:10])
        self.assertFalse([m for m in self.mismatches if "without a recorded reason" in m])

    def test_parameter_entries_match(self):
        # Unity orders GL uniforms as the HLSL source declares them, which a Metal program does
        # not fully record; the remaining differences are such orderings (offsets differ only).
        self.assertGreaterEqual(self.stats["params same"], 0.9 * self.stats["variants"])

    def test_parameter_entries_from_unitys_own_text(self):
        same = sum(glparams.gl_parameters(text) == convert.ParamEntry.parse(param).params
                   for text, param in self.unity_params if self._derivable(text))
        derivable = sum(self._derivable(text) for text, _ in self.unity_params)
        self.assertGreaterEqual(same, 0.95 * derivable)

    @staticmethod
    def _derivable(text: str) -> bool:
        try:
            glparams.gl_parameters(text)
            return True
        except glparams.ParamsError:
            return False

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_translations_compile_and_link(self):
        failures = validate.check_programs(self.ours_programs, GLSLANG, threads=os.cpu_count() or 4)
        self.assertEqual(len(failures), 0, next(iter(failures.values()), ""))

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found")
    def test_validator_accepts_unitys_own_programs(self):
        # Unity's GLES3 list also holds programs for ES 3.1+ features (multisampled textures,
        # cube map arrays, storage buffers) that only load on such devices; those are left out.
        es30 = [code for code in self.unity_programs if not _BEYOND_ES30.search(code)]
        self.assertGreater(len(es30), 0.8 * len(self.unity_programs))
        failures = validate.check_programs(es30, GLSLANG, threads=os.cpu_count() or 4)
        self.assertEqual(len(failures), 0, next(iter(failures.values()), ""))


if __name__ == "__main__":
    unittest.main()
