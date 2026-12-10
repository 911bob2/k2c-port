# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page's files (``port/web-shell/page``) as files: what the build copies, the site's design system
inside ``k2c-page.css``, and the rules of the site's content security policy.

The page has to work alone (``python -m k2c web serve``) as well as under the site's ``/play/``,
so it carries the site's tokens and components itself instead of importing them; the copies must
stay the same as ``apps/site/design/``. The policy allows no inline script, style or event handler and
nothing from another host (docs/services/design-system.md, "Pages and scripts").
"""
import re
import unittest
from pathlib import Path

from k2c import layout
from k2c import webgame

ROOT = Path(__file__).resolve().parents[2]
PAGE = layout.WEB_SHELL / "page"
DESIGN = layout.SITE / "design"


class PageFilesTest(unittest.TestCase):
    def test_the_build_copies_every_page_file(self):
        on_disk = sorted(path.name for path in PAGE.iterdir() if path.is_file())
        self.assertEqual(sorted(webgame.PAGE_FILES), on_disk)

    def test_the_design_system_is_the_sites(self):
        page = (PAGE / "k2c-page.css").read_text(encoding="utf-8")
        tokens = (DESIGN / "tokens.css").read_text(encoding="utf-8")
        components = (DESIGN / "components.css").read_text(encoding="utf-8")
        tokens_part = tokens[tokens.index(":root {"):].strip()
        components_part = components[components.index("*, *::before"):].strip()
        self.assertIn(tokens_part, page, "k2c-page.css: copy apps/site/design/tokens.css from ':root {' again")
        self.assertIn(components_part, page, "k2c-page.css: copy apps/site/design/components.css from its first rule again")
        self.assertNotIn("@import", page)
        self.assertNotIn("@font-face", page, "the page has no font files; under /play/ the site's tokens.css brings them")
        self.assertNotRegex(page, r"url\(", "no file or host named from the style sheet")

    def test_the_pages_own_rules_use_the_tokens(self):
        page = (PAGE / "k2c-page.css").read_text(encoding="utf-8")
        own = page[page.index("/* ==== The page's own rules"):]
        # Colours come from the tokens; the canvas's black is the one exception (as .stage's).
        colours = re.findall(r"#[0-9a-fA-F]{3,8}\b", re.sub(r"/\*.*?\*/", "", own, flags=re.S))
        self.assertEqual(colours, ["#000"])
        self.assertNotRegex(own, r"border-radius|font-family:\s*[^v]", "no rounded corners, no faces outside the tokens")

    def test_the_document_has_nothing_inline(self):
        html = (PAGE / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<style|\sstyle=|\son[a-z]+=", "no inline style or event handler")
        for script in re.findall(r"<script[^>]*>", html):
            self.assertRegex(script, r'src="[^"/:]+\.js"', script)
        self.assertNotRegex(html, r"<script[^>]*>[^<]+</script>")
        for name in re.findall(r'(?:href|src)="([^"#]+)"', html):
            self.assertIn(name, webgame.PAGE_FILES, f"{name}: a file of the page")
        self.assertIn('<link rel="icon" href="k2c-icon.svg"', html)
        self.assertRegex(html, r"<title>Kingdom</title>")

    def test_every_file_the_page_loads_exists(self):
        html = (PAGE / "index.html").read_text(encoding="utf-8")
        named = re.findall(r'(?:href|src)="([^"#]+)"', html)
        self.assertIn("k2c-loader.js", named)
        for name in named:
            self.assertTrue((PAGE / name).is_file(), f"index.html loads {name}, which is not in {PAGE}")

    def test_no_page_file_names_a_file_that_is_not_there(self):
        # The page's scripts and styles, the engine's libraries and the site's play page name the
        # page's files by their k2c- names; each must exist.
        known = {path.name for path in PAGE.iterdir()} | {path.name for path in (layout.SITE / "play").iterdir()}
        known |= {"k2c-build.json", "k2c-bundle.json", "k2c-save.json"}   # written by the build, the bundle, a save
        sources = [*PAGE.iterdir(), *(layout.WEB_SHELL / "lib").iterdir(), *(layout.SITE / "play").iterdir()]
        for path in sources:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for name in re.findall(r"\bk2c-[a-z0-9-]+\.(?:js|css|svg|html|json)\b", text):
                self.assertIn(name, known, f"{path.name} names {name}, which does not exist")

    def test_no_browser_dialogs(self):
        for path in PAGE.glob("*.js"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"\b(?:window\.)?(?:alert|confirm|prompt)\(", path.name)

    def test_the_icon_is_drawn_here(self):
        icon = (PAGE / "k2c-icon.svg").read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 16 16"', icon, "drawn on a 16 x 16 grid")
        self.assertIn("SPDX-License-Identifier: AGPL-3.0-or-later", icon)
        self.assertNotRegex(icon, r"<image|<script|href=|<text|<style", "rectangles only, nothing loaded")


if __name__ == "__main__":
    unittest.main()
