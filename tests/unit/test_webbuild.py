# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c.androidsdk import ToolError
from k2c.unity import UnityEditor
from k2c.webbuild import (JSPRE_PLACEHOLDER, LinkOptions, Variant, WebGLModule, assemble_framework,
                          class_registration_source, emcc_response_file, link_arguments, linker_modules,
                          module_order, parse_modules_asset, preprocessor_string, wasm_function_count, write_shims)

MODULES_ASSET = """%YAML 1.1
--- !u!877146078 &1
PlatformModuleSetup:
  m_ObjectHideFlags: 0
  modules:
  - name: SharedInternals
    dependencies: []
    strippable: 1
  - name: Core
    dependencies:
      - SharedInternals
    strippable: 1
  - name: Audio
    dependencies:
      - Core
      - SharedInternals
    strippable: 1
  - name: AI
    dependencies:
      - Core
    strippable: 1
"""


def fake_webgl(root: Path, variant: str = "nondevelopment_wasm23") -> Path:
    web = root / "WebGLSupport"
    for path in ("BuildTools/Emscripten/emscripten/emcc.py", f"Variations/{variant}/baselib.a",
                 f"Variations/{variant}/Data/Managed/UnityEngine.CoreModule.dll",
                 "BuildTools/lib/modules_wasm23/WebGLSupport_UnityPlayer.CoreModule_Dynamic.a",
                 "BuildTools/lib/modules_wasm23/zlib.a", "BuildTools/lib/Audio.js", "BuildTools/lib/WebGL.js",
                 "BuildTools/UserJsprePlaceholder.js", "BuildTools/prejs/IdbFs.js", "BuildTools/prejs/Error.js"):
        (web / path).parent.mkdir(parents=True, exist_ok=True)
        (web / path).write_bytes(b"")
    (web / "modules.asset").write_text(MODULES_ASSET, encoding="utf-8")
    return web


class VariantTest(unittest.TestCase):
    def test_modules_dir(self):
        self.assertEqual(Variant("nondevelopment_wasm23").modules_dir, "modules_wasm23")
        self.assertEqual(Variant("development_wasm23").modules_dir, "modules_development_wasm23")
        self.assertEqual(Variant("nondevelopment_wasm23_optsize").modules_dir, "modules_wasm23_optsize")
        self.assertEqual(Variant("nondevelopment").modules_dir, "modules")
        self.assertTrue(Variant("development_wasm23").development)
        self.assertEqual(Variant("development").flags, [])
        self.assertIn("-fwasm-exceptions", Variant("nondevelopment_wasm23").flags)

    def test_rejects(self):
        for name in ("nondevelopment_mt_wasm23", "release", "development_wasm23_optsize"):
            with self.assertRaises(ToolError):
                Variant(name)


class RegistrationTest(unittest.TestCase):
    def test_parse_and_order(self):
        deps = parse_modules_asset(MODULES_ASSET)
        self.assertEqual(deps, {"SharedInternals": [], "Core": ["SharedInternals"],
                                "Audio": ["Core", "SharedInternals"], "AI": ["Core"]})
        self.assertEqual(module_order(["Audio", "AI", "Core", "SharedInternals"], deps),
                         ["SharedInternals", "Core", "AI", "Audio"])
        self.assertEqual(module_order(["Audio", "SharedInternals"], deps), ["SharedInternals", "Audio"])

    def test_cycle(self):
        with self.assertRaises(ToolError):
            module_order(["A"], {"A": ["B"], "B": ["A"]})

    def test_source(self):
        text = class_registration_source(["SharedInternals", "Core"])
        self.assertIn('extern "C" void RegisterStaticallyLinkedModulesGranular()', text)
        self.assertLess(text.index("RegisterModule_SharedInternals();"), text.index("RegisterModule_Core();"))
        for name in ("InvokeRegisterStaticallyLinkedModuleClasses", "RegisterAllClassesGranular();",
                     "RegisterStrippedType(int, const char*, const char*);"):
            self.assertIn(name, text)

    def test_linker_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(linker_modules(Path(tmp)))
            report = {"report": {"modules": [{"name": "Core", "dependencies": []}, {"name": "AI"}]}}
            (Path(tmp) / "UnityLinkerToEditorData.json").write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(linker_modules(Path(tmp)), ["AI", "Core"])


class ResponseFileTest(unittest.TestCase):
    def test_round_trip_posix_split(self):
        args = ["-sEXPORTED_RUNTIME_METHODS=['FS','ccall']", Path("C:/a b/c.a"), 'say "hi"', "back\\slash", "-O2"]
        with tempfile.TemporaryDirectory() as tmp:
            arg = emcc_response_file(Path(tmp) / "x.rsp", args)
            self.assertTrue(arg.startswith("@"))
            parsed = shlex.split((Path(tmp) / "x.rsp").read_text(encoding="utf-8"))
        self.assertEqual(parsed, ["-sEXPORTED_RUNTIME_METHODS=['FS','ccall']", "C:/a b/c.a", 'say "hi"',
                                  "back\\slash", "-O2"])

    def test_shims(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = write_shims(Path(tmp) / "shim")
            text = (folder / "emcc.bat").read_text(encoding="ascii")
            self.assertIn("-E -B", text)
            self.assertIn("emscripten\\emcc.py", text)
            self.assertTrue((folder / "emar.bat").is_file())


class LinkTest(unittest.TestCase):
    def test_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = WebGLModule(fake_webgl(Path(tmp)))
            variant = Variant("nondevelopment_wasm23")
            module.check(variant)
            args = [str(a) for a in link_arguments(module, variant, LinkOptions("O3"), [Path("x.o")], Path("build.js"))]
        self.assertIn("-O3", args)
        self.assertIn("-sMODULARIZE=1", args)
        self.assertIn("-sEXPORT_NAME=unityFramework", args)
        self.assertIn("-fwasm-exceptions", args)
        self.assertEqual(args[-2:], ["-o", "build.js"])
        pre = [args[i + 1] for i, a in enumerate(args) if a == "--pre-js"]
        self.assertTrue(pre[0].endswith("UserJsprePlaceholder.js"))
        self.assertEqual(len([a for a in args if a == "--js-library"]), 2)
        self.assertLess(args.index("x.o"), next(i for i, a in enumerate(args) if a.endswith("CoreModule_Dynamic.a")))
        self.assertTrue(args[-3].endswith("baselib.a"))
        with self.assertRaises(ToolError):
            link_arguments(module, variant, LinkOptions("O9"), [], Path("b.js"))

    def test_development_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = WebGLModule(fake_webgl(Path(tmp), "development_wasm23"))
            args = [str(a) for a in link_arguments(module, Variant("development_wasm23"), LinkOptions(), [], Path("b.js"))]
        self.assertIn("-O1", args)
        self.assertIn("-sASSERTIONS=1", args)
        self.assertIn("-g2", args)

    def test_framework(self):
        js = f"var Module=x;\n{JSPRE_PLACEHOLDER}\nrest();"
        self.assertEqual(assemble_framework(js, ["a();", "b();"]), "var Module=x;\na();\nb();\nrest();")
        with self.assertRaises(ToolError):
            assemble_framework("no placeholder")

    def test_function_count(self):
        module = bytearray(b"\0asm\x01\0\0\0")
        module += bytes([1, 4, 1, 0x60, 0, 0])                                 # type: () -> ()
        imports = bytes([2]) + b"\x01e\x01f\x00\x00" + b"\x01e\x01m\x02\x00\x01" + b"\x01e\x01g\x03\x7f\x00"
        module += bytes([2, len(imports)]) + imports
        module += bytes([3, 4, 3, 0, 0, 0])                                    # three functions
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.wasm"
            path.write_bytes(bytes(module))
            self.assertEqual(wasm_function_count(path), {"imported": 1, "defined": 3})
            path.write_bytes(b"nope")
            with self.assertRaises(ToolError):
                wasm_function_count(path)

    def test_preprocessor_string(self):
        self.assertEqual(preprocessor_string("C:/a_b c"), "'C\\x3A/a\\x5Fb c'")


class LookupTest(unittest.TestCase):
    def test_lookup_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            editor_data = tmp / "unity" / "6000.3.8f1" / "Editor" / "Data"
            editor_data.mkdir(parents=True)
            editor = UnityEditor("6000.3.8f1", editor_data)
            with mock.patch.dict(os.environ, {"K2C_UNITY_WEBGL": ""}):
                with self.assertRaises(ToolError):
                    editor.webgl_support()
                sibling = fake_webgl(tmp / "unity" / "webgl-6000.3.8f1" / "Editor" / "Data" / "PlaybackEngines")
                self.assertEqual(editor.webgl_support(), sibling)
                inside = fake_webgl(editor_data / "PlaybackEngines")
                self.assertEqual(editor.webgl_support(), inside)
                explicit = fake_webgl(tmp / "elsewhere")
                self.assertEqual(editor.webgl_support(explicit), explicit)
            with mock.patch.dict(os.environ, {"K2C_UNITY_WEBGL": str(explicit)}):
                self.assertEqual(editor.webgl_support(), explicit)


if __name__ == "__main__":
    unittest.main()
