# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parts of the Android build that only need a Unity install and the Android SDK (no game files)."""
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c import androidshell, apk, il2cpp, package
from k2c.androidsdk import AndroidSdk, ToolError
from k2c.elf import EM_AARCH64, Elf, looked_up_names
from k2c.unity import UnityEditor

UNITY_VERSION = os.environ.get("K2C_TEST_UNITY_VERSION", "6000.3.8f1")


def locate_editor():
    try:
        return UnityEditor.locate(UNITY_VERSION)
    except ToolError:
        return None


def locate_sdk():
    try:
        sdk = AndroidSdk.locate()
        sdk.tool("aapt2")
        return sdk
    except ToolError:
        return None


EDITOR, SDK = locate_editor(), locate_sdk()


@unittest.skipIf(EDITOR is None, f"Unity {UNITY_VERSION} with Android Build Support is not installed")
class UnityInstall(unittest.TestCase):
    def test_stock_player_libraries_are_what_the_build_assumes(self):
        unity = Elf.read(EDITOR.android_libs() / "libunity.so")
        self.assertEqual(unity.machine, EM_AARCH64)
        self.assertEqual(unity.load_alignment, 0x4000)
        self.assertIn("r27c", unity.ndk or "")
        self.assertEqual(EDITOR.expected_ndk, "27.2.12479018")
        self.assertGreater(len(looked_up_names(EDITOR.android_libs() / "libunity.so", b"il2cpp_")), 100)
        self.assertEqual(Elf.read(EDITOR.android_libs() / "libmain.so").soname, "libmain.so")

    def test_staging_takes_engine_and_class_libraries_from_unity_and_game_code_from_the_game(self):
        with tempfile.TemporaryDirectory() as directory:
            managed, out = Path(directory) / "Managed", Path(directory) / "staged"
            managed.mkdir()
            for name in ("Assembly-CSharp.dll", "UnityEngine.CoreModule.dll", "mscorlib.dll", "Mono.Posix.dll",
                         "UnityEngine.ClusterInputModule.dll", "UnityEngine.UI.dll", "Patched.dll"):
                (managed / name).write_bytes(b"desktop copy of " + name.encode())
            replacement = Path(directory) / "Patched.dll"
            replacement.write_bytes(b"patched")
            listed = ["Assembly-CSharp.dll", "UnityEngine.CoreModule.dll", "UnityEngine.ClusterInputModule.dll",
                      "UnityEngine.UI.dll", "Patched.dll"]
            staged = il2cpp.stage(managed, listed, EDITOR, out, {"Patched.dll": replacement, "Mod.dll": replacement})
            self.assertEqual(sorted(staged.game), ["Assembly-CSharp.dll", "Mod.dll", "Patched.dll", "UnityEngine.UI.dll"])
            self.assertIn("UnityEngine.CoreModule.dll", staged.engine)
            self.assertIn("mscorlib.dll", staged.class_libraries)
            self.assertEqual(set(staged.skipped), {"mscorlib.dll", "Mono.Posix.dll", "UnityEngine.ClusterInputModule.dll"})
            self.assertEqual((out / "Patched.dll").read_bytes(), b"patched")
            self.assertEqual((out / "Assembly-CSharp.dll").read_bytes(), b"desktop copy of Assembly-CSharp.dll")
            self.assertEqual((out / "UnityEngine.CoreModule.dll").read_bytes(),
                             (EDITOR.android_engine_assemblies / "UnityEngine.CoreModule.dll").read_bytes())
            self.assertEqual((out / "mscorlib.dll").read_bytes(),
                             (EDITOR.class_libraries() / "mscorlib.dll").read_bytes())
            self.assertFalse((out / "Mono.Posix.dll").exists())
            self.assertNotIn("mscorlib.dll", staged.roots)


@unittest.skipIf(EDITOR is None or SDK is None or shutil.which("javac") is None,
                 "needs the Unity install, the Android SDK build-tools and a JDK")
class ShellAndPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.dex = androidshell.build_dex(SDK, EDITOR, cls.dir / "java")
        cls.shell = androidshell.link_shell(SDK, cls.dir / "shell", "org.k2c.test", "K2C Test", 7, "1.2.3")
        data = cls.dir / "data"
        (data / "Managed" / "Metadata").mkdir(parents=True)
        (data / "boot.config").write_text("wait-for-native-debugger=0\n", encoding="utf-8")
        (data / "level0").write_bytes(os.urandom(4097))
        (data / "Managed" / "Metadata" / "global-metadata.dat").write_bytes(os.urandom(999))
        streaming = cls.dir / "streaming"
        streaming.mkdir()
        (streaming / "config.json").write_text(json.dumps({"k": 1}), encoding="utf-8")
        libs = {"arm64-v8a": [EDITOR.android_libs() / "libmain.so", EDITOR.android_libs() / "libunity.so"]}
        cls.unsigned = cls.dir / "unsigned.apk"
        cls.info = package.assemble(cls.unsigned, cls.shell, cls.dex, libs, data, streaming)
        cls.signed = cls.dir / "signed.apk"
        package.sign(SDK, cls.unsigned, cls.signed, apk.ensure_keystore(cls.dir / "keys"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_dex_contains_the_player_and_both_activities(self):
        raw = self.dex.read_bytes()
        for name in (b"Lorg/k2c/port/PortActivity;", b"Lorg/k2c/port/SavesActivity;", b"Lorg/k2c/port/StartActivity;",
                     b"Lcom/unity3d/player/UnityPlayerActivity;",
                     b"Lcom/unity3d/player/UnityPlayer;"):
            self.assertIn(name, raw)

    def test_manifest_names_the_package_and_launch_activity(self):
        badging = apk.badging(SDK, self.signed)
        self.assertIn("package: name='org.k2c.test' versionCode='7' versionName='1.2.3'", badging)
        # The launcher entry is the start check (StartActivity: the cloud saves of a linked device,
        # docs/port/cloud-saves.md), which starts the game; the saves screen has its own entry.
        self.assertIn("launchable-activity: name='org.k2c.port.StartActivity'", badging)
        self.assertIn("launchable-activity: name='org.k2c.port.SavesActivity'", badging)
        self.assertNotIn("launchable-activity: name='org.k2c.port.PortActivity'", badging)
        self.assertIn("native-code: 'arm64-v8a'", badging)
        self.assertIn(f"minSdkVersion:'{androidshell.MIN_SDK}'", badging)

    def test_layout_matches_a_unity_android_build(self):
        with zipfile.ZipFile(self.signed) as archive:
            names = set(archive.namelist())
            self.assertIsNone(archive.testzip())
            for expected in ("AndroidManifest.xml", "resources.arsc", "classes.dex", "lib/arm64-v8a/libmain.so",
                             "lib/arm64-v8a/libunity.so", "assets/bin/Data/boot.config", "assets/bin/Data/level0",
                             "assets/bin/Data/Managed/Metadata/global-metadata.dat", "assets/config.json"):
                self.assertIn(expected, names)
            self.assertEqual(archive.getinfo("lib/arm64-v8a/libunity.so").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.getinfo("assets/bin/Data/level0").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.getinfo("assets/bin/Data/boot.config").compress_type, zipfile.ZIP_DEFLATED)

    def test_signed_apk_verifies_and_keeps_its_alignment(self):
        report = package.verify(SDK, self.signed)
        self.assertIn("Verified using v2 scheme (APK Signature Scheme v2): true", report)
        self.assertIn("Verified using v3 scheme (APK Signature Scheme v3): true", report)

    def test_tampering_is_detected(self):
        tampered = self.dir / "tampered.apk"
        raw = bytearray(self.signed.read_bytes())
        with zipfile.ZipFile(self.signed) as archive:
            info = archive.getinfo("assets/bin/Data/level0")
        raw[info.header_offset + 200] ^= 0xFF
        tampered.write_bytes(raw)
        with self.assertRaises(ToolError):
            package.verify(SDK, tampered)


if __name__ == "__main__":
    unittest.main()
