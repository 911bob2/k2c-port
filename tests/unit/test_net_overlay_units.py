# SPDX-License-Identifier: AGPL-3.0-or-later
"""The network overlay's pure parts (docs/port/network-overlay.md) without Unity or the game: the
one-minute rings and their statistics, the once-a-second sampler, the candidate pair summary (a table
of IPv4, IPv6, relayed and malformed pairs; no address may come out), the link's received-byte
counters, and the overlay's compact and detailed lines and graph. Needs the .NET SDK; skips without it."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "netinfo" / "K2C.NetInfo.Tests.csproj"
OUT = ROOT / "work" / "netinfo-tests"


def build_netinfo_tests() -> Path:
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-m:1", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("building tests/unit/netinfo failed:\n" + (proc.stdout + proc.stderr)[-3000:])
    return OUT / "K2C.NetInfo.Tests.dll"


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class NetOverlayUnits(unittest.TestCase):
    def test_net_overlay_units(self):
        dll = build_netinfo_tests()
        proc = subprocess.run(["dotnet", str(dll), "unit"], cwd=ROOT, capture_output=True, text=True, timeout=600)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output[-6000:])
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
