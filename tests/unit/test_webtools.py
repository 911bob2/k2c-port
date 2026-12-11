# SPDX-License-Identifier: AGPL-3.0-or-later
"""k2c.webtools without a network: made-up packages, the checks, the fall-back to Termux's index."""
import hashlib
import io
import json
import shutil
import tarfile
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from k2c import webtools

PREFIX = "data/data/com.termux/files/usr/"


def make_deb(files: dict[str, bytes], links: dict[str, str] = None) -> bytes:
    """A .deb: an ar file with a debian-binary member and data.tar.xz."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:xz") as archive:
        for path, content in files.items():
            info = tarfile.TarInfo("./" + PREFIX + path)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        for path, target in (links or {}).items():
            info = tarfile.TarInfo("./" + PREFIX + path)
            info.type, info.linkname = tarfile.SYMTYPE, target
            archive.addfile(info)
    out = bytearray(b"!<arch>\n")
    for name, body in (("debian-binary", b"2.0\n"), ("data.tar.xz", data.getvalue())):
        out += f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n".encode("ascii") + body
        if len(body) & 1:
            out += b"\n"
    return bytes(out)


class WebTools(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="k2c-webtools-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tools, self.out = self.root / "tools", self.root / "webtools"
        self.tools.mkdir()
        self.icu = make_deb({"lib/libicuuc.so.79.1": b"icu"}, {"lib/libicuuc.so.79": "libicuuc.so.79.1"})
        self.cares = make_deb({"lib/libcares.so": b"cares"})
        self.listing = {"format": 1, "publisher": "Termux", "repo": "https://repo.example", "arch": "x86_64",
                        "programs": {"libk2cnode.so": "bin/node"},
                        "packages": [self.item("libicu", "79.1", self.icu, {"libicuuc.so.79": PREFIX + "lib/libicuuc.so.79"}),
                                     self.item("c-ares", "1.34", self.cares, {"libcares.so": PREFIX + "lib/libcares.so"})]}
        (self.tools / webtools.LIST_NAME).write_text(json.dumps(self.listing), encoding="utf-8")
        self.served = {item["url"]: data for item, data in zip(self.listing["packages"], (self.icu, self.cares))}
        self.asked = []

    @staticmethod
    def item(name, version, data, files):
        return {"name": name, "version": version, "url": f"https://repo.example/pool/{name}_{version}.deb",
                "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "license": "MIT", "files": files}

    def get(self, url, *more, **named):
        self.asked.append(url)
        if url not in self.served:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return self.served[url]

    def ensure(self):
        with mock.patch.object(webtools, "_get", side_effect=self.get), redirect_stdout(io.StringIO()):
            return webtools.ensure(self.tools, self.out, None, say=lambda text: None)

    def test_the_libraries_are_fetched_once_under_the_names_asked_for(self):
        report = self.ensure()
        self.assertEqual((self.out / "lib" / "libicuuc.so.79").read_bytes(), b"icu")   # through the package's link
        self.assertEqual((self.out / "lib" / "libcares.so").read_bytes(), b"cares")
        self.assertEqual(report["downloaded_bytes"], len(self.icu) + len(self.cares))
        self.assertEqual(webtools.download_bytes(self.listing), len(self.icu) + len(self.cares))
        self.asked.clear()
        report = self.ensure()
        self.assertEqual((self.asked, report["downloaded_bytes"]), ([], 0))
        # a changed file is fetched again, the rest is not
        (self.out / "lib" / "libcares.so").write_bytes(b"changed")
        self.ensure()
        self.assertEqual(self.asked, [self.listing["packages"][1]["url"]])

    def test_a_file_that_is_not_the_listed_one_is_refused(self):
        self.served[self.listing["packages"][0]["url"]] = make_deb({"lib/libicuuc.so.79": b"other"})
        with self.assertRaises(webtools.WebToolsError) as caught:
            self.ensure()
        self.assertIn("SHA-256", str(caught.exception))
        self.assertFalse((self.out / "lib" / "libicuuc.so.79").exists())

    def test_a_newer_build_is_taken_from_termuxs_index_when_it_has_the_same_libraries(self):
        newer = make_deb({"lib/libcares.so": b"cares 2"})
        del self.served[self.listing["packages"][1]["url"]]
        self.served["https://repo.example/pool/c-ares_1.35.deb"] = newer
        index = {"c-ares": {"Package": "c-ares", "Version": "1.35", "Filename": "pool/c-ares_1.35.deb",
                            "SHA256": hashlib.sha256(newer).hexdigest(), "Size": str(len(newer))}}
        with mock.patch.object(webtools, "termux_index", return_value=index):
            report = self.ensure()
        self.assertEqual((self.out / "lib" / "libcares.so").read_bytes(), b"cares 2")
        entry = next(item for item in report["packages"] if item["name"] == "c-ares")
        self.assertEqual((entry["version"], entry["replaced"]), ("1.35", "1.34"))

    def test_a_list_naming_the_old_versioned_file_takes_the_newer_builds_link(self):
        # Patcher 0.1.1 lists the versioned file; Termux replaced libsqlite 3.54.1 with 3.55.0.
        old = make_deb({"lib/libsqlite3.so.3.54.1": b"sqlite 3.54.1"}, {"lib/libsqlite3.so": "libsqlite3.so.3.54.1"})
        newer = make_deb({"lib/libsqlite3.so.3.55.0": b"sqlite 3.55.0"}, {"lib/libsqlite3.so": "libsqlite3.so.3.55.0"})
        self.listing["packages"].append(self.item("libsqlite", "3.54.1", old,
                                                  {"libsqlite3.so": PREFIX + "lib/libsqlite3.so.3.54.1"}))
        (self.tools / webtools.LIST_NAME).write_text(json.dumps(self.listing), encoding="utf-8")
        self.served["https://repo.example/pool/libsqlite_3.55.0.deb"] = newer
        index = {"libsqlite": {"Package": "libsqlite", "Version": "3.55.0", "Filename": "pool/libsqlite_3.55.0.deb",
                               "SHA256": hashlib.sha256(newer).hexdigest(), "Size": str(len(newer))}}
        with mock.patch.object(webtools, "termux_index", return_value=index):
            report = self.ensure()
        self.assertEqual((self.out / "lib" / "libsqlite3.so").read_bytes(), b"sqlite 3.55.0")
        entry = next(item for item in report["packages"] if item["name"] == "libsqlite")
        self.assertEqual((entry["version"], entry["replaced"]), ("3.55.0", "3.54.1"))

    def test_a_newer_build_without_the_library_needs_a_newer_patcher(self):
        newer = make_deb({"lib/libcares.so.3": b"cares 3"})
        del self.served[self.listing["packages"][1]["url"]]
        self.served["https://repo.example/pool/c-ares_2.0.deb"] = newer
        index = {"c-ares": {"Package": "c-ares", "Version": "2.0", "Filename": "pool/c-ares_2.0.deb",
                            "SHA256": hashlib.sha256(newer).hexdigest()}}
        with mock.patch.object(webtools, "termux_index", return_value=index), \
                self.assertRaises(webtools.WebToolsError) as caught:
            self.ensure()
        self.assertIn("newer patcher", str(caught.exception))

    def test_plan_lists_publisher_sizes_and_licences(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(webtools.main(["plan", "--tools", str(self.tools)]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["publisher"], "Termux")
        self.assertEqual(plan["download_bytes"], len(self.icu) + len(self.cares))
        self.assertEqual([item["license"] for item in plan["packages"]], ["MIT", "MIT"])

    def test_no_list_is_a_clear_error(self):
        with self.assertRaises(webtools.WebToolsError):
            webtools.load_list(self.root / "nowhere")


if __name__ == "__main__":
    unittest.main()
