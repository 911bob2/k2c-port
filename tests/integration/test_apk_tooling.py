# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercises the real Android build-tools on a tiny synthetic APK (no game files needed)."""
import os
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from k2c import apk
from k2c.androidsdk import AndroidSdk, ToolError

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="org.example.k2ctest">
    <application android:label="k2c test" android:hasCode="false" />
</manifest>
"""


def locate_sdk():
    try:
        return AndroidSdk.locate()
    except ToolError:
        return None


@unittest.skipIf(locate_sdk() is None, "Android SDK build-tools not installed")
class ApkTooling(unittest.TestCase):
    def setUp(self):
        self.sdk = locate_sdk()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def build(self, payload: list[tuple[str, bytes]]) -> Path:
        manifest = self.dir / "AndroidManifest.xml"
        manifest.write_text(MANIFEST, encoding="utf-8")
        unsigned = self.dir / "unsigned.apk"
        apk.link_manifest(self.sdk, manifest, unsigned, version_code=7, version_name="1.2.3", min_sdk=26, target_sdk=36)
        entries = []
        for name, data in payload:
            source = self.dir / "payload" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(data)
            entries.append((source, name))
        apk.add_payload(unsigned, entries)
        signed = self.dir / "signed.apk"
        apk.align_and_sign(self.sdk, unsigned, signed, apk.ensure_keystore(self.dir / "keys"))
        return signed

    def test_built_apk_verifies_and_reports_its_identity(self):
        signed = self.build([("assets/bin/Data/sample.resource", b"\x01" * 5000), ("assets/readme.txt", b"hello " * 200)])
        report = apk.verify(self.sdk, signed)
        self.assertIn("Verified using v2 scheme (APK Signature Scheme v2): true", report)
        self.assertIn("CN=k2c local build", report)
        badging = apk.badging(self.sdk, signed)
        self.assertIn("package: name='org.example.k2ctest' versionCode='7' versionName='1.2.3'", badging)

    def test_payload_compression_follows_content_type(self):
        signed = self.build([("assets/bin/Data/sample.resource", b"\x01" * 5000), ("assets/readme.txt", b"hello " * 200)])
        with zipfile.ZipFile(signed) as archive:
            self.assertEqual(archive.getinfo("assets/bin/Data/sample.resource").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.getinfo("assets/readme.txt").compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(archive.read("assets/readme.txt"), b"hello " * 200)

    def test_tampering_breaks_verification(self):
        # A stored (uncompressed) entry, so its bytes can be found and altered in place.
        signed = self.build([("assets/payload.resource", b"original content " * 50)])
        data = bytearray(signed.read_bytes())
        position = data.find(b"original content")
        self.assertGreater(position, 0)
        data[position:position + 8] = b"TAMPERED"
        signed.write_bytes(bytes(data))
        with self.assertRaises(ToolError):
            apk.verify(self.sdk, signed)

    def test_keystore_is_created_once_and_reused(self):
        first = apk.ensure_keystore(self.dir / "keys")
        second = apk.ensure_keystore(self.dir / "keys")
        self.assertEqual(first.password, second.password)
        self.assertTrue(first.path.is_file())

    def test_half_a_key_is_an_error_not_a_reason_for_a_new_key(self):
        created = apk.ensure_keystore(self.dir / "keys")
        original = created.path.read_bytes()
        (self.dir / "keys" / "k2c-local.pass").unlink()
        with self.assertRaisesRegex(ToolError, "incomplete"):
            apk.ensure_keystore(self.dir / "keys")
        self.assertEqual(created.path.read_bytes(), original, "the remaining half was replaced")
        (self.dir / "keys" / "k2c-local.pass").write_text(created.password, encoding="ascii")
        created.path.unlink()
        with self.assertRaisesRegex(ToolError, "incomplete"):
            apk.ensure_keystore(self.dir / "keys")

    def test_a_key_in_the_old_location_is_moved_not_replaced(self):
        old = apk.ensure_keystore(self.dir / "old-cache" / "keys")
        original = old.path.read_bytes()
        moved = apk.ensure_keystore(self.dir / "new-data" / "keys", self.dir / "old-cache" / "keys")
        self.assertEqual((moved.password, moved.path.read_bytes()), (old.password, original))
        self.assertEqual(moved.path.parent, self.dir / "new-data" / "keys")
        self.assertFalse(old.path.exists())

    def test_the_key_password_never_appears_on_a_command_line(self):
        seen = []
        real_run = apk.run

        def recording(cmd, *args, **kwargs):
            seen.append([str(part) for part in cmd])
            return real_run(cmd, *args, **kwargs)

        with unittest.mock.patch.object(apk, "run", recording):
            created = apk.ensure_keystore(self.dir / "keys")
        self.assertTrue(seen)
        self.assertFalse(any(created.password in part for command in seen for part in command))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_the_key_is_readable_by_its_owner_only(self):
        created = apk.ensure_keystore(self.dir / "keys")
        folder = self.dir / "keys"
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(created.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((folder / "k2c-local.pass").stat().st_mode & 0o777, 0o600)

    def test_duplicate_entries_are_refused(self):
        with self.assertRaises(ToolError):
            self.build([("assets/a.txt", b"1"), ("assets/a.txt", b"2")])


if __name__ == "__main__":
    unittest.main()
