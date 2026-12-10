# SPDX-License-Identifier: AGPL-3.0-or-later
"""Paths of the build machine: keep them out of the release files, and find them when they get in.

A compiler writes down where its sources were: ``__FILE__`` in assert and log strings, the PDB
path in a .NET assembly's debug directory, debug information. A release file that carries one
names the builder's account and folder layout. So the builds of what ships map those folders to
neutral names (``prefix_map_flags`` for clang, ``DOTNET_NO_DEBUG`` for ``dotnet``), and
``k2c release`` and ``k2c.patchbundle`` refuse a file that still names one (``scan_file``):

    python -m k2c.buildpaths FILE...    scan files; archives are opened (zip, APK, jar, xz, gzip, tar,
                                        the tool bundle's k2cb), every member at every depth

What is looked for: the home folder of the account that builds and the repository's root (this
checkout, the folder it resolves to, and the main checkout of a worktree), in either slash style,
with doubled backslashes, in ASCII/UTF-8 and UTF-16, case ignored.
"""
from __future__ import annotations

import argparse
import functools
import gzip
import io
import lzma
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: ``dotnet build``/``publish`` properties for an assembly that ships: no PDB and no debug
#: directory, so the assembly does not name the folder it was compiled in.
DOTNET_NO_DEBUG = ("-p:DebugType=none", "-p:DebugSymbols=false")
#: Archives inside archives are opened down to this depth.
MAX_DEPTH = 8
_K2CB = b"K2CB1\n"


# -- the folders ----------------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _main_checkout(root: str) -> str | None:
    """The main checkout of the repository ``root`` belongs to (a worktree's is elsewhere)."""
    try:
        proc = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root,
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    common = proc.stdout.strip()
    if proc.returncode != 0 or not common:
        return None
    return str(Path(common).parent)


def _variants(path: Path | str) -> list[str]:
    """A folder as given and as it resolves to (a junction, a link, a short name)."""
    found = [str(path)]
    try:
        found.append(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    return list(dict.fromkeys(os.path.normpath(item) for item in found))


def repository_roots(root: Path = ROOT) -> list[str]:
    """This checkout's root, the folder it resolves to and the main checkout's root."""
    roots = _variants(root)
    main = _main_checkout(str(root))
    if main:
        roots += _variants(main)
    return list(dict.fromkeys(roots))


def private_roots(root: Path = ROOT, home: Path | str | None = None) -> list[str]:
    """The folders no release file may name: the home folder and the repository's roots."""
    home = Path.home() if home is None else home
    return list(dict.fromkeys(_variants(home) + repository_roots(root)))


# -- keeping them out -----------------------------------------------------------------------------

def prefix_maps(extra: dict | None = None, root: Path = ROOT, home: Path | str | None = None) -> list[tuple[str, str]]:
    """(folder, neutral name) pairs: the home folder as ``~``, the repository's roots as ``k2c``,
    and ``extra`` (folder -> name: a work folder outside the repository, the NDK). Each folder as
    given and resolved, in both slash styles, shortest first: GCC and newer clang apply the last
    matching map, older clang the longest, and both then pick the most specific folder."""
    home = Path.home() if home is None else home
    named = [(item, "~") for item in _variants(home)]
    named += [(item, "k2c") for item in repository_roots(root)]
    for folder, name in (extra or {}).items():
        named += [(item, name) for item in _variants(folder)]
    pairs: dict[str, str] = {}
    for folder, name in named:
        for form in (folder, folder.replace("\\", "/")):
            pairs[form.rstrip("\\/") or form] = name
    return sorted(pairs.items(), key=lambda item: (len(item[0]), item[0]))


def prefix_map_flags(extra: dict | None = None, root: Path = ROOT, home: Path | str | None = None) -> list[str]:
    """clang/GCC options that write the build machine's folders as neutral names in ``__FILE__``,
    debug information and coverage data (``-ffile-prefix-map``)."""
    return [f"-ffile-prefix-map={folder}={name}" for folder, name in prefix_maps(extra, root, home)]


# -- finding them ---------------------------------------------------------------------------------

def _components(path: str) -> list[str]:
    """The names of a path without its drive or root: ``C:\\Users\\me`` -> ``["Users", "me"]``."""
    parts = [part for part in re.split(r"[\\/]+", path) if part]
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return parts


def path_pattern(path: str) -> re.Pattern | None:
    """A pattern for ``path`` as text: either slash style (also doubled, as escaped in JSON or C),
    any drive spelling before it, ASCII/UTF-8 or UTF-16LE, case ignored. None for a root alone."""
    parts = _components(path)
    if not parts:
        return None

    def wide(text: str) -> bytes:
        return b"".join(re.escape(char.encode("utf-16-le")) for char in text)
    narrow = rb"[\\/]+" + rb"[\\/]+".join(re.escape(part.encode("utf-8")) for part in parts) + rb"(?![\w-])"
    utf16 = (rb"(?:[\\/]\x00)+" + rb"(?:[\\/]\x00)+".join(wide(part) for part in parts)
             + rb"(?![\w-]\x00)")
    return re.compile(narrow + b"|" + utf16, re.IGNORECASE)


@dataclass(frozen=True)
class Needle:
    folder: str
    pattern: re.Pattern
    quick: tuple[bytes, bytes]      # the last name, lower case, in ASCII and UTF-16: a fast first test


def needles(folders: list[str] | None = None) -> list[Needle]:
    """What ``scan_bytes`` looks for (default: ``private_roots()``)."""
    found = []
    for folder in folders if folders is not None else private_roots():
        pattern = path_pattern(folder)
        if pattern is not None:
            last = _components(folder)[-1].lower()
            found.append(Needle(folder, pattern, (last.encode("utf-8"), last.encode("utf-16-le"))))
    return found


def scan_bytes(data: bytes, wanted: list[Needle]) -> dict[str, int]:
    """How often each folder occurs in ``data`` (folders that do not occur are left out)."""
    lower = None
    hits = {}
    for needle in wanted:
        if lower is None:
            lower = data.lower()
        if needle.quick[0] not in lower and needle.quick[1] not in lower:
            continue
        count = sum(1 for _ in needle.pattern.finditer(data))
        if count:
            hits[needle.folder] = count
    return hits


@dataclass(frozen=True)
class Finding:
    entry: str          # the file, then "!/" and the member for each archive it is in
    hits: dict          # private folder -> how often it occurs (a home folder holds the repository)
    sample: str         # the text around the first occurrence

    @property
    def count(self) -> int:
        return max(self.hits.values())

    def line(self) -> str:
        named = ", ".join(f"{count} x {folder}" for folder, count in self.hits.items())
        return f"{self.entry}: {named} (e.g. {self.sample})"


def _sample(data: bytes, pattern: re.Pattern) -> str:
    match = pattern.search(data)
    if match is None:
        return ""
    text = data[max(0, match.start() - 8):match.end() + 48]
    if b"\x00" in match.group(0):
        text = text.replace(b"\x00", b"")
    return text.decode("utf-8", "replace").encode("ascii", "replace").decode("ascii").replace("\n", " ")


def _k2cb_members(stream):
    from .patcherbundle import KIND_FILE, read_archive
    for kind, _mode, path, payload in read_archive(stream):
        if kind == KIND_FILE:
            yield path, payload


def _members(data: bytes):
    """(name, bytes) of each member when ``data`` is an archive this scanner opens, else None.
    Names of members are yielded as members too (``name`` ending in ``!names``)."""
    head = data[:512]
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        def zipped():
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = [info.filename.encode("utf-8") + b"\n" + info.comment + b"\n" + info.extra
                         for info in archive.infolist()]
                yield "!names", b"\n".join(names) + archive.comment
                for info in archive.infolist():
                    if not info.is_dir():
                        yield info.filename, archive.read(info)
        return zipped()
    if head.startswith(b"\xfd7zXZ\x00"):
        return iter([("!xz", lzma.decompress(data))])
    if head.startswith(b"\x1f\x8b"):
        return iter([("!gz", gzip.decompress(data))])
    if head.startswith(_K2CB):
        def bundled():
            stream = io.BytesIO(data)
            names = []
            for path, payload in _k2cb_members(stream):
                names.append(path)
                yield path, payload
            yield "!names", "\n".join(names).encode("utf-8")
        return bundled()
    if len(head) >= 262 and head[257:262] == b"ustar":
        def tarred():
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                yield "!names", "\n".join(f"{member.name}\n{member.linkname}" for member in archive.getmembers()).encode()
                for member in archive.getmembers():
                    if member.isfile():
                        yield member.name, archive.extractfile(member).read()
        return tarred()
    return None


@dataclass
class Scan:
    findings: list
    members: int = 0
    errors: list = None

    def __post_init__(self):
        self.errors = self.errors or []


def scan_data(name: str, data: bytes, wanted: list[Needle], scan: Scan | None = None, depth: int = 0) -> Scan:
    """Look in ``data`` or, when it is an archive, in the names and contents of its members
    (recursively; an archive's own bytes only repeat its members, or hide them compressed)."""
    scan = scan if scan is not None else Scan([])
    scan.members += 1
    members = _members(data) if depth < MAX_DEPTH else None
    if members is not None:
        try:
            for member, payload in members:
                joined = name + member if member.startswith("!") else f"{name}!/{member}"
                scan_data(joined, payload, wanted, scan, depth + 1)
            return scan
        except (zipfile.BadZipFile, lzma.LZMAError, OSError, EOFError, tarfile.TarError, ValueError,
                IndexError, UnicodeDecodeError) as error:
            scan.errors.append(f"{name}: not readable as an archive ({type(error).__name__}: {error})")
    hits = scan_bytes(data, wanted)
    if hits:
        pattern = next(needle.pattern for needle in wanted if needle.folder in hits)
        scan.findings.append(Finding(name, hits, _sample(data, pattern)))
    return scan


def scan_file(path: Path, wanted: list[Needle] | None = None) -> Scan:
    """Scan one release file, every member of every archive in it included."""
    wanted = needles() if wanted is None else wanted
    path = Path(path)
    return scan_data(path.name, path.read_bytes(), wanted)


def scan_folder(folder: Path, wanted: list[Needle] | None = None) -> Scan:
    """Scan every file below ``folder`` (and the archives among them)."""
    wanted = needles() if wanted is None else wanted
    scan = Scan([])
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            scan_data(path.relative_to(folder).as_posix(), path.read_bytes(), wanted, scan)
    return scan


def problems(scan: Scan, limit: int = 20) -> list[str]:
    """Lines for a report: each finding (up to ``limit``) and each archive that could not be read."""
    lines = [finding.line() for finding in scan.findings[:limit]]
    if len(scan.findings) > limit:
        lines.append(f"... and {len(scan.findings) - limit} more")
    return lines + scan.errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.buildpaths", description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="release files or folders to scan")
    parser.add_argument("--all", action="store_true", help="list every finding, not the first 20")
    args = parser.parse_args(argv)
    wanted = needles()
    failed = False
    for path in args.files:
        scan = scan_folder(path, wanted) if path.is_dir() else scan_file(path, wanted)
        lines = problems(scan, limit=len(scan.findings) if args.all else 20)
        print(f"{path}: {scan.members} files scanned, {len(scan.findings)} with build paths"
              + (f", {len(scan.errors)} not readable" if scan.errors else ""))
        for line in lines:
            print("  " + line)
        failed = failed or bool(scan.findings or scan.errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
