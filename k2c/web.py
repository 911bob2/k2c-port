# SPDX-License-Identifier: AGPL-3.0-or-later
"""``python -m k2c web <command>``: the browser build once it is built.

    python -m k2c web serve            # serve dist/web on http://127.0.0.1:8000
    python -m k2c web serve --port 8080 --root dist/web
    python -m k2c web bench            # frame times, load time, memory and download size per device class

The build itself is ``python -m k2c build --target web``.
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "serve": ("k2c.webserve", "serve the built game with the headers and compression a browser needs"),
    "bench": ("k2c.webbench", "measure the built game in a real browser, per device class"),
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help") or argv[0] not in COMMANDS:
        print(__doc__.strip())
        print("\ncommands:")
        for name, (_, text) in COMMANDS.items():
            print(f"  {name:8s} {text}")
        return 0 if argv and argv[0] in ("-h", "--help") else 2
    module = importlib.import_module(COMMANDS[argv[0]][0])
    return int(module.main(argv[1:]) or 0)
