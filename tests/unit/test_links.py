# SPDX-License-Identifier: AGPL-3.0-or-later
"""The link layer for a direct path between players (port/mod/K2C.Mod/Net/Links, PeerLink): compiled with
the mod's own settings (netstandard2.1, C# 9) into tests/unit/links and run without Unity or the
game on simulated paths: table tests, property tests over 12000 random schedules from fixed seeds
(K2C_LINKS_SEED picks another base seed), and a soak of six simulated hours. A failing schedule
prints its seed and the command that replays it. Needs the .NET SDK; skips without it."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "links" / "K2C.Links.Tests.csproj"
OUT = ROOT / "work" / "links-tests"


def build_links_tests() -> Path:
    """Builds the test program and the link library it references (incrementally); returns its .dll."""
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-m:1", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("building tests/unit/links failed:\n" + (proc.stdout + proc.stderr)[-3000:])
    return OUT / "K2C.Links.Tests.dll"


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class Links(unittest.TestCase):
    def test_links(self):
        dll = build_links_tests()
        proc = subprocess.run(["dotnet", str(dll), "unit"], cwd=ROOT, capture_output=True, text=True, timeout=900)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output[-6000:])
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
