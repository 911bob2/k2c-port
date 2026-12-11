# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tool bundle of the phone patcher app (k2c/patcherbundle.py): archive, library lookup, recipes,
the stand-in build module. No device, no downloads, no game files."""
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from k2c import layout
from k2c import patcherapp, patcherbundle

ROOT = Path(__file__).resolve().parents[2]
PATCHER = layout.ANDROID_PATCHER
MAIN = PATCHER / "app" / "src" / "main"
JAVA = MAIN / "java" / "org" / "k2c" / "patcher"


def fake_elf(needed: list[str]) -> bytes:
    """A 64-bit little-endian ELF image that has nothing but a dynamic section naming ``needed``."""
    strings = b"\0" + b"".join(name.encode() + b"\0" for name in needed)
    offsets, at = [], 1
    for name in needed:
        offsets.append(at)
        at += len(name) + 1
    dynamic = b"".join(struct.pack("<qQ", 1, offset) for offset in offsets) + struct.pack("<qQ", 0, 0)
    strings_at = 64
    dynamic_at = strings_at + len(strings)
    sections_at = dynamic_at + len(dynamic)
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", header, 0x28, sections_at)
    struct.pack_into("<HH", header, 0x3A, 64, 3)

    def section(kind: int, offset: int, size: int, link: int = 0) -> bytes:
        return struct.pack("<IIQQQQIIQQ", 0, kind, 0, 0, offset, size, link, 0, 1, 0)

    table = section(0, 0, 0) + section(3, strings_at, len(strings)) + section(6, dynamic_at, len(dynamic), 1)
    return bytes(header) + strings + dynamic + table


def fake_class(name: str, parent: str | None = "java/lang/Object", interfaces=(), mentions=(), texts=(),
               wide: bool = False) -> bytes:
    """A class file with a constant pool, a name, a superclass and interfaces and nothing else.
    ``mentions`` become class entries, ``texts`` plain strings (descriptors); ``wide`` puts a long
    constant first, which takes two slots of the pool."""
    pool: list[bytes] = []
    slots = 0

    def add(entry: bytes, takes: int = 1) -> int:
        nonlocal slots
        pool.append(entry)
        slots += takes
        return slots - takes + 1

    def text(value: str) -> int:
        raw = value.encode("utf-8")
        return add(b"\x01" + struct.pack(">H", len(raw)) + raw)

    def named(value: str) -> int:
        return add(b"\x07" + struct.pack(">H", text(value)))

    if wide:
        add(b"\x05" + struct.pack(">q", 1 << 40), takes=2)
    this = named(name)
    above = named(parent) if parent else 0
    beside = [named(other) for other in interfaces]
    for other in mentions:
        named(other)
    for value in texts:
        text(value)
    head = bytes((0xCA, 0xFE, 0xBA, 0xBE)) + struct.pack(">HHH", 0, 52, slots + 1)
    tail = struct.pack(">HHHH", 0x0021, this, above, len(beside)) + b"".join(struct.pack(">H", n) for n in beside)
    return head + b"".join(pool) + tail + struct.pack(">HHH", 0, 0, 0)


def fake_api_jar(path: Path, classes: dict[str, bytes]) -> Path:
    import zipfile
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in classes.items():
            archive.writestr(name + ".class", data)
        archive.writestr("resources.arsc", b"not a class")
    return path


class ApiSignatureJar(unittest.TestCase):
    """The small jar that stands in for the SDK's ``android.jar`` on the phone, on made-up classes."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-stub-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.api = {
            "java/lang/Object": fake_class("java/lang/Object", parent=None),
            "android/app/Activity": fake_class("android/app/Activity", parent="android/view/ContextThemeWrapper",
                                               interfaces=("android/view/Window$Callback",)),
            "android/view/ContextThemeWrapper": fake_class("android/view/ContextThemeWrapper"),
            "android/view/Window": fake_class("android/view/Window"),
            "android/view/Window$Callback": fake_class("android/view/Window$Callback"),
            "android/os/Bundle": fake_class("android/os/Bundle"),
            "android/os/Handler": fake_class("android/os/Handler"),
            "android/widget/Toast": fake_class("android/widget/Toast"),
            "android/telephony/Sms": fake_class("android/telephony/Sms", mentions=("android/widget/Toast",)),
        }
        self.jar = fake_api_jar(self.folder / "android.jar", self.api)

    def test_what_a_class_file_names(self):
        data = fake_class("org/k2c/Main", parent="android/app/Activity", interfaces=("java/lang/Runnable",),
                          mentions=("android/os/Handler", "[Landroid/os/Bundle;", "[[I"),
                          texts=("(Landroid/widget/Toast;I)Ljava/util/List;", "plain words; nothing here"), wide=True)
        names, parent, interfaces = patcherbundle.class_references(data)
        self.assertEqual((parent, interfaces), ("android/app/Activity", ["java/lang/Runnable"]))
        self.assertEqual(names, {"org/k2c/Main", "android/app/Activity", "java/lang/Runnable", "android/os/Handler",
                                 "android/os/Bundle", "android/widget/Toast", "java/util/List"})
        with self.assertRaises(patcherbundle.BundleError):
            patcherbundle.class_references(b"PK\x03\x04 a zip, not a class")

    def test_the_choice_follows_parents_interfaces_and_enclosing_classes(self):
        import zipfile
        root = fake_class("org/k2c/Main", parent="android/app/Activity", texts=("(Landroid/os/Bundle;)V",))
        with zipfile.ZipFile(self.jar) as archive:
            wanted = patcherbundle.stub_closure(archive, [root])
            self.assertEqual(wanted, {"java/lang/Object", "android/app/Activity", "android/view/ContextThemeWrapper",
                                      "android/view/Window$Callback", "android/view/Window", "android/os/Bundle"})
            more = patcherbundle.stub_closure(archive, [root], extra=("android/os/Handler", "not/in/the/Jar"))
            self.assertEqual(more - wanted, {"android/os/Handler"})

    def test_the_jar_holds_the_chosen_classes_as_they_are_and_nothing_else(self):
        import zipfile
        report = patcherbundle.write_stub_jar(self.jar, {"android/os/Bundle", "java/lang/Object"}, self.folder / "s.jar")
        with zipfile.ZipFile(self.folder / "s.jar") as archive:
            self.assertEqual(archive.namelist(), ["android/os/Bundle.class", "java/lang/Object.class"])
            self.assertEqual(archive.read("android/os/Bundle.class"), self.api["android/os/Bundle"])
            self.assertEqual({info.date_time for info in archive.infolist()}, {(1980, 1, 1, 0, 0, 0)})
        self.assertEqual((report["classes"], report["full_bytes"]), (2, self.jar.stat().st_size))
        again = self.folder / "again.jar"
        patcherbundle.write_stub_jar(self.jar, {"java/lang/Object", "android/os/Bundle"}, again)
        self.assertEqual(again.read_bytes(), (self.folder / "s.jar").read_bytes())

    def test_a_jar_that_comes_out_large_is_refused(self):
        with self.assertRaisesRegex(patcherbundle.BundleError, "too wide"), \
                unittest.mock.patch.object(patcherbundle, "STUB_JAR_LIMIT", 100):
            patcherbundle.write_stub_jar(self.jar, set(self.api), self.folder / "s.jar")

    def test_it_is_widened_by_what_the_java_tools_miss(self):
        root = fake_class("org/k2c/Main", parent="android/app/Activity")
        asked = []

        def check(jar):
            import zipfile
            with zipfile.ZipFile(jar) as archive:
                asked.append(len(archive.namelist()))
                return [] if "android/widget/Toast.class" in archive.namelist() else ["android/widget/Toast"]

        report = patcherbundle.android_stub_jar(self.jar, [root], self.folder / "s.jar", check, say=lambda text: None)
        self.assertEqual((report["rounds"], asked), (2, [5, 6]))
        with self.assertRaisesRegex(patcherbundle.BundleError, "still miss classes"):
            patcherbundle.android_stub_jar(self.jar, [root], self.folder / "s.jar", lambda jar: ["not/in/the/Jar"],
                                           say=lambda text: None)

    def test_missing_classes_are_read_from_the_tools_messages(self):
        known = {"android/os/Bundle", "android/view/Window$Callback", "java/util/List"}
        text = ("1. ERROR in Main.java\nThe type android.os.Bundle cannot be resolved. It is indirectly referenced\n"
                "Missing class android.view.Window.Callback (referenced from: void org.k2c.Main.run())\n"
                "class file for java.util.List not found\nThe type org.k2c.Other cannot be resolved\n")
        self.assertEqual(patcherbundle._missing_classes(text, known), known)

    def test_the_sdks_own_file_is_never_put_into_the_bundle(self):
        source = (ROOT / "k2c" / "patcherbundle.py").read_text(encoding="utf-8")
        self.assertIn("STUB_JAR_LIMIT", source[source.index("def collect("):source.index("def notices(")])
        self.assertLess(patcherbundle.STUB_JAR_LIMIT, 27_000_000 // 4)
        self.assertIn("android-api", patcherbundle.LICENCES)


class Archive(unittest.TestCase):
    def test_what_is_written_reads_back(self):
        raw = io.BytesIO()
        writer = patcherbundle.ArchiveWriter(raw)
        writer.file("tc/lib/libz.so.1", b"zlib", False)
        writer.file("python/lib/x.py", b"print(1)\n")
        writer.link("dotnet/phonepatch/a.dll", "../runtime/a.dll")
        writer.close()
        raw.seek(0)
        entries = list(patcherbundle.read_archive(raw))
        paths = [(kind, path) for kind, _, path, _ in entries]
        self.assertIn((patcherbundle.KIND_DIR, "tc"), paths)
        self.assertIn((patcherbundle.KIND_DIR, "tc/lib"), paths)
        self.assertLess(paths.index((patcherbundle.KIND_DIR, "tc/lib")), paths.index((patcherbundle.KIND_FILE, "tc/lib/libz.so.1")))
        files = {path: payload for kind, _, path, payload in entries if kind == patcherbundle.KIND_FILE}
        self.assertEqual(files, {"tc/lib/libz.so.1": b"zlib", "python/lib/x.py": b"print(1)\n"})
        links = {path: payload for kind, _, path, payload in entries if kind == patcherbundle.KIND_LINK}
        self.assertEqual(links, {"dotnet/phonepatch/a.dll": "../runtime/a.dll"})
        self.assertEqual((writer.files, writer.bytes), (2, 13))

    def test_files_are_read_only_and_only_programs_can_be_run(self):
        raw = io.BytesIO()
        writer = patcherbundle.ArchiveWriter(raw)
        writer.file("a/lib.so", b"x")
        writer.file("a/tool", b"y", executable=True)
        writer.close()
        raw.seek(0)
        modes = {path: mode for kind, mode, path, _ in patcherbundle.read_archive(raw) if kind == patcherbundle.KIND_FILE}
        self.assertEqual(modes, {"a/lib.so": 0o444, "a/tool": 0o555})

    def test_paths_that_leave_the_folder_or_repeat_are_refused(self):
        for bad in ("/etc/passwd", "../x", "a/../../x", ""):
            writer = patcherbundle.ArchiveWriter(io.BytesIO())
            with self.assertRaises(patcherbundle.BundleError, msg=bad):
                writer.file(bad, b"")
        writer = patcherbundle.ArchiveWriter(io.BytesIO())
        writer.file("a/b", b"")
        with self.assertRaises(patcherbundle.BundleError):
            writer.file("a/b", b"")

    def test_the_id_follows_the_contents(self):
        def bundle_id(data: bytes) -> str:
            writer = patcherbundle.ArchiveWriter(io.BytesIO())
            writer.file("a", data)
            return writer.digest.hexdigest()

        self.assertEqual(bundle_id(b"one"), bundle_id(b"one"))
        self.assertNotEqual(bundle_id(b"one"), bundle_id(b"two"))

    def test_the_apps_reader_knows_this_format(self):
        java = (JAVA / "Tools.java").read_text(encoding="utf-8")
        self.assertIn('"K2CB1\\n"', java)
        self.assertEqual(patcherbundle.MAGIC, b"K2CB1\n")
        for kind in ("kind == 1", "kind == 2", "kind == 3", "kind == 0"):
            self.assertIn(kind, java)
        self.assertIn("mode & 0555", java, "unpacked files must stay read-only (Android 17 refuses writable libraries)")


class Libraries(unittest.TestCase):
    def test_needed_names_of_an_elf_file(self):
        self.assertEqual(patcherbundle.elf_needed(fake_elf(["libLLVM.so", "libz.so.1"])), ["libLLVM.so", "libz.so.1"])
        self.assertEqual(patcherbundle.elf_needed(b"#!/bin/sh\n"), [])

    def test_the_closure_takes_what_is_needed_and_leaves_the_systems_own(self):
        store = {"libLLVM.so": fake_elf(["libz.so.1", "libc.so", "libc++_shared.so"]), "libz.so.1": fake_elf(["libc.so"]),
                 "libc++_shared.so": fake_elf(["libc.so", "libdl.so"]), "libunused.so": fake_elf([])}
        found = patcherbundle.library_closure([fake_elf(["libLLVM.so", "libm.so"])], store.get)
        self.assertEqual(sorted(found), ["libLLVM.so", "libc++_shared.so", "libz.so.1"])

    def test_a_library_nobody_ships_stops_the_build(self):
        with self.assertRaises(patcherbundle.BundleError):
            patcherbundle.library_closure([fake_elf(["libmissing.so.7"])], {}.get)

    def test_the_browser_programs_libraries_ship_in_the_bundle_and_nothing_is_fetched(self):
        files = {"bin/node": fake_elf(["libicuuc.so.79", "libz.so.1"]), "bin/wasm-opt": fake_elf(["libbinaryen.so"]),
                 "lib/libicuuc.so.79.1": fake_elf([]), "lib/libz.so.1": fake_elf([]), "lib/libbinaryen.so": fake_elf([])}
        links = {"lib/libicuuc.so.79": "lib/libicuuc.so.79.1"}
        owner = {"lib/libicuuc.so.79.1": "libicu", "lib/libz.so.1": "zlib", "lib/libbinaryen.so": "binaryen"}

        class Prefix:
            def __init__(self, *args):
                self.owner = owner
                self.packages = [{"name": name, "version": "1", "bytes": 1, "license": ""}
                                 for name in ("nodejs-lts", "binaryen", "libicu", "zlib", "unrelated")]

            def resolve(self, path):
                return links.get(path, path) if links.get(path, path) in files else None

            def read(self, path):
                real = self.resolve(path)
                return files.get(real) if real else None

            def library(self, name):
                return self.read(f"lib/{name}")

        have = {"libz.so.1": files["lib/libz.so.1"]}                       # the toolchain's own copy
        with unittest.mock.patch.object(patcherbundle, "TermuxPrefix", Prefix):
            programs, libraries, fetch, read = patcherbundle.web_tools("x86_64", Path("unused"), have)
        self.assertEqual(sorted(programs), ["libk2cnode.so", "libk2cwasmopt.so"])
        self.assertEqual(sorted(libraries), ["libbinaryen.so", "libicuuc.so.79"])
        self.assertEqual((fetch["packages"], fetch["download_bytes"]), ([], 0))
        self.assertEqual(sorted(item["name"] for item in read), ["binaryen", "libicu", "nodejs-lts"])
        # A toolchain library of the same name but other bytes would shadow the programs' own.
        with unittest.mock.patch.object(patcherbundle, "TermuxPrefix", Prefix), \
                self.assertRaises(patcherbundle.BundleError):
            patcherbundle.web_tools("x86_64", Path("unused"), {"libz.so.1": b"another build"})


class Recipes(unittest.TestCase):
    def setUp(self):
        self.recipes = patcherbundle.recipes("x86_64")

    def test_every_program_a_recipe_starts_exists_in_the_app(self):
        programs = set(patcherbundle.EXECUTABLES) | set(patcherbundle.BUILT_EXECUTABLES)
        self.assertTrue(set(patcherbundle.LINKS.values()) <= programs)
        for name, recipe in self.recipes["tools"].items():
            first = recipe["argv"][0]
            if first.startswith("${libs}/"):
                self.assertIn(first[len("${libs}/"):], programs, name)
            elif first.startswith("${tools}/"):
                self.assertIn(first[len("${tools}/"):], patcherbundle.LINKS, name)
            else:
                self.assertEqual(first, "dalvikvm", name)      # Android's own, found on PATH by the launcher

    def test_programs_are_named_lib_so_or_android_will_not_unpack_them(self):
        for name in list(patcherbundle.EXECUTABLES) + list(patcherbundle.BUILT_EXECUTABLES):
            self.assertRegex(name, r"^libk2c[a-z0-9]+\.so$")
        built = set(patcherapp.NATIVE_TOOLS.values())
        self.assertEqual(built, set(patcherbundle.BUILT_EXECUTABLES))
        self.assertFalse(built & set(patcherbundle.EXECUTABLES))

    def test_only_known_placeholders(self):
        text = json.dumps(self.recipes)
        import re
        self.assertEqual(set(re.findall(r"\$\{(\w+)\}", text)), {"tools", "libs", "work"})
        java = (JAVA / "Tools.java").read_text(encoding="utf-8")
        for name in ("tools", "libs", "work"):
            self.assertIn('"${' + name + '}"', java)

    def test_the_compiler_is_started_by_its_name_and_told_not_to_look_through_the_link(self):
        argv = self.recipes["tools"]["clang++"]["argv"]
        self.assertEqual(argv[0], "${tools}/tc/bin/clang++")
        self.assertIn("-no-canonical-prefixes", argv)
        self.assertEqual(patcherbundle.LINKS["tc/bin/ld.lld"], "libk2clld.so")

    def test_tools_that_bring_their_libraries_get_a_path_to_them(self):
        tools = self.recipes["tools"]
        for name in ("clang++", "ld.lld", "glslangValidator", "dotnet"):
            self.assertIn("${tools}/tc/lib", tools[name]["env"]["LD_LIBRARY_PATH"], name)
        self.assertTrue(tools["python"]["env"]["LD_LIBRARY_PATH"].startswith("${tools}/python/lib"))
        for name in ("ecj", "d8", "apksigner", "keygen"):
            self.assertNotIn("LD_LIBRARY_PATH", tools[name]["env"], "Android's own runtime must not see our libraries")
            self.assertIn("ANDROID_DATA", tools[name]["env"])

    def test_the_key_maker_is_started_without_a_password_argument(self):
        argv = self.recipes["tools"]["keygen"]["argv"]
        self.assertIn("org.k2c.phone.KeyGenEnv", argv)
        self.assertNotIn("org.k2c.phone.KeyGen", argv)

    def test_the_parts_a_pc_makes_are_looked_for_in_one_folder(self):
        parts = patcherbundle.default_parts("x86_64", Path("/p"))
        self.assertEqual((parts["mod"], parts["own_dex"], parts["shell_apk"], parts["notices"], parts["java"]),
                         (Path("/p/mod/K2C.Mod.dll"), Path("/p/java/own.dex"), Path("/p/shell/shell.apk"),
                          Path("/p/apk"), Path("/p/java-tools")))
        self.assertEqual(set(parts["rtc"]), set(patcherbundle.ABIS))        # the game can be built for either ABI
        self.assertEqual(patcherbundle.default_parts("arm64-v8a")["mod"].parent.parent, patcherbundle.PARTS_DIR)
        self.assertTrue((patcherbundle.PATCHER_NATIVE / "calibrate_sample.cpp").is_file())

    def test_the_browser_targets_programs_and_links(self):
        for name in patcherbundle.WEB_EXECUTABLES:
            self.assertRegex(name, r"^libk2c[a-z0-9]+\.so$")
            self.assertNotIn(name, patcherbundle.EXECUTABLES)
        self.assertEqual(patcherbundle.LINKS["tc/bin/wasm-ld"], "libk2clld.so")
        from k2c import phoneweb
        self.assertEqual(set(phoneweb.APP_PROGRAMS), set(patcherbundle.WEB_EXECUTABLES))
        self.assertEqual(set(phoneweb.APP_PROGRAMS.values()), set(patcherbundle.WEB_EXECUTABLES.values()))
        self.assertTrue((patcherbundle.PATCHER_NATIVE / "fileheap.c").is_file())
        self.assertNotIn("fileheap.c", patcherapp.NATIVE_TOOLS)      # compiled on the device, not into the APK
        self.assertTrue(all(package in patcherbundle.WEB_LICENCES for package in patcherbundle.WEB_PACKAGES))

    def test_the_browser_parts_go_with_the_patch(self):
        folder = Path(tempfile.mkdtemp(prefix="k2c-webparts-"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "mod" / "plan.d").mkdir(parents=True)
        (folder / "lib").mkdir()
        (folder / "mod" / "K2C.Mod.dll").write_bytes(b"MZ")
        (folder / "mod" / "plan.d" / "web.json").write_text("{}")
        (folder / "lib" / "k2c_ws.jslib").write_text("//")
        files, missing = patcherbundle.patch_files({"web": folder})
        paths = {path for _, path, _ in files}
        self.assertTrue({"parts/web/mod/K2C.Mod.dll", "parts/web/mod/plan.d/web.json", "parts/web/lib/k2c_ws.jslib"}
                        <= paths)
        self.assertNotIn("web", missing)
        self.assertIn("web", patcherbundle.patch_files({})[1])
        self.assertEqual(patcherbundle.default_parts("x86_64", Path("/p"))["web"], Path("/p/web"))

    def test_notices_name_every_component(self):
        text = patcherbundle.notices({key: {} for key in patcherbundle.LICENCES})
        for title, _, licence, _ in patcherbundle.LICENCES.values():
            self.assertIn(title, text)
            self.assertIn(licence, text)
        self.assertIn("Unity's files and the game's files are not part of the app", text)


class StandInBuildModule(unittest.TestCase):
    """The stand-in k2c.phonebuild of the bundle speaks the command line the app's stage type uses."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-fakepb-"))
        (self.folder / "k2c").mkdir()
        (self.folder / "k2c" / "__init__.py").write_text("", encoding="utf-8")
        (self.folder / "k2c" / "phonebuild.py").write_text(patcherbundle.FAKE_PHONEBUILD, encoding="utf-8")
        self.config = self.folder / "config.json"
        self.settings = {"depot": "d", "unity": "u", "tools": {}, "parts": "p", "work": str(self.folder / "work"),
                         "out": str(self.folder / "out"), "abi": "x86_64", "dlc": [1708680], "relay": None, "jobs": 2,
                         "memory_mb": 1500, "low_memory": True, "generics": "full", "key": "k.p12"}
        (self.folder / "work").mkdir()
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")

    def run_module(self, *arguments, env=None):
        import os
        environment = dict(os.environ, PYTHONPATH=str(self.folder), **(env or {}))
        return subprocess.run([sys.executable, "-m", "k2c.phonebuild", *arguments], cwd=self.folder, env=environment,
                              capture_output=True, text=True, timeout=120)

    def test_plan_lists_stages_with_what_the_app_shows(self):
        proc = self.run_module("plan", "--config", str(self.config))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        stages = json.loads(proc.stdout)["stages"]
        self.assertEqual([stage["id"] for stage in stages], ["patch", "convert", "compile", "package"])
        for stage in stages:
            self.assertTrue({"id", "title", "weight", "resumable"} <= set(stage))

    def test_a_stage_reports_progress_in_the_protocol_and_leaves_its_result(self):
        proc = self.run_module("stage", "compile", "--config", str(self.config), env={"K2C_FAKE_SPEED": "0"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        progress = [patcherapp.parse_progress(line) for line in proc.stdout.splitlines()]
        self.assertTrue(all(progress))
        self.assertEqual(progress[-1][:2], (40, 40))
        result = json.loads((self.folder / "work" / "fake-compile.json").read_text(encoding="utf-8"))
        self.assertEqual((result["jobs"], result["dlc"]), (2, [1708680]))

    def test_a_resumed_stage_goes_on_where_it_stopped(self):
        proc = self.run_module("stage", "compile", "--config", str(self.config),
                               env={"K2C_FAKE_SPEED": "0", "K2C_RESUME_DONE": "30"})
        first = patcherapp.parse_progress(proc.stdout.splitlines()[0])
        self.assertEqual(first[:2], (31, 40))

    def test_an_unknown_stage_and_a_thin_config_fail(self):
        self.assertEqual(self.run_module("stage", "nonsense", "--config", str(self.config)).returncode, 2)
        del self.settings["parts"]
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")
        proc = self.run_module("stage", "patch", "--config", str(self.config))
        self.assertEqual(proc.returncode, 3)
        self.assertIn("parts", proc.stderr)


class EngineSide(unittest.TestCase):
    """What the app's sources must hold for the build module's contract (read as text; no device)."""

    def source(self, name: str) -> str:
        return (JAVA / name).read_text(encoding="utf-8")

    def test_the_config_names_everything_the_build_module_requires(self):
        config = self.source("PhoneBuildConfig.java")
        for key in ("depot", "unity", "parts", "tools", "work", "out", "abi", "dlc", "relay", "jobs", "memory_mb",
                    "low_memory", "generics", "key"):
            self.assertIn(f'.put("{key}"', config, key)
        for tool in ("dotnet", "clang", "python", "java", "phonepatch", "glslang", "sysroot", "rt", "java_vm", "dotnet_host"):
            self.assertIn(f'.put("{tool}"', config, tool)

    def test_the_real_build_module_accepts_such_a_config(self):
        try:
            from k2c import phonebuild
        except ImportError:
            self.skipTest("k2c/phonebuild.py is not there yet")
        raw = {"depot": "/d", "unity": "/u", "parts": "/t/parts", "work": "/w", "out": "/o", "key": "/k/signing.p12",
               "tools": {"dotnet": "/t/dotnet", "dotnet_host": ["/l/libk2cdotnet.so"], "phonepatch": "/t/dotnet/phonepatch",
                         "clang": "/t/tc", "sysroot": "/t/ndk/sysroot", "rt": "/t/ndk/rt", "python": "/t/python",
                         "glslang": "/t/bin/glslangValidator", "java": "/t/java", "java_vm": ["dalvikvm"],
                         "root": "/t", "libs": "/l", "manifest": "/t/tools.json"},
               "abi": "arm64-v8a", "dlc": [1708680, 2736340], "relay": None, "jobs": 1, "memory_mb": 1263,
               "low_memory": True, "generics": "full", "version": 1, "target": "android", "ram_mb": 3823,
               "convert_heap_mb": 1024, "device_class": "low", "logs": "/r/logs", "key_alias": "k2c",
               "key_password_env": "K2C_KS_PASS"}
        config = phonebuild.Config.from_dict(raw)
        self.assertEqual((config.abi, config.jobs, config.generics, config.dlc), ("arm64-v8a", 1, "full", (1708680, 2736340)))

    def test_the_password_goes_by_the_environment_only(self):
        config = self.source("PhoneBuildConfig.java")
        self.assertNotIn("passwordForTool", config)
        pipeline = self.source("Pipeline.java")
        self.assertIn("toolEnvironment.put(PhoneBuildConfig.PASSWORD_VARIABLE, SigningKey.passwordForTool(context))", pipeline)
        self.assertNotIn("argv.add(SigningKey", pipeline)

    def test_test_switches_are_for_the_debuggable_build(self):
        config = self.source("PhoneBuildConfig.java")
        self.assertIn("pushed.exists() && Tools.debuggable(context)", config)
        # No switch sets the DLC list: it comes from the Steam sign-in only.
        self.assertNotIn("testDlc", config)
        self.assertIn("if (!Tools.debuggable(this) || spec == null", self.source("PatchService.java"))
        self.assertIn("Tools.debuggable(context)", self.source("StageDef.java"))

    def test_the_stage_kind_and_the_test_stage_list(self):
        stages = patcherapp.load_pipeline(MAIN / "assets" / "pipeline-phonebuild-test.json")
        kinds = [stage["command"][0] for stage in stages]
        self.assertEqual(kinds[:2], ["@builtin:source", "@builtin:tools"])
        self.assertTrue(all(kind.startswith(("@phonebuild:", "@phoneweb:")) for kind in kinds[2:]))
        self.assertEqual([stage["id"] for stage in patcherapp.stages_for(stages, "web")][2:],
                         ["web-patch", "web-compile", "web-bundle"])
        self.assertEqual([stage["id"] for stage in patcherapp.stages_for(stages, "android")][2:],
                         ["patch", "convert", "compile", "package"])
        bad = Path(tempfile.mkdtemp(prefix="k2c-pipeline-")) / "p.json"
        bad.write_text(json.dumps({"stages": [dict(stages[2], needs=[], command=["@python:patch"])]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            patcherapp.load_pipeline(bad)

    def test_only_the_test_builds_service_can_be_started_from_outside(self):
        release = (MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertRegex(release, r'PatchService"\s+android:exported="false"')
        self.assertRegex(release, r'InstallReceiver"\s+android:exported="false"')
        # The debug variant's manifest is merged over the main one and changes this one attribute.
        debug = (PATCHER / "app" / "src" / "debug" / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertRegex(debug, r'PatchService"\s+android:exported="true"\s+tools:replace="android:exported"')
        self.assertEqual(debug.count("<service"), 1)
        self.assertNotIn("<receiver", debug)
        self.assertFalse((PATCHER / "app" / "src" / "release").exists())

    def test_a_patch_is_the_same_files_in_the_tool_archive_and_alone(self):
        files, _ = patcherbundle.patch_files({})
        paths = [path for _, path, _ in files]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertIn("python/app/k2c/phonebuild.py", paths)
        self.assertIn("parts/mod/plan.json", paths)
        self.assertTrue(all(path.startswith(("python/app/k2c/", "parts/")) for path in paths))
        self.assertFalse(any(path.endswith(".pyc") for path in paths))

    def test_a_bundle_folder_is_read_for_the_build(self):
        folder = Path(tempfile.mkdtemp(prefix="k2c-bundle-"))
        self.assertIsNone(patcherapp.bundle_files(None, "x86_64"))
        self.assertIsNone(patcherapp.bundle_files(folder, "x86_64"))
        (folder / "x86_64" / "lib").mkdir(parents=True)
        (folder / "x86_64" / "lib" / "libk2cclang.so").write_bytes(b"x")
        (folder / "x86_64" / "tools-x86_64.k2cb.xz").write_bytes(b"y")
        (folder / "x86_64" / "bundle.json").write_text(json.dumps({"id": "abc", "archive": "tools-x86_64.k2cb.xz"}))
        found = patcherapp.bundle_files(folder, "x86_64")
        self.assertEqual((found["id"], found["archive"].name, [p.name for p in found["programs"]]),
                         ("abc", "tools-x86_64.k2cb.xz", ["libk2cclang.so"]))


if __name__ == "__main__":
    unittest.main()
