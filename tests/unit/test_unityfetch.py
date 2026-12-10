# SPDX-License-Identifier: AGPL-3.0-or-later
"""k2c.unityfetch against a made-up installer in Unity's installer format (no Unity files)."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import lzma
import os
import struct
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from k2c import unityfetch as uf

DATA = "Editor/Data/"
DEPLOY = DATA + "il2cpp/build/deploy/"
PLAYER = DATA + "PlaybackEngines/AndroidPlayer/"


def _piece(data: bytes) -> bytes:
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}]
    packer = lzma.LZMACompressor(lzma.FORMAT_RAW, filters=filters)
    body = packer.compress(data) + packer.flush()
    return bytes([93]) + struct.pack("<I", 1 << 16) + body


def _item(data: bytes, piece: int = 4096, packed: bool = True) -> bytes:
    if not packed:
        return struct.pack("<Q", len(data)) + data
    out = b""
    for start in range(0, len(data), piece):
        one = _piece(data[start:start + piece])
        out += len(one).to_bytes(3, "little") + one
    out += b"\0\0\0"
    return struct.pack("<Q", len(out) | uf.PACKED) + out


class Script:
    """Builds the string and entry tables the way the real installers hold them."""

    def __init__(self):
        self.strings = b"\0\0"
        self.entries = []

    def text(self, *parts) -> int:
        offset = len(self.strings) // 2
        for part in parts:
            if isinstance(part, int):   # a variable
                self.strings += struct.pack("<HH", 3, (part & 0x7F) | ((part & 0x3F80) << 1) | 0x8080)
            else:
                self.strings += part.encode("utf-16-le")
        self.strings += b"\0\0"
        return offset

    def add(self, which: int, *parameters) -> None:
        self.entries.append(struct.pack("<9I", which, *(list(parameters) + [0] * (8 - len(parameters)))))

    def set_out(self, *parts) -> None:
        self.add(uf.OP_CREATE_DIR, self.text(*parts), 1)

    def file(self, name, offset: int) -> None:
        parts = name if isinstance(name, tuple) else (name,)
        self.add(uf.OP_EXTRACT_FILE, 0, self.text(*parts), offset & 0xFFFFFFFF, offset >> 32)


def build_installer(tree: dict[str, bytes], stored=(), stub: int = 1536, extra_entries=None) -> bytes:
    """An installer holding ``tree`` (path -> content), written folder by folder like ``File /r``."""
    script, data, placed = Script(), b"", {}
    script.add(uf.OP_ASSIGN_VAR, 95, script.text("\\Editor\\Data"))
    script.file((26, "\\helper.dll"), 0)            # goes to a temporary folder: never ours
    data += _item(b"helper")
    for folder in sorted({path.rsplit("/", 1)[0] for path in tree}):
        script.set_out(uf.VAR_INSTDIR, "\\" + folder.replace("/", "\\"))
        script.add(uf.OP_ASSIGN_VAR, 31, script.text(uf.VAR_OUTDIR))
        for path in sorted(tree):
            if path.rsplit("/", 1)[0] != folder:
                continue
            content = tree[path]
            if content not in placed:               # equal files share one item, as in the real thing
                placed[content] = len(data)
                data += _item(content, packed=path not in stored)
            script.file(path.rsplit("/", 1)[1], placed[content])
    if extra_entries:
        extra_entries(script)
    entries = b"".join(script.entries)
    header = bytearray(300)
    struct.pack_into("<I", header, 0, 0x80)
    blocks = [(0, 0), (0, 0), (300, len(script.entries)), (300 + len(entries), 0),
              (300 + len(entries) + len(script.strings), 1), (0, 0), (0, 0), (0, 0)]
    for index, (offset, count) in enumerate(blocks):
        struct.pack_into("<II", header, 4 + 8 * index, offset, count)
    header = bytes(header) + entries + script.strings + b"\0" * 64
    packed_header = _item(header)
    following = uf.FIRST_HEADER + len(packed_header) + len(data) + 4
    first = struct.pack("<I", 0x70) + uf.SIGNATURE + struct.pack("<IQI", len(header), following, 0)
    return b"MZ" + b"\x90" * (stub - 2) + first + packed_header + data + b"CRC!" + b"signature" * 40


def sample_tree() -> dict[str, bytes]:
    noise = hashlib.sha256(b"seed").digest() * 700   # 22 KiB, several pieces
    return {
        DEPLOY + "il2cpp.dll": b"managed tool " * 900,
        DEPLOY + "il2cpp.exe": b"windows program",
        DEPLOY + "il2cpp.pdb": b"debug file" * 5000,
        DEPLOY + "coreclr.dll": b"windows runtime",
        DEPLOY + "il2cpp.runtimeconfig.json": b"{}",
        DEPLOY + "bee_backend/win-x64/bee_backend.exe": b"desktop build driver",
        DATA + "il2cpp/libil2cpp/vm/Runtime.cpp": noise,
        DATA + "il2cpp/libil2cpp/vm/Copy.cpp": noise,     # same content, shares an item
        DATA + "il2cpp/external/zlib/zlib.h": b"header",
        DATA + "il2cpp/il2cpp_root": b"",                 # the marker the tools walk up to: an empty file
        DATA + "il2cpp/LinkerDescriptors/Default/mscorlib.xml": b"<linker/>",
        DATA + "MonoBleedingEdge/lib/mono/unityaot-linux/mscorlib.dll": b"class library" * 3000,
        DATA + "MonoBleedingEdge/lib/mono/unityjit-win32/mscorlib.dll": b"another class library",
        DATA + "Resources/big.bin": os.urandom(300_000),  # unwanted and large: must not be downloaded
    }


WANTED = {
    DEPLOY + "il2cpp.dll", DEPLOY + "il2cpp.runtimeconfig.json",
    DATA + "il2cpp/libil2cpp/vm/Runtime.cpp", DATA + "il2cpp/libil2cpp/vm/Copy.cpp",
    DATA + "il2cpp/external/zlib/zlib.h", DATA + "MonoBleedingEdge/lib/mono/unityaot-linux/mscorlib.dll",
    DATA + "il2cpp/il2cpp_root", DATA + "il2cpp/LinkerDescriptors/Default/mscorlib.xml",
}


def manifest_for(tree: dict[str, bytes]) -> dict:
    files = {path: {"component": "editor", "size": len(tree[path]), "sha256": hashlib.sha256(tree[path]).hexdigest()}
             for path in WANTED}
    return {"unity": uf.VERSION, "files": files}


class Server:
    """A local server that answers HEAD and byte-range GET for one blob, whatever the path."""

    def __init__(self, blob: bytes):
        self.blob, self.served, self.ranges, self.drop_after = blob, 0, [], None
        self.drop_from, self.drop_always = 0, False
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.blob)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", '"test"')
                self.end_headers()

            def do_GET(self):
                start, end = (int(x) for x in self.headers["Range"].split("=")[1].split("-"))
                outer.ranges.append((start, end))
                body = outer.blob[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(outer.blob)}")
                self.end_headers()
                if outer.drop_after is not None and start >= outer.drop_from and len(body) > outer.drop_after:
                    cut = outer.drop_after
                    if not outer.drop_always:
                        outer.drop_after = None
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    outer.served += cut
                    self.close_connection = True
                    self.connection.close()
                    return
                self.wfile.write(body)
                outer.served += len(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def quiet_fetch(**arguments) -> tuple[dict, list[str]]:
    lines = []
    report = uf.fetch(say=lambda text, flush=False: lines.append(text), **arguments)
    return report, lines


class Rules(unittest.TestCase):
    def test_what_is_wanted(self):
        rule_set = uf.rules(("arm64-v8a",))
        want = lambda path: uf.wanted_component(path, rule_set)
        self.assertEqual(want(DEPLOY + "il2cpp.dll"), "editor")
        self.assertEqual(want(DEPLOY + "il2cpp.deps.json"), "editor")
        for name in ("il2cpp.exe", "Unity.IL2CPP.pdb", "Bee.BinLog.xml", "coreclr.dll", "bee_backend/win-x64/bee_backend.exe"):
            self.assertIsNone(want(DEPLOY + name), name)
        self.assertEqual(want(DATA + "il2cpp/libil2cpp/os/Posix/File.cpp"), "editor")
        # the small files around the tool folder: without the marker UnityLinker stops at once
        for name in ("il2cpp_root", "il2cpp_default_extra_types.txt", "LinkerDescriptors/Default/mono/mscorlib.xml",
                     "libmono/config/config.h"):
            self.assertEqual(want(DATA + "il2cpp/" + name), "editor", name)
        self.assertIsNone(want(DATA + "il2cpp/build/bee_backend.exe"))
        self.assertEqual(want(DATA + "MonoBleedingEdge/lib/mono/unityaot-linux/Facades/System.Runtime.dll"), "editor")
        self.assertIsNone(want(DATA + "MonoBleedingEdge/lib/mono/unityjit-win32/mscorlib.dll"))
        release = PLAYER + "Variations/il2cpp/Release/"
        self.assertEqual(want(release + "Libs/arm64-v8a/libunity.so"), "android")
        self.assertIsNone(want(release + "Libs/x86_64/libunity.so"))
        self.assertIsNone(want(release + "StaticLibs/arm64-v8a/libunityruntime.a"))
        self.assertIsNone(want(PLAYER + "Variations/il2cpp/Release_ThinLTO/Libs/arm64-v8a/libunity.so"))
        self.assertEqual(want(PLAYER + "Data/Resources/unity default resources"), "android")
        self.assertEqual(want(PLAYER + "Variations/il2cpp/Managed/UnityEngine.dll"), "android")


class TableOfContents(unittest.TestCase):
    def setUp(self):
        self.tree = sample_tree()
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-uf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.file = self.folder / "UnitySetup64.exe"
        self.file.write_bytes(build_installer(self.tree, stored={DATA + "il2cpp/external/zlib/zlib.h"}))

    def test_paths_and_shared_items(self):
        installer = uf.Installer.read(uf.FileSource(self.file))
        paths = {member.path: member.offset for member in installer.members}
        self.assertEqual(set(paths), set(self.tree))          # the temporary-folder file is not listed
        self.assertEqual(paths[DATA + "il2cpp/libil2cpp/vm/Runtime.cpp"], paths[DATA + "il2cpp/libil2cpp/vm/Copy.cpp"])
        self.assertEqual(installer.offsets[0], 0)
        self.assertEqual(sum(installer.extent(offset) for offset in installer.offsets),
                         installer.data_end - installer.data_base)

    def test_offsets_above_four_gigabytes(self):
        def more(script):
            script.set_out(uf.VAR_INSTDIR, "\\Editor\\Data\\Far")
            script.file("far.bin", (3 << 32) + 5)
        self.file.write_bytes(build_installer(self.tree, extra_entries=more))
        installer = uf.Installer.read(uf.FileSource(self.file))
        self.assertEqual({m.path: m.offset for m in installer.members}[DATA + "Far/far.bin"], (3 << 32) + 5)

    def test_a_file_that_is_not_an_installer(self):
        self.file.write_bytes(b"MZ" + os.urandom(5000))
        with self.assertRaisesRegex(uf.FetchError, "not one of Unity's Windows installers"):
            uf.Installer.read(uf.FileSource(self.file))

    def test_a_piece_asking_for_absurd_memory_is_refused(self):
        with self.assertRaisesRegex(uf.FetchError, "no real installer"):
            uf._lzma_piece(bytes([93]) + struct.pack("<I", 1 << 30) + b"\0" * 16)

    def test_from_a_file_on_disk(self):
        out = self.folder / "out"
        report, lines = quiet_fetch(out=out, manifest=manifest_for(self.tree), installers={"editor": self.file},
                                    components=("editor",))
        for path in WANTED:
            self.assertEqual((out / path).read_bytes(), self.tree[path], path)
        self.assertEqual({p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}, WANTED)
        self.assertEqual(report["components"]["editor"]["written"], len(WANTED))
        self.assertFalse((out / ".partial").exists())
        self.assertTrue(lines and all(line.startswith("@progress ") for line in lines))
        done, total = (int(x) for x in lines[-1].split()[1:3])
        self.assertEqual(done, total)

    def test_without_a_manifest_the_rules_choose(self):
        out = self.folder / "out"
        quiet_fetch(out=out, installers={"editor": self.file}, components=("editor",))
        self.assertEqual({p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}, WANTED)

    def test_a_wrong_file_is_refused_and_not_kept(self):
        manifest = manifest_for(self.tree)
        manifest["files"][DEPLOY + "il2cpp.dll"]["sha256"] = "0" * 64
        out = self.folder / "out"
        with self.assertRaisesRegex(uf.FetchError, "il2cpp.dll from Unity's server is not the file"):
            quiet_fetch(out=out, manifest=manifest, installers={"editor": self.file}, components=("editor",))
        self.assertFalse((out / DEPLOY / "il2cpp.dll").exists())

    def test_a_manifest_file_the_installer_lacks(self):
        manifest = manifest_for(self.tree)
        manifest["files"][DEPLOY + "missing.dll"] = {"component": "editor", "size": 1, "sha256": "0" * 64}
        with self.assertRaisesRegex(uf.FetchError, "has no .*missing.dll"):
            quiet_fetch(out=self.folder / "out", manifest=manifest, installers={"editor": self.file},
                        components=("editor",))


class OverHttp(unittest.TestCase):
    def setUp(self):
        self.tree = sample_tree()
        self.blob = build_installer(self.tree)
        self.server = Server(self.blob)
        self.addCleanup(self.server.close)
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-uf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.arguments = dict(out=self.folder / "out", manifest=manifest_for(self.tree),
                              base_url=self.server.url, components=("editor",))

    def check(self):
        for path in WANTED:
            self.assertEqual((self.folder / "out" / path).read_bytes(), self.tree[path], path)

    def test_only_the_wanted_ranges_are_read(self):
        with mock.patch.object(uf, "MAX_GAP", 1 << 16), mock.patch.object(uf, "HEAD_STEP", 4096):
            report, _ = quiet_fetch(**self.arguments)
        self.check()
        self.assertLess(self.server.served, len(self.blob) - 250_000)   # the large unwanted file stayed
        self.assertEqual(report["components"]["editor"]["bytes_downloaded"], self.server.served)

    def test_a_second_run_reads_only_the_table_of_contents(self):
        quiet_fetch(**self.arguments)
        self.server.ranges.clear()
        report, _ = quiet_fetch(**self.arguments)
        self.assertEqual(report["components"]["editor"]["kept"], len(WANTED))
        self.assertEqual(report["components"]["editor"]["written"], 0)
        self.assertEqual([start for start, _ in self.server.ranges], [0])

    def test_a_dropped_connection_is_resumed_at_the_first_missing_file(self):
        self.server.drop_after, self.server.drop_from = 3000, 1   # cut the first data request short
        with mock.patch.object(uf, "MAX_GAP", 1 << 30), mock.patch.object(uf.time, "sleep", lambda seconds: None):
            quiet_fetch(**self.arguments)
        self.check()
        data = [start for start, _ in self.server.ranges if start]
        self.assertEqual(len(data), 2)           # the cut request and its continuation
        self.assertGreater(data[1], data[0])     # it went on from the first missing file

    def test_a_cut_while_reading_the_contents_is_repeated(self):
        self.server.drop_after = 100             # the very first request is cut
        with mock.patch.object(uf.time, "sleep", lambda seconds: None):
            quiet_fetch(**self.arguments)
        self.check()

    def test_a_server_that_keeps_failing_gives_a_plain_error(self):
        quiet_fetch(**self.arguments)
        (self.folder / "out" / DEPLOY / "il2cpp.dll").unlink()
        self.server.drop_after, self.server.drop_from, self.server.drop_always = 10, 1, True
        with mock.patch.object(uf.time, "sleep", lambda seconds: None):
            with self.assertRaisesRegex(uf.FetchError, "could not get .*il2cpp.dll after 6 tries"):
                quiet_fetch(**self.arguments)

    def test_a_missing_file_is_fetched_again(self):
        quiet_fetch(**self.arguments)
        (self.folder / "out" / DEPLOY / "il2cpp.dll").write_bytes(b"damaged")
        report, _ = quiet_fetch(**self.arguments)
        self.check()
        self.assertEqual(report["components"]["editor"]["written"], 1)

    def test_a_server_without_ranges_is_refused(self):
        class NoRanges(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", "10")
                self.end_headers()
        httpd = http.server.HTTPServer(("127.0.0.1", 0), NoRanges)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
        with self.assertRaisesRegex(uf.FetchError, "does not offer byte ranges"):
            uf.HttpSource(f"http://127.0.0.1:{httpd.server_address[1]}/x.exe")


class FromAFolder(unittest.TestCase):
    def setUp(self):
        self.tree = sample_tree()
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-uf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.install = self.folder / "Unity"
        for path, content in self.tree.items():
            (self.install / path).parent.mkdir(parents=True, exist_ok=True)
            (self.install / path).write_bytes(content)

    def test_manifest_then_copy(self):
        manifest = uf.make_manifest(self.install, uf.rules())
        self.assertEqual(set(manifest["files"]), WANTED)
        self.assertNotIn(b"managed tool", json.dumps(manifest).encode())   # sums only, no content
        out = self.folder / "out"
        for root in (self.install, self.install / "Editor", self.install / "Editor" / "Data"):
            quiet_fetch(out=out, manifest=manifest, installed=root)
            self.assertEqual({p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}, WANTED)

    def test_another_version_is_refused(self):
        manifest = uf.make_manifest(self.install, uf.rules())
        (self.install / DEPLOY / "il2cpp.dll").write_bytes(b"from another Unity")
        with self.assertRaisesRegex(uf.FetchError, "is not the file this tool expects"):
            quiet_fetch(out=self.folder / "out", manifest=manifest, installed=self.install)

    def test_a_manifest_for_another_unity(self):
        path = self.folder / "m.json"
        path.write_text(json.dumps({"unity": "2022.3.1f1", "files": {}}), encoding="utf-8")
        with self.assertRaisesRegex(uf.FetchError, "is for Unity 2022"):
            uf.load_manifest(path)


class CommandLine(unittest.TestCase):
    def test_list_and_plan(self):
        tree = sample_tree()
        with tempfile.TemporaryDirectory(prefix="k2c-uf-") as folder:
            file = Path(folder) / "UnitySetup64.exe"
            file.write_bytes(build_installer(tree))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(uf.main(["list", "editor", "--editor-installer", str(file)]), 0)
            self.assertEqual(len(out.getvalue().splitlines()), len(tree))
            self.assertIn(DEPLOY + "il2cpp.dll", out.getvalue())


class TrackedManifest(unittest.TestCase):
    """The list of expected files that is kept in the repository: names, sizes and sums, no content."""

    def setUp(self):
        self.path = uf.DEFAULT_MANIFEST
        self.manifest = uf.load_manifest(self.path)

    def test_it_is_tracked_beside_the_module_and_is_for_this_unity(self):
        self.assertEqual(self.path.parent, Path(uf.__file__).resolve().parent / "data")
        self.assertEqual(self.path.name, f"unity-manifest-{uf.VERSION}.json")
        self.assertEqual(self.manifest["unity"], uf.VERSION)

    def test_it_holds_names_sizes_and_sums_and_no_content(self):
        self.assertEqual(set(self.manifest), {"unity", "changeset", "components", "files"})
        self.assertEqual(set(self.manifest["components"]), set(uf.COMPONENTS))
        for name, component in self.manifest["components"].items():
            self.assertEqual(set(component), {"path", "size", "md5"}, name)
        hexadecimal = set("0123456789abcdef")
        total = 0
        for path, entry in self.manifest["files"].items():
            self.assertEqual(set(entry), {"component", "sha256", "size"}, path)
            self.assertIn(entry["component"], uf.COMPONENTS, path)
            self.assertIs(type(entry["size"]), int, path)
            self.assertEqual(len(entry["sha256"]), 64, path)
            self.assertLessEqual(set(entry["sha256"]), hexadecimal, path)
            self.assertTrue(path.startswith("Editor/Data/") and ".." not in path and len(path) < 260, path)
            total += entry["size"]
        # 440 KiB of text that describes several hundred MiB: it cannot hold the files themselves.
        self.assertLess(self.path.stat().st_size, 1 << 20)
        self.assertGreater(total, 300 * self.path.stat().st_size)
        self.assertLess(max(len(line) for line in self.path.read_text(encoding="utf-8").splitlines()), 600)

    def test_it_covers_the_small_files_around_the_tool_folder(self):
        # A build whose Unity parts come only from this fetcher needs them: UnityLinker and il2cpp
        # walk up from their folder to "il2cpp_root" and read the descriptors beside it.
        inside = "Editor/Data/il2cpp/"
        small = {path[len(inside):]: entry for path, entry in self.manifest["files"].items()
                 if path.startswith(inside) and not path[len(inside):].startswith(("build/", "external/", "libil2cpp/"))}
        self.assertEqual(len(small), 33)
        self.assertEqual(small["il2cpp_root"]["size"], 0)
        for name in ("il2cpp_default_extra_types.txt", "LinkerDescriptors/Default/mscorlib.xml",
                     "LinkerDescriptors/Default/mono/mscorlib.xml", "libmono/config/il2cpp-config-mono-android.h"):
            self.assertIn(name, small)
        rule_set = uf.rules()
        self.assertTrue(all(uf.wanted_component(inside + name, rule_set) == "editor" for name in small))
        # The PC patcher fetches the same files by its own rule and pins them by one digest over
        # "<name> <sha256>" lines: the two lists are the same files with the same content.
        try:
            from k2c import pctools
            pinned = pctools.UNITY_LAYOUT_DIGEST
        except (ImportError, AttributeError):
            return
        if pinned != "pending":
            lines = "\n".join(f"{name} {small[name]['sha256']}" for name in sorted(small))
            self.assertEqual(hashlib.sha256(lines.encode()).hexdigest(), pinned)

    def test_every_listed_file_is_one_the_rules_want(self):
        rule_set = uf.rules()
        unwanted = [path for path in self.manifest["files"] if not uf.wanted_component(path, rule_set)]
        self.assertEqual(unwanted, [])


class WebList(unittest.TestCase):
    """The browser build's list (k2c/data/unity-manifest-webgl-*.json) and the rules that make it."""

    def setUp(self):
        self.manifest = uf.load_manifest(uf.WEB_MANIFEST)

    def test_it_names_the_webgl_installer_and_stays_under_the_guards_limit(self):
        self.assertEqual(uf.WEB_MANIFEST.name, f"unity-manifest-webgl-{uf.VERSION}.json")
        self.assertEqual(set(uf.WEB_COMPONENTS), {"webgl"})
        self.assertEqual(uf.ALL_COMPONENTS, {**uf.COMPONENTS, **uf.WEB_COMPONENTS})
        webgl = uf.WEB_COMPONENTS["webgl"]
        self.assertIn("UnitySetup-WebGL-Support-for-Editor", webgl.path)
        self.assertEqual(self.manifest["components"]["webgl"], {"path": webgl.path, "size": webgl.size, "md5": webgl.md5})
        self.assertLess(uf.WEB_MANIFEST.stat().st_size, 512 * 1024)
        for path, entry in self.manifest["files"].items():
            self.assertEqual(set(entry), {"component", "sha256", "size"}, path)
            self.assertIn(entry["component"], ("editor", "webgl"), path)

    def test_every_listed_file_is_one_the_rules_want_and_the_build_reads(self):
        rule_set = uf.web_manifest_rules()
        self.assertEqual([path for path in self.manifest["files"] if not uf.wanted_component(path, rule_set)], [])
        em = uf.EMSCRIPTEN
        for path in (em + "llvm/clang++.exe", em + "llvm/wasm-ld.exe", em + "node/node.exe", em + "python/python.exe",
                     em + "binaryen/bin/wasm-opt.exe", em + "emscripten/emcc.py", em + "emscripten/cache/sysroot_install.stamp",
                     em + "emscripten/cache/sysroot/lib/wasm32-emscripten/libc.a", uf.WEBGL + "modules.asset",
                     uf.WEBGL + "BuildTools/Brotli/win_x86_64/vcruntime140_1.dll",
                     uf.WEBGL + f"Variations/{uf.WEB_VARIANT}/baselib.a",
                     uf.WEBGL + f"Variations/{uf.WEB_VARIANT}/Data/Managed/UnityEngine.CoreModule.dll",
                     "Editor/Data/Tools/BuildPipeline/InternalCallRegistrationWriter/InternalCallRegistrationWriter.exe"):
            self.assertIn(path, self.manifest["files"])

    def test_the_rules_leave_out_what_the_build_does_not_read(self):
        windows, phone = uf.web_rules(), uf.web_rules(host=None)
        want = lambda path, rule_set=windows: uf.wanted_component(path, rule_set)
        em = uf.EMSCRIPTEN
        for path in (em + "python/pythonw.exe", em + "llvm/clang-tidy.exe", em + "llvm/lld.exe",
                     uf.WEBGL + "Variations/development_wasm23/baselib.a",
                     uf.WEBGL + f"Variations/{uf.WEB_VARIANT}/Data/Managed/UnityEngine.CoreModule.pdb",
                     em + "emscripten/cache/sysroot/lib/wasm32-emscripten/libc-debug.a",
                     em + "emscripten/test/test_core.py", uf.WEBGL + "BuildTools/lib/modules_wasm/zlib.a"):
            self.assertIsNone(want(path), path)
        self.assertEqual(want(em + "emscripten/emcc.py"), "webgl")
        self.assertIsNone(want(em + "emscripten/README.md"))
        self.assertEqual(want(uf.WEBGL + "BuildTools/lib/Audio.js"), "webgl")
        # A phone has its own clang, node, Python and wasm-opt: only the Windows host takes Unity's.
        for path in (em + "llvm/clang++.exe", em + "node/node.exe", em + "python/python.exe"):
            self.assertEqual(want(path), "webgl")
            self.assertIsNone(want(path, phone), path)
        self.assertEqual(want(em + "emscripten/emcc.py", phone), "webgl")

    def test_missing_files_reads_the_web_list_with_its_rules(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        name = uf.WEBGL + "modules.asset"
        data = b"modules"
        manifest = {"files": {name: {"component": "webgl", "size": len(data),
                                     "sha256": hashlib.sha256(data).hexdigest()}}}
        self.assertEqual(uf.missing_files(folder, manifest, rule_set=uf.web_rules()), [name])
        self.assertEqual(uf.missing_files(folder, manifest), [], "the Android rules do not want it")
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_bytes(data)
        self.assertEqual(uf.missing_files(folder, manifest, rule_set=uf.web_rules()), [])


class PhoneTargets(unittest.TestCase):
    """What a phone fetches for the Android game, the browser file or both."""

    def test_the_browser_file_takes_the_editors_tools_and_from_the_player_only_libunity(self):
        android, web, both = (uf.phone_rules(target, ("x86_64",)) for target in uf.TARGETS)
        release = "Editor/Data/PlaybackEngines/AndroidPlayer/Variations/il2cpp/Release/"
        em = uf.EMSCRIPTEN
        for path, wanted in ((release + "Libs/x86_64/libunity.so", (True, True, True)),
                             (release + "Libs/arm64-v8a/libunity.so", (False, False, False)),
                             (release + "Classes/classes.jar", (True, False, True)),
                             ("Editor/Data/il2cpp/build/deploy/il2cpp.dll", (True, True, True)),
                             (em + "emscripten/emcc.py", (False, True, True)),
                             (em + "emscripten/system/lib/dlmalloc.c", (False, True, True)),
                             (em + "node/node.exe", (False, False, False))):
            got = tuple(bool(uf.wanted_component(path, rule_set)) for rule_set in (android, web, both))
            self.assertEqual(got, wanted, path)
        self.assertEqual(uf.phone_components("android"), ("editor", "android"))
        self.assertEqual(uf.phone_components("web"), ("editor", "android", "webgl"))
        with self.assertRaises(uf.FetchError):
            uf.phone_rules("ios")

    def test_the_lists_are_joined_for_the_browser(self):
        android, web = uf.phone_manifest("android"), uf.phone_manifest("both")
        self.assertIn("webgl", web["components"])
        self.assertNotIn("webgl", android["components"])
        self.assertTrue(set(android["files"]) < set(web["files"]))
        rule_set = uf.phone_rules("web", ("x86_64",))
        wanted = [path for path in web["files"] if uf.wanted_component(path, rule_set)]
        self.assertIn(uf.EMSCRIPTEN + "emscripten/system/lib/dlmalloc.c", wanted)
        self.assertFalse(any(path.endswith((".exe", ".dll")) and "Emscripten/" in path for path in wanted))

    def test_ensure_for_a_target_uses_its_rules_and_lists(self):
        with mock.patch.object(uf, "missing_files", return_value=[]) as missing, redirect_stdout(io.StringIO()):
            self.assertEqual(uf.main(["ensure", "--out", "nowhere", "--target", "web", "--abi", "x86_64"]), 0)
        manifest, abis, rule_set = missing.call_args.args[1:4]
        self.assertIn("webgl", manifest["components"])
        self.assertEqual(rule_set, uf.phone_rules("web", ("x86_64",)))


class Ensure(unittest.TestCase):
    """``ensure``: say so when the files are there, and fetch only after the user has agreed."""

    def setUp(self):
        self.tree = sample_tree()
        self.folder = Path(tempfile.mkdtemp(prefix="k2c-uf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.manifest = self.folder / "manifest.json"
        self.manifest.write_text(json.dumps(manifest_for(self.tree)), encoding="utf-8")
        self.out = self.folder / "out"

    def fill(self, leave_out: str | None = None):
        for path in WANTED - {leave_out}:
            (self.out / path).parent.mkdir(parents=True, exist_ok=True)
            (self.out / path).write_bytes(self.tree[path])

    def run_ensure(self, consent: str | None):
        environment = {key: value for key, value in os.environ.items() if key != uf.CONSENT_VARIABLE}
        if consent is not None:
            environment[uf.CONSENT_VARIABLE] = consent
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), redirect_stdout(out), \
                mock.patch("sys.stderr", err):
            code = uf.main(["ensure", "--out", str(self.out), "--manifest", str(self.manifest)])
        return code, out.getvalue(), err.getvalue()

    def test_complete_parts_need_no_consent_and_no_network(self):
        self.fill()
        with mock.patch.object(uf, "fetch", side_effect=AssertionError("must not fetch")):
            code, out, _ = self.run_ensure(None)
        self.assertEqual(code, 0)
        self.assertIn("@progress 1 1 ", out)

    def test_without_consent_nothing_is_fetched(self):
        self.fill(leave_out=DEPLOY + "il2cpp.dll")
        for consent in (None, "", "0", "yes"):
            with mock.patch.object(uf, "fetch", side_effect=AssertionError("must not fetch")):
                code, _, err = self.run_ensure(consent)
            self.assertEqual(code, uf.EXIT_NO_CONSENT, consent)
            self.assertIn("1 of Unity's files", err)
            self.assertIn(uf.CONSENT_VARIABLE, err)
        self.assertFalse((self.out / DEPLOY / "il2cpp.dll").exists())

    def test_with_consent_the_missing_file_is_fetched_and_checked_again(self):
        self.fill(leave_out=DEPLOY + "il2cpp.dll")

        def fetch(out, manifest, *rest, **more):
            (Path(out) / DEPLOY / "il2cpp.dll").write_bytes(self.tree[DEPLOY + "il2cpp.dll"])
            return {"fetched": 1}

        with mock.patch.object(uf, "fetch", side_effect=fetch) as fetched:
            code, _, _ = self.run_ensure("1")
        self.assertEqual(code, 0)
        self.assertEqual(fetched.call_count, 1)

    def test_a_download_that_leaves_a_wrong_file_is_an_error(self):
        self.fill(leave_out=DEPLOY + "il2cpp.dll")
        with mock.patch.object(uf, "fetch", return_value={"fetched": 0}):
            code, _, err = self.run_ensure("1")
        self.assertNotEqual(code, 0)
        self.assertIn("still missing or wrong", err)

    def test_a_changed_file_counts_as_missing(self):
        self.fill()
        (self.out / DEPLOY / "il2cpp.dll").write_bytes(b"someone else's file")
        self.assertEqual(uf.missing_files(self.out, json.loads(self.manifest.read_text(encoding="utf-8"))),
                         [DEPLOY + "il2cpp.dll"])


if __name__ == "__main__":
    unittest.main()
