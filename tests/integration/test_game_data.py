# SPDX-License-Identifier: AGPL-3.0-or-later
"""Data conversion checked against the user's own copy of the game (skipped when it is not installed).

Nothing from the game is stored in the repository: the tests read the Steam library and write
to a temporary folder.
"""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

from k2c import androiddata, steam, textures, unitytypes
from k2c.androidsdk import ToolError
from k2c.sfile import SerializedFile, is_serialized_file
from k2c.unity import UnityEditor, data_unity_version

COPY = steam.find_copy()
DATA = COPY.macos_data if COPY else None
HAVE_PACKAGES = all(importlib.util.find_spec(name) for name in ("UnityPy", "texture2ddecoder"))


def editor_for(data: Path):
    try:
        return UnityEditor.locate(data_unity_version(data))
    except ToolError:
        return None


EDITOR = editor_for(DATA) if DATA else None


@unittest.skipIf(DATA is None, "the game's macOS build is not in the Steam library")
class SerializedFilesOfTheGame(unittest.TestCase):
    def test_every_data_file_round_trips_byte_for_byte(self):
        checked = 0
        for path in sorted(p for p in DATA.rglob("*") if p.is_file() and "Managed" not in p.parts):
            if not is_serialized_file(path):
                continue
            file = SerializedFile.load(path)
            self.assertEqual(file.rewrite(), file.data, path.name)
            self.assertEqual(file.rewrite({e.path_id: file.object_bytes(e) for e in file.objects}), file.data, path.name)
            checked += 1
        self.assertGreaterEqual(checked, 15)

    @unittest.skipUnless(HAVE_PACKAGES, "UnityPy is not installed in this Python (the k2c test command provides it)")
    def test_layouts_reproduce_the_objects_the_converter_edits(self):
        settings = SerializedFile.load(DATA / "globalgamemanagers")
        for class_id in (unitytypes.CLASS_BUILD_SETTINGS, unitytypes.CLASS_GRAPHICS_SETTINGS):
            raw = settings.object_bytes(settings.by_class(class_id)[0])
            value = unitytypes.decode(class_id, settings.unity_version, raw)
            self.assertEqual(unitytypes.encode(class_id, settings.unity_version, value), raw)
        assets = SerializedFile.load(DATA / "sharedassets0.assets")
        for class_id in (unitytypes.CLASS_SHADER, unitytypes.CLASS_TEXTURE2D):
            entries = assets.by_class(class_id)
            self.assertGreater(len(entries), 10)
            for entry in entries:
                raw = assets.object_bytes(entry)
                value = unitytypes.decode(class_id, assets.unity_version, raw)
                self.assertEqual(unitytypes.encode(class_id, assets.unity_version, value), raw)

    @unittest.skipUnless(HAVE_PACKAGES, "UnityPy is not installed in this Python (the k2c test command provides it)")
    def test_a_layout_that_does_not_fit_is_refused_instead_of_written(self):
        settings = SerializedFile.load(DATA / "globalgamemanagers")
        entry = settings.by_class(unitytypes.CLASS_BUILD_SETTINGS)[0]
        with self.assertRaises(unitytypes.LayoutError):
            unitytypes.edit(unitytypes.CLASS_BUILD_SETTINGS, settings.unity_version,
                            settings.object_bytes(entry) + b"\0\0\0\0", lambda value: None)


@unittest.skipIf(DATA is None or EDITOR is None, "needs the game's macOS build and the matching Unity install")
@unittest.skipUnless(HAVE_PACKAGES, "UnityPy is not installed in this Python (the k2c test command provides it)")
class ConversionOfTheGame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2] / "work"
                                              if (Path(__file__).resolve().parents[2] / "work").is_dir() else None)
        root = Path(cls.tmp.name)
        # A stand-in for the IL2CPP output: the converter only needs its file list and metadata file.
        il2cpp_out = root / "il2cpp"
        (il2cpp_out / "Data" / "Managed" / "Metadata").mkdir(parents=True)
        (il2cpp_out / "Data" / "Managed" / "Metadata" / "global-metadata.dat").write_bytes(b"\xaf\x1b\xb1\xfa" + b"\0" * 60)
        listed = json.loads((DATA / "ScriptingAssemblies.json").read_text(encoding="utf-8"))["names"]
        cls.compiled = [name for name in listed if not name.endswith(("ClusterInputModule.dll", "ClusterRendererModule.dll",
                                                                        "VirtualTexturingModule.dll"))]
        (il2cpp_out / "il2cpp.json").write_text(json.dumps({"assemblies": cls.compiled}), encoding="utf-8")
        cls.result = androiddata.convert(DATA, il2cpp_out, EDITOR, root / "android", "gles3")
        cls.out = cls.result.data

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_serialized_file_targets_android_and_keeps_its_objects(self):
        for name in self.result.retargeted:
            before, after = SerializedFile.load(DATA / name), SerializedFile.load(self.out / name)
            self.assertEqual(after.platform, androiddata.PLATFORM_ANDROID, name)
            self.assertEqual([(e.path_id, e.class_id) for e in after.objects],
                             [(e.path_id, e.class_id) for e in before.objects], name)
        self.assertGreaterEqual(len(self.result.retargeted), 15)
        self.assertEqual(SerializedFile.load(self.out / "Resources" / "unity default resources").platform,
                         androiddata.PLATFORM_ANDROID)

    def test_global_settings_name_the_android_graphics_api(self):
        settings = SerializedFile.load(self.out / "globalgamemanagers")
        build = unitytypes.decode(unitytypes.CLASS_BUILD_SETTINGS, settings.unity_version,
                                  settings.object_bytes(settings.by_class(unitytypes.CLASS_BUILD_SETTINGS)[0]))
        self.assertEqual(build["m_GraphicsAPIs"], [androiddata.GRAPHICS_API["gles3"]])
        graphics = unitytypes.decode(unitytypes.CLASS_GRAPHICS_SETTINGS, settings.unity_version,
                                     settings.object_bytes(settings.by_class(unitytypes.CLASS_GRAPHICS_SETTINGS)[0]))
        self.assertEqual([e["shaderPlatform"] for e in graphics["m_ShaderDefinesPerShaderCompiler"]],
                         [androiddata.SHADER_PLATFORM["gles3"]])

    def test_untouched_objects_are_byte_identical(self):
        before, after = SerializedFile.load(DATA / "level0"), SerializedFile.load(self.out / "level0")
        self.assertEqual(after.data[after.data_offset:], before.data[before.data_offset:])

    def test_no_desktop_only_texture_formats_remain_and_pixels_are_where_the_objects_say(self):
        remaining, moved = [], 0
        stream = self.out / textures.STREAM_NAME
        for name in self.result.retargeted:
            file = SerializedFile.load(self.out / name)
            for entry in file.by_class(unitytypes.CLASS_TEXTURE2D):
                texture = unitytypes.decode(unitytypes.CLASS_TEXTURE2D, file.unity_version, file.object_bytes(entry))
                if texture["m_TextureFormat"] in textures.BLOCK_FORMATS:
                    remaining.append(texture["m_Name"])
                if texture["m_StreamData"]["path"] == textures.STREAM_NAME:
                    moved += 1
                    self.assertEqual(texture["m_TextureFormat"], textures.FORMAT_RGBA32)
                    expected = sum(w * h * 4 for w, h in textures.mip_sizes(texture["m_Width"], texture["m_Height"],
                                                                           texture["m_MipCount"]))
                    self.assertEqual(texture["m_StreamData"]["size"], expected)
                    self.assertLessEqual(texture["m_StreamData"]["offset"] + expected, stream.stat().st_size)
        self.assertEqual(remaining, [])
        self.assertGreater(moved, 0)

    def test_large_payload_files_are_shared_not_copied(self):
        source, target = DATA / "resources.resource", self.out / "resources.resource"
        self.assertEqual(target.stat().st_size, source.stat().st_size)
        if os.stat(source).st_dev == os.stat(target).st_dev:
            self.assertTrue(os.path.samefile(source, target), "expected a hard link on the same volume")

    def test_managed_folder_holds_il2cpp_data_and_no_assemblies(self):
        self.assertTrue((self.out / "Managed" / "Metadata" / "global-metadata.dat").is_file())
        self.assertEqual(list((self.out / "Managed").glob("*.dll")), [])
        listing = json.loads((self.out / "ScriptingAssemblies.json").read_text(encoding="utf-8"))
        self.assertEqual(listing["names"], self.compiled)
        self.assertEqual(len(listing["names"]), len(listing["types"]))
        self.assertTrue((self.out / "unity_app_guid").is_file())
        self.assertNotIn("build-guid", (self.out / "boot.config").read_text(encoding="utf-8"))

    def test_streaming_assets_are_kept_apart(self):
        self.assertIsNotNone(self.result.streaming)
        self.assertFalse((self.out / "StreamingAssets").exists())
        self.assertTrue(any(self.result.streaming.iterdir()))


if __name__ == "__main__":
    unittest.main()
