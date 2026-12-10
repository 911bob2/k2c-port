# SPDX-License-Identifier: AGPL-3.0-or-later
"""The device-tool helpers of k2c/phonetools.py that need no device, SDK or game copy."""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c import phonetools


class PackageCacheNames(unittest.TestCase):
    def test_a_version_with_an_epoch_gets_a_name_windows_can_keep(self):
        self.assertEqual(phonetools.deb_cache_name("dists/stable/main/binary-aarch64/openssl_1:3.6.5_aarch64.deb"),
                         "openssl_1_3.6.5_aarch64.deb")
        self.assertEqual(phonetools.deb_cache_name("pool/main/z/zlib/zlib_1.4_x86_64.deb"), "zlib_1.4_x86_64.deb")
        # Two architectures of one package never share a file.
        names = {phonetools.deb_cache_name(f"pool/openssl_1:3.6.5_{arch}.deb") for arch in ("aarch64", "x86_64")}
        self.assertEqual(len(names), 2)
        self.assertFalse(any(":" in name for name in names))


class ArtBundle(unittest.TestCase):
    def test_dex_and_resources_are_kept_classes_and_signatures_are_not(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            with zipfile.ZipFile(folder / "dex.zip", "w") as dex:
                dex.writestr("classes.dex", b"dex-one")
                dex.writestr("classes2.dex", b"dex-two")
            with zipfile.ZipFile(folder / "tool.jar", "w") as jar:
                jar.writestr("org/tool/Main.class", b"\xca\xfe\xba\xbe")
                jar.writestr("org/tool/messages.properties", b"hello=1")
                jar.writestr("org/tool/parser1.rsc", b"\0\1\2")
                jar.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n")
                jar.writestr("META-INF/ECLIPSE_.SF", b"signature")
                jar.writestr("META-INF/ECLIPSE_.RSA", b"signature")
                jar.writestr("META-INF/services/org.tool.Service", b"org.tool.Main")
            counts = phonetools.art_bundle(folder / "dex.zip", folder / "tool.jar", folder / "out" / "tool.jar")
            with zipfile.ZipFile(folder / "out" / "tool.jar") as bundle:
                names = sorted(bundle.namelist())
                self.assertEqual(bundle.read("classes2.dex"), b"dex-two")
            self.assertEqual(names, ["META-INF/services/org.tool.Service", "classes.dex", "classes2.dex",
                                     "org/tool/messages.properties", "org/tool/parser1.rsc"])
            self.assertEqual((counts["dex"], counts["resources"]), (2, 3))


class DeviceLines(unittest.TestCase):
    def test_patch_line_names_every_plan_in_order_and_joins_the_dlc_as_the_pc_build_does(self):
        line = phonetools.patch_line("/r", "/r/managed", "/r/engine", "/r/prebuilt/K2C.Mod.dll",
                                     ["/r/plans/plan.json", "/r/plans/android.json"], "/r/out",
                                     [1708680, 2736340], "wss://relay.example.org", "2.5.0")
        self.assertIn("/r/phonepatch/k2c-phonepatch patch --managed /r/managed --engine /r/engine", line)
        self.assertIn("--plan /r/plans/plan.json --plan /r/plans/android.json --out /r/out", line)
        self.assertIn("--owned-dlc 1708680+2736340 --relay wss://relay.example.org --game-version 2.5.0", line)
        self.assertIn("HOME=/r/tmp TMPDIR=/r/tmp", line)

    def test_patch_line_without_dlc_or_relay(self):
        line = phonetools.patch_line("/r", "m", "e", "mod", ["p"], "o", [], None, None)
        self.assertIn("--owned-dlc +", line)        # an empty list still sets the value: no DLC
        self.assertNotIn("--relay", line)
        self.assertNotIn("--game-version", line)

    def test_sign_line_matches_the_pc_build_and_keeps_the_password_off_the_command_line(self):
        line = phonetools.sign_line("/t", "/k/key.p12", "/w/unsigned.apk", "/w/game.apk")
        self.assertIn("--ks-pass env:K2C_KS_PASS --key-pass env:K2C_KS_PASS", line)
        self.assertNotIn("pass:", line)
        for flag in ("--v1-signing-enabled false", "--v2-signing-enabled true", "--v3-signing-enabled true",
                     "--v4-signing-enabled false", "--alignment-preserved true", "--ks-type PKCS12",
                     "--ks-key-alias k2c", "--out /w/game.apk /w/unsigned.apk"):
            self.assertIn(flag, line)
        self.assertIn("-cp /t/apksigner.jar com.android.apksigner.ApkSignerTool sign", line)

    def test_d8_line_with_and_without_the_platform_library(self):
        with_library = phonetools.d8_line("/t", ["unity.jar", "A.class", "own.dex"], "/o", "/sdk/android.jar")
        self.assertIn("com.android.tools.r8.D8 --release --min-api 25 --lib /sdk/android.jar --output /o "
                      "unity.jar A.class own.dex", with_library)
        self.assertNotIn("--lib", phonetools.d8_line("/t", ["unity.jar"], "/o", None))

    def test_ecj_line_compiles_for_java_8_without_annotation_processing(self):
        line = phonetools.ecj_line("/t", ["UnityPlayerActivity.java"], "/sdk/android.jar", "unity.jar", "/o")
        self.assertIn("org.eclipse.jdt.internal.compiler.batch.Main -source 1.8 -target 1.8", line)
        self.assertIn("-proc:none -bootclasspath /sdk/android.jar -classpath unity.jar -d /o UnityPlayerActivity.java", line)


class Dexdump(unittest.TestCase):
    TEXT = """Class #0            -
  Class descriptor  : 'Lorg/k2c/port/PortActivity;'
  Static fields     -
    #0              : (in Lorg/k2c/port/PortActivity;)
      name          : 'TAG'
      type          : 'Ljava/lang/String;'
  Instance fields   -
  Direct methods    -
    #0              : (in Lorg/k2c/port/PortActivity;)
      name          : '<init>'
      type          : '()V'
  Virtual methods   -
    #0              : (in Lorg/k2c/port/PortActivity;)
      name          : 'onCreate'
      type          : '(Landroid/os/Bundle;)V'
Class #1            -
  Class descriptor  : 'Lorg/k2c/port/Other;'
"""

    def test_classes_methods_and_fields_are_told_apart(self):
        members = phonetools.parse_dexdump(self.TEXT)
        self.assertEqual(members["classes"], {"Lorg/k2c/port/PortActivity;", "Lorg/k2c/port/Other;"})
        self.assertEqual(members["fields"], {("Lorg/k2c/port/PortActivity;", "TAG", "Ljava/lang/String;")})
        self.assertEqual(members["methods"], {("Lorg/k2c/port/PortActivity;", "<init>", "()V"),
                                              ("Lorg/k2c/port/PortActivity;", "onCreate", "(Landroid/os/Bundle;)V")})


class EarlierHelpers(unittest.TestCase):
    def test_response_file_paths_are_mapped_and_options_dropped_and_added(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "in.rsp").write_text("--out=C:/work/out\n--compile-cpp\n\n--directory=C:/work/linked\n",
                                           encoding="utf-8")
            phonetools.rewrite_rsp(folder / "in.rsp", folder / "out.rsp", [("C:/work", "/data/k2c")],
                                   ["--compile-cpp", "--directory"], ["--assembly=/data/k2c/linked/A.dll"])
            self.assertEqual((folder / "out.rsp").read_text(encoding="utf-8").splitlines(),
                             ["--out=/data/k2c/out", "--assembly=/data/k2c/linked/A.dll"])

    def test_host_is_patched_with_the_tool_name_and_keeps_its_size(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "apphost").write_bytes(b"head" + phonetools.APPHOST_PLACEHOLDER + b"tail")
            phonetools.patch_apphost(folder / "apphost", folder / "tool", "k2c-phonepatch.dll")
            patched = (folder / "tool").read_bytes()
            self.assertEqual(len(patched), len(b"head" + phonetools.APPHOST_PLACEHOLDER + b"tail"))
            self.assertTrue(patched.startswith(b"headk2c-phonepatch.dll\0"))
            (folder / "other").write_bytes(b"no placeholder here")
            with self.assertRaises(SystemExit):
                phonetools.patch_apphost(folder / "other", folder / "tool2", "x.dll")

    def test_package_closure_follows_dependencies_and_takes_the_first_alternative(self):
        index = {"clang": {"Depends": "libllvm (>= 21), lld | binutils"}, "libllvm": {"Depends": "zlib"},
                 "lld": {}, "zlib": {}, "binutils": {}}
        self.assertEqual(phonetools._termux_closure(index, ["clang"]), ["clang", "libllvm", "lld", "zlib"])
        with self.assertRaises(SystemExit):
            phonetools._termux_closure(index, ["missing"])

    def test_the_shipped_mod_is_built_without_debug_data(self):
        # With debug data the assembly carries the build machine's folder (docs/patchers/phone-patcher-tools.md).
        self.assertEqual(phonetools.PREBUILT_MOD_PROPERTIES, {"DebugType": "none", "DebugSymbols": "false"})

    def test_the_key_makers_entry_point_never_takes_the_password_as_an_argument(self):
        source = phonetools.KEYGEN_ENV_SOURCE.read_text(encoding="utf-8")
        self.assertIn("package org.k2c.phone;", source)
        self.assertIn('System.getenv(VARIABLE)', source)
        self.assertIn('VARIABLE = "K2C_KS_PASS"', source)
        self.assertIn("args.length != 2", source)                  # a command and the file, nothing else
        self.assertNotIn("args[2]", source)
        self.assertIn("KeyGen.create(store, password)", source)    # the one key maker, not a second one
        self.assertNotIn("println(secret", source)
        self.assertTrue(phonetools.KEYGEN_SOURCE.is_file())


if __name__ == "__main__":
    unittest.main()
