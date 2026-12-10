# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mod's game-independent browser code (the per-frame scheduler behind the Task.Delay /
Task.Run / ContinueWith redirects, the touch decision, the canvas density, the page command
language and messages), compiled from port/mod/K2C.Mod/Browser/*.cs into tests/unit/web and run
without Unity or the game. Also checks the bridge's JavaScript for the names the C# side imports.
Needs the .NET SDK for the first part; skips it without."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from k2c import layout

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "web" / "K2C.Web.Tests.csproj"
OUT = ROOT / "work" / "web-tests"
BRIDGE = layout.WEB_SHELL / "lib" / "k2c_bridge.jslib"
NATIVE = layout.MOD / "K2C.Mod" / "Web" / "WebNative.cs"


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class WebLogic(unittest.TestCase):
    def test_pure_browser_logic(self):
        build = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                               cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(build.returncode, 0, "building tests/unit/web failed:\n" + (build.stdout + build.stderr)[-3000:])
        proc = subprocess.run(["dotnet", str(OUT / "K2C.Web.Tests.dll")], cwd=ROOT, capture_output=True, text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


@unittest.skipIf(shutil.which("node") is None, "Node.js not installed")
class BridgeUnderNode(unittest.TestCase):
    """The bridge's own logic (config, command queue, messages, sync coalescing and status, page
    events) with stand-ins for the Emscripten runtime: tests/unit/web/bridge_harness.js."""

    def test_bridge_logic(self):
        proc = subprocess.run(["node", str(ROOT / "tests" / "unit" / "web" / "bridge_harness.js"), str(BRIDGE)],
                              cwd=ROOT, capture_output=True, text=True, timeout=120)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


class BridgeNames(unittest.TestCase):
    """Every "__Internal" import of the mod has a function of that name in the bridge (a missing one
    is a link error of the web build), and every bridge function has the K2C_ prefix."""

    def test_imports_and_bridge_agree(self):
        imported = set(re.findall(r'\[DllImport\("__Internal"\)\]\s*public static extern \S+ (K2C_\w+)\(',
                                  NATIVE.read_text(encoding="utf-8")))
        bridge = BRIDGE.read_text(encoding="utf-8")
        defined = set(re.findall(r"^  (\w+): function", bridge, re.MULTILINE))
        self.assertTrue(imported, "no imports found")
        self.assertEqual(imported - defined, set(), "imported but not in the bridge")
        self.assertEqual({name for name in defined if not name.startswith("K2C_")}, set(), "bridge functions without K2C_")

    def test_page_hooks_are_documented(self):
        bridge = BRIDGE.read_text(encoding="utf-8")
        for name in ("Module.k2cPost", "k2cOnMessage", "k2cConfig", "freeze-saves", "data_path", "saved", "frozen"):
            self.assertIn(name, bridge)


if __name__ == "__main__":
    unittest.main()
