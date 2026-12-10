# SPDX-License-Identifier: AGPL-3.0-or-later
"""The public web root in one folder: the site (``apps/site/``) and, at ``play/game/``, the game's
loader page (``port/web-shell/page/``), which the Play page shows in its frame.

No game files and no build output go in: the loader page is the same handful of files a browser
build carries beside its code (``k2c/webgame.py``, ``PAGE_FILES``), and the site's files are taken
as they are, leaving out hidden names and anything that looks like a build or a game file. The
relay serves the folder (``K2C_RELAY_WEB_ROOT``, docs/services/relay.md, "Web root"); the server
image is made with it (``services/relay/Dockerfile``), and a self-hoster runs it to get the same
folder::

    python -m k2c sitebuild <out>          (or python -m k2c.sitebuild <out>)

Standard library only, and nothing of the package but ``k2c.layout``: the image's build stage has
only these two files of it.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import layout

#: The loader page's files, the same list as ``k2c.webgame.PAGE_FILES`` (a unit test holds them equal;
#: importing webgame here would pull the whole browser pipeline into the image's build stage).
PAGE_FILES = ("index.html", "k2c-page.css", "k2c-host.js", "k2c-loader.js", "k2c-archive.js", "k2c-saves.js", "k2c-cloud.js",
              "k2c-icon.svg")
#: Where the loader page goes in the web root (docs/port/browser-bundle.md).
GAME_PAGE = "play/game"
#: Never part of the web root: build output, game data, browser files, archives, keys.
REFUSED_SUFFIXES = {".wasm", ".data", ".unityweb", ".k2cweb", ".k2csave", ".bundle", ".assets", ".ress", ".resource",
                    ".apk", ".aab", ".zip", ".gz", ".br", ".so", ".dll", ".exe", ".pem", ".key", ".p12", ".jks",
                    ".keystore", ".db"}
#: Written into the folder, so a later run knows the folder is its own and may replace it.
MARKER = ".k2c-sitebuild"


class SiteError(RuntimeError):
    pass


def site_files(site: Path = layout.SITE) -> list[str]:
    """The site's files that go into the web root, relative, with forward slashes, sorted."""
    site = Path(site)
    if not (site / "index.html").is_file():
        raise SiteError(f"{site} is not the site: it has no index.html")
    found = []
    for path in site.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(site).as_posix()
        parts = relative.split("/")
        if any(part.startswith(".") for part in parts) or relative.startswith(GAME_PAGE + "/"):
            continue
        if path.suffix.lower() in REFUSED_SUFFIXES:
            continue
        found.append(relative)
    return sorted(found)


def assemble(out: Path, site: Path = layout.SITE, page: Path = layout.WEB_SHELL / "page") -> list[str]:
    """Write the web root into ``out`` and return its files (relative, sorted).

    ``out`` must be new, empty, or a folder this function wrote before (it is then replaced). It may
    not lie inside the site or the loader page's folder.
    """
    out, site, page = Path(out).resolve(), Path(site).resolve(), Path(page).resolve()
    for source in (site, page):
        if out == source or source in out.parents:
            raise SiteError(f"{out} lies inside {source}; pick a folder outside it")
    if out.exists():
        if not out.is_dir():
            raise SiteError(f"{out} is a file")
        if any(out.iterdir()):
            if not (out / MARKER).is_file():
                raise SiteError(f"{out} is not empty and was not made by sitebuild; pick a new folder")
            shutil.rmtree(out)
    files = site_files(site)
    missing = [name for name in PAGE_FILES if not (page / name).is_file()]
    if missing:
        raise SiteError(f"the loader page in {page} lacks {', '.join(missing)}")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("made by python -m k2c sitebuild; replaced by the next run\n", encoding="utf-8")
    for relative in files:
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(site / relative, target)
    for name in PAGE_FILES:
        target = out / GAME_PAGE / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(page / name, target)
    return sorted(files + [f"{GAME_PAGE}/{name}" for name in PAGE_FILES])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c sitebuild", description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path, help="the folder to write (new, empty, or made by an earlier run)")
    parser.add_argument("--site", type=Path, default=layout.SITE, help=argparse.SUPPRESS)
    parser.add_argument("--page", type=Path, default=layout.WEB_SHELL / "page", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        files = assemble(args.out, args.site, args.page)
    except (SiteError, OSError) as error:
        print(f"sitebuild: {error}", file=sys.stderr)
        return 1
    fonts = sum(1 for name in files if name.startswith("fonts/") and name.endswith(".ttf"))
    print(f"{len(files)} files in {args.out} (the site, and the loader page at /{GAME_PAGE}/)")
    if not fonts:
        print("no fonts: run python -m k2c.sitefonts first, or the pages fall back to the browser's fonts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
