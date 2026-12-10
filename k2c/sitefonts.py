# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetch the site's three fonts into ``apps/site/fonts/``.

    python -m k2c.sitefonts

The repository holds no binaries, fonts included, so the site's faces are fetched once, from one
pinned commit of the Google Fonts repository, and checked against the checksums below before
they are written. All three are under the SIL Open Font License 1.1; the licence texts are in
the repository beside where the fonts land. Nothing else is downloaded and nothing is run.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

from . import layout
from .androidsdk import ToolError

TARGET = layout.SITE / "fonts"
#: github.com/google/fonts at this commit (2026-12-05)
SOURCE = "https://raw.githubusercontent.com/google/fonts/4662aa00aa3cbe69de11428b65ead922c2ab9683/ofl/"
#: file name here -> (path there, SHA-256)
FONTS = {
    "Jacquard24-Regular.ttf": ("jacquard24/Jacquard24-Regular.ttf",
                               "8e5b1bdb8b6087d6175f1d9edd2634e38b10fb109c0955c24ad55272a866ed49"),
    "EBGaramond-Variable.ttf": ("ebgaramond/EBGaramond%5Bwght%5D.ttf",
                                "ef9512f92f6d579e5dc75af59a5a4b1b8b47d2eda89e00b954d44520e5369027"),
    "EBGaramond-Italic-Variable.ttf": ("ebgaramond/EBGaramond-Italic%5Bwght%5D.ttf",
                                       "bba2c4499c93c9612b90b9825d32b07da52fce2fe57562a1eb6b833553f93c4e"),
    "Silkscreen-Regular.ttf": ("silkscreen/Silkscreen-Regular.ttf",
                               "c845473330b94c2079ce9af01c51ac8ba2d99c24f4d14c039843bbb8e642ebd8"),
    "Silkscreen-Bold.ttf": ("silkscreen/Silkscreen-Bold.ttf",
                            "768476aa712d4f5c3e18d3bce80f980a8bd3f72b7094d22ec5e768df3acfed61"),
}


def missing(target: Path = TARGET) -> list[str]:
    """The fonts that are not there, or are not the files this was written for."""
    wrong = []
    for name, (_, digest) in FONTS.items():
        path = target / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            wrong.append(name)
    return wrong


def fetch(target: Path = TARGET, say=print, get=None) -> list[str]:
    """Fetch what is missing; returns the names fetched. ``get(url) -> bytes`` is for tests."""
    get = get or (lambda url: urllib.request.urlopen(url, timeout=60).read())
    target.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name in missing(target):
        where, digest = FONTS[name]
        try:
            data = get(SOURCE + where)
        except OSError as error:
            raise ToolError(f"could not fetch the font {name}: {error}") from None
        found = hashlib.sha256(data).hexdigest()
        if found != digest:
            raise ToolError(f"the font {name} from {SOURCE + where} is not the file expected "
                            f"(SHA-256 {found}); nothing was written")
        (target / name).write_bytes(data)
        fetched.append(name)
        say(f"site fonts: {name} ({len(data) // 1024} KB)")
    return fetched


def main(argv: list[str] | None = None) -> int:
    try:
        fetched = fetch()
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"site fonts: {len(fetched)} fetched, {len(FONTS) - len(fetched)} already there, in {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
