# SPDX-License-Identifier: AGPL-3.0-or-later
"""The public web root (k2c/sitebuild.py): what goes in, what never does, and that the server
image is made with it. No server, no browser."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from k2c import __main__ as commands
from k2c import layout, sitebuild, webgame

ROOT = layout.ROOT


class WebRoot(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)

    def fake_site(self) -> tuple[Path, Path]:
        site, page = self.base / "site", self.base / "page"
        files = {"index.html": "home", "get.html": "get", "release.json": "{}", "js/get.js": "x", "fonts/a.ttf": "f",
                 "play/index.html": "play", "play/k2c-play.js": "js",
                 # never served: hidden names, build output, game data, a browser file, an old game page
                 ".env": "K=1", "js/.cache/x.js": "x", "play/game/code/k2c.wasm": "w", "data/pack.data": "d",
                 "kingdom.k2cweb": "z", "code.wasm.gz": "g", "relay.key": "k", "dist.zip": "z"}
        for name, text in files.items():
            (site / name).parent.mkdir(parents=True, exist_ok=True)
            (site / name).write_text(text, encoding="utf-8")
        page.mkdir()
        for name in sitebuild.PAGE_FILES:
            (page / name).write_text(name, encoding="utf-8")
        (page / "notes.txt").write_text("not a page file", encoding="utf-8")
        return site, page

    def test_the_site_and_the_loader_page_and_nothing_else(self):
        site, page = self.fake_site()
        out = self.base / "out"
        files = sitebuild.assemble(out, site, page)
        self.assertEqual(files, sorted(["index.html", "get.html", "release.json", "js/get.js", "fonts/a.ttf",
                                        "play/index.html", "play/k2c-play.js"]
                                       + [f"play/game/{name}" for name in sitebuild.PAGE_FILES]))
        on_disk = sorted(path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file())
        self.assertEqual(on_disk, sorted(files + [sitebuild.MARKER]))
        self.assertEqual((out / "play" / "game" / "k2c-loader.js").read_text(encoding="utf-8"), "k2c-loader.js")
        self.assertFalse((out / "play" / "game" / "code").exists())

    def test_a_second_run_replaces_its_own_folder_and_refuses_any_other(self):
        site, page = self.fake_site()
        out = self.base / "out"
        sitebuild.assemble(out, site, page)
        (site / "get.html").unlink()
        sitebuild.assemble(out, site, page)
        self.assertFalse((out / "get.html").exists(), "a file gone from the site is gone from the web root")
        other = self.base / "mine"
        other.mkdir()
        (other / "keep.txt").write_text("mine", encoding="utf-8")
        with self.assertRaises(sitebuild.SiteError):
            sitebuild.assemble(other, site, page)
        self.assertTrue((other / "keep.txt").exists())
        with self.assertRaises(sitebuild.SiteError):
            sitebuild.assemble(site / "out", site, page)
        (page / "k2c-saves.js").unlink()
        with self.assertRaises(sitebuild.SiteError):
            sitebuild.assemble(self.base / "new", site, page)

    def test_the_real_site_assembles(self):
        out = self.base / "web"
        self.assertEqual(commands.main(["sitebuild", str(out)]), 0)
        for name in ("index.html", "get.html", "release.json", "play/index.html", "play/k2c-stage.js", "play/k2c-saves-db.js",
                     "play/game/index.html", "play/game/k2c-loader.js"):
            self.assertTrue((out / name).is_file(), name)
        for path in out.rglob("*"):
            self.assertNotIn(path.suffix.lower(), sitebuild.REFUSED_SUFFIXES, path)

    def test_the_page_files_are_the_browser_builds(self):
        self.assertEqual(sitebuild.PAGE_FILES, webgame.PAGE_FILES)
        self.assertEqual(sorted(path.name for path in (layout.WEB_SHELL / "page").iterdir() if path.is_file()),
                         sorted(sitebuild.PAGE_FILES), "a new file of the loader page belongs in both lists")

    def test_sitebuild_needs_nothing_of_the_package_but_layout(self):
        source = (ROOT / "k2c" / "sitebuild.py").read_text(encoding="utf-8")
        imports = [line.strip() for line in source.splitlines() if line.startswith(("import ", "from "))]
        self.assertEqual([line for line in imports if "k2c" in line or line.startswith("from .")], ["from . import layout"])

    def test_the_relays_policies_are_the_documented_ones(self):
        source = (layout.RELAY / "internal" / "web" / "web.go").read_text(encoding="utf-8")

        def constant(name: str) -> str:
            match = re.search(rf"^const {name} = ((?:\"[^\"]*\"(?: \+\s*)?)+)", source, re.M)
            self.assertIsNotNone(match, name)
            return "".join(re.findall(r"\"([^\"]*)\"", match.group(1)))

        site, play, game = constant("SiteCSP"), constant("PlayCSP"), constant("GameCSP")
        from tests.unit import test_site_static
        self.assertEqual(site, test_site_static.CSP, "the site's pages carry the relay's policy in their meta element")
        # The game page is sandboxed wherever it is opened and framed by the Play page only; the Play
        # page itself runs no game code (no blob:, no WebAssembly, no other hosts).
        self.assertTrue(game.startswith("sandbox allow-scripts allow-pointer-lock allow-orientation-lock; "), game)
        self.assertNotIn("allow-same-origin", game)
        self.assertTrue(game.endswith("frame-ancestors 'self'") and play.endswith("frame-ancestors 'none'"))
        for word in ("blob:", "wasm-unsafe-eval", "wss:", "https:", "sandbox"):
            self.assertNotIn(word, play)
        for doc, names in ((layout.DOCS / "port" / "browser-bundle.md", ("PlayCSP", "GameCSP")),
                           (layout.DOCS / "services" / "relay.md", ("PlayCSP", "GameCSP", "SiteCSP"))):
            text = " ".join(doc.read_text(encoding="utf-8").split())
            for name in names:
                self.assertTrue(" ".join({"PlayCSP": play, "GameCSP": game, "SiteCSP": site}[name].split()) in text,
                                f"{doc.name} states {name}")
        integration = (ROOT / "tests" / "integration" / "test_web_bundle.py").read_text(encoding="utf-8")
        self.assertIn(" ".join(re.search(r"^PLAY_CSP = \(([^)]*)\)", integration, re.M).group(1).replace('"', "").split()),
                      " ".join(play.split()))

    def test_the_image_is_made_with_it(self):
        dockerfile = (layout.RELAY / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY k2c/__init__.py k2c/layout.py k2c/sitebuild.py k2c/", dockerfile)
        self.assertIn("RUN python -m k2c.sitebuild /site", dockerfile)
        self.assertIn("COPY --from=site /site/ /web/", dockerfile)
        self.assertNotIn("COPY apps/site/ /web/", dockerfile)
        ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        for line in ("!port/web-shell/page/", "!k2c/__init__.py", "!k2c/layout.py", "!k2c/sitebuild.py"):
            self.assertIn(line, ignore)


if __name__ == "__main__":
    unittest.main()
