# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's own logic, without game files, tools or a network: reading a zip by byte range,
pinned packages, the tool layout, the game-copy check, the server address, the five steps."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from k2c import pcpatcher, pctools
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]
#: The only host names under the project's domain the tree may name.
PUBLIC_HOSTS = ("k2c.911bob.dev", "play.k2c.911bob.dev")


class BytesSource:
    """A server that answers byte ranges, from memory; counts what it was asked for."""

    def __init__(self, data: bytes):
        self.data, self.size = data, len(data)
        self.requests, self.downloaded = 0, 0

    def read(self, offset, length):
        return b"".join(self.open(offset, length))

    def open(self, offset, length):
        self.requests += 1
        block = self.data[offset:offset + length]
        self.downloaded += len(block)
        yield block

    def close(self):
        pass


def make_zip(members: dict[str, bytes], stored=()) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(zipfile.ZipInfo(name), content,
                             zipfile.ZIP_STORED if name in stored else zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


MEMBERS = {
    "top/": b"",
    "top/bin/tool.exe": os.urandom(4000),
    "top/bin/other.exe": os.urandom(600_000),          # unwanted, and larger than a gap that is read through
    "top/include/a.h": b"#define A 1\n" * 50,
    "top/include/sub/b.h": b"#define B 2\n" * 50,
    "top/lib/big.a": os.urandom(700_000),
    "top/NOTICE": b"notice",
}
PACKAGE = pctools.RangedPackage(
    "sample", "a sample", "http://example.invalid/sample.zip", 0, "", "none",
    (pctools.Rule(r"bin/tool\.exe"), pctools.Rule(r"include/.+"), pctools.Rule(r"lib/(big)\.a", r"\1.a"),
     pctools.Rule(r"NOTICE")), None)


class RemoteZipTests(unittest.TestCase):
    def setUp(self):
        self.data = make_zip(MEMBERS, stored=("top/include/a.h",))
        self.folder = Path(tempfile.mkdtemp())

    def test_the_table_of_contents_is_read_from_the_end(self):
        source = BytesSource(self.data)
        archive = pctools.RemoteZip(source)
        self.assertEqual(set(archive.members), set(MEMBERS))
        self.assertLess(source.downloaded, 70_000)                  # the tail and the table, not the members
        member = archive.members["top/lib/big.a"]
        self.assertEqual(member.size, 700_000)
        self.assertGreaterEqual(member.span, member.packed + 30)

    def test_only_the_wanted_members_are_fetched_and_written(self):
        source = BytesSource(self.data)
        report = pctools.fetch_ranged(PACKAGE, self.folder, source)
        self.assertEqual(report["files"], 5)
        self.assertEqual((self.folder / "bin" / "tool.exe").read_bytes(), MEMBERS["top/bin/tool.exe"])
        self.assertEqual((self.folder / "include" / "sub" / "b.h").read_bytes(), MEMBERS["top/include/sub/b.h"])
        self.assertEqual((self.folder / "big.a").read_bytes(), MEMBERS["top/lib/big.a"])   # renamed by its rule
        self.assertFalse((self.folder / "bin" / "other.exe").exists())
        self.assertLess(source.downloaded, len(self.data) - 500_000)   # the unwanted 600 kB were not downloaded

    def test_a_second_run_downloads_no_member(self):
        pctools.fetch_ranged(PACKAGE, self.folder, BytesSource(self.data))
        source = BytesSource(self.data)
        report = pctools.fetch_ranged(PACKAGE, self.folder, source)
        self.assertEqual(report["fetched"], 0)
        self.assertLess(source.downloaded, 70_000)
        self.assertTrue(pctools.is_complete(PACKAGE, self.folder))

    @unittest.skipIf(os.name == "nt", "links and program bits are made on Unix hosts only")
    def test_links_and_program_bits_of_a_unix_archive_are_made_again(self):
        # Google's Linux NDK: clang++ -> clang -> clang-18, an executable; a link out of the package is refused.
        def member(name, mode):
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, mode << 16
            return info
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(member("top/bin/clang-18", 0o100755), b"\x7fELF program")
            archive.writestr(member("top/bin/clang", 0o120777), b"clang-18")
            archive.writestr(member("top/bin/clang++", 0o120777), b"clang")
            archive.writestr(member("top/lib/notes.txt", 0o100644), b"text")
        package = pctools.RangedPackage("ndk", "a sample", "http://example.invalid/ndk.zip", 0, "", "none",
                                        (pctools.Rule(r"bin/.+"), pctools.Rule(r"lib/.+")), None)
        pctools.fetch_ranged(package, self.folder, BytesSource(buffer.getvalue()))
        self.assertEqual(os.readlink(self.folder / "bin" / "clang++"), "clang")
        self.assertEqual((self.folder / "bin" / "clang++").read_bytes(), b"\x7fELF program")
        self.assertTrue(os.access(self.folder / "bin" / "clang-18", os.X_OK))
        self.assertFalse(os.access(self.folder / "lib" / "notes.txt", os.X_OK))
        self.assertEqual(pctools.fetch_ranged(package, self.folder, BytesSource(buffer.getvalue()))["fetched"], 0)
        self.assertTrue(pctools.is_complete(package, self.folder))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(member("top/bin/escape", 0o120777), b"../../../etc/passwd")
        with self.assertRaises(pctools.ProvisionError):
            pctools.fetch_ranged(package, Path(tempfile.mkdtemp()), BytesSource(buffer.getvalue()))

    def test_a_damaged_file_is_fetched_again(self):
        pctools.fetch_ranged(PACKAGE, self.folder, BytesSource(self.data))
        (self.folder / "NOTICE").write_bytes(b"other bytes")
        report = pctools.fetch_ranged(PACKAGE, self.folder, BytesSource(self.data))
        self.assertEqual(report["fetched"], 1)
        self.assertEqual((self.folder / "NOTICE").read_bytes(), b"notice")

    def test_neighbours_share_a_request_and_far_ones_do_not(self):
        archive = pctools.RemoteZip(BytesSource(self.data))
        chosen = pctools.select(archive, PACKAGE)
        groups = archive.groups(list(chosen.values()))
        self.assertLess(len(groups), len(chosen))
        self.assertEqual(sum(len(group) for group in groups), len(chosen))

    def test_a_changed_archive_is_refused(self):
        pinned = pctools.RangedPackage(PACKAGE.name, PACKAGE.title, PACKAGE.url, len(self.data), "", "none",
                                       PACKAGE.rules, "0" * 64)
        with self.assertRaises(pctools.ProvisionError) as caught:
            pctools.fetch_ranged(pinned, self.folder, BytesSource(self.data))
        self.assertIn("newer patcher", str(caught.exception))
        self.assertFalse((self.folder / "bin").exists())
        other_size = pctools.RangedPackage(PACKAGE.name, PACKAGE.title, PACKAGE.url, len(self.data) + 1, "", "none",
                                           PACKAGE.rules, "0" * 64)
        with self.assertRaises(pctools.ProvisionError):
            pctools.fetch_ranged(other_size, self.folder, BytesSource(self.data))

    def test_the_pin_accepts_the_archive_it_was_made_from(self):
        archive = pctools.RemoteZip(BytesSource(self.data))
        chosen = pctools.select(archive, PACKAGE)
        digest = pctools.listing_digest([(target, m.size, m.crc) for target, m in chosen.items()])
        pinned = pctools.RangedPackage(PACKAGE.name, PACKAGE.title, PACKAGE.url, len(self.data), "", "none",
                                       PACKAGE.rules, digest)
        self.assertEqual(pctools.fetch_ranged(pinned, self.folder, BytesSource(self.data))["listing"], digest)

    def test_corrupt_bytes_are_refused(self):
        archive = pctools.RemoteZip(BytesSource(self.data))
        member = archive.members["top/lib/big.a"]
        data = bytearray(archive.read_group([member]))
        data[len(data) // 2] ^= 0xFF
        with self.assertRaises(pctools.ProvisionError):
            pctools.RemoteZip.unpack(member, member.offset, bytes(data))

    def test_not_a_zip(self):
        with self.assertRaises(pctools.ProvisionError):
            pctools.RemoteZip(BytesSource(b"this is not an archive" * 100))


class WholePackageTests(unittest.TestCase):
    def test_a_zip_is_checked_then_unpacked_without_its_top_folder(self):
        data = make_zip({"jre-17/bin/java.exe": b"java", "jre-17/lib/modules": b"m" * 100})
        package = pctools.WholePackage("jre", "a runtime", "http://example.invalid/jre.zip", len(data),
                                       hashlib.sha256(data).hexdigest(), "none", True)
        root = Path(tempfile.mkdtemp())
        pctools.fetch_whole(package, root / "jre", root / "downloads", opener=lambda request, timeout: io.BytesIO(data))
        self.assertEqual((root / "jre" / "bin" / "java.exe").read_bytes(), b"java")
        self.assertTrue(pctools.is_complete(package, root / "jre"))
        self.assertFalse(list((root / "downloads").glob("*")))

    def test_a_tar_gz_keeps_its_program_bits_and_links(self):
        # The Linux and macOS Java runtimes come as .tar.gz.
        import tarfile
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, content, mode in (("jdk-17-jre/bin/java", b"java", 0o755), ("jdk-17-jre/lib/modules", b"m", 0o644)):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(content), mode
                archive.addfile(info, io.BytesIO(content))
            link = tarfile.TarInfo("jdk-17-jre/legal/LICENSE")
            link.type, link.linkname = tarfile.SYMTYPE, "../lib/modules"
            archive.addfile(link)
        data = buffer.getvalue()
        package = pctools.WholePackage("jre", "a runtime", "http://example.invalid/jre.tar.gz", len(data),
                                       hashlib.sha256(data).hexdigest(), "none", True)
        root = Path(tempfile.mkdtemp())
        pctools.fetch_whole(package, root / "jre", root / "downloads", opener=lambda request, timeout: io.BytesIO(data))
        self.assertEqual((root / "jre" / "bin" / "java").read_bytes(), b"java")
        if os.name != "nt":
            self.assertTrue(os.access(root / "jre" / "bin" / "java", os.X_OK))
            self.assertEqual((root / "jre" / "legal" / "LICENSE").read_bytes(), b"m")
        self.assertTrue(pctools.is_complete(package, root / "jre"))

    def test_a_file_with_another_hash_is_deleted(self):
        package = pctools.WholePackage("ecj", "a jar", "http://example.invalid/e.jar", 3, "0" * 64, "none", False, "e.jar")
        root = Path(tempfile.mkdtemp())
        with self.assertRaises(pctools.ProvisionError):
            pctools.fetch_whole(package, root / "ecj", root / "downloads", opener=lambda request, timeout: io.BytesIO(b"abc"))
        self.assertFalse((root / "ecj" / "e.jar").exists())
        self.assertFalse(list((root / "downloads").glob("*")))

    def test_the_pinned_packages_are_complete(self):
        self.assertEqual(set(pctools.HOSTS), {"windows-x64", "linux-x64"})
        for host, spec in pctools.HOSTS.items():
            self.assertIn(host, pctools.HOST_SPECS)
            names = [package.name for package in (*spec["ranged"], *spec["whole"])]
            self.assertEqual(len(names), len(set(names)), host)
            self.assertIn("jre", names)
            for package in (*spec["ranged"], *spec["whole"]):
                self.assertTrue(package.url.startswith("https://"), package.name)
                digest = package.listing if isinstance(package, pctools.RangedPackage) else package.sha256
                self.assertRegex(digest, r"^[0-9a-f]{64}$", f"{host} {package.name}")
                self.assertGreater(package.archive_bytes, 0)
        self.assertRegex(pctools.UNITY_HOST_DIGEST, r"^[0-9a-f]{64}$")
        self.assertRegex(pctools.UNITY_LAYOUT_DIGEST, r"^[0-9a-f]{64}$")

    def test_linux_takes_every_program_from_its_maker(self):
        ranged = {package.name: package for package in pctools.HOSTS["linux-x64"]["ranged"]}
        self.assertTrue(ranged["ndk"].url.endswith("android-ndk-r27c-linux.zip"))
        self.assertTrue(ranged["build-tools"].url.endswith("build-tools_r36_linux.zip"))
        for name in ("dotnet/runtime", "dotnet/host"):
            self.assertTrue(ranged[name].url.startswith("https://api.nuget.org/v3-flatcontainer/microsoft.netcore.app."),
                            name)
            self.assertIn(f"/{pctools.DOTNET_VERSION}/", ranged[name].url)
            self.assertEqual(ranged[name].top, "")                       # a NuGet package has no top folder
            self.assertIn("Microsoft", ranged[name].title)
        jre = next(package for package in pctools.HOSTS["linux-x64"]["whole"] if package.name == "jre")
        self.assertTrue(jre.url.startswith("https://github.com/adoptium/") and jre.url.endswith("_linux_hotspot_"
                                                                                                  "17.0.21.1_2.tar.gz"))
        # The programs the build starts, found by the rules (the links among them are made again).
        wanted = ["toolchains/llvm/prebuilt/linux-x86_64/bin/clang++", "toolchains/llvm/prebuilt/linux-x86_64/bin/ld.lld",
                  "toolchains/llvm/prebuilt/linux-x86_64/bin/clang-18", "shader-tools/linux-x86_64/glslc",
                  "toolchains/llvm/prebuilt/linux-x86_64/lib/libxml2.so.2"]
        unwanted = ["toolchains/llvm/prebuilt/linux-x86_64/bin/clang-tidy", "toolchains/llvm/prebuilt/linux-x86_64/lib/"
                    "liblldb.so", "shader-tools/linux-x86_64/spirv-opt"]
        for name in wanted + unwanted:
            found = any(re.fullmatch(rule.pattern, name) for rule in ranged["ndk"].rules)
            self.assertEqual(found, name in wanted, name)
        tools = pctools.Tools(Path("/p"), "linux-x64")
        self.assertEqual(tools.clang, Path("/p/ndk/toolchains/llvm/prebuilt/linux-x86_64"))
        self.assertEqual((tools.java_vm.name, tools.glslang.name, tools.dotnet), ("java", "glslc", Path("/p/dotnet")))

    def test_the_audio_encoder_is_pinned_to_its_publishers_release(self):
        (encoder,) = pctools.WEB_HOSTS["windows-x64"]["ranged"]
        self.assertEqual(pctools.WEB_HOSTS["windows-x64"]["whole"], ())
        self.assertTrue(encoder.url.startswith("https://github.com/GyanD/codexffmpeg/releases/download/8.1/"), encoder.url)
        self.assertRegex(encoder.listing, r"^[0-9a-f]{64}$")
        self.assertRegex(encoder.archive_sha1, r"^sha256:[0-9a-f]{64}$")      # as gyan.dev publishes it
        self.assertIn("GPL", encoder.licence)
        names = ["bin/ffmpeg.exe", "LICENSE", "README.txt", "bin/ffplay.exe", "doc/ffmpeg.html"]
        wanted = [name for name in names if any(__import__("re").fullmatch(rule.pattern, name) for rule in encoder.rules)]
        self.assertEqual(wanted, names[:3])
        with self.assertRaises(pctools.ProvisionError):
            pctools.provision_web(Path(tempfile.mkdtemp()), host="linux-x64")

    def test_a_github_download_is_followed_to_its_file_server(self):
        self.assertEqual(pctools.resolve_location("https://dl.google.com/x.zip"), "https://dl.google.com/x.zip")
        seen = []

        class Reply:
            url = "https://release-assets.githubusercontent.com/signed"

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        def opened(request, timeout):
            seen.append((request.get_method(), request.full_url))
            return Reply()
        with unittest.mock.patch("urllib.request.urlopen", opened):
            self.assertEqual(pctools.resolve_location("https://github.com/o/r/releases/download/1/x.zip"),
                             "https://release-assets.githubusercontent.com/signed")
        self.assertEqual(seen, [("HEAD", "https://github.com/o/r/releases/download/1/x.zip")])

    def test_an_unknown_host_is_told_what_differs(self):
        with self.assertRaises(pctools.ProvisionError) as caught:
            pctools.provision(Path(tempfile.mkdtemp()), host="macos-arm64")
        self.assertIn("android-ndk-r27c-darwin.zip", str(caught.exception))
        with self.assertRaises(pctools.ProvisionError):
            pctools.Tools(Path("p"), "macos-x64").clang


class LayoutTests(unittest.TestCase):
    def tree(self) -> pctools.Tools:
        """A Windows host's tools (the layout tests below read Windows names on any host)."""
        root = Path(tempfile.mkdtemp())
        tools = pctools.Tools(root, "windows-x64")
        files = [tools.clang / "bin" / "clang++.exe", tools.clang / "bin" / "ld.lld.exe",
                 tools.clang / "lib" / "clang" / "18" / "lib" / "linux" / "libclang_rt.builtins-aarch64-android.a",
                 tools.clang / "lib" / "clang" / "18" / "lib" / "linux" / "aarch64" / "libunwind.a",
                 tools.clang / "sysroot" / "usr" / "include" / "stdio.h",
                 tools.dotnet / "UnityLinker.exe", tools.dotnet / "il2cpp.exe", tools.dotnet / "il2cpp.dll",
                 root / "build-tools" / "d8.jar", root / "build-tools" / "apksigner.jar",
                 root / "platform" / "android.jar", root / "ecj" / "ecj.jar", root / "jre" / "bin" / "java.exe",
                 root / "jre" / "bin" / "java", tools.glslang,
                 tools.unity / "PlaybackEngines" / "AndroidPlayer" / "Variations" / "il2cpp" / "Release" / "Libs"
                 / "arm64-v8a" / "libunity.so", root / "keygen.jar"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        return tools

    def test_the_build_finds_its_tools_under_the_phone_names(self):
        tools = self.tree()
        self.assertTrue(tools.missing())
        tools.lay_out(tools.root / "keygen.jar")
        self.assertEqual(tools.missing(), [])
        self.assertEqual((tools.clang / "bin" / "clang++").read_bytes(), b"clang++.exe")
        self.assertEqual((tools.dotnet / "UnityLinker").read_bytes(), b"UnityLinker.exe")
        self.assertTrue((tools.rt / "aarch64" / "libunwind.a").is_file())
        self.assertTrue((tools.java / "keygen.jar").is_file())
        tools.lay_out(tools.root / "keygen.jar")                    # a second time changes nothing

    def test_the_configuration_is_one_the_phone_build_accepts(self):
        from k2c import phonebuild
        tools = self.tree()
        base = tools.root
        raw = pcpatcher.build_config(base / "depot", base, base / "parts", base / "work", base / "out",
                                     base / "keys" / "k.p12", relay="wss://example.org", low_memory=True)
        config = phonebuild.Config.from_dict(raw)
        self.assertEqual(config.dlc, (), "a test build is the base game")
        self.assertEqual((config.jobs, config.memory_mb, config.low_memory), (2, 1800, True))
        self.assertEqual(Path(config.tools["dotnet"]), pctools.Tools(base).dotnet)      # this host's
        self.assertTrue(str(config.tools["java_vm"][0]).endswith(("java.exe", "java")))
        self.assertEqual(Path(config.tools["phonepatch"]), (base / "parts" / "phonepatch").resolve())
        roomy = pcpatcher.build_config(base / "depot", base, base / "parts", base / "work", base / "out",
                                       base / "k.p12", jobs=6)
        self.assertEqual((roomy["jobs"], roomy["memory_mb"], roomy["low_memory"]), (6, 3600, False))

    def test_the_browser_build_finds_unitys_emscripten_under_the_names_it_starts(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        tools = pctools.Tools(root, "windows-x64")
        em = tools.emscripten
        files = [tools.dotnet / "il2cpp.dll", tools.dotnet / "UnityLinker.exe", tools.dotnet / "il2cpp.exe",
                 tools.icall_writer, tools.webgl / "modules.asset",
                 tools.webgl / "Variations" / "nondevelopment_wasm23" / "baselib.a", em / "emscripten" / "emcc.py",
                 em / "llvm" / "clang++.exe", em / "llvm" / "wasm-ld.exe", em / "node" / "node.exe",
                 em / "python" / "python.exe", em / "binaryen" / "bin" / "wasm-opt.exe",
                 tools.webgl / "BuildTools" / "Brotli" / "win_x86_64" / "vcruntime140_1.dll"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        missing = tools.missing_web()
        self.assertEqual(len(missing), 2)
        self.assertTrue(any(item.startswith("Unity's tools") for item in missing))      # UnityLinker, not laid out
        self.assertTrue(any(item.startswith("the audio encoder") for item in missing))
        tools.lay_out_web()
        tools.ffmpeg.parent.mkdir(parents=True)
        tools.ffmpeg.write_bytes(b"ffmpeg")
        self.assertEqual(tools.missing_web(), [])
        self.assertEqual((em / "llvm" / "clang.exe").read_bytes(), b"clang++.exe")
        self.assertEqual((em / "llvm" / "vcruntime140_1.dll").read_bytes(), b"vcruntime140_1.dll")
        tools.lay_out_web()                                             # a second time changes nothing
        from k2c import phoneweb
        config = phoneweb.Config.from_dict({"unity": str(tools.unity), "webgl": str(tools.webgl), "parts": "p",
                                            "work": "w", "out": "o", "tools": tools.web_config()})
        self.assertEqual(config.llvm_bin, em / "llvm")                   # Unity's has no bin/ folder
        self.assertEqual(phoneweb.program(config.llvm_bin / "clang++"), em / "llvm" / "clang++.exe")
        self.assertEqual(phoneweb.program(em / "binaryen" / "bin" / "wasm-opt"), em / "binaryen" / "bin" / "wasm-opt.exe")

    def test_folder_bytes_counts_a_linked_file_once(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "a").write_bytes(b"x" * 1000)
        pctools._hard_link(folder / "a", folder / "b")
        self.assertIn(pctools.folder_bytes(folder), (1000, 2000))   # 2000 only where links are refused

    def test_the_patch_tool_gets_the_name_the_build_starts(self):
        base = Path(tempfile.mkdtemp())
        self.assertEqual(pcpatcher.patch_tool_folder(base / "parts", base / "tools"), base / "parts" / "phonepatch")
        (base / "parts" / "phonepatch").mkdir(parents=True)
        (base / "parts" / "phonepatch" / "k2c-phonepatch.exe").write_bytes(b"MZ program")
        if pctools.host_spec().exe:
            folder = pcpatcher.patch_tool_folder(base / "parts", base / "tools")
            self.assertEqual((folder / "k2c-phonepatch").read_bytes(), b"MZ program")
            self.assertEqual(folder, base / "parts" / "phonepatch")           # made in place when it can be
        else:
            # Linux: the parts' own program, and parts made for Windows are refused before the build.
            (base / "parts" / "phonepatch" / "k2c-phonepatch").write_bytes(b"MZ program")
            with self.assertRaises(ToolError):
                pcpatcher.patch_tool_folder(base / "parts", base / "tools")
            (base / "parts" / "phonepatch" / "k2c-phonepatch").write_bytes(b"\x7fELF program")
            self.assertEqual(pcpatcher.patch_tool_folder(base / "parts", base / "tools"), base / "parts" / "phonepatch")

    @unittest.skipIf(os.name == "nt", "the Linux layout; its links need a Unix host")
    def test_linux_tools_are_found_under_their_own_names(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        tools = pctools.Tools(root, "linux-x64")
        files = [tools.clang / "bin" / "clang-18", tools.clang / "bin" / "lld",
                 tools.clang / "lib" / "clang" / "18" / "lib" / "linux" / "libclang_rt.builtins-x86_64-android.a",
                 tools.clang / "lib" / "clang" / "18" / "lib" / "linux" / "x86_64" / "libunwind.a",
                 tools.clang / "sysroot" / "usr" / "include" / "stdio.h", tools.unity_deploy / "il2cpp.dll",
                 tools.dotnet / "runtime" / "runtimes" / "linux-x64" / "native" / "libcoreclr.so",
                 tools.dotnet / "host" / "runtimes" / "linux-x64" / "native" / "apphost",
                 root / "build-tools" / "d8.jar", root / "build-tools" / "apksigner.jar", root / "platform" / "android.jar",
                 root / "ecj" / "ecj.jar", tools.java_vm, tools.glslang, root / "keygen.jar",
                 tools.unity / "PlaybackEngines" / "AndroidPlayer" / "Variations" / "il2cpp" / "Release" / "Libs"
                 / "x86_64" / "libunity.so"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        os.symlink("clang-18", tools.clang / "bin" / "clang++")
        os.symlink("lld", tools.clang / "bin" / "ld.lld")
        tools.lay_out(root / "keygen.jar")
        self.assertEqual(tools.missing("x86_64"), [])
        self.assertEqual(os.readlink(tools.clang / "bin" / "clang++"), "clang-18")      # Google's link, kept
        raw = pcpatcher.build_config(root / "depot", root, root / "parts", root / "work", root / "out", root / "k.p12")
        self.assertEqual(Path(raw["tools"]["dotnet"]), pctools.Tools(root).dotnet)


class MeasuringTests(unittest.TestCase):
    def test_a_clean_environment_names_nothing_installed(self):
        saved = dict(os.environ)
        os.environ.update(JAVA_HOME="C:/jdk", ANDROID_HOME="C:/sdk", DOTNET_ROOT="C:/dotnet", K2C_UNITY_EDITOR="C:/u")
        try:
            env = pctools.clean_environment()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        for name in ("JAVA_HOME", "ANDROID_HOME", "DOTNET_ROOT", "K2C_UNITY_EDITOR", "PYTHONPATH"):
            self.assertNotIn(name, env)
        self.assertLessEqual(len(env["PATH"].split(os.pathsep)), 2)

    def test_the_audit_names_programs_outside_the_patcher(self):
        audit = pctools.Audit()
        base = Path(tempfile.mkdtemp())
        audit.programs = {str(base / "tools" / "bin" / "clang++"): 3, str(base / "elsewhere" / "java.exe"): 1}
        self.assertEqual(audit.outside([base / "tools"]), [str(base / "elsewhere" / "java.exe")])
        self.assertEqual(audit.outside([base]), [])

    def test_the_audit_records_what_is_started(self):
        import subprocess
        with pctools.Audit() as audit:
            subprocess.run([sys.executable, "-c", "pass"], check=True)
        self.assertEqual(audit.programs, {sys.executable: 1})
        self.assertIsNot(subprocess.Popen.__name__, "Recording")

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_the_windows_sampler_sees_this_process(self):
        sampler = pctools.WinTreeSampler(Path(tempfile.gettempdir()))
        sampler.sample()
        self.assertGreater(sampler.peak_tree_kb, 1000)
        self.assertGreater(sampler.min_free, 0)
        self.assertGreater(pctools.commit_headroom_mb(), 0)


def fake_depot(root: Path, version: str = "2.5.0") -> Path:
    import plistlib
    app = root / "depot_701162" / "KingdomTwoCrowns.app" / "Contents"
    data = app / "Resources" / "Data"
    (data / "Managed").mkdir(parents=True)
    (data / "globalgamemanagers").write_bytes(b"ggm")
    (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"code")
    (data / "level0").write_bytes(b"level" * 100)
    (app / "MacOS").mkdir()
    (app / "MacOS" / "Kingdom").write_bytes(b"the mac program is not read")
    (app / "Frameworks").mkdir()
    (app / "Frameworks" / "UnityPlayer.dylib").write_bytes(b"the player: the audio's setup headers")
    with open(app / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleShortVersionString": version}, handle)
    return root / "depot_701162"


class SourceTests(unittest.TestCase):
    def test_the_parts_are_made_only_from_a_copy_that_matches_the_pinned_list(self):
        from unittest import mock
        from k2c import patcherapp
        with tempfile.TemporaryDirectory() as folder:
            depot = fake_depot(Path(folder) / "copy")
            data_dir = Path(folder) / "data"
            data_dir.mkdir()
            (data_dir / "depot-7.json").write_text(json.dumps(patcherapp.depot_list(depot, "2.5.0", "7")), encoding="utf-8")
            with mock.patch.object(patcherapp, "DATA_DIR", data_dir), mock.patch.object(patcherapp, "GAME_MANIFEST", "7"):
                self.assertEqual(pcpatcher.pinned_list_problems(depot), [])
                # Old bytes left at the end of a file that got smaller, and a missing file.
                level = depot / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data" / "level0"
                level.write_bytes(b"level" * 100 + b"left over")
                (depot / "KingdomTwoCrowns.app" / "Contents" / "Info.plist").unlink()
                self.assertEqual(pcpatcher.pinned_list_problems(depot),
                                 ["KingdomTwoCrowns.app/Contents/Info.plist",
                                  "KingdomTwoCrowns.app/Contents/Resources/Data/level0"])

    def test_the_list_holds_the_files_the_build_reads_and_no_others(self):
        depot = fake_depot(Path(tempfile.mkdtemp()))
        expected = pcpatcher.make_expected(depot)
        self.assertEqual(expected["game_version"], "2.5.0")
        self.assertEqual(sorted(expected["files"]), [
            "KingdomTwoCrowns.app/Contents/Frameworks/UnityPlayer.dylib",
            "KingdomTwoCrowns.app/Contents/Info.plist",
            "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll",
            "KingdomTwoCrowns.app/Contents/Resources/Data/globalgamemanagers",
            "KingdomTwoCrowns.app/Contents/Resources/Data/level0"])
        size, digest = expected["files"]["KingdomTwoCrowns.app/Contents/Resources/Data/globalgamemanagers"]
        self.assertEqual((size, digest), (3, hashlib.sha1(b"ggm").hexdigest()))

    def test_every_state_of_the_check(self):
        depot = fake_depot(Path(tempfile.mkdtemp()))
        expected = pcpatcher.make_expected(depot)
        self.assertEqual(pcpatcher.check_source(depot, expected)["state"], "ok")
        self.assertIn("All files match", pcpatcher.check_source(depot, expected)["text"])
        self.assertEqual(pcpatcher.check_source(depot, None)["state"], "unchecked")
        data = depot / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data"
        (data / "level0").write_bytes(b"other")
        (data / "Managed" / "Assembly-CSharp.dll").unlink()
        result = pcpatcher.check_source(depot, expected)
        self.assertEqual(result["state"], "differs")
        self.assertEqual((len(result["differ"]), len(result["missing"])), (1, 1))
        self.assertIn("1 files differ from version 2.5.0 and 1 are missing", result["text"])
        self.assertEqual(pcpatcher.check_source(Path(tempfile.mkdtemp()), expected)["state"], "not-the-game")

    def test_a_zip_of_the_folder_is_accepted_and_a_hostile_one_is_not(self):
        root = Path(tempfile.mkdtemp())
        depot = fake_depot(root)
        archive = root / "depot.zip"
        with zipfile.ZipFile(archive, "w") as out:
            for path in depot.rglob("*"):
                if path.is_file():
                    out.write(path, path.relative_to(root).as_posix())
        unpacked = pcpatcher.import_zip(archive, root / "imported")
        self.assertEqual(pcpatcher.check_source(unpacked, pcpatcher.make_expected(depot))["state"], "ok")
        hostile = root / "hostile.zip"
        with zipfile.ZipFile(hostile, "w") as out:
            out.writestr("../outside.txt", "x")
        with self.assertRaises(ToolError):
            pcpatcher.import_zip(hostile, root / "imported2")
        self.assertFalse((root / "outside.txt").exists())

    def test_the_steps_name_the_command_for_this_version(self):
        steps = pcpatcher.self_download_steps()
        self.assertIn(f"download_depot 701160 701162 {pcpatcher.DEPOT_MANIFEST}", steps)
        self.assertIn("steam://open/console", steps)


class OtherVersionTests(unittest.TestCase):
    """A copy of another game version than the list's: its own state and text, built only on the
    player's word, and the delete offer for a copy in the patcher's own folder (made-up files only)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.storage = self.root / "patcher"
        self.parts = self.root / "parts"
        self.parts.mkdir()
        self.expected = pcpatcher.make_expected(fake_depot(self.root / "right", "2.5.3"))
        self.expected["manifest"] = "1234567890"
        (self.parts / "game-2.5.3.json").write_text(json.dumps(self.expected), encoding="utf-8")

    def step2(self, depot=None, use_anyway=False, **options):
        stream = io.StringIO()
        report = {}
        source, _ = pcpatcher.prepare_source(depot, self.storage, self.parts, pcpatcher.Console(stream=stream),
                                             use_anyway, report, **options)
        return source, report, stream.getvalue()

    def test_another_version_has_its_own_state_and_says_how_to_get_the_right_one(self):
        old = fake_depot(self.root / "old", "2.5.0")
        result = pcpatcher.check_source(old, self.expected)
        self.assertEqual((result["state"], result["version"], result["expected_version"]),
                         ("other-version", "2.5.0", "2.5.3"))
        self.assertEqual(result["text"], "This is Kingdom Two Crowns 2.5.0; this patcher builds version 2.5.3. Sign "
                                         "in with Steam in the patcher to download version 2.5.3, or download it "
                                         "yourself in the Steam console: download_depot 701160 701162 1234567890")
        # The same version with a changed file is still "differs".
        right = fake_depot(self.root / "changed", "2.5.3")
        (right / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data" / "level0").write_bytes(b"other")
        self.assertEqual(pcpatcher.check_source(right, self.expected)["state"], "differs")
        # No version found is another version too.
        unknown = fake_depot(self.root / "unknown", "2.5.0")
        import plistlib
        with open(unknown / "KingdomTwoCrowns.app" / "Contents" / "Info.plist", "wb") as handle:
            plistlib.dump({}, handle)
        result = pcpatcher.check_source(unknown, self.expected)
        self.assertEqual(result["state"], "other-version")
        self.assertTrue(result["text"].startswith("The game version of this copy is unknown; this patcher builds "
                                                  "version 2.5.3."))
        # A list that names no version compares the files only, as before.
        self.assertEqual(pcpatcher.check_source(old, dict(self.expected, game_version=None))["state"], "differs")

    def test_another_version_is_built_only_with_use_anyway_and_says_so(self):
        old = fake_depot(self.root / "old", "2.5.0")
        with self.assertRaises(ToolError) as caught:
            self.step2(old)
        self.assertEqual(str(caught.exception), "the game files are of another version than this patcher builds. "
                                                "Use --use-anyway to build with them all the same.")
        source, report, text = self.step2(old, use_anyway=True)
        self.assertEqual(source, old)
        self.assertEqual((report["source"]["check"], report["source"]["use_anyway"]), ("bypassed", True))
        self.assertIn("warning: building with game version 2.5.0 all the same, as asked: the game may not work, and "
                      "co-op players with 2.5.3 will refuse it.", text)
        _, report, _ = self.step2(fake_depot(self.root / "right2", "2.5.3"))
        self.assertEqual((report["source"]["check"], report["source"]["use_anyway"]), ("ok", False))

    def test_a_folder_the_player_gave_is_never_offered_for_deletion(self):
        old = fake_depot(self.root / "old", "2.5.0")
        seen = []

        def decide(checked):
            seen.append(checked)
            return pcpatcher.DELETE

        with self.assertRaises(ToolError):
            self.step2(old, use_anyway=decide)
        self.assertNotIn("delete", seen[0])
        self.assertTrue(old.is_dir())
        with self.assertRaises(ToolError):
            self.step2(old, delete_old=True)
        self.assertTrue(old.is_dir())
        self.assertIsNone(pcpatcher.own_copy(old, self.storage))
        with self.assertRaises(ToolError):
            pcpatcher.delete_copy(old, self.storage)
        self.assertTrue(old.is_dir())

    def test_an_unpacked_zip_in_the_patchers_folder_may_be_deleted(self):
        old = fake_depot(self.root / "old", "2.5.0")
        archive = self.root / "old.zip"
        with zipfile.ZipFile(archive, "w") as out:
            for path in old.rglob("*"):
                if path.is_file():
                    out.write(path, path.relative_to(old.parent).as_posix())
        seen = []

        def decide(checked):
            seen.append(checked)
            return pcpatcher.DELETE

        with self.assertRaises(ToolError) as caught:
            self.step2(archive, use_anyway=decide)
        size = seen[0]["delete"]["bytes"]
        self.assertGreater(size, 0)
        self.assertEqual(str(caught.exception), f"Deleted the old copy ({pcpatcher.gb_text(size)}). Sign in with Steam "
                                                "to download version 2.5.3, or give a copy of version 2.5.3.")
        self.assertFalse((self.storage / "depot").exists())
        self.assertTrue(archive.is_file() and old.is_dir())          # what the player gave stays
        # Non-interactive: --delete-old-copy, and not together with --use-anyway.
        with self.assertRaises(ToolError) as caught:
            self.step2(archive, delete_old=True)
        self.assertIn("Deleted the old copy", str(caught.exception))
        self.assertFalse((self.storage / "depot").exists())
        with self.assertRaises(ToolError) as caught:
            self.step2(archive, use_anyway=True, delete_old=True)
        self.assertIn("do not go together", str(caught.exception))
        # Without either, the copy stays and the console names the option.
        stream = io.StringIO()
        with self.assertRaises(ToolError):
            pcpatcher.prepare_source(archive, self.storage, self.parts, pcpatcher.Console(stream=stream), False, {})
        self.assertTrue((self.storage / "depot").is_dir())
        self.assertIn("--delete-old-copy deletes it", stream.getvalue())

    def test_the_sign_ins_download_may_be_deleted_with_what_it_left(self):
        from k2c import pcsteam
        steam = pcsteam.folder(self.storage)
        old = fake_depot(self.root / "old", "2.5.0")
        steam.mkdir(parents=True)
        os.replace(old, steam / "depot")
        pcsteam.write_owned(steam, {"app": 701160, "game": True, "dlc": []})
        self.assertEqual(pcpatcher.own_copy(steam / "depot", self.storage), (steam / "depot").resolve())
        self.assertEqual(pcpatcher.own_copy(steam / "depot" / "KingdomTwoCrowns.app", self.storage),
                         (steam / "depot").resolve())
        for elsewhere in (self.storage, steam, self.storage / "work", self.root):
            self.assertIsNone(pcpatcher.own_copy(elsewhere, self.storage), elsewhere)
        with self.assertRaises(ToolError) as caught:
            self.step2(signed_in=True, use_anyway=lambda checked: pcpatcher.DELETE)
        self.assertTrue(str(caught.exception).startswith("Deleted the old copy ("))
        self.assertFalse((steam / "depot").exists())
        self.assertFalse((steam / pcsteam.OWNED_FILE).exists())

    def test_the_wizard_asks_and_offers_the_delete_only_when_it_can(self):
        said = []

        def answers(*replies):
            replies = list(replies)
            return lambda prompt: replies.pop(0)

        checked = {"state": "other-version", "expected_version": "2.5.3", "delete": {"bytes": 3 * 2**30}}
        self.assertEqual(pcpatcher.ask_on_console(answers("3"), said.append)(checked), pcpatcher.DELETE)
        self.assertIn("  3  Delete the old copy (3.0 GB)", "\n".join(said))
        self.assertIs(pcpatcher.ask_on_console(answers("2"), said.append)(checked), True)
        self.assertIs(pcpatcher.ask_on_console(answers(""), said.append)(checked), False)
        said.clear()
        plain = {"state": "differs"}
        self.assertIs(pcpatcher.ask_on_console(answers("3", "1"), said.append)(plain), False)
        self.assertNotIn("Delete", "\n".join(said))
        self.assertIn("  Type one of: 1, 2", said)

    def test_the_players_word_reaches_the_stages(self):
        with unittest.mock.patch("k2c.pctools.Tools") as tools, \
                unittest.mock.patch.object(pcpatcher, "patch_tool_folder", return_value=Path("p")):
            tools.return_value.config.return_value = {}
            tools.return_value.web_config.return_value = {}
            for word in (False, True):
                config = pcpatcher.build_config(Path("d"), Path("t"), Path("parts"), Path("w"), Path("o"), Path("k"),
                                                use_anyway=word)
                self.assertIs(config["use_anyway"], word)
                config = pcpatcher.web_build_config(Path("d"), Path("t"), Path("parts"), Path("w"), Path("b"),
                                                    use_anyway=word)
                self.assertIs(config["use_anyway"], word)
        from k2c import phonebuild
        self.assertIn("use_anyway", phonebuild.Config.__dataclass_fields__)

        def prepared(depot, storage, parts, console, use_anyway, report, *args, **kwargs):
            report["source"] = {"check": "bypassed", "use_anyway": True}
            return self.root, []

        folder = self.root / "home"
        (self.parts / "mod").mkdir()
        (self.parts / "mod" / "K2C.Mod.dll").write_bytes(b"mod")
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(folder)}), \
                unittest.mock.patch.object(pcpatcher, "prepare_source", prepared), \
                unittest.mock.patch.object(pcpatcher, "_build_android", return_value={}) as android:
            pcpatcher.build("android", self.root / "out.apk", parts=self.parts, server=None, accept_terms=True,
                            console=pcpatcher.Console(stream=io.StringIO()))
        self.assertIs(android.call_args.kwargs["use_anyway"], True)

    def test_the_command_line_has_the_delete_option(self):
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(self.root / "home")}), \
                unittest.mock.patch.object(pcpatcher, "build") as build:
            self.assertEqual(pcpatcher.main(["build", "--accept-terms", "--no-update-check", "--delete-old-copy"]), 0)
            self.assertIs(build.call_args.kwargs["delete_old"], True)
            self.assertEqual(pcpatcher.main(["build", "--accept-terms", "--no-update-check"]), 0)
            self.assertIs(build.call_args.kwargs["delete_old"], False)


class ServerTests(unittest.TestCase):
    def test_addresses(self):
        self.assertEqual(pcpatcher.normalize_server("k2c.911bob.dev"), "wss://k2c.911bob.dev")
        self.assertEqual(pcpatcher.normalize_server(" relay.example.org:8443/ "), "wss://relay.example.org:8443")
        self.assertEqual(pcpatcher.normalize_server("ws://10.0.2.2:8080/v1/ws"), "ws://10.0.2.2:8080/v1/ws")
        self.assertEqual(pcpatcher.normalize_server("https://example.org"), "wss://example.org")
        self.assertIsNone(pcpatcher.normalize_server(""))
        with self.assertRaises(ToolError):
            pcpatcher.normalize_server("not an address")

    def test_a_closed_servers_key_is_taken_out_of_the_address(self):
        key = "k" * 16
        self.assertEqual(pcpatcher.split_server(f"{key}@relay.example.org"), ("wss://relay.example.org", key))
        self.assertEqual(pcpatcher.split_server(f"wss://{key}@relay.example.org:8443/v1/ws"),
                         ("wss://relay.example.org:8443/v1/ws", key))
        self.assertEqual(pcpatcher.split_server(f"http://{key}@10.0.2.2:8080/"), ("ws://10.0.2.2:8080", key))
        self.assertEqual(pcpatcher.split_server("relay.example.org"), ("wss://relay.example.org", None))
        self.assertEqual(pcpatcher.split_server("  "), (None, None))
        # The build never sees the key: the mod's build refuses an address with a user part.
        self.assertEqual(pcpatcher.normalize_server(f"{key}@relay.example.org"), "wss://relay.example.org")
        for bad in ("short@relay.example.org", "@relay.example.org", "k" * 129 + "@relay.example.org",
                    "kkkkkkkkkkkkkkk:k@relay.example.org", "kkkkkkkk kkkkkkkk@relay.example.org",
                    f"ftp://{key}@relay.example.org", f"{key}@", f"{key}@relay example.org"):
            with self.subTest(address=bad), self.assertRaises(ToolError):
                pcpatcher.split_server(bad)

    def test_the_health_answer_is_read(self):
        health = {"status": "ok", "service": "k2c-relay", "version": "1.0.0", "protocol": 1, "open": True,
                  "uptime_s": 5, "rooms": 0, "peers": 0}
        self.assertEqual(pcpatcher.describe_health(health), (True, "Reachable, version 1.0.0"))
        closed = dict(health, open=False)
        ok, text = pcpatcher.describe_health(closed)
        self.assertTrue(ok)
        self.assertEqual(text, "Reachable, version 1.0.0. This server needs a key: type it in front of the address, KEY@host")
        ok, text = pcpatcher.describe_health(closed, key_given=True)
        self.assertTrue(ok)
        self.assertIn("the key is not built into the game", text)
        ok, text = pcpatcher.describe_health(dict(health, protocol=2))
        self.assertFalse(ok)
        self.assertEqual(text, "This server speaks relay protocol 2; this patcher builds games for protocol 1")
        self.assertEqual(pcpatcher.describe_health({"status": "ok", "version": "0.9"})[0], False)
        self.assertIn("older K2C Port server", pcpatcher.describe_health({"status": "ok", "version": "0.9"})[1])
        self.assertIn("does not name its relay protocol", pcpatcher.describe_health(dict(health, protocol=None))[1])
        self.assertFalse(pcpatcher.describe_health(dict(health, protocol=True))[0])
        self.assertEqual(pcpatcher.describe_health(None), (False, "This address answers, but it is not a K2C Port server"))
        self.assertEqual(pcpatcher.describe_health({"hello": "world"})[0], False)

    def test_the_check_reads_the_relays_health_over_http(self):
        import http.server
        import threading
        answers = {"/healthz": (200, b'{"status":"ok","service":"k2c-relay","version":"1.2.3","protocol":1,"open":false}')}
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("Authorization")))
                status, body = answers.get(self.path, (404, b""))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            relay, key = pcpatcher.split_server(f"ws://{'k' * 20}@127.0.0.1:{server.server_port}")
            ok, text = pcpatcher.check_server(relay, timeout=5.0, key=key)
            self.assertTrue(ok)
            self.assertTrue(text.startswith("Reachable, version 1.2.3. A closed server"), text)
            self.assertEqual(asked, [("/healthz", None)])       # the key is never sent to the health address
            answers["/healthz"] = (503, b'{"status":"shutting_down"}')
            self.assertEqual(pcpatcher.check_server(relay, timeout=5.0), (False, "No answer from this address (HTTP 503)"))
        finally:
            server.shutdown()
            server.server_close()

    def test_the_default_is_the_public_server(self):
        self.assertEqual(pcpatcher.DEFAULT_SERVER, "k2c.911bob.dev")
        # Every name under the project's domain is one of the two public ones.
        for host in re.findall(r"[a-z0-9.-]*911bob\.dev", Path(pcpatcher.__file__).read_text(encoding="utf-8").lower()):
            self.assertIn(host, PUBLIC_HOSTS)

    def test_an_address_that_does_not_answer(self):
        ok, text = pcpatcher.check_server("ws://127.0.0.1:9", timeout=1.0)
        self.assertFalse(ok)
        self.assertEqual(text, "No answer from this address")


class FrontEndTests(unittest.TestCase):
    def test_progress_lines(self):
        self.assertEqual(pcpatcher._parse_progress("@progress 312 937 Assembly-CSharp12.cpp"),
                         (312, 937, "Assembly-CSharp12.cpp"))
        self.assertEqual(pcpatcher._parse_progress("plain line")[:2], (0, 0))
        self.assertEqual(pcpatcher._parse_progress("@progress 1 2 getting WebGL Build Support: a.a"),
                         (1, 2, "WebGL Build Support: a.a"))
        self.assertEqual(pcpatcher._duration(42), "42 s")
        self.assertEqual(pcpatcher._duration(754), "12 min 34 s")
        self.assertEqual(pcpatcher._duration(2 * 3600 + 300), "2 h 05 min")

    def test_a_stage_runs_in_a_process_of_its_own(self):
        command = pcpatcher.stage_command("compile", Path("cfg.json"))
        self.assertEqual(command[-4:], ["stage", "compile", "--config", "cfg.json"])
        self.assertEqual(command[0], sys.executable)

    def test_input_that_ends_stops_the_wizard_with_one_line(self):
        def ended(ask=None, say=None, defaults=None):
            raise EOFError
        error = io.StringIO()
        with unittest.mock.patch.object(pcpatcher, "wizard", ended), unittest.mock.patch.object(sys, "stderr", error):
            self.assertEqual(pcpatcher.main(["wizard", "--no-update-check"]), 1)
        self.assertEqual(error.getvalue().strip(), "error: the input ended before a question was answered")

    def test_nothing_is_downloaded_without_agreement(self):
        with self.assertRaises(ToolError) as caught:
            pcpatcher.build("android", Path("out.apk"), accept_terms=False)
        self.assertIn("--accept-terms", str(caught.exception))
        with self.assertRaises(ToolError) as caught:
            pcpatcher.build("browser", Path("out.k2cweb"), accept_terms=False)
        for named in ("WebGL", "Emscripten", "FFmpeg", "--accept-terms"):
            self.assertIn(named, str(caught.exception))
        with self.assertRaises(ToolError) as caught:
            pcpatcher.build("browser", Path("out.zip"), accept_terms=True)
        self.assertIn(".k2cweb", str(caught.exception))
        with self.assertRaises(ToolError):
            pcpatcher.build("both", Path("out.apk"), accept_terms=True)
        with self.assertRaises(ToolError):
            pcpatcher.build("ios", Path("out"), accept_terms=True)

    def test_the_targets_and_where_their_results_go(self):
        self.assertEqual(pcpatcher.TARGETS, ("android", "web", "both"))
        self.assertEqual(pcpatcher.outputs_for("android", None), {"android": None})
        self.assertEqual(pcpatcher.outputs_for("web", Path("x/game.k2cweb")), {"web": Path("x/game.k2cweb")})
        self.assertEqual(pcpatcher.outputs_for("web", None), {"web": Path.cwd() / "game.k2cweb"})
        self.assertEqual(pcpatcher.outputs_for("both", Path("x")),
                         {"android": Path("x") / "k2c-port.apk", "web": Path("x") / "game.k2cweb"})
        self.assertNotIn("Google", pcpatcher.terms_text("web"))
        self.assertIn("Google", pcpatcher.terms_text("both"))
        self.assertNotIn("FFmpeg", pcpatcher.terms_text("android"))

    def test_the_estimate_and_the_download_text_for_each_target(self):
        self.assertEqual(pcpatcher.estimate_text("android", False, 16), "about 10 to 20 minutes")
        self.assertEqual(pcpatcher.estimate_text("android", True, 16), "about 30 to 60 minutes")
        low, high = pcpatcher.MINUTES["web"][1]
        self.assertEqual(pcpatcher.estimate_text("web", False, 4), f"about {low} to {high} minutes")
        both = pcpatcher.estimate_text("both", True)
        self.assertTrue(both.endswith("(in all)"), both)
        self.assertEqual(int(both.split()[1]), pcpatcher.MINUTES["both"][1][0])
        for target in pcpatcher.TARGETS:                 # both takes at least as long as either alone
            for band in (0, 1):
                self.assertGreaterEqual(pcpatcher.MINUTES["both"][band][1], pcpatcher.MINUTES[target][band][1])
        self.assertGreaterEqual(pcpatcher.DISK_GB["both"], pcpatcher.DISK_GB["android"] + pcpatcher.DISK_GB["web"] - 3)
        self.assertEqual(pcpatcher.disk_text("android"), "Needs about 12 GB free.")
        self.assertIn(f"{pcpatcher.DISK_GB['web']} GB", pcpatcher.disk_text("web"))
        web = "\n".join(pcpatcher.download_text("web"))
        for named in ("WebGL", "compiler for the browser", "FFmpeg", "https://unity.com/legal", "GPL"):
            self.assertIn(named, web)
        self.assertNotIn("Google", web)
        self.assertIn("Google", "\n".join(pcpatcher.download_text("both")))
        self.assertNotIn("FFmpeg", "\n".join(pcpatcher.download_text("android")))

    def test_step_1_offers_the_browser_build_and_both(self):
        found = {"depot": Path("C:/steam/depot_701162"), "version": "2.5.0", "dlc": []}
        answers, text = self.wizard(["2", "", "y", "", "", ""], found)
        self.assertEqual(answers["target"], "web")
        self.assertEqual(answers["out"], Path("game.k2cweb"))
        self.assertNotIn("Not in this version", text)
        for named in ("WebGL", "FFmpeg", "browser"):
            self.assertIn(named, text)
        answers, text = self.wizard(["3", "", "y", "", "C:/builds", ""], found)
        self.assertEqual((answers["target"], answers["out"]), ("both", Path("C:/builds")))
        self.assertIn("(in all)", text)
        self.assertIn("Google", text)
        for banned in ("!", "Great", "Let's", "simply", "seamless", "Sorry"):
            self.assertNotIn(banned, text)

    def test_a_browser_stage_runs_in_a_process_of_its_own(self):
        command = pcpatcher.stage_command("data", Path("cfg.json"), web=True)
        self.assertEqual(command[-5:], ["stage", "data", "--config", "cfg.json", "--web"])
        self.assertEqual(set(pcpatcher.HEAVY_WEB_STAGES) - {stage.id for stage in __import__("k2c.phoneweb").phoneweb.STAGES},
                         set())

    def test_the_browser_configuration_is_one_the_browser_stages_accept(self):
        from k2c import phoneweb
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        raw = pcpatcher.web_build_config(base / "depot", base / "tools", base / "parts", base / "work",
                                         base / "game.k2cweb", [1708680], "wss://relay.example.org/v1/ws", True, None)
        config = phoneweb.Config.from_dict(raw)
        self.assertEqual(config.dlc, (1708680,))
        self.assertEqual(config.relay, "wss://relay.example.org/v1/ws")
        self.assertEqual(config.bundle_path, (base / "game.k2cweb").resolve())
        self.assertEqual(config.out, (base / "work" / "site").resolve())
        self.assertEqual((config.jobs, config.low_memory, config.link_opt, config.optimize), (2, True, "O1", "O2"))
        self.assertTrue(config.astc)
        tools = pctools.Tools((base / "tools").resolve())
        self.assertEqual(Path(config.tools["ffmpeg"]), tools.ffmpeg)
        self.assertEqual(Path(config.tools["llvm"]), tools.emscripten / "llvm")
        self.assertEqual(config.webgl, tools.webgl)
        self.assertEqual(Path(config.tools["phonepatch"]), (base / "parts" / "phonepatch").resolve())
        none = pcpatcher.web_build_config(base / "depot", base / "tools", base / "parts", base / "work",
                                          base / "game.k2cweb", [], None, False, 6, optimize="roundtrip")
        self.assertEqual((none["relay"], none["dlc"], none["jobs"], none["optimize"]), (None, [], 6, "roundtrip"))

    def test_the_browser_build_reads_its_lists_from_the_patcher_or_the_package(self):
        from k2c import unityfetch
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        self.assertEqual(pcpatcher._unity_list(base, web=True), unityfetch.WEB_MANIFEST)
        self.assertEqual(pcpatcher._unity_list(base), unityfetch.DEFAULT_MANIFEST)
        (base / "unity-manifest-webgl.json").write_text("{}", encoding="utf-8")
        self.assertEqual(pcpatcher._unity_list(base, web=True), base / "unity-manifest-webgl.json")

    def wizard(self, replies, found=None):
        said, queue = [], list(replies)
        real = pcpatcher.check_server

        def check(relay, *args, **kwargs):
            # Only this computer is asked: the default server is never contacted by a test.
            host = relay.split("://", 1)[1].split("/", 1)[0].rsplit(":", 1)[0]
            return real(relay, *args, **kwargs) if host == "127.0.0.1" else (False, "No answer from this address")
        with unittest.mock.patch.object(pcpatcher, "check_server", check):
            answers = pcpatcher.wizard(ask=lambda prompt: queue.pop(0), say=said.append,
                                       defaults={"found": found})
        return answers, "\n".join(said)

    def test_the_five_steps_with_the_defaults(self):
        found = {"depot": Path("C:/steam/depot_701162"), "version": "2.5.0", "dlc": []}
        answers, text = self.wizard(["", "", "y", "ws://127.0.0.1:9", "", ""], found)
        for number in range(1, 6):
            self.assertIn(f"Step {number} of 5", text)
        self.assertEqual(answers["target"], "android")
        self.assertIsNone(answers["depot"])
        self.assertTrue(answers["accept_terms"] and answers["start"])
        self.assertEqual(answers["out"], Path("k2c-port.apk"))
        self.assertIn("No answer from this address", text)
        for banned in ("!", "Great", "Let's", "simply", "seamless", "Sorry"):
            self.assertNotIn(banned, text)

    def test_the_steps_stop_when_the_terms_are_not_accepted(self):
        answers, text = self.wizard(["1", "2", "n"], {"depot": Path("d"), "version": "2.5.0", "dlc": []})
        self.assertFalse(answers["accept_terms"])
        self.assertIn("Nothing was downloaded", text)
        self.assertNotIn("Step 4 of 5", text)

    def test_without_a_copy_the_steps_say_how_to_get_one(self):
        answers, text = self.wizard(["1", "2", "C:/games/depot_701162", "y", "", "", "n"], None)
        self.assertIn("download_depot 701160 701162", text)
        self.assertIn("DLC ownership can't be verified this way.", text)
        self.assertEqual(answers["depot"], Path("C:/games/depot_701162"))
        self.assertFalse(answers["steam"])
        self.assertFalse(answers["start"])

    def test_step_2_offers_the_steam_sign_in(self):
        # Without a copy on this computer the sign-in is the default; with one, the copy is.
        answers, text = self.wizard(["", "", "y", "", "", ""], None)
        self.assertIn("1  Sign in with Steam", text)
        self.assertTrue(answers["steam"])
        self.assertIsNone(answers["depot"])
        self.assertIn("Your password goes to Steam only and is not saved.", text)
        self.assertIn("running it again asks you to sign in again", text)
        self.assertNotIn("download_depot", text)
        found = {"depot": Path("C:/steam/depot_701162"), "version": "2.5.0", "dlc": []}
        answers, text = self.wizard(["", "1", "y", "", "", ""], found)
        self.assertTrue(answers["steam"])
        answers, text = self.wizard(["", "3", "C:/games/x.zip", "n"], found)
        self.assertEqual((answers["steam"], answers["depot"]), (False, Path("C:/games/x.zip")))
        for banned in ("!", "Great", "Let's", "simply", "seamless", "Sorry"):
            self.assertNotIn(banned, text)

    def test_build_takes_steam_as_a_switch_and_never_a_password(self):
        source = Path(pcpatcher.__file__).read_text(encoding="utf-8")
        self.assertIn('build_parser.add_argument("--steam", action="store_true"', source)
        for word in ("--password", "--code", "--account", "--token", "--guard"):
            self.assertNotIn(f'"{word}', source)

    def test_the_command_line_has_no_way_to_name_dlc(self):
        source = Path(pcpatcher.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"--dlc"', source)
        self.assertNotIn("--owned-dlc", source)

    def test_dlc_comes_only_from_the_copys_own_steam_manifest_or_the_sign_in(self):
        # build() takes no DLC list: build_config gets what prepare_source found (the copy's own Steam
        # manifest, or the licences of this run's sign-in), and a folder or a zip (the "download it
        # yourself" route) is the base game. tests/unit/test_pcsteam.py runs the sign-in route.
        import inspect
        self.assertNotIn("dlc", inspect.signature(pcpatcher.build).parameters)
        self.assertNotIn("dlc", inspect.signature(pcpatcher.prepare_source).parameters)
        source = inspect.getsource(pcpatcher.build)
        self.assertIn("source, found_dlc = prepare_source(", source)
        self.assertEqual(source.count("prepare_source("), 1, "one copy, one list, for both targets")
        self.assertRegex(inspect.getsource(pcpatcher._build_android),
                         r"build_config\(source, tools_root, stage_parts or parts, work, work / \"out\", key, abi, "
                         r"found_dlc,")
        self.assertRegex(inspect.getsource(pcpatcher._build_web),
                         r"web_build_config\(source, tools_root, stage_parts or parts, work, bundle, found_dlc, relay,")
        prepare = inspect.getsource(pcpatcher.prepare_source)
        self.assertIn("source, found_dlc, how = resolve_source(", prepare)
        self.assertIn('"dlc": found_dlc})', prepare)          # the sign-in's list, written as owned.json
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        self.assertEqual(pcpatcher.resolve_source(folder, folder, pcpatcher.Console())[1:], ([], "folder"))

    def test_the_stages_report_reads_what_was_started(self):
        from types import SimpleNamespace
        base = Path(tempfile.mkdtemp())
        tools = base / "tools" / "ndk" / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64"
        (base / "work" / "audit").mkdir(parents=True)
        (base / "work" / "audit" / "compile.json").write_text(json.dumps({
            str(tools / "bin" / "clang++"): 5, str(base / "installed" / "javac.exe"): 1}), encoding="utf-8")
        config = SimpleNamespace(work=base / "work", parts=base / "parts", unity=base / "tools" / "unity",
                                 tools={"clang": tools, "java": base / "tools" / "java",
                                        "java_vm": (str(base / "tools" / "jre" / "bin" / "java.exe"),),
                                        "glslang": base / "tools" / "ndk" / "glslc.exe",
                                        "phonepatch": base / "parts" / "phonepatch"})
        report = pcpatcher.audit_report(config)
        self.assertEqual(report["started"], 6)
        self.assertEqual(report["outside_the_patcher"], [str(base / "installed" / "javac.exe")])



class PackageTests(unittest.TestCase):
    """What goes into the packaged program (python -m k2c pcpatcher package)."""

    def test_the_plan_is_one_folder_with_the_pipeline_and_its_data(self):
        work, out = Path("C:/scratch/work"), Path("C:/scratch/out")
        plan = pcpatcher.package_plan(out, work, "windows-x64")
        self.assertEqual((plan["program"], plan["release"]), ("K2C_Patcher_cli.exe", "zip"))
        args = plan["pyinstaller"]
        self.assertEqual(args[0], str(work / "K2C_Patcher_cli.py"))
        for flag in ("--onedir", "--console", "--noconfirm", "--clean"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--debug") + 1], "noarchive")        # the code as files, shared
        self.assertEqual(args.count("--debug"), 1)
        self.assertNotIn("--onefile", args)
        self.assertEqual(args[args.index("--name") + 1], "K2C_Patcher_cli")
        self.assertEqual(args[args.index("--paths") + 1], str(ROOT))
        self.assertEqual(args[args.index("--collect-submodules") + 1], "k2c")
        self.assertEqual(args[args.index("--collect-all") + 1], "UnityPy")
        data = args[args.index("--add-data") + 1]
        self.assertEqual(data, f"{ROOT / 'k2c' / 'data'}{os.pathsep}k2c/data")
        self.assertIn("unity-manifest-6000.3.8f1.json", plan["data"])
        self.assertNotIn("tkinter", args, "the window is made with tkinter: it stays in")
        # Nothing of the ignored folders (tools, work, game) goes in, and no second entry point.
        for value in args:
            for part in value.split(os.pathsep):
                if part.startswith(str(ROOT)):
                    first = Path(part).relative_to(ROOT).parts[:1]
                    self.assertFalse(set(first) & {"tools", "work", "game", "analysis", "private"}, part)
        self.assertEqual(plan["entry"].count("main()"), 1)
        self.assertIn("from k2c.pcpatcher import main", plan["entry"])
        # The browser target's data stage: its libraries' files, and the process pool's workers.
        collected = [args[index + 1] for index, value in enumerate(args) if value == "--collect-all"]
        self.assertEqual(collected, ["UnityPy", "astc_encoder"])
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp)
            (package / "_internal" / "UnityPy").mkdir(parents=True)
            (package / "_internal" / "UnityPy" / "__init__.pyc").write_bytes(b"x")
            self.assertEqual(pcpatcher.fmod_files(package), [])
            (package / "_internal" / "fmod_toolkit" / "libfmod").mkdir(parents=True)
            (package / "_internal" / "fmod_toolkit" / "libfmod" / "fmod.dll").write_bytes(b"x")
            self.assertEqual(pcpatcher.fmod_files(package), ["_internal/fmod_toolkit",
                                                             "_internal/fmod_toolkit/libfmod/fmod.dll"])
        # No FMOD: UnityPy's audio export imports fmod_toolkit (Firelight's library), which stays out.
        excluded = [args[index + 1] for index, value in enumerate(args) if value == "--exclude-module"]
        self.assertTrue({"fmod_toolkit", "pyfmodex"} <= set(excluded), excluded)
        self.assertIn("unity-manifest-webgl-6000.3.8f1.json", plan["data"])
        self.assertLess(plan["entry"].index("freeze_support()"), plan["entry"].index("sys.exit(start())"))
        self.assertNotIn("LD_LIBRARY_PATH", plan["entry"])                    # Windows has none
        compile(plan["entry"], "K2C_Patcher_cli.py", "exec")

    def test_the_window_and_the_console_program_share_one_folder_and_the_code(self):
        work, out = Path("C:/scratch/work"), Path("C:/scratch/out")
        plan = pcpatcher.package_plan(out, work, "windows-x64")
        console, window = plan["programs"]
        self.assertEqual((console["name"], console["windowed"], console["entry"]), ("K2C_Patcher_cli", False, "console"))
        self.assertEqual((window["name"], window["windowed"], window["entry"]), ("K2C_Patcher_gui", True, "window"))
        self.assertEqual((console["program"], window["program"]), ("K2C_Patcher_cli.exe", "K2C_Patcher_gui.exe"))
        self.assertEqual(pcpatcher.first_program("windows-x64"), "K2C_Patcher_cli.exe")
        self.assertIn("--console", console["pyinstaller"])
        self.assertIn("--windowed", window["pyinstaller"])
        self.assertNotIn("--windowed", console["pyinstaller"])
        self.assertEqual(window["pyinstaller"][0], str(work / "K2C_Patcher_gui.py"))
        self.assertEqual(window["pyinstaller"][window["pyinstaller"].index("--icon") + 1], plan["icon"]["ico"])
        self.assertNotIn("--icon", console["pyinstaller"])
        self.assertEqual(Path(plan["icon"]["svg"]), ROOT / "design" / "icons" / "chosen" / "patcher.svg")
        self.assertTrue(Path(plan["icon"]["svg"]).is_file())
        # Separate scratch folders, the same data, and the code as files in _internal (not in each program).
        self.assertNotEqual(console["dist"], window["dist"])
        self.assertEqual(console["pyinstaller"][console["pyinstaller"].index("--onedir"):],
                         [value for value in window["pyinstaller"][window["pyinstaller"].index("--onedir"):]
                          if value not in ("--icon", plan["icon"]["ico"])])
        self.assertEqual(window["pyinstaller"][window["pyinstaller"].index("--debug") + 1], "noarchive")
        # The window's entry: a restart as a process pool's worker ends in freeze_support, never a window.
        entry = window["entry_script"]
        compile(entry, "K2C_Patcher_gui.py", "exec")
        self.assertIn("from k2c.pcgui import launch", entry)
        self.assertLess(entry.index("freeze_support()"), entry.index("sys.exit(start())"))
        self.assertEqual(entry.count("return launch()"), 1)
        # Another host's plan: the one windowed program alone.
        alone = pcpatcher.package_plan(out, work, programs=[pcpatcher.PROGRAMS[1]])
        self.assertEqual([made["name"] for made in alone["programs"]], ["K2C_Patcher_gui"])

    def test_linux_has_the_same_two_programs_with_linux_names(self):
        plan = pcpatcher.package_plan(Path("/s/out"), Path("/s/work"), "linux-x64")
        args = plan["pyinstaller"]
        self.assertEqual((plan["program"], [made["program"] for made in plan["programs"]], plan["release"]),
                         ("k2c-patcher", ["k2c-patcher", "k2c-patcher-gui"], "tar.gz"))
        self.assertEqual(pcpatcher.first_program("linux-x64"), "k2c-patcher")
        self.assertEqual(args[args.index("--hidden-import") + 1], "tkinter")       # the window's toolkit goes in
        self.assertNotIn("--exclude-module tkinter", " ".join(args))
        self.assertIn("--console", args)
        self.assertEqual(args[args.index("--debug") + 1], "noarchive")
        console, window = plan["programs"]
        self.assertIn("from k2c.pcpatcher import main", console["entry_script"])
        self.assertIn("from k2c.pcgui import launch", window["entry_script"])

        def started(entry, environment):
            calls = []
            namespace = {"__name__": "entry"}
            module = type(sys)("k2c.pcgui")
            module.launch = lambda: calls.append("window") or 0
            with unittest.mock.patch.object(pcpatcher, "main", lambda arguments=None: calls.append("console") or 0), \
                    unittest.mock.patch.dict(sys.modules, {"k2c.pcgui": module}), \
                    unittest.mock.patch.dict(os.environ, environment, clear=True):
                exec(compile(entry, "entry.py", "exec"), namespace)
                namespace["start"]()
                return calls, dict(os.environ)
        calls, environment = started(console["entry_script"], {"LD_LIBRARY_PATH": "/pkg/_internal"})
        self.assertEqual(calls, ["console"])
        self.assertNotIn("LD_LIBRARY_PATH", environment)      # the programs it starts get the caller's value
        calls, environment = started(window["entry_script"], {"LD_LIBRARY_PATH": "/pkg", "LD_LIBRARY_PATH_ORIG": "/usr/x"})
        self.assertEqual(calls, ["window"])
        self.assertEqual(environment["LD_LIBRARY_PATH"], "/usr/x")    # also the console program the window starts
        files = pcpatcher.desktop_files("linux-x64")
        self.assertIn("/k2c-patcher-gui", files["K2C Patcher.desktop"])                 # the launcher opens the window
        self.assertIn("./k2c-patcher wizard", files["README.txt"])
        self.assertEqual(pcpatcher.desktop_files("windows-x64"), {})

    def test_the_packaging_tools_are_pinned(self):
        for pin in pcpatcher.PACKAGING_PINS:
            self.assertRegex(pin, r"^[A-Za-z0-9-]+==\d[\w.]*$")
        names = [pin.split("==")[0].lower() for pin in pcpatcher.PACKAGING_PINS]
        self.assertIn("pyinstaller", names)
        self.assertEqual(len(names), len(set(names)))
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                self.assertIn("==", line, "the pipeline's packages are pinned too")
        self.assertEqual(pcpatcher.packaging_root(), ROOT / "tools" / "pc-patcher")

    def test_linux_is_packaged_from_a_python_whose_tk_draws_the_system_fonts(self):
        windows = pcpatcher.package_plan(Path("C:/s/out"), Path("C:/s/work"), "windows-x64")
        self.assertEqual((windows["python"], windows["system"], windows["fonts"]), ("venv", [], None))
        plan = pcpatcher.package_plan(Path("/s/out"), Path("/s/work"), "linux-x64")
        self.assertEqual((plan["python"], plan["fonts"]), ("conda", "xft"))
        # The player's own X11 and font libraries; the ones the system may lack stay in the package.
        for name in ("libfontconfig.so.1", "libfreetype.so.6", "libX11.so.6"):
            self.assertIn(name, plan["system"])
        for name in ("libXft.so.2", "libXrender.so.1", "libtk8.6.so", "libtcl8.6.so"):
            self.assertNotIn(name, plan["system"])
        # Every package of the environment pinned with its SHA-256, from conda-forge; Tk's xft build.
        packages = pcpatcher.lock_packages()
        self.assertEqual(pcpatcher.LINUX_PYTHON_LOCK.read_text(encoding="utf-8").count("@EXPLICIT"), 1)
        for line in packages:
            self.assertRegex(line, r"^https://conda\.anaconda\.org/conda-forge/(linux-64|noarch)/[^/#]+"
                                   r"\.(conda|tar\.bz2)#sha256:[0-9a-f]{64}$")
        names = [line.rsplit("/", 1)[1].split("#")[0] for line in packages]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(any(name.startswith("python-3.14.") for name in names))
        tk = [name for name in names if name.startswith("tk-")]
        self.assertEqual(len(tk), 1)
        self.assertIn("-xft_", tk[0])
        self.assertTrue(any(name.startswith("xorg-libxft-") for name in names))
        self.assertRegex(pcpatcher.MICROMAMBA["sha256"], r"^[0-9a-f]{64}$")
        self.assertIn(pcpatcher.MICROMAMBA["version"], pcpatcher.MICROMAMBA["url"])
        self.assertTrue(pcpatcher.MICROMAMBA["url"].startswith("https://github.com/mamba-org/micromamba-releases/"))

    def test_a_package_goes_only_where_it_may(self):
        if pctools.host_name() not in pcpatcher.PACKAGE_HOSTS:
            self.skipTest(f"not packaged on {pctools.host_name()}")
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        (base / "busy").mkdir()
        (base / "busy" / "mine.txt").write_text("x")
        with self.assertRaises(ToolError):
            pcpatcher.package(base / "busy", None, python=Path("unused"))
        with self.assertRaises(ToolError):
            pcpatcher.package(base / "new", base / "no-parts", python=Path("unused"))
        with self.assertRaises(ToolError):
            pcpatcher.package(ROOT / "docs" / "package", None, python=Path("unused"))

    def test_one_free_space_figure_everywhere(self):
        # docs/patchers/pc-patcher.md, "Disk": 8.2 GB build peak + 0.57 tools + 2.9 game copy + 0.15 patcher.
        doc = (ROOT / "docs" / "patchers" / "pc-patcher.md").read_text(encoding="utf-8")
        self.assertIn("8.2 + 0.57 + 2.9 + 0.15 = 11.8, so **about 12 GB free**", doc)
        places = {
            "k2c/pcpatcher.py": r"Needs about (\d+) GB free",
            # The site says it on the Patcher page only; the home page links there.
            "apps/site/get.html": r"64-bit Windows\. .*?Needs about (\d+) GB of free disk space",
            "docs/user-guide-pc.md": r"Windows, 64-bit, and about (\d+) GB of free disk space",
        }
        for name, pattern in places.items():
            found = [value for value in re.findall(pattern, (ROOT / name).read_text(encoding="utf-8")) if value]
            self.assertEqual(set(found), {"12"}, name)
        guide = (ROOT / "docs" / "user-guide-pc.md").read_text(encoding="utf-8")
        self.assertIn("Free about 12 GB on the drive", guide)

    def test_the_version_line(self):
        from k2c import patcherapp, version
        self.assertEqual(pcpatcher.PATCHER_VERSION, patcherapp.VERSION_NAME)
        with self.assertRaises(SystemExit) as stopped, unittest.mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            pcpatcher.main(["--version"])
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"K2C Port Patcher {pcpatcher.PATCHER_VERSION} (patch {version.PATCH_VERSION}, "
                         f"co-op protocol {version.PROTOCOL_VERSION}, relay protocol {version.RELAY_PROTOCOL})")


#: A packaged program to try: K2C_PC_PACKAGE, else the folder the doc's command writes.
PACKAGED = Path(os.environ.get("K2C_PC_PACKAGE") or ROOT / "work" / "pc-patcher" / "package")
PACKAGED_PROGRAM = "K2C_Patcher_cli.exe" if os.name == "nt" else "k2c-patcher"
PACKAGED_WINDOW = "K2C_Patcher_gui.exe" if os.name == "nt" else "k2c-patcher-gui"


@unittest.skipUnless((PACKAGED / PACKAGED_PROGRAM).is_file(),
                     f"no packaged program in {PACKAGED} (python -m k2c pcpatcher package --out {PACKAGED})")
class PackagedSmokeTest(unittest.TestCase):
    """The packaged program starts with nothing of this checkout's Python and says its version."""

    def test_it_starts_and_says_its_version(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "K2C_"))}
        env["PATH"] = (os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32") if os.name == "nt"
                       else "/usr/bin:/bin")
        program = str(PACKAGED / PACKAGED_PROGRAM)
        answer = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=120, env=env,
                                cwd=str(PACKAGED.parent))
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertTrue(answer.stdout.startswith(f"K2C Port Patcher {pcpatcher.PATCHER_VERSION} "), answer.stdout)
        steps = subprocess.run([program, "source", "steps"], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(steps.returncode, 0, steps.stderr)
        self.assertIn("download_depot 701160 701162", steps.stdout)

    def test_the_window_walks_every_screen(self):
        window = PACKAGED / PACKAGED_WINDOW
        if not window.is_file():
            self.skipTest(f"no windowed program in {PACKAGED}")
        pictures = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(pictures, ignore_errors=True))
        ran = subprocess.run([str(window), "--self-test", str(pictures)], timeout=600)
        failed = pictures / "self-test-failed.txt"
        self.assertEqual(ran.returncode, 0, failed.read_text(encoding="utf-8") if failed.is_file() else "")
        self.assertTrue((pictures / "self-test.json").is_file())


if __name__ == "__main__":
    unittest.main()
