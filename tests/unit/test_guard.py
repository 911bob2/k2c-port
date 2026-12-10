# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import unittest

from k2c import guard


def rules(findings):
    return sorted({finding.rule for finding in findings})


class GuardFileChecks(unittest.TestCase):
    def test_plain_source_is_accepted(self):
        self.assertEqual(guard.check_file("k2c/example.py", b"print('hello')\n"), [])

    def test_work_folders_are_rejected(self):
        for path in ("game/steam/Assembly-CSharp.txt", "analysis/notes.md", "tools/readme.md", "dist/readme.txt"):
            with self.subTest(path=path):
                self.assertIn("path", rules(guard.check_file(path, b"text\n")))

    def test_blocked_extensions(self):
        for name in ("a.dll", "b.APK", "c.so", "d.assets", "e.resS", "f.png", "g.keystore", "h.dat", "i.jar",
                     "j.wasm", "k.data", "pack.0123456789abcdef.000.bin", "l.unityweb", "m.opus", "kingdom.k2cweb"):
            with self.subTest(name=name):
                self.assertIn("extension", rules(guard.check_file(f"src/{name}", b"x")))

    def test_binary_signatures_are_detected_whatever_the_name(self):
        samples = {
            "pe.txt": b"MZ\x90\x00" + b"\x00" * 16,
            "elf.md": b"\x7fELF\x02\x01\x01",
            "zip.py": b"PK\x03\x04\x14\x00",
            "meta.cfg": b"\xaf\x1b\xb1\xfa\x27\x00\x00\x00",
            "bundle.txt": b"UnityFS\x00\x00",
            "dex.txt": b"dex\n035\x00",
            "code.js": b"\x00asm\x01\x00\x00\x00",
            "webdata.txt": b"UnityWebData1.0\x00",
        }
        for name, content in samples.items():
            with self.subTest(name=name):
                self.assertIn("signature", rules(guard.check_file(f"src/{name}", content)))

    def test_nul_bytes_mark_a_file_as_binary(self):
        self.assertIn("signature", rules(guard.check_file("src/blob.txt", b"abc\x00def")))

    def test_size_limit(self):
        self.assertIn("size", rules(guard.check_file("docs/big.md", b"a" * (guard.MAX_BYTES + 1))))
        self.assertEqual(guard.check_file("docs/ok.md", b"a" * guard.MAX_BYTES), [])

    def test_allowlist_requires_matching_hash(self):
        data = b"\x89PNG fake icon"
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(guard.check_file("android/icon.png", data, allowlist={"android/icon.png": digest}), [])
        self.assertTrue(guard.check_file("android/icon.png", data + b"!", allowlist={"android/icon.png": digest}))


class GuardSecrets(unittest.TestCase):
    def test_webhook_urls_and_keys_are_rejected(self):
        webhook = b"notify: https://discord.com/api/webhooks/" + b"1" * 19 + b"/" + b"a" * 60 + b"\n"
        self.assertIn("secret", rules(guard.check_file("docs/notes.md", webhook)))
        # Assembled at run time so this test file does not itself look like a key.
        key = b"-----BEGIN " + b"PRIVATE KEY-----\nabc\n-----END " + b"PRIVATE KEY-----\n"
        self.assertIn("secret", rules(guard.check_file("deploy/readme.md", key)))

    def test_mentioning_webhooks_in_prose_is_fine(self):
        self.assertEqual(guard.check_file("docs/notes.md", b"Notifications go to a Discord webhook.\n"), [])


class GuardSimilarity(unittest.TestCase):
    DECOMPILED = "\n".join(
        f"\t\tSomeGameType.Instance.DoTheThingNumber{i}(argumentOne, argumentTwo);" for i in range(40)
    )

    def index(self):
        return {guard._line_hash(line) for line in guard.significant_lines(self.DECOMPILED)}

    def test_copy_of_decompiled_source_is_rejected(self):
        copied = ("public class Copy\n{\n" + self.DECOMPILED + "\n}\n").encode()
        self.assertIn("similarity", rules(guard.check_file("patches/Copy.cs", copied, self.index())))

    def test_original_code_referencing_game_names_is_accepted(self):
        original = "\n".join(
            f"        var hook{i} = module.FindMethod(\"SomeGameType\", \"DoTheThingNumber{i}\");" for i in range(40)
        ).encode()
        self.assertEqual(guard.check_file("patches/Hooks.cs", original, self.index()), [])

    def test_short_files_are_not_judged_by_similarity(self):
        few = "\n".join(self.DECOMPILED.splitlines()[:5]).encode()
        self.assertEqual(guard.check_file("patches/Few.cs", few, self.index()), [])

    def test_whitespace_changes_do_not_hide_a_copy(self):
        reindented = "\n".join("    " + line.strip() + "   " for line in self.DECOMPILED.splitlines()).encode()
        self.assertIn("similarity", rules(guard.check_file("patches/Copy2.cs", reindented, self.index())))

    def test_a_copy_is_rejected_whatever_the_file_is_called(self):
        copied = self.DECOMPILED.encode()
        for name in ("docs/notes.md", "tests/fixtures/sample.txt", "k2c/data.json", "mod/Shader.glsl", "LICENSE-extra"):
            with self.subTest(name=name):
                self.assertIn("similarity", rules(guard.check_file(name, copied, self.index())))

    def test_a_copy_inside_other_text_is_rejected(self):
        quoted = ('SAMPLE = """\n' + self.DECOMPILED + '\n"""\n').encode()
        self.assertIn("similarity", rules(guard.check_file("tests/unit/test_x.py", quoted, self.index())))

    def test_windows_line_ends_do_not_hide_a_copy(self):
        copied = self.DECOMPILED.replace("\n", "\r\n").encode()
        self.assertIn("similarity", rules(guard.check_file("docs/copy.md", copied, self.index())))


class GuardDerivedFormats(unittest.TestCase):
    def test_tool_output_made_from_the_game_is_rejected(self):
        samples = {
            "native/Game.cpp": b'#include "pch-cpp.hpp"\n#include "codegen/il2cpp-codegen.h"\n\nvoid Player_Update() {}\n',
            "data/Player.prefab": b"%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!1 &1\nGameObject:\n",
            "src/Player.cs": b"// Decompiled with JetBrains decompiler\n// Type: Player\npublic class Player {}\n",
            "web/k2c.framework.js": b"var Module = {};\nfunction createWasm() {\n  var info = {};\n}\nvar wasmImports = {\n};\n",
            "web/loader.js": b"function createUnityInstance(canvas, config, onProgress) {\n}\n",
        }
        for name, content in samples.items():
            with self.subTest(name=name):
                self.assertIn("derived", rules(guard.check_file(name, content)))

    def test_writing_about_those_formats_is_fine(self):
        prose = (b"IL2CPP output includes `codegen/il2cpp-codegen.h`; Unity's text assets start with %YAML 1.1.\n"
                 b"A file that says it was Decompiled with some tool is refused.\n"
                 b"Unity's loader defines createUnityInstance(canvas, config); a page calls unityFramework(Module).\n")
        self.assertEqual(guard.check_file("docs/notes.md", prose), [])


class GuardIndex(unittest.TestCase):
    """The index of text taken from the game, built from a made-up machine."""

    LINES = [f"SomeGameType.Instance.DoTheThingNumber{i}(argumentOne, argumentTwo);" for i in range(30)]

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.data = Path(self.tmp.name) / "Game_Data"

        def write(path, lines):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        write(self.root / "analysis" / "steam_mac" / "src" / "A.cs", self.LINES[0:5])
        write(self.root / "analysis" / "dump" / "types.h", self.LINES[5:10])
        write(self.root / "work" / "shaders" / "game" / "one.metal", self.LINES[10:15])
        write(self.root / "analysis" / "notes" / "ideas.md", ["these are my own notes, written by hand and kept local"])
        write(self.root / "work" / "shaders" / "convert_all.py", ["print('a helper script written by hand, not game text')"])
        write(self.root / "analysis" / "android" / "dump" / "B.cs", self.LINES[25:30])
        write(self.root / "game" / "android" / "notes.json", ["{\"this folder is not this project's to read\": true}"])
        # A game data file: text between binary data, one line with a non-ASCII character in it.
        self.data.mkdir(parents=True)
        blob = b"\x00\x01\x02" + "\n".join(self.LINES[15:20]).encode() + b"\x00\xff\xfe"
        blob += ("Jarl Øystein: " + self.LINES[20] + "\n").encode("utf-8") + b"\x00" * 9
        (self.data / "resources.assets").write_bytes(blob)
        (self.data / "resources.assets.resS").write_bytes("\n".join(self.LINES[21:25]).encode())

    def hashes(self, lines):
        return {guard._line_hash(line) for line in lines}

    def test_text_from_all_local_places_is_indexed(self):
        index = guard.build_index(self.root, data_dirs=[self.data])
        self.assertTrue(self.hashes(self.LINES[0:20]) <= index)
        # A line with other characters in it counts by its ASCII stretches.
        self.assertIn(guard._line_hash("ystein: " + self.LINES[20]), index)

    def test_bulk_data_handwritten_files_and_the_android_folders_are_left_alone(self):
        index = guard.build_index(self.root, data_dirs=[self.data])
        self.assertFalse(self.hashes(self.LINES[21:30]) & index)
        self.assertEqual(len(index), 21)
        listed = [path.relative_to(self.root).as_posix() for path in guard.derived_text_files(self.root)]
        self.assertEqual(listed, ["analysis/dump/types.h", "analysis/steam_mac/src/A.cs", "work/shaders/game/one.metal"])

    def test_a_text_asset_copied_out_of_the_game_data_is_rejected(self):
        index = guard.build_index(self.root, data_dirs=[self.data])
        copied = ("\n".join(self.LINES[15:20] * 4) + "\nJarl Øystein: " + self.LINES[20] + "\n").encode("utf-8")
        self.assertIn("similarity", rules(guard.check_file("mod/texts.json", copied, index)))

    def test_no_local_game_text_means_no_index(self):
        from pathlib import Path
        self.assertEqual(guard.build_index(Path(self.tmp.name) / "empty", data_dirs=[]), set())

    def test_the_index_is_kept_until_a_source_changes(self):
        import os
        from unittest import mock
        cache = self.root / "work" / "guard-index.bin"
        first = guard.build_index(self.root, data_dirs=[self.data], cache=cache)
        self.assertTrue(cache.is_file())
        with mock.patch.object(guard, "_lines_of_file", side_effect=AssertionError("read again")):
            self.assertEqual(guard.build_index(self.root, data_dirs=[self.data], cache=cache), first)
        changed = self.root / "analysis" / "steam_mac" / "src" / "A.cs"
        changed.write_text("AnotherGameType.Instance.SomethingElseEntirely(withAnArgument);\n", encoding="utf-8")
        os.utime(changed, ns=(1, 1))
        second = guard.build_index(self.root, data_dirs=[self.data], cache=cache)
        self.assertNotEqual(second, first)
        self.assertFalse(self.hashes(self.LINES[0:5]) & second)

    def test_a_damaged_cache_is_rebuilt(self):
        cache = self.root / "work" / "guard-index.bin"
        first = guard.build_index(self.root, data_dirs=[self.data], cache=cache)
        cache.write_bytes(cache.read_bytes()[:-3])
        self.assertEqual(guard.build_index(self.root, data_dirs=[self.data], cache=cache), first)


class GuardAllowlist(unittest.TestCase):
    def test_an_exception_holds_for_either_kind_of_line_end(self):
        unix = b"line one\nline two\n"
        digest = hashlib.sha256(unix).hexdigest()
        copied = GuardSimilarity.DECOMPILED.encode()
        index = GuardSimilarity().index()
        allow = {"tests/sample.txt": hashlib.sha256(copied).hexdigest()}
        self.assertEqual(guard.check_file("tests/sample.txt", copied, index, allow), [])
        self.assertEqual(guard.check_file("tests/sample.txt", copied.replace(b"\n", b"\r\n"), index, allow), [])
        self.assertTrue(guard.check_file("tests/sample.txt", copied + b"more\n", index, allow))
        self.assertIn(digest, guard._digests(unix.replace(b"\n", b"\r\n")))

    def test_this_repository_s_exceptions_all_say_why(self):
        text = (guard.repo_root() / guard.ALLOW_FILE).read_text(encoding="utf-8")
        entries = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
        self.assertEqual(len(entries), len(guard.load_allowlist(guard.repo_root())))
        for entry in entries:
            before = text[:text.index(entry)].rstrip().splitlines()
            self.assertTrue(before and before[-1].startswith("#"), f"no reason given for {entry}")


if __name__ == "__main__":
    unittest.main()
