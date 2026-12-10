# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mod's game-independent network code (join codes, error mapping, control JSON, framing,
splitting and reassembly), compiled from port/mod/K2C.Mod/Net/*.cs into tests/unit/net and run
without Unity or the game. Needs the .NET SDK; skips without it."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "net" / "K2C.Net.Tests.csproj"
OUT = ROOT / "work" / "net-tests"


def build_net_tests() -> Path:
    """Builds the test program (incrementally) and returns its .dll."""
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("building tests/unit/net failed:\n" + (proc.stdout + proc.stderr)[-3000:])
    return OUT / "K2C.Net.Tests.dll"


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class NetFraming(unittest.TestCase):
    def test_pure_network_logic(self):
        dll = build_net_tests()
        proc = subprocess.run(["dotnet", str(dll), "unit"], cwd=ROOT, capture_output=True, text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
