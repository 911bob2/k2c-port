# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the bytecode patcher and proves each patch operation on a synthetic fixture assembly."""
import os
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from k2c import layout

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "patcher"
WORK = ROOT / "work" / "test-patcher"


def dotnet(*args: str, cwd: Path = ROOT) -> str:
    proc = subprocess.run(["dotnet", *args], cwd=cwd, capture_output=True, text=True, timeout=900)
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        raise AssertionError(f"dotnet {' '.join(args)} failed:\n{output[-3000:]}")
    return output


def run_tool(dll: Path, *args: str, expect_failure: bool = False) -> str:
    proc = subprocess.run(["dotnet", str(dll), *args], capture_output=True, text=True, timeout=300)
    output = proc.stdout + proc.stderr
    if expect_failure:
        if proc.returncode == 0:
            raise AssertionError(f"expected failure, got success:\n{output}")
    elif proc.returncode != 0:
        raise AssertionError(f"{dll.name} {' '.join(args)} failed:\n{output}")
    return output


def parse(output: str) -> dict:
    return dict(line.split("=", 1) for line in output.strip().splitlines() if "=" in line)


@unittest.skipIf(shutil.which("dotnet") is None, ".NET SDK not installed")
class PatcherOnFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)
        WORK.mkdir(parents=True)
        quiet = ("-c", "Release", "--nologo", "-v", "q")
        dotnet("build", str(layout.PATCH_TOOL / "K2C.Patcher.csproj"), *quiet, "-o", str(WORK / "patcher"))
        cls.patcher = WORK / "patcher" / "k2c-patcher.dll"
        dotnet("build", str(FIXTURES / "Game" / "FixtureGame.csproj"), *quiet, "-o", str(WORK / "game"))
        dotnet("build", str(FIXTURES / "Runner" / "FixtureRunner.csproj"), *quiet, "-o", str(WORK / "runner"))
        cls.runner = WORK / "runner" / "FixtureRunner.dll"

        cls.publicize_log = run_tool(cls.patcher, "publicize", "--in", str(WORK / "game" / "FixtureGame.dll"),
                                     "--out", str(WORK / "ref" / "FixtureGame.dll"))
        dotnet("build", str(FIXTURES / "Mod" / "FixtureMod.csproj"), *quiet, "-o", str(WORK / "mod"),
               f"-p:GameRef={WORK / 'ref' / 'FixtureGame.dll'}")

        cls.original = parse(run_tool(cls.runner, str(WORK / "game")))
        (WORK / "in").mkdir()
        shutil.copy(WORK / "game" / "FixtureGame.dll", WORK / "in")
        shutil.copy(WORK / "mod" / "FixtureMod.dll", WORK / "in")
        cls.apply_log = run_tool(cls.patcher, "apply", "--plan", str(FIXTURES / "plan.json"),
                                 "--in", str(WORK / "in"), "--out", str(WORK / "out"))
        shutil.copy(WORK / "mod" / "FixtureMod.dll", WORK / "out")
        cls.patched = parse(run_tool(cls.runner, str(WORK / "out")))

    def test_unpatched_fixture_behaves_as_written(self):
        self.assertEqual(self.original["calls"], "100")
        self.assertEqual(self.original["compute7"], "14")
        self.assertEqual(self.original["name"], "original")
        self.assertEqual(self.original["datapath"], "game-root/saves")
        self.assertEqual(self.original["persisted_notserialized"], "False")

    def test_prefix_can_skip_a_void_method(self):
        self.assertEqual(self.patched["calls"], "1")

    def test_prefix_can_override_or_pass_through_a_result(self):
        self.assertEqual(self.patched["compute3"], "6")       # hook returned false: original ran
        self.assertEqual(self.patched["compute7"], "782")     # 700 + private field 41 + private method 41

    def test_replace_swaps_the_whole_body(self):
        self.assertEqual(self.patched["name"], "replaced")

    def test_overloads_are_selected_by_parameter_types(self):
        self.assertEqual(self.patched["describe1"], "p:one")
        self.assertEqual(self.patched["describe2"], "p#4")

    def test_call_sites_are_redirected(self):
        self.assertEqual(self.patched["datapath"], "mod-root/saves")

    def test_call_sites_of_one_overload_are_redirected(self):
        self.assertEqual(self.original["labels"], "L:a|L:b2")
        self.assertEqual(self.patched["labels"], "L:a|H:b2")

    def test_call_sites_within_one_type_and_its_nested_types_are_redirected(self):
        self.assertEqual(self.original["marks"], "game-mark|game-mark|game-mark")
        self.assertEqual(self.patched["marks"], "game-mark|mod-mark|mod-mark")
        self.assertIn("within Fixture.Writer", self.apply_log)

    def test_within_a_type_that_has_no_call_site_fails(self):
        output = self.failing_plan({"op": "redirect_call", "assembly": "FixtureGame.dll", "target": "Fixture.Paths::Mark",
                                    "within": "Fixture.Missing", "hook": "Fixture.Mod.Hooks::MarkWithin"})
        self.assertIn("matched nothing", output)

    def test_field_is_taken_out_of_serialization(self):
        self.assertEqual(self.patched["persisted_notserialized"], "True")
        self.assertEqual(self.original["persisted_has_serializefield"], "True")
        self.assertEqual(self.patched["persisted_has_serializefield"], "False")

    def test_shipped_assembly_keeps_private_members_private(self):
        self.assertEqual(self.patched["secret_is_private"], "True")
        self.assertIn("publicized", self.publicize_log)

    def test_optional_patch_without_a_match_is_reported_not_fatal(self):
        self.assertIn("skipped (no match, optional)", self.apply_log)

    def test_input_directory_is_left_untouched(self):
        self.assertEqual((WORK / "in" / "FixtureGame.dll").read_bytes(), (WORK / "game" / "FixtureGame.dll").read_bytes())

    def failing_plan(self, patch: dict) -> str:
        plan = WORK / "bad-plan.json"
        plan.write_text(json.dumps({"mod_assembly": "FixtureMod.dll", "patches": [patch]}), encoding="utf-8")
        return run_tool(self.patcher, "apply", "--plan", str(plan), "--in", str(WORK / "in"),
                        "--out", str(WORK / "bad-out"), expect_failure=True)

    def test_required_patch_without_a_match_fails(self):
        output = self.failing_plan({"op": "prefix", "assembly": "FixtureGame.dll", "type": "Fixture.Service",
                                    "method": "Missing", "hook": "Fixture.Mod.Hooks::Start"})
        self.assertIn("matched nothing", output)

    def test_hook_with_the_wrong_signature_fails(self):
        output = self.failing_plan({"op": "replace", "assembly": "FixtureGame.dll", "type": "Fixture.Service",
                                    "method": "Compute", "hook": "Fixture.Mod.Hooks::Name"})
        self.assertIn("wrong signature", output)

    def test_ambiguous_overload_fails(self):
        output = self.failing_plan({"op": "prefix", "assembly": "FixtureGame.dll", "type": "Fixture.Service",
                                    "method": "Describe", "hook": "Fixture.Mod.Hooks::DescribeCount"})
        self.assertIn("ambiguous", output)

    def test_patching_in_place_is_refused(self):
        output = run_tool(self.patcher, "apply", "--plan", str(FIXTURES / "plan.json"),
                          "--in", str(WORK / "in"), "--out", str(WORK / "in"), expect_failure=True)
        self.assertIn("never modified in place", output)

    def test_other_spellings_of_the_input_folder_are_refused_too(self):
        folder = WORK / "in"
        spellings = [str(folder) + os.sep, str(folder / ".." / "in"), str(folder / "."), str(folder).upper()
                     if os.name == "nt" else str(folder) + os.sep + os.sep]
        link = WORK / "link-to-in"
        if link.is_symlink() or link.exists():
            link.unlink() if link.is_symlink() or link.is_file() else os.rmdir(link)
        try:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(folder), str(link))
            else:
                link.symlink_to(folder, target_is_directory=True)
            spellings.append(str(link))
        except OSError:
            pass  # no permission to make links here; the other spellings are still checked
        try:
            for spelling in spellings:
                output = run_tool(self.patcher, "apply", "--plan", str(FIXTURES / "plan.json"),
                                  "--in", str(folder), "--out", spelling, expect_failure=True)
                self.assertIn("never modified in place", output, spelling)
        finally:
            if link.exists() or link.is_symlink():
                os.rmdir(link) if os.name == "nt" else link.unlink()


if __name__ == "__main__":
    unittest.main()
