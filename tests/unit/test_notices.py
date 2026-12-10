# SPDX-License-Identifier: AGPL-3.0-or-later
"""The list of third-party software (apps/site/design/licences.json) and the notices built from it.

The list must name everything players receive: every source k2c/rtc.py pins for the native
library, every module the server's binaries link (go.mod, and ``go list -deps`` when Go is here),
every font k2c/sitefonts.py fetches, every library of the phone patcher's own code (its Gradle
build and steam-libs.json). Adding one of those without its entry fails here. A synthetic
APK, assembled by the build's own packer with the build's own notice assets, must carry the
port's licence and source offer and name every component, with their licence texts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from k2c import layout
from k2c import build, notices, rtc, sitefonts
from k2c import package as packer
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]
BACKEND = layout.RELAY
STUN = layout.STUN
#: Modules in services/relay/go.mod that no binary of the image links (GOOS=linux, CGO_ENABLED=0, as the
#: Dockerfile builds): two that modernc.org/libc lists for other systems.
#: With Go installed the test checks this against ``go list -deps``.
NOT_LINKED = {"github.com/mattn/go-isatty", "github.com/ncruces/go-strftime"}
PATCHER = ROOT / "apps" / "android-patcher"
#: The project's repository: the source address every notice names.
SOURCE = "https://github.com/911bob2/k2c-port"


def go_mod_requires(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    found = {}
    for block in re.findall(r"require\s*\((.*?)\)", text, flags=re.S):
        for line in block.splitlines():
            parts = line.split("//")[0].split()
            if len(parts) == 2:
                found[parts[0]] = parts[1]
    for module, version in re.findall(r"^require[ \t]+([^\s(]+)[ \t]+(\S+)", text, flags=re.M):
        found[module] = version
    return found


def go_linked(folder: Path, *packages: str) -> dict[str, str] | None:
    """Module -> version of what the packages link as the image builds them; None without Go."""
    if shutil.which("go") is None:
        return None
    env = dict(os.environ, CGO_ENABLED="0", GOOS="linux", GOARCH="amd64", GOFLAGS="-mod=readonly")
    proc = subprocess.run(["go", "list", "-deps", "-f", "{{with .Module}}{{if not .Main}}{{.Path}} {{.Version}}{{end}}{{end}}",
                           *packages], cwd=folder, env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise AssertionError(f"go list in {folder} failed: {proc.stderr.strip()[-400:]}")
    return dict(line.split() for line in proc.stdout.splitlines() if line.strip())


class TheList(unittest.TestCase):
    def setUp(self):
        self.inventory = notices.load()
        self.components = self.inventory["components"]

    def test_it_is_well_formed(self):
        groups = {g["id"] for g in self.inventory["groups"]}
        self.assertEqual(groups, {"app", "patcher", "server", "fonts"})
        self.assertEqual(self.inventory["project"]["licence"], "AGPL-3.0-or-later")
        names = [c["name"] for c in self.components]
        self.assertEqual(len(names), len(set(names)), "a component is listed twice")
        for component in self.components:
            with self.subTest(component=component.get("name")):
                for key in ("name", "group", "version", "licence", "by", "home"):
                    self.assertTrue(component.get(key), f"no {key}")
                self.assertIn(component["group"], groups)
                self.assertIn(component["licence"], self.inventory["licences"])
                self.assertTrue(component["home"].startswith("https://"))
        for licence in self.inventory["licences"].values():
            self.assertTrue(licence["name"] and licence["requires"])

    def test_it_covers_every_source_of_the_native_library(self):
        pins = {pin.name: pin for pin in rtc.GIT_PINS + rtc.ARCHIVE_PINS}
        listed = {c["rtc"]: c for c in self.components if "rtc" in c}
        self.assertEqual(set(listed), set(pins), "every source pinned in k2c/rtc.py, and nothing else")
        for name, component in listed.items():
            with self.subTest(source=name):
                self.assertEqual(component["group"], "app")
                self.assertIn(notices.RTC_PART, component["part"])
                pin = pins[name]
                if isinstance(pin, rtc.GitPin):
                    self.assertEqual(component["commit"], pin.commit)
                else:
                    self.assertIn(f"{pin.name}-{component['version']}", pin.url)
                # rtc.notices() names the same licence.
                self.assertTrue(rtc._LICENCE_NAMES[name].startswith(component["licence"]), rtc._LICENCE_NAMES[name])
        ndk = [c for c in self.components if c.get("ndk")]
        self.assertEqual([c["ndk"] for c in ndk], [rtc.NDK], "the NDK's libc++, linked statically (c++_static)")
        for component in notices.components(self.inventory, "app"):
            self.assertTrue("rtc" in component or "ndk" in component, component["name"])

    def test_it_covers_every_module_the_server_links(self):
        requires = go_mod_requires(BACKEND / "go.mod")
        listed = {c["module"]: c for c in self.components if c.get("module") and c["module"] != "std"}
        for component in listed.values():
            self.assertEqual(component["group"], "server")
        self.assertEqual(set(listed), set(requires) - NOT_LINKED,
                         "every module of services/relay/go.mod is listed (or known not to be linked)")
        for module, component in listed.items():
            with self.subTest(module=module):
                self.assertEqual(component["version"], requires[module])
        self.assertEqual(go_mod_requires(STUN / "go.mod"), {}, "the STUN server links the standard library only")
        std = [c for c in self.components if c.get("module") == "std"]
        self.assertEqual(len(std), 1)
        for dockerfile in (BACKEND / "Dockerfile", STUN / "Dockerfile"):
            go = re.search(r"^ARG GO_VERSION=(\S+)", dockerfile.read_text(encoding="utf-8"), flags=re.M).group(1)
            self.assertEqual(std[0]["version"], f"Go {go}", dockerfile)

    def test_go_links_what_the_list_says(self):
        linked = go_linked(BACKEND, "./cmd/relay", "./cmd/relayctl")
        if linked is None:
            self.skipTest("Go not installed (go.mod is checked without it)")
        listed = {c["module"]: c["version"] for c in self.components if c.get("module") and c["module"] != "std"}
        self.assertEqual(linked, listed)
        self.assertEqual(set(go_mod_requires(BACKEND / "go.mod")) - set(linked), NOT_LINKED)
        self.assertEqual(go_linked(STUN, "."), {})

    def test_it_covers_every_font(self):
        fonts = [c for c in self.components if c["group"] == "fonts"]
        files = [name for c in fonts for name in c["fonts"]]
        self.assertEqual(sorted(files), sorted(sitefonts.FONTS))
        for component in fonts:
            with self.subTest(font=component["name"]):
                self.assertEqual(component["licence"], "OFL-1.1")
                text = (layout.SITE / component["text"].lstrip("/")).read_text(encoding="utf-8")
                self.assertTrue(text.startswith("Copyright"))
                self.assertIn(component["by"], text.splitlines()[0])
                self.assertIn("SIL Open Font License, Version 1.1", text)

    def test_the_site_page_shows_every_group(self):
        # The page writes the list out (it works without JavaScript); tests/unit/test_site_static.py
        # compares every row with the list.
        page = (layout.SITE / "licences.html").read_text(encoding="utf-8")
        for group in self.inventory["groups"]:
            self.assertIn(f'data-group="{group["id"]}"', page)
        self.assertEqual(notices.INVENTORY, layout.SITE / "design" / "licences.json")

    def test_the_server_image_carries_the_licences(self):
        dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY LICENSE /licences/LICENSE", dockerfile)
        self.assertIn("COPY --from=build /out/licences/ /licences/", dockerfile)
        self.assertIn("./cmd/relay ./cmd/relayctl", dockerfile)
        self.assertIn("!LICENSE", (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines())
        self.assertIn("COPY --from=build /out/licences/ /licences/", (STUN / "Dockerfile").read_text(encoding="utf-8"))


class PatcherNotices(unittest.TestCase):
    """The phone patcher's libraries: the list's "patcher" group against its build, and its notices file."""

    def setUp(self):
        self.inventory = notices.load()
        self.listed = notices.components(self.inventory, "patcher")
        self.modules = {module for component in self.listed for module in component["modules"]}

    def test_the_notices_file_is_written_from_the_list(self):
        self.assertEqual(notices.PATCHER_NOTICES.read_text(encoding="utf-8"), notices.patcher_notices(),
                         "write it again: python -m k2c.notices --patcher > " +
                         notices.PATCHER_NOTICES.relative_to(ROOT).as_posix())
        text = notices.PATCHER_NOTICES.read_text(encoding="utf-8")
        self.assertIn("GNU Affero General Public License, version 3 or later", text)
        self.assertIn(f"Source code: {SOURCE}", text)
        self.assertIn("No code of theirs is included", " ".join(text.split()))
        for component in self.listed:
            self.assertIn(f"- {component['name']}, ", text)
            self.assertIn(f"({component['licence']})", " ".join(text.split()))

    def test_it_carries_every_licence_text_in_full_and_every_librarys_copyright(self):
        texts = notices.load_patcher_texts()
        text = notices.patcher_notices()
        used = {component["licence"] for component in self.listed}
        self.assertEqual(set(texts["texts"]), used, "one text for each licence the libraries are under")
        self.assertTrue({"Apache-2.0", "MIT", "BSD-3-Clause", "BSD-2-Clause", "0BSD"} <= used)
        for licence in used:
            body = texts["texts"][licence]["text"]
            self.assertGreater(len(body), 400, licence)
            self.assertEqual(text.count(body), 1, f"the {licence} text, in full, once")
        self.assertIn("END OF TERMS AND CONDITIONS", texts["texts"]["Apache-2.0"]["text"])
        self.assertIn("4. Redistribution.", texts["texts"]["Apache-2.0"]["text"])
        unverified = 0
        for component in self.listed:
            with self.subTest(component=component["name"]):
                own = texts["components"].get(component["name"])
                self.assertIsNotNone(own, "collected")
                block = text[text.index(f"- {component['name']}, "):]
                block = block[:block.find("\n- ", 1) if block.find("\n- ", 1) > 0 else len(block)]
                for line in own.get("copyright", []):
                    self.assertTrue(line.startswith("Copyright "), line)
                    self.assertIn(line, " ".join(block.split()))
                if not own.get("copyright"):
                    unverified += 1
                    self.assertIn("no copyright line is stated in the library's own files (unverified)",
                                  " ".join(block.split()))
        self.assertLess(unverified, len(self.listed))
        for notice in (notice for own in texts["components"].values() for notice in own.get("notices", [])):
            self.assertIn(notice["text"], text, "NOTICE files (Apache-2.0, section 4 d) in full")

    def test_bouncy_castle_comes_with_its_own_licence_text(self):
        texts = notices.load_patcher_texts()
        own = texts["components"]["Bouncy Castle Provider"]["licence_text"]
        self.assertEqual(own["name"], "Bouncy Castle Licence")
        self.assertIn("org/bouncycastle/LICENSE.class", own["from"])
        self.assertTrue(own["text"].startswith("Copyright (c) 2000-2023 The Legion of the Bouncy Castle Inc."))
        self.assertIn("Permission is hereby granted, free of charge", own["text"])
        self.assertTrue(own["text"].endswith("DEALINGS IN THE SOFTWARE."))
        self.assertIn(own["text"], notices.patcher_notices())

    def test_class_text_follows_the_order_the_code_loads_the_strings(self):
        def utf8(text):
            data = text.encode()
            return b"\x01" + len(data).to_bytes(2, "big") + data
        # pool: 1 "zeta" 2 "alpha" 3 String->1 4 String->2 5 "lineSeparator" 6 "()Ljava/lang/String;"
        # 7 NameAndType(5,6) 8 "Strings" 9 Class(8) 10 Methodref(9,7) 11 "<clinit>" 12 "Code" 13 "()V"
        pool = [utf8("zeta"), utf8("alpha"), b"\x08\x00\x01", b"\x08\x00\x02", utf8("lineSeparator"),
                utf8("()Ljava/lang/String;"), b"\x0c\x00\x05\x00\x06", utf8("Strings"), b"\x07\x00\x08",
                b"\x0a\x00\x09\x00\x07", utf8("<clinit>"), utf8("Code"), utf8("()V")]
        code = b"\x12\x03\xb8\x00\x0a\x12\x04\xb1"          # ldc "zeta"; invokestatic lineSeparator; ldc "alpha"
        attribute = (b"\x00\x0c" + (12 + len(code)).to_bytes(4, "big") + b"\x00\x02\x00\x00"
                     + len(code).to_bytes(4, "big") + code + b"\x00\x00\x00\x00")
        method = b"\x00\x08\x00\x0b\x00\x0d\x00\x01" + attribute
        data = (b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + (len(pool) + 1).to_bytes(2, "big") + b"".join(pool)
                + b"\x00\x21\x00\x09\x00\x00\x00\x00" + b"\x00\x00" + b"\x00\x01" + method + b"\x00\x00")
        self.assertEqual(notices.class_text(data), "zeta\nalpha")

    def test_the_kept_texts_are_what_the_libraries_say(self):
        missing = [module for module in self.modules if not notices._module_files(module, notices.GRADLE_CACHE)]
        if missing:
            self.skipTest(f"{len(missing)} of the patcher's modules are not in Gradle's cache here")
        self.assertEqual(notices.collect_patcher(), notices.load_patcher_texts(),
                         "collect them again: python -m k2c.notices --collect-patcher")

    def test_every_module_is_one_the_build_pins(self):
        # verification-metadata.xml holds every artifact Gradle may download, with its sum: a module
        # named here exists in exactly that version.
        pinned = set(re.findall(r'<component group="([^"]+)" name="([^"]+)" version="([^"]+)">',
                                (PATCHER / "gradle" / "verification-metadata.xml").read_text(encoding="utf-8")))
        for component in self.listed:
            with self.subTest(component=component["name"]):
                self.assertTrue(component["modules"])
                for module in component["modules"]:
                    self.assertIn(tuple(module.split(":")), pinned, module)
        self.assertEqual(len(self.modules), sum(len(c["modules"]) for c in self.listed), "a module is listed twice")

    def test_every_library_the_build_names_is_listed(self):
        names = {module.rsplit(":", 1)[0] for module in self.modules}
        script = (PATCHER / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        direct = re.findall(r'^\s*implementation\("([^:"$]+):([^:"]+):[^"]+"\)', script, flags=re.M)
        self.assertGreaterEqual(len(direct), 8)
        for group, module in direct:
            self.assertIn(f"{group}:{module}", names)
        steam = json.loads((PATCHER / "app" / "steam-libs.json").read_text(encoding="utf-8"))
        by_name = {module.rsplit(":", 1)[0]: component for component in self.listed for module in component["modules"]}
        for library in steam["libraries"]:
            with self.subTest(library=library["module"]):
                key = f"{library['group']}:{library['module']}"
                self.assertIn(key, names)
                self.assertEqual(by_name[key]["licence"], library["licence"], "steam-libs.json names another licence")
        for component in self.listed:
            self.assertIn(component["licence"], self.inventory["licences"])


class ApkNotices(unittest.TestCase):
    """The notices of an APK assembled by the build's packer from stand-in parts and licence texts."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="k2c-notices-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        sources = self.tmp / "sources"
        patch = mock.patch.object(rtc, "SOURCES", sources)
        patch.start()
        self.addCleanup(patch.stop)
        self.texts = {}
        for row in rtc.licences():
            path = Path(row["file"])
            path.parent.mkdir(parents=True, exist_ok=True)
            self.texts[row["project"]] = f"Licence text of {row['project']} for the test.\nCopyright (c) 2026 Test"
            path.write_text(self.texts[row["project"]], encoding="utf-8")
        usrsctp = Path(next(r["file"] for r in rtc.licences() if r["project"] == "usrsctp")).parent
        (usrsctp / "usrsctplib" / "netinet").mkdir(parents=True)
        (usrsctp / "usrsctplib" / "netinet" / "sctp_x.c").write_text(
            "/*-\n * Copyright (c) 1982, 1986, 1993\n *\tThe Regents of the University of California.\n"
            " * Copyright (c) 2008-2012, by Randall Stewart. All rights reserved.\n"
            " * You must, however, include this copyright statement along with any code\n */\n", encoding="utf-8")

    def apk(self, assets: dict[str, bytes]) -> dict[str, str]:
        """Assemble an APK as the build does and return its licence entries, by name."""
        shell = self.tmp / "shell.apk"
        with zipfile.ZipFile(shell, "w") as archive:
            archive.writestr("AndroidManifest.xml", b"\0" * 64)
        dex = self.tmp / "classes.dex"
        dex.write_bytes(b"dex\n035\0")
        lib = self.tmp / "libk2c_rtc.so"
        lib.write_bytes(b"\x7fELF" + b"\0" * 60)
        data = self.tmp / "data"
        data.mkdir(exist_ok=True)
        (data / "globalgamemanagers").write_bytes(b"\1" * 32)
        out = self.tmp / "unsigned.apk"
        packer.assemble(out, shell, dex, {"arm64-v8a": [lib]}, data, None, assets)
        with zipfile.ZipFile(out) as archive:
            return {name: archive.read(name).decode("utf-8") for name in archive.namelist()
                    if name.startswith("assets/licenses/")}

    def test_with_the_library_every_component_is_named_with_its_licence(self):
        entries = self.apk(build.notice_assets(True))
        self.assertEqual(sorted(entries), sorted([notices.ASSET, rtc.NOTICES_ASSET]))
        own, library = entries[notices.ASSET], entries[rtc.NOTICES_ASSET]
        # The port: its licence in full and how to get its source (no address is set by default).
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", own)
        self.assertEqual(own.count("Version 3, 19 November 2007"), 1)
        self.assertIn(f"Source code of the port: {SOURCE}", own)
        self.assertNotIn("Ask the person", own)
        self.assertIn("Unity's player", own)
        inventory = notices.load()
        for component in notices.components(inventory, "app"):
            with self.subTest(component=component["name"]):
                self.assertIn(f"- {component['name']}, ", own)
                self.assertIn(component["licence"], " ".join(own.split()))
                if component.get("commit"):
                    self.assertIn(component["commit"], own)
                    self.assertIn(component["commit"], library)
        for pin in rtc.GIT_PINS + rtc.ARCHIVE_PINS:
            with self.subTest(source=pin.name):
                self.assertIn(f"- {pin.name}: ", library)
                self.assertIn(self.texts[pin.name], library, "its licence text, in full")
        self.assertIn(f"Android NDK {rtc.NDK}", library)
        # BSD: usrsctp's source files name more holders than its licence file.
        self.assertIn("Copyright (c) 1982, 1986, 1993 The Regents of the University of California.", library)
        self.assertIn("Copyright (c) 2008-2012, by Randall Stewart. All rights reserved.", library)
        self.assertNotIn("include this copyright statement", library)

    def test_without_the_library_the_port_is_still_there(self):
        entries = self.apk(build.notice_assets(False))
        self.assertEqual(list(entries), [notices.ASSET])
        own = entries[notices.ASSET]
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", own)
        self.assertIn("does not carry the direct path's library", own)
        for component in notices.components(notices.load(), "app"):
            self.assertNotIn(f"- {component['name']}, ", own)

    def test_the_source_address(self):
        own = self.apk(build.notice_assets(False, "https://example.org/k2c/source"))[notices.ASSET]
        self.assertIn("Source code of the port: https://example.org/k2c/source", own)
        self.assertNotIn("Ask the person", own)
        for bad in ("http://example.org/x", "javascript:alert(1)", "https://example.org/a b", "example.org"):
            with self.subTest(address=bad), self.assertRaises(ToolError):
                build.notice_assets(False, bad)
        with mock.patch.object(build, "build") as run, mock.patch.object(build, "ensure_python_packages"):
            build.main([])
            self.assertIsNone(run.call_args.kwargs["source_url"])
            build.main(["--source-url", "https://example.org/k2c/source"])
            self.assertEqual(run.call_args.kwargs["source_url"], "https://example.org/k2c/source")
        # The project's repository; without an address the notices say how to ask.
        self.assertEqual(notices.load()["project"]["source"], SOURCE)
        bare = notices.load()
        bare["project"]["source"] = ""
        self.assertIn("Ask the person who gave you this app for the complete source code",
                      " ".join(notices.apk_notices(False, None, bare).decode("utf-8").split()))

    def test_a_missing_licence_text_fails_the_build(self):
        Path(next(r["file"] for r in rtc.licences() if r["project"] == "plog")).unlink()
        with self.assertRaises(ToolError):
            build.notice_assets(True)

    def test_the_app_shows_both_files(self):
        java = layout.ANDROID_SHELL / "java" / "org" / "k2c" / "port"
        screen = (java / "LicencesActivity.java").read_text(encoding="utf-8")
        self.assertIn(f'"{notices.ASSET.removeprefix("assets/")}"', screen)
        self.assertIn(f'"{rtc.NOTICES_ASSET.removeprefix("assets/")}"', screen)
        self.assertIn("LicencesActivity.class", (java / "SavesActivity.java").read_text(encoding="utf-8"))
        self.assertIn('android:name="org.k2c.port.LicencesActivity"',
                      (layout.ANDROID_SHELL / "AndroidManifest.xml").read_text(encoding="utf-8"))


class FetchedSources(unittest.TestCase):
    """With the pinned sources fetched (python -m k2c rtc fetch), their real texts are complete."""

    def test_real_texts(self):
        if not rtc.SOURCES.is_dir():
            self.skipTest("the native library's sources are not fetched here (python -m k2c rtc fetch)")
        library = rtc.notices().decode("utf-8")
        self.assertIn("Mozilla Public License Version 2.0", library)
        self.assertIn("Apache License", library)
        self.assertIn("Randall Stewart and Michael Tuexen", library)
        self.assertIn("Sergey Podobry", library)
        self.assertIn("The Regents of the University of California", library)


if __name__ == "__main__":
    unittest.main()
