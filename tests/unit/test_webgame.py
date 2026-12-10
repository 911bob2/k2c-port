# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parts of the browser build's top level that need no game: output folder, keys, routing."""
import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import build as android_build
from k2c import webgame
from k2c.androidsdk import ToolError


class OutputFolderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def linked(self, text: bytes = b"framework", code: bytes = b"\0asm" + b"\1" * 5000):
        framework, wasm = self.root / "build.framework.js", self.root / "build.wasm"
        framework.write_bytes(text)
        wasm.write_bytes(code)
        return framework, wasm

    def test_code_gets_hashed_names_and_compressed_copies(self):
        out = self.root / "out"
        framework, wasm = self.linked()
        first = webgame.write_code(out, framework, wasm)
        self.assertRegex(first["wasm"], r"^code/k2c\.[0-9a-f]{16}\.wasm$")
        self.assertRegex(first["framework"], r"^code/k2c\.[0-9a-f]{16}\.framework\.js$")
        self.assertEqual(first["wasm_bytes"], wasm.stat().st_size)
        self.assertEqual(gzip.decompress((out / (first["wasm"] + ".gz")).read_bytes()), wasm.read_bytes())
        self.assertLess(first["sizes"]["wasm"]["gzip"], first["sizes"]["wasm"]["raw"])
        self.assertEqual(webgame.write_code(out, framework, wasm)["wasm"], first["wasm"], "same code, same names")

        framework, wasm = self.linked(code=b"\0asm" + b"\2" * 5000)
        second = webgame.write_code(out, framework, wasm)
        self.assertNotEqual(second["wasm"], first["wasm"])
        self.assertNotEqual(second["framework"], first["framework"], "the two files of a link share one tag")
        left = sorted(path.name for path in (out / "code").iterdir())
        self.assertTrue(all(name.startswith(Path(second["wasm"]).name.rsplit(".", 1)[0]) for name in left), left)

    def test_the_browser_file_needs_gzip_copies_only(self):
        out = self.root / "out"
        framework, wasm = self.linked()
        code = webgame.write_code(out, framework, wasm, brotli=False)
        self.assertNotIn("br", code["sizes"]["wasm"])
        self.assertTrue((out / (code["wasm"] + ".gz")).is_file())
        self.assertEqual(list((out / "code").glob("*.br")), [])

    def test_the_audio_encoder_can_be_named(self):
        import inspect
        from k2c import webaudio
        self.assertIsNone(inspect.signature(webgame.build_data).parameters["ffmpeg"].default)
        self.assertIsNone(inspect.signature(webaudio.export).parameters["ffmpeg"].default)
        self.assertIn("ffmpeg=ffmpeg", inspect.getsource(webgame.build_data))

    def test_page_files_are_the_repository_s_and_change_with_it(self):
        page, out = self.root / "page", self.root / "out"
        page.mkdir()
        for name in webgame.PAGE_FILES:
            (page / name).write_text(f"// {name}\n" * 50, encoding="utf-8")
        sizes = webgame.write_page(out, page)
        self.assertEqual(sorted(sizes), sorted(webgame.PAGE_FILES))
        for name in webgame.PAGE_FILES:
            self.assertEqual((out / name).read_bytes(), (page / name).read_bytes())
            self.assertEqual(gzip.decompress((out / (name + ".gz")).read_bytes()), (page / name).read_bytes())
        (page / "index.html").write_text("<!DOCTYPE html>changed", encoding="utf-8")
        later = os.stat(out / "index.html.gz").st_mtime + 5
        os.utime(page / "index.html", (later, later))
        webgame.write_page(out, page)
        os.utime(out / "index.html", (later, later))
        webgame.write_page(out, page)
        self.assertEqual(gzip.decompress((out / "index.html.gz").read_bytes()), b"<!DOCTYPE html>changed")
        (page / "k2c-saves.js").unlink()
        with self.assertRaises(ToolError):
            webgame.write_page(out, page)

    def test_description_and_first_load_size(self):
        out = self.root / "out"
        framework, wasm = self.linked()
        code = webgame.write_code(out, framework, wasm)
        page = self.root / "page"
        page.mkdir()
        for name in webgame.PAGE_FILES:
            (page / name).write_text("x" * 1000, encoding="utf-8")
        webgame.write_page(out, page)
        (out / "data").mkdir()
        (out / "data" / "pack.0123456789abcdef.json").write_text(json.dumps(
            {"format": 1, "piece": 262144, "parts": [{"name": "pack.0123456789abcdef.000.bin", "bytes": 4000}],
             "files": []}), encoding="utf-8")
        (out / "data" / "pack.0123456789abcdef.000.bin.gz").write_bytes(gzip.compress(b"p" * 4000))
        description = {"framework": code["framework"], "wasm": code["wasm"], "wasm_bytes": code["wasm_bytes"],
                       "pack": "data/pack.0123456789abcdef.json", "audio": None, "config": {}}
        target = webgame.write_description(out, description)
        written = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(written["format"], 1)
        self.assertEqual(written["wasm"], code["wasm"])
        sizes = webgame.first_load_bytes(out, description, "gzip")
        self.assertEqual(sizes["total"], sizes["page"] + sizes["code"] + sizes["pack"] + sizes["audio_list"])
        self.assertEqual(sizes["code"], code["sizes"]["wasm"]["gzip"] + code["sizes"]["framework"]["gzip"])
        self.assertGreater(webgame.first_load_bytes(out, description, "raw")["code"], sizes["code"])
        with self.assertRaises(ToolError):
            webgame.write_description(out, {**description, "pack": None})

        # A second pack (k2c-build.json "packs"): counted instead of the plain one when asked for.
        (out / "data" / "pack-astc.fedcba9876543210.json").write_text(json.dumps(
            {"format": 1, "piece": 262144, "parts": [{"name": "pack-astc.fedcba9876543210.000.bin", "bytes": 9000}],
             "files": []}), encoding="utf-8")
        (out / "data" / "pack-astc.fedcba9876543210.000.bin.gz").write_bytes(gzip.compress(bytes(range(256)) * 40))
        description["packs"] = {"astc": "data/pack-astc.fedcba9876543210.json"}
        written = json.loads(webgame.write_description(out, description).read_text(encoding="utf-8"))
        self.assertEqual(written["packs"], {"astc": "data/pack-astc.fedcba9876543210.json"})
        other = webgame.first_load_bytes(out, description, "gzip", "astc")
        self.assertEqual(other["code"], sizes["code"])
        self.assertEqual(other["pack"], (out / "data" / "pack-astc.fedcba9876543210.json").stat().st_size
                         + (out / "data" / "pack-astc.fedcba9876543210.000.bin.gz").stat().st_size)
        self.assertEqual(webgame.first_load_bytes(out, description, "gzip")["pack"], sizes["pack"], "plain by default")


class AstcPackTest(unittest.TestCase):
    """The second pack from a made-up converted tree (k2c.webtextures does the conversion)."""

    def test_the_astc_pack_holds_the_converted_files_and_the_rest_unchanged(self):
        import importlib.util
        if not all(importlib.util.find_spec(name) for name in ("astc_encoder", "PIL", "UnityPy", "lz4")):
            self.skipTest("astc-encoder-py, pillow, UnityPy or lz4 is not installed in this Python")
        from k2c import unitytypes, webpack
        from tests.unit.test_sfile import build_file
        from tests.unit.test_webtextures import VERSION, noise, pixel_art, texture
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tree, work, data_out = tmp / "tree", tmp / "work", tmp / "out" / "data"
            tree.mkdir()
            work.mkdir()
            assets = build_file([
                (1, 28, unitytypes.encode(28, VERSION, texture("atlas", 256, 256, pixel_art(256, 256)))),
                (2, 28, unitytypes.encode(28, VERSION, texture("noise", 128, 128, noise(128, 128)))),
            ])
            (tree / "sharedassets0.assets").write_bytes(assets)
            (tree / "boot.config").write_bytes(b"a=b\n")
            files = sorted((p.relative_to(tree).as_posix(), p) for p in tree.rglob("*") if p.is_file())
            said = []
            entry = webgame.write_astc_pack(tree, files, data_out, work, jobs=2, say=said.append)
            self.assertRegex(entry["pack"], r"^data/pack-astc\.[0-9a-f]{16}\.json$")
            self.assertEqual(entry["colour_space"], "gamma", "no globalgamemanagers here: gamma, with a note")
            self.assertTrue(any("colour space not read" in line for line in said), said)
            self.assertEqual((entry["textures"]["converted"], entry["textures"]["rejected"]), (1, 1))
            self.assertEqual(entry["textures"]["pixel_bytes_after"], 256 * 256 + 128 * 128 * 4)
            reader = webpack.PackReader(data_out / Path(entry["pack"]).name)
            self.assertEqual(reader.read("boot.config"), b"a=b\n")
            from k2c.sfile import SerializedFile
            packed = SerializedFile(reader.read("sharedassets0.assets"), "sharedassets0.assets")
            formats = [unitytypes.decode(28, VERSION, packed.object_bytes(e))["m_TextureFormat"] for e in packed.objects]
            self.assertEqual(formats, [48, 4])
            self.assertFalse((work / "tree-astc").exists(), "the converted files are removed after packing")
            self.assertEqual(len(list((work / "astc-cache").glob("*.astc"))), 2)
            report = json.loads((work / "astc.json").read_text(encoding="utf-8"))
            self.assertEqual(report["rejected_textures"][0]["name"], "noise")
            again = webgame.write_astc_pack(tree, files, data_out, work, jobs=2, say=said.append)
            self.assertEqual(again["pack"], entry["pack"], "same input, same pack")


class KeysTest(unittest.TestCase):
    def test_replacements_merge_and_refuse_a_clash(self):
        merged = webgame.merge_replacements({"a": {1: b"x"}}, None, {"a": {2: b"y"}, "b": {1: b"z"}})
        self.assertEqual(merged, {"a": {1: b"x", 2: b"y"}, "b": {1: b"z"}})
        with self.assertRaises(ToolError):
            webgame.merge_replacements({"a": {1: b"x"}}, {"a": {1: b"y"}})

    def test_data_key_follows_the_data_the_metadata_and_the_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, metadata = Path(tmp) / "Data", Path(tmp) / "global-metadata.dat"
            (data / "Managed").mkdir(parents=True)
            (data / "level0").write_bytes(b"level")
            (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"code")
            metadata.write_bytes(b"metadata")
            first = webgame.data_key(data, metadata, "a")
            self.assertEqual(first, webgame.data_key(data, metadata, "a"))
            self.assertNotEqual(first, webgame.data_key(data, metadata, "b"))
            (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"other code")
            self.assertEqual(first, webgame.data_key(data, metadata, "a"), "bytecode reaches the data only as metadata")
            metadata.write_bytes(b"metadata 2")
            second = webgame.data_key(data, metadata, "a")
            self.assertNotEqual(first, second)
            (data / "level0").write_bytes(b"level!")
            self.assertNotEqual(second, webgame.data_key(data, metadata, "a"))


class JobsTest(unittest.TestCase):
    def test_compile_jobs_follow_processor_and_memory(self):
        self.assertEqual(webgame.compile_jobs(cores=24), 12)
        self.assertEqual(webgame.compile_jobs(cores=8), 8)
        self.assertEqual(webgame.compile_jobs(cores=1), 2)
        self.assertEqual(webgame.compile_jobs(cores=24, free_bytes=3 * 2**30), 4)
        self.assertEqual(webgame.compile_jobs(cores=24, free_bytes=2**29), 2)


class RoutingTest(unittest.TestCase):
    def test_target_web_hands_the_other_options_to_the_browser_build(self):
        with mock.patch.object(webgame, "main", return_value=7) as called:
            self.assertEqual(android_build.main(["--target", "web", "--relay", "ws://127.0.0.1:1", "--opt", "O3"]), 7)
        called.assert_called_once_with(["--relay", "ws://127.0.0.1:1", "--opt", "O3"])

    def test_browser_options_are_parsed(self):
        with mock.patch.object(webgame, "ensure_python_packages"), \
                mock.patch.object(webgame, "build", return_value={}) as called:
            self.assertEqual(webgame.main(["--relay", "wss://relay.example", "--jobs", "4", "--wait-minutes", "30"]), 0)
        arguments = called.call_args
        self.assertEqual(arguments.args[5], "wss://relay.example")
        self.assertEqual(arguments.args[7], 4)
        self.assertEqual(arguments.kwargs["wait_minutes"], 30.0)
        self.assertTrue(arguments.kwargs["astc"], "the ASTC pack is built unless left out")
        with mock.patch.object(webgame, "ensure_python_packages"), \
                mock.patch.object(webgame, "build", return_value={}) as called:
            self.assertEqual(webgame.main(["--no-astc"]), 0)
        self.assertFalse(called.call_args.kwargs["astc"])
        with mock.patch.object(webgame, "ensure_python_packages"), \
                mock.patch.object(webgame, "build", side_effect=ToolError("no game")):
            self.assertEqual(webgame.main([]), 1)


if __name__ == "__main__":
    unittest.main()
