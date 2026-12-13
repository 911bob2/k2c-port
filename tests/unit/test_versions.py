# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versions a build carries (k2c/version.py, docs/patchers/patcher-versions.md): one patch
version and one protocol number for the pipeline, the mod's sources and the phone stamp tool."""
from __future__ import annotations

import json
import plistlib
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from k2c import build, layout, mod, version
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]
MOD = layout.MOD / "K2C.Mod"
STAMP = layout.PHONE_PATCH / "K2C.PhonePatch" / "ModStamp.cs"


class Versions(unittest.TestCase):
    def test_the_protocol_number_is_the_one_the_mod_sends(self):
        source = (MOD / "Net" / "Session.cs").read_text(encoding="utf-8")
        found = re.search(r"public const int ModNetVersion = (\d+);", source)
        self.assertIsNotNone(found, "Session.ModNetVersion not found")
        self.assertEqual(int(found.group(1)), version.PROTOCOL_VERSION)

    def test_the_pipeline_uses_one_patch_version(self):
        self.assertEqual(mod.MOD_VERSION, version.PATCH_VERSION)
        self.assertEqual(build.PORT_VERSION, version.PATCH_VERSION)
        self.assertEqual(build.VERSION_CODE, version.version_code(version.PATCH_VERSION))
        properties = mod.mod_build_properties(Path("r"), Path("e"), [1, 2])
        self.assertEqual(properties["K2CModVersion"], version.PATCH_VERSION)
        self.assertEqual(properties["K2CProtocolVersion"], str(version.PROTOCOL_VERSION))
        self.assertEqual(properties["K2COwnedDlc"], "1+2")

    def test_version_codes_rise_with_every_patch(self):
        self.assertEqual(version.version_code("0.1.0"), 1000)
        self.assertEqual(version.version_code("1.2.3"), 1_002_003)
        self.assertEqual(version.version_code("0.1.1-dev"), 1001)
        ordered = ["0.1.0", "0.1.1", "0.1.10", "0.2.0", "1.0.0", "1.0.999", "1.1.0"]
        codes = [version.version_code(patch) for patch in ordered]
        self.assertEqual(codes, sorted(codes))
        self.assertEqual(len(set(codes)), len(codes))
        for bad in ("", "1", "0.1", "0.1.0.1", "a.b.c", "0.0.0", "0.1.0x"):
            with self.assertRaises(ValueError, msg=bad):
                version.version_code(bad)

    def test_a_build_is_called_game_dash_patch(self):
        self.assertEqual(version.game_patch("2.5.0", "0.1.0"), "2.5.0-0.1.0")
        self.assertEqual(version.game_patch(None, "0.1.0"), "0.1.0")
        source = (MOD / "ModEnv.cs").read_text(encoding="utf-8")
        self.assertIn('GamePatch => GameVersion + "-" + ModVersion', source)
        page = (MOD / "Settings" / "ModPage.cs").read_text(encoding="utf-8")
        self.assertIn('Display("K2C Port " + ModEnv.GamePatch)', page)

    def test_release_and_relay_addresses_are_checked_before_a_build(self):
        props = mod.net_properties(None, "wss://relay.example.org", "2.5.0", "https://example.org/release.json")
        self.assertEqual(props, {"K2CRelayUrl": "wss://relay.example.org", "K2CGameVersion": "2.5.0",
                                 "K2CReleaseUrl": "https://example.org/release.json"})
        self.assertIsNone(mod.net_properties(None, None, None, None))
        for bad in ("ftp://example.org/release.json", "https://key@example.org/release.json",
                    "https://example.org/a;b", "https://example.org/$(x)", "https://example.org/a b"):
            with self.assertRaises(ToolError, msg=bad):
                mod.net_properties(None, None, None, bad)
        with self.assertRaises(ToolError):
            mod.net_properties(None, "https://relay.example.org", None, None)

    def test_every_value_the_stamp_tool_writes_is_compiled_into_the_mod(self):
        stamp = STAMP.read_text(encoding="utf-8")
        keys = set(re.findall(r'public const string \w+Key = "(K2C\.[A-Za-z]+)";', stamp))
        self.assertEqual(keys, {"K2C.OwnedDlc", "K2C.RelayUrl", "K2C.GameVersion", "K2C.ReleaseUrl",
                                "K2C.ModVersion", "K2C.ProtocolVersion"})
        project = (MOD / "K2C.Mod.csproj").read_text(encoding="utf-8")
        compiled = set(re.findall(r'<AssemblyMetadata Include="(K2C\.[A-Za-z]+)"', project))
        self.assertLessEqual(keys, compiled, "a value the stamp tool writes has no attribute in the mod")
        env = (MOD / "ModEnv.cs").read_text(encoding="utf-8")
        for key in keys:
            self.assertIn(f'Metadata("{key}")', env, f"ModEnv does not read {key}")



class BuildsCarryTheVersions(unittest.TestCase):
    """The patchers' builds: the phone build's stages (k2c/phonebuild.py), run on the phone and by
    the PC patcher, pass the versions and addresses to the stamp tool and check the shell's
    version name and code; the parts and patch bundles carry the shell's record."""

    def test_the_shell_record_names_game_dash_patch_and_the_code(self):
        record = version.shell_record("2.5.0", "0.1.0")
        self.assertEqual(record, {"version_name": "2.5.0-0.1.0", "version_code": 1000, "patch_version": "0.1.0",
                                  "game_version": "2.5.0", "protocol": version.PROTOCOL_VERSION})
        self.assertEqual(version.shell_record("unknown", "0.1.0")["version_name"], "0.1.0")
        self.assertEqual(version.shell_record(None, "1.2.3")["version_code"], 1_002_003)
        self.assertEqual(version.check_shell_record(record, "2.5.0", "0.1.0"), ([], []))
        problems, _ = version.check_shell_record(record, "2.5.0", "0.1.1")
        self.assertEqual(len(problems), 2)                     # patch and version code
        problems, _ = version.check_shell_record(dict(record, protocol=version.PROTOCOL_VERSION + 1), "2.5.0", "0.1.0")
        self.assertIn("co-op protocol", problems[0])
        # A copy of another game version than the shell's stops the build, with both versions and
        # what to do; only the player's word (use anyway) makes it a warning.
        problems, notes = version.check_shell_record(record, "2.5.1", "0.1.0")
        self.assertEqual(notes, [])
        self.assertEqual(problems, ["This game copy is version 2.5.1; these parts are for 2.5.0. Download version "
                                    "2.5.0, or build with the copy anyway (the game may not work, and co-op players "
                                    "with 2.5.0 will refuse it)."])
        problems, notes = version.check_shell_record(record, "2.5.1", "0.1.0", use_anyway=True)
        self.assertEqual(problems, [])
        self.assertTrue(notes[0].startswith("warning: this game copy is version 2.5.1; these parts are for 2.5.0."))
        # A copy whose version is unknown is another version too, and so are parts that name none.
        for unknown in (None, "", "unknown"):
            problems, _ = version.check_shell_record(record, unknown, "0.1.0")
            self.assertIn("The version of this game copy is unknown; these parts are for 2.5.0.", problems[0])
        problems, _ = version.check_shell_record(version.shell_record(None, "0.1.0"), "2.5.0", "0.1.0")
        self.assertIn("these parts do not name the game version", problems[0])
        # Without a copy (a patch bundle being made) only the patch, the code and the protocol count.
        self.assertEqual(version.check_shell_record(record, None, "0.1.0", copy=False), ([], []))
        problems, _ = version.check_shell_record(record, None, "0.1.1", copy=False)
        self.assertEqual(len(problems), 2)
        # Another patch is never bypassed by the player's word on the copy.
        problems, _ = version.check_shell_record(record, "2.5.0", "0.1.1", use_anyway=True)
        self.assertEqual(len(problems), 2)

    def test_the_copy_check_alone(self):
        self.assertEqual(version.check_copy_version("2.5.3", "2.5.3"), ([], []))
        self.assertIsNone(version.copy_mismatch("2.5.3", "2.5.3"))
        problems, notes = version.check_copy_version("2.5.0", "2.5.3")
        self.assertEqual((len(problems), notes), (1, []))
        self.assertIn("This game copy is version 2.5.0; these parts are for 2.5.3. Download version 2.5.3", problems[0])
        problems, notes = version.check_copy_version("2.5.0", "2.5.3", use_anyway=True)
        self.assertEqual(problems, [])
        self.assertEqual(notes, [version.copy_warning("2.5.0", "2.5.3")])
        self.assertIn("co-op players with 2.5.3 will refuse it", notes[0])

    def test_the_patch_stage_gives_the_stamp_tool_every_value(self):
        from k2c import phonebuild
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "Data"
            (data / "Managed").mkdir(parents=True)
            with open(root / "Info.plist", "wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": "2.5.0"}, handle)
            parts = root / "parts"
            (parts / "mod" / "plan.d").mkdir(parents=True)
            (parts / "mod" / "K2C.Mod.dll").write_bytes(b"mod")
            (parts / "mod" / "plan.json").write_text("{}", encoding="utf-8")
            tool = root / "phonepatch"
            tool.mkdir()
            (tool / "k2c-phonepatch").write_bytes(b"")
            config = types.SimpleNamespace(work=root / "work", parts=parts, dlc=(1708680,), relay="wss://relay.example.org",
                                           release_url="https://example.org/release.json")
            config.work.mkdir()
            logs = []
            build = types.SimpleNamespace(config=config, data=data, tool=lambda name: tool, say=logs.append,
                                          editor=types.SimpleNamespace(android_engine_assemblies=root / "engine"),
                                          log=lambda name: root / name, plain_env=lambda: {},
                                          copy_check=lambda: "ok")
            seen = []

            def run_tool(command, log, what, env, cwd=None):
                seen.append([str(word) for word in command])
                out = Path(command[command.index("--out") + 1])
                out.mkdir(parents=True, exist_ok=True)
                (out / "K2C.Mod.dll").write_bytes(b"stamped")

            with mock.patch.object(phonebuild, "game_version", return_value="2.5.0"), \
                    mock.patch.object(phonebuild, "run_tool", run_tool):
                phonebuild._patch(build)
            command = seen[0]

            def value(option):
                return command[command.index(option) + 1]

            self.assertEqual(value("--relay"), "wss://relay.example.org")
            self.assertEqual(value("--game-version"), "2.5.0")
            self.assertEqual(value("--release-url"), "https://example.org/release.json")
            self.assertEqual(value("--patch-version"), version.PATCH_VERSION)
            self.assertEqual(value("--protocol"), str(version.PROTOCOL_VERSION))
            self.assertEqual(value("--owned-dlc"), "1708680")
            summary = json.loads((config.work / "patched.json").read_text(encoding="utf-8"))
            self.assertEqual((summary["patch_version"], summary["protocol"], summary["release_url"]),
                             (version.PATCH_VERSION, version.PROTOCOL_VERSION, "https://example.org/release.json"))
            self.assertEqual(summary["copy_check"], "ok")

    def test_the_build_settings_take_a_release_address_and_never_a_key(self):
        from k2c import phonebuild
        raw = {"depot": "d", "unity": "u", "parts": "p", "work": "w", "out": "o", "key": "k", "abi": "x86_64",
               "tools": {"dotnet": "a", "clang": "b", "python": "c", "java": "j"}, "memory_mb": 1000,
               "relay": "wss://relay.example.org", "release_url": "https://example.org/release.json"}
        self.assertEqual(phonebuild.Config.from_dict(raw).release_url, "https://example.org/release.json")
        self.assertIsNone(phonebuild.Config.from_dict(dict(raw, release_url=None)).release_url)
        for changes in ({"relay": "wss://kkkkkkkkkkkkkkkk@relay.example.org"},
                        {"release_url": "ftp://example.org/release.json"},
                        {"release_url": "https://user@example.org/release.json"}):
            with self.subTest(changes=changes), self.assertRaises(ToolError):
                phonebuild.Config.from_dict(dict(raw, **changes))

    def test_the_packaging_step_checks_the_shells_version(self):
        from k2c import phonebuild
        with tempfile.TemporaryDirectory() as folder:
            parts = Path(folder)
            said = []
            with self.assertRaises(ToolError):
                phonebuild.shell_versions(parts, "2.5.0", said.append)
            (parts / version.SHELL_RECORD).write_text(json.dumps(version.shell_record("2.5.0")), encoding="utf-8")
            self.assertEqual(phonebuild.shell_versions(parts, "2.5.0", said.append),
                             {"version_name": f"2.5.0-{version.PATCH_VERSION}", "version_code": version.version_code()})
            # A copy of another game version: stopped, unless the player chose to use it anyway.
            with self.assertRaises(ToolError) as caught:
                phonebuild.shell_versions(parts, "2.4.9", said.append)
            self.assertIn("This game copy is version 2.4.9; these parts are for 2.5.0.", str(caught.exception))
            with self.assertRaises(ToolError):
                phonebuild.shell_versions(parts, None, said.append)
            said.clear()
            self.assertEqual(phonebuild.shell_versions(parts, "2.4.9", said.append, use_anyway=True)["version_name"],
                             f"2.5.0-{version.PATCH_VERSION}")
            self.assertTrue(any(line.startswith("package: warning: this game copy is version 2.4.9") for line in said))
            (parts / version.SHELL_RECORD).write_text(json.dumps(version.shell_record("2.5.0", "9.9.9")), encoding="utf-8")
            with self.assertRaises(ToolError) as caught:
                phonebuild.shell_versions(parts, "2.5.0", said.append, use_anyway=True)
            self.assertIn("the parts do not belong to this patch", str(caught.exception))

    def test_parts_and_patch_bundles_carry_the_shells_record(self):
        from k2c import patchbundle, patcherbundle
        from k2c.patchbundle import PatchError
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "shell").mkdir()
            (root / "shell" / "shell.apk").write_bytes(b"PK")
            files, missing = patcherbundle.patch_files({"shell_apk": root / "shell" / "shell.apk"})
            self.assertIn("shell_record", missing)
            (root / "shell" / version.SHELL_RECORD).write_text(json.dumps(version.shell_record("2.5.0")), encoding="utf-8")
            files, missing = patcherbundle.patch_files({"shell_apk": root / "shell" / "shell.apk"})
            self.assertNotIn("shell_record", missing)
            self.assertIn(f"parts/{version.SHELL_RECORD}", [path for _, path, _ in files])
        record = json.dumps(version.shell_record("2.5.0")).encode()
        patchbundle.check_parts({"parts/shell.apk": b"PK", "parts/shell.json": record}, version.PATCH_VERSION)
        with self.assertRaises(PatchError):
            patchbundle.check_parts({"parts/shell.apk": b"PK", "parts/shell.json": record}, "9.9.9")
        with self.assertRaises(PatchError):
            patchbundle.check_parts({"parts/shell.apk": b"PK"}, version.PATCH_VERSION)

    def test_the_parts_mod_is_compiled_with_the_protocol(self):
        for module in ("patcherbundle.py", "pcpatcher.py"):
            source = (ROOT / "k2c" / module).read_text(encoding="utf-8")
            self.assertIn("mod.mod_build_properties(", source, module)

    def test_the_pc_patcher_passes_the_release_address(self):
        from k2c import pcpatcher
        with mock.patch("k2c.pctools.Tools") as tools, \
                mock.patch.object(pcpatcher, "patch_tool_folder", return_value=Path("p")):
            tools.return_value.config.return_value = {}
            tools.return_value.unity = Path("u")
            config = pcpatcher.build_config(Path("d"), Path("t"), Path("parts"), Path("w"), Path("o"), Path("k"),
                                            relay="wss://relay.example.org", release_url="https://example.org/r.json")
        self.assertEqual(config["release_url"], "https://example.org/r.json")
        self.assertEqual(config["relay"], "wss://relay.example.org")


if __name__ == "__main__":
    unittest.main()
