# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser target's programs on the phone: ``python -m k2c.webtools ensure``.

The phone patcher app carries the browser build's two programs, node and binaryen's wasm-opt, in
its native library directory, and every library they load in the tool archive's ``tc/lib``
(``k2c.patcherbundle``, ``WEB_EXECUTABLES``, ``web_tools``): a browser build downloads nothing for
them. ``webtools.json`` in the tool archive names the programs and the links to make.

    python -m k2c.webtools ensure --tools <files/tools> --out <files/webtools> --libs <native lib dir>

``ensure`` makes the links ``bin/node`` and ``bin/wasm-opt`` to the programs (made again at every
call: the native library directory moves when the app is updated) and starts both once to see
that they load.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

LIST_NAME = "webtools.json"
EXIT_FAILED = 1


class WebToolsError(Exception):
    """Something the player has to know about: a missing list, a program that does not start."""


def progress(done: int, total: int, text: str) -> None:
    print(f"@progress {int(done)} {int(total)} {' '.join(str(text).split())}", flush=True)


def load_list(tools: Path) -> dict:
    path = Path(tools) / LIST_NAME
    try:
        listing = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise WebToolsError(f"{path} is missing: this tool bundle has no browser tools") from error
    if listing.get("format") != 1 or not isinstance(listing.get("programs"), dict):
        raise WebToolsError(f"{path} is not a list this version understands")
    return listing


def link_programs(listing: dict, out: Path, libs: Path) -> None:
    for library, name in listing.get("programs", {}).items():
        target, link = Path(libs) / library, Path(out) / name
        if link.is_symlink() and os.readlink(link) == str(target):
            continue
        if link.is_symlink() or link.exists():
            link.unlink()
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)


def check_programs(listing: dict, out: Path, library_path: list[str]) -> dict:
    """Start each program once (``--version``) with the libraries: that it loads is the check."""
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.pathsep.join([str(Path(out) / "lib"), *library_path])
    versions = {}
    for name in listing.get("programs", {}).values():
        program = Path(out) / name
        try:
            done = subprocess.run([str(program), "--version"], capture_output=True, text=True, env=env, timeout=120)
        except OSError as error:
            raise WebToolsError(f"{program} cannot be started: {error}") from error
        if done.returncode != 0:
            raise WebToolsError(f"{program} does not start with these libraries (exit code {done.returncode}): "
                                f"{(done.stderr or done.stdout).strip()[:400]}; a newer patcher is needed")
        versions[name] = (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr) else ""
    return versions


def ensure(tools: Path, out: Path, libs: Path | None, library_path: list[str] = (), say=print,
           check: bool = True) -> dict:
    listing = load_list(tools)
    out = Path(out)
    (out / "lib").mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    report: dict = {}
    if libs is not None:
        link_programs(listing, out, libs)
        if check:
            report["programs"] = check_programs(listing, out, list(library_path))
    report["seconds"] = round(time.monotonic() - started, 1)
    progress(1, 1, "the browser tools are ready")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.webtools", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    get = commands.add_parser("ensure", help="link the programs and start them once")
    get.add_argument("--tools", type=Path, required=True, help="the unpacked tool archive (it holds webtools.json)")
    get.add_argument("--out", type=Path, required=True)
    get.add_argument("--libs", type=Path, help="the app's native library directory (the programs)")
    get.add_argument("--library-path", action="append", default=[], help="more library folders (the tool archive's)")
    get.add_argument("--no-check", action="store_true", help="do not start the programs")
    args = parser.parse_args(argv)
    try:
        report = ensure(args.tools, args.out, args.libs, args.library_path, check=not args.no_check)
        print(json.dumps(report, indent=1), flush=True)
        return 0
    except (WebToolsError, OSError) as error:
        print(f"webtools: {error}", file=sys.stderr, flush=True)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
