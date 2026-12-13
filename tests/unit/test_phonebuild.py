# SPDX-License-Identifier: AGPL-3.0-or-later
"""The phone build's stage runner (k2c/phonebuild.py): what can be checked without game files."""
import contextlib
import io
import json
import os
import plistlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from k2c import phonebuild
from k2c import version as versions
from k2c.androidsdk import ToolError

STAGE_IDS = ["patch", "link-managed", "convert", "compile", "link-native", "shaders", "data", "java",
             "package", "sign"]


def raw_config(root: Path, **changes) -> dict:
    raw = {"depot": str(root / "depot"), "unity": str(root / "unity"),
           "tools": {"dotnet": str(root / "t" / "dotnet"), "clang": str(root / "t" / "clang"),
                     "python": str(root / "t" / "python"), "java": str(root / "t" / "java")},
           "parts": str(root / "parts"), "work": str(root / "work"), "out": str(root / "out"),
           "abi": "x86_64", "dlc": [2736340, 1708680], "relay": "wss://relay.example.org", "jobs": 2,
           "memory_mb": 2000, "low_memory": True, "generics": "default", "key": str(root / "keys" / "key.p12")}
    raw.update(changes)
    return raw


def make_depot(root: Path, version: str | None = "2.5.0") -> Path:
    data = root / "depot" / "Game.app" / "Contents" / "Resources" / "Data"
    (data / "Managed").mkdir(parents=True)
    (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"game")
    (data / "globalgamemanagers").write_bytes(b"\0" * 32 + b"6000.3.8f1\0")
    with open(data.parent.parent / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleShortVersionString": version} if version else {}, handle)
    return data


def make_parts(root: Path, game: str | None = "2.5.0") -> Path:
    """Parts with the shell's record (k2c/version.py), made for ``game``."""
    parts = root / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    (parts / versions.SHELL_RECORD).write_text(json.dumps(versions.shell_record(game)), encoding="utf-8")
    return parts


class PlanTests(unittest.TestCase):
    def test_plan_lists_the_stages_in_order(self):
        plan = phonebuild.plan()
        self.assertEqual([stage["id"] for stage in plan], STAGE_IDS)
        for stage in plan:
            self.assertEqual(set(stage), {"id", "title", "weight", "resumable", "needs"})
            self.assertTrue(stage["title"])
            self.assertGreater(stage["weight"], 0)
            self.assertIsInstance(stage["resumable"], bool)
        json.dumps(plan)

    def test_a_stage_only_reads_earlier_stages(self):
        seen = set()
        for stage in phonebuild.plan():
            self.assertLessEqual(set(stage["needs"]), seen, stage["id"])
            seen.add(stage["id"])

    def test_only_compiling_is_resumable(self):
        self.assertEqual([s["id"] for s in phonebuild.plan() if s["resumable"]], ["compile"])

    def test_plan_command_prints_json(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps(raw_config(Path(folder))), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(phonebuild.main(["plan", "--config", str(config)]), 0)
            self.assertEqual([stage["id"] for stage in json.loads(out.getvalue())], STAGE_IDS)


class ConfigTests(unittest.TestCase):
    def test_a_full_configuration_loads(self):
        config = phonebuild.Config.from_dict(raw_config(Path("/r")))
        self.assertEqual(config.abi, "x86_64")
        self.assertEqual(config.dlc, (1708680, 2736340))      # sorted, as the PC build bakes them
        self.assertEqual(config.tools["java_vm"], ("dalvikvm",))
        self.assertTrue(config.low_memory and config.keep_intermediates)
        self.assertEqual(config.graphics, "vulkan")

    def test_every_problem_is_named_at_once(self):
        raw = raw_config(Path("/r"), abi="mips", dlc=["x"], relay="http://x", jobs=0, memory_mb=10, generics="some")
        del raw["depot"]
        del raw["tools"]["clang"]
        with self.assertRaises(ToolError) as caught:
            phonebuild.Config.from_dict(raw)
        text = str(caught.exception)
        for part in ("'depot'", "tools.clang", "'abi'", "'dlc'", "'relay'", "'jobs'", "'memory_mb'", "'generics'"):
            self.assertIn(part, text)

    def test_no_relay_and_no_dlc_are_allowed(self):
        config = phonebuild.Config.from_dict(raw_config(Path("/r"), relay=None, dlc=[]))
        self.assertIsNone(config.relay)
        self.assertEqual(config.dlc, ())

    def test_booleans_are_not_numbers(self):
        with self.assertRaises(ToolError):
            phonebuild.Config.from_dict(raw_config(Path("/r"), jobs=True))
        with self.assertRaises(ToolError):
            phonebuild.Config.from_dict(raw_config(Path("/r"), low_memory="yes"))

    def test_use_anyway_is_false_unless_the_app_writes_true(self):
        self.assertFalse(phonebuild.Config.from_dict(raw_config(Path("/r"))).use_anyway)
        self.assertTrue(phonebuild.Config.from_dict(raw_config(Path("/r"), use_anyway=True)).use_anyway)
        self.assertFalse(phonebuild.Config.from_dict(raw_config(Path("/r"), use_anyway=False)).use_anyway)
        for wrong in ("true", 1, None):
            with self.subTest(value=wrong), self.assertRaises(ToolError) as caught:
                phonebuild.Config.from_dict(raw_config(Path("/r"), use_anyway=wrong))
            self.assertIn("'use_anyway' must be true or false", str(caught.exception))

    def test_unreadable_and_broken_files(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ToolError):
                phonebuild.Config.load(Path(folder) / "none.json")
            bad = Path(folder) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            with self.assertRaises(ToolError):
                phonebuild.Config.load(bad)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(phonebuild.main(["stage", "patch", "--config", str(bad)]), 1)
            self.assertIn("not JSON", err.getvalue())


class DepotTests(unittest.TestCase):
    def test_data_folder_and_version_are_found(self):
        with tempfile.TemporaryDirectory() as folder:
            data = make_depot(Path(folder))
            self.assertEqual(phonebuild.find_data(Path(folder) / "depot"), data)
            self.assertEqual(phonebuild.find_data(data), data)
            self.assertEqual(phonebuild.game_version(data), "2.5.0")

    def test_a_folder_without_the_game_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ToolError):
                phonebuild.find_data(Path(folder))


class StageRunnerTests(unittest.TestCase):
    """The runner's rules, with the stages' work replaced by small stand-ins."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        make_depot(self.root)
        make_parts(self.root)
        self.config = phonebuild.Config.from_dict(raw_config(self.root))
        self.calls = []

        def stand_in(name):
            def run(build):
                self.calls.append(name)
                out = build.config.work / f"{name}.out"
                out.write_text(name, encoding="utf-8")
                return [out]
            return run

        self.patches = [mock.patch.dict(phonebuild._STAGE_RUN, {s: stand_in(s) for s in STAGE_IDS}),
                        mock.patch.dict(phonebuild._STAGE_INPUTS,
                                        {s: (lambda b, s=s: [s, b.config.generics, list(b.config.dlc)])
                                         for s in STAGE_IDS})]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_stage(self, stage, config=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            marker = phonebuild.run_stage(config or self.config, stage)
        return marker, out.getvalue()

    def test_a_stage_runs_once_and_then_says_it_is_done(self):
        marker, text = self.run_stage("patch")
        self.assertEqual(self.calls, ["patch"])
        self.assertNotIn("skipped", marker)
        self.assertIn("@progress 0 1 ", text)
        self.assertIn("@progress 1 1 ", text)
        for name in ("seconds", "peak_tree_kb", "peak_single_kb", "bytes_written", "min_free", "key"):
            self.assertIn(name, marker)
        self.assertEqual(marker["bytes_written"], 5)
        marker, text = self.run_stage("patch")
        self.assertEqual(self.calls, ["patch"])                 # not run again
        self.assertTrue(marker["skipped"])
        self.assertIn("already done", text)
        self.assertIn("@progress 1 1 already done", text)

    def test_a_stage_refuses_to_run_before_what_it_reads(self):
        with self.assertRaises(ToolError) as caught:
            self.run_stage("link-managed")
        self.assertIn("'patch'", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_a_missing_output_makes_the_stage_run_again(self):
        self.run_stage("patch")
        (self.config.work / "patch.out").unlink()
        self.run_stage("patch")
        self.assertEqual(self.calls, ["patch", "patch"])

    def test_changed_settings_undo_the_stage_and_what_reads_it(self):
        for stage in ("patch", "link-managed", "convert"):
            self.run_stage(stage)
        other = phonebuild.Config.from_dict(raw_config(self.root, dlc=[1708680]))
        build = phonebuild.Build(other)
        self.assertFalse(build.done("patch"))
        self.assertFalse(build.done("convert"))                 # its own marker matches no longer counts
        with self.assertRaises(ToolError):
            self.run_stage("convert", other)
        same = phonebuild.Build(self.config)
        self.assertTrue(same.done("convert"))

    def test_output_deleted_on_purpose_still_counts_as_done_but_cannot_be_read(self):
        for stage in ("patch", "link-managed"):
            self.run_stage(stage)
        build = phonebuild.Build(self.config)
        build.release("patch", [self.config.work / "patch.out"])
        fresh = phonebuild.Build(self.config)
        self.assertTrue(fresh.done("patch"))
        self.assertFalse(fresh.usable("patch"))
        self.assertTrue(fresh.done("link-managed"))
        (self.config.work / "link-managed.out").unlink()        # now link-managed has to run again
        with self.assertRaises(ToolError) as caught:
            self.run_stage("link-managed")
        self.assertIn("deleted to save storage", str(caught.exception))

    def test_deleted_output_is_made_again_when_a_later_stage_has_to_run(self):
        for stage in ("patch", "link-managed", "convert"):
            self.run_stage(stage)
        phonebuild.Build(self.config).release("link-managed", [self.config.work / "link-managed.out"])
        self.run_stage("link-managed")                          # everything that reads it is done: a no-op
        self.assertEqual(self.calls, ["patch", "link-managed", "convert"])
        (self.config.work / "convert.out").unlink()             # convert must run again, and needs it
        self.assertTrue(phonebuild.Build(self.config).must_run("link-managed"))
        self.assertFalse(phonebuild.Build(self.config).must_run("patch"))
        with self.assertRaises(ToolError):
            self.run_stage("convert")
        self.run_stage("link-managed")
        self.run_stage("convert")
        self.assertEqual(self.calls, ["patch", "link-managed", "convert", "link-managed", "convert"])

    def test_a_failed_stage_leaves_no_marker(self):
        def fail(build):
            raise ToolError("no")
        with mock.patch.dict(phonebuild._STAGE_RUN, {"patch": fail}):
            with self.assertRaises(ToolError):
                self.run_stage("patch")
        self.assertFalse(phonebuild.Build(self.config).done("patch"))
        self.assertFalse((self.config.work / "stages" / "patch.json").exists())

    def test_unknown_stage(self):
        with self.assertRaises(ToolError):
            self.run_stage("install")

    def test_status_reports_each_stage(self):
        self.run_stage("patch")
        rows = phonebuild.status(self.config)
        self.assertEqual([row["id"] for row in rows], STAGE_IDS)
        self.assertTrue(rows[0]["done"])
        self.assertFalse(rows[1]["done"])

    def test_stage_command_exit_codes(self):
        config = self.root / "config.json"
        config.write_text(json.dumps(raw_config(self.root)), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(phonebuild.main(["stage", "patch", "--config", str(config)]), 0)
            self.assertEqual(phonebuild.main(["stage", "convert", "--config", str(config)]), 1)
        self.assertIn("error:", err.getvalue())


class CopyVersionTests(unittest.TestCase):
    """A copy of another game version than the parts' stops the build before its first stage's work
    (not after the long stages, at packaging), unless the player chose to use it anyway."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.calls = []

        def stand_in(name):
            def run(build):
                self.calls.append(name)
                out = build.config.work / f"{name}.out"
                out.write_text(name, encoding="utf-8")
                return [out]
            return run

        for patch in (mock.patch.dict(phonebuild._STAGE_RUN, {s: stand_in(s) for s in STAGE_IDS}),
                      mock.patch.dict(phonebuild._STAGE_INPUTS, {s: (lambda b, s=s: [s]) for s in STAGE_IDS})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_stage(self, stage, **changes):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            marker = phonebuild.run_stage(phonebuild.Config.from_dict(raw_config(self.root, **changes)), stage)
        return marker, out.getvalue()

    def test_another_version_stops_the_first_stage_and_says_both(self):
        make_depot(self.root, "2.5.0")
        make_parts(self.root, "2.5.3")
        for stage in ("patch", "shaders", "java"):
            with self.subTest(stage=stage), self.assertRaises(ToolError) as caught:
                self.run_stage(stage)
            self.assertEqual(str(caught.exception),
                             "This game copy is version 2.5.0; these parts are for 2.5.3. Download version 2.5.3, or "
                             "build with the copy anyway (the game may not work, and co-op players with 2.5.3 will "
                             "refuse it).")
        self.assertEqual(self.calls, [])
        self.assertFalse((self.root / "work" / "stages" / "patch.json").exists())

    def test_an_unknown_version_is_another_version(self):
        make_depot(self.root, None)
        make_parts(self.root, "2.5.3")
        self.assertIsNone(phonebuild.game_version(phonebuild.find_data(self.root / "depot")))
        with self.assertRaises(ToolError) as caught:
            self.run_stage("patch")
        self.assertIn("The version of this game copy is unknown; these parts are for 2.5.3.", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_use_anyway_goes_on_with_a_warning_and_says_so_in_the_report(self):
        make_depot(self.root, "2.5.0")
        make_parts(self.root, "2.5.3")
        marker, text = self.run_stage("patch", use_anyway=True)
        self.assertEqual(self.calls, ["patch"])
        self.assertNotIn("skipped", marker)
        self.assertIn("warning: this game copy is version 2.5.0; these parts are for 2.5.3. Building with it anyway, "
                      "as asked", text)
        build = phonebuild.Build(phonebuild.Config.from_dict(raw_config(self.root, use_anyway=True)),
                                 say=lambda *_: None)
        self.assertEqual(build.copy_check(), "bypassed")

    def test_the_same_version_passes(self):
        make_depot(self.root, "2.5.3")
        make_parts(self.root, "2.5.3")
        _, text = self.run_stage("patch")
        self.assertEqual(self.calls, ["patch"])
        self.assertNotIn("warning", text)
        self.assertEqual(phonebuild.Build(phonebuild.Config.from_dict(raw_config(self.root))).copy_check(), "ok")

    def test_parts_without_a_record_or_with_a_list_of_another_version(self):
        make_depot(self.root, "2.5.3")
        (self.root / "parts").mkdir()
        with self.assertRaises(ToolError) as caught:
            self.run_stage("patch", use_anyway=True)
        self.assertIn(f"the parts carry no {versions.SHELL_RECORD}", str(caught.exception))
        make_parts(self.root, "2.5.3")
        (self.root / "parts" / "game-2.5.0.json").write_text(json.dumps({"game_version": "2.5.0", "files": {}}),
                                                            encoding="utf-8")
        with self.assertRaises(ToolError) as caught:
            phonebuild.parts_game_version(self.root / "parts")
        self.assertIn("the shell was made for 2.5.3, the list of expected files names 2.5.0", str(caught.exception))
        (self.root / "parts" / "game-2.5.3.json").write_text(json.dumps({"game_version": "2.5.3", "files": {}}),
                                                            encoding="utf-8")
        self.assertEqual(phonebuild.parts_game_version(self.root / "parts"), "2.5.3")

    def test_the_package_step_checks_again(self):
        # The packaging stage reads the record itself (shell_versions), with the same rule.
        make_depot(self.root, "2.5.0")
        parts = make_parts(self.root, "2.5.3")
        with self.assertRaises(ToolError):
            phonebuild.shell_versions(parts, "2.5.0", lambda *_: None)
        said = []
        names = phonebuild.shell_versions(parts, "2.5.0", said.append, use_anyway=True)
        self.assertEqual(names["version_name"], f"2.5.3-{versions.PATCH_VERSION}")
        self.assertIn("warning:", said[0])
        source = Path(phonebuild.__file__).read_text(encoding="utf-8")
        self.assertIn("shell_versions(config.parts, game_version(build.data), build.say, config.use_anyway)", source)
        self.assertIn('"copy_check": build.copy_check()', source)


class ToolSetupTests(unittest.TestCase):
    """How the device's tools are put in place, on made-up files."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        make_depot(self.root)
        self.config = phonebuild.Config.from_dict(raw_config(self.root))

    def write(self, relative: str, content: bytes = b"x") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_unity_tools_are_merged_with_the_runtime_inside_an_il2cpp_shaped_folder(self):
        from k2c import phonetools
        self.write("unity/il2cpp/il2cpp_root", b"")
        self.write("unity/il2cpp/LinkerDescriptors/mscorlib.xml")
        self.write("unity/il2cpp/libil2cpp/il2cpp-config.h")
        for name in ("il2cpp.dll", "UnityLinker.dll", "Unity.IL2CPP.dll", "coreclr.dll", "System.Private.CoreLib.dll",
                     "System.Runtime.dll", "il2cpp.exe", "il2cpp.deps.json"):
            self.write(f"unity/il2cpp/build/deploy/{name}", b"unity")
        self.write("unity/il2cpp/build/deploy/bee_backend/bee.exe")
        rid = "t/dotnet/runtime/runtimes/linux-bionic-x64"
        self.write(f"{rid}/lib/net8.0/System.Runtime.dll", b"pack")
        self.write(f"{rid}/native/libcoreclr.so", b"pack")
        self.write(f"{rid}/native/System.Private.CoreLib.dll", b"pack")
        self.write(f"{rid}/native/libmono.a", b"pack")
        self.write("t/dotnet/host/runtimes/linux-bionic-x64/native/apphost",
                   b"head" + phonetools.APPHOST_PLACEHOLDER + b"tail")
        build = phonebuild.Build(self.config, say=lambda *_: None)
        layout = build.prepare_dotnet()
        self.assertEqual(layout, self.config.work / "il2cpp-tools" / "build" / "deploy")
        self.assertEqual((layout / "Unity.IL2CPP.dll").read_bytes(), b"unity")          # Unity's own tool code
        self.assertEqual((layout / "System.Runtime.dll").read_bytes(), b"pack")         # the device's framework
        self.assertEqual((layout / "System.Private.CoreLib.dll").read_bytes(), b"pack")
        for absent in ("coreclr.dll", "il2cpp.exe", "il2cpp.deps.json", "libmono.a", "bee_backend"):
            self.assertFalse((layout / absent).exists(), absent)
        self.assertIn(b"il2cpp.dll\0", (layout / "il2cpp").read_bytes())                # a host that starts the tool
        self.assertIn(b"UnityLinker.dll\0", (layout / "UnityLinker").read_bytes())
        # the tools look upwards for this marker and for what lies beside it
        top = layout.parent.parent
        self.assertTrue((top / "il2cpp_root").exists())
        self.assertTrue((top / "LinkerDescriptors" / "mscorlib.xml").is_file())
        self.assertEqual(build.editor.deploy_tool("il2cpp"), layout / "il2cpp")
        self.assertEqual(build.editor.il2cpp_root, self.config.unity / "il2cpp")        # sources stay Unity's
        (layout / "probe").write_bytes(b"")
        build.prepare_dotnet()
        self.assertTrue((layout / "probe").exists(), "an unchanged layout was made again")

    def unity_and_packs(self):
        self.write("unity/il2cpp/il2cpp_root", b"")
        for name in ("il2cpp.dll", "UnityLinker.dll", "Unity.IL2CPP.dll"):
            self.write(f"unity/il2cpp/build/deploy/{name}", b"unity")
        rid = "t/dotnet/runtime/runtimes/linux-bionic-x64"
        self.write(f"{rid}/lib/net8.0/System.Runtime.dll", b"pack")
        self.write(f"{rid}/native/libcoreclr.so", b"pack")
        self.write("t/dotnet/host/runtimes/linux-bionic-x64/native/apphost", b"a starter program")

    def test_inside_the_app_the_tools_get_links_to_its_starter_and_no_program_is_written(self):
        from k2c import phonetools
        self.unity_and_packs()
        starter = "/data/app/x/lib/x86_64/libk2cdotnet.so"
        raw = raw_config(self.root)
        raw["tools"]["dotnet_host"] = [starter]
        build = phonebuild.Build(phonebuild.Config.from_dict(raw), say=lambda *_: None)
        links, real = [], os.symlink

        def symlink(target, link, *more, **named):
            if target == starter:
                links.append((target, Path(link)))
            else:
                real(target, link, *more, **named)      # the rest of Unity's folder, as on any run

        with mock.patch.object(phonetools, "patch_apphost", side_effect=AssertionError("wrote a program")), \
                mock.patch.object(os, "symlink", side_effect=symlink):
            layout = build.prepare_dotnet()
            self.assertEqual(links, [(starter, layout / "UnityLinker"), (starter, layout / "il2cpp")])
            for name in phonebuild.STARTERS:
                self.assertFalse((layout / name).exists(), f"{name}: a file in the work folder")
            self.assertTrue((layout / "il2cpp.dll").is_file())
            # an unchanged layout is kept, and the links are looked at again (the app may have moved)
            (layout / "probe").write_bytes(b"")
            build.prepare_dotnet()
            self.assertTrue((layout / "probe").exists())
            self.assertEqual(len(links), 4)

    def test_a_link_that_is_right_is_left_alone_and_a_stale_one_is_replaced(self):
        target = self.root / "layout"
        target.mkdir()
        try:
            os.symlink("/old/libk2cdotnet.so", target / "il2cpp")
        except (OSError, NotImplementedError):
            self.skipTest("this system does not let the test make links")
        (target / "UnityLinker").write_bytes(b"a starter program from an older build")
        phonebuild.Build._link_starters(target, "/new/libk2cdotnet.so")
        for name in phonebuild.STARTERS:
            self.assertTrue((target / name).is_symlink(), name)
            self.assertEqual(Path(os.readlink(target / name)), Path("/new/libk2cdotnet.so"), name)
        with mock.patch.object(os, "symlink", side_effect=AssertionError("made again")):
            phonebuild.Build._link_starters(target, os.readlink(target / "il2cpp"))

    def test_the_starter_is_one_program(self):
        for bad in ("libk2cdotnet.so", [], ["a", "b"], [""], [3]):
            raw = raw_config(self.root)
            raw["tools"]["dotnet_host"] = bad
            with self.assertRaises(ToolError) as caught:
                phonebuild.Config.from_dict(raw)
            self.assertIn("tools.dotnet_host", str(caught.exception))
        self.assertNotIn("dotnet_host", phonebuild.Config.from_dict(raw_config(self.root)).tools)

    def test_the_key_maker_gets_its_password_in_the_environment_not_as_an_argument(self):
        calls = []

        class Stop(Exception):
            pass

        def java(jar, main_class, arguments, log, what, env=None):
            calls.append((jar, main_class, [str(word) for word in arguments], dict(env or {})))
            raise Stop

        build = phonebuild.Build(self.config, say=lambda *_: None)
        build.java = java
        with mock.patch.dict(os.environ, {phonebuild.PASSWORD_VARIABLE: "s3cret-for-the-test"}), \
                self.assertRaises(Stop):
            phonebuild._sign(build)
        jar, main_class, arguments, env = calls[0]
        self.assertEqual((jar, main_class, arguments), ("keygen.jar", "org.k2c.phone.KeyGenEnv",
                                                        ["new", str(self.config.key)]))
        self.assertEqual(env[phonebuild.PASSWORD_VARIABLE], "s3cret-for-the-test")
        self.assertNotIn("s3cret-for-the-test", " ".join(arguments))

    def test_a_key_maker_from_before_the_new_entry_point_is_still_usable(self):
        import zipfile
        jar = self.root / "t" / "java" / "keygen.jar"
        jar.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("classes.dex", b"dex\n035\0...Lorg/k2c/phone/KeyGen;...")
        self.assertFalse(phonebuild._jar_has_class(jar, "org/k2c/phone/KeyGenEnv"))
        self.assertTrue(phonebuild._jar_has_class(jar, "org/k2c/phone/KeyGen"))
        calls, said = [], []

        class Stop(Exception):
            pass

        def java(jar_name, main_class, arguments, log, what, env=None):
            calls.append((main_class, [str(word) for word in arguments]))
            raise Stop

        build = phonebuild.Build(self.config, say=said.append)
        build.java = java
        with mock.patch.dict(os.environ, {phonebuild.PASSWORD_VARIABLE: "older-jar"}), self.assertRaises(Stop):
            phonebuild._sign(build)
        self.assertEqual(calls, [("org.k2c.phone.KeyGen", ["new", str(self.config.key), "older-jar"])])
        self.assertTrue(any("older one without KeyGenEnv" in line for line in said))
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("classes.dex", b"dex\n035\0Lorg/k2c/phone/KeyGen;Lorg/k2c/phone/KeyGenEnv;")
        self.assertTrue(phonebuild._jar_has_class(jar, "org/k2c/phone/KeyGenEnv"))

    def test_java_under_androids_runtime_gets_a_data_folder_it_can_write(self):
        self.write("t/java/tool.jar")
        build = phonebuild.Build(self.config, say=lambda *_: None)
        with mock.patch.object(phonebuild, "run_tool") as run:
            build.java("tool.jar", "Main", ["x"], self.root / "log", "trying", {"A": "b"})
        argv, _, _, env = run.call_args.args
        self.assertEqual(argv[0], "dalvikvm")
        self.assertEqual(env["ANDROID_DATA"], str(self.config.work / "art"))
        self.assertTrue((self.config.work / "art" / "dalvik-cache").is_dir())

    def test_a_finished_layout_is_used_as_it_is(self):
        self.write("t/dotnet/il2cpp.dll")
        build = phonebuild.Build(self.config)
        self.assertEqual(build.dotnet_dir, self.root / "t" / "dotnet")
        self.assertEqual(build.prepare_dotnet(), self.root / "t" / "dotnet")

    def test_missing_packs_are_named(self):
        self.write("unity/il2cpp/build/deploy/il2cpp.dll")
        with self.assertRaises(ToolError) as caught:
            phonebuild.Build(self.config).prepare_dotnet()
        self.assertIn("runtime", str(caught.exception))

    def test_toolchain_for_a_clang_that_is_not_the_ndks(self):
        from k2c import nativebuild
        self.write("t/clang/bin/clang++")
        self.write("t/clang/lib/clang/21/include/stddef.h")
        self.write("t/clang/sysroot/usr/include/stdio.h")
        self.write("t/clang/rt/x86_64/libclang_rt.builtins-x86_64-android.a")
        self.write("t/clang/rt/x86_64/libunwind.a")
        runtime = self.root / "t" / "clang" / "sysroot" / "usr" / "lib" / "x86_64-linux-android"
        self.write("t/clang/sysroot/usr/lib/x86_64-linux-android/libc++_static.a")
        self.write("t/clang/sysroot/usr/lib/x86_64-linux-android/libc++abi.a")
        self.write("t/clang/sysroot/usr/lib/x86_64-linux-android/libc.a")
        build = phonebuild.Build(self.config)
        toolchain = build.toolchain()
        self.assertEqual(toolchain.clang, self.root / "t" / "clang" / "bin" / "clang++")
        self.assertEqual(toolchain.sysroot, self.root / "t" / "clang" / "sysroot")
        self.assertEqual(toolchain.cxx_runtime, nativebuild.static_cxx_runtime(runtime))
        self.assertIn((runtime / "libc++_static.a").as_posix(), toolchain.cxx_runtime)
        resource = self.config.work / "clang-resource"
        self.assertEqual(toolchain.extra, (f"-resource-dir={resource.as_posix()}",))
        self.assertTrue((resource / "include" / "stddef.h").is_file())
        self.assertTrue((resource / "lib" / "linux" / "libclang_rt.builtins-x86_64-android.a").is_file())
        # Only the unwinder's folder is searched: the sysroot's holds a static libc.a, which a
        # linker would take for -lc (the library then links, and cannot be loaded).
        self.assertEqual(toolchain.link_extra, (f"-L{(self.root / 't' / 'clang' / 'rt' / 'x86_64').as_posix()}",))
        build.toolchain()                                        # made again over itself: no error

    def test_an_incomplete_compiler_is_refused(self):
        self.write("t/clang/bin/clang++")
        with self.assertRaises(ToolError):
            phonebuild.Build(self.config).toolchain()

    def test_tool_environments(self):
        build = phonebuild.Build(self.config)
        with mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/py/lib", "PYTHONHOME": "/py", "KEEP": "1"}):
            plain, native = build.plain_env(), build.native_env()
        self.assertNotIn("LD_LIBRARY_PATH", plain)
        self.assertNotIn("PYTHONHOME", plain)
        self.assertEqual(plain["KEEP"], "1")
        self.assertEqual(native["LD_LIBRARY_PATH"], str(self.root / "t" / "clang" / "lib"))
        self.assertTrue(Path(plain["HOME"]).is_dir() and Path(plain["TMPDIR"]).is_dir())


class HelperTests(unittest.TestCase):
    def test_progress_line_is_one_line_with_two_numbers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            phonebuild.progress(3, 10, "a  name\nwith a break")
        self.assertEqual(out.getvalue(), "@progress 3 10 a name with a break\n")

    def test_unchanged_files_are_linked_not_copied(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "big.resS"
            source.write_bytes(b"x" * 1000)
            target = Path(folder) / "out" / "sub" / "big.resS"
            result = types.SimpleNamespace(linked=0, copied=0)
            phonebuild._place_by_link(source, target, result)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(result.linked + result.copied, 1)
            if result.linked:                                   # Windows without the right refuses links
                self.assertTrue(target.is_symlink())
                self.assertLess(phonebuild.tree_bytes([target.parent]), 1000)
            phonebuild._place_by_link(source, target, result)   # again over the first: no error
            self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_key_password_comes_from_the_environment_or_a_file_beside_the_key(self):
        with tempfile.TemporaryDirectory() as folder:
            config = phonebuild.Config.from_dict(raw_config(Path(folder)))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(phonebuild.PASSWORD_VARIABLE, None)
                with self.assertRaises(ToolError):
                    phonebuild.key_password(config)
                made = phonebuild.key_password(config, create=True)
                self.assertEqual(len(made), 32)
                self.assertEqual(phonebuild.key_password(config), made)
                self.assertEqual(config.key.with_suffix(".pass").read_text(encoding="ascii").strip(), made)
            with mock.patch.dict(os.environ, {phonebuild.PASSWORD_VARIABLE: "given"}):
                self.assertEqual(phonebuild.key_password(config), "given")

    def test_tree_sampler_counts_this_process(self):
        with tempfile.TemporaryDirectory() as folder:
            sampler = phonebuild.TreeSampler(Path(folder))
            sampler.sample()
            self.assertIsNotNone(sampler.min_free)
            if os.path.isdir("/proc/self"):
                self.assertGreater(sampler.peak_tree_kb, 0)

    def test_phone_editor_names_the_prepared_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder) / "dotnet"
            tools.mkdir()
            (tools / "il2cpp").write_bytes(b"")
            editor = phonebuild.PhoneEditor("6000.3.8f1", Path(folder) / "unity", tools)
            self.assertEqual(editor.deploy_tool("il2cpp"), tools / "il2cpp")
            with self.assertRaises(ToolError):
                editor.deploy_tool("UnityLinker")
            self.assertEqual(editor.il2cpp_root, Path(folder) / "unity" / "il2cpp")


if __name__ == "__main__":
    unittest.main()
