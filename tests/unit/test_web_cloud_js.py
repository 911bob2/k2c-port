# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser game's cloud saves (``port/web-shell/page/k2c-cloud.js``) under Node.

``tests/js/k2c_cloud.test.js`` runs the sync rule of docs/services/accounts.md ("Cloud saves": every
row of its table, 412, 401, 503, 422, the upload pace) against a stand-in of the save API that takes
either the site's session (no Authorization header) or a linked saves token (no cookie), applies the API's preconditions and checks uploads
with the page's own archive reader. Its MD5, which names the engine's save folder in IndexedDB, is
compared with Python's here. Skipped when Node is missing.

The Play page runs the sync for the sandboxed game frame, with the site's session or a linked
token; that part is checked in a browser by tests/integration/test_site_accounts.py.
"""
import hashlib
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node")
class CloudSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.done = subprocess.run([NODE, str(ROOT / "tests" / "js" / "k2c_cloud.test.js")],
                                  capture_output=True, text=True, encoding="utf-8", timeout=120)
        lines = cls.done.stdout.strip().splitlines()
        cls.report = json.loads(lines[-1]) if lines and lines[-1].startswith("{") else None

    def test_every_scenario_passes(self):
        self.assertEqual(self.done.returncode, 0, self.done.stdout[-4000:] + self.done.stderr[-2000:])
        self.assertIsNotNone(self.report, self.done.stdout[-2000:])
        self.assertEqual(self.report["passed"], self.report["total"])
        self.assertGreaterEqual(self.report["total"], 25)

    def test_md5_matches_python(self):
        self.assertIsNotNone(self.report, self.done.stdout[-2000:] + self.done.stderr[-2000:])
        self.assertGreaterEqual(len(self.report["md5"]), 10)
        for text, digest in self.report["md5"].items():
            self.assertEqual(digest, hashlib.md5(text.encode("utf-8")).hexdigest(), text)

    def test_the_folder_of_a_page_served_at_the_root(self):
        # The engine's folder for a page at http://127.0.0.1:57561/, seen in a run of the game.
        self.assertEqual(self.report["md5"]["http://127.0.0.1:57561"], "665b823e349ea105bda7da9840f7a20a")


if __name__ == "__main__":
    unittest.main()
