# SPDX-License-Identifier: AGPL-3.0-or-later
"""k2c.webtools: the list the tool archive carries, and ensure without the phone's programs."""
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from k2c import webtools


class WebTools(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="k2c-webtools-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tools, self.out = self.root / "tools", self.root / "webtools"
        self.tools.mkdir()
        # The form k2c.patcherbundle.web_tools writes: the programs to link, nothing to fetch.
        self.listing = {"format": 1, "publisher": "Termux (packages.termux.dev)", "arch": "x86_64", "packages": [],
                        "programs": {"libk2cnode.so": "bin/node", "libk2cwasmopt.so": "bin/wasm-opt"},
                        "download_bytes": 0}
        (self.tools / webtools.LIST_NAME).write_text(json.dumps(self.listing), encoding="utf-8")

    def test_ensure_downloads_nothing_and_makes_the_library_folder(self):
        with redirect_stdout(io.StringIO()) as printed:
            report = webtools.ensure(self.tools, self.out, None, say=lambda text: None)
        self.assertTrue((self.out / "lib").is_dir())
        self.assertNotIn("programs", report)
        self.assertIn("@progress 1 1 the browser tools are ready", printed.getvalue())

    def test_the_command_prints_its_report(self):
        with redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(webtools.main(["ensure", "--tools", str(self.tools), "--out", str(self.out)]), 0)
        self.assertIn('"seconds"', printed.getvalue())

    def test_a_list_of_another_form_is_refused(self):
        (self.tools / webtools.LIST_NAME).write_text(json.dumps({"format": 2, "programs": {}}), encoding="utf-8")
        with self.assertRaises(webtools.WebToolsError):
            webtools.load_list(self.tools)
        with redirect_stderr(io.StringIO()) as said:
            self.assertEqual(webtools.main(["ensure", "--tools", str(self.tools), "--out", str(self.out)]),
                             webtools.EXIT_FAILED)
        self.assertIn("webtools: ", said.getvalue())

    def test_no_list_is_a_clear_error(self):
        with self.assertRaises(webtools.WebToolsError) as caught:
            webtools.load_list(self.root / "nowhere")
        self.assertIn("no browser tools", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
