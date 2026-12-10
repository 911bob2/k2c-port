# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write and read the data pack the browser build takes its game data from.

Unity's web loader downloads one data file and keeps all of it in memory for the session. This
game has 1.2 GiB of texture and object data, nearly all of it uncompressed pixel art, which a
phone's browser cannot hold. The pack keeps it compressed until the engine asks for it: every
file is cut into pieces of a fixed size, each piece is an LZ4 block (or the raw bytes where LZ4
does not help), and the pieces are stored back to back in part files of bounded size. The page
downloads the parts, keeps them as they are, and a file-system node in the page decodes the
pieces a read touches (``port/web-shell/lib/k2c_fs.jspre``).

LZ4 because the reads are synchronous on the browser's main thread: its decoder is a few lines
and runs at memory-copy speeds, where inflate in JavaScript is several times slower. What LZ4
leaves on the table is taken off the wire by the server's HTTP compression of the part files,
which the build prepares (:func:`precompress`).

The index (JSON)::

    {"format": 1, "piece": 262144,
     "parts": [{"name": "pack.<hash>.000.bin", "bytes": n}, ...],
     "files": [{"path": "level0", "size": n, "part": [...], "offset": [...], "stored": [...]}, ...]}

Piece ``i`` of a file is ``stored[i]`` bytes at ``offset[i]`` of part ``part[i]``. It decodes
to ``piece`` bytes, the last one to what is left of ``size``; when ``stored[i]`` equals that
length the bytes are stored raw. The hash in the names is over the part contents, so a pack
that changes gets new names and browsers may cache the old ones forever.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import ToolError

FORMAT = 1
PIECE = 256 * 1024
PART_LIMIT = 16 * 1024 * 1024
HASH_LENGTH = 16


def _lz4():
    try:
        import lz4.block
    except ImportError as error:  # pragma: no cover - environment problem
        raise ToolError("the lz4 package is required (pip install -r requirements.txt)") from error
    return lz4.block


def compress_piece(data: bytes) -> bytes:
    """The stored form of one piece: an LZ4 block, or the bytes themselves when that is not smaller."""
    packed = _lz4().compress(data, mode="high_compression", compression=9, store_size=False)
    return packed if len(packed) < len(data) else data


def expand_piece(stored: bytes, length: int) -> bytes:
    if len(stored) == length:
        return stored
    data = _lz4().decompress(stored, uncompressed_size=length)
    if len(data) != length:
        raise ToolError(f"a pack piece decoded to {len(data)} bytes, expected {length}")
    return data


@dataclass
class Pack:
    index: Path                              # the JSON index
    parts: list[Path]
    raw_bytes: int = 0                       # what the files add up to
    stored_bytes: int = 0                    # what the parts add up to
    files: int = 0
    notes: list[str] = field(default_factory=list)


def write_pack(files: list[tuple[str, Path]], out_dir: Path, piece: int = PIECE, part_limit: int = PART_LIMIT,
               jobs: int | None = None, name: str = "pack") -> Pack:
    """Write ``files`` (path inside the pack, file on disk) into ``out_dir``; returns what was written.

    The result depends only on the files' paths and contents, so an unchanged input gives the
    same names again. Pieces are compressed on several threads (the codec releases the lock).
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seen = set()
    for path, _ in files:
        if not path or path.startswith("/") or "\\" in path or ".." in path.split("/") or path in seen:
            raise ToolError(f"bad or repeated path in the pack: {path!r}")
        seen.add(path)
    digest = hashlib.sha256()
    entries, part_sizes = [], []
    temporary: list[Path] = []
    handle = None
    raw_total = 0

    def next_part():
        nonlocal handle
        if handle is not None:
            handle.close()
        path = out_dir / f"{name}.writing.{len(temporary):03d}.bin"
        temporary.append(path)
        part_sizes.append(0)
        handle = open(path, "wb")

    try:
        next_part()
        with ThreadPoolExecutor(max_workers=jobs or min(32, os.cpu_count() or 4)) as pool:
            for path, source in sorted(files):
                size = Path(source).stat().st_size
                raw_total += size
                entry = {"path": path, "size": size, "part": [], "offset": [], "stored": []}
                with open(source, "rb") as reader:
                    while True:                      # a window of pieces at a time bounds the memory in flight
                        window = [block for block in (reader.read(piece) for _ in range(64)) if block]
                        if not window:
                            break
                        for stored in pool.map(compress_piece, window):
                            if part_sizes[-1] and part_sizes[-1] + len(stored) > part_limit:
                                next_part()
                            entry["part"].append(len(temporary) - 1)
                            entry["offset"].append(part_sizes[-1])
                            entry["stored"].append(len(stored))
                            handle.write(stored)
                            digest.update(stored)
                            part_sizes[-1] += len(stored)
                if len(entry["stored"]) != -(-size // piece):
                    raise ToolError(f"{source} changed while it was being packed")
                digest.update(f"\0{path}\0{size}\0".encode())
                entries.append(entry)
    finally:
        if handle is not None:
            handle.close()
    tag = digest.hexdigest()[:HASH_LENGTH]
    parts = []
    for number, path in enumerate(temporary):
        final = out_dir / f"{name}.{tag}.{number:03d}.bin"
        os.replace(path, final)
        parts.append(final)
    index = out_dir / f"{name}.{tag}.json"
    index.write_text(json.dumps({"format": FORMAT, "piece": piece,
                                 "parts": [{"name": part.name, "bytes": size} for part, size in zip(parts, part_sizes)],
                                 "files": entries}, separators=(",", ":")), encoding="utf-8")
    return Pack(index, parts, raw_total, sum(part_sizes), len(entries))


def precompress(path: Path, keep_original: bool = True, level: int = 6) -> Path:
    """Write ``<path>.gz`` for the server to send with ``Content-Encoding: gzip``; returns it.

    The modification time inside the gzip header is zero so the output is reproducible.
    """
    path = Path(path)
    target = path.with_name(path.name + ".gz")
    with open(path, "rb") as source, open(target, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=level, mtime=0) as packed:
            while True:
                block = source.read(1 << 20)
                if not block:
                    break
                packed.write(block)
    if not keep_original:
        path.unlink()
    return target


class PackReader:
    """Reads files back out of a pack; the reference for what the page's file-system node does."""

    def __init__(self, index: Path):
        self.dir = Path(index).parent
        self.meta = json.loads(Path(index).read_text(encoding="utf-8"))
        if self.meta.get("format") != FORMAT:
            raise ToolError(f"{index}: unknown pack format {self.meta.get('format')!r}")
        self.piece = self.meta["piece"]
        self.files = {entry["path"]: entry for entry in self.meta["files"]}

    def _part(self, number: int) -> Path:
        part = self.dir / self.meta["parts"][number]["name"]
        return part if part.is_file() else part.with_name(part.name + ".gz")

    def _stored(self, entry: dict, index: int) -> bytes:
        part = self._part(entry["part"][index])
        opener = gzip.open if part.suffix == ".gz" else open
        with opener(part, "rb") as handle:
            handle.seek(entry["offset"][index])
            return handle.read(entry["stored"][index])

    def read(self, path: str, offset: int = 0, length: int | None = None) -> bytes:
        entry = self.files[path]
        end = entry["size"] if length is None else min(entry["size"], offset + length)
        out = bytearray()
        while offset < end:
            index = offset // self.piece
            piece_length = min(self.piece, entry["size"] - index * self.piece)
            data = expand_piece(self._stored(entry, index), piece_length)
            start = offset - index * self.piece
            take = min(piece_length - start, end - offset)
            out += data[start:start + take]
            offset += take
        return bytes(out)
