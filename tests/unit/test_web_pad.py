# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser gamepad without a browser or the game (docs/port/android-input.md, "Gamepad in a browser").

* ``PadRules``: ``port/mod/K2C.Mod/Browser/WebGamepadRules.cs`` (pad families from the browsers' ids,
  stick dead zones, slots that come and go) compiled alone into ``tests/unit/web/pad`` and run.
  Needs the .NET SDK.
* ``PadLibraryUnderNode``: ``port/web-shell/lib/k2c_pad.jslib`` with a stand-in navigator and heap
  (``tests/js/k2c_pad.test.js``), also against the browser tests' gamepad stand-in
  (``k2c.webrun.GAMEPAD_STANDIN``), read the way the game reads it. Needs Node.js.
* ``PadImports``: the names and arities the C# side imports exist in the library, and the web
  folder of the mod (compiled only for the browser) is the only place that imports them.

The game's side (Rewired's custom platform, the game's maps, menus and prompts) is
``tests/integration/test_pad_rig.py`` on the desktop rig.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c import layout

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "web" / "pad" / "K2C.Pad.Tests.csproj"
OUT = ROOT / "work" / "pad-tests" / "out"
LIBRARY = layout.WEB_SHELL / "lib" / "k2c_pad.jslib"
NATIVE = layout.MOD / "K2C.Mod" / "Web" / "PadNative.cs"
NODE = shutil.which("node")


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class PadRules(unittest.TestCase):
    def test_rules(self):
        build = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                               cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(build.returncode, 0, "building tests/unit/web/pad failed:\n" + (build.stdout + build.stderr)[-3000:])
        proc = subprocess.run(["dotnet", str(OUT / "K2C.Pad.Tests.dll")], cwd=ROOT, capture_output=True, text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)

    def test_the_project_leaves_nothing_in_the_source_tree(self):
        # K2C.Web.Tests one folder up compiles every .cs file below it (see Directory.Build.props).
        stray = [p for p in PROJECT.parent.rglob("*") if p.is_dir() and p.name in ("obj", "bin")]
        self.assertEqual(stray, [])


@unittest.skipUnless(NODE, "Node.js not installed")
class PadLibraryUnderNode(unittest.TestCase):
    def test_library_and_the_stand_in(self):
        from k2c import webrun
        with tempfile.TemporaryDirectory() as folder:
            stand_in = Path(folder) / "standin.js"
            stand_in.write_text(webrun.GAMEPAD_STANDIN, encoding="utf-8")
            done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_pad.test.js"), str(LIBRARY), str(stand_in)],
                                  cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-3000:])
        report = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertTrue(report["ok"])
        self.assertEqual(len(set(report["generations"])), 4, "every pad change gives a new generation")
        self.assertEqual(report["stand_in"]["events"], ["gamepadconnected", "gamepaddisconnected", "gamepadconnected"])


class PadImports(unittest.TestCase):
    def test_every_import_is_in_the_library(self):
        source = NATIVE.read_text(encoding="utf-8")
        imports = dict(re.findall(r'DllImport\("__Internal"\)\]\s+(?:public|private)\s+static\s+extern\s+\S+\s+(K2C_\w+)\(([^)]*)\)', source))
        self.assertEqual(set(imports), {"K2C_PadPoll", "K2C_PadRead", "K2C_PadInfo"})
        library = LIBRARY.read_text(encoding="utf-8")
        for name, params in imports.items():
            arity = 0 if not params.strip() else params.count(",") + 1
            match = re.search(rf"^\s*{name}: function \(([^)]*)\)", library, re.M)
            self.assertIsNotNone(match, f"{name} is not in {LIBRARY.name}")
            self.assertEqual(0 if not match.group(1).strip() else match.group(1).count(",") + 1, arity, name)
            signature = re.search(rf"{name}__sig: '(\w+)'", library)
            self.assertIsNotNone(signature, f"{name} has no __sig")
            self.assertEqual(len(signature.group(1)) - 1, arity, f"{name}: __sig against the C# parameters")

    def test_only_the_web_folder_imports_the_library(self):
        users = [p.relative_to(ROOT).as_posix() for p in (layout.MOD / "K2C.Mod").rglob("*.cs")
                 if "K2C_Pad" in p.read_text(encoding="utf-8") and "DllImport" in p.read_text(encoding="utf-8")]
        self.assertEqual(users, ["port/mod/K2C.Mod/Web/PadNative.cs"])


if __name__ == "__main__":
    unittest.main()
