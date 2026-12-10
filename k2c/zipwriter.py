# SPDX-License-Identifier: AGPL-3.0-or-later
"""Streaming zip writer for APK payloads.

Python's ``zipfile`` refuses to write a classic (non-zip64) archive past 2 GiB, although the
format allows almost 4 GiB, and Android does not read zip64 APKs. The game data alone is
larger than 2 GiB, so the pipeline writes its archives here:

* entries are streamed from disk in chunks (multi-gigabyte files never sit in memory);
* stored entries are aligned (4 bytes by default, 16 KiB for native libraries) so they can be
  memory-mapped straight from the APK, which is what ``zipalign`` would otherwise do;
* an existing archive (aapt2's output with the binary manifest and resources) can be copied
  in entry by entry without recompressing.
"""
from __future__ import annotations

import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

MAX_ARCHIVE_BYTES = 0xFFFFFFFF
MAX_ENTRIES = 0xFFFF
CHUNK = 1 << 20
LOCAL_HEADER = struct.Struct("<4s5H3L2H")
CENTRAL_HEADER = struct.Struct("<4s6H3L5H2L")
END_RECORD = struct.Struct("<4s4H2LH")
DOS_TIME, DOS_DATE = 0, (1 << 5) | 1          # 1980-01-01 00:00: archives are reproducible
ALIGNMENT_EXTRA_ID = 0xD935                    # the extra field zipalign uses for padding


class ZipError(RuntimeError):
    pass


@dataclass
class _Entry:
    name: bytes
    method: int
    crc: int
    compressed: int
    size: int
    offset: int


class ApkZipWriter:
    """Write a classic zip. Use as a context manager."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._file = open(self.path, "wb")
        self._entries: list[_Entry] = []
        self._names: set[bytes] = set()

    def __enter__(self) -> "ApkZipWriter":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            if exc_type is None:
                self.close()
        finally:
            self._file.close()
            if exc_type is not None:
                self.path.unlink(missing_ok=True)

    # -- adding entries --------------------------------------------------------------------
    def _begin(self, name: str, method: int, alignment: int) -> tuple[_Entry, bytes]:
        encoded = name.replace("\\", "/").encode("utf-8")
        if encoded in self._names:
            raise ZipError(f"duplicate entry: {name}")
        if len(self._entries) >= MAX_ENTRIES:
            raise ZipError(f"more than {MAX_ENTRIES} entries would need zip64, which Android does not read")
        self._names.add(encoded)
        offset = self._file.tell()
        extra = b""
        if method == zipfile.ZIP_STORED and alignment > 1:
            data_start = offset + LOCAL_HEADER.size + len(encoded)
            padding = (-data_start) % alignment
            if padding:
                # A padding field needs 4 header bytes plus the 2-byte alignment value.
                while padding < 6:
                    padding += alignment
                extra = struct.pack("<3H", ALIGNMENT_EXTRA_ID, padding - 4, alignment) + b"\0" * (padding - 6)
        entry = _Entry(encoded, method, 0, 0, 0, offset)
        self._entries.append(entry)
        return entry, extra

    def _local_header(self, entry: _Entry, extra: bytes) -> bytes:
        return LOCAL_HEADER.pack(b"PK\x03\x04", 20, 0x0800, entry.method, DOS_TIME, DOS_DATE,
                                 entry.crc, entry.compressed, entry.size, len(entry.name), len(extra)) \
            + entry.name + extra

    def add_file(self, source: Path, name: str, compress: bool = False, alignment: int = 4) -> None:
        """Add a file from disk. Stored entries are aligned; deflated ones are not."""
        method = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
        entry, extra = self._begin(name, method, alignment)
        header_at = self._file.tell()
        self._file.write(self._local_header(entry, extra))
        compressor = zlib.compressobj(6, zlib.DEFLATED, -15) if compress else None
        with open(source, "rb") as handle:
            while chunk := handle.read(CHUNK):
                entry.crc = zlib.crc32(chunk, entry.crc)
                entry.size += len(chunk)
                if compressor:
                    chunk = compressor.compress(chunk)
                    entry.compressed += len(chunk)
                self._file.write(chunk)
        if compressor:
            tail = compressor.flush()
            entry.compressed += len(tail)
            self._file.write(tail)
        else:
            entry.compressed = entry.size
        if entry.size > MAX_ARCHIVE_BYTES:
            raise ZipError(f"{name} is larger than 4 GiB")
        end = self._file.tell()
        self._file.seek(header_at)
        self._file.write(self._local_header(entry, extra))
        self._file.seek(end)

    def add_bytes(self, data: bytes, name: str, compress: bool = False, alignment: int = 4) -> None:
        method = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
        entry, extra = self._begin(name, method, alignment)
        entry.crc, entry.size = zlib.crc32(data), len(data)
        if compress:
            compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
            data = compressor.compress(data) + compressor.flush()
        entry.compressed = len(data)
        self._file.write(self._local_header(entry, extra))
        self._file.write(data)

    def add_archive(self, source: Path, alignment: int = 4) -> None:
        """Copy every entry of another zip without recompressing (keeps aapt2's compiled files as they are)."""
        with zipfile.ZipFile(source) as archive, open(source, "rb") as raw:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ZipError(f"{source.name}: unsupported compression in {info.filename}")
                raw.seek(info.header_offset)
                header = LOCAL_HEADER.unpack(raw.read(LOCAL_HEADER.size))
                raw.seek(header[9] + header[10], 1)
                entry, extra = self._begin(info.filename, info.compress_type, alignment)
                entry.crc, entry.compressed, entry.size = info.CRC, info.compress_size, info.file_size
                self._file.write(self._local_header(entry, extra))
                remaining = info.compress_size
                while remaining:
                    chunk = raw.read(min(CHUNK, remaining))
                    if not chunk:
                        raise ZipError(f"{source.name}: truncated entry {info.filename}")
                    self._file.write(chunk)
                    remaining -= len(chunk)

    # -- finishing ---------------------------------------------------------------------------
    def close(self) -> None:
        directory_at = self._file.tell()
        for entry in self._entries:
            self._file.write(CENTRAL_HEADER.pack(b"PK\x01\x02", 20, 20, 0x0800, entry.method, DOS_TIME, DOS_DATE,
                                                 entry.crc, entry.compressed, entry.size, len(entry.name),
                                                 0, 0, 0, 0, 0, entry.offset) + entry.name)
        directory_size = self._file.tell() - directory_at
        if directory_at + directory_size > MAX_ARCHIVE_BYTES:
            raise ZipError(f"archive would be {directory_at + directory_size:,} bytes; "
                           f"the limit without zip64 is {MAX_ARCHIVE_BYTES:,}")
        self._file.write(END_RECORD.pack(b"PK\x05\x06", 0, 0, len(self._entries), len(self._entries),
                                         directory_size, directory_at, 0))
        self._file.flush()


def check_alignment(path: Path, native_alignment: int = 16384, default_alignment: int = 4) -> list[str]:
    """Return the stored entries whose data is not aligned (empty list: all good)."""
    problems = []
    with zipfile.ZipFile(path) as archive, open(path, "rb") as raw:
        for info in archive.infolist():
            if info.compress_type != zipfile.ZIP_STORED or info.is_dir():
                continue
            raw.seek(info.header_offset)
            header = LOCAL_HEADER.unpack(raw.read(LOCAL_HEADER.size))
            data_at = info.header_offset + LOCAL_HEADER.size + header[9] + header[10]
            wanted = native_alignment if info.filename.endswith(".so") else default_alignment
            if data_at % wanted:
                problems.append(f"{info.filename} at {data_at} (needs {wanted})")
    return problems
