# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Vulkan program layout (k2c.shaders.vulkan, docs/port/shaders.md) against Unity's own programs,
and the Vulkan programs made for the user's copy of the game.

Unity's: the Android player's ``unity default resources`` (read in place, skipped without the
Unity editor) and, with UnityPy, the editor's two resource files. Every Vulkan program there
must fit the documented header, SMOL-V must decode and encode back to the same bytes, the
parameter entry's binding indices must name the descriptor set, binding and stages the SPIR-V
declares, and the channel list the vertex input locations. The game's programs (skipped without
the game or a SPIR-V compiler) must satisfy the same, and pass spirv-val when the NDK has it.
Nothing from either is written to the repository.
"""
import importlib.util
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c import steam, unitytypes
from k2c.sfile import SerializedFile
from k2c.shaders import convert_data, smolv, vulkan
from k2c.shaders.blob import PLATFORM_VULKAN, BlobError, ParamEntry, ShaderBlob

try:
    from ..unit.test_shader_vulkan import decorations, spirv_words
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit"))
    from test_shader_vulkan import decorations, spirv_words

try:
    from .test_shader_oracle import EDITOR, RESOURCES
except ImportError:
    from test_shader_oracle import EDITOR, RESOURCES

HAVE_UNITYPY = importlib.util.find_spec("UnityPy") is not None
COPY = steam.find_copy()
DATA = COPY.macos_data if COPY else None
COMPILER = vulkan.find_compiler()


def _spirv_val() -> Path | None:
    compiler = vulkan.find_compiler()
    if compiler is not None:
        for candidate in sorted(compiler.parent.glob("spirv-val*")):
            return candidate
    for root in Path.home().glob("AppData/Local/Android/Sdk/ndk/*/shader-tools/*"):
        for candidate in root.glob("spirv-val*"):
            return candidate
    return None


SPIRV_VAL = _spirv_val()


def unity_shaders():
    """Decoded Shaders with Vulkan programs from the Unity editor's resource files."""
    if EDITOR is None:
        return
    android = EDITOR.android_player / "Data" / "Resources" / "unity default resources"
    if android.is_file():
        sfile = SerializedFile.load(android)
        for entry in sfile.by_class(unitytypes.CLASS_SHADER):
            shader = unitytypes.decode(unitytypes.CLASS_SHADER, sfile.unity_version, sfile.object_bytes(entry))
            if PLATFORM_VULKAN in shader["platforms"]:
                yield shader
    if HAVE_UNITYPY:
        import UnityPy
        for path in RESOURCES:
            for obj in UnityPy.load(str(path)).objects:
                if obj.type.name == "Shader":
                    shader = obj.read_typetree()
                    if PLATFORM_VULKAN in shader["platforms"]:
                        yield shader


def vulkan_programs(shader: dict):
    """(program entry, parameter entry or None) for every Vulkan subprogram a Shader lists."""
    platform = ShaderBlob.read(shader).platforms.get(PLATFORM_VULKAN)
    if platform is None:
        return
    for subshader in shader["m_ParsedForm"]["m_SubShaders"]:
        for pass_ in subshader["m_Passes"]:
            prog = pass_["progVertex"]
            for subs, params in zip(prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"]):
                for sub, param in zip(subs, params):
                    if sub["m_GpuProgramType"] != vulkan.GPU_VULKAN:
                        continue
                    try:
                        parameters = ParamEntry.parse(platform.entries[param]).params
                    except BlobError:
                        parameters = None          # a few editor-only (virtual texturing) entries
                    yield platform.program(sub["m_BlobIndex"]), parameters


class LayoutChecks:
    output_masks: set[int]                 # word 76 of the programs checked: their colour outputs

    def check_program(self, entry, parameters, name: str):
        if "output_masks" not in self.__dict__:
            self.output_masks = set()
        code = entry.code
        flags = struct.unpack_from("<I", code)[0]
        slots = [struct.unpack_from("<II", code, 4 + 8 * s) for s in range(6)]
        self.assertEqual(slots[1][0], vulkan.HEADER_SIZE, name)
        self.assertEqual(slots[0][0], slots[1][0] + slots[1][1], name)
        self.assertEqual(slots[0][0] + slots[0][1], len(code), name)
        self.assertEqual(slots[2:], [(0, 0)] * 4, name)
        self.assertEqual(code[52:76], bytes(24), name)
        self.assertEqual(code[112:176], bytes(64), name)
        stages = vulkan.stages_of(code)
        spirv = {}
        for kind, data in stages.items():
            spirv[kind] = smolv.decode(data)
            self.assertEqual(smolv.encode(spirv[kind]), data, f"{name} {kind}")
        self.assertEqual(flags, vulkan.header_flags(spirv["vertex"], spirv["fragment"]), name)
        mask = struct.unpack_from("<I", code, 76)[0]
        self.assertEqual(mask, vulkan.output_mask(spirv["fragment"]), name)
        self.output_masks.add(mask)
        # vertex inputs: location = second channel value - 13
        inputs = set()
        for op, operands in spirv_words(spirv["vertex"]):
            if op == 59 and operands[2] == 1:                     # OpVariable ... Input
                location = decorations(spirv["vertex"]).get(operands[1], {}).get(30)
                if location is not None:
                    inputs.add(location)
        self.assertEqual(inputs, {second - vulkan.CHANNEL_LOCATION_BASE for _, second in entry.channels}, name)
        if parameters is None:
            return
        used = {}
        for bit, kind in ((4, "vertex"), (8, "fragment")):
            for decos in decorations(spirv[kind]).values():
                if 33 in decos:
                    used[(decos[34], decos[33])] = used.get((decos[34], decos[33]), 0) | bit
        listed = {(b.index >> 16 & 0xFF, b.index & 0xFFFF): b.index >> 24 for b in parameters.bindings}
        for key, stage_bits in listed.items():
            self.assertEqual(used.get(key), stage_bits, f"{name}: binding {key}")


@unittest.skipIf(EDITOR is None, "the Unity editor is not installed")
class UnityVulkanPrograms(unittest.TestCase, LayoutChecks):
    def test_layout_fits_every_program(self):
        count = 0
        for shader in unity_shaders():
            name = shader["m_ParsedForm"]["m_Name"]
            for entry, parameters in vulkan_programs(shader):
                self.check_program(entry, parameters, name)
                count += 1
        print(f"\n[unity vulkan] {count} programs checked")
        self.assertGreater(count, 30)


@unittest.skipIf(DATA is None, "the game's macOS build is not in the Steam library")
@unittest.skipIf(COMPILER is None, "no SPIR-V compiler (glslangValidator or the NDK's glslc)")
@unittest.skipUnless(HAVE_UNITYPY, "UnityPy is not installed in this Python (the k2c test command provides it)")
class GameVulkanPrograms(unittest.TestCase, LayoutChecks):
    @classmethod
    def setUpClass(cls):
        cls.replacements, cls.report = convert_data(DATA, vulkan_compiler=COMPILER)
        print("\n[game shaders, vulkan] " + " ; ".join(cls.report.summary().splitlines()[:3]))

    def shaders(self):
        for relative, objects in self.replacements.items():
            version = SerializedFile.load(DATA / relative).unity_version
            for raw in objects.values():
                yield unitytypes.decode(unitytypes.CLASS_SHADER, version, raw)

    def test_every_converted_shader_has_vulkan_programs(self):
        self.assertFalse([s.name for s in self.report.shaders if s.vulkan_failures])
        for shader in self.shaders():
            self.assertEqual(shader["platforms"], [9, 18], shader["m_ParsedForm"]["m_Name"])

    def test_layout_and_validation(self):
        count = 0
        with tempfile.TemporaryDirectory() as tmp:
            for shader in self.shaders():
                name = shader["m_ParsedForm"]["m_Name"]
                for entry, parameters in vulkan_programs(shader):
                    self.assertIsNotNone(parameters, name)
                    self.check_program(entry, parameters, name)
                    count += 1
                    if SPIRV_VAL is None:
                        continue
                    for kind, data in vulkan.stages_of(entry.code).items():
                        path = Path(tmp) / f"{count}-{kind}.spv"
                        path.write_bytes(smolv.decode(data))
                        proc = subprocess.run([str(SPIRV_VAL), "--target-env", "vulkan1.0", str(path)],
                                              capture_output=True, text=True)
                        self.assertEqual(proc.returncode, 0, f"{name} {kind}: {proc.stdout}{proc.stderr}")
        self.assertGreater(count, 100)
        self.assertIn(0b11, self.output_masks)              # the sprites' picture and emission targets


if __name__ == "__main__":
    unittest.main()
