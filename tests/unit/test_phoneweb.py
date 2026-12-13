# SPDX-License-Identifier: AGPL-3.0-or-later
"""k2c.phoneweb without game files: the plan, the configuration, the command lines, the markers."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from k2c import phoneweb
from k2c import version as versions
from k2c.androidsdk import ToolError


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Tree:
    """A made-up set of folders shaped like the ones the configuration names."""

    def __init__(self, root: Path):
        self.root = root
        self.unity, self.webgl, self.parts = root / "unity", root / "webgl", root / "parts"
        self.work, self.out = root / "work", root / "out"
        il2cpp = self.unity / "il2cpp"
        write(il2cpp / "libil2cpp" / "il2cpp-config.h")
        write(il2cpp / "libil2cpp" / "vm" / "Runtime.cpp", "int runtime;")
        write(il2cpp / "libil2cpp" / "os" / "ClassLibraryPAL" / "brotli" / "enc" / "utf8_util.c", "int utf8;")
        write(il2cpp / "libil2cpp" / "pch" / "pch-cpp.cpp", "int never;")
        write(il2cpp / "external" / "zlib" / "adler32.c", "int adler;")
        for name in ("gc.c", "krait_signal_handler.c"):
            write(il2cpp / "external" / "bdwgc" / "extra" / name, "int gc;")
        tools = self.webgl / "BuildTools"
        write(tools / "lib" / "Audio.js")
        write(tools / "lib" / "WebGL.js")
        write(tools / "lib" / "modules_wasm23" / "WebGLSupport_UnityPlayer.CoreModule_Dynamic.a")
        write(tools / "lib" / "modules_wasm23" / "zlib.a")
        write(tools / "prejs" / "FileSystem.js")
        write(tools / "UserJsprePlaceholder.js")
        write(tools / "Emscripten" / "emscripten" / "emcc.py")
        write(tools / "Emscripten" / "emscripten" / "cache" / "sysroot" / "include" / "stdio.h")
        write(self.webgl / "Variations" / phoneweb.VARIANT / "baselib.a")
        write(self.parts / "web" / "lib" / "k2c_ws.jslib", "// ws")
        write(self.parts / "web" / "lib" / "k2c_fs.jspre", "// our pre-js")

    def raw(self, **changes) -> dict:
        value = {"unity": str(self.unity), "webgl": str(self.webgl), "parts": str(self.parts),
                 "work": str(self.work), "out": str(self.out),
                 "tools": {"dotnet": str(self.root / "dotnet"), "llvm": str(self.root / "llvm"),
                           "python": [sys.executable], "node": str(self.root / "node"),
                           "binaryen": str(self.root / "binaryen"), "library_path": [str(self.root / "lib")]},
                 "jobs": 2, "memory_mb": 1800, "low_memory": True}
        value.update(changes)
        return value

    def config(self, **changes) -> phoneweb.Config:
        return phoneweb.Config.from_dict(self.raw(**changes))


class WithTree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = Tree(Path(self.tmp.name))


class Plan(unittest.TestCase):
    def test_stage_list_and_order(self):
        ids = [stage["id"] for stage in phoneweb.plan()]
        self.assertEqual(ids, ["patch", "link-managed", "convert", "compile", "registration", "link", "optimize",
                               "framework", "data", "site", "bundle"])
        self.assertEqual(list(phoneweb.CODE_STAGES), ids[1:8])
        for stage in phoneweb.plan():
            self.assertEqual(set(stage), {"id", "title", "weight", "resumable", "needs"})
            self.assertTrue(all(need in ids[:ids.index(stage["id"])] for need in stage["needs"]), stage)
        self.assertEqual([s["id"] for s in phoneweb.plan() if s["resumable"]], ["compile"])

    def test_plan_command_prints_json(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(phoneweb.main(["plan"]), 0)
        self.assertEqual(json.loads(out.getvalue()), phoneweb.plan())


class Configuration(WithTree):
    def test_a_complete_configuration_loads(self):
        config = self.tree.config()
        self.assertEqual(config.jobs, 2)
        self.assertTrue(config.low_memory)
        self.assertEqual(config.optimize, "roundtrip")
        self.assertEqual(config.link_opt, "O1")
        self.assertEqual(config.linked_dir, self.tree.work / "linked")
        self.assertEqual(config.sysroot, self.tree.webgl / "BuildTools" / "Emscripten" / "emscripten" / "cache" / "sysroot")

    def test_every_problem_is_named_at_once(self):
        raw = self.tree.raw(jobs=0, memory_mb=10, generics="some", optimize="O9", link_opt="O3")
        del raw["webgl"]
        raw["tools"]["python"] = "python"
        with self.assertRaises(ToolError) as caught:
            phoneweb.Config.from_dict(raw)
        text = str(caught.exception)
        for word in ("'webgl'", "'jobs'", "'memory_mb'", "'generics'", "'optimize'", "'link_opt'", "'tools.python'"):
            self.assertIn(word, text)

    def test_the_browser_files_settings(self):
        config = self.tree.config()
        self.assertEqual((config.dlc, config.relay, config.release_url, config.astc), ((), None, None, True))
        self.assertEqual(config.bundle_path, self.tree.out.parent / "game.k2cweb")
        config = self.tree.config(dlc=[2736340, 1708680, 1708680], relay="wss://relay.example.org/v1/ws",
                                  bundle=str(self.tree.root / "x.k2cweb"), astc=False, depot=str(self.tree.root))
        self.assertEqual(config.dlc, (1708680, 2736340))
        self.assertEqual(config.bundle_path, self.tree.root / "x.k2cweb")
        self.assertFalse(config.astc)
        raw = self.tree.raw(dlc=["1708680"], relay="wss://key@relay.example.org", release_url="ftp://x", astc="yes")
        with self.assertRaises(ToolError) as caught:
            phoneweb.Config.from_dict(raw)
        for word in ("'dlc'", "'relay'", "'release_url'", "'astc'"):
            self.assertIn(word, str(caught.exception))

    def test_use_anyway_is_a_switch_that_is_off_by_default(self):
        self.assertFalse(self.tree.config().use_anyway)
        self.assertTrue(self.tree.config(use_anyway=True).use_anyway)
        with self.assertRaises(ToolError) as caught:
            self.tree.config(use_anyway="yes")
        self.assertIn("'use_anyway' must be true or false", str(caught.exception))

    def test_optimising_needs_binaryen(self):
        raw = self.tree.raw()
        del raw["tools"]["binaryen"]
        with self.assertRaises(ToolError) as caught:
            phoneweb.Config.from_dict(raw)
        self.assertIn("tools.binaryen", str(caught.exception))
        raw["optimize"] = "none"
        self.assertEqual(phoneweb.Config.from_dict(raw).optimize, "none")

    def test_load_reports_a_file_that_is_not_json(self):
        path = write(self.tree.root / "bad.json", "{")
        with self.assertRaises(ToolError):
            phoneweb.Config.load(path)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(phoneweb.main(["stage", "link", "--config", str(path)]), 1)
        self.assertIn("not JSON", err.getvalue())

    def test_emscripten_config_names_this_devices_tools(self):
        text = phoneweb.emscripten_config_text(self.tree.config())
        scope: dict = {}
        exec(text, scope)       # the file is Python, as Emscripten reads it
        self.assertTrue(scope["LLVM_ROOT"].endswith("/llvm/bin"))
        self.assertTrue(scope["BINARYEN_ROOT"].endswith("/binaryen"))
        self.assertEqual(scope["JS_ENGINES"], [scope["NODE_JS"]])
        self.assertTrue(scope["FROZEN_CACHE"])

    def test_tool_environment(self):
        config = self.tree.config()
        os.environ["PYTHONHOME"] = "/somewhere"
        self.addCleanup(os.environ.pop, "PYTHONHOME", None)
        env = phoneweb.emcc_env(config)
        self.assertNotIn("PYTHONHOME", env)         # the tools must not inherit this Python's own folders
        self.assertEqual(env["LD_LIBRARY_PATH"], str(self.tree.root / "lib"))
        self.assertEqual(env["EM_FROZEN_CACHE"], "1")
        self.assertTrue(Path(env["EM_CONFIG"]).is_file())
        self.assertTrue(Path(env["TMPDIR"]).is_dir())

    def test_fileheap_environment_only_when_configured(self):
        config = self.tree.config()
        env, heap = phoneweb.fileheap_env(config, {"A": "1"}, "x")
        self.assertEqual((env, heap), ({"A": "1"}, None))
        library = write(self.tree.root / "libfileheap.so")
        raw = self.tree.raw()
        raw["tools"]["fileheap"] = str(library)
        env, heap = phoneweb.fileheap_env(phoneweb.Config.from_dict(raw), {"A": "1"}, "x", 2048)
        self.assertEqual(env["LD_PRELOAD"], str(library))
        self.assertEqual(env["K2C_HEAP_MB"], "2048")
        self.assertEqual(Path(env["K2C_HEAP_FILE"]), heap)
        raw["tools"]["fileheap"] = str(self.tree.root / "missing.so")
        with self.assertRaises(ToolError):
            phoneweb.fileheap_env(phoneweb.Config.from_dict(raw), {}, "x")


class Compile(WithTree):
    def units(self, **kwargs):
        cpp = self.tree.work / "il2cpp" / "cpp"
        write(cpp / "Assembly-CSharp.cpp", "int a;")
        write(cpp / "Assembly-CSharp_CodeGen.c", "int c;")
        write(cpp / "Il2CppInvokerTable.cpp", "x" * 4096)
        write(cpp / "il2cpp-config.h")
        return phoneweb.compile_plan(cpp, self.tree.unity / "il2cpp", self.tree.work / "obj", **kwargs)

    def test_groups_and_stable_order(self):
        units = self.units()
        self.assertEqual([(u.group, u.source.name) for u in units], [
            ("generated", "Assembly-CSharp.cpp"), ("generated", "Assembly-CSharp_CodeGen.c"),
            ("generated", "Il2CppInvokerTable.cpp"), ("runtime", "utf8_util.c"), ("runtime", "Runtime.cpp"),
            ("zlib", "adler32.c"), ("bdwgc", "gc.c"), ("bdwgc", "krait_signal_handler.c")])
        self.assertEqual(units, self.units())
        self.assertEqual(len({u.object for u in units}), len(units))

    def test_every_compile_maps_the_sources_folders_to_neutral_names(self):
        cpp, il2cpp = self.tree.work / "il2cpp" / "cpp", self.tree.unity / "il2cpp"
        for unit in self.units():
            self.assertIn(f"-ffile-prefix-map={il2cpp}=il2cpp", unit.flags, unit.source.name)
            self.assertIn(f"-ffile-prefix-map={cpp}=cpp", unit.flags, unit.source.name)

    def test_flags_follow_unitys_driver(self):
        by_name = {u.source.name: u for u in self.units()}
        generated = by_name["Assembly-CSharp.cpp"].flags
        for flag in ("-std=c++17", "-fno-rtti", "-fexceptions", "-O3", "-DHAVE_BDWGC_GC", "-fwasm-exceptions",
                     "-msimd128", "-fno-threadsafe-statics"):
            self.assertIn(flag, generated)
        self.assertNotIn("-sSUPPORT_LONGJMP=wasm", generated)       # only Emscripten's driver knows these
        self.assertNotIn("-msse4.2", generated)
        code_gen = by_name["Assembly-CSharp_CodeGen.c"].flags
        self.assertNotIn("-std=c++17", code_gen)
        self.assertNotIn("-fno-rtti", code_gen)
        self.assertIn("-DGC_NOT_DLL", by_name["Runtime.cpp"].flags)
        self.assertIn("-DIL2CPP_DEFAULT_DATA_DIR_PATH=Data", by_name["utf8_util.c"].flags)
        zlib = by_name["adler32.c"].flags
        self.assertIn("-fno-exceptions", zlib)
        self.assertNotIn("-fexceptions", zlib)
        gc = by_name["gc.c"].flags
        self.assertIn("-DGC_THREADS=1", gc)
        self.assertLess(gc.index("-DGC_THREADS=1"), gc.index("-UGC_THREADS"))

    def test_big_files_are_set_apart(self):
        units = {u.source.name: u for u in self.units(big_source_mb=0.001)}
        self.assertTrue(units["Il2CppInvokerTable.cpp"].big)
        self.assertFalse(units["Assembly-CSharp.cpp"].big)
        self.assertFalse(units["Assembly-CSharp_CodeGen.c"].big)    # the big tables in C need little memory
        self.assertIn("-O3", units["Il2CppInvokerTable.cpp"].flags)
        low = {u.source.name: u for u in self.units(big_source_mb=0.001, low_memory=True)}
        self.assertIn("-O0", low["Il2CppInvokerTable.cpp"].flags)
        self.assertNotIn("-O3", low["Il2CppInvokerTable.cpp"].flags)

    def test_command_is_clang_with_the_drivers_arguments(self):
        config = self.tree.config()
        unit = next(u for u in self.units() if u.source.name == "Assembly-CSharp_CodeGen.c")
        command = phoneweb.compile_command(config, unit)
        self.assertTrue(command[0].replace("\\", "/").endswith("/llvm/bin/clang++"))
        self.assertEqual(command[1:3], ["-target", "wasm32-unknown-emscripten"])
        self.assertIn("-wasm-enable-sjlj", command)
        self.assertIn("-D__SSE4_2__=1", command)
        self.assertTrue(any(word.startswith("--sysroot=") and word.endswith("/cache/sysroot") for word in command))
        self.assertEqual(command[-4:-1], ["-c", "-x", "c"])
        self.assertEqual(command[command.index("-o") + 1], phoneweb._posix(unit.object))

    def test_missing_generated_code_is_an_error(self):
        with self.assertRaises(ToolError):
            phoneweb.compile_plan(self.tree.work / "nothing", self.tree.unity / "il2cpp", self.tree.work / "obj")

    def test_compile_units_skips_what_is_up_to_date_and_reports_progress(self):
        """With a stand-in compiler: everything compiles once, nothing the second time, one file after a change."""
        compiler = write(self.tree.root / "llvm" / "bin" / "clang++",
                         "import sys\nargs = sys.argv[1:]\nopen(args[args.index('-o') + 1], 'w').write('obj')\n")
        units = self.units()
        config = self.tree.config()
        real = phoneweb.compile_command

        def with_python(config, unit):
            return [sys.executable, *real(config, unit)]
        phoneweb.compile_command = with_python
        self.addCleanup(setattr, phoneweb, "compile_command", real)
        out = io.StringIO()
        with redirect_stdout(out):
            first = phoneweb.compile_units(config, units, say=lambda text: None)
        self.assertEqual((first["files"], first["compiled"]), (len(units), len(units)))
        lines = [line for line in out.getvalue().splitlines() if line.startswith("@progress ")]
        self.assertEqual(lines[0], f"@progress 0 {len(units)} compiling")
        self.assertEqual(lines[-1].split()[1:3], [str(len(units)), str(len(units))])
        self.assertTrue(all(unit.object.is_file() for unit in units))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(phoneweb.compile_units(config, units, say=lambda text: None)["compiled"], 0)
            changed = units[0].source
            changed.write_text("int changed_and_longer;", encoding="utf-8")
            self.assertEqual(phoneweb.compile_units(config, units, say=lambda text: None)["compiled"], 1)
        self.assertTrue(compiler.is_file())

    def test_a_failing_compile_names_the_file(self):
        write(self.tree.root / "llvm" / "bin" / "clang++", "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
        units = self.units()[:1]
        real = phoneweb.compile_command
        phoneweb.compile_command = lambda config, unit: [sys.executable, *real(config, unit)]
        self.addCleanup(setattr, phoneweb, "compile_command", real)
        with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
            phoneweb.compile_units(self.tree.config(), units, say=lambda text: None)
        self.assertIn("Assembly-CSharp.cpp", str(caught.exception))
        self.assertIn("boom", str(caught.exception))
        self.assertFalse(units[0].object.exists())


class Link(WithTree):
    def test_link_line_in_the_editors_order(self):
        config = self.tree.config()
        objects = [self.tree.work / "obj" / "a.o", self.tree.work / "obj" / "b.o"]
        args = phoneweb.link_arguments(config, objects, self.tree.work / "link" / "build.js",
                                       [self.tree.parts / "web" / "lib" / "k2c_ws.jslib"])
        text = [phoneweb._posix(a) if isinstance(a, Path) else a for a in args]
        self.assertIn("-O1", text)
        self.assertIn("-sWASM_BIGINT=1", text)
        self.assertIn("-fwasm-exceptions", text)
        self.assertEqual(text[-2], "-o")
        first_object = text.index(phoneweb._posix(objects[0]))
        core = next(i for i, a in enumerate(text) if a.endswith("CoreModule_Dynamic.a"))
        baselib = next(i for i, a in enumerate(text) if a.endswith("/baselib.a"))
        ours = next(i for i, a in enumerate(text) if a.endswith("k2c_ws.jslib"))
        unity_lib = next(i for i, a in enumerate(text) if a.endswith("/lib/Audio.js"))
        pre = next(i for i, a in enumerate(text) if a.endswith("UserJsprePlaceholder.js"))
        self.assertLess(unity_lib, pre)
        self.assertLess(pre, first_object)
        self.assertLess(first_object, core)
        self.assertLess(core, baselib)
        self.assertLess(baselib, ours)
        self.assertEqual(text[unity_lib - 1], "--js-library")
        self.assertEqual(text[pre - 1], "--pre-js")

    def test_response_file_quoting(self):
        path = self.tree.work / "x.rsp"
        argument = phoneweb.response_file(path, ["-sEXPORTED=['a','b']", Path("C:/a b/c.o"), 'q"t'], quoted=True)
        self.assertTrue(argument.startswith("@"))
        self.assertEqual(path.read_text(encoding="utf-8").splitlines(),
                         ["\"-sEXPORTED=['a','b']\"", '"C:/a b/c.o"', '"q\\"t"'])
        phoneweb.response_file(path, ["--a=1", Path("b/c")])
        self.assertEqual(path.read_text(encoding="utf-8").splitlines(), ["--a=1", "b/c"])

    def test_framework_needs_the_placeholder_exactly_once(self):
        build = f"head\n{phoneweb.JSPRE_PLACEHOLDER}\ntail\n"
        self.assertEqual(phoneweb.assemble_framework(build, ["one", "two"]), "head\none\ntwo\ntail\n")
        with self.assertRaises(ToolError):
            phoneweb.assemble_framework("head\ntail\n", [])
        with self.assertRaises(ToolError):
            phoneweb.assemble_framework(build + build, [])

    def test_wasm_opt_modes(self):
        roundtrip = phoneweb.wasm_opt_arguments("roundtrip", Path("a.wasm"), Path("b.wasm"))
        self.assertEqual(roundtrip[:3], ["a.wasm", "-o", "b.wasm"])
        self.assertIn("--enable-exception-handling", roundtrip)
        full = phoneweb.wasm_opt_arguments("O2", Path("a.wasm"), Path("b.wasm"))
        self.assertIn("-O2", full)
        self.assertLess(full.index("-O2"), full.index("a.wasm"))

    def test_convert_names_every_assembly_in_a_host_independent_order(self):
        linked = self.tree.work / "linked"
        for name in ("mscorlib.dll", "Assembly-CSharp.dll", "UnityEngine.AIModule.dll", "UnityEngine.AccessibilityModule.dll"):
            write(linked / name)
        args = phoneweb.convert_arguments(self.tree.config(generics="full"), linked, self.tree.work / "il2cpp")
        named = [Path(a.split("=", 1)[1]).name for a in args if a.startswith("--assembly=")]
        self.assertEqual(named, ["Assembly-CSharp.dll", "mscorlib.dll", "UnityEngine.AccessibilityModule.dll",
                                 "UnityEngine.AIModule.dll"])
        self.assertIn("--platform=WebGL", args)
        self.assertIn("--architecture=EmscriptenJavaScript", args)
        self.assertNotIn("--compile-cpp", args)
        self.assertIn("--generics-option=EnableFullSharing", args)
        with self.assertRaises(ToolError):
            phoneweb.convert_arguments(self.tree.config(), self.tree.work / "empty", self.tree.work / "il2cpp")


class Stages(WithTree):
    def linked_wasm(self):
        link = self.tree.work / "link"
        write(link / "build.js", f"a\n{phoneweb.JSPRE_PLACEHOLDER}\nb\n")
        (link / "build.wasm").write_bytes(b"\0asm\1\0\0\0")

    def run_stage(self, config, stage_id):
        out = io.StringIO()
        with redirect_stdout(out):
            result = phoneweb.run_stage(config, stage_id)
        return result, out.getvalue()

    def test_unknown_stage(self):
        with self.assertRaises(ToolError):
            phoneweb.run_stage(self.tree.config(), "pack")

    def test_optimize_none_and_framework_then_nothing_to_do(self):
        config = self.tree.config(optimize="none")
        self.linked_wasm()
        result, text = self.run_stage(config, "optimize")
        self.assertFalse(result["skipped"])
        self.assertIn("@progress 0 1 ", text)
        self.assertIn("@progress 1 1 ", text)
        result, _ = self.run_stage(config, "framework")
        self.assertFalse(result["skipped"])
        framework = self.tree.out / "Build" / "k2c.framework.js"
        self.assertEqual(framework.read_text(encoding="utf-8"), "a\n// our pre-js\nb\n")
        self.assertEqual((self.tree.out / "Build" / "k2c.wasm").read_bytes(), b"\0asm\1\0\0\0")
        summary = json.loads((self.tree.out / "phoneweb.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["optimize"], "none")
        # a second call does nothing and says so
        result, text = self.run_stage(config, "framework")
        self.assertTrue(result["skipped"])
        self.assertIn("already done", text)
        # a new result of the stage it reads makes the stage run again
        result, _ = self.run_stage(config, "optimize")
        self.assertTrue(result["skipped"])
        phoneweb._write_json(phoneweb.marker_path(config, "link"), {"key": "another link", "outputs": []})
        result, _ = self.run_stage(config, "optimize")
        self.assertFalse(result["skipped"])

    def test_a_deleted_output_makes_the_stage_run_again(self):
        config = self.tree.config(optimize="none")
        self.linked_wasm()
        self.run_stage(config, "optimize")
        (self.tree.work / "link" / "optimized.wasm").unlink()
        result, _ = self.run_stage(config, "optimize")
        self.assertFalse(result["skipped"])

    def test_link_managed_refuses_when_linked_is_given(self):
        config = self.tree.config(linked=str(self.tree.root / "linked"))
        with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
            phoneweb.run_stage(config, "link-managed")
        self.assertIn("linked", str(caught.exception))

    def test_link_inputs_want_the_registration_objects(self):
        build = phoneweb.Build(self.tree.config())
        write(build.objects / "generated" / "a.o")
        with self.assertRaises(ToolError):
            phoneweb.link_inputs(build)
        for name in ("UnityClassRegistration", "UnityICallRegistration", "K2CStubs"):
            write(build.objects / "registration" / f"{name}.o")
        write(build.objects / "runtime" / "r.o")
        names = [path.name for path in phoneweb.link_inputs(build)]
        self.assertEqual(names, ["UnityClassRegistration.o", "UnityICallRegistration.o", "K2CStubs.o", "a.o", "r.o"])

    def test_the_game_stages_need_the_game(self):
        for stage_id in ("patch", "data", "site"):
            with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
                phoneweb.run_stage(self.tree.config(), stage_id)
            self.assertIn("'depot'", str(caught.exception))

    def test_site_writes_the_description_with_the_relay_and_bundle_packs_it(self):
        from unittest import mock
        from k2c import webbundle, webgame
        relay = "wss://relay.example.org/v1/ws"
        data = self.tree.root / "game" / "Data"
        data.mkdir(parents=True)
        for name in webgame.PAGE_FILES:
            write(self.tree.parts / "web" / "page" / name, f"page {name}")
        built = self.tree.out / "Build"
        write(built / "k2c.framework.js", "function unityFramework(m) {}\n")
        (built / "k2c.wasm").write_bytes(b"\0asm\1\0\0\0" * 64)
        write(self.tree.out / "data" / "pack.0123.json", json.dumps({"format": 1, "parts": [], "files": []}))
        write(self.tree.out / "audio" / "audio.0123.json", json.dumps({"format": 1, "clips": []}))
        write(self.tree.out / "StreamingAssets" / "a.json", "{}")
        write(self.tree.work / "data" / "data.json", json.dumps({"pack": "data/pack.0123.json",
                                                                 "audio": "audio/audio.0123.json"}))
        write(self.tree.work / "patched.json", json.dumps({"game_version": "2.5.0", "target": "web"}))
        bundle = self.tree.root / "game.k2cweb"
        config = self.tree.config(data=str(data), relay=relay, dlc=[1708680], bundle=str(bundle))
        with mock.patch("k2c.unity.data_unity_version", return_value="6000.3.8f1"):
            result, text = self.run_stage(config, "site")
        self.assertFalse(result["skipped"])
        self.assertIn(f"relay {relay}", text)
        described = json.loads((self.tree.out / "k2c-build.json").read_text(encoding="utf-8"))
        self.assertEqual(described["config"], {"K2C_RELAY_DEFAULT": relay})
        self.assertEqual((described["game_version"], described["unity"]), ("2.5.0", "6000.3.8f1"))
        self.assertTrue(described["wasm"].startswith("code/") and described["wasm"].endswith(".wasm"))
        self.assertEqual(set(described["memory"]), {"initial", "maximum"})
        self.assertFalse(list((self.tree.out / "code").glob("*.br")), "the browser file stores gzip only")
        self.assertTrue((self.tree.out / "index.html").is_file())
        site = json.loads((self.tree.work / "site.json").read_text(encoding="utf-8"))
        self.assertEqual((site["relay"], site["owned_dlc"]), (relay, [1708680]))
        marker = json.loads(phoneweb.marker_path(config, "site").read_text(encoding="utf-8"))
        for field in ("seconds", "peak_tree_kb", "bytes_written", "free_before", "min_free", "free_after"):
            self.assertIn(field, marker)

        result, text = self.run_stage(config, "bundle")
        self.assertFalse(result["skipped"])
        manifest = webbundle.verify(bundle)
        self.assertEqual(manifest["server"], relay)
        import zipfile
        names = zipfile.ZipFile(bundle).namelist()
        self.assertTrue({described["wasm"], described["wasm"] + ".gz"} & set(names), names)
        self.assertNotIn("index.html", names)                  # the Play page brings its own page
        self.assertTrue(self.run_stage(config, "bundle")[0]["skipped"])
        # Another relay is another site, so another file.
        config = self.tree.config(data=str(data), relay="wss://other.example.org/v1/ws", bundle=str(bundle))
        build = phoneweb.Build(config)
        self.assertFalse(phoneweb.is_done(build, "site"))

    def test_the_patch_command_names_the_copys_dlc_and_no_relay(self):
        from unittest import mock
        mod = self.tree.parts / "web" / "mod"
        write(mod / "K2C.Mod.dll")
        write(mod / "plan.json", "{}")
        write(mod / "plan.d" / "b.json", "{}")
        write(mod / "plan.d" / "a.json", "{}")
        tool = write(self.tree.parts / "phonepatch" / "k2c-phonepatch")
        write(self.tree.webgl / phoneweb.ENGINE_ASSEMBLIES / "UnityEngine.CoreModule.dll")
        raw = self.tree.raw(dlc=[2736340, 1708680], relay="wss://relay.example.org", release_url="https://x.example/r.json")
        raw["tools"]["phonepatch"] = str(tool.parent)
        config = phoneweb.Config.from_dict(raw)
        with mock.patch("k2c.phonebuild.game_version", return_value="2.5.0"):
            command = [str(word) for word in phoneweb.patch_command(config, self.tree.root / "Data", self.tree.work / "p")]
        self.assertEqual(command[command.index("--owned-dlc") + 1], "1708680+2736340")
        self.assertEqual(command[command.index("--engine") + 1], str(self.tree.webgl / phoneweb.ENGINE_ASSEMBLIES))
        self.assertEqual(command[command.index("--game-version") + 1], "2.5.0")
        self.assertEqual(command[command.index("--release-url") + 1], "https://x.example/r.json")
        plans = [command[i + 1] for i, word in enumerate(command) if word == "--plan"]
        self.assertEqual([Path(p).name for p in plans], ["plan.json", "a.json", "b.json"])
        self.assertNotIn("wss://relay.example.org", " ".join(command))     # the relay goes into k2c-build.json
        config = phoneweb.Config.from_dict(dict(raw, dlc=[]))
        with mock.patch("k2c.phonebuild.game_version", return_value=None):
            command = [str(word) for word in phoneweb.patch_command(config, self.tree.root / "Data", self.tree.work / "p")]
        self.assertEqual(command[command.index("--owned-dlc") + 1], "+")          # the base game
        self.assertNotIn("--game-version", command)
        (mod / "K2C.Mod.dll").unlink()
        with self.assertRaises(ToolError):
            phoneweb.patch_command(config, self.tree.root / "Data", self.tree.work / "p")

    def test_the_dlc_list_is_part_of_the_patch_stages_key(self):
        one = phoneweb.stage_key(phoneweb.Build(self.tree.config(dlc=[1708680])), "patch")
        two = phoneweb.stage_key(phoneweb.Build(self.tree.config(dlc=[])), "patch")
        self.assertNotEqual(one, two)

    def copy(self, game: str | None, parts: str | None) -> str:
        """A made-up game copy of version ``game`` and the parts' record for ``parts``; the depot path."""
        import plistlib
        contents = self.tree.root / "depot" / "KingdomTwoCrowns.app" / "Contents"
        (contents / "Resources" / "Data" / "Managed").mkdir(parents=True, exist_ok=True)
        write(contents / "Resources" / "Data" / "globalgamemanagers")
        with open(contents / "Info.plist", "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": game} if game else {}, handle)
        if parts is not None:
            write(self.tree.parts / versions.SHELL_RECORD, json.dumps(versions.shell_record(parts)))
        return str(self.tree.root / "depot")

    def test_a_copy_of_another_version_stops_the_build_before_any_work(self):
        depot = self.copy("2.5.0", "2.5.3")
        self.linked_wasm()
        for stage_id in ("patch", "optimize", "site"):
            with self.subTest(stage=stage_id), redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
                phoneweb.run_stage(self.tree.config(depot=depot, optimize="none"), stage_id)
            self.assertEqual(str(caught.exception), versions.copy_mismatch("2.5.0", "2.5.3"))
            self.assertFalse(phoneweb.marker_path(self.tree.config(), stage_id).exists())
        self.assertIn("these parts are for 2.5.3. Download version 2.5.3", versions.copy_mismatch("2.5.0", "2.5.3"))
        depot = self.copy(None, "2.5.3")
        with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
            phoneweb.run_stage(self.tree.config(depot=depot, optimize="none"), "optimize")
        self.assertIn("The version of this game copy is unknown", str(caught.exception))

    def test_use_anyway_builds_with_a_warning_and_the_same_version_without(self):
        depot = self.copy("2.5.0", "2.5.3")
        self.linked_wasm()
        result, text = self.run_stage(self.tree.config(depot=depot, optimize="none", use_anyway=True), "optimize")
        self.assertFalse(result["skipped"])
        self.assertIn(versions.copy_warning("2.5.0", "2.5.3"), text)
        build = phoneweb.Build(self.tree.config(depot=depot, use_anyway=True), say=lambda *_: None)
        self.assertEqual(build.copy_check(), "bypassed")
        depot = self.copy("2.5.3", "2.5.3")
        self.assertEqual(phoneweb.Build(self.tree.config(depot=depot)).copy_check(), "ok")
        # Without a copy (a developer's run on linked assemblies) there is nothing to compare.
        self.assertIsNone(phoneweb.Build(self.tree.config()).copy_check())

    def test_parts_without_the_record_name_no_version(self):
        depot = self.copy("2.5.3", None)
        with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
            phoneweb.run_stage(self.tree.config(depot=depot, optimize="none", use_anyway=True), "optimize")
        self.assertIn(f"the parts carry no {versions.SHELL_RECORD}", str(caught.exception))

    def test_registration_says_what_is_missing_without_the_web_port(self):
        try:
            import k2c.webbuild  # noqa: F401
        except ImportError:
            with redirect_stdout(io.StringIO()), self.assertRaises(ToolError) as caught:
                phoneweb.run_stage(self.tree.config(), "registration")
            self.assertIn("webbuild", str(caught.exception))
        else:
            self.skipTest("the web port's modules are in this checkout")


class AppSettings(WithTree):
    """The patcher app's one settings file (``PhoneBuildConfig.java``) read by this build."""

    def app(self, **changes) -> dict:
        root = self.tree.root
        value = {"version": 1, "target": "web", "abi": "x86_64", "depot": str(root / "depot"),
                 "unity": str(self.tree.unity), "parts": str(self.tree.parts), "work": str(root / "run" / "work"),
                 "out": str(root / "run" / "out"), "logs": str(root / "run" / "logs"), "dlc": [], "relay": None,
                 "release_url": None, "jobs": 3, "memory_mb": 1536, "ram_mb": 4096, "low_memory": True,
                 "generics": "default", "keep_intermediates": False, "key": str(root / "key.p12"),
                 "tools": {"dotnet": str(root / "tools" / "dotnet"), "dotnet_host": [str(root / "libs" / "libk2cdotnet.so")],
                           "phonepatch": str(root / "tools" / "dotnet" / "phonepatch"), "clang": str(root / "tools" / "tc"),
                           "sysroot": str(root / "tools" / "ndk" / "sysroot"), "python": str(root / "tools" / "python"),
                           "java": str(root / "tools" / "java"), "java_vm": ["dalvikvm"], "root": str(root / "tools"),
                           "libs": str(root / "libs")}}
        value.update(changes)
        return value

    def test_the_apps_use_anyway_reaches_this_build(self):
        root = self.tree.root
        path = write(root / "phonebuild.json", json.dumps(self.app(use_anyway=True)))
        self.assertTrue(phoneweb.Config.load(path).use_anyway)
        path = write(root / "phonebuild.json", json.dumps(self.app()))
        self.assertFalse(phoneweb.Config.load(path).use_anyway)

    def test_the_apps_file_is_told_apart_from_this_builds_own(self):
        self.assertTrue(phoneweb.is_app_settings(self.app()))
        self.assertFalse(phoneweb.is_app_settings(self.tree.raw()))
        self.assertFalse(phoneweb.is_app_settings([]))

    def test_the_configuration_is_worked_out_from_the_apps_settings(self):
        root = self.tree.root
        path = write(root / "phonebuild.json", json.dumps(self.app(dlc=[1708680], relay="wss://relay.example.org")))
        config = phoneweb.Config.load(path)
        work = root / "run" / "work" / "web"
        self.assertEqual(config.work, work)
        self.assertEqual(config.out, work / "site")
        self.assertEqual(config.bundle_path, root / "run" / "out" / "game.k2cweb")
        self.assertEqual(config.webgl, self.tree.unity / "PlaybackEngines" / "WebGLSupport")
        self.assertEqual(config.vorbis_library, self.tree.unity / phoneweb.ANDROID_LIBUNITY / "x86_64" / "libunity.so")
        self.assertEqual(config.dlc, (1708680,))
        self.assertEqual(config.relay, "wss://relay.example.org")
        self.assertFalse(config.keep_intermediates)
        self.assertEqual(config.tools["dotnet"], root / "run" / "work" / "il2cpp-tools" / "build" / "deploy")
        self.assertEqual(config.tools["python"], (str(root / "libs" / "libk2cpython.so"),))
        self.assertEqual(config.tools["python_home"], root / "tools" / "python")
        self.assertEqual(config.tools["clang_args"], ("-no-canonical-prefixes",))
        self.assertEqual(config.tools["node"], root / "webtools" / "bin" / "node")
        self.assertEqual(config.tools["binaryen"], root / "webtools")
        self.assertEqual(config.tools["fileheap"], work / "fileheap" / "libfileheap.so")
        self.assertEqual(config.tools["icall_writer"][0], str(root / "libs" / "libk2cdotnet.so"))
        self.assertTrue(config.tools["icall_writer"][1].endswith("InternalCallRegistrationWriter.exe"))
        self.assertEqual(config.app["abi"], "x86_64")
        # the allocator in a file is for every device; low memory only also compiles the invoker table unoptimised
        config = phoneweb.Config.from_dict(phoneweb.from_app(self.app(low_memory=False)))
        self.assertIn("fileheap", config.tools)
        self.assertFalse(config.low_memory)

    def test_the_browser_options_of_the_apps_settings(self):
        config = phoneweb.Config.from_dict(phoneweb.from_app(self.app(
            web={"optimize": "none", "astc": False, "tools": str(self.tree.root / "elsewhere")})))
        self.assertEqual(config.optimize, "none")
        self.assertFalse(config.astc)
        self.assertEqual(config.tools["binaryen"], self.tree.root / "elsewhere")

    def test_emscripten_gets_pythons_home_and_clang_the_extra_words(self):
        config = phoneweb.Config.from_dict(phoneweb.from_app(self.app()))
        self.assertEqual(phoneweb.emcc_env(config)["PYTHONHOME"], str(self.tree.root / "tools" / "python"))
        self.assertNotIn("PYTHONHOME", phoneweb.emcc_env(self.tree.config()))
        unit = phoneweb.Unit(Path("a.cpp"), Path("a.o"), "c++", "generated", ("-O3",))
        command = phoneweb.compile_command(config, unit)
        self.assertEqual(command[1], "-no-canonical-prefixes")
        self.assertEqual(command[2:4], ["-target", "wasm32-unknown-emscripten"])

    def test_the_internal_call_writers_folder(self):
        writer = self.tree.unity / "Tools" / "BuildPipeline" / "InternalCallRegistrationWriter"
        write(writer / "InternalCallRegistrationWriter.exe", "exe")
        write(writer / "Unity.Cecil.dll", "cecil")
        deploy = self.tree.root / "deploy"
        write(deploy / "il2cpp.runtimeconfig.json", '{"runtimeOptions": {}}')
        write(deploy / "libhostfxr.so", "fxr")
        write(deploy / "System.Runtime.dll", "runtime")
        links = []

        def symlink(target, link, *more, **named):
            links.append((Path(link).name, Path(target).name))
            Path(link).write_text(f"-> {target}", encoding="utf-8")

        target = self.tree.root / "icw"
        with mock.patch.object(os, "symlink", side_effect=symlink):
            phoneweb.icall_layout(self.tree.unity, deploy, target)
        self.assertEqual((target / "InternalCallRegistrationWriter.exe").read_text(encoding="utf-8"), "exe")
        self.assertEqual(sorted(links), [("System.Runtime.dll", "System.Runtime.dll"), ("libhostfxr.so", "libhostfxr.so")])
        self.assertEqual((target / "InternalCallRegistrationWriter.runtimeconfig.json").read_text(encoding="utf-8"),
                         '{"runtimeOptions": {}}')
        # made once: a second call with the same files changes nothing
        with mock.patch.object(os, "symlink", side_effect=AssertionError("made again")):
            phoneweb.icall_layout(self.tree.unity, deploy, target)

    def test_the_allocator_is_compiled_once(self):
        config = phoneweb.Config.from_dict(phoneweb.from_app(self.app()))
        shim = write(self.tree.root / "tools" / "native" / "fileheap.c", "/* shim */")
        write(config.emscripten / "system" / "lib" / "dlmalloc.c", "/* dlmalloc */")
        commands = []

        def run(command, log, what, env=None, cwd=None):
            commands.append(command)
            Path(command[command.index("-o") + 1]).write_bytes(b"\x7fELF")

        target = Path(config.tools["fileheap"])
        with mock.patch.object(phoneweb, "run_tool", side_effect=run), redirect_stdout(io.StringIO()):
            phoneweb.build_fileheap(config, shim, target, "x86_64")
            phoneweb.build_fileheap(config, shim, target, "x86_64")
        self.assertEqual(len(commands), 1)
        self.assertIn("--target=x86_64-linux-android24", commands[0])
        self.assertIn("-shared", commands[0])
        with self.assertRaises(ToolError):
            phoneweb.build_fileheap(config, shim, target, "armeabi-v7a")


class Release(WithTree):
    """keep_intermediates false: what no stage still to come reads is deleted, and the stages stay done."""

    def test_the_linkers_output_goes_once_the_framework_is_written(self):
        config = self.tree.config(optimize="none", keep_intermediates=False)
        build = phoneweb.Build(config)
        link = self.tree.work / "link"
        write(link / "build.js", f"a\n{phoneweb.JSPRE_PLACEHOLDER}\nb\n")
        (link / "build.wasm").write_bytes(b"\0asm\1\0\0\0")
        phoneweb._write_json(phoneweb.marker_path(config, "link"),
                             {"key": phoneweb.stage_key(build, "link"), "outputs": [str(link / "build.js")]})
        with redirect_stdout(io.StringIO()):
            phoneweb.run_stage(config, "optimize")
            self.assertTrue(link.is_dir())               # the framework still reads it
            phoneweb.run_stage(config, "framework")
        self.assertFalse(link.exists())
        self.assertTrue((self.tree.out / "Build" / "k2c.wasm").is_file())
        marker = json.loads(phoneweb.marker_path(config, "optimize").read_text(encoding="utf-8"))
        self.assertEqual(marker["released"], {str(link): ["framework"]})
        for stage_id in ("link", "optimize", "framework"):
            self.assertTrue(phoneweb.is_done(build, stage_id), stage_id)
        # when the framework must be written again, what it reads must be made again too
        phoneweb.marker_path(config, "framework").unlink()
        self.assertFalse(phoneweb.is_done(build, "optimize"))
        self.assertFalse(phoneweb.is_done(build, "link"))

    def test_kept_when_asked(self):
        config = self.tree.config(optimize="none")
        link = self.tree.work / "link"
        write(link / "build.js", f"a\n{phoneweb.JSPRE_PLACEHOLDER}\nb\n")
        (link / "build.wasm").write_bytes(b"\0asm\1\0\0\0")
        with redirect_stdout(io.StringIO()):
            phoneweb.run_stage(config, "optimize")
            phoneweb.run_stage(config, "framework")
        self.assertTrue((link / "optimized.wasm").is_file())

    def test_the_browser_file_is_never_released(self):
        config = self.tree.config(keep_intermediates=False)
        released = [path for _, _, paths in phoneweb.releases(config) for path in paths]
        self.assertNotIn(config.bundle_path, released)
        self.assertFalse(any(phoneweb._within(config.bundle_path, path) for path in released))


if __name__ == "__main__":
    unittest.main()
