# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build-machine paths (k2c/buildpaths.py): the prefix maps the builds use, the scanner that reads
release files with every archive in them opened, and where release and patch bundle call it.
Synthetic data only: made-up folders, archives made here."""
import gzip
import io
import lzma
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import buildpaths, devicepy, patchbundle, patcherbundle, phonetools, release, rtc

HOME = r"C:\Users\someone"
REPO = r"D:\src\k2c-checkout"
FOLDERS = [HOME, REPO]


def k2cb(files: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    writer = patcherbundle.ArchiveWriter(stream)
    for path, data in files.items():
        writer.file(path, data)
    writer.close()
    return stream.getvalue()


def zipped(files: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return stream.getvalue()


def tar_gz(files: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


class PatternTest(unittest.TestCase):
    def found(self, data: bytes, folders=FOLDERS) -> dict:
        return buildpaths.scan_bytes(data, buildpaths.needles(folders))

    def test_every_spelling_of_the_home_folder(self):
        for text in (rb"C:\Users\someone\src\a.c", b"C:/Users/someone/src/a.c", rb"C:\\Users\\someone\\a.c",
                     b"/c/Users/someone/a", b"c:/users/SOMEONE/x", b"C:\\Users\\someone"):
            self.assertEqual(self.found(b"xx " + text + b" yy"), {HOME: 1}, text)

    def test_utf16(self):
        for text in (r"C:\Users\someone\obj\a.pdb", "c:/users/someone/"):
            self.assertEqual(self.found(b"\x00\x01" + text.encode("utf-16-le") + b"\x00\x00"), {HOME: 1}, text)

    def test_the_repository_root_also_where_the_home_folder_is_not(self):
        hits = self.found(b"D:/src/k2c-checkout/tools/src/rtc/x.cpp and D:\\src\\k2c-checkout\\work")
        self.assertEqual(hits, {REPO: 2})

    def test_other_folders_and_longer_names_are_not_hits(self):
        for text in (b"C:/Users/someone2/a", b"C:/Users/someone-else", b"C:/Users/runneradmin/.cargo",
                     rb"C:\Users\you\AppData\Local\k2c-patcher", b"someone", b"Users", b"D:/src/k2c-checkout2"):
            self.assertEqual(self.found(text), {}, text)

    def test_a_drive_root_alone_is_no_needle(self):
        self.assertIsNone(buildpaths.path_pattern("C:\\"))
        self.assertIsNone(buildpaths.path_pattern("/"))
        self.assertEqual([needle.folder for needle in buildpaths.needles(["C:\\", HOME])], [HOME])

    def test_posix_folders(self):
        self.assertEqual(self.found(b"/home/someone/k2c/a.c", ["/home/someone"]), {"/home/someone": 1})
        self.assertEqual(self.found(b"/home/someoneelse/a.c", ["/home/someone"]), {})


class ScanTest(unittest.TestCase):
    wanted = buildpaths.needles(FOLDERS)

    def test_every_archive_is_opened_down_to_the_file(self):
        library = b"\x7fELF...assert failed C:/Users/someone/k2c/tools/src/rtc/sctp.c:12"
        assembly = b"MZ...RSDS" + r"C:\Users\someone\k2c\obj\x.pdb".encode() + b"\0"
        tools = lzma.compress(k2cb({"parts/lib/arm64-v8a/libk2c_rtc.so": library, "python/a.py": b"pass\n",
                                    "inner.jar": zipped({"x.class": b"clean", "y.txt": assembly})}))
        apk = zipped({"assets/tools-arm64-v8a.k2cb.xz": tools, "classes.dex": b"dex\n035", "lib/a.tgz": tar_gz({
            "k/b.so": library})})
        scan = buildpaths.scan_data("app.apk", apk, self.wanted)
        self.assertEqual(sorted(finding.entry for finding in scan.findings), [
            "app.apk!/assets/tools-arm64-v8a.k2cb.xz!xz!/inner.jar!/y.txt",
            "app.apk!/assets/tools-arm64-v8a.k2cb.xz!xz!/parts/lib/arm64-v8a/libk2c_rtc.so",
            "app.apk!/lib/a.tgz!gz!/k/b.so"])
        self.assertEqual(scan.errors, [])
        self.assertGreater(scan.members, 8)
        rtc_finding = next(finding for finding in scan.findings if finding.entry.endswith("libk2c_rtc.so"))
        self.assertEqual(rtc_finding.hits, {HOME: 1})
        self.assertIn("Users/someone", rtc_finding.sample)
        self.assertIn("libk2c_rtc.so: 1 x " + HOME, rtc_finding.line())

    def test_a_clean_archive_has_no_findings(self):
        data = zipped({"a.so": b"rtc-src/libdatachannel/src/impl/sctptransport.cpp", "b.dll": "~/x".encode("utf-16-le")})
        scan = buildpaths.scan_data("clean.zip", data, self.wanted)
        self.assertEqual((scan.findings, scan.errors, scan.members), ([], [], 4))   # the zip, its names, two files

    def test_member_names_count_too(self):
        scan = buildpaths.scan_data("n.zip", zipped({"C:/Users/someone/notes.txt": b"clean"}), self.wanted)
        self.assertEqual([finding.entry for finding in scan.findings], ["n.zip!names"])

    def test_a_broken_archive_is_reported_and_read_as_plain_bytes(self):
        data = zipped({"a": b"x" * 100})[:-30] + b" C:/Users/someone/a"
        scan = buildpaths.scan_data("broken.zip", data, self.wanted)
        self.assertTrue(scan.errors and "broken.zip" in scan.errors[0])
        self.assertEqual([finding.entry for finding in scan.findings], ["broken.zip"])
        self.assertTrue(any("not readable" in line for line in buildpaths.problems(scan)))

    def test_files_folders_and_the_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "sub").mkdir()
            (folder / "sub" / "bad.gz").write_bytes(gzip.compress(b"x C:/Users/someone/y"))
            (folder / "good.bin").write_bytes(b"nothing")
            self.assertEqual([f.entry for f in buildpaths.scan_folder(folder, self.wanted).findings], ["sub/bad.gz!gz"])
            self.assertEqual(len(buildpaths.scan_file(folder / "sub" / "bad.gz", self.wanted).findings), 1)
            with mock.patch.object(buildpaths, "private_roots", return_value=FOLDERS), \
                    mock.patch("sys.stdout", io.StringIO()) as printed:
                self.assertEqual(buildpaths.main([str(folder / "good.bin")]), 0)
                self.assertEqual(buildpaths.main([str(folder)]), 1)
            self.assertIn("1 with build paths", printed.getvalue())

    def test_the_report_is_limited(self):
        scan = buildpaths.Scan([buildpaths.Finding(f"f{index}", {HOME: 1}, "") for index in range(25)])
        lines = buildpaths.problems(scan, limit=20)
        self.assertEqual((len(lines), lines[-1]), (21, "... and 5 more"))


class RootsTest(unittest.TestCase):
    def test_home_and_the_repository(self):
        roots = buildpaths.private_roots(home=HOME)
        self.assertIn(HOME, roots)
        self.assertTrue(any(Path(root) == buildpaths.ROOT for root in roots))

    def test_prefix_maps_go_from_the_widest_folder_to_the_narrowest(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, ndk = Path(tmp), Path(tmp) / "sdk" / "ndk"
            pairs = buildpaths.prefix_maps({ndk: "ndk"}, home=home)
            folders = [folder for folder, _ in pairs]
            self.assertEqual(folders, sorted(folders, key=len))
            named = dict(pairs)
            self.assertEqual(named[str(ndk)], "ndk")
            self.assertEqual(named[str(ndk).replace("\\", "/")], "ndk")
            self.assertEqual(named[str(home)], "~")
            self.assertEqual(named[str(buildpaths.ROOT)], "k2c")
            flags = buildpaths.prefix_map_flags({ndk: "ndk"}, home=home)
            self.assertEqual(flags[-1], f"-ffile-prefix-map={folders[-1]}={pairs[-1][1]}")
            self.assertTrue(all(flag.startswith("-ffile-prefix-map=") for flag in flags))


class BuildsTest(unittest.TestCase):
    """Each build of what ships maps or drops its paths."""

    def test_the_rtc_library_maps_its_sources_the_ndk_and_its_build_folder(self):
        maps = dict(item.split("=", 1) for item in rtc.path_maps(Path("C:/sdk/ndk/27")))
        self.assertEqual(maps[str(rtc.SOURCES)], "rtc-src")
        self.assertEqual(maps["C:/sdk/ndk/27"], "ndk")
        self.assertEqual(maps[rtc.BUILD.as_posix()], "rtc-build")
        cmake = (rtc.SHIM / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn('add_compile_options("-ffile-prefix-map=${map}")', cmake)
        self.assertLess(cmake.index("K2C_PATH_MAPS"), cmake.index("add_subdirectory"))

    def test_il2cpp_maps_the_editor_the_sdk_and_the_ndk(self):
        from k2c import il2cpp
        editor = mock.Mock(data=Path("C:/unity/Editor/Data"), expected_ndk="27.2")
        sdk = mock.Mock(root=Path("C:/android-sdk"))
        sdk.ndk.return_value = Path("C:/android-sdk/ndk/27.2")
        arguments = il2cpp.path_map_arguments(editor, sdk)
        self.assertTrue(all(argument.startswith("--compiler-flags=-ffile-prefix-map=") for argument in arguments))
        maps = dict(argument.split("=", 1)[1].removeprefix("-ffile-prefix-map=").rsplit("=", 1) for argument in arguments)
        self.assertEqual(maps[str(Path("C:/unity/Editor/Data"))], "unity")
        self.assertEqual(maps[str(Path("C:/android-sdk"))], "android-sdk")
        self.assertEqual(maps[str(Path("C:/android-sdk/ndk/27.2"))], "ndk")
        self.assertEqual(maps[str(buildpaths.ROOT)], "k2c")
        sdk.ndk.assert_called_once_with("27.2")

    def test_the_browser_build_maps_the_editor_the_webgl_module_and_emscripten(self):
        from k2c import webbuild
        build = mock.Mock(editor=mock.Mock(data=Path("C:/unity/Editor/Data")),
                          module=mock.Mock(root=Path("C:/unity/WebGLSupport"), emsdk=Path("C:/unity/WebGLSupport/emsdk")))
        flags = webbuild.WebBuild.path_flags(build)
        maps = dict(flag.removeprefix("-ffile-prefix-map=").rsplit("=", 1) for flag in flags)
        self.assertEqual(maps[str(Path("C:/unity/Editor/Data"))], "unity")
        self.assertEqual(maps[str(Path("C:/unity/WebGLSupport"))], "webgl")
        self.assertEqual(maps[str(Path("C:/unity/WebGLSupport/emsdk"))], "emsdk")

    def test_the_device_pythons_modules_map_their_sources(self):
        flags = devicepy.build_path_maps(Path("C:/w/python-home"), Path("C:/sdk/ndk"))
        self.assertIn("-ffile-prefix-map=C:/w/python-home/src=python-src", flags)
        command = devicepy.compile_command(Path("/ndk/clang"), "arm64-v8a", Path("/p"), [Path("a.c")], Path("o.so"),
                                           path_maps=flags)
        self.assertEqual(command[command.index("-DNDEBUG") + 1:][:len(flags)], list(flags))
        self.assertFalse(any("prefix-map" in word for word in
                             devicepy.compile_command(Path("/ndk/clang"), "x86_64", Path("/p"), [], Path("o"))))

    def test_the_patch_tool_is_published_without_debug_information(self):
        self.assertEqual(buildpaths.DOTNET_NO_DEBUG, ("-p:DebugType=none", "-p:DebugSymbols=false"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(phonetools, "_run") as run:
            out = Path(tmp) / "out"

            def publish(command, what):
                out.mkdir()
                (out / "k2c-phonepatch.dll").write_bytes(b"MZ")
            run.side_effect = publish
            phonetools.publish_phonepatch("arm64", out)
        command = [str(word) for word in run.call_args[0][0]]
        self.assertIn("-p:DebugType=none", command)
        self.assertIn("-p:DebugSymbols=false", command)

    def test_the_steps_that_use_the_maps_are_rebuilt_when_they_change(self):
        for kind in ("rtc", "phonepatch", "python"):
            self.assertIn("k2c/buildpaths.py", release.SOURCES[kind], kind)


class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.settings = release.Settings(out=base / "out", work=base / "work", test_signing=True)
        self.steps = release.plan()
        roots = mock.patch.object(buildpaths, "private_roots", return_value=FOLDERS)
        roots.start()
        self.addCleanup(roots.stop)

    def write(self, library: bytes) -> None:
        for step in self.steps:
            if step.kind in ("apk", "zip"):
                path = release.outputs(self.settings, step)[0]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(zipped({"parts/lib/x86_64/libk2c_rtc.so": library}))

    def test_clean_files_pass(self):
        self.write(b"rtc-src/usrsctp/user_socket.c")
        checked = release.check_build_paths(self.settings, self.steps, say=lambda _: None)
        self.assertEqual(sorted(checked), sorted([release.apk_name("arm64-v8a"), release.zip_name()]))

    def test_a_file_that_names_the_home_folder_fails_the_release(self):
        self.write(b"C:/Users/someone/k2c/tools/src/rtc/usrsctp/user_socket.c")
        with self.assertRaises(release.ReleaseError) as caught:
            release.check_build_paths(self.settings, self.steps, say=lambda _: None)
        self.assertIn("libk2c_rtc.so", str(caught.exception))

    def test_the_work_folder_counts_too(self):
        self.write(str(self.settings.work / "src-phonepatch" / "obj" / "x.pdb").encode("utf-16-le"))
        with self.assertRaises(release.ReleaseError):
            release.check_build_paths(self.settings, self.steps, say=lambda _: None)


class PatchBundleTest(unittest.TestCase):
    def test_files_that_name_the_build_machine_are_refused(self):
        clean = {"parts/lib/arm64-v8a/libk2c_rtc.so": b"rtc-src/x.c", "k2c/a.py": rb"# C:\Users\you\AppData"}
        self.assertEqual(patchbundle.build_path_problems(clean, FOLDERS), [])
        named = dict(clean, **{"parts/phonepatch/k2c-phonepatch.dll": r"D:\src\k2c-checkout\obj\a.pdb".encode()})
        problems = patchbundle.build_path_problems(named, FOLDERS)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("parts/phonepatch/k2c-phonepatch.dll: 1 x " + REPO))

    def test_make_refuses_them_before_signing(self):
        files = {"parts/mod/plan.json": b"{}", "parts/lib/x86_64/libk2c_rtc.so": b"C:/Users/someone/k2c/a.c"}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(buildpaths, "private_roots", return_value=FOLDERS), \
                mock.patch.object(patchbundle, "sign", side_effect=AssertionError("not signed")):
            with self.assertRaises(patchbundle.PatchError) as caught:
                patchbundle.make(Path(tmp) / "out", Path(tmp) / "key.pem", "https://example.org/k2c/",
                                 patch_version="0.1.1", game_versions=["2.5.0"], min_patcher="0.1.0", protocol=1,
                                 files=files, patcher_version="0.1.0")
            self.assertIn("this PC's folders", str(caught.exception))
            self.assertFalse((Path(tmp) / "out").exists())


if __name__ == "__main__":
    unittest.main()
