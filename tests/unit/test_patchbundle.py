# SPDX-License-Identifier: AGPL-3.0-or-later
"""Patch bundles (k2c/patchbundle.py): the manifest, the signature, the release file. No device,
no game files; the keys are made here and thrown away."""
import hashlib
import io
import json
import re
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from k2c import layout, patchbundle

ROOT = Path(__file__).resolve().parents[2]
KOTLIN = layout.ANDROID_PATCHER / "app" / "src" / "main" / "kotlin" / "org" / "k2c" / "patcher"
FILES = {"parts/mod/plan.json": b"{}", "k2c/phonebuild.py": b"print('new')\n", "k2c/__init__.py": b""}


def pack(files=None, **changes) -> bytes:
    options = {"patch_version": "0.1.1", "game_versions": ["2.5.0"], "min_patcher": "0.1.0", "protocol": 1, "notes": "Fixes."}
    options.update(changes)
    return patchbundle.pack(FILES if files is None else files, **options)


def crypto() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


class Manifest(unittest.TestCase):
    def test_a_bundle_lists_every_file_with_its_sum_and_reads_back(self):
        listing, files = patchbundle.read(pack())
        self.assertEqual(files, FILES)
        self.assertEqual(listing["patch_version"], "0.1.1")
        self.assertEqual(listing["game_versions"], ["2.5.0"])
        self.assertEqual(listing["files"]["k2c/phonebuild.py"], hashlib.sha256(FILES["k2c/phonebuild.py"]).hexdigest())
        self.assertNotIn("patch.json", listing["files"])

    def test_the_same_input_gives_the_same_bytes(self):
        self.assertEqual(pack(), pack(dict(reversed(list(FILES.items())))))
        self.assertNotEqual(pack(), pack(notes="Other."))

    def test_names_that_leave_the_folder_and_bad_versions_are_refused(self):
        for name in ("../k2c/x.py", "/k2c/x.py", "k2c//x.py", "k2c\\x.py", "patch.json", "k2c/./x.py"):
            with self.assertRaises(patchbundle.PatchError, msg=name):
                pack({name: b"x"})
        for version in ("", "one", "1.2.3.4.5", "v1.0"):
            with self.assertRaises(patchbundle.PatchError, msg=version):
                pack(patch_version=version)
        with self.assertRaises(patchbundle.PatchError):
            pack(game_versions=[])

    def test_a_bundle_that_does_not_match_its_manifest_is_refused(self):
        def rewritten(change) -> bytes:
            buffer = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(pack())) as source, zipfile.ZipFile(buffer, "w") as target:
                entries = {name: source.read(name) for name in source.namelist()}
                change(entries)
                for name, data in entries.items():
                    target.writestr(name, data)
            return buffer.getvalue()

        for what, change in (("a changed file", lambda e: e.update({"k2c/phonebuild.py": b"other"})),
                             ("an added file", lambda e: e.update({"k2c/extra.py": b"x"})),
                             ("a missing file", lambda e: e.pop("k2c/__init__.py")),
                             ("no manifest", lambda e: e.pop("patch.json")),
                             ("an unknown form", lambda e: e.update({"patch.json": json.dumps({"version": 99, "files": {}}).encode()}))):
            with self.assertRaises(patchbundle.PatchError, msg=what):
                patchbundle.read(rewritten(change))
        with self.assertRaises(patchbundle.PatchError):
            patchbundle.read(b"not a zip")

    def test_the_app_reads_the_keys_this_tool_writes(self):
        app = (KOTLIN / "Updates.kt").read_text(encoding="utf-8")
        listing, _ = patchbundle.read(pack())
        for key in ("patch_version", "game_versions", "min_patcher", "protocol", "notes", "files"):
            self.assertIn(key, listing)
            self.assertIn(f'"{key}"', app, key)
        # The release file: what the app reads of it (docs/patchers/patcher-versions.md, "Who reads what").
        for key in ("patcher", "android", "version", "page", "games", "patch", "protocol", "min_patcher", "note",
                    "bundle", "url", "bytes", "sha256", "signature", "min_version"):
            self.assertIn(f'"{key}"', app, key)
        # The same algorithm on both sides.
        self.assertIn('Signature.getInstance("SHA256withECDSA")', app)
        self.assertIn('KeyFactory.getInstance("EC")', app)

    def test_the_protocol_version_is_the_mods(self):
        source = (layout.MOD / "K2C.Mod" / "Net" / "Session.cs").read_text(encoding="utf-8")
        self.assertEqual(patchbundle.mod_protocol(), int(re.search(r"ModNetVersion = (\d+);", source).group(1)))
        # The phone patcher refuses a downloaded patch with a lower protocol than its own (PatchOverlay).
        overlay = (layout.ANDROID_PATCHER / "app" / "src" / "main" / "java" / "org" / "k2c" / "patcher"
                   / "PatchOverlay.java").read_text(encoding="utf-8")
        self.assertIn(f"static final int PROTOCOL = {patchbundle.mod_protocol()};", overlay)


@unittest.skipUnless(crypto(), "the Python package 'cryptography' is not installed")
class Signature(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.private, self.public = patchbundle.keygen(Path(self.folder.name) / "key")

    def test_a_signed_bundle_verifies_and_a_changed_one_does_not(self):
        data = pack()
        signature = patchbundle.sign(data, self.private)
        self.assertTrue(patchbundle.verify(data, signature, self.public))
        self.assertFalse(patchbundle.verify(data + b"\0", signature, self.public))
        self.assertFalse(patchbundle.verify(data, patchbundle.sign(pack(notes="Other."), self.private), self.public))
        self.assertFalse(patchbundle.verify(data, "not base64 !!", self.public))
        _, other = patchbundle.keygen(Path(self.folder.name) / "other")
        self.assertFalse(patchbundle.verify(data, signature, other))

    def test_a_key_is_never_replaced_and_the_private_half_is_not_the_public_file(self):
        with self.assertRaises(patchbundle.PatchError):
            patchbundle.keygen(self.private.parent)
        self.assertIn("BEGIN PUBLIC KEY", self.public.read_text(encoding="ascii"))
        self.assertNotIn("PRIVATE", self.public.read_text(encoding="ascii"))
        self.assertIn("BEGIN PRIVATE KEY", self.private.read_text(encoding="ascii"))

    def test_a_release_folder_holds_the_bundle_its_signature_and_the_release_file(self):
        out = Path(self.folder.name) / "release"
        apk, zipped = Path(self.folder.name) / "k2c-patcher-0.1.0.apk", Path(self.folder.name) / "k2c-patcher-0.1.0-windows-x64.zip"
        apk.write_bytes(b"apk")
        zipped.write_bytes(b"zip!")
        release = patchbundle.make(out, self.private, "https://example.org/k2c/", patch_version="0.1.1",
                                   game_versions=["2.5.0"], min_patcher="0.1.0", protocol=1, notes="Fixes.", files=FILES,
                                   patcher_version="0.1.0", patcher_page="https://example.org/patcher",
                                   downloads={"android": apk, "pc": zipped}, download_url="https://example.org/dl/")
        self.assertEqual(sorted(path.name for path in out.iterdir()),
                         ["k2c-patch-2.5.0-0.1.1.zip", "k2c-patch-2.5.0-0.1.1.zip.sig", "release.json"])
        written = (out / "release.json").read_bytes()
        self.assertNotIn(b"\r", written)
        self.assertEqual(json.loads(written), release)
        self.assertEqual(patchbundle.check_release(release), [])
        self.assertEqual(set(release), {"patcher", "games"})
        self.assertEqual(release["patcher"]["version"], "0.1.0")
        self.assertEqual(release["patcher"]["page"], "https://example.org/patcher")
        self.assertEqual(release["patcher"]["android"],
                         {"version": "0.1.0", "file": apk.name, "url": "https://example.org/dl/" + apk.name, "bytes": 3,
                          "sha256": hashlib.sha256(b"apk").hexdigest()})
        self.assertEqual(release["patcher"]["pc"]["bytes"], 4)
        entry = release["games"]["2.5.0"]
        data = (out / "k2c-patch-2.5.0-0.1.1.zip").read_bytes()
        self.assertEqual((entry["patch"], entry["min_patcher"], entry["protocol"], entry["note"]), ("0.1.1", "0.1.0", 1, "Fixes."))
        bundle = entry["bundle"]
        self.assertEqual(bundle["url"], "https://example.org/k2c/k2c-patch-2.5.0-0.1.1.zip")
        self.assertEqual((bundle["bytes"], bundle["sha256"]), (len(data), hashlib.sha256(data).hexdigest()))
        self.assertTrue(patchbundle.verify(data, bundle["signature"], self.public))
        self.assertEqual((out / "k2c-patch-2.5.0-0.1.1.zip.sig").read_text(encoding="ascii").strip(), bundle["signature"])
        self.assertEqual(bundle["key_id"], patchbundle.key_id(self.public))
        self.assertEqual(bundle["key_id"], patchbundle.key_id(self.private))
        self.assertEqual(patchbundle.main(["verify", str(out / "k2c-patch-2.5.0-0.1.1.zip"), "--signature",
                                           str(out / "k2c-patch-2.5.0-0.1.1.zip.sig"), "--key", str(self.public)]), 0)
        self.assertEqual(patchbundle.main(["check", str(out / "release.json")]), 0)
        with self.assertRaises(patchbundle.PatchError):     # files to list without an address to serve them
            patchbundle.make(Path(self.folder.name) / "again", self.private, "https://example.org/k2c/", patch_version="0.1.1",
                             game_versions=["2.5.0"], min_patcher="0.1.0", protocol=1, files=FILES, downloads={"android": apk})

    def test_the_least_patcher_fields_and_one_input_for_min_patcher(self):
        out = Path(self.folder.name) / "least"
        apk, zipped = Path(self.folder.name) / "p.apk", Path(self.folder.name) / "p.zip"
        apk.write_bytes(b"apk")
        zipped.write_bytes(b"zip!")
        common = dict(patch_version="0.2.0", game_versions=["2.5.0"], protocol=1, files=FILES,
                      patcher_version="0.3.0", download_url="https://example.org/dl/")
        release = patchbundle.make(out, self.private, "https://example.org/k2c/", min_patcher="0.3.0",
                                   downloads={"android": apk, "pc": zipped}, min_version="0.2.0",
                                   min_versions={"android": "0.3.0"}, **common)
        self.assertEqual(release["patcher"]["min_version"], "0.2.0")
        self.assertEqual(release["patcher"]["android"]["min_version"], "0.3.0")
        self.assertNotIn("min_version", release["patcher"]["pc"])
        self.assertEqual(patchbundle.check_release(release), [])
        # games.<V>.min_patcher and the bundle's manifest: written from the one input.
        listing, _ = patchbundle.read((out / "k2c-patch-2.5.0-0.2.0.zip").read_bytes())
        self.assertEqual(listing["min_patcher"], "0.3.0")
        self.assertEqual(release["games"]["2.5.0"]["min_patcher"], listing["min_patcher"])
        # None given: no field at all (a release that forces nobody).
        plain = patchbundle.make(Path(self.folder.name) / "plain", self.private, "https://example.org/k2c/",
                                 min_patcher="0.1.0", **common)
        self.assertNotIn("min_version", json.dumps(plain))
        # Refused before anything is written.
        for what, options in (
                ("a platform override without its download", dict(min_versions={"pc": "0.3.0"})),
                ("a least patcher no release reaches", dict(min_version="0.4.0")),
                ("not a version", dict(min_version="soon")),
                ("a suffix", dict(min_version="0.3.0-rc")),
                ("a patch no released patcher can apply", dict(min_patcher="0.4.0"))):
            folder = Path(self.folder.name) / "refused"
            options = {"min_patcher": "0.1.0", **options}
            with self.assertRaises(patchbundle.PatchError, msg=what):
                patchbundle.make(folder, self.private, "https://example.org/k2c/", **options, **common)
            self.assertFalse(folder.exists(), what)
        # The command line.
        with unittest.mock.patch.object(patchbundle, "patch_files", return_value=FILES), \
                unittest.mock.patch.object(patchbundle, "check_parts"), \
                unittest.mock.patch("sys.stdout", new_callable=io.StringIO):
            code = patchbundle.main(["make", "--key", str(self.private), "--out", str(Path(self.folder.name) / "cli"),
                                     "--base-url", "https://example.org/k2c", "--patch-version", "0.2.0",
                                     "--min-patcher", "0.1.0", "--patcher-version", "0.3.0", "--pc", str(zipped),
                                     "--download-url", "https://example.org/dl", "--min-version", "0.2.0",
                                     "--min-version-pc", "0.3.0"])
        self.assertEqual(code, 0)
        written = json.loads((Path(self.folder.name) / "cli" / "release.json").read_text(encoding="utf-8"))
        self.assertEqual((written["patcher"]["min_version"], written["patcher"]["pc"]["min_version"]), ("0.2.0", "0.3.0"))
        self.assertEqual(patchbundle.main(["check", str(Path(self.folder.name) / "cli" / "release.json")]), 0)

    def test_no_private_key_is_in_the_repository(self):
        tracked = [ROOT / "k2c", layout.APPS, layout.PORT, layout.SERVICES, ROOT / "tests", layout.DOCS]
        left = {"build", ".gradle", "__pycache__"}
        for place in tracked:
            for path in place.rglob("*"):
                if path.is_file() and not left & set(path.parts) and path.suffix in (".pem", ".key", ".p12", ".jks", ".keystore"):
                    self.fail(f"a key file in the tree: {path}")


class ReleaseFile(unittest.TestCase):
    """The one form of release.json (docs/patchers/patcher-versions.md): the checker, the site's
    sample, the game's reader and the site's reader agree."""

    GOOD = {"patcher": {"version": "1.0.0", "page": "https://example.org/p",
                        "android": {"version": "1.0.0", "file": "a.apk", "url": "https://example.org/a.apk", "bytes": 5,
                                    "sha256": "a" * 64}},
            "games": {"2.5.0": {"patch": "0.1.1", "protocol": 1, "min_patcher": "1.0.0", "note": "Fixes.",
                                "bundle": {"url": "https://example.org/b.zip", "bytes": 12, "sha256": "b" * 64,
                                           "signature": "c2ln", "key_id": "c" * 64}}}}

    def test_the_checker_takes_a_good_file_and_names_what_is_wrong(self):
        self.assertEqual(patchbundle.check_release(self.GOOD), [])
        self.assertEqual(patchbundle.check_release({**self.GOOD, "about": "x", "sample": True, "later": [1]}), [])
        bad = json.loads(json.dumps(self.GOOD))
        bad["games"]["2.5.0"]["patch"] = "0.1.1-dev"
        bad["games"]["2.5.0"]["bundle"]["url"] = "http://example.org/b.zip"
        bad["patcher"]["android"]["sha256"] = "AB"
        problems = patchbundle.check_release(bad)
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("games.2.5.0.patch" in line for line in problems))
        self.assertEqual(patchbundle.check_release({"patcher": {"version": "1.0.0"}, "patches": {}}), ['no "games" object'])
        self.assertEqual(patchbundle.check_release([]), ["it is not a JSON object"])
        unsigned = json.loads(json.dumps(self.GOOD))
        del unsigned["games"]["2.5.0"]["bundle"]["signature"]
        self.assertEqual(patchbundle.check_release(unsigned), [], "a reader then fetches <url>.sig")

    def test_the_least_patcher_still_allowed_to_build(self):
        def problems(change):
            value = json.loads(json.dumps(self.GOOD))
            value["patcher"]["pc"] = {"version": "0.9.0", "file": "p.zip", "url": "https://example.org/p.zip",
                                      "bytes": 4, "sha256": "d" * 64, "min_version": "0.9.0"}
            change(value["patcher"])
            return patchbundle.check_release(value)

        self.assertEqual(problems(lambda p: p.update(min_version="1.0.0")), [])
        self.assertEqual(problems(lambda p: p.update(min_version="0.5")), [])
        self.assertEqual(problems(lambda p: p["android"].update(min_version="1.0.0")), [])
        for change, wanted in (
                (lambda p: p.update(min_version="1.0.1"), "patcher.min_version 1.0.1 is newer than patcher.version"),
                (lambda p: p.update(min_version="1.0.0-rc"), "patcher.min_version is not a release version"),
                (lambda p: p.update(min_version=1), "patcher.min_version is not a release version"),
                (lambda p: p["android"].update(min_version="1.1.0"),
                 "patcher.android.min_version 1.1.0 is newer than patcher.android.version"),
                (lambda p: p["pc"].update(min_version="x"), "patcher.pc.min_version is not a release version"),
                # The general one above a platform's newest download, without that platform's own.
                (lambda p: (p.update(min_version="1.0.0"), p["pc"].pop("min_version")),
                 "patcher.min_version 1.0.0 is newer than patcher.pc.version 0.9.0")):
            found = problems(change)
            self.assertTrue(found)
            self.assertTrue(any(wanted in line for line in found), found)
        # A patch that needs a patcher newer than the release's newest: no patcher could apply it.
        value = json.loads(json.dumps(self.GOOD))
        value["games"]["2.5.0"]["min_patcher"] = "1.0.1"
        self.assertEqual(len(patchbundle.check_release(value)), 1)

    def test_the_sites_sample_is_a_release_file(self):
        sample = json.loads((layout.SITE / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(patchbundle.check_release(sample), [])
        self.assertEqual(patchbundle.main(["check", str(layout.SITE / "release.json")]), 0)

    def test_the_writer_the_sample_and_the_games_reader_name_the_same_members(self):
        written = patchbundle.release_json(
            {"2.5.0": patchbundle.offer(pack(), "c2ln", "https://example.org/b.zip", "c" * 64)}, "1.0.0",
            "https://example.org/p")
        sample = json.loads((layout.SITE / "release.json").read_text(encoding="utf-8"))

        def shape(value):
            return {key: shape(item) for key, item in value.items()} if isinstance(value, dict) else type(value).__name__

        self.assertEqual(shape(written["games"]["2.5.0"]), shape(sample["games"]["2.5.3"]))
        self.assertLessEqual(set(written["patcher"]), set(sample["patcher"]))
        # The game (VersionRules.cs, ReleaseEntry) documents its form and reads games.<version>.patch and .protocol.
        rules = (layout.MOD / "K2C.Mod" / "Net" / "VersionRules.cs").read_text(encoding="utf-8")
        documented = re.search(r"<c>(\{.*?\})</c>", rules).group(1)
        self.assertIn('"games":{"2.5.0":{"patch":"0.1.1","protocol":1', documented)
        for name in ('"games"', '"patch"', '"protocol"'):
            self.assertIn(f'TryGetValue({name}', rules, name)
        for release in (written, sample):
            entry = next(iter(release["games"].values()))
            self.assertIsInstance(entry["patch"], str)
            self.assertIsInstance(entry["protocol"], int)
        # The site (get.js) reads patcher.<android|pc> and games.<version>.patch.
        site = (layout.SITE / "js" / "get.js").read_text(encoding="utf-8")
        for member in ("release.patcher[kind]", "release.games", "games[game].patch", "item.sha256", "item.bytes",
                       "item.file", "item.url"):
            self.assertIn(member, site, member)


if __name__ == "__main__":
    unittest.main()
