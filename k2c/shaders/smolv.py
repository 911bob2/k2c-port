# SPDX-License-Identifier: AGPL-3.0-or-later
"""SMOL-V: the compressed SPIR-V form Unity stores its Vulkan shader programs in.

Unity's Vulkan player only accepts SMOL-V (``libunity.so`` checks the ``SMOL`` magic before it
decodes a program and gives up otherwise), so translated programs are compiled to SPIR-V and
then encoded here. The format is Aras Pranckevicius' SMOL-V (https://github.com/aras-p/smol-v,
public domain / MIT); this module is a separate implementation of its encoding version 1, the
version Unity's own programs carry. :func:`decode` exists to check :func:`encode` and to read
Unity's programs: ``decode(encode(x)) == x`` for any SPIR-V module, and ``encode(decode(y)) ==
y`` for Unity's programs (``tests/unit/test_shader_smolv.py``).

The stream after a 24-byte header (``SMOL``, SMOL-V version << 24 | SPIR-V version, generator,
id bound, schema, decoded size in bytes) is one record per instruction:

* opcode and length in one varint: low 4 bits of the opcode, low 4 bits of the length, the
  rest of the opcode (12 bits), the rest of the length. Frequent opcodes are swapped with small
  unused ones (:data:`_SWAPS`) and the length leaves out words the opcode always has;
* the type id as a varint, the result id as a zigzag delta from the previous result id;
* ``OpDecorate`` and ``OpMemberDecorate``: the target as a zigzag delta from the previous
  decoration target. A run of ``OpMemberDecorate`` on one target is one record: the target, a
  count byte, then per instruction the member as a delta from the previous one, the decoration,
  its operand count when the decoration's is not fixed, and the operands (``Offset`` as a delta
  from the previous member's offset);
* the first N id operands (N per opcode) as zigzag deltas back from the result id;
* ``OpVectorShuffle`` with up to four components all < 4 as one swizzle byte
  (opcode 13, an unused SPIR-V opcode);
* the remaining operands as varints or as raw little-endian words, per opcode.
"""
from __future__ import annotations

import struct

SPIRV_MAGIC = 0x07230203
SMOLV_MAGIC = 0x534D4F4C           # "SMOL" read as a little-endian word
SMOLV_VERSION = 1                  # the encoding version Unity 6 decodes and its programs use
HEADER_BYTES = 24


class SmolvError(ValueError):
    pass


# SPIR-V opcodes the format treats specially.
OP_DECORATE, OP_MEMBER_DECORATE = 71, 72
OP_LOAD, OP_ACCESS_CHAIN, OP_VECTOR_SHUFFLE = 61, 65, 79
OP_VECTOR_SHUFFLE_COMPACT = 13     # not a SPIR-V opcode; SMOL-V's compact swizzle
DECORATION_OFFSET = 35

# Per opcode: (has result id, has type id, ids written as deltas from the result, rest as
# varints). Opcodes past the end of the table (extensions) have none of these.
_FLAGS = (
    "0000 1100 0000 0001 0000 0000 0000 0000 0001 1100 0000 1000 1101 1121 0001 0001 0001 0001 1100 "
    "1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 1001 "
    "1001 0001 1100 1100 1100 1100 1190 1101 1100 1100 1100 1100 1100 1190 1100 1100 1101 1100 0000 "
    "1190 1100 1101 1100 1111 0021 0000 0000 1101 1100 1100 1100 1100 1100 0001 0001 1000 0000 0000 "
    "1100 1111 1121 1121 1190 1111 1121 1110 1100 1100 1100 1121 1121 1131 1131 1121 1121 1131 1131 "
    "1121 1131 1131 1121 0031 1110 1110 1110 1120 1110 1120 1110 1110 1100 1110 1110 1110 1110 1110 "
    "1110 1110 1110 1110 1110 1110 1110 1110 1110 1111 1110 1100 1110 1110 1120 1120 1120 1120 1120 "
    "1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 "
    "1120 1100 1110 1110 1110 1110 1110 1110 1110 1120 1120 1120 1120 1120 1120 1120 1110 1130 1120 "
    "1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 1120 "
    "1120 1120 1100 1100 1120 1120 1120 1120 1120 1120 1110 1140 1130 1130 1110 1110 1100 1100 1100 "
    "1100 1100 1100 1100 1100 1100 1100 1100 1100 0000 0000 0000 0000 1100 1100 0030 0020 1100 1100 "
    "0000 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 0021 "
    "0011 1000 0010 0031 0000 0000 0000 0000 0000 0000 0000 1100 1100 0000 1100 1100 1100 1100 1100 "
    "1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 1100 0000 0000 1100 1100 1100 "
    "1100 1100 0000 0000 1100 1100 1100 1100 1100 1100 1100 1100 0000 0000 1100 1100 0000 0000 1100 "
    "1100 1121 1121 1131 1131 1121 1121 1131 1131 1121 1131 1131 1110 0000 1100 0000 1100 1100 1100 "
    "1100 1100 1100 1100 1100 1101 0021 1100 0001 0001 1111 1111 1111 1111 1111 1111 1111 1111 1111 "
    "1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 1111 "
    "1111 1111 1111 1111 1111 1111"
).split()
_OPS = [(f[0] == "1", f[1] == "1", int(f[2]), f[3] == "1") for f in _FLAGS]
_NONE = (False, False, 0, False)

# Frequent opcodes and the small (unused or rare) opcodes they swap with.
_SWAPS = {71: 0, 61: 1, 62: 2, 65: 3, 79: 4, 72: 7, 248: 8, 59: 9, 133: 10, 129: 11, 32: 14, 127: 15}
_SWAPS.update({small: big for big, small in list(_SWAPS.items())})
# Words left out of the encoded length, beyond the opcode word itself.
_LEN_BIAS = {OP_VECTOR_SHUFFLE: 4, OP_VECTOR_SHUFFLE_COMPACT: 4, OP_DECORATE: 2, OP_LOAD: 3, OP_ACCESS_CHAIN: 3}


def _op(opcode: int) -> tuple[bool, bool, int, bool]:
    return _OPS[opcode] if 0 <= opcode < len(_OPS) else _NONE


def _decoration_extra_words(decoration: int) -> int | None:
    """Operand count of a member decoration when the format assumes it, else None."""
    if decoration == 0 or 2 <= decoration <= 5:      # RelaxedPrecision, Block .. ColMajor
        return 0
    if 29 <= decoration <= 37:                        # Stream .. XfbStride (Offset among them)
        return 1
    return None


def _zig(value: int) -> int:
    value = _s32(value)
    return ((value << 1) ^ (value >> 31)) & 0xFFFFFFFF


def _unzig(value: int) -> int:
    return (value >> 1) ^ -(value & 1)


def _s32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


def _varint(out: bytearray, value: int) -> None:
    value &= 0xFFFFFFFF
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)


class _Bytes:
    def __init__(self, data: bytes, at: int):
        self.data, self.at = data, at

    def varint(self) -> int:
        value = shift = 0
        while True:
            if self.at >= len(self.data):
                raise SmolvError("SMOL-V data ends inside a value")
            byte = self.data[self.at]
            self.at += 1
            value |= (byte & 127) << shift
            shift += 7
            if not byte & 128:
                return value & 0xFFFFFFFF
            if shift > 35:
                raise SmolvError("SMOL-V varint longer than 5 bytes")

    def byte(self) -> int:
        if self.at >= len(self.data):
            raise SmolvError("SMOL-V data ends inside a value")
        self.at += 1
        return self.data[self.at - 1]

    def word(self) -> int:
        if self.at + 4 > len(self.data):
            raise SmolvError("SMOL-V data ends inside a word")
        self.at += 4
        return struct.unpack_from("<I", self.data, self.at - 4)[0]


def is_smolv(data: bytes) -> bool:
    return len(data) >= HEADER_BYTES and struct.unpack_from("<I", data)[0] == SMOLV_MAGIC


def decoded_size(data: bytes) -> int:
    if not is_smolv(data):
        raise SmolvError("not SMOL-V data (no SMOL magic)")
    return struct.unpack_from("<I", data, 20)[0]


def encode(spirv: bytes) -> bytes:
    """SMOL-V bytes for a SPIR-V module (debug instructions are kept)."""
    if len(spirv) % 4 or len(spirv) < 20:
        raise SmolvError("SPIR-V must be whole words and at least a 5-word header")
    words = struct.unpack(f"<{len(spirv) // 4}I", spirv)
    if words[0] != SPIRV_MAGIC:
        raise SmolvError("not SPIR-V (wrong magic)")
    if words[1] & 0xFF000000:
        raise SmolvError(f"unexpected SPIR-V version word {words[1]:#x}")
    out = bytearray(struct.pack("<6I", SMOLV_MAGIC, (SMOLV_VERSION << 24) | words[1], words[2], words[3],
                                words[4], len(spirv)))
    prev_result = prev_decorate = 0
    at = 5
    while at < len(words):
        length, opcode = words[at] >> 16, words[at] & 0xFFFF
        if length == 0 or at + length > len(words):
            raise SmolvError(f"instruction at word {at} has a bad length {length}")
        inst = words[at:at + length]
        has_result, has_type, deltas, varrest = _op(opcode)
        compact = opcode == OP_VECTOR_SHUFFLE and length <= 9 and all(c <= 3 for c in inst[5:])
        if compact:
            opcode = OP_VECTOR_SHUFFLE_COMPACT
        coded_len = length - 1 - _LEN_BIAS.get(opcode, 0)
        if coded_len < 0 or coded_len > 0xFFFF:
            raise SmolvError(f"opcode {opcode} at word {at} is shorter than the format allows")
        swapped = _SWAPS.get(opcode, opcode)
        _varint(out, ((coded_len >> 4) << 20) | ((swapped >> 4) << 8) | ((coded_len & 15) << 4) | (swapped & 15))
        i = 1
        if has_type:
            _varint(out, inst[i])
            i += 1
        if has_result:
            _varint(out, _zig(inst[i] - prev_result))
            prev_result = inst[i]
            i += 1
        if opcode in (OP_DECORATE, OP_MEMBER_DECORATE):
            _varint(out, _zig(inst[1] - prev_decorate))
            prev_decorate = inst[1]
            i += 1
        if opcode == OP_MEMBER_DECORATE:
            # The run of OpMemberDecorate on the same target goes out as one record.
            run, scan = [], at
            while scan < len(words) and len(run) < 255 and words[scan] & 0xFFFF == OP_MEMBER_DECORATE:
                n = words[scan] >> 16
                if n < 4 or scan + n > len(words):
                    raise SmolvError(f"OpMemberDecorate at word {scan} has a bad length {n}")
                if words[scan + 1] != inst[1]:
                    break
                run.append(words[scan:scan + n])
                scan += n
            out.append(len(run))
            prev_member = prev_offset = 0
            for member in run:
                _varint(out, member[2] - prev_member)
                prev_member = member[2]
                _varint(out, member[3])
                extra = _decoration_extra_words(member[3])
                if extra is None:
                    _varint(out, len(member) - 4)
                elif len(member) - 4 != extra:
                    raise SmolvError(f"member decoration {member[3]} with {len(member) - 4} operands")
                if member[3] == DECORATION_OFFSET:
                    _varint(out, member[4] - prev_offset)
                    prev_offset = member[4]
                else:
                    for value in member[4:]:
                        _varint(out, value)
            at = scan
            continue
        for _ in range(deltas):
            if i >= length:
                break
            _varint(out, _zig(prev_result - inst[i]))
            i += 1
        if compact:
            swizzle = 0
            for n, component in enumerate(inst[5:]):
                swizzle |= component << (6 - 2 * n)
            out.append(swizzle)
        elif varrest:
            for value in inst[i:]:
                _varint(out, value)
        else:
            out += struct.pack(f"<{length - i}I", *inst[i:])
        at += length
    return bytes(out)


def decode(data: bytes) -> bytes:
    """The SPIR-V module a SMOL-V stream stands for."""
    if not is_smolv(data):
        raise SmolvError("not SMOL-V data (no SMOL magic)")
    _, version, generator, bound, schema, size = struct.unpack_from("<6I", data)
    if version >> 24 != SMOLV_VERSION:
        raise SmolvError(f"SMOL-V encoding version {version >> 24}; only version {SMOLV_VERSION} is read")
    out = [SPIRV_MAGIC, version & 0xFFFFFF, generator, bound, schema]
    reader = _Bytes(data, HEADER_BYTES)
    prev_result = prev_decorate = 0
    while reader.at < len(data):
        packed = reader.varint()
        coded_len = ((packed >> 20) << 4) | ((packed >> 4) & 15)
        opcode = _SWAPS.get(((packed >> 4) & 0xFFF0) | (packed & 15), ((packed >> 4) & 0xFFF0) | (packed & 15))
        length = coded_len + 1 + _LEN_BIAS.get(opcode, 0)
        compact = opcode == OP_VECTOR_SHUFFLE_COMPACT
        if compact:
            opcode = OP_VECTOR_SHUFFLE
        has_result, has_type, deltas, varrest = _op(opcode)
        out.append((length << 16) | opcode)
        i = 1
        if has_type:
            out.append(reader.varint())
            i += 1
        if has_result:
            prev_result = (prev_result + _unzig(reader.varint())) & 0xFFFFFFFF
            out.append(prev_result)
            i += 1
        if opcode in (OP_DECORATE, OP_MEMBER_DECORATE):
            prev_decorate = (prev_decorate + _unzig(reader.varint())) & 0xFFFFFFFF
            out.append(prev_decorate)
            i += 1
        if opcode == OP_MEMBER_DECORATE:
            prev_member = prev_offset = 0
            for n in range(reader.byte()):
                prev_member = (prev_member + reader.varint()) & 0xFFFFFFFF
                decoration = reader.varint()
                extra = _decoration_extra_words(decoration)
                member_len = 4 + (reader.varint() if extra is None else extra)
                if n:
                    out += [(member_len << 16) | OP_MEMBER_DECORATE, prev_decorate]
                elif member_len != length:
                    raise SmolvError("first OpMemberDecorate of a run disagrees with its length")
                out += [prev_member, decoration]
                if decoration == DECORATION_OFFSET:
                    prev_offset = (prev_offset + reader.varint()) & 0xFFFFFFFF
                    out.append(prev_offset)
                else:
                    out += [reader.varint() for _ in range(member_len - 4)]
            continue
        for _ in range(deltas):
            if i >= length:
                break
            out.append((prev_result - _unzig(reader.varint())) & 0xFFFFFFFF)
            i += 1
        if compact:
            swizzle = reader.byte()
            out += [(swizzle >> (6 - 2 * n)) & 3 for n in range(length - 5)]
        elif varrest:
            out += [reader.varint() for _ in range(length - i)]
        else:
            out += [reader.word() for _ in range(length - i)]
    result = struct.pack(f"<{len(out)}I", *out)
    if len(result) != size:
        raise SmolvError(f"decoded {len(result)} bytes, the header says {size}")
    return result
