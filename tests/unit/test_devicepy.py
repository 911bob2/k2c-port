# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python for Android (k2c/devicepy.py): commands, bundle layout and stand-ins. No network, no NDK."""
import importlib.util
import io
import json
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import devicepy
from k2c.androidsdk import ToolError


class Downloads(unittest.TestCase):
    def test_every_download_is_pinned_and_named(self):
        names = set()
        for key, item in devicepy.DOWNLOADS.items():
            self.assertTrue(item.url.startswith("https://"), key)
            self.assertRegex(item.sha256, r"^[0-9a-f]{64}$", key)
            self.assertTrue(item.licence, key)
            names.add(item.name)
        self.assertEqual(len(names), len(devicepy.DOWNLOADS))

    def test_python_exists_for_both_abis_in_the_same_version(self):
        for abi, (_triple, arch) in devicepy.ABIS.items():
            self.assertIn(f"python-{devicepy.PYTHON_VERSION}-{arch}-linux-android", devicepy.DOWNLOADS[f"python-{arch}"].name)

    def test_a_wrong_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "dl").mkdir()
            (home / "dl" / devicepy.DOWNLOADS["attrs"].name).write_bytes(b"not the wheel")
            with self.assertRaises(ToolError) as caught:
                devicepy.fetch(["attrs"], home, say=lambda *_: None)
            self.assertIn("SHA-256", str(caught.exception))


class Commands(unittest.TestCase):
    PREFIX = Path("/p/prefix")

    def command(self, abi="arm64-v8a", **kwargs):
        return devicepy.compile_command(Path("/ndk/bin/clang"), abi, self.PREFIX, [Path("a.c")], Path("out.so"), **kwargs)

    def test_extension_is_a_shared_library_against_libpython(self):
        cmd = self.command()
        self.assertIn(f"--target=aarch64-linux-android{devicepy.API_LEVEL}", cmd)
        self.assertIn("-shared", cmd)
        self.assertIn("-lpython3.14", cmd)
        self.assertIn(f"-I{devicepy.python_include(self.PREFIX)}", cmd)
        self.assertIn("-Wl,-z,max-page-size=16384", cmd)
        self.assertNotIn("-pie", cmd)
        self.assertEqual(cmd[-2:], ["-o", "out.so"])

    def test_x86_64_target(self):
        self.assertIn(f"--target=x86_64-linux-android{devicepy.API_LEVEL}", self.command("x86_64"))

    def test_cxx_gets_its_standard_and_a_private_runtime(self):
        cmd = self.command(cxx_standard="c++20")
        self.assertIn("-std=c++20", cmd)
        self.assertIn("-static-libstdc++", cmd)
        self.assertNotIn("-static-libstdc++", self.command())

    def test_launcher_is_a_program_that_finds_libpython_beside_it(self):
        cmd = self.command(shared=False)
        self.assertIn("-pie", cmd)
        self.assertNotIn("-shared", cmd)
        self.assertIn("-Wl,-rpath,$ORIGIN:$ORIGIN/../lib", cmd)

    def test_extension_file_names(self):
        block = next(e for e in devicepy.EXTENSIONS if e.module == "lz4.block._block")
        self.assertEqual(devicepy.extension_file(block, "x86_64"), "lz4/block/_block.cpython-314-x86_64-linux-android.so")
        self.assertEqual(devicepy.extension_file(block, "arm64-v8a"),
                         "lz4/block/_block.cpython-314-aarch64-linux-android.so")

    def test_sources_of_a_folder_leave_out_the_excluded_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp)
            (package / "src" / "inner").mkdir(parents=True)
            for name in ("src/pylink.cpp", "src/inner/bcn.cpp", "src/inner/Texture2DDecoder.cpp", "src/inner/bcn.h"):
                (package / name).write_text("", encoding="utf-8")
            extension = devicepy.Extension("m", "texture2ddecoder", ("src",), exclude=("Texture2DDecoder.cpp",))
            found = [p.relative_to(package).as_posix() for p in devicepy.extension_sources(extension, package)]
            self.assertEqual(found, ["src/inner/bcn.cpp", "src/pylink.cpp"])

    def test_run_line_and_script(self):
        self.assertEqual(devicepy.run_line("/data/x", "-m k2c.nativebuild --help"), "sh /data/x/run -m k2c.nativebuild --help")
        self.assertNotIn("\r", devicepy.RUN_SCRIPT)
        for needed in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH", "TMPDIR", 'exec "$root/bin/python3"'):
            self.assertIn(needed, devicepy.RUN_SCRIPT)


class Shims(unittest.TestCase):
    def load(self, folder: Path, relative: str, name: str):
        spec = importlib.util.spec_from_file_location(name, folder / relative)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_stand_ins_import_but_refuse_to_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            self.assertEqual(devicepy.write_shims(site), sorted(devicepy.SHIMS))
            brotli = self.load(site, "brotli.py", "k2c_test_brotli")
            compress = brotli.compress                      # attribute access at import time is harmless
            with self.assertRaises(RuntimeError) as caught:
                brotli.decompress(b"")
            self.assertIn("brotli", str(caught.exception))
            with self.assertRaises(RuntimeError):
                compress(b"")
            with self.assertRaises(AttributeError):
                brotli.__wrapped__                         # dunder lookups (inspect, doctest) get a clean no

    def test_pillow_is_the_real_one_with_its_core_module(self):
        # The browser target's ASTC check measures with Pillow: no stand-in may shadow it.
        self.assertFalse([name for name in devicepy.SHIMS if name.startswith("PIL/")])
        core = next(extension for extension in devicepy.EXTENSIONS if extension.module == "PIL._imaging")
        self.assertIn("src/_imaging.c", core.sources)
        self.assertIn("src/libImaging/Mode.c", core.sources)        # setup.py links it in as a library
        self.assertIn('-DPILLOW_VERSION="13.0.0"', core.flags)
        self.assertIn(("pillow", "sdist", ("src/PIL",)), devicepy.PURE_PACKAGES)
        self.assertEqual(devicepy.SOURCE_DIRS["pillow"], "pillow-13.0.0")

    def test_the_processor_stand_in_names_what_every_device_of_the_abi_can_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            devicepy.write_shims(site)
            sys.path.insert(0, str(site))
            self.addCleanup(sys.path.remove, str(site))
            for name in ("archspec", "archspec.cpu"):
                sys.modules.pop(name, None)
            self.addCleanup(lambda: [sys.modules.pop(name, None) for name in ("archspec", "archspec.cpu")])
            import archspec.cpu
            host = archspec.cpu.host()
            self.assertTrue(host.family)
            if host.family in ("x86_64", "AMD64"):
                self.assertIn("sse4_1", host.features)

    def test_the_astc_encoder_is_built_once_per_abi_for_its_instruction_set(self):
        astc = [extension for extension in devicepy.EXTENSIONS if extension.abis]
        self.assertEqual(sorted(abi for extension in astc for abi in extension.abis), ["arm64-v8a", "x86_64"])
        self.assertIn("astc_encoder", devicepy.DOWNLOADS)
        self.assertIn("astc_encoder", devicepy.SOURCE_DIRS)


class Unpacking(unittest.TestCase):
    def tar(self, entries) -> Path:
        handle = tempfile.NamedTemporaryFile(suffix=".tar", delete=False)
        handle.close()
        with tarfile.open(handle.name, "w") as tar:
            for info, data in entries:
                tar.addfile(info, io.BytesIO(data) if data is not None else None)
        self.addCleanup(Path(handle.name).unlink)
        return Path(handle.name)

    @staticmethod
    def member(name, size=0, kind=tarfile.REGTYPE, link=""):
        info = tarfile.TarInfo(name)
        info.size, info.type, info.linkname = size, kind, link
        return info

    def test_links_become_copies_and_only_the_prefix_is_taken(self):
        archive = self.tar([
            (self.member("./prefix/lib/libx_python.so", 3), b"abc"),
            (self.member("./prefix/lib/libx.so", kind=tarfile.SYMTYPE, link="libx_python.so"), None),
            (self.member("./testbed/readme", 2), b"no"),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            devicepy._extract_tar(archive, Path(tmp), "prefix/")
            self.assertEqual((Path(tmp) / "prefix/lib/libx.so").read_bytes(), b"abc")
            self.assertFalse((Path(tmp) / "testbed").exists())

    def test_a_path_outside_the_target_is_refused(self):
        archive = self.tar([(self.member("prefix/../../evil", 1), b"x")])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ToolError):
                devicepy._extract_tar(archive, Path(tmp) / "out")


class Bundle(unittest.TestCase):
    def test_stdlib_filter(self):
        self.assertTrue(devicepy.stdlib_skipped(Path("test/test_os.py")))
        self.assertTrue(devicepy.stdlib_skipped(Path("config-3.14-x86_64-linux-android/Makefile")))
        self.assertTrue(devicepy.stdlib_skipped(Path("json/__init__.pyc")))
        self.assertFalse(devicepy.stdlib_skipped(Path("json/__init__.py")))
        self.assertFalse(devicepy.stdlib_skipped(Path("lib-dynload/_struct.cpython-314-x86_64-linux-android.so")))

    def test_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            prefix, sources, built = home / "prefix", home / "src", home / "out" / "x86_64"
            for name, data in (("lib/libpython3.14.so", b"py"), ("lib/libssl_python.so", b"ssl"), ("lib/libssl.so", b"ssl"),
                               ("lib/python3.14/os.py", b"# os"), ("lib/python3.14/test/test_os.py", b"# test"),
                               ("lib/python3.14/lib-dynload/_struct.so", b"so")):
                (prefix / name).parent.mkdir(parents=True, exist_ok=True)
                (prefix / name).write_bytes(data)
            for key, _kind, names in (p for p in devicepy.PURE_PACKAGES if p[1] == "sdist"):
                for name in names:
                    folder = sources / devicepy.SOURCE_DIRS[key] / name
                    folder.mkdir(parents=True)
                    (folder / "__init__.py").write_text("", encoding="utf-8")
                    (folder / "native.c").write_text("", encoding="utf-8")
            (home / "dl").mkdir()
            for key, _kind, names in (p for p in devicepy.PURE_PACKAGES if p[1] == "wheel"):
                with zipfile.ZipFile(home / "dl" / devicepy.DOWNLOADS[key].name, "w") as wheel:
                    for name in names:
                        wheel.writestr(f"{name}/__init__.py", "")
                    wheel.writestr(f"{names[0]}-1.dist-info/METADATA", "")
            (built / "site" / "lz4" / "block").mkdir(parents=True)
            (built / "python3").write_bytes(b"elf")
            (built / "site" / "lz4" / "block" / "_block.so").write_bytes(b"so")
            out = home / "bundle"
            with mock.patch.object(devicepy, "unpack", return_value=(prefix, sources)):
                sizes = devicepy.bundle("x86_64", out, home, with_k2c=False, say=lambda *_: None)
            files = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
            for expected in ("bin/python3", "run", "bundle.json", "lib/libpython3.14.so", "lib/libssl_python.so",
                             "lib/python3.14/os.py", "lib/python3.14/lib-dynload/_struct.so",
                             "site/UnityPy/__init__.py", "site/attrs/__init__.py", "site/fsspec/__init__.py",
                             "site/lz4/block/_block.so", "site/PIL/__init__.py", "site/brotli.py"):
                self.assertIn(expected, files)
            self.assertFalse([name for name in files if name.startswith("site/src/")])   # Pillow's src/PIL -> PIL
            self.assertNotIn("lib/libssl.so", files)                     # the duplicate of libssl_python.so
            self.assertNotIn("lib/python3.14/test/test_os.py", files)
            self.assertFalse([name for name in files if name.endswith(".c") or "dist-info" in name])
            self.assertFalse(any(name.startswith("app/") for name in files))
            self.assertEqual(json.loads((out / "bundle.json").read_text(encoding="utf-8"))["bytes"], sizes)

    def test_bundle_before_build_says_what_to_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(devicepy, "unpack", return_value=(home / "prefix", home / "src")):
                with self.assertRaises(ToolError) as caught:
                    devicepy.bundle("x86_64", home / "bundle", home, say=lambda *_: None)
            self.assertIn("devicepy build", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
