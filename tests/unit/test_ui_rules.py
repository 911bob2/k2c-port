# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mod's pure interface rules (word wrap, name cutting, address shortening, the HUD numbers'
placement and scale cap, the '%' pattern, the letters the menu font lacks), compiled from
port/mod/K2C.Mod/{Ui,Hud}/*.cs into tests/unit/ui and run without Unity or the game; and the Mod
page's descriptions read from the mod's sources: short enough for the page and free of letters
the game's menu font lacks. Needs the .NET SDK for the first part; skips it without."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from k2c import layout

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tests" / "unit" / "ui" / "K2C.Ui.Tests.csproj"
OUT = ROOT / "work" / "ui-tests"
MOD = layout.MOD / "K2C.Mod"

#: The Mod page's description row is sized to the longest description, so this is about how much
#: a player reads, not about overflow (the rig's test_qol measures every one against the row).
MAX_DESCRIPTION = 125
#: Letters the game's menu font has no glyph for (TextFit.MissingFromMenuFont).
MISSING = set("%$&{}~'…\"")


def build_ui_tests() -> Path:
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("building tests/unit/ui failed:\n" + (proc.stdout + proc.stderr)[-3000:])
    return OUT / "K2C.Ui.Tests.dll"


def _literal(expression: str) -> str:
    """The text of a C# string expression made of literals joined by '+'."""
    return "".join(bytes(part, "utf-8").decode("unicode_escape") for part in re.findall(r'"((?:[^"\\]|\\.)*)"', expression))


def descriptions() -> dict[str, str]:
    """Every Mod page description in the mod's sources: label -> description."""
    found = {}
    for path in MOD.rglob("*.cs"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'Register(?:Toggle|Choice|LiveToggle|Text)\(\s*(\w+)\s*,\s*("[^"]*"|\w+)\s*,\s*((?:"(?:[^"\\]|\\.)*"\s*\+?\s*)+|\w+)',
                                 text):
            label, description = match.group(2), match.group(3)
            if not description.startswith('"'):
                const = re.search(r"const string " + re.escape(description) + r"\s*=\s*((?:\"(?:[^\"\\]|\\.)*\"\s*\+?\s*)+);", text)
                if not const:
                    continue
                description = const.group(1)
            if not label.startswith('"'):
                const = re.search(r"const string " + re.escape(label) + r"\s*=\s*(\"[^\"]*\")", text)
                label = const.group(1) if const else label
            found[_literal(label) or label] = _literal(description)
    return found


class ModPageTexts(unittest.TestCase):
    def test_every_description_is_short_and_uses_the_fonts_letters(self):
        found = descriptions()
        for label in ("Show coin count", "Show stamina", "Number size", "Number font", "Zoom", "Connect directly", "Network info", "Name",
                      "Debug console"):
            self.assertIn(label, found, f"no description found for {label}: {sorted(found)}")
        for label, text in found.items():
            with self.subTest(label=label):
                self.assertLessEqual(len(text), MAX_DESCRIPTION, f"{label}: {len(text)} letters: {text}")
                self.assertFalse(MISSING & set(text), f"{label}: letters the menu font lacks in {text!r}")

    def test_connect_directly_still_says_what_the_other_player_sees(self):
        text = descriptions()["Connect directly"]
        self.assertIn("other player", text)
        self.assertIn("internet address", text)
        self.assertIn("local address", text)


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class UiRules(unittest.TestCase):
    def test_pure_interface_rules(self):
        dll = build_ui_tests()
        proc = subprocess.run(["dotnet", str(dll)], cwd=ROOT, capture_output=True, text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
