# SPDX-License-Identifier: AGPL-3.0-or-later
"""The direct path's wiring (port/mod/K2C.Mod/Net/Direct) without Unity or the game: the signalling frames,
the SDP rules, the network panel's path label, and a host and a joiner (NetLinks) over an in-memory
relay: compatibility with a side that never announces the link layer (both directions), the
negotiation, forced switches (closed, swallowed one way and both ways, retried) with every frame
delivered once and in order, the attempt schedule, a hostile peer on the new frame kinds, the
setting. When the native library has been built (``python -m k2c rtc build``) the same two sides
also run over real data channels on loopback. Needs the .NET SDK; skips without it."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "direct" / "K2C.Direct.Tests.csproj"
OUT = ROOT / "work" / "direct-tests"


def build_direct_tests() -> Path:
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-m:1", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("building tests/unit/direct failed:\n" + (proc.stdout + proc.stderr)[-3000:])
    # The real library, when built: beside the program, where the binding looks for it.
    from k2c import rtc
    library = rtc.built_library("windows-x64")
    target = OUT / "k2c_rtc.dll"
    if library is not None:
        shutil.copy2(library, target)
    elif target.exists():
        target.unlink()
    return OUT / "K2C.Direct.Tests.dll"


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class Direct(unittest.TestCase):
    def test_direct(self):
        dll = build_direct_tests()
        proc = subprocess.run(["dotnet", str(dll), "unit"], cwd=ROOT, capture_output=True, text=True, timeout=600)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output[-6000:])
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
