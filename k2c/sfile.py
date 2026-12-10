# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reader and layout-preserving rewriter for Unity SerializedFiles (format 22, Unity 2020.1+).

A player build's ``globalgamemanagers``, ``level*``, ``*.assets`` and ``unity_builtin_extra``
are SerializedFiles: a header, a metadata block (type list, object table, references to other
files) and the objects' bytes. The converter needs three operations and nothing else:

* read the header and the object table (which object is where, and of which class);
* change the target platform, a fixed-size field, in place;
* replace some objects' bytes with new ones of a different length, keeping every other byte
  and the original object order and alignment.

Writing back an unmodified file is byte-identical to the input; the tests rely on that.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_FORMATS = (22,)
HEADER_SIZE = 48
MONO_BEHAVIOUR = 114


class SerializedFileError(ValueError):
    pass


@dataclass
class ObjectEntry:
    path_id: int
    start: int          # relative to the data section
    size: int
    type_index: int
    class_id: int
    entry_at: int       # file offset of this object's record in the object table


class _Reader:
    def __init__(self, data: bytes, at: int, little: bool):
        self.data, self.at, self.prefix = data, at, "<" if little else ">"

    def unpack(self, fmt: str):
        size = struct.calcsize(fmt)
        values = struct.unpack_from(self.prefix + fmt, self.data, self.at)
        self.at += size
        return values[0] if len(values) == 1 else values

    def cstring(self) -> str:
        end = self.data.index(b"\0", self.at)
        text = self.data[self.at:end].decode("utf-8", "replace")
        self.at = end + 1
        return text

    def align(self, to: int = 4) -> None:
        self.at = (self.at + to - 1) & ~(to - 1)


class SerializedFile:
    def __init__(self, data: bytes, name: str = "<memory>"):
        self.data, self.name = data, name
        if len(data) < HEADER_SIZE:
            raise SerializedFileError(f"{name}: too small to be a SerializedFile")
        legacy_meta, legacy_size, self.format, legacy_offset, endian = struct.unpack_from(">IIIIB", data, 0)
        if self.format not in SUPPORTED_FORMATS:
            raise SerializedFileError(f"{name}: SerializedFile format {self.format} is not supported "
                                      f"(supported: {', '.join(map(str, SUPPORTED_FORMATS))})")
        self.metadata_size, self.file_size, self.data_offset, _ = struct.unpack_from(">IQQQ", data, 20)
        if self.file_size != len(data):
            raise SerializedFileError(f"{name}: header says {self.file_size} bytes, file has {len(data)}")
        self.little_endian = endian == 0
        reader = _Reader(data, HEADER_SIZE, self.little_endian)
        self.unity_version = reader.cstring()
        self.platform_at = reader.at
        self.platform = reader.unpack("i")
        self.has_type_trees = bool(reader.unpack("B"))
        if self.has_type_trees:
            raise SerializedFileError(f"{name}: files with embedded type trees are not supported")
        self.type_classes: list[int] = []
        for _ in range(reader.unpack("i")):
            class_id = reader.unpack("i")
            reader.unpack("B")                       # stripped flag
            script_index = reader.unpack("h")
            if class_id == MONO_BEHAVIOUR or script_index >= 0:
                reader.at += 16                      # script hash
            reader.at += 16                          # type hash
            self.type_classes.append(class_id)
        self.objects: list[ObjectEntry] = []
        for _ in range(reader.unpack("i")):
            reader.align(4)
            entry_at = reader.at
            path_id, start, size, type_index = reader.unpack("qqIi")
            if not 0 <= type_index < len(self.type_classes):
                raise SerializedFileError(f"{name}: object {path_id} has type index {type_index} out of range")
            self.objects.append(ObjectEntry(path_id, start, size, type_index, self.type_classes[type_index], entry_at))
        for _ in range(reader.unpack("i")):          # script references
            reader.unpack("i")
            reader.align(4)
            reader.unpack("q")
        self.externals: list[str] = []
        for _ in range(reader.unpack("i")):
            reader.cstring()
            reader.at += 16 + 4                      # guid, type
            self.externals.append(reader.cstring())
        if reader.at > HEADER_SIZE + self.metadata_size:
            raise SerializedFileError(f"{name}: metadata parse ran past the metadata block")
        for entry in self.objects:
            if self.data_offset + entry.start + entry.size > len(data):
                raise SerializedFileError(f"{name}: object {entry.path_id} lies outside the file")

    @staticmethod
    def load(path: Path) -> "SerializedFile":
        return SerializedFile(Path(path).read_bytes(), Path(path).name)

    # -- reading ---------------------------------------------------------------------------
    def object_bytes(self, entry: ObjectEntry) -> bytes:
        at = self.data_offset + entry.start
        return self.data[at:at + entry.size]

    def by_class(self, class_id: int) -> list[ObjectEntry]:
        return [entry for entry in self.objects if entry.class_id == class_id]

    def by_path_id(self, path_id: int) -> ObjectEntry:
        for entry in self.objects:
            if entry.path_id == path_id:
                return entry
        raise KeyError(path_id)

    # -- writing ---------------------------------------------------------------------------
    def rewrite(self, replacements: dict[int, bytes] | None = None, platform: int | None = None) -> bytes:
        """Return the file with some objects' bytes replaced (keyed by path id) and/or a new platform.

        Objects keep their order. The gap after each object is rebuilt the way Unity laid it out:
        the next object starts at the next multiple of its original alignment.
        """
        replacements = replacements or {}
        unknown = set(replacements) - {entry.path_id for entry in self.objects}
        if unknown:
            raise SerializedFileError(f"{self.name}: no object with path id {sorted(unknown)[0]}")
        prefix = "<" if self.little_endian else ">"
        out = bytearray(self.data[:self.data_offset])
        if platform is not None:
            struct.pack_into(prefix + "i", out, self.platform_at, platform)
        if not replacements:
            out += self.data[self.data_offset:]
            return bytes(out)

        ordered = sorted(self.objects, key=lambda entry: entry.start)
        cursor = 0
        for index, entry in enumerate(ordered):
            alignment = 16 if entry.start % 16 == 0 else 8 if entry.start % 8 == 0 else 4 if entry.start % 4 == 0 else 1
            if index == 0:
                new_start = entry.start
            else:
                previous = ordered[index - 1]
                gap = entry.start - (previous.start + previous.size)
                # Keep the original distance when it was not plain alignment padding.
                new_start = (cursor + alignment - 1) & ~(alignment - 1) if 0 <= gap < alignment else cursor + gap
            out += b"\0" * (self.data_offset + new_start - len(out))
            body = replacements.get(entry.path_id)
            if body is None:
                body = self.object_bytes(entry)
            out += body
            struct.pack_into(prefix + "qI", out, entry.entry_at + 8, new_start, len(body))
            cursor = new_start + len(body)
        last = ordered[-1] if ordered else None
        if last is not None:
            # Trailing bytes after the last object (padding to the file's alignment) are kept as they were.
            trailing = len(self.data) - (self.data_offset + last.start + last.size)
            if last.path_id in replacements:
                trailing = (-len(out)) % 4 if trailing else 0
            out += b"\0" * trailing
        struct.pack_into(">Q", out, 24, len(out))
        return bytes(out)


def set_platform_in_place(path: Path, platform: int) -> int:
    """Change the target platform of a SerializedFile on disk. Returns the previous platform."""
    with open(path, "r+b") as handle:
        head = handle.read(HEADER_SIZE + 64)
        version = struct.unpack_from(">I", head, 8)[0]
        if version not in SUPPORTED_FORMATS:
            raise SerializedFileError(f"{path.name}: SerializedFile format {version} is not supported")
        little = head[16] == 0
        at = head.index(b"\0", HEADER_SIZE) + 1
        previous = struct.unpack_from("<i" if little else ">i", head, at)[0]
        handle.seek(at)
        handle.write(struct.pack("<i" if little else ">i", platform))
    return previous


def is_serialized_file(path: Path) -> bool:
    """True when a file starts with a format-22 SerializedFile header whose size matches the file."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEADER_SIZE)
        if len(head) < HEADER_SIZE:
            return False
        version = struct.unpack_from(">I", head, 8)[0]
        file_size = struct.unpack_from(">Q", head, 24)[0]
        return version in SUPPORTED_FORMATS and file_size == Path(path).stat().st_size
    except OSError:
        return False
