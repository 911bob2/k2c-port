# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repository hygiene guard.

The repository must contain only original code. This module rejects files that look like
game binaries, extracted assets, built packages, signing keys or decompiled game source.

Checks, in order:
  1. path      - nothing from the local-only work folders
  2. extension - binary, media, package and key formats
  3. size      - nothing larger than MAX_BYTES
  4. signature - known binary file signatures, whatever the extension says
  5. secret    - webhook addresses, private keys, access tokens
  6. derived   - text formats that only come out of the game (IL2CPP output, Unity assets as
                 text, decompiler output)
  7. similarity - text files of any kind that mostly consist of lines taken from the game:
                 the local decompiled source and other dumps, the shader text extracted from
                 the game, and the plain text inside the game's own data files

Exceptions go in `.k2c-guard-allow`, one `sha256  path` per line (the hash of the file with
Unix line ends), so every exception is an explicit, reviewable change.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import mmap
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 512 * 1024

BLOCKED_DIRS = ("game/", "analysis/", "tools/", "work/", "dist/", "out/")

BLOCKED_EXTENSIONS = {
    # executables and libraries
    ".dll", ".exe", ".so", ".dylib", ".pdb", ".a", ".lib", ".o", ".obj", ".bundle",
    # packages
    ".apk", ".apks", ".aab", ".xapk", ".obb", ".dex", ".jar", ".aar", ".zip", ".7z", ".rar",
    # Unity player data
    ".assets", ".ress", ".resource", ".unity3d", ".dat", ".bank", ".fsb",
    # web player builds: code, Unity's data container, the port's data pack parts
    ".wasm", ".unityweb", ".data", ".bin",
    # the browser file (k2c/webbundle.py): a whole browser build in one zip, game data included
    ".k2cweb",
    # media
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tga", ".psd", ".icns", ".ico", ".webp",
    ".ogg", ".wav", ".mp3", ".m4a", ".flac", ".at9", ".mp4", ".webm", ".mov", ".opus", ".aac",
    ".ttf", ".otf",
    # keys and stores
    ".keystore", ".jks", ".p12", ".pfx", ".pem", ".key",
}

SIGNATURES = (
    (b"MZ", "Windows executable"),
    (b"\x7fELF", "ELF binary"),
    (b"PK\x03\x04", "zip container (APK, JAR, ...)"),
    (b"\xca\xfe\xba\xbe", "Mach-O universal binary or Java class"),
    (b"\xcf\xfa\xed\xfe", "Mach-O binary"),
    (b"dex\n", "Android DEX"),
    (b"UnityFS", "Unity asset bundle"),
    (b"UnityWeb", "Unity asset bundle"),
    (b"\x00asm", "WebAssembly module"),
    (b"\x89PNG", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"OggS", "Ogg audio"),
    (b"RIFF", "RIFF media"),
    (b"FSB5", "FMOD sound bank"),
    (b"ID3", "MP3 audio"),
    (b"\xaf\x1b\xb1\xfa", "IL2CPP metadata"),
    (b"\xfe\xed\xfe\xed", "Java keystore"),
)

SECRET_PATTERNS = (
    (re.compile(rb"discord(?:app)?\.com/api/webhooks/\d+/[\w-]{20,}"), "Discord webhook URL"),
    (re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "private key"),
    (re.compile(rb"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{30,}"), "GitHub token"),
)

# Text formats that exist only as output of tools run on the game.
DERIVED_MARKERS = (
    (re.compile(rb'^[ \t]*#include [<"]codegen/il2cpp-codegen', re.MULTILINE), "C++ that IL2CPP generated from the game's code"),
    (re.compile(rb"\A%YAML[^\n]*\r?\n%TAG !u! tag:unity3d\.com"), "a Unity asset in text form"),
    (re.compile(rb"^// Decompiled with ", re.MULTILINE), "decompiler output"),
    (re.compile(rb"^[ \t]*(?:var wasmImports[ \t]*=|function createWasm\(\)|function createUnityInstance\()", re.MULTILINE),
     "a web player's script (the linker's JavaScript output or Unity's loader)"),
)

# Lines this short carry no signal (braces, returns, simple declarations).
MIN_LINE_CHARS = 28
MIN_SIGNIFICANT_LINES = 15
SIMILARITY_LIMIT = 0.5
COMMENT_PREFIXES = ("//", "using ", "#", "*", "/*")

# Where text taken from the game lies on a contributor's machine (all of it outside the
# repository's tracked files): dumps and decompiled source, and the shader text extracted and
# translated from the game's shader data. Files written by hand there (notes, scripts) are not
# of these kinds.
DERIVED_TEXT_ROOTS = ("analysis", "game", "work/shaders")
DERIVED_TEXT_EXTENSIONS = {
    ".cs", ".il", ".h", ".hpp", ".c", ".cpp", ".mm", ".metal", ".vert", ".frag", ".gles", ".glsl", ".hlsl",
    ".shader", ".cginc", ".compute", ".json", ".tsv", ".csv", ".xml", ".yaml", ".yml", ".asset", ".prefab", ".unity",
}
# The official Android package is a benchmark baseline that this project never looks into;
# the guard does not read what lies in these folders either.
NEVER_READ = ("analysis/android", "game/android")
# The game's own data files that can hold plain text (text assets, configuration). The bulk
# data next to them (textures, audio) is left out.
GAME_DATA_PATTERNS = ("*.assets", "level*", "globalgamemanagers*", "*.json", "*.config", "*.info")
MAX_INDEXED_BYTES = 512 * 1024 * 1024
INDEX_VERSION = 2
INDEX_CACHE = "work/guard-index.bin"

ALLOW_FILE = ".k2c-guard-allow"


@dataclass(frozen=True)
class Finding:
    path: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}: [{self.rule}] {self.detail}"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _normalise(line: str) -> str:
    return re.sub(r"\s+", " ", line.strip())


def _line_hash(line: str) -> int:
    return int.from_bytes(hashlib.blake2b(line.encode("utf-8", "replace"), digest_size=8).digest(), "little")


_TEXT_RUN = re.compile(rb"[\t\x20-\x7e]{%d,}" % MIN_LINE_CHARS)


def significant_lines(text) -> list[str]:
    """The lines of a text (str, bytes or a memory map) that say something.

    A "line" is a run of printable ASCII: for source code that is the line itself, in a line
    with other characters it is each ASCII stretch, and in a binary file it is whatever text
    lies between the binary data. Texts and the game's data files are cut up the same way, so
    a copy matches wherever it was taken from.
    """
    data = text.encode("utf-8", "replace") if isinstance(text, str) else text
    lines = []
    for match in _TEXT_RUN.finditer(data):
        line = _normalise(match.group().decode("ascii"))
        if len(line) >= MIN_LINE_CHARS and not line.startswith(COMMENT_PREFIXES):
            lines.append(line)
    return lines


def _never_read(rel: str) -> bool:
    rel = rel.replace("\\", "/").lower().strip("/") + "/"
    return any(rel.startswith(folder + "/") for folder in NEVER_READ)


def derived_text_files(root: Path) -> list[Path]:
    """The local files that hold text taken from the game (see DERIVED_TEXT_ROOTS)."""
    found: list[Path] = []
    for folder in DERIVED_TEXT_ROOTS:
        top = root / folder
        if not top.is_dir():
            continue
        for directory, names, files in os.walk(top):
            rel = Path(directory).relative_to(root).as_posix()
            # Folders that are not read are not entered either.
            names[:] = [name for name in names if not _never_read(f"{rel}/{name}")]
            if _never_read(rel):
                continue
            for name in files:
                if os.path.splitext(name)[1].lower() in DERIVED_TEXT_EXTENSIONS:
                    found.append(Path(directory) / name)
    return sorted(found)


def game_data_dirs() -> list[Path]:
    """The data folders of the user's own game copy, if one is on this machine."""
    try:
        from .steam import find_copy
        copy = find_copy()
    except Exception:
        return []
    if copy is None:
        return []
    return [path for path in (copy.macos_data, copy.windows_data) if path is not None]


def game_data_files(data_dirs: list[Path]) -> list[Path]:
    found: set[Path] = set()
    for folder in data_dirs:
        for pattern in GAME_DATA_PATTERNS:
            found.update(path for path in folder.glob(pattern) if path.is_file())
        streaming = folder / "StreamingAssets"
        if streaming.is_dir():
            found.update(path for path in streaming.rglob("*") if path.is_file())
    return sorted(found)


def _lines_of_file(path: Path) -> list[str]:
    try:
        size = path.stat().st_size
        if size == 0 or size > MAX_INDEXED_BYTES:
            return []
        with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
            return significant_lines(view)
    except (OSError, ValueError):
        return []


def build_index(root: Path, data_dirs: list[Path] | None = None, cache: Path | None = None) -> set[int]:
    """Hash every significant line of the text taken from the game that is on this machine.

    Empty when there is none (a fresh clone without a game copy): the similarity check then has
    nothing to compare with. The result is kept in ``cache`` and reused while no source file
    changed (name, size, time of last change).
    """
    sources = derived_text_files(root) + game_data_files(game_data_dirs() if data_dirs is None else data_dirs)
    listing = hashlib.sha256(f"v{INDEX_VERSION}\n".encode())
    for path in sources:
        try:
            stat = path.stat()
        except OSError:
            continue
        listing.update(f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8", "replace"))
    digest = listing.digest()

    if cache is not None and cache.is_file():
        try:
            stored = cache.read_bytes()
            if stored[:32] == digest and (len(stored) - 32) % 8 == 0:
                hashes = array.array("Q")
                hashes.frombytes(stored[32:])
                return set(hashes)
        except OSError:
            pass

    index: set[int] = set()
    for path in sources:
        index.update(_line_hash(line) for line in _lines_of_file(path))
    if cache is not None and sources:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache.with_name(cache.name + f".{os.getpid()}.tmp")
            temporary.write_bytes(digest + array.array("Q", sorted(index)).tobytes())
            os.replace(temporary, cache)
        except OSError:
            pass  # the cache only saves time
    return index


def load_allowlist(root: Path) -> dict[str, str]:
    allowed: dict[str, str] = {}
    allow_path = root / ALLOW_FILE
    if allow_path.is_file():
        for raw in allow_path.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if line:
                digest, _, rel = line.partition("  ")
                allowed[rel.strip().replace("\\", "/")] = digest.strip().lower()
    return allowed


def _digests(data: bytes) -> set[str]:
    """SHA-256 of a file as it is and with Unix line ends, so that an exception holds for a
    checkout with either kind."""
    return {hashlib.sha256(data).hexdigest(), hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()}


def check_file(rel: str, data: bytes, decompiled_index: set[int] | None = None,
               allowlist: dict[str, str] | None = None) -> list[Finding]:
    """Return the findings for one file given as a repo-relative path and its content."""
    rel = rel.replace("\\", "/")
    if allowlist and allowlist.get(rel) in _digests(data):
        return []
    findings: list[Finding] = []

    lowered = rel.lower()
    for blocked in BLOCKED_DIRS:
        if lowered.startswith(blocked):
            findings.append(Finding(rel, "path", f"'{blocked}' is a local-only work folder"))
            break

    extension = os.path.splitext(lowered)[1]
    if extension in BLOCKED_EXTENSIONS:
        findings.append(Finding(rel, "extension", f"'{extension}' files are never committed"))

    if len(data) > MAX_BYTES:
        findings.append(Finding(rel, "size", f"{len(data):,} bytes exceeds the {MAX_BYTES:,} byte limit"))

    for magic, label in SIGNATURES:
        if data.startswith(magic):
            findings.append(Finding(rel, "signature", f"content is a {label}"))
            break
    else:
        if b"\x00" in data[:8192]:
            findings.append(Finding(rel, "signature", "content is binary"))

    for pattern, label in SECRET_PATTERNS:
        if pattern.search(data):
            findings.append(Finding(rel, "secret", f"content contains a {label}"))

    for pattern, label in DERIVED_MARKERS:
        if pattern.search(data):
            findings.append(Finding(rel, "derived", f"content is {label}"))

    if decompiled_index:
        lines = significant_lines(data)
        if len(lines) >= MIN_SIGNIFICANT_LINES:
            matched = sum(1 for line in lines if _line_hash(line) in decompiled_index)
            ratio = matched / len(lines)
            if ratio > SIMILARITY_LIMIT:
                findings.append(Finding(
                    rel, "similarity",
                    f"{matched} of {len(lines)} significant lines ({ratio:.0%}) are text taken from the game "
                    f"(decompiled source, extracted shaders or the game's data files)"))
    return findings


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True).stdout


def staged_files(root: Path) -> list[tuple[str, bytes]]:
    names = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split(b"\x00")
    files = []
    for raw in names:
        if raw:
            rel = raw.decode("utf-8", "replace")
            files.append((rel, _git(root, "show", f":{rel}")))
    return files


def tracked_files(root: Path) -> list[tuple[str, bytes]]:
    names = _git(root, "ls-files", "-z").split(b"\x00")
    files = []
    for raw in names:
        if raw:
            rel = raw.decode("utf-8", "replace")
            path = root / rel
            if path.is_file():
                files.append((rel, path.read_bytes()))
    return files


def run(mode: str, root: Path | None = None) -> list[Finding]:
    root = root or repo_root()
    files = staged_files(root) if mode == "staged" else tracked_files(root)
    index = build_index(root, cache=root / INDEX_CACHE)
    allowlist = load_allowlist(root)
    findings: list[Finding] = []
    for rel, data in files:
        findings.extend(check_file(rel, data, index, allowlist))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c guard", description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="check files staged for commit (default)")
    group.add_argument("--tracked", action="store_true", help="check every tracked file")
    args = parser.parse_args(argv)
    mode = "tracked" if args.tracked else "staged"
    findings = run(mode)
    if findings:
        print(f"k2c guard: {len(findings)} problem(s) in {mode} files", file=sys.stderr)
        for finding in findings:
            print(f"  {finding}", file=sys.stderr)
        print("The repository holds only original code. Remove these files from the commit.", file=sys.stderr)
        return 1
    print(f"k2c guard: {mode} files are clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
