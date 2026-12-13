# SPDX-License-Identifier: AGPL-3.0-or-later
"""The native build driver: commands, what counts as up to date, progress lines, the report.

A stand-in compiler (a Python script started through the toolchain's ``launcher``) writes
objects, dependency files and a line per call, so no NDK, Unity or game file is needed.
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

from k2c import nativebuild
from k2c.androidsdk import ToolError

FAKE_COMPILER = r'''
import os, re, sys, time
from pathlib import Path

args = sys.argv[1:]
calls = Path(__file__).with_name("calls")


def note(text):
    # One file a call: several compilers run at once, and lines appended to one file can be lost.
    calls.mkdir(exist_ok=True)
    (calls / ("%d-%d.txt" % (os.getpid(), time.time_ns()))).write_text(text, encoding="utf-8")


if args == ["--version"]:
    print("stand-in clang 1.0")
    sys.exit(0)
if len(args) == 1 and args[0].startswith("@"):
    words = [line.strip().strip('"') for line in Path(args[0][1:]).read_text(encoding="utf-8").splitlines()]
    out = Path(words[words.index("-o") + 1])
    objects = [word for word in words if word.endswith(".o")]
    out.write_text("\n".join(Path(word).read_text(encoding="utf-8") for word in objects), encoding="utf-8")
    note("link %d" % len(objects))
    sys.exit(0)
out = Path(args[args.index("-o") + 1])
source = Path(args[-1])
text = source.read_text(encoding="utf-8")
if "DOES NOT COMPILE" in text:
    print("error: this file does not compile")
    sys.exit(1)
includes = [Path(arg[2:]) for arg in args if arg.startswith("-I")]
headers = []
for name in re.findall(r'#include "([^"]+)"', text):
    for folder in [source.parent, *includes]:
        if (folder / name).is_file():
            headers.append(folder / name)
            break
out.write_text("object of %s\n" % source.name, encoding="utf-8")
if "-MF" in args:
    lines = [str(source), *[str(header) for header in headers]]
    Path(args[args.index("-MF") + 1]).write_text(
        "%s: \\\n" % str(out).replace(" ", "\\ ") + " \\\n".join('  "%s"' % line.replace("\\", "/") for line in lines)
        + "\n", encoding="utf-8")
note("compile %s" % source.name)
'''


def make_tree(root: Path) -> tuple[Path, Path]:
    """A generated-code folder and an il2cpp folder with one file of every kind."""
    cpp, il2cpp = root / "cpp", root / "il2cpp"
    files = {
        cpp / "Game.cpp": '#include "Game.h"\nint game;\n',
        cpp / "Game.h": "// header\n",
        cpp / "Tables.c": "int tables;\n",
        il2cpp / "libil2cpp" / "il2cpp-config.h": "// config\n",
        il2cpp / "libil2cpp" / "vm" / "Runtime.cpp": '#include "il2cpp-config.h"\nint runtime;\n',
        il2cpp / "libil2cpp" / "os" / "Posix" / "File.cpp": "int file;\n",
        il2cpp / "libil2cpp" / "os" / "Win32" / "File.cpp": "int win_file;\n",
        il2cpp / "libil2cpp" / "os" / "ClassLibraryPAL" / "brotli" / "common" / "constants.c": "int brotli;\n",
        il2cpp / "libil2cpp" / "pch" / "pch-cpp.cpp": "int never_compiled;\n",
        il2cpp / "external" / "xamarin-android" / "xamarin_getifaddrs.c": "int ifaddrs;\n",
        il2cpp / "external" / "zlib" / "inflate.c": "int inflate;\n",
        il2cpp / "external" / "bdwgc" / "extra" / "gc.c": "int gc;\n",
        il2cpp / "external" / "bdwgc" / "extra" / "krait_signal_handler.c": "int krait;\n",
        il2cpp / "external" / "bdwgc" / "extra" / "msvc_dbg.c": "int never_compiled_either;\n",
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return cpp, il2cpp


class Plan(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.cpp, self.il2cpp = make_tree(self.root)

    def tearDown(self):
        self.folder.cleanup()

    def units(self, **options) -> dict:
        return {unit.object.name: unit for unit in nativebuild.plan(self.cpp, self.il2cpp, self.root / "obj", **options)}

    def test_every_source_once_and_nothing_else(self):
        units = self.units()
        self.assertEqual(sorted(unit.source.name for unit in units.values()),
                         sorted(["Game.cpp", "Tables.c", "Runtime.cpp", "File.cpp", "File.cpp", "constants.c",
                                 "xamarin_getifaddrs.c", "inflate.c", "gc.c", "krait_signal_handler.c"]))
        self.assertEqual(len({unit.object for unit in units.values()}), 10, "two sources share an object file")

    def test_flags_by_kind(self):
        units = self.units()
        game, tables = units["Game.o"], units["Tables.o"]
        runtime, zlib, gc = units["libil2cpp__vm__Runtime.o"], units["inflate.o"], units["gc.o"]
        self.assertEqual((game.group, game.language, tables.language), ("generated", "c++", "c"))
        for flag in ("-std=c++17", "-fno-rtti", "-fexceptions", "-DHAVE_BDWGC_GC", "-DTARGET_ARM64", "-Os", "-fPIC",
                     f"-I{self.cpp.as_posix()}"):
            self.assertIn(flag, game.flags)
        self.assertNotIn("-std=c++17", tables.flags)
        self.assertNotIn("-fno-rtti", tables.flags)
        self.assertIn("-DGC_NOT_DLL", runtime.flags)
        self.assertNotIn("-DHAVE_BDWGC_GC", runtime.flags)
        self.assertIn("-fno-exceptions", zlib.flags)
        self.assertNotIn("-fexceptions", zlib.flags)
        self.assertIn('-DDEFAULT_GC_NAME="BDWGC"', gc.flags)
        position = game.flags.index("-target")
        self.assertEqual(game.flags[position + 1], "aarch64-linux-android25")

    def test_debug_information_is_opt_in(self):
        self.assertNotIn("-g", self.units()["Game.o"].flags)
        self.assertIn("-g", self.units(debug_info=True)["Game.o"].flags)

    def test_every_compile_maps_the_sources_folders_to_neutral_names(self):
        for unit in self.units().values():
            self.assertIn(f"-ffile-prefix-map={self.il2cpp}=il2cpp", unit.flags, unit.source.name)
            self.assertIn(f"-ffile-prefix-map={self.cpp}=cpp", unit.flags, unit.source.name)
            self.assertIn(f"-ffile-prefix-map={Path.home()}=~", unit.flags, unit.source.name)
        with mock.patch.object(Path, "home", side_effect=RuntimeError("no home")):
            units = self.units()
        self.assertTrue(all(f"-ffile-prefix-map={self.il2cpp}=il2cpp" in unit.flags for unit in units.values()))

    def test_large_generated_cpp_can_be_left_unoptimized(self):
        units = self.units(unoptimized_over_mb=0.00001)
        self.assertIn("-O0", units["Game.o"].flags)
        self.assertNotIn("-Os", units["Game.o"].flags)
        for name in ("Tables.o", "libil2cpp__vm__Runtime.o", "inflate.o"):
            self.assertIn("-Os", units[name].flags, name)
        self.assertIn("-Os", self.units(unoptimized_over_mb=1)["Game.o"].flags, "a small file lost its optimisation")
        self.assertLess(nativebuild.estimate_mb(units["Game.o"]), nativebuild.estimate_mb(self.units()["Game.o"]) + 1)

    def test_other_abi_and_unknown_abi(self):
        flags = self.units(abi="x86_64")["Game.o"].flags
        self.assertEqual(flags[flags.index("-target") + 1], "x86_64-linux-android25")
        self.assertIn("-msse4.2", flags)
        for arm_only in ("-march=armv8-a", "-DTARGET_ARM64", "-mllvm"):
            self.assertNotIn(arm_only, flags)
        with self.assertRaises(ToolError):
            self.units(abi="mips")

    def test_missing_inputs_are_named(self):
        with self.assertRaisesRegex(ToolError, "no generated C\\+\\+"):
            nativebuild.plan(self.root / "empty", self.il2cpp, self.root / "obj")
        with self.assertRaisesRegex(ToolError, "runtime sources"):
            nativebuild.plan(self.cpp, self.root / "nowhere", self.root / "obj")

    def test_compile_command(self):
        unit = self.units()["Game.o"]
        toolchain = nativebuild.Toolchain(Path("/ndk/clang++"), Path("/sys root"), extra=("-resource-dir", "/r"),
                                          launcher=("/system/bin/linker64",))
        command = nativebuild.compile_command(toolchain, unit, depfile=Path("/tmp/x.d"))
        self.assertEqual(command[:2], ["/system/bin/linker64", str(Path("/ndk/clang++"))])
        self.assertEqual(command[2:5], ["-resource-dir", "/r", "--sysroot=/sys root"])
        self.assertEqual(command[-4:], ["-c", "-x", "c++", unit.source.as_posix()])
        self.assertEqual(command[command.index("-o") + 1], unit.object.as_posix())
        self.assertEqual(command[command.index("-MF") - 2:command.index("-MF") + 2], ["-MMD", "-MV", "-MF", "/tmp/x.d"])
        self.assertNotIn("-MF", nativebuild.compile_command(toolchain, unit))

    def test_link_arguments(self):
        toolchain = nativebuild.Toolchain(Path("clang++"))
        arguments = nativebuild.link_arguments(toolchain, "arm64-v8a", [Path("a.o"), Path("b.o")], [Path("baselib.a")],
                                               Path("out/libil2cpp.so"), threads=1)
        for word in ("a.o", "b.o", "-shared", "-fuse-ld=lld", "-Wl,-z,max-page-size=16384", "-Wl,--strip-all",
                     "-Wl,--threads=1", "-Wl,-soname=libil2cpp.so", "-Wl,--no-undefined", "baselib.a"):
            self.assertIn(word, arguments)
        self.assertEqual(arguments[-1], "-llog")
        self.assertLess(arguments.index("b.o"), arguments.index("baselib.a"))
        kept = nativebuild.link_arguments(toolchain, "arm64-v8a", [Path("a.o")], [], Path("x.so"), debug_info=True)
        self.assertNotIn("-Wl,--strip-all", kept)

    def test_the_link_does_not_look_through_the_drivers_link(self):
        # Inside the app clang++ is a link into the native library folder; the linker (ld.lld) is
        # another link beside it, and is found only when the driver keeps the name it was started by.
        for abi in ("arm64-v8a", "x86_64"):
            arguments = nativebuild.link_arguments(nativebuild.Toolchain(Path("clang++")), abi, [Path("a.o")], [],
                                                   Path("x.so"))
            self.assertIn("-no-canonical-prefixes", arguments)
            self.assertLess(arguments.index("-no-canonical-prefixes"), arguments.index("-shared"))

    def test_link_arguments_name_the_cxx_runtime_the_toolchain_asks_for(self):
        ndk = nativebuild.link_arguments(nativebuild.Toolchain(Path("clang++")), "x86_64", [Path("a.o")], [],
                                         Path("x.so"))
        self.assertIn("-static-libstdc++", ndk)
        self.assertNotIn("-nostdlib++", ndk)
        runtime = nativebuild.static_cxx_runtime(Path("/sys/usr/lib/x86_64-linux-android"))
        other = nativebuild.Toolchain(Path("clang++"), cxx_runtime=runtime, link_extra=("-L/rt/x86_64",))
        arguments = nativebuild.link_arguments(other, "x86_64", [Path("a.o")], [Path("baselib.a")], Path("x.so"))
        self.assertNotIn("-static-libstdc++", arguments)
        for word in ("-nostdlib++", "/sys/usr/lib/x86_64-linux-android/libc++_static.a",
                     "/sys/usr/lib/x86_64-linux-android/libc++abi.a", "-L/rt/x86_64"):
            self.assertIn(word, arguments)
        # By path: a -L to that folder would let the linker take its static libc.a for -lc.
        self.assertFalse(any(word.startswith("-L") and "usr/lib" in word for word in arguments))
        self.assertFalse(any(word.startswith("-l:libc++") for word in arguments))
        # the runtime archives come after the objects, as a linker reads them
        self.assertLess(arguments.index("a.o"), arguments.index("/sys/usr/lib/x86_64-linux-android/libc++_static.a"))
        self.assertIn("x86_64-linux-android25", arguments)
        self.assertNotIn("-DTARGET_ARM64", " ".join(arguments))


class Depfile(unittest.TestCase):
    def test_quoted_bare_and_continued(self):
        text = ('C:/work/obj\\ dir/a.o: \\\n  C:/src/a.cpp \\\n  "C:/Program Files/x/inc dir/a b.h" \\\r\n'
                '  /usr/include/c.h\n')
        self.assertEqual(nativebuild.parse_depfile(text),
                         ["C:/src/a.cpp", "C:/Program Files/x/inc dir/a b.h", "/usr/include/c.h"])

    def test_empty(self):
        self.assertEqual(nativebuild.parse_depfile(""), [])


class Budget(unittest.TestCase):
    def test_largest_first_and_never_over_budget(self):
        units = [object(), object(), object()]
        scheduler = nativebuild._Scheduler([(100.0, units[0]), (80.0, units[1]), (10.0, units[2])], budget_mb=115.0)
        self.assertEqual(scheduler.take(), (100.0, units[0]))
        self.assertEqual(scheduler.take(), (10.0, units[2]), "the small file fits beside the large one")
        got = []
        waiter = threading.Thread(target=lambda: got.append(scheduler.take()), daemon=True)
        waiter.start()
        waiter.join(0.3)
        self.assertEqual(got, [], "80 MiB started beside 110 MiB of 115")
        scheduler.give_back(100.0, True)
        waiter.join(5)
        self.assertEqual(got, [(80.0, units[1])])
        self.assertIsNone(scheduler.take())

    def test_a_file_over_the_whole_budget_still_runs_alone(self):
        unit = object()
        scheduler = nativebuild._Scheduler([(900.0, unit)], budget_mb=100.0)
        self.assertEqual(scheduler.take(), (900.0, unit))

    def test_a_failure_stops_new_work(self):
        scheduler = nativebuild._Scheduler([(1.0, object()), (1.0, object())], budget_mb=None)
        need, _ = scheduler.take()
        scheduler.give_back(need, False)
        self.assertIsNone(scheduler.take())


class Build(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.cpp, self.il2cpp = make_tree(self.root)
        self.compiler = self.root / "tool" / "fake_clang.py"
        self.compiler.parent.mkdir()
        self.compiler.write_text(FAKE_COMPILER, encoding="utf-8")
        self.calls = self.compiler.with_name("calls")
        self.toolchain = nativebuild.Toolchain(self.compiler, launcher=(sys.executable,))
        self.out = self.root / "out" / "libil2cpp.so"

    def tearDown(self):
        self.folder.cleanup()

    def called(self) -> list[str]:
        """What the stand-in compiler was called for since the last build started."""
        return [path.read_text(encoding="utf-8") for path in self.calls.glob("*.txt")]

    def build(self, **options) -> tuple[dict, list[str], list[str]]:
        """Run the driver; returns its report, what the compiler was called for, and the progress lines."""
        shutil.rmtree(self.calls, ignore_errors=True)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            report = nativebuild.build(self.cpp, self.il2cpp, self.out, self.root / "work", self.toolchain, [],
                                       jobs=3, report=self.root / "work" / "report.json", say=lambda *_: None,
                                       **options)
        calls = self.called()
        progress = [line for line in printed.getvalue().splitlines() if line.startswith("@progress ")]
        return report, sorted(calls), progress

    def test_first_build_compiles_everything_and_links(self):
        report, calls, progress = self.build()
        self.assertEqual(len([call for call in calls if call.startswith("compile")]), 10)
        self.assertIn("link 10", calls)
        self.assertTrue(self.out.is_file())
        self.assertEqual((report["files"], report["compiled"], report["relinked"]), (10, 10, True))
        self.assertEqual(json.loads((self.root / "work" / "report.json").read_text(encoding="utf-8"))["files"], 10)
        for entry in report["units"]:
            self.assertFalse(entry["skipped"])
            self.assertGreater(entry["seconds"], 0)
            self.assertTrue(entry["peak_rss"] or entry["peak_commit"], "no memory peak was measured")
        self.assertGreater(report["compile_peak_bytes"], 0)
        self.assertIn("seconds", report["link"])
        self.assertEqual(list((self.root / "work" / "obj").rglob("*.part")), [])

    def test_progress_lines(self):
        _, _, progress = self.build()
        self.assertEqual(len(progress), 11)
        counts = [int(line.split()[1]) for line in progress]
        self.assertEqual(counts, list(range(1, 12)))
        self.assertTrue(all(line.split()[2] == "11" for line in progress))
        self.assertEqual(progress[-1], "@progress 11 11 libil2cpp.so")
        _, _, again = self.build()
        self.assertEqual(again, ["@progress 10 11 up-to-date", "@progress 11 11 libil2cpp.so"])

    def test_compile_and_link_as_separate_steps(self):
        with self.assertRaises(ToolError) as caught:
            self.build(steps=("link",))
        self.assertIn("not compiled yet", str(caught.exception))
        report, calls, progress = self.build(steps=("compile",))
        self.assertEqual(len(calls), 10)
        self.assertNotIn("link 10", calls)
        self.assertFalse(self.out.is_file())
        self.assertTrue(report["link"]["not_run"])
        self.assertIsNone(report["library_bytes"])
        self.assertEqual(progress[-1].split()[1:3], ["10", "10"])        # ten files, no link in the count
        report, calls, progress = self.build(steps=("link",))
        self.assertEqual(calls, ["link 10"])
        self.assertTrue(self.out.is_file())
        self.assertEqual((report["compiled"], report["relinked"]), (0, True))
        self.assertEqual(progress[-1], "@progress 11 11 libil2cpp.so")
        with self.assertRaises(ToolError):
            self.build(steps=("install",))

    def test_second_build_does_nothing(self):
        self.build()
        report, calls, _ = self.build()
        self.assertEqual(calls, [])
        self.assertEqual((report["compiled"], report["relinked"]), (0, False))
        self.assertTrue(all(entry["skipped"] for entry in report["units"]))

    def test_changed_source_alone_is_recompiled(self):
        self.build()
        (self.cpp / "Tables.c").write_text("int tables = 2;\n", encoding="utf-8")
        report, calls, _ = self.build()
        self.assertEqual(calls, ["compile Tables.c", "link 10"])
        self.assertEqual(report["compiled"], 1)

    def test_rewritten_but_identical_source_is_not_recompiled(self):
        self.build()
        path = self.cpp / "Game.cpp"
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        _, calls, _ = self.build()
        self.assertEqual(calls, [])

    def test_changed_header_recompiles_its_users(self):
        self.build()
        (self.cpp / "Game.h").write_text("// header, changed\n", encoding="utf-8")
        _, calls, _ = self.build()
        self.assertEqual(calls, ["compile Game.cpp", "link 10"])
        (self.il2cpp / "libil2cpp" / "il2cpp-config.h").write_text("// config, changed\n", encoding="utf-8")
        _, calls, _ = self.build()
        self.assertEqual(calls, ["compile Runtime.cpp", "link 10"])

    def test_changed_flags_recompile_everything(self):
        self.build()
        _, calls, _ = self.build(debug_info=True)
        self.assertEqual(len(calls), 11)

    def test_failed_file_is_reported_and_the_rest_is_kept(self):
        good = (self.cpp / "Tables.c").read_text(encoding="utf-8")
        (self.cpp / "Tables.c").write_text("DOES NOT COMPILE\n", encoding="utf-8")
        with self.assertRaisesRegex(ToolError, "Tables.c"):
            self.build()
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "work" / "obj" / "generated" / "Tables.o").exists())
        before = set(self.called())
        (self.cpp / "Tables.c").write_text(good, encoding="utf-8")
        _, calls, _ = self.build()
        self.assertIn("compile Tables.c", calls)
        self.assertIn("link 10", calls)
        self.assertEqual(before & set(calls), set(), "a file that had compiled before the failure was compiled again")
        self.assertEqual(len(before | set(calls)), 10, "not every file was compiled once over the two runs")

    def test_lost_object_is_rebuilt(self):
        self.build()
        (self.root / "work" / "obj" / "zlib" / "inflate.o").unlink()
        _, calls, _ = self.build()
        self.assertEqual(calls, ["compile inflate.c", "link 10"])

    def test_missing_library_is_relinked(self):
        self.build()
        self.out.unlink()
        _, calls, _ = self.build()
        self.assertEqual(calls, ["link 10"])

    def test_memory_budget_still_builds_everything(self):
        report, calls, _ = self.build(memory_budget_mb=1.0)
        self.assertEqual(report["compiled"], 10)
        self.assertEqual(len(calls), 11)


class Measuring(unittest.TestCase):
    def test_time_memory_and_exit_code(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "out.log"
            measured = nativebuild.run_measured(
                [sys.executable, "-c", "x = bytearray(40 * 2**20); print('made', len(x)); raise SystemExit(3)"], log)
            self.assertEqual(measured.returncode, 3)
            self.assertIn("made", log.read_text(encoding="utf-8"))
            self.assertGreater(measured.peak, 40 * 2**20)
            self.assertGreater(measured.seconds, 0)

    def test_a_tool_that_does_not_exist(self):
        with self.assertRaises(ToolError):
            nativebuild.run_measured([str(Path("no-such-folder") / "no-such-tool")])

    #: Counts its runs in a file; exits as a shell reports a segmentation fault until run ``good``.
    TOOL = ("import sys, pathlib; count = pathlib.Path(sys.argv[1]); n = int(count.read_text()) + 1 if count.exists() else 1; "
            "count.write_text(str(n)); print('run', n); raise SystemExit(0 if n >= int(sys.argv[2]) else int(sys.argv[3]))")

    def crashing(self, folder, good, code=139, tries=3):
        count, log, said = Path(folder) / "count", Path(folder) / "tool.log", []
        measured = nativebuild.run_measured([sys.executable, "-c", self.TOOL, str(count), str(good), str(code)], log,
                                            crash_tries=tries, say=lambda text, **_: said.append(text))
        return measured, int(count.read_text()), log, said

    def test_a_tool_that_crashed_is_run_again_and_its_output_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            measured, runs, log, said = self.crashing(folder, good=2)
            self.assertEqual((measured.returncode, runs), (0, 2))
            self.assertIn("run 2", log.read_text(encoding="utf-8"))
            self.assertIn("run 1", Path(f"{log}.crash1").read_text(encoding="utf-8"))
            self.assertEqual(len(said), 1)
            self.assertIn("crashed (exit code 139); starting it again, run 2 of 3", said[0])

    def test_a_tool_that_always_crashes_stops_after_the_tries(self):
        with tempfile.TemporaryDirectory() as folder:
            measured, runs, log, said = self.crashing(folder, good=99)
            self.assertEqual((measured.returncode, runs, len(said)), (139, 3, 2))
            self.assertIn("run 3", log.read_text(encoding="utf-8"))

    def test_a_tool_that_fails_by_itself_or_is_not_asked_is_not_run_again(self):
        with tempfile.TemporaryDirectory() as folder:
            measured, runs, _, said = self.crashing(folder, good=99, code=3)
            self.assertEqual((measured.returncode, runs, said), (3, 1, []))
        with tempfile.TemporaryDirectory() as folder:
            measured, runs, _, said = self.crashing(folder, good=99, tries=1)
            self.assertEqual((measured.returncode, runs, said), (139, 1, []))

    def test_what_counts_as_a_crash(self):
        for code in (-11, -6, -4, -7, 139, 0xC0000005, -1073741819):
            self.assertTrue(nativebuild.crashed(code), code)
        for code in (0, 1, 3, -9, -15, 137):
            self.assertFalse(nativebuild.crashed(code), code)


class Options(unittest.TestCase):
    def test_nothing_set_changes_nothing(self):
        options = nativebuild.StepOptions.from_environment({})
        self.assertEqual(options, nativebuild.StepOptions())
        self.assertEqual(options.convert_arguments(), [])
        self.assertIsNone(options.convert_environment({}))
        self.assertEqual(options.output_key(), "generics=default;unoptimized_over_mb=0")

    def test_settings_are_read(self):
        options = nativebuild.StepOptions.from_environment({
            "K2C_NATIVE_JOBS": "4", "K2C_NATIVE_MEMORY_MB": "3000", "K2C_NATIVE_LINK_THREADS": "1",
            "K2C_NATIVE_CONVERT_JOBS": " 2 ", "K2C_NATIVE_LOW_MEMORY": "1",
            "K2C_NATIVE_GENERICS": "EnableFullSharing", "K2C_NATIVE_UNOPTIMIZED_OVER_MB": "16"})
        self.assertEqual((options.jobs, options.memory_budget_mb, options.link_threads, options.convert_jobs),
                         (4, 3000.0, 1, 2))
        self.assertEqual(options.convert_arguments(), ["--generics-option=EnableFullSharing"])
        self.assertEqual(options.convert_environment({"PATH": "x"}), {"PATH": "x", "DOTNET_gcServer": "0"})
        self.assertEqual(options.unoptimized_over_mb, 16.0)

    def test_only_what_changes_the_library_is_in_the_key(self):
        plain = nativebuild.StepOptions.from_environment({})
        how = nativebuild.StepOptions.from_environment({"K2C_NATIVE_JOBS": "2", "K2C_NATIVE_LOW_MEMORY": "1",
                                                        "K2C_NATIVE_MEMORY_MB": "2000"})
        shared = nativebuild.StepOptions.from_environment({"K2C_NATIVE_GENERICS": "EnableFullSharing"})
        unoptimized = nativebuild.StepOptions.from_environment({"K2C_NATIVE_UNOPTIMIZED_OVER_MB": "16"})
        self.assertEqual(plain.output_key(), how.output_key())
        self.assertEqual(len({plain.output_key(), shared.output_key(), unoptimized.output_key()}), 3)

    def test_wrong_values_are_refused(self):
        for environ in ({"K2C_NATIVE_JOBS": "many"}, {"K2C_NATIVE_JOBS": "0"}, {"K2C_NATIVE_MEMORY_MB": "-1"},
                        {"K2C_NATIVE_GENERICS": "Everything"}):
            with self.assertRaises(ToolError, msg=str(environ)):
                nativebuild.StepOptions.from_environment(environ)

    def test_zero_low_memory_is_off(self):
        self.assertFalse(nativebuild.StepOptions.from_environment({"K2C_NATIVE_LOW_MEMORY": "0"}).low_memory_convert)

    def test_changed_conversion_settings_empty_the_generated_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            nativebuild._fresh_cpp_folder(work, "arm64-v8a;[]")
            (work / "cpp").mkdir()
            (work / "cpp" / "Generics1.cpp").write_text("// left over", encoding="utf-8")
            (work / "data").mkdir()
            nativebuild._fresh_cpp_folder(work, "arm64-v8a;[]")
            self.assertTrue((work / "cpp" / "Generics1.cpp").is_file(), "same settings: the folder stays")
            nativebuild._fresh_cpp_folder(work, "arm64-v8a;['--generics-option=EnableFullSharing']")
            self.assertFalse((work / "cpp").exists())
            self.assertFalse((work / "data").exists())

    def test_a_generated_folder_of_unknown_settings_is_emptied(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            (work / "cpp").mkdir(parents=True)
            (work / "cpp" / "old.cpp").write_text("// whose?", encoding="utf-8")
            nativebuild._fresh_cpp_folder(work, "arm64-v8a;[]")
            self.assertFalse((work / "cpp").exists())


if __name__ == "__main__":
    unittest.main()
