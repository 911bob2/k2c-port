# SPDX-License-Identifier: AGPL-3.0-or-later
"""Decode the few desktop-only compressed textures to plain RGBA.

Nearly all of the game's textures are uncompressed and identical on every platform. A handful
use the desktop block formats DXT1, DXT5 and BC7, which most phone GPUs cannot sample. They
are decoded once at build time (losslessly: the result is exactly what a desktop GPU would
show) and stored as RGBA32. The new pixels go into one extra stream file beside the data; the
original stream files stay untouched and are shared with the source by hard link.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import unitytypes
from .androidsdk import ToolError
from .sfile import SerializedFile

FORMAT_RGBA32 = 4
STREAM_NAME = "k2c-textures.resS"
STREAM_ALIGNMENT = 16
#: Unity TextureFormat -> (name, bytes per 4x4 block, decoder in texture2ddecoder)
BLOCK_FORMATS = {10: ("DXT1", 8, "decode_bc1"), 12: ("DXT5", 16, "decode_bc3"), 25: ("BC7", 16, "decode_bc7")}


def _decoder(name: str):
    try:
        import texture2ddecoder
    except ImportError as error:  # pragma: no cover - environment problem
        raise ToolError("the texture2ddecoder package is required (pip install -r requirements.txt)") from error
    return getattr(texture2ddecoder, name)


def mip_sizes(width: int, height: int, mips: int) -> list[tuple[int, int]]:
    return [(max(1, width >> level), max(1, height >> level)) for level in range(mips)]


def block_bytes(width: int, height: int, bytes_per_block: int) -> int:
    return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * bytes_per_block


def decode_to_rgba(texture_format: int, data: bytes, width: int, height: int, mips: int) -> bytes:
    """Decode a block-compressed mip chain to an RGBA32 mip chain (same row order as the input)."""
    name, per_block, function = BLOCK_FORMATS[texture_format]
    decode = _decoder(function)
    out = bytearray()
    at = 0
    for level_width, level_height in mip_sizes(width, height, mips):
        size = block_bytes(level_width, level_height, per_block)
        if at + size > len(data):
            raise ToolError(f"{name} texture data is too short for {width}x{height} with {mips} mip levels")
        bgra = decode(data[at:at + size], level_width, level_height)
        at += size
        if len(bgra) != level_width * level_height * 4:
            raise ToolError(f"{name} decoder returned {len(bgra)} bytes for a {level_width}x{level_height} level")
        rgba = bytearray(bgra)
        rgba[0::4], rgba[2::4] = bgra[2::4], bgra[0::4]
        out += rgba
    if at != len(data):
        raise ToolError(f"{name} texture has {len(data) - at} unexpected bytes after its last mip level")
    return bytes(out)


@dataclass
class TextureConverter:
    """Collects decoded textures into one new stream file under ``out_dir``."""
    source_dir: Path
    out_dir: Path
    converted: list[str] = field(default_factory=list)
    added_bytes: int = 0
    _stream = None

    def _append(self, pixels: bytes) -> int:
        if self._stream is None:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self._stream = open(self.out_dir / STREAM_NAME, "wb")
        padding = (-self._stream.tell()) % STREAM_ALIGNMENT
        self._stream.write(b"\0" * padding)
        offset = self._stream.tell()
        self._stream.write(pixels)
        self.added_bytes += len(pixels)
        return offset

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def convert_file(self, file: SerializedFile) -> dict[int, bytes]:
        """New object bytes (by path id) for the block-compressed 2D textures in one file."""
        replacements: dict[int, bytes] = {}
        for entry in file.by_class(unitytypes.CLASS_TEXTURE2D):
            raw = file.object_bytes(entry)
            texture = unitytypes.decode(unitytypes.CLASS_TEXTURE2D, file.unity_version, raw, file.little_endian)
            texture_format = texture["m_TextureFormat"]
            if texture_format not in BLOCK_FORMATS:
                continue
            name = f"{file.name}:{texture['m_Name']}"
            if texture.get("m_ImageCount", 1) != 1 or texture.get("m_TextureDimension", 2) != 2:
                raise ToolError(f"{name}: only plain 2D block-compressed textures are handled")
            stream = texture["m_StreamData"]
            inline = bytes(texture["image data"])
            if stream["size"]:
                source = self.source_dir / Path(stream["path"]).name
                if not source.is_file():
                    raise ToolError(f"{name}: stream file {stream['path']} not found beside the data")
                with open(source, "rb") as handle:
                    handle.seek(stream["offset"])
                    data = handle.read(stream["size"])
            else:
                data = inline
            pixels = decode_to_rgba(texture_format, data, texture["m_Width"], texture["m_Height"], texture["m_MipCount"])

            def change(value: dict, pixels=pixels, streamed=bool(stream["size"])) -> None:
                value["m_TextureFormat"] = FORMAT_RGBA32
                value["m_CompleteImageSize"] = len(pixels)
                if streamed:
                    value["image data"] = b""
                    value["m_StreamData"] = {"offset": self._append(pixels), "size": len(pixels), "path": STREAM_NAME}
                else:
                    value["image data"] = pixels

            replacements[entry.path_id] = unitytypes.edit(unitytypes.CLASS_TEXTURE2D, file.unity_version, raw, change,
                                                          file.little_endian)
            self.converted.append(f"{name} ({BLOCK_FORMATS[texture_format][0]} {texture['m_Width']}x{texture['m_Height']})")
        return replacements
