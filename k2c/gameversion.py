# SPDX-License-Identifier: AGPL-3.0-or-later
"""The game's own version, read from its code.

The game shows its version from a constant in its main assembly (``BuildInfo.version`` in
``Assembly-CSharp.dll``). The Mac app's ``Info.plist`` also holds a version, but the game's builds
do not keep it up to date: the copy that shows "2.5.0" in its menu says 2.4.7 there. So the
constant is the version, and the plist is the answer only for a copy whose assembly cannot be read.

Reading one constant needs none of a .NET library: this module walks the assembly's metadata
tables (ECMA-335, II.22 and II.24) far enough to find the field and its value. It runs unchanged
on the PC, in the PC patcher and in the phone patcher's Python.
"""
from __future__ import annotations

import plistlib
import struct
from pathlib import Path

#: The assembly, the type and the field that hold the version.
ASSEMBLY = "Assembly-CSharp.dll"
TYPE = "BuildInfo"
FIELD = "version"

# Metadata table numbers (ECMA-335 II.22).
MODULE, TYPE_REF, TYPE_DEF, FIELD_PTR, FIELD_TABLE, METHOD_PTR, METHOD_DEF, PARAM_PTR, PARAM, INTERFACE_IMPL, \
    MEMBER_REF, CONSTANT = range(12)
MODULE_REF, TYPE_SPEC, PROPERTY, ASSEMBLY_REF = 0x1A, 0x1B, 0x17, 0x23
ELEMENT_TYPE_STRING = 0x0E


class NotAnAssembly(ValueError):
    """The file is not a .NET assembly this reader understands."""


def _u16(data: bytes, at: int) -> int:
    return struct.unpack_from("<H", data, at)[0]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def _metadata(data: bytes) -> tuple[int, int]:
    """Offset and size of the metadata root in a PE file."""
    if data[:2] != b"MZ":
        raise NotAnAssembly("no MZ header")
    pe = _u32(data, 0x3C)
    if data[pe:pe + 4] != b"PE\0\0":
        raise NotAnAssembly("no PE header")
    sections, optional_size = _u16(data, pe + 6), _u16(data, pe + 20)
    optional = pe + 24
    magic = _u16(data, optional)
    directories = optional + {0x10B: 96, 0x20B: 112}.get(magic, 0)
    if directories == optional:
        raise NotAnAssembly("unknown optional header")
    table = optional + optional_size
    ranges = []
    for index in range(sections):
        row = table + 40 * index
        ranges.append((_u32(data, row + 12), max(_u32(data, row + 8), _u32(data, row + 16)), _u32(data, row + 20)))

    def offset(rva: int) -> int:
        for start, size, raw in ranges:
            if start <= rva < start + size:
                return raw + rva - start
        raise NotAnAssembly("an address outside every section")

    cli_rva = _u32(data, directories + 8 * 14)
    if cli_rva == 0:
        raise NotAnAssembly("no CLI header")
    cli = offset(cli_rva)
    return offset(_u32(data, cli + 8)), _u32(data, cli + 12)


def _streams(data: bytes, root: int) -> dict[str, tuple[int, int]]:
    if _u32(data, root) != 0x424A5342:
        raise NotAnAssembly("no metadata signature")
    at = root + 16 + _u32(data, root + 12)
    count = _u16(data, at + 2)
    at += 4
    streams = {}
    for _ in range(count):
        offset, size = _u32(data, at), _u32(data, at + 4)
        end = data.index(b"\0", at + 8)
        name = data[at + 8:end].decode("ascii", "replace")
        streams[name] = (root + offset, size)
        at = (end + 4) & ~3                      # the name is padded with zeros to four bytes
    return streams


def _heap_string(data: bytes, heap: tuple[int, int], index: int) -> str:
    start = heap[0] + index
    return data[start:data.index(b"\0", start)].decode("utf-8", "replace")


def _blob(data: bytes, heap: tuple[int, int], index: int) -> bytes:
    at = heap[0] + index
    first = data[at]
    if first < 0x80:
        length, at = first, at + 1
    elif first & 0xC0 == 0x80:
        length, at = ((first & 0x3F) << 8) | data[at + 1], at + 2
    else:
        length, at = ((first & 0x1F) << 24) | (data[at + 1] << 16) | (data[at + 2] << 8) | data[at + 3], at + 4
    return data[at:at + length]


def constant_string(assembly: bytes, type_name: str, field_name: str) -> str | None:
    """The value of the string constant ``type_name.field_name`` of an assembly, or None if the
    assembly has no such constant. Raises :class:`NotAnAssembly` for anything else."""
    try:
        return _constant_string(assembly, type_name, field_name)
    except (struct.error, IndexError, ValueError) as error:
        if isinstance(error, NotAnAssembly):
            raise
        raise NotAnAssembly(f"damaged metadata: {error}") from error


def _constant_string(data: bytes, type_name: str, field_name: str) -> str | None:
    root, _ = _metadata(data)
    streams = _streams(data, root)
    tables = streams.get("#~") or streams.get("#-")
    strings, blobs = streams.get("#Strings"), streams.get("#Blob")
    if not tables or not strings or not blobs:
        raise NotAnAssembly("a metadata stream is missing")
    at = tables[0]
    heap_sizes = data[at + 6]
    valid = struct.unpack_from("<Q", data, at + 8)[0]
    at += 24
    rows = [0] * 64
    for number in range(64):
        if valid >> number & 1:
            rows[number] = _u32(data, at)
            at += 4
    wide_string, wide_guid, wide_blob = 4 if heap_sizes & 1 else 2, 4 if heap_sizes & 2 else 2, 4 if heap_sizes & 4 else 2

    def index(table: int) -> int:
        return 4 if rows[table] >= 1 << 16 else 2

    def coded(bits: int, *among: int) -> int:
        return 4 if max(rows[table] for table in among) >= 1 << (16 - bits) else 2

    type_def_or_ref = coded(2, TYPE_DEF, TYPE_REF, TYPE_SPEC)
    has_constant = coded(2, FIELD_TABLE, PARAM, PROPERTY)
    # The columns of the tables up to Constant, as widths; a table that is absent has no rows.
    layout = {
        MODULE: (2, wide_string, wide_guid, wide_guid, wide_guid),
        TYPE_REF: (coded(2, MODULE, MODULE_REF, ASSEMBLY_REF, TYPE_REF), wide_string, wide_string),
        TYPE_DEF: (4, wide_string, wide_string, type_def_or_ref, index(FIELD_TABLE), index(METHOD_DEF)),
        FIELD_PTR: (index(FIELD_TABLE),),
        FIELD_TABLE: (2, wide_string, wide_blob),
        METHOD_PTR: (index(METHOD_DEF),),
        METHOD_DEF: (4, 2, 2, wide_string, wide_blob, index(PARAM)),
        PARAM_PTR: (index(PARAM),),
        PARAM: (2, 2, wide_string),
        INTERFACE_IMPL: (index(TYPE_DEF), type_def_or_ref),
        MEMBER_REF: (coded(3, TYPE_DEF, TYPE_REF, MODULE_REF, METHOD_DEF, TYPE_SPEC), wide_string, wide_blob),
        CONSTANT: (2, has_constant, wide_blob),
    }
    start = {}
    for number in range(CONSTANT + 1):
        start[number] = at
        at += rows[number] * sum(layout[number])

    def cell(table: int, row: int, column: int) -> int:
        """Row numbers start at 1, as the indexes in the tables do."""
        widths = layout[table]
        where = start[table] + (row - 1) * sum(widths) + sum(widths[:column])
        return _u32(data, where) if widths[column] == 4 else _u16(data, where)

    if rows[FIELD_PTR]:
        raise NotAnAssembly("an unoptimised assembly (field pointers)")
    for row in range(1, rows[TYPE_DEF] + 1):
        if _heap_string(data, strings, cell(TYPE_DEF, row, 1)) != type_name:
            continue
        first = cell(TYPE_DEF, row, 4)
        after = cell(TYPE_DEF, row + 1, 4) if row < rows[TYPE_DEF] else rows[FIELD_TABLE] + 1
        for field in range(first, after):
            if _heap_string(data, strings, cell(FIELD_TABLE, field, 1)) != field_name:
                continue
            parent = field << 2                  # HasConstant: tag 0 is Field
            for constant in range(1, rows[CONSTANT] + 1):
                if cell(CONSTANT, constant, 1) == parent and cell(CONSTANT, constant, 0) & 0xFF == ELEMENT_TYPE_STRING:
                    return _blob(data, blobs, cell(CONSTANT, constant, 2)).decode("utf-16-le")
    return None


def from_assembly(managed: Path) -> str | None:
    """The version constant of the game's assembly in a ``Managed`` folder, or None."""
    path = Path(managed) / ASSEMBLY
    try:
        value = constant_string(path.read_bytes(), TYPE, FIELD)
    except (OSError, NotAnAssembly):
        return None
    return value.strip() or None if value else None


def from_plist(plist: Path) -> str | None:
    """``CFBundleShortVersionString`` of an Info.plist, or None."""
    try:
        with open(plist, "rb") as handle:
            value = plistlib.load(handle).get("CFBundleShortVersionString")
    except Exception:  # noqa: BLE001 - an unreadable plist is "version unknown"
        return None
    return value if isinstance(value, str) and value else None


def of_data(data: Path) -> str | None:
    """The version of a game copy from its ``Data`` folder (``<app>/Contents/Resources/Data`` on
    the Mac): the game's own constant, else what the app's Info.plist says."""
    data = Path(data)
    return from_assembly(data / "Managed") or from_plist(data.parent.parent / "Info.plist")
