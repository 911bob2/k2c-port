# SPDX-License-Identifier: AGPL-3.0-or-later
"""The site's fonts are fetched, checked and never committed (k2c/sitefonts.py)."""
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import layout
from k2c import sitefonts
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]


class Fetching(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "fonts"
        # made-up fonts: each file's content is its own name
        self.fonts = {name: (where, hashlib.sha256(name.encode()).hexdigest()) for name, (where, _) in sitefonts.FONTS.items()}
        patch = mock.patch.object(sitefonts, "FONTS", self.fonts)
        patch.start()
        self.addCleanup(patch.stop)
        self.asked = []

    def get(self, url):
        self.asked.append(url)
        name = next(name for name, (where, _) in self.fonts.items() if url.endswith(where))
        return name.encode()

    def test_everything_is_fetched_once_from_the_pinned_commit(self):
        fetched = sitefonts.fetch(self.target, say=lambda *_: None, get=self.get)
        self.assertEqual(sorted(fetched), sorted(self.fonts))
        self.assertEqual(sitefonts.missing(self.target), [])
        self.assertTrue(all(re.search(r"/google/fonts/[0-9a-f]{40}/ofl/", url) for url in self.asked), "a commit, not a branch")
        self.assertEqual(sitefonts.fetch(self.target, say=lambda *_: None, get=self.get), [], "nothing to do the second time")

    def test_a_file_that_is_not_the_expected_one_is_refused_and_not_written(self):
        with self.assertRaisesRegex(ToolError, "not the file expected"):
            sitefonts.fetch(self.target, say=lambda *_: None, get=lambda url: b"something else")
        self.assertEqual(list(self.target.glob("*.ttf")), [])

    def test_a_damaged_font_is_fetched_again(self):
        sitefonts.fetch(self.target, say=lambda *_: None, get=self.get)
        name = next(iter(self.fonts))
        (self.target / name).write_bytes(b"cut short")
        self.assertEqual(sitefonts.missing(self.target), [name])
        self.assertEqual(sitefonts.fetch(self.target, say=lambda *_: None, get=self.get), [name])

    def test_no_network_is_an_error_in_words(self):
        def down(url):
            raise OSError("no route to host")
        with self.assertRaisesRegex(ToolError, "could not fetch the font"):
            sitefonts.fetch(self.target, say=lambda *_: None, get=down)


class WhatTheSiteUses(unittest.TestCase):
    def test_every_font_the_stylesheet_names_is_one_the_tool_fetches(self):
        css = (layout.SITE / "design" / "tokens.css").read_text(encoding="utf-8")
        named = set(re.findall(r'url\("\.\./fonts/([^"]+)"\)', css))
        self.assertEqual(named, set(sitefonts.FONTS))

    def test_each_family_has_its_licence_text_in_the_repository(self):
        for family in ("Jacquard24", "EBGaramond", "Silkscreen"):
            text = (layout.SITE / "fonts" / f"{family}-OFL.txt").read_text(encoding="utf-8")
            self.assertIn("SIL Open Font License", text)

    def test_nothing_is_loaded_from_another_host(self):
        for path in layout.SITE.rglob("*"):
            if path.suffix in (".css", ".html", ".js"):
                text = path.read_text(encoding="utf-8")
                # A plain link (<a href>) to another site is not a load; the credits name one.
                text = re.sub(r"""<a\s[^>]*href="https://[^"]*"[^>]*>""", "", text)
                self.assertNotRegex(text, r"""(?:src|href|url\()\s*=?\s*["'(]\s*(?:https?:)?//""", f"{path.name} points at another host")


if __name__ == "__main__":
    unittest.main()
