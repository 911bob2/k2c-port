# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import layout
from k2c import mod
from k2c.androidsdk import ToolError


class OneBuildAtATime(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name) / "mod"

    def test_a_second_build_in_the_same_folder_waits_and_then_gives_up(self):
        said = []
        with mod.one_build_at_a_time(self.work):
            with mock.patch.object(mod.time, "sleep") as sleep, \
                    mock.patch.object(mod.time, "monotonic", side_effect=[0.0, 1.0, 2.0, 99.0]):
                with self.assertRaisesRegex(ToolError, "another build has held"):
                    with mod.one_build_at_a_time(self.work, wait_seconds=5, say=said.append):
                        self.fail("two builds held the folder at once")
            self.assertEqual(sleep.call_count, 2)
        self.assertEqual(len(said), 1, "it says once that it waits")
        self.assertIn("waiting", said[0])

    def test_the_folder_is_free_again_afterwards_also_after_an_error(self):
        with self.assertRaises(RuntimeError):
            with mod.one_build_at_a_time(self.work):
                raise RuntimeError("the build failed")
        with mod.one_build_at_a_time(self.work, wait_seconds=0):
            pass

    def test_different_folders_do_not_wait_for_each_other(self):
        with mod.one_build_at_a_time(self.work):
            with mod.one_build_at_a_time(self.work.with_name("other"), wait_seconds=0):
                pass


ROOT = Path(__file__).resolve().parents[2]
MOD = layout.MOD / "K2C.Mod"


def _plan(path: Path) -> dict:
    """A plan file without its // comments (the patcher reads them with comments allowed)."""
    text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.strip().startswith("//"))
    return json.loads(text)


class NoDlcSwitch(unittest.TestCase):
    def test_the_command_line_has_no_way_to_name_dlc(self):
        # The DLC list comes from the player's own copy (default_inputs) or from a patcher's call to
        # build_patched with the sign-in's licences; the command line cannot name one (CONTRIBUTING.md, rule 2).
        source = Path(mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn("--owned-dlc", source)
        self.assertNotIn('"--dlc"', source)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            mod.main(["build", "--owned-dlc", "1"])

    def test_folders_given_by_hand_build_the_base_game(self):
        with mock.patch.object(mod, "build_patched", side_effect=ToolError("stop")) as build, \
                mock.patch.object(mod, "default_inputs") as defaults, mock.patch("sys.stderr"):
            self.assertEqual(mod.main(["build", "--managed", "m", "--engine", "e", "--out", "o"]), 1)
        defaults.assert_not_called()
        self.assertEqual(build.call_args.args[3], [])


class Targets(unittest.TestCase):
    def test_default_build_has_no_target_property(self):
        properties = mod.mod_build_properties(Path("ref"), Path("engine"), [1, 2])
        self.assertNotIn("K2CTarget", properties)
        self.assertEqual(properties["K2COwnedDlc"], "1+2")

    def test_web_build_sets_the_target_property(self):
        properties = mod.mod_build_properties(Path("ref"), Path("engine"), [], "web", intermediate=Path("w") / "obj-web")
        self.assertEqual(properties["K2CTarget"], "web")
        self.assertTrue(properties["BaseIntermediateOutputPath"].endswith(("obj-web\\", "obj-web/")))

    def test_each_target_has_its_own_output_and_object_folders(self):
        work = Path("work")
        default, web = mod.mod_build_dirs(work, None), mod.mod_build_dirs(work, "web")
        self.assertEqual(default[0], work / "build", "the default build keeps today's output folder")
        self.assertNotEqual(default[0], web[0])
        self.assertNotEqual(default[1], web[1])

    def test_unknown_target_is_refused(self):
        with self.assertRaisesRegex(ToolError, "unknown mod target"):
            mod.mod_build_properties(Path("ref"), Path("engine"), [], "android-web")
        with self.assertRaisesRegex(ToolError, "unknown mod target"):
            mod.build_patched(ROOT, ROOT, ROOT / "nowhere", target="wasm")


class WebOnlyCode(unittest.TestCase):
    """An unresolved "__Internal" import stops the IL2CPP link of Android and the desktop player:
    such imports may only be in port/mod/K2C.Mod/Web/, which only the web build compiles."""

    def test_internal_imports_only_in_the_web_folder(self):
        offenders = []
        for path in MOD.rglob("*.cs"):
            if "obj" in path.parts or "bin" in path.parts:
                continue
            if '"__Internal"' in path.read_text(encoding="utf-8") and path.relative_to(MOD).parts[0] != "Web":
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_web_folder_is_compiled_only_for_the_web_target(self):
        project = " ".join((MOD / "K2C.Mod.csproj").read_text(encoding="utf-8").split())
        self.assertIn("""<ItemGroup Condition="'$(K2CTarget)' != 'web'"> <Compile Remove="Web\\**" />""", project)
        self.assertIn("""<PropertyGroup Condition="'$(K2CTarget)' == 'web'"> <DefineConstants>$(DefineConstants);K2C_WEB</DefineConstants>""",
                      project)

    def test_web_native_is_reached_only_through_the_facade_under_k2c_web(self):
        for path in MOD.rglob("*.cs"):
            if path.relative_to(MOD).parts[0] in ("Web", "obj", "bin"):
                continue
            text = path.read_text(encoding="utf-8")
            if "WebNative" not in text:
                continue
            self.assertEqual(path.name, "WebPage.cs", f"{path} uses WebNative directly")
            # every use sits between "#if K2C_WEB" and the matching "#else"/"#endif"
            inside = False
            for number, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#if K2C_WEB"):
                    inside = True
                elif stripped.startswith(("#else", "#endif")):
                    inside = False
                elif "WebNative" in line and not stripped.startswith("///"):
                    self.assertTrue(inside, f"{path.name}:{number} uses WebNative outside #if K2C_WEB")


class WebPlan(unittest.TestCase):
    def setUp(self):
        self.patches = _plan(layout.MOD / "plan.d" / "web.json")["patches"]

    def test_every_hook_exists_as_a_public_static_method(self):
        for patch in self.patches:
            type_name, method = patch["hook"].split("::")
            source = MOD / Path(*type_name.split(".")[2:]).with_suffix(".cs")
            self.assertTrue(source.is_file(), source)
            self.assertRegex(source.read_text(encoding="utf-8"), rf"public static \w[\w<>]* {re.escape(method)}\(",
                             patch["hook"])

    def test_the_save_writer_delay_comes_before_the_general_delay(self):
        delays = [patch for patch in self.patches if patch.get("target") == "System.Threading.Tasks.Task::Delay"]
        self.assertEqual(delays[0].get("within"), "Filer/DotNetAgent")
        self.assertTrue(all("within" not in patch for patch in delays[1:]))

    def test_task_redirects_name_their_overload(self):
        for patch in self.patches:
            if patch["op"] == "redirect_call" and patch["target"].startswith("System.Threading.Tasks.Task::"):
                self.assertIn("params", patch, patch["target"])


if __name__ == "__main__":
    unittest.main()
