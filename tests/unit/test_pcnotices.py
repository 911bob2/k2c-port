# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's NOTICES.txt (k2c/pcnotices.py) on a made-up package folder, and the release
writing it into the zip."""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import notices, pcnotices, release
from k2c.pcpatcher import PACKAGING_PINS


def touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class PcNotices(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.package = self.root / "package"
        internal = self.package / "_internal"
        touch(self.package / "K2C_Patcher_cli.exe")
        touch(internal / "python314.dll")
        touch(internal / "tcl86t.dll")
        touch(internal / "UnityPy" / "__init__.pyc")
        touch(internal / "unitypy-1.25.4.dist-info" / "METADATA")
        touch(internal / "lz4" / "__init__.pyc")
        touch(internal / "PIL" / "__init__.pyc")
        touch(self.package / "parts" / "phonepatch" / "coreclr.dll")
        # The assembly's AssemblyCopyright value, as UTF-8 in its blob heap.
        cecil = self.package / "parts" / "phonepatch" / "Mono.Cecil.dll"
        cecil.write_bytes(b"MZ\0\0CopyrightAttribute\0\x20Copyright \xc2\xa9 2008 - 2018 Jb Evain\0\0")
        touch(self.package / "parts" / "phonepatch" / "k2c-phonepatch.deps.json", json.dumps({"libraries": {
            "k2c-phonepatch/1.0.0": {}, "runtimepack.Microsoft.NETCore.App.Runtime.win-x64/8.0.34": {},
            "Mono.Cecil/0.11.6": {}}}))
        touch(self.package / "parts" / "lib" / "arm64-v8a" / "libk2c_rtc.so")
        # The packaging environment: a package's licence file, Python's LICENSE.txt, the NuGet cache.
        self.site = self.root / "site-packages"
        touch(self.site / "pillow-13.0.0.dist-info" / "licenses" / "LICENSE", "Pillow licence text for the test")
        touch(self.site / "lz4-4.4.5.dist-info" / "LICENSE", "lz4 licence text for the test")
        self.python = self.root / "python"
        touch(self.python / "LICENSE.txt", "PSF licence\nTcl: copyrighted by the Regents of the University of\nCalifornia")
        self.nuget = self.root / "nuget"
        touch(self.nuget / "microsoft.netcore.app.runtime.win-x64" / "8.0.34" / "THIRD-PARTY-NOTICES.TXT", ".NET notices")

    def text(self) -> tuple[str, dict]:
        return pcnotices.notices(self.package, [self.site], self.python, self.nuget)

    def test_what_is_in_the_package_is_listed_with_its_version(self):
        text, report = self.text()
        flat = " ".join(text.split())
        listed = {item["name"]: item["version"] for item in report["listed"]}
        pins = pcnotices.requirement_pins()
        self.assertEqual(listed["Python"], "3.14")
        self.assertEqual(listed["Tcl/Tk"], "8.6")
        self.assertEqual(listed["UnityPy"], "1.25.4")                       # its .dist-info in the package
        self.assertEqual(listed["Pillow"], "13.0.0")                        # the packaging environment's
        self.assertEqual(listed["python-lz4"], pins["lz4"])
        pyinstaller = next(pin for pin in PACKAGING_PINS if pin.startswith("pyinstaller=="))
        self.assertEqual(listed["PyInstaller bootloader"], pyinstaller.split("==")[1])
        self.assertEqual((listed[".NET runtime"], listed["Mono.Cecil"]), ("8.0.34", "0.11.6"))
        self.assertNotIn("FMOD", flat, "the package carries no FMOD (k2c.webaudio needs none)")
        for absent in ("cryptography", "psutil", "attrs"):
            self.assertNotIn(absent, listed, "only what the package holds")
        self.assertIn("Licence: MIT-CMU", flat)
        self.assertIn("GPL-2.0-or-later WITH Bootloader-exception", flat)
        self.assertIn(f"Source code: {notices.load()['project']['source']}", flat)
        self.assertIn("libk2c_rtc.so", flat)
        self.assertIn("libdatachannel", flat)

    def test_licence_texts_come_with_it_and_the_missing_ones_are_named(self):
        text, report = self.text()
        for body in ("Pillow licence text for the test", "lz4 licence text for the test", "PSF licence", ".NET notices"):
            self.assertIn(body, text)
        self.assertIn("Licence text: in Python's LICENSE.txt, below.", text)
        self.assertNotIn("Tcl/Tk", report["texts_missing"])
        self.assertNotIn("Mono.Cecil", report["texts_missing"])

    def test_mono_cecil_comes_with_its_copyright_line_and_the_mit_text(self):
        text, report = self.text()
        line = "Copyright \u00a9 2008 - 2018 Jb Evain"
        self.assertEqual(pcnotices.dll_copyright(self.package / "parts" / "phonepatch" / "Mono.Cecil.dll"), line)
        mit = notices.load_patcher_texts()["texts"]["MIT"]["text"]
        self.assertIn(f"{line}\n\n{mit}", text)
        self.assertNotIn("Mono.Cecil", report["texts_missing"])
        self.assertIn("Mono.Cecil: Mono.Cecil.dll (MIT)", report["texts"])

    def test_no_fmod_part_is_listed(self):
        names = " ".join(part.name + " " + " ".join(part.markers) for part in pcnotices.PARTS).lower()
        self.assertNotIn("fmod", names)

    def test_every_pinned_package_of_the_pipeline_is_known(self):
        known = {pcnotices._norm(part.dist) for part in pcnotices.PARTS if part.dist}
        for name in pcnotices.requirement_pins(pcnotices.REQUIREMENTS):
            if name in {pcnotices._norm(pin.split("==")[0]) for pin in PACKAGING_PINS}:
                continue                         # packaging tools: only PyInstaller's starter ships
            self.assertIn(name, known, f"requirements.txt pins {name}: list it in k2c/pcnotices.py PARTS")
        for part in pcnotices.PARTS:
            self.assertTrue(part.home.startswith("https://"), part.name)
            self.assertTrue(part.licence and part.markers and part.source, part.name)

    def test_the_release_writes_it_into_the_zip(self):
        settings = release.Settings(out=self.root / "out", work=self.root / "work")
        package = settings.work / "pc-package"
        package.parent.mkdir(parents=True)
        self.package.rename(package)
        sources = {"site_packages": [self.site], "python_home": self.python, "nuget": self.nuget}
        with mock.patch.object(release, "check_zip", return_value={"checked": True}), \
                mock.patch.object(release, "zip_name", return_value="k2c.zip"), \
                mock.patch.object(pcnotices, "packaging_sources", return_value=sources):
            result = release.do_zip(settings, release.Step("zip"), say=lambda *_: None)
        self.assertGreater(result["notices"]["parts"], 5)
        with zipfile.ZipFile(settings.out / "k2c.zip") as archive:
            self.assertIn(pcnotices.NAME, archive.namelist())
            self.assertIn("Pillow licence text for the test", archive.read(pcnotices.NAME).decode("utf-8"))
        self.assertIn("k2c/pcnotices.py", release.SOURCES["zip"])


if __name__ == "__main__":
    unittest.main()
