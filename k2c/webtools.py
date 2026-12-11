# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser target's libraries on the phone: ``python -m k2c.webtools ensure``.

The phone patcher app carries the browser build's two programs, node and binaryen's wasm-opt, in
its native library directory (``k2c.patcherbundle``, ``WEB_EXECUTABLES``). The libraries they
load that the tool archive does not hold (ICU, c-ares, SQLite, binaryen's own) are not in the APK:
a player who builds for Android alone never needs them. For a browser build the app fetches them
here, in its step 3, from their publisher: Termux's package server, the same packages the
programs were taken from. The list is ``webtools.json`` in the tool archive, written by the
bundle from the same package index as the programs: every package's address, size, SHA-256 and
licence, and which of its files are kept under which name.

    python -m k2c.webtools plan   --tools <files/tools>
    python -m k2c.webtools ensure --tools <files/tools> --out <files/webtools> --libs <native lib dir>

``ensure`` checks what is there and fetches only what is missing or wrong; then it makes the
links ``bin/node`` and ``bin/wasm-opt`` to the programs (made again at every call: the native
library directory moves when the app is updated) and starts both once to see that they load.

Termux keeps only the newest build of a package on its server. When a listed file is gone, the
package is looked up in Termux's current index, and its newer build is taken if it holds every
library the programs ask for by the same name; its SHA-256 then comes from that index (read over
HTTPS from the same server). If it does not, the programs of this app version cannot use it and
the message says that a newer patcher is needed.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import posixpath
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "k2c-webtools/1"
LIST_NAME = "webtools.json"
STAMP_NAME = "k2c-webtools.json"
EXIT_FAILED = 1


class WebToolsError(Exception):
    """Something the player has to know about: no network, a changed package, a program that does not start."""


def progress(done: int, total: int, text: str) -> None:
    print(f"@progress {int(done)} {int(total)} {' '.join(str(text).split())}", flush=True)


def load_list(tools: Path) -> dict:
    path = Path(tools) / LIST_NAME
    try:
        listing = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise WebToolsError(f"{path} is missing: this tool bundle has no browser tools") from error
    if listing.get("format") != 1 or not isinstance(listing.get("packages"), list):
        raise WebToolsError(f"{path} is not a list this version understands")
    return listing


def download_bytes(listing: dict) -> int:
    return sum(int(item["size"]) for item in listing["packages"])


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _ssl_context():
    from .unityfetch import ssl_context
    return ssl_context()


def _get(url: str, say=None, total: int = 0, done_before: int = 0, grand_total: int = 0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    chunks, got = [], 0
    with urllib.request.urlopen(request, timeout=120, context=_ssl_context()) as reply:
        while True:
            block = reply.read(1 << 18)
            if not block:
                break
            chunks.append(block)
            got += len(block)
            if say and grand_total:
                progress((done_before + got) >> 20, max(1, grand_total >> 20), "downloading the browser tools, MB")
    return b"".join(chunks)


def deb_members(deb: bytes) -> tarfile.TarFile:
    """The data archive of a ``.deb`` (an ``ar`` file holding ``data.tar.xz``)."""
    if deb[:8] != b"!<arch>\n":
        raise WebToolsError("not a .deb file")
    at = 8
    while at + 60 <= len(deb):
        name = deb[at:at + 16].decode("ascii", "replace").strip().rstrip("/")
        size = int(deb[at + 48:at + 58].decode("ascii").strip())
        body = deb[at + 60:at + 60 + size]
        if name.startswith("data.tar"):
            if name.endswith(".zst"):
                raise WebToolsError("a zstd-compressed .deb: not supported")
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        at += 60 + size + (size & 1)
    raise WebToolsError(".deb without a data archive")


def deb_files(deb: bytes, wanted: dict[str, str]) -> dict[str, bytes]:
    """``{name: bytes}`` for ``wanted`` (name -> path in the package); a path may be a link in the
    package, which is followed. A path the package does not have is looked for under ``name``, the
    name the programs load, in the same folder: lists from patcher 0.1.1 name the versioned file
    (``lib/libsqlite3.so.3.54.1``), which a newer build of the package no longer has, while its
    link ``lib/libsqlite3.so`` is still there."""
    files, links = {}, {}
    with deb_members(deb) as archive:
        for member in archive:
            path = member.name.lstrip("./") if member.name.startswith("./") else member.name
            if member.isfile():
                files[path] = member
            elif member.issym() or member.islnk():
                links[path] = member
        def follow(path: str) -> str:
            for _ in range(8):
                if path in files or path not in links:
                    break
                link = links[path]
                target = link.linkname
                if link.issym() and not target.startswith("/"):
                    target = os.path.normpath(os.path.join(os.path.dirname(path), target)).replace("\\", "/")
                path = target.lstrip("/").lstrip("./") if link.islnk() or target.startswith("/") else target
            return path

        out = {}
        for name, listed in wanted.items():
            path = follow(listed)
            if path not in files:
                path = follow(posixpath.join(posixpath.dirname(listed), name))
            if path not in files:
                raise WebToolsError(f"the package has no {listed}")
            out[name] = archive.extractfile(files[path]).read()
    return out


def termux_index(listing: dict) -> dict[str, dict[str, str]]:
    """Termux's current package index for the list's architecture: name -> fields."""
    url = f"{listing['repo']}/dists/stable/main/binary-{listing['arch']}/Packages"
    text = _get(url).decode("utf-8", "replace")
    packages = {}
    for block in text.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line[:1] not in (" ", "\t") and ":" in line:
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        if "Package" in fields:
            packages[fields["Package"]] = fields
    return packages


def _fetch_package(item: dict, listing: dict, index_cache: dict, say, done: int, total: int) -> tuple[dict, bytes]:
    """The package's ``.deb``: the listed build, or the newer build Termux has now (see above)."""
    try:
        data = _get(item["url"], say, int(item["size"]), done, total)
        if len(data) != int(item["size"]) or hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise WebToolsError(f"{item['url']}: the file is not the one listed (size or SHA-256 differs)")
        return item, data
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise WebToolsError(f"{item['url']}: the server answered {error.code}") from error
    if "index" not in index_cache:
        index_cache["index"] = termux_index(listing)
    fields = index_cache["index"].get(item["name"])
    if not fields or "Filename" not in fields or "SHA256" not in fields:
        raise WebToolsError(f"Termux no longer has the package {item['name']}; a newer patcher is needed")
    newer = {**item, "version": fields.get("Version", ""), "url": f"{listing['repo']}/{fields['Filename']}",
             "sha256": fields["SHA256"], "size": int(fields.get("Size", 0) or 0), "replaced": item["version"]}
    say(f"webtools: {item['name']} {item['version']} is no longer on Termux's server; trying {newer['version']}")
    data = _get(newer["url"], say, newer["size"], done, total)
    if hashlib.sha256(data).hexdigest() != newer["sha256"]:
        raise WebToolsError(f"{newer['url']}: the file's SHA-256 is not the one Termux's index gives")
    return newer, data


def _stamp(out: Path) -> dict:
    try:
        return json.loads((out / STAMP_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def missing(listing: dict, out: Path) -> list[dict]:
    """The listed packages whose libraries are not in ``out/lib`` as they were written."""
    written = _stamp(out).get("files", {})
    result = []
    for item in listing["packages"]:
        for name in item["files"]:
            path = Path(out) / "lib" / name
            if not path.is_file() or written.get(name) != _sha256_file(path):
                result.append(item)
                break
    return result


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
    todo = missing(listing, out)
    total = sum(int(item["size"]) for item in todo)
    report = {"packages": [], "downloaded_bytes": 0}
    stamp = _stamp(out)
    written = stamp.get("files", {})
    index_cache: dict = {}
    for item in todo:
        got, data = _fetch_package(item, listing, index_cache, say, report["downloaded_bytes"], total)
        report["downloaded_bytes"] += len(data)
        try:
            files = deb_files(data, got["files"])
        except WebToolsError as error:
            if "replaced" in got:
                raise WebToolsError(f"Termux's newer {got['name']} {got['version']} lacks a library this patcher's "
                                    f"programs need ({error}); a newer patcher is needed") from error
            raise
        for name, content in files.items():
            target = out / "lib" / name
            temporary = target.with_name(name + ".part")
            temporary.write_bytes(content)
            os.replace(temporary, target)
            written[name] = hashlib.sha256(content).hexdigest()
        report["packages"].append({key: got[key] for key in ("name", "version", "url", "sha256", "size", "license")
                                   if key in got} | ({"replaced": got["replaced"]} if "replaced" in got else {}))
        say(f"webtools: {got['name']} {got['version']} ({len(data) / 2**20:.1f} MB, {got.get('license', '')})")
    (out / STAMP_NAME).write_text(json.dumps({"files": written}, indent=1), encoding="utf-8")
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
    plan = commands.add_parser("plan", help="what would be fetched: packages, sizes, licences")
    plan.add_argument("--tools", type=Path, required=True, help="the unpacked tool archive (it holds webtools.json)")
    plan.add_argument("--out", type=Path, help="the folder that may hold some of them already")
    get = commands.add_parser("ensure", help="check and fetch what is missing, link and start the programs")
    get.add_argument("--tools", type=Path, required=True)
    get.add_argument("--out", type=Path, required=True)
    get.add_argument("--libs", type=Path, help="the app's native library directory (the programs)")
    get.add_argument("--library-path", action="append", default=[], help="more library folders (the tool archive's)")
    get.add_argument("--no-check", action="store_true", help="do not start the programs")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            listing = load_list(args.tools)
            todo = missing(listing, args.out) if args.out else listing["packages"]
            print(json.dumps({"publisher": listing.get("publisher"), "download_bytes": download_bytes({"packages": todo}),
                              "packages": [{key: item[key] for key in ("name", "version", "size", "license", "url")}
                                           for item in todo]}, indent=1))
            return 0
        report = ensure(args.tools, args.out, args.libs, args.library_path, check=not args.no_check)
        print(json.dumps(report, indent=1), flush=True)
        return 0
    except (WebToolsError, OSError, urllib.error.URLError) as error:
        print(f"webtools: {error}", file=sys.stderr, flush=True)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
