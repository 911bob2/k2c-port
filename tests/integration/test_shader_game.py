# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shader conversion of the user's own copy of the game (skipped when it is not installed).

Every Shader object of the macOS build is converted, the serialized files are rewritten in
memory with the new objects, and the objects are decoded again; every GL program is compiled
and linked with glslangValidator when it is available. Nothing from the game is written to the
repository or to disk.
"""
import importlib.util
import os
import unittest

from k2c import steam, unitytypes
from k2c.sfile import SerializedFile
from k2c.shaders import convert_data, is_gl_program, validate
from k2c.shaders.blob import GPU_GLES3, ParamEntry, ProgramEntry, ShaderBlob

COPY = steam.find_copy()
DATA = COPY.macos_data if COPY else None
HAVE_UNITYPY = importlib.util.find_spec("UnityPy") is not None
GLSLANG = validate.find_glslang()


@unittest.skipIf(DATA is None, "the game's macOS build is not in the Steam library")
@unittest.skipUnless(HAVE_UNITYPY, "UnityPy is not installed in this Python (the k2c test command provides it)")
class GameShaders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.replacements, cls.report = convert_data(DATA)
        print("\n[game shaders] " + cls.report.summary().splitlines()[0] + "; " + cls.report.summary().splitlines()[1])

    def test_every_shader_is_handled(self):
        self.assertGreater(len(self.report.shaders), 50)
        self.assertFalse([s.name for s in self.report.shaders if s.status == "skipped"])
        converted = [s for s in self.report.shaders if s.status == "converted"]
        self.assertGreater(len(converted), 0.9 * len(self.report.shaders))

    def test_failures_name_the_construct(self):
        for shader in self.report.failed:
            for failure in shader.failures:
                self.assertRegex(failure, r"SubShader \d+ pass \d+ tier \d+ keywords .*: (vertex|fragment) stage")
                self.assertRegex(failure, r"GLSL ES|not supported|no GLSL ES")

    def test_rewritten_files_decode_with_platform_9_only(self):
        checked = programs = 0
        for relative, objects in self.replacements.items():
            original = SerializedFile.load(DATA / relative)
            rewritten = SerializedFile(original.rewrite(objects), relative)
            for entry in rewritten.by_class(unitytypes.CLASS_SHADER):
                if entry.path_id not in objects:
                    continue
                raw = rewritten.object_bytes(entry)
                self.assertEqual(raw, objects[entry.path_id])
                shader = unitytypes.decode(unitytypes.CLASS_SHADER, rewritten.unity_version, raw)
                self.assertEqual(shader["platforms"], [9])
                self.assertEqual(shader["stageCounts"], [1])
                blob = ShaderBlob.read(shader).platforms[9]
                for subshader in shader["m_ParsedForm"]["m_SubShaders"]:
                    for pass_ in subshader["m_Passes"]:
                        self.assertFalse(any(pass_["progFragment"]["m_PlayerSubPrograms"]))
                        prog = pass_["progVertex"]
                        for subs, params in zip(prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"]):
                            self.assertEqual(len(subs), len(params))
                            for sub, param in zip(subs, params):
                                self.assertEqual(sub["m_GpuProgramType"], GPU_GLES3)
                                self.assertTrue(is_gl_program(blob.entries[sub["m_BlobIndex"]]))
                                ProgramEntry.parse(blob.entries[sub["m_BlobIndex"]])
                                ParamEntry.parse(blob.entries[param])
                                programs += 1
                checked += 1
        self.assertEqual(checked, sum(len(o) for o in self.replacements.values()))
        self.assertGreater(programs, 100)

    def test_separately_blended_subshaders_are_followed_by_a_single_blend_copy(self):
        # GL ES devices without indexed blending (ES 3.1, the emulator) reject them; see docs/port/shaders.md
        copies = 0
        for relative, objects in self.replacements.items():
            rewritten = SerializedFile(SerializedFile.load(DATA / relative).rewrite(objects), relative)
            for entry in rewritten.by_class(unitytypes.CLASS_SHADER):
                if entry.path_id not in objects:
                    continue
                shader = unitytypes.decode(unitytypes.CLASS_SHADER, rewritten.unity_version, objects[entry.path_id])
                subshaders = shader["m_ParsedForm"]["m_SubShaders"]
                for index, subshader in enumerate(subshaders):
                    if not any(p["m_State"]["rtSeparateBlend"] for p in subshader["m_Passes"]):
                        continue
                    single = subshaders[index + 1]
                    for original, copy in zip(subshader["m_Passes"], single["m_Passes"]):
                        self.assertFalse(copy["m_State"]["rtSeparateBlend"])
                        self.assertEqual(copy["m_State"]["rtBlend1"], original["m_State"]["rtBlend0"])
                        self.assertEqual(copy["progVertex"], original["progVertex"])
                    copies += 1
        names = {s.name for s in self.report.shaders if any("is a copy" in n for n in s.notes)}
        self.assertIn("Custom/PowerSprite2", names)
        self.assertIn("Custom/CloudsCustom", names)
        self.assertGreaterEqual(copies, len(names))

    @unittest.skipIf(GLSLANG is None, "glslangValidator not found (Android SDK emulator, PATH or K2C_GLSLANG)")
    def test_every_program_compiles_and_links(self):
        codes = []
        for relative, objects in self.replacements.items():
            version = SerializedFile.load(DATA / relative).unity_version
            for raw in objects.values():
                shader = unitytypes.decode(unitytypes.CLASS_SHADER, version, raw)
                for entry in ShaderBlob.read(shader).platforms[9].entries:
                    if is_gl_program(entry):
                        codes.append(ProgramEntry.parse(entry).code.decode())
        failures = validate.check_programs(codes, GLSLANG, threads=os.cpu_count() or 4)
        self.assertEqual(len(failures), 0, next(iter(failures.values()), ""))


if __name__ == "__main__":
    unittest.main()
