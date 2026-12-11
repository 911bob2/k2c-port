# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast checks of the public site's files (apps/site/), without a server or a browser.

The site is plain files with no build step (docs/services/design-system.md). These read them and
check: the Content-Security-Policy each page carries (and the server sends as a header) is the
one below and the pages need nothing it forbids; nothing is loaded from another host; every link
and file a page names exists; the pages have their landmarks, menu and the fan notice once; the
words keep the wording rules (CONTRIBUTING.md, "Wording"); release.json has the form get.js reads; and the licences page says
what design/licences.json says.

``play/`` belongs to the browser player from the moment its shell exists: only the rules every
page shares are checked there, plus its mount point.
"""
from __future__ import annotations

import html
import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

from k2c import layout, sitebuild

SITE = layout.SITE
#: The policy of every page but /play/; the meta element carries it without frame-ancestors,
#: which a browser takes from a header only. ``data:`` images serve one thing: the empty icon
#: ``<link rel="icon" href="data:,">``, so the browser does not ask for /favicon.ico (a 404 in
#: the console) and the site needs no icon file.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
META_CSP = CSP.replace("; frame-ancestors 'none'", "")
PAGES = {name: SITE / name for name in ("index.html", "get.html", "self-host.html", "faq.html", "licences.html",
                                         "account.html", "admin.html", "set-password.html", "connect.html")}
PLAY = SITE / "play" / "index.html"
PREVIEW = SITE / "design" / "preview.html"
MENU = [("Home", ""), ("Patcher", "get.html"), ("Play", "play/"), ("Account", "account.html"), ("Self-host", "self-host.html"),
        ("FAQ", "faq.html"),
        ("Licences", "licences.html")]
NOTICE = "not made or endorsed by Raw Fury, Fury Studios or anyone else behind Kingdom Two Crowns"
#: The only addresses of other hosts a page may link to (never load from).
OUTSIDE_LINKS = {"https://github.com/911bob2/k2c-port", "https://github.com/911bob2/k2c-port/releases", "https://github.com/911bob2/k2c-port/issues", "https://morphe.software", "https://steamdb.info/app/701160",
                 "https://www.allkeyshop.com/blog/buy-kingdom-two-crowns-cd-key-compare-prices"}
URL_ATTRIBUTES = {"href", "src", "action", "formaction", "poster", "data", "srcset"}
TEXT_FILES = {".html", ".css", ".js", ".json", ".txt"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict]] = []
        self.inline_script = False
        self.style_element = False
        self.title = ""
        self.text: list[str] = []
        self._open: list[str] = []
        self.links: list[tuple[dict, str]] = []   # (attributes, text) of every <a>
        self._link: list | None = None
        self.headings: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = {name: (value or "") for name, value in attrs}
        self.tags.append((tag, attributes))
        if tag == "script" and not attributes.get("src"):
            self.inline_script = True
        if tag == "style":
            self.style_element = True
        if tag == "a":
            self._link = [attributes, ""]
        if tag not in ("meta", "link", "br", "input", "img"):
            self._open.append(tag)

    def handle_endtag(self, tag):
        if tag == "a" and self._link is not None:
            self.links.append((self._link[0], " ".join(self._link[1].split())))
            self._link = None
        if tag in self._open:
            while self._open and self._open.pop() != tag:
                pass

    def handle_data(self, data):
        where = self._open[-1] if self._open else ""
        if where == "script" and data.strip():
            self.inline_script = True
        if where == "title":
            self.title += data
        if where in ("h1", "h2", "h3"):
            self.headings.append(data.strip())
        if self._link is not None:
            self._link[1] += data
        if where not in ("script", "style", "title"):
            self.text.append(data)

    def words(self) -> str:
        return " ".join(" ".join(self.text).split())


def parse(path: Path) -> _Page:
    page = _Page()
    page.feed(path.read_text(encoding="utf-8"))
    page.close()
    return page


def all_html() -> list[Path]:
    return sorted(SITE.rglob("*.html"))


def own_files(suffixes: set[str]) -> list[Path]:
    return sorted(p for p in SITE.rglob("*") if p.is_file() and p.suffix in suffixes)


def defined_classes() -> set[str]:
    css = " ".join(re.sub(r"/\*.*?\*/", "", (SITE / "design" / name).read_text(encoding="utf-8"), flags=re.S)
                   for name in ("components.css", "public.css"))
    return set(re.findall(r"\.([A-Za-z][\w-]*)", css))


def licence_rows() -> dict[str, list[str]]:
    """The ledgers' rows as design/licences.json gives them, written as licences.html writes them."""
    inventory = json.loads((SITE / "design" / "licences.json").read_text(encoding="utf-8"))
    rows: dict[str, list[str]] = {group["id"]: [] for group in inventory["groups"]}
    for component in inventory["components"]:
        version = component["version"] + (f", commit {component['commit'][:12]}" if component.get("commit") else "")
        name = html.escape(inventory["licences"][component["licence"]]["name"])
        if component.get("text"):
            name = f'<a href="{component["text"].lstrip("/")}">{name}</a>'
        rows[component["group"]].append(f"<tr><td>{html.escape(component['name'])}</td><td>{html.escape(version)}</td>"
                                        f"<td>{html.escape(component['by'])}</td><td>{name}</td></tr>")
    return rows


class SiteFiles(unittest.TestCase):
    def test_the_pages_are_there(self):
        for path in [*PAGES.values(), PLAY, PREVIEW, SITE / "release.json", SITE / "js" / "get.js"]:
            self.assertTrue(path.is_file(), path)
        self.assertFalse((SITE / "pages").exists(), "no pages/ folder in the site")

    def test_only_text_files_besides_the_fetched_fonts(self):
        for path in SITE.rglob("*"):
            if path.is_file():
                with self.subTest(file=path.relative_to(SITE).as_posix()):
                    if path.parent.name == "fonts" and path.suffix == ".ttf":
                        continue   # fetched by k2c/sitefonts.py, ignored by git
                    self.assertIn(path.suffix, TEXT_FILES, "no images, icons or other binaries")

    def test_every_page_carries_the_policy(self):
        for path in [*PAGES.values(), PREVIEW]:
            metas = [a for tag, a in parse(path).tags if tag == "meta" and a.get("http-equiv") == "Content-Security-Policy"]
            with self.subTest(page=path.name):
                self.assertEqual([a["content"] for a in metas], [META_CSP])
        # The header form is written out once, in index.html's comment, for the server to send.
        index = " ".join((SITE / "index.html").read_text(encoding="utf-8").split())
        self.assertIn(CSP, index)
        play = [a["content"] for tag, a in parse(PLAY).tags if tag == "meta" and a.get("http-equiv") == "Content-Security-Policy"]
        self.assertEqual(len(play), 1)
        self.assertNotIn("unsafe-inline", play[0])
        self.assertNotIn("'unsafe-eval'", play[0])

    def test_no_inline_script_style_or_handler(self):
        for path in all_html():
            page = parse(path)
            with self.subTest(page=path.relative_to(SITE).as_posix()):
                self.assertFalse(page.inline_script, "an inline <script>")
                self.assertFalse(page.style_element, "a <style> element")
                for tag, attributes in page.tags:
                    self.assertNotIn("style", attributes, f"a style attribute on <{tag}>")
                    self.assertEqual([n for n in attributes if n.startswith("on")], [], f"an event handler on <{tag}>")
                    for name in URL_ATTRIBUTES & set(attributes):
                        value = attributes[name].strip().lower()
                        if tag == "link" and attributes.get("rel") == "icon":
                            self.assertEqual(value, "data:,", "the empty icon only")
                            continue
                        self.assertFalse(value.startswith(("javascript:", "data:")), f"<{tag} {name}>")

    def test_nothing_is_loaded_from_another_host(self):
        for path in all_html():
            for tag, attributes in parse(path).tags:
                for name in URL_ATTRIBUTES & set(attributes):
                    value = attributes[name].strip()
                    with self.subTest(page=path.relative_to(SITE).as_posix(), tag=tag, value=value):
                        self.assertFalse(value.startswith("//"), "a protocol-relative address")
                        self.assertNotIn("?", value, "no query strings")
                        if value == "data:," and tag == "link":
                            continue   # the empty icon
                        if re.match(r"[a-z][a-z0-9+.-]*:", value):
                            self.assertEqual(tag, "a", "only a link may name another host")
                            self.assertIn(value.rstrip("/"), OUTSIDE_LINKS)
        for path in own_files({".css", ".js"}):
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.relative_to(SITE).as_posix()):
                self.assertIsNone(re.search(r"https?://|wss?://", re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)))
                self.assertNotIn("@import", text)
                for url in re.findall(r"url\(\s*['\"]?([^'\")]+)", text):
                    self.assertTrue(url.startswith("../fonts/"), url)
                    self.assertTrue((path.parent / url).resolve().parent == (SITE / "fonts").resolve(), url)

    def test_every_local_link_and_file_exists(self):
        for path in all_html():
            for tag, attributes in parse(path).tags:
                for name in ("href", "src"):
                    value = attributes.get(name, "").split("#")[0]
                    if not value or re.match(r"[a-z][a-z0-9+.-]*:", value):
                        continue
                    target = (path.parent / value).resolve()
                    if value.endswith("/") or value in ("", "."):
                        target = target / "index.html"
                    with self.subTest(page=path.relative_to(SITE).as_posix(), link=value):
                        self.assertFalse(value.startswith("/"), "relative links: the site works under any path")
                        self.assertTrue(str(target).startswith(str(SITE.resolve())), "inside the site")
                        if target.suffix == ".ttf":
                            continue
                        game = (SITE / "play" / "game").resolve()
                        if target.parent == game:
                            # The game's loader page is put at play/game/ by k2c/sitebuild.py.
                            self.assertIn(target.name, sitebuild.PAGE_FILES)
                            target = layout.WEB_SHELL / "page" / target.name
                        self.assertTrue(target.is_file(), target)
        for path in all_html():
            ids = {a["id"] for tag, a in parse(path).tags if "id" in a}
            for tag, attributes in parse(path).tags:
                fragment = attributes.get("href", "")
                if fragment.startswith("#"):
                    with self.subTest(page=path.name, fragment=fragment):
                        self.assertIn(fragment[1:], ids)

    def test_every_class_is_a_component(self):
        known = defined_classes()
        for path in all_html():
            for tag, attributes in parse(path).tags:
                for name in attributes.get("class", "").split():
                    with self.subTest(page=path.relative_to(SITE).as_posix(), cls=name):
                        self.assertIn(name, known)
        for path in own_files({".js"}):
            for literal in re.findall(r"className\s*=\s*failed \? '([^']*)' : '([^']*)'", path.read_text(encoding="utf-8")):
                for name in " ".join(literal).split():
                    self.assertIn(name, known)

    def test_colours_are_tokens(self):
        for path in [*all_html(), *own_files({".js"}), SITE / "design" / "components.css"]:
            with self.subTest(file=path.relative_to(SITE).as_posix()):
                text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
                found = re.findall(r"#[0-9a-fA-F]{3,8}\b(?![-\w])", text) if path.suffix != ".html" else \
                    re.findall(r"(?:fill|stroke|color)=\"#[0-9a-fA-F]{3,8}\"", text)
                allowed = ["#000"] if path.name == "components.css" else []   # the game's canvas
                self.assertEqual([c for c in found if c not in allowed], [])
        public = re.sub(r"/\*.*?\*/", "", (SITE / "design" / "public.css").read_text(encoding="utf-8"), flags=re.S)
        outside_root = re.sub(r":root\s*\{[^}]*\}", "", public)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", outside_root), [], "public.css: colours only in :root")

    def test_scripts_set_no_html(self):
        forbidden = re.compile(r"\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write|createContextualFragment|"
                               r"DOMParser|\beval\(|new Function\(|setAttribute\(\s*['\"](?:style|on\w+)['\"]|"
                               r"\b(?:window\.)?(?:alert|confirm|prompt)\(")
        for path in own_files({".js"}):
            with self.subTest(script=path.relative_to(SITE).as_posix()):
                self.assertIsNone(forbidden.search(path.read_text(encoding="utf-8")))
        get = (SITE / "js" / "get.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"fetch\(\s*'([^']*)'", get), ["release.json"], "the page's one request")
        self.assertEqual(re.findall(r"\bfetch\(", get), ["fetch("])


class SitePages(unittest.TestCase):
    def test_landmarks_title_and_language(self):
        for path in [*PAGES.values(), PLAY]:
            page = parse(path)
            tags = [tag for tag, _ in page.tags]
            with self.subTest(page=path.relative_to(SITE).as_posix()):
                self.assertTrue(page.title.strip())
                self.assertEqual([a.get("lang") for tag, a in page.tags if tag == "html"], ["en"])
                self.assertEqual(tags.count("main"), 1)
                self.assertEqual(tags.count("h1"), 1)
                self.assertEqual(tags.count("footer"), 1)
                self.assertTrue(any(tag == "nav" and a.get("aria-label") for tag, a in page.tags))
                self.assertTrue(any(tag == "meta" and a.get("name") == "viewport" for tag, a in page.tags))
                skip = [a for tag, a in page.tags if tag == "a" and "skip" in a.get("class", "")]
                self.assertEqual(len(skip), 1, "a skip link")
                self.assertEqual(tags.index("a"), tags.index("body") + 1, "the skip link comes first")
                for tag, attributes in page.tags:
                    if tag in ("input", "select", "textarea"):
                        self.assertTrue(attributes.get("id"), "a field has a label")

    def test_the_menu(self):
        for path in [*PAGES.values(), PLAY]:
            page = parse(path)
            in_play = path.parent.name == "play"
            entries = [(a, text) for a, text in page.links if "plank--wide" in a.get("class", "")]
            with self.subTest(page=path.relative_to(SITE).as_posix()):
                self.assertEqual([text for _, text in entries], [text for text, _ in MENU])
                for (a, _), (_, href) in zip(entries, MENU):
                    # Where each entry leads, written relative to the page (the site works under any path).
                    target = (path.parent / a["href"]).resolve()
                    wanted = (SITE / (href or "./")).resolve()
                    self.assertEqual(target, wanted, a["href"])
                    self.assertEqual(a["href"].startswith("../"), in_play and href != "play/", a["href"])
                current = [text for a, text in entries if a.get("aria-current") == "page"]
                self.assertEqual(len(current), 1, "the page's own entry is marked")

    def test_the_fan_notice_once(self):
        for path in [*PAGES.values(), PLAY]:
            with self.subTest(page=path.relative_to(SITE).as_posix()):
                self.assertEqual(parse(path).words().count(NOTICE), 1)

    def test_the_words(self):
        rules = {
            "an exclamation mark": r"!",
            "simply": r"\bsimply\b",
            "seamless": r"\bseamless(?:ly)?\b",
            "Let's": r"\blet['’]s\b",
            "marketing": r"\b(?:amazing|awesome|incredible|powerful|effortless(?:ly)?|stunning|ultimate|"
                         r"cutting-edge|revolutionary|enjoy|welcome|oops|sorry|just)\b",
        }
        for path in all_html():
            text = parse(path).words()
            for name, pattern in rules.items():
                with self.subTest(page=path.relative_to(SITE).as_posix(), rule=name):
                    self.assertIsNone(re.search(pattern, text, flags=re.I), name)

    def test_only_this_servers_name(self):
        for path in own_files(TEXT_FILES):
            names = set(re.findall(r"[\w.-]*911bob\.dev", path.read_text(encoding="utf-8"), flags=re.I))
            with self.subTest(file=path.relative_to(SITE).as_posix()):
                self.assertLessEqual({n.lower() for n in names}, {"k2c.911bob.dev"})

    def test_the_home_page_says_what_is_needed_and_what_it_is_not(self):
        page = parse(PAGES["index.html"])
        self.assertIn("What you need", page.headings)
        words = page.words()
        for fact in ("Steam", "Android 9", "Windows", "fan project", "ships no game files"):
            self.assertIn(fact, words)

    def test_few_choices(self):
        # The home page has no account part; the account page signed out is one panel with two
        # forms (one shown at a time) and the other ways as links; the Play page's cloud saves are
        # one line.
        home = parse(PAGES["index.html"])
        self.assertNotIn("cloud", {a.get("id") for _, a in home.tags})
        self.assertFalse(any(tag == "script" for tag, _ in home.tags), "the home page runs no script")
        account = (SITE / "account.html").read_text(encoding="utf-8")
        panel = account[account.index('<section id="signed-out"'):]
        panel = panel[:panel.index("</section>")]
        self.assertEqual(panel.count("<form"), 2)
        self.assertNotIn("<section", panel[1:])
        for link in ('id="show-register" href="#register"', 'id="local" href="play/"'):
            self.assertIn(link, panel)
        play = PLAY.read_text(encoding="utf-8")
        self.assertRegex(play, r'<p id="play-cloud"[^>]*>')
        for tag, attributes in parse(PAGES["account.html"]).tags:
            if attributes.get("id") in ("sessions", "devices"):
                self.assertEqual(tag, "tbody")
        self.assertIn('<details class="more" id="more">', account)

    def test_what_the_server_keeps_is_said_once(self):
        # The FAQ says it; the home and account pages link there instead of repeating it.
        self.assertIn("privacy", {a.get("id") for _, a in parse(PAGES["faq.html"]).tags})
        for name, path in PAGES.items():
            words = parse(path).words()
            with self.subTest(page=name):
                self.assertEqual(words.count("a hash of its password"), 1 if name == "faq.html" else 0)
                self.assertEqual(words.count("overwritten after 30 MB"), 1 if name == "faq.html" else 0)
        for name in ("index.html", "account.html"):
            self.assertIn("faq.html#privacy", [a.get("href") for a, _ in parse(PAGES[name]).links], name)

    def test_the_patcher_page(self):
        page = parse(PAGES["get.html"])
        ids = {a.get("id") for _, a in page.tags}
        for kind in ("android", "pc"):
            for field in ("file", "version", "size", "sha256", "figures", "none", "link", "actions"):
                self.assertIn(f"{kind}-{field}", ids)
        self.assertIn("release-notice", ids)
        steps = (SITE / "get.html").read_text(encoding="utf-8")
        block = steps[steps.index('<ol class="steps">'):]
        block = block[:block.index("</ol>")]
        self.assertEqual(block.count("<li>"), 5, "the five steps")
        self.assertIn("Install unknown apps", page.words())

    def test_the_play_shell(self):
        text = PLAY.read_text(encoding="utf-8")
        self.assertRegex(text, r'<main id="play-root"[^>]*>')
        self.assertIn("PLAYER MOUNT POINT", text)

    def test_licences_and_credits(self):
        text = (SITE / "licences.html").read_text(encoding="utf-8")
        words = parse(SITE / "licences.html").words()
        self.assertIn("AGPL-3.0-or-later", words)
        self.assertIn('<a href="https://morphe.software">morphe.software</a>', text)
        self.assertIn("None of its code is included", words)
        for group, rows in licence_rows().items():
            table = re.search(rf'<table[^>]*data-group="{group}"[^>]*>.*?<tbody>(.*?)</tbody>', text, flags=re.S)
            self.assertIsNotNone(table, group)
            have = [line.strip() for line in table.group(1).strip().splitlines()]
            self.assertEqual(have, rows, f"licences.html, group {group}: paste these rows from design/licences.json:\n"
                             + "\n".join(rows))


class ReleaseFile(unittest.TestCase):
    def test_a_prerelease_is_marked_on_the_page(self):
        script = (SITE / "js" / "get.js").read_text(encoding="utf-8")
        self.assertIn("release.experimental === true", script)
        self.assertIn("Experimental: K2C Port is early", script)
        # The sample is no pre-release: it shows no download buttons at all.
        release = json.loads((SITE / "release.json").read_text(encoding="utf-8"))
        self.assertNotIn("prerelease", release)

    def test_the_sample_has_the_form_the_page_reads(self):
        release = json.loads((SITE / "release.json").read_text(encoding="utf-8"))
        self.assertIs(release.get("sample"), True, "the file in the repository is a sample")
        self.assertIn("SAMPLE", release.get("about", ""))
        self.assertRegex(release["patcher"]["version"], r"^\d+\.\d+\.\d+$")
        for kind in ("android", "pc"):
            item = release["patcher"][kind]
            with self.subTest(kind=kind):
                self.assertRegex(item["version"], r"^\d+\.\d+\.\d+$")
                self.assertRegex(item["file"], r"^[0-9A-Za-z._+-]+$")
                self.assertTrue(item["url"].startswith("https://") and item["url"].endswith(item["file"]))
                self.assertIsInstance(item["bytes"], int)
                self.assertGreater(item["bytes"], 0)
                self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
        for game, entry in release["games"].items():
            with self.subTest(game=game):
                self.assertRegex(game, r"^\d+\.\d+\.\d+$")
                self.assertRegex(entry["patch"], r"^\d+\.\d+\.\d+$")
                self.assertIsInstance(entry["protocol"], int)


if __name__ == "__main__":
    unittest.main()
