# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vulkan programs (shader platform 18) from the translated stages, the way Unity 6000.3 stores them.

The layout was read from the Vulkan programs in the Unity 6000.3 editor's and Android player's
resource files (``unity default resources``, ``unity editor resources``): 232 distinct programs,
every one of which this description fits (``tests/integration/test_shader_vulkan.py``). See
docs/port/shaders.md, "Vulkan programs".

A program entry (GPU program type 25) holds both stages, like a GLES3 one, listed under
``progVertex``; ``stageCounts`` is 1. Its code is a 176-byte header and the stages' SPIR-V,
each SMOL-V encoded (:mod:`k2c.shaders.smolv`; the player decodes nothing else):

=========  ===================================================================================
offset     content
=========  ===================================================================================
0          flags: ``0x02000020``, ``| 0x40`` no separate sampler objects (OpTypeSampler) in
           either stage, ``| 0x10`` the vertex stage writes the layer (gl_Layer),
           ``| 0x01`` the fragment stage discards, ``| 0x02`` it writes the depth
4 + 8 s    (offset, size) of stage s's SMOL-V in the code, s = 0 vertex, 1 fragment, 2 - 5
           unused (zero); the fragment stage's data comes first, at offset 176
52 - 75    zero
76         the fragment stage's colour outputs, bit n for Location n (1 in all of Unity's
           resource programs, which write one target); the player writes only the render
           targets named here
80 + 16 s  a 128-bit hash of stage s (any value that tells programs apart; the player's own
           hash function is not known)
=========  ===================================================================================

The stages follow Unity's Vulkan conventions, which are Metal's (the programs are translated
from Metal, so nothing of :mod:`k2c.shaders.conventions` applies) plus one line: the vertex
stage negates ``gl_Position.y`` at its end (Vulkan's clip space points y down). Resources:

* textures: combined image samplers in descriptor set 0, bindings from 0;
* each stage's uniforms: one uniform block per stage in set 1 (std140, members at explicit
  offsets), named ``VGlobals<n>`` / ``PGlobals<n>`` in the parameter entry, n a number shared by
  the two blocks of a program; Unity's own programs fold the engine's named constant buffers
  (``UnityPerDraw`` ...) into these blocks too, and the player sets members by name;
* vertex inputs at the Metal attribute index as location (the program entry's channel list is
  the Metal vertex entry's: (channel, 13 + location));
* binding index in the parameter entry: ``stages << 24 | set << 16 | binding``, stages 4 for
  the vertex stage, 8 for the fragment stage, 12 for both; textures ``[-1, dimension << 1 |
  multisampled]`` (-1: no separate sampler), constant buffers ``[0]``.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import smolv, validate
from .blob import KIND_CBUFFER, KIND_TEXTURE, Binding, ConstantBuffer, Param, Parameters
from .glsl import (_HELPERS, _SHADOW_SAMPLERS, _TEXTURE_SAMPLERS, LinkError, Stage, TranslationError,
                   _interp, _uniform_order, match_varyings, vertex_units)
from .glparams import _DIMS, _MATRIX

GPU_VULKAN = 25
HEADER_SIZE = 176
HEADER_VERSION = 0x02000000
FLAG_ALWAYS, FLAG_NO_SAMPLERS, FLAG_LAYER, FLAG_DISCARD, FLAG_DEPTH = 0x20, 0x40, 0x10, 0x01, 0x02
SET_TEXTURES, SET_BUFFERS = 0, 1
STAGE_BITS = {"vertex": 4, "fragment": 8}
STAGE_SLOT = {"vertex": 0, "fragment": 1}
CHANNEL_LOCATION_BASE = 13


class VulkanError(TranslationError):
    pass


@dataclass
class VulkanProgram:
    vertex: str            # GLSL 4.50 for glslang, one text per stage
    fragment: str
    params: Parameters


# -- GLSL -------------------------------------------------------------------------------------

def _std140(ty, array: int | None) -> tuple[int, int]:
    """(alignment, size) of a uniform block member."""
    if ty.cols:
        raise VulkanError(f"matrix uniform of type {ty.glsl()} (HLSLcc writes matrices as vec4 arrays)")
    if array:
        return 16, 16 * array
    return {1: 4, 2: 8}.get(ty.n, 16), 4 * ty.n


_PARAM_TYPE = {"float": 0, "int": 1, "uint": 1, "bool": 1}


def _block(stage: Stage, name: str, binding: int) -> tuple[list[str], ConstantBuffer | None]:
    uniforms = _uniform_order(stage)
    if not uniforms:
        return [], None
    members, params, offset = [], [], 0
    for u in uniforms:
        align, size = _std140(u.ty, u.array)
        offset = (offset + align - 1) & ~(align - 1)
        members.append(f"    layout(offset = {offset}) {u.ty.glsl()} {u.name}{f'[{u.array}]' if u.array else ''};")
        match = _MATRIX.match(u.name)
        if match:
            rows, cols = int(match.group(1)), int(match.group(2))
            count = (u.array or 1) // cols
            params.append(Param(match.group(3), 0, rows, cols, 1, count if count > 1 else 0, offset))
        else:
            params.append(Param(u.name, _PARAM_TYPE[u.ty.base], 1, u.ty.n, 0, u.array or 0, offset))
        offset += size
    size = (offset + 15) & ~15
    lines = [f"layout(set = {SET_BUFFERS}, binding = {binding}, std140) uniform {name} {{"] + members + ["};"]
    return lines, ConstantBuffer(name, size, sorted(params, key=lambda p: p.name))


def _texture_lines(stage: Stage, bindings: dict[str, int]) -> list[str]:
    lines = []
    for t in sorted(stage.textures.values(), key=lambda t: bindings[t.name]):
        prefix = {"float": "", "int": "i", "uint": "u"}[t.sample]
        layout = f"layout(set = {SET_TEXTURES}, binding = {bindings[t.name]})"
        if t.compared and t.plain:
            raise VulkanError(f"texture {t.name} is sampled both with and without a depth comparison "
                              f"(one combined image sampler cannot do both)")
        if t.compared:
            if prefix:
                raise VulkanError(f"compared depth texture {t.name} of {t.sample}")
            lines.append(f"{layout} uniform highp {_SHADOW_SAMPLERS[t.kind]} hlslcc_zcmp{t.name};")
        else:
            lines.append(f"{layout} uniform highp {prefix}{_TEXTURE_SAMPLERS[t.kind]} {t.name};")
    return lines


def _texture_dimension(stage: Stage, name: str) -> int:
    t = stage.textures[name]
    sampler = (_SHADOW_SAMPLERS if t.compared else _TEXTURE_SAMPLERS)[t.kind]
    kind = sampler.replace("sampler", "")
    return _DIMS[kind] << 1 | int("MS" in kind)


def _body(stage: Stage, fill: list[str], flip_y: bool) -> list[str]:
    out = ["void xlat_main()", "{"]
    out += ["    " + line for line in fill]
    out += stage.body
    out += ["}", "", "void main()", "{", "    xlat_main();"]
    if flip_y:
        out.append("    gl_Position.y = -gl_Position.y;")
    out.append("}")
    return [line.replace("gl_VertexID", "gl_VertexIndex").replace("gl_InstanceID", "gl_InstanceIndex")
            for line in out]


def write_program(vertex: Stage, fragment: Stage) -> tuple[VulkanProgram, dict]:
    """The two stages' GLSL for glslang and the program's parameter entry.

    Returns the program and the varying sizes the stages must be translated with again, as
    :func:`k2c.shaders.glsl.link` does (empty when they agree).
    """
    io = match_varyings(vertex, fragment)
    if io.resize:
        return None, io.resize
    # Textures: the fragment stage's in Metal index order, then the vertex stage's own.
    tex_binding: dict[str, int] = {}
    for name, _ in sorted(fragment.textures.items(), key=lambda item: item[1].unit):
        tex_binding[name] = len(tex_binding)
    units = vertex_units(vertex, fragment)
    for name in sorted(vertex.textures, key=lambda n: units[n]):
        if name not in tex_binding:
            tex_binding[name] = len(tex_binding)
    # Constant buffers: PGlobals before VGlobals, as in Unity's own programs.
    has = {"fragment": bool(fragment.uniforms), "vertex": bool(vertex.uniforms)}
    buf_binding = {}
    for kind in ("fragment", "vertex"):
        if has[kind]:
            buf_binding[kind] = len(buf_binding)

    locations = {name: i for i, name in enumerate(io.vertex)}
    texts, blocks = {}, {}
    for kind, stage in (("vertex", vertex), ("fragment", fragment)):
        prefix = "VGlobals" if kind == "vertex" else "PGlobals"
        lines = ["#version 450", ""]
        block_lines, cb = _block(stage, prefix, buf_binding.get(kind, 0))
        lines += block_lines
        blocks[kind] = cb
        lines += _texture_lines(stage, tex_binding)
        if kind == "vertex":
            for name, v in stage.inputs.items():
                if v.location is None:
                    raise VulkanError(f"vertex input {name} without an attribute index")
                lines.append(f"layout(location = {v.location}) in highp {v.ty.glsl()} in_{name};")
            for name, v in io.vertex.items():
                if name in io.unread:
                    lines.append(f"highp {v.ty.glsl()} vs_{name};")
                else:
                    lines.append(f"layout(location = {locations[name]}) {_interp(v)}out highp {v.ty.glsl()} vs_{name};")
        else:
            for name, v in io.fragment.items():
                lines.append(f"layout(location = {locations[name]}) {_interp(v)}in highp {v.ty.glsl()} vs_{name};")
            for location, (name, ty) in sorted(stage.outputs.items()):
                lines.append(f"layout(location = {location}) out highp {ty.glsl()} {name};")
        lines += stage.constants
        for helper in stage.helpers:
            lines.append(_HELPERS[helper].format().rstrip("\n"))
        lines += _body(stage, io.fill if kind == "vertex" else [], kind == "vertex")
        texts[kind] = "\n".join(lines) + "\n"

    # The parameter entry: textures, then constant buffers.
    suffix = str(zlib.crc32((texts["vertex"] + texts["fragment"]).encode()) & 0x7FFFFFFF)
    cbuffers = [ConstantBuffer("", 0)]
    bindings = []
    for name, binding in tex_binding.items():
        stages = (STAGE_BITS["vertex"] if name in vertex.textures else 0) | \
                 (STAGE_BITS["fragment"] if name in fragment.textures else 0)
        owner = fragment if name in fragment.textures else vertex
        bindings.append(Binding(name, KIND_TEXTURE, stages << 24 | SET_TEXTURES << 16 | binding,
                                [-1, _texture_dimension(owner, name)]))
    for kind in ("fragment", "vertex"):
        cb = blocks[kind]
        if cb is None:
            continue
        cb.name += suffix
        cbuffers.append(cb)
        bindings.append(Binding(cb.name, KIND_CBUFFER,
                                STAGE_BITS[kind] << 24 | SET_BUFFERS << 16 | buf_binding[kind], [0]))
    return VulkanProgram(texts["vertex"], texts["fragment"], Parameters(cbuffers, bindings)), {}


# -- SPIR-V -----------------------------------------------------------------------------------

def find_compiler() -> Path | None:
    """glslangValidator (see :func:`k2c.shaders.validate.find_glslang`), else the NDK's glslc."""
    found = validate.find_glslang()
    if found:
        return found
    for name in ("glslc",):
        on_path = shutil.which(name)
        if on_path:
            return Path(on_path)
    roots = [os.environ.get(v) for v in ("ANDROID_NDK_ROOT", "ANDROID_NDK_HOME")]
    sdks = [os.environ.get(v) for v in ("ANDROID_SDK_ROOT", "ANDROID_HOME")]
    if os.environ.get("LOCALAPPDATA"):
        sdks.append(str(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"))
    sdks += [str(Path.home() / "Android" / "Sdk"), str(Path.home() / "Library" / "Android" / "sdk")]
    for sdk in filter(None, sdks):
        ndk_dir = Path(sdk) / "ndk"
        if ndk_dir.is_dir():
            roots += [str(p) for p in sorted(ndk_dir.iterdir(), reverse=True)]
    for root in filter(None, roots):
        for exe in sorted(Path(root).glob("shader-tools/*/glslc*")):
            if exe.stem == "glslc":
                return exe
    return None


class CompileError(VulkanError):
    pass


def compile_stage(text: str, kind: str, compiler: Path) -> bytes:
    """SPIR-V 1.0 for Vulkan 1.0 of one stage's GLSL."""
    ext = {"vertex": "vert", "fragment": "frag"}[kind]
    with tempfile.TemporaryDirectory(prefix="k2c-spv-") as tmp:
        src, out = Path(tmp) / f"stage.{ext}", Path(tmp) / "stage.spv"
        src.write_text(text, encoding="utf-8")
        if compiler.stem.lower().startswith("glslc"):
            cmd = [str(compiler), "--target-env=vulkan1.0", "-O", "-o", str(out), str(src)]
        else:
            cmd = [str(compiler), "-V", "--target-env", "vulkan1.0", "-o", str(out), str(src)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode or not out.is_file():
            message = (proc.stdout + proc.stderr).strip().splitlines()
            errors = [line for line in message if "ERROR" in line or "error" in line] or message
            raise CompileError(f"{kind} stage does not compile for Vulkan: {'; '.join(errors[:3])}")
        return out.read_bytes()


def compile_programs(programs: list[VulkanProgram], compiler: Path, threads: int = 8) -> list[tuple[bytes, bytes] | Exception]:
    def one(program: VulkanProgram):
        try:
            return compile_stage(program.vertex, "vertex", compiler), compile_stage(program.fragment, "fragment", compiler)
        except CompileError as error:
            return error
    with ThreadPoolExecutor(threads) as pool:
        return list(pool.map(one, programs))


# -- program code -----------------------------------------------------------------------------

def _scan(spirv: bytes) -> tuple[set[int], set[int]]:
    """(opcodes, built-ins decorated) of a SPIR-V module."""
    words = struct.unpack(f"<{len(spirv) // 4}I", spirv)
    ops, builtins, at = set(), set(), 5
    while at < len(words):
        length, op = words[at] >> 16, words[at] & 0xFFFF
        ops.add(op)
        if op == 71 and words[at + 2] == 11:
            builtins.add(words[at + 3])
        elif op == 72 and words[at + 3] == 11:
            builtins.add(words[at + 4])
        at += max(length, 1)
    return ops, builtins


OP_TYPE_SAMPLER, OP_KILL, OP_DEMOTE = 26, 252, 5380
BUILTIN_LAYER, BUILTIN_FRAG_DEPTH = 9, 22


def header_flags(vertex_spirv: bytes, fragment_spirv: bytes) -> int:
    vops, vbuiltins = _scan(vertex_spirv)
    fops, fbuiltins = _scan(fragment_spirv)
    flags = HEADER_VERSION | FLAG_ALWAYS
    if OP_TYPE_SAMPLER not in vops | fops:
        flags |= FLAG_NO_SAMPLERS
    if BUILTIN_LAYER in vbuiltins:
        flags |= FLAG_LAYER
    if OP_KILL in fops or OP_DEMOTE in fops:
        flags |= FLAG_DISCARD
    if BUILTIN_FRAG_DEPTH in fbuiltins:
        flags |= FLAG_DEPTH
    return flags


def output_mask(fragment_spirv: bytes) -> int:
    """Bit n set for each colour output at Location n the fragment stage declares.

    Unity's player enables writes only to the render targets this mask names (word 76 of the
    header): with 1, a second target is never written.
    """
    words = struct.unpack(f"<{len(fragment_spirv) // 4}I", fragment_spirv)
    locations, outputs, at = {}, set(), 5
    while at < len(words):
        length, op = words[at] >> 16, words[at] & 0xFFFF
        if op == 71 and words[at + 2] == 30:                  # OpDecorate %id Location n
            locations[words[at + 1]] = words[at + 3]
        elif op == 59 and words[at + 3] == 3:                 # OpVariable %type %id Output
            outputs.add(words[at + 2])
        at += max(length, 1)
    mask = 0
    for variable in outputs:
        if variable in locations:
            mask |= 1 << locations[variable]
    return mask


def program_code(vertex_spirv: bytes, fragment_spirv: bytes) -> bytes:
    """A program entry's code: the header and both stages SMOL-V encoded."""
    vs, fs = smolv.encode(vertex_spirv), smolv.encode(fragment_spirv)
    head = bytearray(HEADER_SIZE)
    struct.pack_into("<I", head, 0, header_flags(vertex_spirv, fragment_spirv))
    struct.pack_into("<II", head, 4 + 8 * STAGE_SLOT["fragment"], HEADER_SIZE, len(fs))
    struct.pack_into("<II", head, 4 + 8 * STAGE_SLOT["vertex"], HEADER_SIZE + len(fs), len(vs))
    struct.pack_into("<I", head, 76, output_mask(fragment_spirv))
    head[80:96] = hashlib.sha256(vs).digest()[:16]
    head[96:112] = hashlib.sha256(fs).digest()[:16]
    return bytes(head) + fs + vs


def stages_of(code: bytes) -> dict[str, bytes]:
    """{"vertex": SMOL-V, "fragment": SMOL-V} of a Vulkan program entry's code."""
    if len(code) < HEADER_SIZE:
        raise VulkanError("Vulkan program shorter than its header")
    out = {}
    for kind, slot in STAGE_SLOT.items():
        offset, size = struct.unpack_from("<II", code, 4 + 8 * slot)
        if size:
            if offset + size > len(code):
                raise VulkanError(f"{kind} stage lies outside the program")
            out[kind] = code[offset:offset + size]
    return out


__all__ = ["GPU_VULKAN", "VulkanProgram", "VulkanError", "CompileError", "write_program", "find_compiler",
           "compile_stage", "compile_programs", "program_code", "header_flags", "stages_of", "LinkError"]
