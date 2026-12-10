# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Derived from portmaster-unity (https://github.com/wild1walker/portmaster-unity),
# setup-rs/crates/shaderx/src/bindings.rs (gl_bindings, gl_globals_layout), MIT licence;
# see k2c/shaders/NOTICE.md. Rewritten in Python for Unity 6000.x only.
"""The parameter entry Unity's GL compiler gives a GL program, made from the program's text.

Unity's GLES3 programs carry, in their parameter entry, a description of the uniforms they
declare (Unity's GL backend lays out a ``$Globals`` constant buffer for the loose uniforms and
sets them by name), their uniform blocks and their textures. From 2022.1 the rules are:

* one constant buffer named ``""`` (empty) first;
* one ``$Globals`` for all stages: each stage's loose uniforms are laid out on their own from
  offset 0 (stages taken fragment first, then vertex), a later stage's member whose offset is
  already taken is not listed; members are listed vectors first, then matrices (names without
  HLSLcc's ``hlslcc_mtx4x4`` prefix), each with its offset; alignment 4 / 8 / 16 / 16 for 1 - 4
  components, 16 for arrays and matrices; arrays packed by element size;
* uniform blocks after it, in reverse order of first appearance, each with a binding;
* bindings: the textures (each name once, ``hlslcc_zcmp<name>`` counted as ``<name>``, index and
  sampler index the texture unit, then ``dimension << 1 | multisampled``), ``$Globals`` (kind 1,
  index 0), then the blocks.

``tests/integration/test_shader_oracle.py`` checks this against the GLES3 programs in the Unity
6000.3 editor's resource files: the entry made from Unity's own program text equals Unity's own
parameter entry for all but a few programs (a scriptable-pipeline shader whose uniform blocks
Unity orders differently, and programs with storage buffers or instancing arrays, which raise
:class:`ParamsError`).
"""
from __future__ import annotations

import re

from .blob import KIND_CBUFFER, KIND_TEXTURE, Binding, ConstantBuffer, Param, Parameters

_PREC = r"(?:(?:highp|mediump|lowp)\s+)?"
_LOOSE = re.compile(rf"^uniform\s+{_PREC}(\w+)\s+(\w+)(?:\[(\d+)\])?\s*;", re.M)
_TEX = re.compile(rf"^(?:UNITY_LOCATION\((\d+)\)\s*)?uniform\s+{_PREC}(\w*sampler\w+)\s+(\w+)\s*;", re.M)
_BLOCK = re.compile(r"^(?:UNITY_BINDING\((\d+)\)\s*)?(?:layout\([^)]*\)\s*)?uniform\s+(\w+)\s*\{(.*?)^\s*"
                    r"(?:#endif\s*\n\s*)?(?:#if HLSLCC_ENABLE_UNIFORM_BUFFERS\s*\n)?\s*\}[^;]*;", re.M | re.S)
_MEMBER = re.compile(rf"^\s*(?:UNITY_UNIFORM\s+)?{_PREC}(\w+)\s+(\w+)(?:\[(\w+)\])?\s*;", re.M)
_MATRIX = re.compile(r"^hlslcc_mtx(\d)x(\d)(\w+)$")

_TYPES = {"float": (0, 1), "int": (5, 1), "uint": (5, 1), "bool": (5, 1)}
for _n in (2, 3, 4):
    _TYPES[f"vec{_n}"] = (0, _n)
    for _p in "iub":
        _TYPES[f"{_p}vec{_n}"] = (5, _n)
_DIMS = {"2D": 2, "2DShadow": 2, "2DMS": 2, "3D": 3, "Cube": 4, "CubeShadow": 4, "2DArray": 5,
         "2DArrayShadow": 5, "2DMSArray": 5, "CubeArray": 6}
_STAGE_ORDER = ("FRAGMENT", "HULL", "DOMAIN", "GEOMETRY", "VERTEX")


class ParamsError(ValueError):
    pass


def _param(gltype: str, name: str, count: str | None) -> Param:
    match = _MATRIX.match(name)
    if match:
        rows, cols = int(match.group(1)), int(match.group(2))
        n = (int(count) if count else 1) // cols
        return Param(match.group(3), 0, rows, cols, 1, n if n > 1 else 0, 0)
    if gltype not in _TYPES:
        raise ParamsError(f"uniform {name} of type {gltype}")
    kind, cols = _TYPES[gltype]
    return Param(name, kind, 1, cols, 0, int(count) if count else 0, 0)


def _size(p: Param) -> int:
    return 16 * p.rows * max(p.array, 1) if p.is_matrix else p.cols * 4 * max(p.array, 1)


def layout(params: list[Param]) -> int:
    """Give each member its offset (Unity 2020.1+ GL rules); returns the buffer size."""
    offset = 0
    for p in params:
        align = 16 if (p.is_matrix or p.array) else {1: 4, 2: 8}.get(p.cols, 16)
        offset = (offset + align - 1) & ~(align - 1)
        p.offset = offset
        offset += _size(p)
    return offset


def _vectors_then_matrices(params: list[Param]) -> list[Param]:
    return [p for p in params if not p.is_matrix] + [p for p in params if p.is_matrix]


def stages(code: str) -> dict[str, str]:
    """{stage: text} of a GL program: the text inside each top-level `#ifdef <STAGE>`."""
    out, current, depth, lines = {}, None, 0, []
    for line in code.split("\n"):
        word = line.strip()
        if current is None:
            match = re.match(r"#ifdef (VERTEX|FRAGMENT|HULL|DOMAIN|GEOMETRY)\s*$", word)
            if match:
                current, depth, lines = match.group(1), 0, []
            continue
        if word.startswith("#if"):
            depth += 1
        elif word.startswith("#endif"):
            if depth == 0:
                out[current] = "\n".join(lines) + "\n"
                current = None
                continue
            depth -= 1
        lines.append(line)
    return out


def _declarations(src: str):
    items, spans = [], []
    for m in _BLOCK.finditer(src):
        members = []
        for mm in _MEMBER.finditer(m.group(3)):
            if mm.group(3) and not mm.group(3).isdigit():
                raise ParamsError(f"uniform block {m.group(2)}: array size {mm.group(3)} (instancing data)")
            members.append(_param(mm.group(1), mm.group(2), mm.group(3)))
        items.append((m.start(), "block", (m.group(2), int(m.group(1) or 0), members)))
        spans.append((m.start(), m.end()))
    for m in _LOOSE.finditer(src):
        if "sampler" in m.group(1) or any(a <= m.start() < b for a, b in spans):
            continue
        items.append((m.start(), "loose", _param(m.group(1), m.group(2), m.group(3))))
    for m in _TEX.finditer(src):
        kind = re.sub(r"^[iu]?sampler", "", m.group(2))
        if kind not in _DIMS:
            raise ParamsError(f"texture {m.group(3)} of type {m.group(2)}")
        items.append((m.start(), "texture", (m.group(3), int(m.group(1) or 0), _DIMS[kind], "MS" in kind)))
    if re.search(r"^\s*(?:layout\([^)]*\)\s*)?(?:(?:readonly|writeonly|coherent|restrict)\s+)*buffer\s", src, re.M):
        raise ParamsError("storage buffer")
    if re.search(r"^struct\s", src, re.M):
        raise ParamsError("struct uniforms (instancing data)")
    items.sort(key=lambda item: item[0])
    return [(kind, value) for _, kind, value in items]


def gl_parameters(code: str) -> Parameters:
    """The parameter entry data Unity 6000.x gives the GL program ``code``."""
    by_stage = stages(code)
    cbuffers = [ConstantBuffer("", 0)]
    merged: ConstantBuffer | None = None
    textures: list[Binding] = []
    blocks: list[tuple[ConstantBuffer, Binding]] = []
    seen_textures, seen_blocks = set(), set()
    for stage in _STAGE_ORDER:
        if stage not in by_stage:
            continue
        items = _declarations(by_stage[stage])
        loose = [value for kind, value in items if kind == "loose"]
        done_loose = False
        for kind, value in items:
            if kind == "loose":
                if done_loose:
                    continue
                done_loose = True
                size = layout(loose)
                if merged is None:
                    merged = ConstantBuffer("$Globals", size, sorted(loose, key=lambda p: p.offset))
                else:
                    taken = {p.offset for p in merged.params}
                    merged.params = sorted(merged.params + [p for p in loose if p.offset not in taken],
                                           key=lambda p: p.offset)
            elif kind == "block":
                name, binding, members = value
                if name in seen_blocks:
                    continue
                seen_blocks.add(name)
                size = layout(members)
                members = [p for p in members if not p.name.startswith("Xhlslcc_UnusedX")]
                blocks.append((ConstantBuffer(name, size, _vectors_then_matrices(members)),
                               Binding(name, KIND_CBUFFER, binding, [0])))
            else:
                name, unit, dim, multisampled = value
                if name.startswith("hlslcc_zcmp"):
                    name = name[len("hlslcc_zcmp"):]
                if name not in seen_textures:
                    seen_textures.add(name)
                    textures.append(Binding(name, KIND_TEXTURE, unit, [unit, dim << 1 | int(multisampled)]))
    bindings = list(textures)
    if merged is not None:
        merged.params = _vectors_then_matrices(merged.params)
        cbuffers.append(merged)
        bindings.append(Binding("$Globals", KIND_CBUFFER, 0, [0]))
    for cb, binding in reversed(blocks):
        cbuffers.append(cb)
        bindings.append(binding)
    return Parameters(cbuffers, bindings)
