# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal reader for 64-bit little-endian ELF shared libraries.

Used to check build outputs without a device: which libraries a ``.so`` needs, which symbols
it exports and imports, its machine type and its load-segment alignment (Android 15+ devices
with 16 KiB pages refuse libraries aligned to less).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

EM_AARCH64 = 183
EM_X86_64 = 62
PT_LOAD, PT_DYNAMIC, PT_NOTE = 1, 2, 4
DT_NEEDED, DT_STRTAB, DT_SONAME = 1, 5, 14
SHT_DYNSYM = 11
SHN_UNDEF = 0


class ElfError(ValueError):
    pass


@dataclass
class Elf:
    path: Path
    machine: int = 0
    needed: list[str] = field(default_factory=list)
    soname: str | None = None
    exported: set[str] = field(default_factory=set)
    undefined: set[str] = field(default_factory=set)
    load_alignment: int = 0
    android_api: int | None = None
    ndk: str | None = None

    @staticmethod
    def read(path: Path) -> "Elf":
        data = Path(path).read_bytes()
        if data[:4] != b"\x7fELF":
            raise ElfError(f"{path} is not an ELF file")
        if data[4] != 2 or data[5] != 1:
            raise ElfError(f"{path}: only 64-bit little-endian ELF is supported")
        (machine,) = struct.unpack_from("<H", data, 18)
        phoff, shoff = struct.unpack_from("<QQ", data, 32)
        phentsize, phnum, shentsize, shnum, _ = struct.unpack_from("<HHHHH", data, 54)
        elf = Elf(Path(path), machine=machine)

        segments = []
        for index in range(phnum):
            p_type, _, offset, vaddr, _, filesz, _, align = struct.unpack_from("<IIQQQQQQ", data, phoff + index * phentsize)
            segments.append((p_type, offset, vaddr, filesz, align))
        loads = [s for s in segments if s[0] == PT_LOAD]
        elf.load_alignment = min((s[4] for s in loads), default=0)

        def file_offset(address: int) -> int:
            for _, offset, vaddr, filesz, _ in loads:
                if vaddr <= address < vaddr + filesz:
                    return offset + (address - vaddr)
            raise ElfError(f"{path}: address {address:#x} is not in a load segment")

        def text(table: int, index: int) -> str:
            end = data.index(b"\0", table + index)
            return data[table + index:end].decode("utf-8", "replace")

        for p_type, offset, _, filesz, _ in segments:
            if p_type == PT_DYNAMIC:
                entries = [struct.unpack_from("<qQ", data, offset + i) for i in range(0, filesz, 16)]
                strtab = next((file_offset(value) for tag, value in entries if tag == DT_STRTAB), None)
                if strtab is not None:
                    elf.needed = [text(strtab, value) for tag, value in entries if tag == DT_NEEDED]
                    elf.soname = next((text(strtab, value) for tag, value in entries if tag == DT_SONAME), None)
            elif p_type == PT_NOTE:
                position, end = offset, offset + filesz
                while position + 12 <= end:
                    namesz, descsz, note_type = struct.unpack_from("<III", data, position)
                    name = data[position + 12:position + 12 + namesz].rstrip(b"\0")
                    desc_at = position + 12 + ((namesz + 3) & ~3)
                    desc = data[desc_at:desc_at + descsz]
                    if name == b"Android" and note_type == 1 and len(desc) >= 4:
                        elf.android_api = struct.unpack_from("<I", desc)[0]
                        if len(desc) >= 132:
                            release = desc[4:68].split(b"\0")[0].decode("ascii", "replace")
                            build = desc[68:132].split(b"\0")[0].decode("ascii", "replace")
                            elf.ndk = f"{release} ({build})" if build else release
                    position = desc_at + ((descsz + 3) & ~3)

        for index in range(shnum):
            header = shoff + index * shentsize
            _, sh_type, _, _, sh_offset, sh_size, sh_link, _, _, sh_entsize = struct.unpack_from("<IIQQQQIIQQ", data, header)
            if sh_type != SHT_DYNSYM or not sh_entsize:
                continue
            strtab = struct.unpack_from("<Q", data, shoff + sh_link * shentsize + 24)[0]
            for at in range(sh_offset, sh_offset + sh_size, sh_entsize):
                st_name, _, _, st_shndx = struct.unpack_from("<IBBH", data, at)
                if not st_name:
                    continue
                (elf.undefined if st_shndx == SHN_UNDEF else elf.exported).add(text(strtab, st_name))
        return elf


def looked_up_names(path: Path, prefix: bytes) -> set[str]:
    """C identifiers with a prefix that appear as strings in a binary (names it resolves with dlsym)."""
    import re
    data = Path(path).read_bytes()
    pattern = re.compile(rb"(?<![A-Za-z0-9_])" + re.escape(prefix) + rb"[A-Za-z0-9_]+(?=\0)")
    return {match.group(0).decode("ascii") for match in pattern.finditer(data)}
