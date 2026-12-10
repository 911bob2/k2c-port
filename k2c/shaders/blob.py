# SPDX-License-Identifier: AGPL-3.0-or-later
"""The compiled programs of a Unity 6000.x Shader object, read and written.

A Shader keeps its programs per *shader compiler platform* (Direct3D 11 = 4, OpenGL ES 3 = 9,
Metal = 14, OpenGL Core = 15, Vulkan = 18) in ``compressedBlob``. Each platform's blob is cut
into segments; each segment is one LZ4 block (``offsets``, ``compressedLengths`` and
``decompressedLengths`` hold a list per platform, one number per segment). Segment 0 starts
with the entry table: an int32 count, then (offset, length, segment) int32 triples. An entry is
one of two kinds:

* a **program entry**: serializer version, GPU program type, four statistics ints, a keyword
  string list, the code (int32 length, bytes, padding to 4), then the code's binding head
  (int32 vertex channel mask, int32 count, (int32, int32) per vertex input channel);
* a **parameter entry** (2021.2+): serializer version, then the program's constant buffers
  (name, size, members, struct members) and bindings (textures, constant buffers, ...). Which
  entries are parameter entries is known only from the parsed form
  (``m_ParameterBlobIndices``), not from the bytes.

``stageCounts`` gives, per platform, how many stages list subprograms (Metal 2: vertex and
fragment; GLES3 1: one GL program holds both stages and is listed under the vertex stage).

The layouts were read from the Shader objects in the Unity 6000.3 editor's resource files,
which hold the same shaders for platforms 4, 9, 14, 15 and 18; see docs/port/shaders.md. They agree
with portmaster-unity's description of the blob (MIT; see NOTICE.md), which was consulted.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

import lz4.block

SERIALIZER = 202012090            # Unity 2021.2 - 6000.5 program serializer version

PLATFORM_D3D11 = 4
PLATFORM_GLES3 = 9
PLATFORM_METAL = 14
PLATFORM_GLCORE = 15
PLATFORM_VULKAN = 18

GPU_GLES31AEP = 2
GPU_GLES31 = 3
GPU_GLES3 = 4
GPU_METAL_VS = 23
GPU_METAL_FS = 24

KIND_TEXTURE = 0
KIND_CBUFFER = 1
KIND_BUFFER = 2
KIND_UAV = 3
KIND_SAMPLER = 4
_EXTRA_INTS = {KIND_TEXTURE: 2, KIND_CBUFFER: 1, KIND_SAMPLER: 1, KIND_BUFFER: 2, KIND_UAV: 1}

METAL_MAGIC = b"\xfe\xca\x0d\xf0"


class BlobError(ValueError):
    pass


def _pad4(n: int) -> int:
    return (n + 3) & ~3


class _Reader:
    def __init__(self, data: bytes, at: int = 0):
        self.data, self.at = data, at

    def i32(self) -> int:
        if self.at + 4 > len(self.data):
            raise BlobError("entry ends early")
        value = struct.unpack_from("<i", self.data, self.at)[0]
        self.at += 4
        return value

    def count(self, limit: int) -> int:
        n = self.i32()
        if not 0 <= n <= limit:
            raise BlobError(f"implausible count {n}")
        return n

    def string(self) -> str:
        n = self.count(1 << 16)
        if self.at + n > len(self.data):
            raise BlobError("string past the end of the entry")
        raw = self.data[self.at:self.at + n]
        self.at = _pad4(self.at + n)
        return raw.decode("utf-8")

    def done(self) -> bool:
        return self.at == len(self.data)


class _Writer:
    def __init__(self):
        self.out = bytearray()

    def i32(self, *values: int) -> None:
        for value in values:
            self.out += struct.pack("<i", value)

    def string(self, text: str) -> None:
        raw = text.encode("utf-8")
        self.i32(len(raw))
        self.out += raw + b"\0" * (_pad4(len(raw)) - len(raw))

    def blob(self, raw: bytes) -> None:
        self.i32(len(raw))
        self.out += raw + b"\0" * (_pad4(len(raw)) - len(raw))


# -- program entries -----------------------------------------------------------------------

@dataclass
class ProgramEntry:
    version: int
    gpu_type: int
    stats: list[int]
    keywords: list[str]
    code: bytes
    channel_mask: int = 0                       # first int of the binding head
    channels: list[tuple[int, int]] = field(default_factory=list)

    @staticmethod
    def parse(data: bytes) -> "ProgramEntry":
        reader = _Reader(data)
        version, gpu_type = reader.i32(), reader.i32()
        stats = [reader.i32() for _ in range(4)]
        keywords = [reader.string() for _ in range(reader.count(4096))]
        length = reader.count(len(data))
        if reader.at + length > len(data):
            raise BlobError("program code past the end of the entry")
        code = bytes(data[reader.at:reader.at + length])
        reader.at = _pad4(reader.at + length)
        mask = reader.i32()
        channels = [(reader.i32(), reader.i32()) for _ in range(reader.count(64))]
        if not reader.done():
            raise BlobError(f"{len(data) - reader.at} unexpected bytes after a program entry")
        entry = ProgramEntry(version, gpu_type, stats, keywords, code, mask, channels)
        if entry.serialize() != data:
            raise BlobError("program entry does not write back to the same bytes")
        return entry

    def serialize(self) -> bytes:
        writer = _Writer()
        writer.i32(self.version, self.gpu_type, *self.stats)
        writer.i32(len(self.keywords))
        for keyword in self.keywords:
            writer.string(keyword)
        writer.blob(self.code)
        writer.i32(self.channel_mask, len(self.channels))
        for pair in self.channels:
            writer.i32(*pair)
        return bytes(writer.out)

    # Metal programs: Unity's header (magic 0xf00dcafe, ..., header size at byte 12, the entry
    # point's name), then the MSL text.
    def metal_source(self) -> str:
        if not self.code.startswith(METAL_MAGIC):
            raise BlobError("not a Metal program (no 0xf00dcafe header)")
        start = struct.unpack_from("<i", self.code, 12)[0]
        if not 16 <= start <= len(self.code):
            raise BlobError(f"Metal program header size {start} out of range")
        return self.code[start:].rstrip(b"\0").decode("utf-8")

    def metal_entry_point(self) -> str:
        start = struct.unpack_from("<i", self.code, 12)[0]
        head = self.code[:start]
        end = head.rfind(b"\0", 0, len(head) - 1)
        return head[end + 1:].rstrip(b"\0").decode("ascii", "replace") if end >= 0 else ""


# -- parameter entries -------------------------------------------------------------------

@dataclass
class Param:
    """A constant buffer member. ``type``: 0 float, 1 int, 2 bool?, 5 int/uint/bool on GL."""
    name: str
    type: int
    rows: int
    cols: int
    is_matrix: int
    array: int
    offset: int

    def key(self):
        return (self.name, self.type, self.rows, self.cols, self.is_matrix, self.array, self.offset)


@dataclass
class StructParam:
    name: str
    offset: int
    array: int
    size: int
    params: list[Param]


@dataclass
class ConstantBuffer:
    name: str
    size: int
    params: list[Param] = field(default_factory=list)
    structs: list[StructParam] = field(default_factory=list)


@dataclass
class Binding:
    """A resource binding. Texture: extra = [sampler index, dimension << 1 | multisampled];
    constant buffer: extra = [0]; inline sampler: extra = [sampler state]."""
    name: str
    kind: int
    index: int
    extra: list[int]


@dataclass
class Parameters:
    cbuffers: list[ConstantBuffer] = field(default_factory=list)
    bindings: list[Binding] = field(default_factory=list)

    @staticmethod
    def parse(data: bytes, at: int = 0) -> "Parameters":
        reader = _Reader(data, at)

        def params() -> list[Param]:
            out = []
            for _ in range(reader.count(1 << 16)):
                name = reader.string()
                out.append(Param(name, *(reader.i32() for _ in range(6))))
            return out

        cbuffers = []
        for _ in range(reader.count(4096)):
            name, size = reader.string(), reader.i32()
            members = params()
            structs = []
            for _ in range(reader.count(4096)):
                sname = reader.string()
                offset, array, ssize = reader.i32(), reader.i32(), reader.i32()
                structs.append(StructParam(sname, offset, array, ssize, params()))
            cbuffers.append(ConstantBuffer(name, size, members, structs))
        bindings = []
        for _ in range(reader.count(4096)):
            name, kind, index = reader.string(), reader.i32(), reader.i32()
            if kind not in _EXTRA_INTS:
                raise BlobError(f"binding {name!r} of unknown kind {kind}")
            bindings.append(Binding(name, kind, index, [reader.i32() for _ in range(_EXTRA_INTS[kind])]))
        if not reader.done():
            raise BlobError(f"{len(data) - reader.at} unexpected bytes after a parameter entry")
        return Parameters(cbuffers, bindings)

    def serialize(self) -> bytes:
        writer = _Writer()

        def params(members: list[Param]) -> None:
            writer.i32(len(members))
            for p in members:
                writer.string(p.name)
                writer.i32(p.type, p.rows, p.cols, p.is_matrix, p.array, p.offset)

        writer.i32(len(self.cbuffers))
        for cb in self.cbuffers:
            writer.string(cb.name)
            writer.i32(cb.size)
            params(cb.params)
            writer.i32(len(cb.structs))
            for st in cb.structs:
                writer.string(st.name)
                writer.i32(st.offset, st.array, st.size)
                params(st.params)
        writer.i32(len(self.bindings))
        for b in self.bindings:
            writer.string(b.name)
            writer.i32(b.kind, b.index, *b.extra)
        return bytes(writer.out)


@dataclass
class ParamEntry:
    version: int
    params: Parameters

    @staticmethod
    def parse(data: bytes) -> "ParamEntry":
        if len(data) < 4:
            raise BlobError("parameter entry shorter than 4 bytes")
        entry = ParamEntry(struct.unpack_from("<i", data, 0)[0], Parameters.parse(data, 4))
        if entry.serialize() != data:
            raise BlobError("parameter entry does not write back to the same bytes")
        return entry

    def serialize(self) -> bytes:
        return struct.pack("<i", self.version) + self.params.serialize()


# -- platform blobs --------------------------------------------------------------------------

@dataclass
class PlatformBlob:
    """One platform's entries (raw bytes; ``b""`` for an empty slot) and their segments."""
    entries: list[bytes]
    segments: list[int]

    @staticmethod
    def from_segments(segments: list[bytes]) -> "PlatformBlob":
        if not segments:
            raise BlobError("a platform blob without segments")
        head = segments[0]
        if len(head) < 4:
            raise BlobError("platform blob too short for its entry table")
        count = struct.unpack_from("<i", head, 0)[0]
        if not 0 <= count <= (len(head) - 4) // 12:
            raise BlobError(f"implausible entry count {count}")
        entries, segs = [], []
        for index in range(count):
            offset, length, segment = struct.unpack_from("<iii", head, 4 + 12 * index)
            if not 0 <= segment < len(segments) or offset < 0 or length < 0 \
                    or offset + length > len(segments[segment]):
                raise BlobError(f"entry {index} lies outside its segment")
            entries.append(bytes(segments[segment][offset:offset + length]))
            segs.append(segment)
        return PlatformBlob(entries, segs)

    def to_segments(self) -> list[bytes]:
        count = max(self.segments, default=0) + 1
        head_size = 4 + 12 * len(self.entries)
        bodies = [bytearray() for _ in range(count)]
        table = []
        for data, segment in zip(self.entries, self.segments):
            base = head_size if segment == 0 else 0
            table.append((base + len(bodies[segment]), len(data), segment))
            bodies[segment] += data
            bodies[segment] += b"\0" * (_pad4(len(bodies[segment])) - len(bodies[segment]))
        head = bytearray(struct.pack("<i", len(self.entries)))
        for row in table:
            head += struct.pack("<iii", *row)
        return [bytes(head + bodies[0])] + [bytes(b) for b in bodies[1:]]

    def program(self, index: int) -> ProgramEntry:
        return ProgramEntry.parse(self.entries[index])

    def parameters(self, index: int) -> ParamEntry:
        return ParamEntry.parse(self.entries[index])


@dataclass
class ShaderBlob:
    """All platform blobs of one Shader, keyed by shader compiler platform."""
    platforms: dict[int, PlatformBlob]
    stage_counts: dict[int, int]

    @staticmethod
    def read(shader: dict) -> "ShaderBlob":
        raw = bytes(shader["compressedBlob"])
        platforms, counts = {}, {}
        stage_counts = shader.get("stageCounts") or []
        for index, platform in enumerate(shader["platforms"]):
            segments = []
            for offset, clen, dlen in zip(shader["offsets"][index], shader["compressedLengths"][index],
                                          shader["decompressedLengths"][index]):
                if offset < 0 or offset + clen > len(raw):
                    raise BlobError(f"platform {platform}: compressed segment outside the blob")
                try:
                    segments.append(lz4.block.decompress(raw[offset:offset + clen], uncompressed_size=dlen))
                except lz4.block.LZ4BlockError as error:
                    raise BlobError(f"platform {platform}: {error}") from error
            platforms[platform] = PlatformBlob.from_segments(segments)
            if index < len(stage_counts):
                counts[platform] = stage_counts[index]
        return ShaderBlob(platforms, counts)

    def store(self, shader: dict) -> None:
        """Write the platforms back into the Shader dict, in ascending platform order."""
        blob = bytearray()
        plats, offsets, clens, dlens, counts = [], [], [], [], []
        for platform in sorted(self.platforms):
            o, c, d = [], [], []
            for segment in self.platforms[platform].to_segments():
                packed = lz4.block.compress(segment, mode="high_compression", compression=9, store_size=False)
                o.append(len(blob))
                c.append(len(packed))
                d.append(len(segment))
                blob += packed
            plats.append(platform)
            offsets.append(o)
            clens.append(c)
            dlens.append(d)
            counts.append(self.stage_counts.get(platform, 1))
        shader["platforms"] = plats
        shader["offsets"] = offsets
        shader["compressedLengths"] = clens
        shader["decompressedLengths"] = dlens
        shader["compressedBlob"] = bytes(blob)
        if "stageCounts" in shader:
            shader["stageCounts"] = counts
