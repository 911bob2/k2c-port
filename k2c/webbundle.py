# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser file: one ``.k2cweb`` file that holds a browser build, for the site's play page.

Format in ``docs/port/browser-bundle.md``. In short: a zip whose entries are all stored
(method 0, no data descriptors), so the page reads any entry with ``File.slice`` at an offset
without unpacking anything; the first entry, at offset 0, is ``k2c-bundle.json`` (versions,
server, the size of the whole file and every entry's size and SHA-256), so a page can say what a
file is from its first bytes and tell a truncated copy from a file that is not a bundle at all.
Zip64 records are written where an offset or size needs them.

    python -m k2c.webbundle make dist/web out/kingdom.k2cweb      # [--plain]
    python -m k2c.webbundle verify out/kingdom.k2cweb
    python -m k2c.webbundle info out/kingdom.k2cweb

Standard library only (the phone patcher runs it under CPython 3.14), streaming in 1 MiB pieces
(memory stays small whatever the build's size), and ``@progress <done> <total> <text>`` lines on
standard output for the patchers. The output is written to ``<out>.part`` and renamed when it is
complete, so a half-written file never carries the final name. The same build gives the same
bytes (entries sorted, fixed time stamps).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable

#: The page contract version (``bundle`` in the manifest). The page refuses a higher one.
FORMAT = 1
MAGIC = "k2c-browser-bundle"
MANIFEST = "k2c-bundle.json"
EXTENSION = ".k2cweb"
#: What of a build folder goes into the bundle; everything else (the page files) is the site's.
GAME_FILES = ("k2c-build.json",)
GAME_FOLDERS = ("code", "data", "audio", "StreamingAssets")
#: A file the build also has as ``.gz`` is stored compressed when it is at least this large.
GZ_MIN = 1 << 20
CHUNK = 1 << 20
FAT32_LIMIT = (1 << 32) - 1
ZIP32_LIMIT = 0xFFFFFFFF
DOS_TIME, DOS_DATE = 0, (1 << 5) | 1          # 1980-01-01 00:00
UTF8_FLAG = 0x0800

LOCAL = struct.Struct("<4sHHHHHIIIHH")          # 30 bytes
CENTRAL = struct.Struct("<4sHHHHHHIIIHHHHHII")  # 46 bytes
END = struct.Struct("<4sHHHHIIH")               # 22 bytes
END64 = struct.Struct("<4sQHHIIQQQQ")           # 56 bytes
LOCATOR64 = struct.Struct("<4sIQI")             # 20 bytes
SIG_LOCAL, SIG_CENTRAL, SIG_END = b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06"
SIG_END64, SIG_LOCATOR64 = b"PK\x06\x06", b"PK\x06\x07"
MAX_DIRECTORY = 64 << 20                        # a central directory larger than this is refused


class BundleError(RuntimeError):
    pass


Progress = Callable[[int, int, str], None]


def print_progress(done: int, total: int, text: str) -> None:
    print(f"@progress {int(done)} {int(total)} {text}".rstrip(), flush=True)


# -- what goes in --------------------------------------------------------------------------------

@dataclass
class Source:
    """One entry to write: ``name`` in the bundle, read from ``path`` (gunzipped when ``gunzip``)."""
    name: str
    path: Path
    gunzip: bool = False
    size: int = 0               # bytes as stored
    crc: int = 0
    sha256: str = ""
    decoded: int | None = None  # for a stored .gz: the size after decompression

    def manifest_entry(self) -> dict:
        entry = {"path": self.name, "bytes": self.size, "sha256": self.sha256}
        if self.decoded is not None:
            entry["decoded"] = self.decoded
        return entry


def _order(name: str) -> tuple:
    """Entries in the order the page needs them: the build manifest, code, data, the small
    StreamingAssets, then the audio clips."""
    top = name.split("/", 1)[0]
    rank = {"k2c-build.json": 0, "code": 1, "data": 2, "StreamingAssets": 3, "audio": 4}.get(top, 5)
    return rank, name


def collect(folder: Path, plain: bool = False) -> list[Source]:
    """The entries for the build in ``folder``. Each file is taken once: a ``.gz`` beside a file of
    at least ``GZ_MIN`` bytes (or with no plain file at all) is stored instead of it, unless
    ``plain``, which stores every file decompressed. ``.br`` files are never taken."""
    folder = Path(folder)
    build_path = folder / "k2c-build.json"
    if not build_path.is_file():
        raise BundleError(f"{folder} is not a browser build: k2c-build.json is missing")
    found: dict[str, Path] = {}
    for name in GAME_FILES:
        if (folder / name).is_file():
            found[name] = folder / name
    for top in GAME_FOLDERS:
        root = folder / top
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                found[path.relative_to(folder).as_posix()] = path
    sources: list[Source] = []
    for name in sorted(found):
        if name.endswith(".br"):
            continue
        if name.endswith(".gz"):
            plain_name = name[:-3]
            if plain_name in found:
                if plain or found[plain_name].stat().st_size < GZ_MIN:
                    continue                      # the plain file is taken
            if plain:
                sources.append(Source(plain_name, found[name], gunzip=True))
            else:
                sources.append(Source(name, found[name]))
            continue
        gz = found.get(name + ".gz")
        if gz is not None and not plain and found[name].stat().st_size >= GZ_MIN:
            continue                              # the .gz is taken
        sources.append(Source(name, found[name]))
    _check_complete(folder, build_path, {s.name for s in sources})
    sources.sort(key=lambda s: _order(s.name))
    for source in sources:
        _check_name(source.name)
    return sources


def _check_complete(folder: Path, build_path: Path, names: set[str]) -> None:
    """Every file k2c-build.json and the pack indexes name is there (as itself or as .gz)."""
    try:
        build = json.loads(build_path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise BundleError(f"{build_path}: not JSON: {error}") from error
    if build.get("format") != 1:
        raise BundleError(f"{build_path}: unknown build format {build.get('format')!r}")
    wanted = [build.get(key) for key in ("framework", "wasm", "pack", "audio") if build.get(key)]
    wanted += [path for path in (build.get("packs") or {}).values() if path]
    for pack in [build.get("pack"), *(build.get("packs") or {}).values()]:
        if not pack:
            continue
        index_path = folder / pack
        if index_path.is_file():
            index = json.loads(index_path.read_text(encoding="utf-8"))
            base = pack.rsplit("/", 1)[0] + "/" if "/" in pack else ""
            wanted += [base + part["name"] for part in index.get("parts", [])]
    missing = [name for name in wanted if name not in names and name + ".gz" not in names]
    if missing:
        raise BundleError(f"{folder} is not a complete browser build; missing: {', '.join(missing[:5])}"
                          + (f" and {len(missing) - 5} more" if len(missing) > 5 else ""))


def _check_name(name: str) -> None:
    parts = name.split("/")
    if (not name or name.startswith("/") or "\\" in name or ":" in name or any(p in ("", ".", "..") for p in parts)
            or len(name.encode("utf-8")) > 0xFFFF):
        raise BundleError(f"a name the bundle cannot hold: {name!r}")


# -- reading the sources ---------------------------------------------------------------------------

def _chunks(source: Source, counted: Callable[[int], None]):
    """The bytes of a source as stored, in pieces; ``counted`` gets the bytes read from disk."""
    with open(source.path, "rb") as handle:
        if not source.gunzip:
            while chunk := handle.read(CHUNK):
                counted(len(chunk))
                yield chunk
            return
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        while chunk := handle.read(CHUNK):
            counted(len(chunk))
            data = inflater.decompress(chunk, CHUNK)
            while data:
                yield data
                data = inflater.decompress(inflater.unconsumed_tail, CHUNK) if inflater.unconsumed_tail else b""
            if inflater.eof and inflater.unused_data.strip(b"\0"):
                raise BundleError(f"{source.path}: data after the end of the gzip stream")
        tail = inflater.flush()
        if tail:
            yield tail
        if not inflater.eof:
            raise BundleError(f"{source.path}: the gzip stream ends early")


def _gzip_size(path: Path) -> int:
    """The decompressed size of a gzip file, by decompressing it (which also checks its CRC)."""
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    size = 0
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            size += len(inflater.decompress(chunk))
            while inflater.unconsumed_tail:
                size += len(inflater.decompress(inflater.unconsumed_tail))
    size += len(inflater.flush())
    if not inflater.eof:
        raise BundleError(f"{path}: the gzip stream ends early")
    return size


def _measure(sources: list[Source], tick: Callable[[int, str], None]) -> None:
    for source in sources:
        crc, digest, size = 0, hashlib.sha256(), 0
        for chunk in _chunks(source, lambda n: tick(n, "Reading the build")):
            crc = zlib.crc32(chunk, crc)
            digest.update(chunk)
            size += len(chunk)
        source.size, source.crc, source.sha256 = size, crc, digest.hexdigest()
        if source.name.endswith(".gz") and not source.gunzip:
            source.decoded = _gzip_size(source.path)


# -- layout ---------------------------------------------------------------------------------------

@dataclass
class _Placed:
    name: bytes
    size: int
    crc: int
    offset: int = 0
    local_extra: bytes = b""
    central_extra: bytes = b""
    zip64: bool = False


@dataclass
class Layout:
    entries: list[_Placed] = field(default_factory=list)
    directory_at: int = 0
    directory_size: int = 0
    end64: bool = False
    total: int = 0


def _lay_out(names_sizes: list[tuple[bytes, int, int]], limit: int) -> Layout:
    """Offsets of every entry, the central directory and the end records. ``limit`` is the
    largest value a 32-bit field may hold before Zip64 is used (lower in the tests)."""
    layout = Layout()
    at = 0
    for name, size, crc in names_sizes:
        placed = _Placed(name, size, crc, offset=at)
        big_size = size >= limit
        big_offset = at >= limit
        if big_size:
            placed.local_extra = struct.pack("<HHQQ", 1, 16, size, size)
        central = b""
        if big_size:
            central += struct.pack("<QQ", size, size)
        if big_offset:
            central += struct.pack("<Q", at)
        if central:
            placed.central_extra = struct.pack("<HH", 1, len(central)) + central
        placed.zip64 = bool(central)
        layout.entries.append(placed)
        at += LOCAL.size + len(name) + len(placed.local_extra) + size
    layout.directory_at = at
    layout.directory_size = sum(CENTRAL.size + len(p.name) + len(p.central_extra) for p in layout.entries)
    end_at = layout.directory_at + layout.directory_size
    layout.end64 = (len(layout.entries) >= 0xFFFF or layout.directory_at >= limit
                    or layout.directory_size >= limit or limit < ZIP32_LIMIT)
    layout.total = end_at + (END64.size + LOCATOR64.size if layout.end64 else 0) + END.size
    return layout


def _local_header(p: _Placed) -> bytes:
    big = bool(p.local_extra)
    size = 0xFFFFFFFF if big else p.size
    return LOCAL.pack(SIG_LOCAL, 45 if big else 20, UTF8_FLAG, 0, DOS_TIME, DOS_DATE, p.crc, size, size,
                      len(p.name), len(p.local_extra)) + p.name + p.local_extra


def _central_header(p: _Placed, limit: int) -> bytes:
    size = 0xFFFFFFFF if p.size >= limit else p.size
    offset = 0xFFFFFFFF if p.offset >= limit else p.offset
    version = 45 if p.zip64 else 20
    return CENTRAL.pack(SIG_CENTRAL, version, version, UTF8_FLAG, 0, DOS_TIME, DOS_DATE, p.crc, size, size,
                        len(p.name), len(p.central_extra), 0, 0, 0, 0, offset) + p.name + p.central_extra


def _end_records(layout: Layout, limit: int) -> bytes:
    count = len(layout.entries)
    out = b""
    if layout.end64:
        end64_at = layout.directory_at + layout.directory_size
        out += END64.pack(SIG_END64, END64.size - 12, 45, 45, 0, 0, count, count,
                          layout.directory_size, layout.directory_at)
        out += LOCATOR64.pack(SIG_LOCATOR64, 0, end64_at, 1)
    small_count = 0xFFFF if layout.end64 else count
    out += END.pack(SIG_END, 0, 0, small_count, small_count,
                    0xFFFFFFFF if layout.end64 else layout.directory_size,
                    0xFFFFFFFF if layout.end64 else layout.directory_at, 0)
    return out


# -- the manifest -----------------------------------------------------------------------------------

def _protocol(build: dict):
    if "protocol" in build:
        return build["protocol"]
    try:
        from k2c.version import PROTOCOL_VERSION
        return PROTOCOL_VERSION
    except ImportError:
        return None


def manifest_for(build: dict, sources: list[Source], plain: bool) -> dict:
    config = build.get("config") or {}
    textures = ["plain"] + sorted((build.get("packs") or {}).keys())
    return {
        "format": MAGIC,
        "bundle": FORMAT,
        "build_format": build.get("format"),
        "game_version": build.get("game_version"),
        "patch_version": build.get("patch_version") or build.get("port_version"),
        "protocol": _protocol(build),
        "server": config.get("K2C_RELAY_DEFAULT") or None,
        "unity": build.get("unity"),
        "textures": textures,
        "compressed": "none" if plain else "gzip",
        "file_bytes": 0,
        "entries": [s.manifest_entry() for s in sources],
    }


def _manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def _settle(manifest: dict, sources: list[Source], limit: int) -> tuple[bytes, Layout]:
    """The manifest names the size of the whole file, which depends on the manifest's own length:
    lay out, write the size in, again until it stays (two rounds; three when a digit is added)."""
    for _ in range(8):
        data = _manifest_bytes(manifest)
        rows = [(MANIFEST.encode(), len(data), zlib.crc32(data))]
        rows += [(s.name.encode("utf-8"), s.size, s.crc) for s in sources]
        layout = _lay_out(rows, limit)
        if manifest["file_bytes"] == layout.total:
            return data, layout
        manifest["file_bytes"] = layout.total
    raise BundleError("the manifest's size did not settle")


# -- making -------------------------------------------------------------------------------------------

def make(folder: Path, out: Path, *, plain: bool = False, progress: Progress | None = print_progress,
         zip64_limit: int = ZIP32_LIMIT) -> dict:
    """Writes the bundle of the build in ``folder`` to ``out``. Returns the manifest."""
    folder, out = Path(folder).resolve(), Path(out).resolve()
    if out.suffix != EXTENSION:
        raise BundleError(f"the browser file's name must end in {EXTENSION}: {out.name}")
    if folder in out.parents:
        raise BundleError("the browser file cannot be written inside the build folder it is made from")
    sources = collect(folder, plain=plain)
    build = json.loads((folder / "k2c-build.json").read_text(encoding="utf-8"))
    read_total = sum(s.path.stat().st_size for s in sources)
    state = {"done": 0, "said": 0.0, "total": read_total * 2}

    def tick(count: int, text: str) -> None:
        state["done"] += count
        now = time.monotonic()
        if progress and now - state["said"] >= 0.5:
            state["said"] = now
            progress(min(state["done"], state["total"]), state["total"], text)

    if progress:
        progress(0, state["total"], "Reading the build")
    _measure(sources, tick)
    manifest = manifest_for(build, sources, plain)
    data, layout = _settle(manifest, sources, zip64_limit)
    # From here the count is the bytes written; the total is what was read plus the file's size.
    state["done"], state["total"] = read_total, read_total + layout.total
    if layout.total > FAT32_LIMIT:
        print(f"warning: the browser file is {layout.total:,} bytes, larger than 4 GiB: it does not fit "
              "on a USB stick formatted FAT32", file=sys.stderr, flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    try:
        with open(part, "wb") as handle:
            _write(handle, layout, data, sources, zip64_limit, lambda n: tick(n, "Writing the browser file"))
            handle.flush()
            os.fsync(handle.fileno())
        if part.stat().st_size != layout.total:
            raise BundleError(f"wrote {part.stat().st_size:,} bytes, expected {layout.total:,}")
        os.replace(part, out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    if progress:
        progress(state["total"], state["total"], "Done")
    return manifest


def _write(handle: BinaryIO, layout: Layout, manifest: bytes, sources: list[Source], limit: int,
           counted: Callable[[int], None]) -> None:
    first, *rest = layout.entries
    handle.write(_local_header(first))
    handle.write(manifest)
    counted(len(manifest) + LOCAL.size + len(first.name))
    for placed, source in zip(rest, sources):
        if handle.tell() != placed.offset:
            raise BundleError(f"{source.name}: at {handle.tell()}, planned at {placed.offset}")
        header = _local_header(placed)
        handle.write(header)
        counted(len(header))
        crc, size = 0, 0
        for chunk in _chunks(source, lambda n: None):
            crc = zlib.crc32(chunk, crc)
            size += len(chunk)
            handle.write(chunk)
            counted(len(chunk))
        if (crc, size) != (source.crc, source.size):
            raise BundleError(f"{source.path} changed while the browser file was written")
    directory = b"".join(_central_header(p, limit) for p in layout.entries)
    handle.write(directory)
    handle.write(_end_records(layout, limit))
    counted(len(directory))


# -- reading ------------------------------------------------------------------------------------------

@dataclass
class Entry:
    name: str
    size: int
    crc: int
    offset: int          # of the local header
    method: int = 0
    flags: int = 0


def _zip64_values(extra: bytes, wanted: list[str], values: dict) -> None:
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, at)
        body = extra[at + 4:at + 4 + length]
        if kind == 1:
            pos = 0
            for name in wanted:
                if pos + 8 > len(body):
                    raise BundleError("a Zip64 field is too short")
                values[name] = struct.unpack_from("<Q", body, pos)[0]
                pos += 8
            return
        at += 4 + length
    if wanted:
        raise BundleError("a Zip64 field is missing")


def read_directory(handle: BinaryIO, size: int) -> list[Entry]:
    """The entries of the central directory, in order. Raises BundleError for anything a bundle
    may not be (not a zip, compressed or encrypted entries, a directory that runs past the end)."""
    tail_size = min(size, END.size + 0xFFFF)
    handle.seek(size - tail_size)
    tail = handle.read(tail_size)
    at = tail.rfind(SIG_END)
    while at >= 0 and at + END.size + struct.unpack_from("<H", tail, at + 20)[0] != len(tail):
        at = tail.rfind(SIG_END, 0, at)
    if at < 0:
        raise BundleError("no end of central directory: not a zip, or the file is cut short")
    _, disk, _, _, count, dir_size, dir_at, _ = END.unpack_from(tail, at)
    end_at = size - tail_size + at
    if disk != 0:
        raise BundleError("a zip split over several files")
    if count == 0xFFFF or dir_size == 0xFFFFFFFF or dir_at == 0xFFFFFFFF:
        if end_at < LOCATOR64.size:
            raise BundleError("the Zip64 locator is missing")
        handle.seek(end_at - LOCATOR64.size)
        signature, _, end64_at, _ = LOCATOR64.unpack(handle.read(LOCATOR64.size))
        if signature != SIG_LOCATOR64:
            raise BundleError("the Zip64 locator is missing")
        handle.seek(end64_at)
        record = handle.read(END64.size)
        if len(record) != END64.size or record[:4] != SIG_END64:
            raise BundleError("the Zip64 end record is damaged")
        _, _, _, _, _, _, _, count, dir_size, dir_at = END64.unpack(record)
    if dir_size > MAX_DIRECTORY or dir_at + dir_size > size:
        raise BundleError("the central directory runs past the end of the file")
    handle.seek(dir_at)
    directory = handle.read(dir_size)
    entries: list[Entry] = []
    pos = 0
    for _ in range(count):
        if pos + CENTRAL.size > len(directory) or directory[pos:pos + 4] != SIG_CENTRAL:
            raise BundleError("the central directory is damaged")
        row = CENTRAL.unpack_from(directory, pos)
        flags, method, crc, csize, usize = row[3], row[4], row[7], row[8], row[9]
        name_len, extra_len, comment_len, offset = row[10], row[11], row[12], row[16]
        name_at = pos + CENTRAL.size
        name = directory[name_at:name_at + name_len].decode("utf-8", "replace")
        extra = directory[name_at + name_len:name_at + name_len + extra_len]
        wanted = [k for k, v in (("usize", usize), ("csize", csize), ("offset", offset)) if v == 0xFFFFFFFF]
        values = {"usize": usize, "csize": csize, "offset": offset}
        _zip64_values(extra, wanted, values)
        if values["usize"] != values["csize"]:
            raise BundleError(f"{name}: compressed; a browser file holds stored entries only")
        entries.append(Entry(name, values["usize"], crc, values["offset"], method, flags))
        pos = name_at + name_len + extra_len + comment_len
    return entries


def data_offset(handle: BinaryIO, entry: Entry) -> int:
    """Where the entry's bytes start, from its local header (whose extra field may differ from the
    central directory's)."""
    handle.seek(entry.offset)
    header = handle.read(LOCAL.size)
    if len(header) != LOCAL.size or header[:4] != SIG_LOCAL:
        raise BundleError(f"{entry.name}: the local header is damaged")
    row = LOCAL.unpack(header)
    name = handle.read(row[9])
    if name.decode("utf-8", "replace") != entry.name:
        raise BundleError(f"{entry.name}: the local header names {name!r}")
    return entry.offset + LOCAL.size + row[9] + row[10]


def read_manifest(handle: BinaryIO, size: int) -> dict:
    """The manifest from the start of the file (without the central directory)."""
    handle.seek(0)
    header = handle.read(LOCAL.size)
    if len(header) < LOCAL.size or header[:4] != SIG_LOCAL:
        raise BundleError("not a K2C Port browser file (it does not start as a zip)")
    row = LOCAL.unpack(header)
    name = handle.read(row[9])
    if name != MANIFEST.encode():
        raise BundleError("not a K2C Port browser file (its first entry is not k2c-bundle.json)")
    extra = handle.read(row[10])
    length = row[7]
    if length == 0xFFFFFFFF:
        values = {"usize": 0}
        _zip64_values(extra, ["usize"], values)
        length = values["usize"]
    if length > MAX_DIRECTORY:
        raise BundleError("the manifest is too large")
    data = handle.read(length)
    if len(data) != length or zlib.crc32(data) != row[6]:
        raise BundleError("the manifest is damaged")
    try:
        manifest = json.loads(data)
    except ValueError as error:
        raise BundleError(f"the manifest is not JSON: {error}") from error
    if not isinstance(manifest, dict) or manifest.get("format") != MAGIC:
        raise BundleError("not a K2C Port browser file (the manifest is not one)")
    return manifest


def verify(path: Path, progress: Progress | None = print_progress) -> dict:
    """Checks a bundle completely: structure, manifest, every entry's CRC-32 and SHA-256. Returns
    the manifest; raises BundleError with every problem found."""
    path = Path(path)
    size = path.stat().st_size
    problems: list[str] = []
    with open(path, "rb") as handle:
        manifest = read_manifest(handle, size)
        if manifest.get("bundle") != FORMAT:
            raise BundleError(f"bundle format {manifest.get('bundle')!r}; this tool reads {FORMAT}")
        if manifest.get("file_bytes") != size:
            raise BundleError(f"the file has {size:,} bytes, the manifest says {manifest.get('file_bytes'):,}: "
                              "it was cut short or changed")
        entries = read_directory(handle, size)
        if not entries or entries[0].name != MANIFEST or entries[0].offset != 0:
            problems.append("the first entry is not the manifest at offset 0")
        listed = {e["path"]: e for e in manifest.get("entries", [])}
        seen: set[str] = set()
        for entry in entries:
            if entry.name in seen:
                problems.append(f"{entry.name}: twice in the directory")
            seen.add(entry.name)
            if entry.method != 0 or entry.flags & 0x9:
                problems.append(f"{entry.name}: compressed, encrypted or with a data descriptor")
            try:
                _check_name(entry.name)
            except BundleError as error:
                problems.append(str(error))
            if entry.name != MANIFEST:
                row = listed.get(entry.name)
                if row is None:
                    problems.append(f"{entry.name}: not in the manifest")
                elif row.get("bytes") != entry.size:
                    problems.append(f"{entry.name}: {entry.size} bytes, the manifest says {row.get('bytes')}")
        for name in listed:
            if name not in seen:
                problems.append(f"{name}: in the manifest, not in the file")
        if problems:
            raise BundleError("; ".join(problems[:10]) + (f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""))
        total, done, said = sum(e.size for e in entries), 0, 0.0
        if progress:
            progress(0, total, "Checking the browser file")
        end_of_last = 0
        for entry in sorted(entries, key=lambda e: e.offset):
            start = data_offset(handle, entry)
            if entry.offset < end_of_last:
                problems.append(f"{entry.name}: overlaps the entry before it")
            end_of_last = start + entry.size
            handle.seek(start)
            remaining, crc, digest = entry.size, 0, hashlib.sha256()
            while remaining:
                chunk = handle.read(min(CHUNK, remaining))
                if not chunk:
                    break
                crc = zlib.crc32(chunk, crc)
                digest.update(chunk)
                remaining -= len(chunk)
                done += len(chunk)
                now = time.monotonic()
                if progress and now - said >= 0.5:
                    said = now
                    progress(done, total, "Checking the browser file")
            if remaining:
                problems.append(f"{entry.name}: ends early")
            elif crc != entry.crc:
                problems.append(f"{entry.name}: CRC-32 does not match")
            elif entry.name != MANIFEST and digest.hexdigest() != listed[entry.name].get("sha256"):
                problems.append(f"{entry.name}: SHA-256 does not match the manifest")
        if problems:
            raise BundleError("; ".join(problems[:10]) + (f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""))
        if progress:
            progress(total, total, "Done")
    return manifest


def describe(manifest: dict, size: int | None = None) -> str:
    """One line on what a bundle is, as the page says it."""
    words = [f"Kingdom Two Crowns {manifest.get('game_version') or '?'}",
             f"patch {manifest.get('patch_version') or '?'}"]
    if manifest.get("protocol") is not None:
        words.append(f"protocol {manifest['protocol']}")
    server = manifest.get("server")
    if server:
        host = server.split("://", 1)[-1].split("/", 1)[0]
        words.append(f"server {host}")
    size = manifest.get("file_bytes") if size is None else size
    if size:
        words.append(f"{size / 1e9:.2f} GB")
    return ", ".join(words)


# -- command line -----------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.webbundle", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    making = commands.add_parser("make", help="write the browser file of a browser build folder")
    making.add_argument("folder", type=Path)
    making.add_argument("out", type=Path)
    making.add_argument("--plain", action="store_true", help="store every file decompressed (larger file)")
    checking = commands.add_parser("verify", help="check a browser file completely")
    checking.add_argument("file", type=Path)
    showing = commands.add_parser("info", help="say what a browser file is, from its manifest")
    showing.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "make":
            manifest = make(args.folder, args.out, plain=args.plain)
            print(f"wrote {args.out}: {describe(manifest)}, {len(manifest['entries']) + 1} entries")
        elif args.command == "verify":
            manifest = verify(args.file)
            print(f"ok: {describe(manifest)}, {len(manifest['entries']) + 1} entries")
        else:
            with open(args.file, "rb") as handle:
                manifest = read_manifest(handle, args.file.stat().st_size)
            print(describe(manifest))
    except (BundleError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
