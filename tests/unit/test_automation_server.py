# SPDX-License-Identifier: AGPL-3.0-or-later
"""The game side of the automation channel that does not need the game: the gate (which token
opens it, in which form the value may be given) and the socket server's limits for clients that
have not shown the token. The sources are the mod's own files (port/mod/K2C.Mod/Automation/Gate.cs
and Server.cs), compiled into tests/unit/automation and run without Unity. Needs the .NET SDK;
skips without it."""
import hashlib
import shutil
import subprocess
import unittest
from pathlib import Path

from k2c.automation import gate_value

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "automation" / "K2C.Automation.Tests.csproj"
OUT = ROOT / "work" / "automation-tests"

# The vector the C# and Java tests use as well.
TOKEN = "s3cret"
TOKEN_SHA256 = "1ec1c26b50d5d3c58d9583181af8076655fe00756bf7285940ba3670f99fcba0"


class GateValue(unittest.TestCase):
    def test_the_tools_write_the_hash_not_the_token(self):
        value = gate_value(47001, TOKEN)
        self.assertEqual(value, f"47001:sha256={TOKEN_SHA256}")
        self.assertNotIn(TOKEN, value)
        self.assertEqual(hashlib.sha256(TOKEN.encode()).hexdigest(), TOKEN_SHA256)

    def test_the_value_fits_a_system_property(self):
        # Android limits a property value to 91 characters.
        self.assertLessEqual(len(gate_value(65535, "x" * 64)), 91)


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class GateAndServer(unittest.TestCase):
    def test_gate_and_server_limits(self):
        build = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                               cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(build.returncode, 0, (build.stdout + build.stderr)[-3000:])
        proc = subprocess.run(["dotnet", str(OUT / "K2C.Automation.Tests.dll")], cwd=ROOT,
                              capture_output=True, text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)
        self.assertRegex(output, r"summary: [1-9]\d* passed, 0 failed")


if __name__ == "__main__":
    unittest.main()
