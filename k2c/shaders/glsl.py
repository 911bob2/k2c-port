# SPDX-License-Identifier: AGPL-3.0-or-later
"""GLSL ES 3.00 from HLSLcc's Metal Shading Language, in the form Unity's GLES3 backend uses.

``translate_stage`` turns one parsed Metal stage (``k2c.shaders.msl``) into a GLSL ES stage;
``link`` pairs a vertex and a fragment stage into one GL program text, the way Unity 6000.3
stores a GLES3 program (both stages in one text, each between ``#ifdef VERTEX`` /
``#ifdef FRAGMENT`` and ``#endif``, each with its own ``#version 300 es``).

What Unity's GL compile does and this module repeats (checked against the GLES3 programs in the
Unity 6000.3 editor's resource files, see docs/port/shaders.md):

* every constant buffer member a stage reads is a plain ``uniform`` (Unity's built-in CG
  includes declare no constant buffers on GL: ``CBUFFER_START`` is empty there), named as in the
  MSL struct; matrices stay HLSLcc's ``hlslcc_mtx4x4<name>`` vec4 arrays; the members of the
  engine's named buffers come before the shader's own ``$Globals`` (``VGlobals`` / ``FGlobals``);
* vertex inputs are ``in_<semantic>``, varyings ``vs_<semantic>``, fragment outputs
  ``SV_Target<n>`` at location n, the clip position ``gl_Position``;
* each texture is one sampler uniform named as the texture, declared
  ``UNITY_LOCATION(<unit>)`` with the Metal texture index as its unit (a vertex texture whose
  index a different fragment texture has moves to a free unit, see :func:`vertex_units`); a depth texture that is
  compared is a shadow sampler named ``hlslcc_zcmp<name>``; Metal's separate sampler objects
  disappear (GL samples with the texture's own sampler state);
* Unity's macro block (``HLSLCC_ENABLE_UNIFORM_BUFFERS``, ``UNITY_SUPPORTS_UNIFORM_LOCATION``)
  at the top of a stage that declares uniforms.

Precision: everything is highp (the Metal text has lost HLSL's half/fixed distinction, and the
desktop build computed in 32-bit floats), which is always correct and on current GPUs cheap.

Anything that has no exact GLSL ES 3.00 equivalent raises :class:`TranslationError`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import msl
from .msl import (Assign, Binary, Block, Call, Case, Construct, Decl, DoWhile, ExprStmt, Field, For, If,
                  Index, InitList, Jump, Method, Name, Num, Postfix, Return, Switch, Ternary, Unary, While)


class TranslationError(ValueError):
    pass


# -- types -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Ty:
    base: str               # float / int / uint / bool / void / struct / texture / sampler
    n: int = 1              # vector size (rows of a matrix)
    cols: int = 0           # matrix columns, 0 for scalars and vectors
    name: str = ""          # struct name, texture kind

    @property
    def numeric(self) -> bool:
        return self.base in ("float", "int", "uint", "bool")

    @property
    def is_vector(self) -> bool:
        return self.numeric and self.cols == 0 and self.n > 1

    def scalar(self) -> "Ty":
        return Ty(self.base)

    def resized(self, n: int) -> "Ty":
        return Ty(self.base, n)

    def with_base(self, base: str) -> "Ty":
        return Ty(base, self.n, self.cols)

    def glsl(self) -> str:
        if self.base == "struct":
            return self.name
        if self.base == "void":
            return "void"
        if self.cols:
            if self.base != "float":
                raise TranslationError(f"{self.base} matrices have no GLSL ES type")
            return f"mat{self.cols}" if self.cols == self.n else f"mat{self.cols}x{self.n}"
        if self.n == 1:
            return self.base
        return {"float": "vec", "int": "ivec", "uint": "uvec", "bool": "bvec"}[self.base] + str(self.n)


FLOAT, INT, UINT, BOOL, VOID = Ty("float"), Ty("int"), Ty("uint"), Ty("bool"), Ty("void")

_SCALAR_BASE = {"float": "float", "half": "float", "int": "int", "short": "int", "char": "int",
                "int32_t": "int", "int16_t": "int", "uint": "uint", "ushort": "uint", "uchar": "uint",
                "uint32_t": "uint", "uint16_t": "uint", "bool": "bool", "void": "void"}
_VECTOR = re.compile(r"(float|half|int|uint|short|ushort|bool|char|uchar)([234])(?:x([234]))?$")


def metal_type(tname: msl.TypeName, structs) -> Ty:
    name = tname.name
    if name in _SCALAR_BASE:
        return Ty(_SCALAR_BASE[name])
    match = _VECTOR.match(name)
    if match:
        base = _SCALAR_BASE[match.group(1)]
        if match.group(3):          # floatCxR: C columns of R rows
            return Ty(base, int(match.group(3)), int(match.group(2)))
        return Ty(base, int(match.group(2)))
    if name == "vec" and len(tname.args) == 2 and tname.args[1].isdigit():
        return Ty(_SCALAR_BASE[tname.args[0]], int(tname.args[1]))
    if name in structs:
        return Ty("struct", name=name)
    if name in msl.TEXTURE_TYPES:
        return Ty("texture", name=name)
    if name == "sampler":
        return Ty("sampler")
    raise TranslationError(f"type {tname} is not supported")


# GLSL operator precedence (higher binds tighter)
_PREC = {"||": 3, "^^": 4, "&&": 5, "|": 6, "^": 7, "&": 8, "==": 9, "!=": 9, "<": 10, ">": 10,
         "<=": 10, ">=": 10, "<<": 11, ">>": 11, "+": 12, "-": 12, "*": 13, "/": 13, "%": 13}
P_PRIMARY, P_UNARY, P_TERNARY, P_ASSIGN = 17, 15, 2, 1


@dataclass
class E:
    code: str
    ty: Ty
    prec: int = P_PRIMARY
    pure: bool = True
    array: int | None = None            # array length when the expression is a whole array

    def at(self, prec: int) -> str:
        return self.code if self.prec >= prec else f"({self.code})"


def _rank(base: str) -> int:
    return {"bool": 0, "int": 1, "uint": 2, "float": 3}[base]


def common_base(*bases: str) -> str:
    """C++'s usual arithmetic conversions on Metal's scalar kinds (bool promotes to int)."""
    best = max(bases, key=_rank)
    return "int" if best == "bool" else best


def convert(e: E, ty: Ty) -> E:
    """``e`` as type ``ty`` (base and size). A scalar widens to a vector by construction."""
    if e.ty == ty:
        return e
    if not (e.ty.numeric and ty.numeric):
        raise TranslationError(f"cannot convert {e.ty.glsl()} to {ty.glsl()}")
    if e.ty.cols or ty.cols:
        raise TranslationError(f"cannot convert {e.ty.glsl()} to {ty.glsl()}")
    if e.ty.n != 1 and e.ty.n != ty.n:
        if e.ty.n > ty.n:
            return convert(E(f"{e.at(P_PRIMARY)}.{'xyzw'[:ty.n]}", e.ty.resized(ty.n), P_PRIMARY, e.pure), ty)
        raise TranslationError(f"cannot widen {e.ty.glsl()} to {ty.glsl()}")
    if e.ty.n == 1 and ty.n > 1 and e.ty.base == ty.base:
        return E(f"{ty.glsl()}({e.code})", ty, P_PRIMARY, e.pure)
    return E(f"{ty.glsl()}({e.code})", ty, P_PRIMARY, e.pure)


def literal(text: str) -> E:
    if text in ("true", "false"):
        return E(text, BOOL)
    lower = text.lower()
    if lower.startswith("0x"):
        if lower.endswith("u"):
            return E(text[:-1] + "u", UINT)
        if int(lower, 16) > 0x7FFFFFFF:          # C++: a hex literal too large for int is unsigned
            return E(text + "u", UINT)
        return E(text, INT)
    if lower.endswith("u"):
        return E(text[:-1] + "u", UINT)
    if lower.endswith(("f", "h")):
        text = text[:-1]
        lower = lower[:-1]
        if not any(c in lower for c in ".e"):
            text += ".0"
        return E(text, FLOAT)
    if any(c in lower for c in ".e"):
        if text.endswith("."):
            text += "0"
        if text.startswith("."):
            text = "0" + text
        return E(text, FLOAT)
    if int(text) > 0x7FFFFFFF:
        return E(text + "u", UINT)
    return E(text, INT)


# -- stage interface ------------------------------------------------------------------------

@dataclass
class Uniform:
    name: str            # GLSL name (HLSLcc's: hlslcc_mtx4x4<name> for matrices)
    ty: Ty
    array: int | None
    buffer: str          # Metal constant buffer
    buffer_index: int
    order: int


@dataclass
class Texture:
    name: str
    kind: str            # Metal texture type
    sample: str          # float / int / uint
    unit: int
    plain: bool = False  # sampled without comparison
    compared: bool = False


@dataclass
class Varying:
    name: str            # semantic, e.g. TEXCOORD0
    ty: Ty
    flat: bool = False
    centroid: bool = False
    location: int | None = None       # vertex inputs: the Metal attribute index


@dataclass
class Stage:
    """A translated stage before linking."""
    kind: str                                   # vertex / fragment
    uniforms: dict[str, Uniform] = field(default_factory=dict)
    textures: dict[str, Texture] = field(default_factory=dict)
    inputs: dict[str, Varying] = field(default_factory=dict)       # vertex: attributes
    varyings: dict[str, Varying] = field(default_factory=dict)     # vertex out / fragment in
    outputs: dict[int, tuple[str, Ty]] = field(default_factory=dict)
    helpers: list[str] = field(default_factory=list)
    constants: list[str] = field(default_factory=list)
    body: list[str] = field(default_factory=list)
    used_varyings: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)
    frag_depth: bool = False
    uses: set[str] = field(default_factory=set)       # notable constructs (for the report)
    conventions: list[str] = field(default_factory=list)  # see conventions.rewrite


_TEXTURE_SAMPLERS = {
    "texture2d": "sampler2D", "texture3d": "sampler3D", "texturecube": "samplerCube",
    "texture2d_array": "sampler2DArray", "depth2d": "sampler2D", "depthcube": "samplerCube",
    "depth2d_array": "sampler2DArray",
}
_SHADOW_SAMPLERS = {"depth2d": "sampler2DShadow", "depthcube": "samplerCubeShadow",
                    "depth2d_array": "sampler2DArrayShadow"}
_TEXTURE_COORDS = {"texture2d": 2, "texture3d": 3, "texturecube": 3, "texture2d_array": 2, "depth2d": 2,
                   "depthcube": 3, "depth2d_array": 2}
_NEEDS_310 = {"texture2d_ms": "multisampled textures (GLSL ES 3.10)",
              "depth2d_ms": "multisampled textures (GLSL ES 3.10)",
              "texture2d_ms_array": "multisampled texture arrays (GLSL ES 3.20)",
              "texturecube_array": "cube map arrays (GLSL ES 3.20)",
              "depthcube_array": "cube map arrays (GLSL ES 3.20)",
              "texture1d": "1D textures (no GLSL ES equivalent)",
              "texture1d_array": "1D textures (no GLSL ES equivalent)",
              "texture_buffer": "texture buffers (GLSL ES 3.20)"}

_SIMPLE_FUNCS = {
    "abs": "abs", "sign": "sign", "floor": "floor", "ceil": "ceil", "fract": "fract", "trunc": "trunc",
    "round": "round", "rint": "roundEven", "sqrt": "sqrt", "rsqrt": "inversesqrt", "exp": "exp",
    "exp2": "exp2", "log": "log", "log2": "log2", "pow": "pow", "powr": "pow", "sin": "sin", "cos": "cos",
    "tan": "tan", "asin": "asin", "acos": "acos", "atan": "atan", "atan2": "atan", "sinh": "sinh",
    "cosh": "cosh", "tanh": "tanh", "min": "min", "max": "max", "clamp": "clamp", "mix": "mix",
    "step": "step", "smoothstep": "smoothstep", "normalize": "normalize", "cross": "cross",
    "reflect": "reflect", "refract": "refract", "dfdx": "dFdx", "dfdy": "dFdy", "fwidth": "fwidth",
    "isnan": "isnan", "isinf": "isinf", "fmin": "min", "fmax": "max", "degrees": "degrees",
    "radians": "radians", "faceforward": "faceforward",
}
_FLOAT_ONLY = {"sign", "floor", "ceil", "fract", "trunc", "round", "rint", "sqrt", "rsqrt", "exp", "exp2",
               "log", "log2", "pow", "powr", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinh",
               "cosh", "tanh", "mix", "step", "smoothstep", "normalize", "cross", "reflect", "refract",
               "dfdx", "dfdy", "fwidth", "isnan", "isinf", "degrees", "radians", "faceforward", "fmin",
               "fmax"}
_DERIVATIVES = {"dfdx", "dfdy", "fwidth"}
_NEEDS_310_FUNCS = {"popcount": "bitCount", "reverse_bits": "bitfieldReverse", "clz": "findMSB",
                    "ctz": "findLSB", "extract_bits": "bitfieldExtract", "insert_bits": "bitfieldInsert",
                    "mulhi": "umulExtended"}

_SWIZZLE = re.compile(r"^(?:[xyzw]{1,4}|[rgba]{1,4})$")

# Unity's helper templates in HLSLcc's MSL, as GLSL ES 3.00 functions (one overload per size).
_HELPERS = {
    "bitFieldExtractU": (
        "uint bitFieldExtractU(uint width, uint offset, uint src) {{\n"
        "    bool isWidthZero = width == 0u;\n"
        "    bool needsClamp = (width + offset) < 32u;\n"
        "    uint clampVersion = src << (32u - (width + offset));\n"
        "    clampVersion = clampVersion >> (32u - width);\n"
        "    uint simpleVersion = src >> offset;\n"
        "    uint res = needsClamp ? clampVersion : simpleVersion;\n"
        "    return isWidthZero ? 0u : res;\n"
        "}}\n"),
    "bitFieldExtractI": (
        "int bitFieldExtractI(uint width, uint offset, int src) {{\n"
        "    bool isWidthZero = width == 0u;\n"
        "    bool needsClamp = (width + offset) < 32u;\n"
        "    int clampVersion = src << int(32u - (width + offset));\n"
        "    clampVersion = clampVersion >> int(32u - width);\n"
        "    int simpleVersion = src >> int(offset);\n"
        "    int res = needsClamp ? clampVersion : simpleVersion;\n"
        "    return isWidthZero ? 0 : res;\n"
        "}}\n"),
    "bitFieldInsert": (
        "uint bitFieldInsert(uint width, uint offset, uint src2, uint src3) {{\n"
        "    uint bitmask = (((1u << width) - 1u) << offset) & 0xffffffffu;\n"
        "    return ((src2 << offset) & bitmask) | (src3 & ~bitmask);\n"
        "}}\n"),
}


class _Scope:
    def __init__(self, parent=None):
        self.parent, self.names = parent, {}

    def get(self, name):
        scope = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None


@dataclass
class _Sym:
    glsl: str
    ty: Ty
    array: int | None = None
    kind: str = "local"         # local / uniform / input / output / varying / builtin / texture / sampler
    readonly: bool = False


class StageTranslator:
    """Translate one parsed Metal entry function into a :class:`Stage`."""

    def __init__(self, program: msl.Program, varying_types: dict[str, Ty] | None = None):
        self.program = program
        self.stage = Stage(program.entry.stage)
        self.structs = program.structs
        self.scope = _Scope()
        self.buffers: dict[str, tuple[msl.Struct, int]] = {}
        self.input_param = self.output_struct = None
        self.output_members: dict[str, tuple[str, Ty]] = {}
        self.varying_types = varying_types or {}
        self.function_constants: dict[str, E] = {}
        self.order = 0
        self.tmp = 0

    def fail(self, node, message: str):
        line = getattr(node, "line", None)
        raise TranslationError(f"{self.stage.kind} stage, line {line}: {message}" if line else
                               f"{self.stage.kind} stage: {message}")

    # -- interface ----------------------------------------------------------------------
    def run(self) -> Stage:
        entry = self.program.entry
        for helper in self.program.helpers:
            if helper.name not in _HELPERS:
                self.fail(None, f"helper function {helper.name!r} is not supported")
        self._constants()
        for param in entry.params:
            self._param(param)
        self._outputs(entry.ret)
        body = self._block(entry.body.body, top=True)
        self.stage.body = body
        return self.stage

    def _constants(self):
        for const in self.program.constants:
            attrs = {a.name: a.args for a in const.attrs}
            if "function_constant" in attrs:
                ty = metal_type(const.type, self.structs)
                # Unity's function constants: render target remapping (identity on GL), base
                # vertex/instance (absent on GL). A false / zero value keeps the GL meaning.
                self.function_constants[const.name] = E("false" if ty.base == "bool" else "0u"
                                                        if ty.base == "uint" else "0", ty)
                continue
            if "constexpr_sampler" in attrs:
                self.scope.names[const.name] = _Sym(const.name, Ty("sampler"), kind="sampler")
                self.stage.notes.append(f"inline sampler state {const.name} replaced by the texture's own")
                continue
            if const.name.startswith("rp_output_remap_"):
                self.function_constants[const.name] = E(const.name[len("rp_output_remap_"):], INT)
                continue
            ty = metal_type(const.type, self.structs)
            if const.init is None:
                self.fail(const, f"constant {const.name} without a value")
            if const.array:
                length = int(const.array)
                if not isinstance(const.init, InitList) or len(const.init.items) != length:
                    self.fail(const, f"constant array {const.name} with an unexpected initializer")
                items = [convert(self.expr(item), ty).code for item in const.init.items]
                self.stage.constants.append(
                    f"const {ty.glsl()} {const.name}[{length}] = {ty.glsl()}[{length}](\n\t"
                    + ",\n\t".join(items) + ");")
                self.scope.names[const.name] = _Sym(const.name, ty, length, readonly=True)
            else:
                value = convert(self.expr(const.init), ty)
                self.stage.constants.append(f"const {ty.glsl()} {const.name} = {value.code};")
                self.scope.names[const.name] = _Sym(const.name, ty, readonly=True)

    def _param(self, param: msl.Param):
        attrs = {a.name: a.args for a in param.attrs}
        tname = param.type
        if "buffer" in attrs:
            if tname.pointer or tname.space == "device":
                self.fail(param, f"structured or raw buffer {param.name!r} (device memory) needs storage "
                                 f"buffers (GLSL ES 3.10, and in a vertex stage a driver extension)")
            if tname.name not in self.structs or not tname.reference:
                self.fail(param, f"buffer parameter {param.name!r} of type {tname} is not supported")
            self.buffers[param.name] = (self.structs[tname.name], int(attrs["buffer"][0]))
            self.scope.names[param.name] = _Sym(param.name, Ty("struct", name=tname.name), kind="buffer")
            return
        if "texture" in attrs:
            if tname.name in _NEEDS_310 or tname.name not in _TEXTURE_SAMPLERS:
                self.fail(param, f"texture {param.name!r}: {_NEEDS_310.get(tname.name, tname.name)} not supported")
            access = [a for a in tname.args if a.startswith("access::")]
            if access and access[0] not in ("access::sample", "access::read"):
                self.fail(param, f"texture {param.name!r} with {access[0]} needs image load/store (GLSL ES 3.10)")
            sample = _SCALAR_BASE.get(tname.args[0], "float") if tname.args else "float"
            self.stage.textures[param.name] = Texture(param.name, tname.name, sample, int(attrs["texture"][0]))
            self.scope.names[param.name] = _Sym(param.name, Ty("texture", name=tname.name), kind="texture")
            return
        if "sampler" in attrs:
            self.scope.names[param.name] = _Sym(param.name, Ty("sampler"), kind="sampler")
            return
        if "stage_in" in attrs:
            self.input_param = param.name
            struct = self.structs.get(tname.name)
            if struct is None:
                self.fail(param, f"stage input of unknown type {tname}")
            for member in struct.members:
                self._input_member(member)
            return
        ty = metal_type(tname, self.structs)
        if "position" in attrs and self.stage.kind == "fragment":
            self.scope.names[param.name] = _Sym("gl_FragCoord", Ty("float", 4), kind="builtin", readonly=True)
            self.stage.uses.add("gl_FragCoord")
        elif "front_facing" in attrs:
            self.scope.names[param.name] = _Sym("gl_FrontFacing", BOOL, kind="builtin", readonly=True)
        elif "vertex_id" in attrs:
            self.scope.names[param.name] = _Sym("uint(gl_VertexID)", UINT, kind="builtin", readonly=True)
        elif "instance_id" in attrs:
            self.scope.names[param.name] = _Sym("uint(gl_InstanceID)", UINT, kind="builtin", readonly=True)
            self.stage.uses.add("instancing")
        elif "base_instance" in attrs or "base_vertex" in attrs:
            self.scope.names[param.name] = _Sym("0u", UINT, kind="builtin", readonly=True)
        else:
            self.fail(param, f"entry parameter {param.name!r} with attributes {sorted(attrs)} is not supported")

    def _input_member(self, member: msl.Member):
        attrs = {a.name: a.args for a in member.attrs}
        ty = metal_type(member.type, self.structs)
        if self.stage.kind == "vertex":
            if "attribute" not in attrs:
                self.fail(member, f"vertex input {member.name} without an attribute index")
            self.stage.inputs[member.name] = Varying(member.name, ty, location=int(attrs["attribute"][0]))
            self.scope.names[f"{self.input_param}.{member.name}"] = _Sym(f"in_{member.name}", ty, kind="input",
                                                                          readonly=True)
            return
        if "user" in attrs:
            semantic = attrs["user"][0]
            flat = "flat" in attrs
            centroid = "centroid_perspective" in attrs
            if "center_no_perspective" in attrs or "centroid_no_perspective" in attrs:
                self.fail(member, f"varying {semantic} without perspective correction (noperspective has no "
                                  f"GLSL ES equivalent)")
            if "sample_perspective" in attrs or "sample_no_perspective" in attrs:
                self.fail(member, f"varying {semantic} interpolated per sample (GLSL ES 3.20)")
            if ty.base in ("int", "uint") and not flat:
                flat = True
            self.stage.varyings[semantic] = Varying(semantic, ty, flat, centroid)
            declared = self.varying_types.get(semantic, ty)
            glsl = f"vs_{semantic}"
            if declared.n > ty.n:
                glsl = f"vs_{semantic}.{'xyzw'[:ty.n]}"
            self.scope.names[f"{self.input_param}.{member.name}"] = _Sym(glsl, ty, kind="varying", readonly=True)
            return
        if "position" in attrs:
            self.scope.names[f"{self.input_param}.{member.name}"] = _Sym("gl_FragCoord", ty, kind="builtin",
                                                                          readonly=True)
            self.stage.uses.add("gl_FragCoord")
            return
        if "front_facing" in attrs:
            self.scope.names[f"{self.input_param}.{member.name}"] = _Sym("gl_FrontFacing", BOOL, kind="builtin",
                                                                          readonly=True)
            return
        self.fail(member, f"fragment input {member.name} with attributes {sorted(attrs)} is not supported")

    def _outputs(self, ret: msl.TypeName):
        if ret.name == "void":
            return
        struct = self.structs.get(ret.name)
        if struct is None:
            self.fail(None, f"entry function returns {ret}, expected a struct")
        self.output_struct = struct
        for member in struct.members:
            attrs = {a.name: a.args for a in member.attrs}
            ty = metal_type(member.type, self.structs)
            if self.stage.kind == "vertex":
                if "position" in attrs:
                    self.output_members[member.name] = ("gl_Position", ty)
                elif "user" in attrs:
                    semantic = attrs["user"][0]
                    self.stage.varyings[semantic] = Varying(semantic, ty, ty.base in ("int", "uint"))
                    declared = self.varying_types.get(semantic, ty)
                    glsl = f"vs_{semantic}" if declared.n <= ty.n else f"vs_{semantic}.{'xyzw'[:ty.n]}"
                    self.output_members[member.name] = (glsl, ty)
                elif "point_size" in attrs:
                    self.output_members[member.name] = ("gl_PointSize", ty)
                elif "render_target_array_index" in attrs:
                    self.fail(member, "writes the render target array index (gl_Layer: VR / layered rendering, "
                                      "not in GLSL ES 3.00)")
                elif "clip_distance" in attrs:
                    self.fail(member, "clip distances (gl_ClipDistance) are not in GLSL ES")
                else:
                    self.fail(member, f"vertex output {member.name} with attributes {sorted(attrs)} is not supported")
            else:
                if "color" in attrs:
                    location = attrs["color"][0].strip()
                    if location.startswith("rp_output_remap_"):
                        location = location[len("rp_output_remap_"):]
                    if not location.isdigit():
                        self.fail(member, f"fragment output {member.name} at color({location})")
                    if ty.cols or ty.base == "bool":
                        self.fail(member, f"fragment output {member.name} of type {ty.glsl()}")
                    self.stage.outputs[int(location)] = (member.name, ty)
                    self.output_members[member.name] = (member.name, ty)
                elif "depth" in attrs:
                    self.stage.frag_depth = True
                    self.output_members[member.name] = ("gl_FragDepth", ty)
                    self.stage.uses.add("gl_FragDepth")
                elif "sample_mask" in attrs:
                    self.fail(member, "writes the sample mask (GLSL ES 3.20)")
                else:
                    self.fail(member, f"fragment output {member.name} with attributes {sorted(attrs)} is not supported")

    # -- statements ---------------------------------------------------------------------
    def _block(self, statements, top=False, indent=1) -> list[str]:
        saved = self.scope
        self.scope = _Scope(saved)
        lines: list[str] = []
        try:
            for statement in statements:
                lines += self.statement(statement, indent, top)
        finally:
            self.scope = saved
        return lines

    def statement(self, node, indent: int, top=False) -> list[str]:
        pad = "    " * indent
        if isinstance(node, Block):
            return [pad + "{"] + self._block(node.body, indent=indent + 1) + [pad + "}"]
        if isinstance(node, Decl):
            return [pad + line for line in self.declaration(node)]
        if isinstance(node, ExprStmt):
            return [pad + self.expr(node.expr).code + ";"]
        if isinstance(node, If):
            folded = self._constant_condition(node.cond)
            if folded is not None:
                # a branch on one of Unity's function constants (base vertex / instance, variable
                # rasterization rate), which GL does not have: only the branch GL takes is kept
                taken = node.then if folded else node.other
                return [] if taken is None else self._body(taken, indent)
            cond = self.condition(node.cond)
            lines = [pad + f"if({cond}){{"] + self._body(node.then, indent + 1)
            other = node.other
            while isinstance(other, If):
                lines += [pad + f"}} else if({self.condition(other.cond)}){{"] + self._body(other.then, indent + 1)
                other = other.other
            if other is not None:
                lines += [pad + "} else {"] + self._body(other, indent + 1)
            return lines + [pad + "}"]
        if isinstance(node, While):
            return [pad + f"while({self.condition(node.cond)}){{"] + self._body(node.body, indent + 1) + [pad + "}"]
        if isinstance(node, DoWhile):
            return [pad + "do {"] + self._body(node.body, indent + 1) + [pad + f"}} while({self.condition(node.cond)});"]
        if isinstance(node, For):
            saved = self.scope
            self.scope = _Scope(saved)
            try:
                if isinstance(node.init, Decl):
                    init = " ".join(self.declaration(node.init))[:-1]
                elif node.init is not None:
                    init = self.expr(node.init.expr).code
                else:
                    init = ""
                cond = self.condition(node.cond) if node.cond is not None else ""
                step = self.expr(node.step).code if node.step is not None else ""
                return [pad + f"for({init} ; {cond} ; {step}){{"] + self._body(node.body, indent + 1) + [pad + "}"]
            finally:
                self.scope = saved
        if isinstance(node, Switch):
            value = self.expr(node.expr)
            if value.ty not in (INT, UINT):
                value = convert(value, INT)
            self._switch_type = value.ty
            lines = [pad + f"switch({value.code}){{"]
            for item in node.body.body:
                if isinstance(item, Case):
                    if item.value is None:
                        lines.append(pad + "    default:")
                    else:
                        label = convert(self.expr(item.value), value.ty)
                        lines.append(pad + f"    case {label.code}:")
                else:
                    lines += self.statement(item, indent + 2)
            return lines + [pad + "}"]
        if isinstance(node, Jump):
            if node.kind == "discard":
                if self.stage.kind != "fragment":
                    self.fail(node, "discard outside a fragment stage")
                self.stage.uses.add("discard")
                return [pad + "discard;"]
            return [pad + node.kind + ";"]
        if isinstance(node, Return):
            if node.value is None:
                return [pad + "return;"]
            if isinstance(node.value, Name):
                sym = self.scope.get(node.value.id)
                if sym is not None and sym.kind == "output_struct":
                    return [pad + "return;"]
            self.fail(node, "returns something other than the stage output")
        if isinstance(node, Case):
            self.fail(node, "case label outside a switch")
        self.fail(node, f"statement {type(node).__name__} is not supported")

    def _body(self, node, indent: int) -> list[str]:
        if isinstance(node, Block):
            return self._block(node.body, indent=indent)
        return self._block([node], indent=indent)

    def _constant_condition(self, node) -> bool | None:
        if isinstance(node, Name) and node.id in self.function_constants:
            value = self.function_constants[node.id]
            if value.ty == BOOL:
                return value.code == "true"
        if isinstance(node, Unary) and node.op == "!":
            inner = self._constant_condition(node.expr)
            return None if inner is None else not inner
        return None

    def condition(self, node) -> str:
        value = self.expr(node)
        if value.ty != BOOL:
            if value.ty.n != 1 or not value.ty.numeric:
                self.fail(node, f"condition of type {value.ty.glsl()}")
            zero = {"int": "0", "uint": "0u", "float": "0.0"}[value.ty.base]
            return f"{value.at(10)}!={zero}"
        return value.code

    def declaration(self, node: Decl) -> list[str]:
        if node.attrs and node.attrs[0].name == "constexpr_sampler":
            self.scope.names[node.names[0][0]] = _Sym(node.names[0][0], Ty("sampler"), kind="sampler")
            self.stage.notes.append(f"inline sampler state {node.names[0][0]} replaced by the texture's own")
            return []
        if self.output_struct is not None and node.type.name == self.output_struct.name:
            for name, _, _ in node.names:
                self.scope.names[name] = _Sym(name, Ty("struct", name=node.type.name), kind="output_struct")
            return []
        ty = metal_type(node.type, self.structs)
        if ty.base in ("texture", "sampler", "struct"):
            self.fail(node, f"local variable of type {node.type}")
        out = []
        for name, array, init in node.names:
            const = "const " if node.type.const else ""
            if array is not None:
                length = int(array)
                if init is not None:
                    if not isinstance(init, InitList) or len(init.items) != length:
                        self.fail(node, f"array {name} with an unexpected initializer")
                    items = ", ".join(convert(self.expr(item), ty).code for item in init.items)
                    out.append(f"{const}{ty.glsl()} {name}[{length}] = {ty.glsl()}[{length}]({items});")
                else:
                    out.append(f"{ty.glsl()} {name}[{length}];")
                self.scope.names[name] = _Sym(name, ty, length)
                continue
            if init is not None:
                if isinstance(init, Construct) and init.type is node.type:
                    value = self.construct(ty, init.args, init)
                else:
                    value = convert(self.expr(init), ty)
                out.append(f"{const}{ty.glsl()} {name} = {value.code};")
            else:
                out.append(f"{ty.glsl()} {name};")
            self.scope.names[name] = _Sym(name, ty)
        return out

    # -- expressions --------------------------------------------------------------------
    def expr(self, node) -> E:
        method = getattr(self, "_e_" + type(node).__name__, None)
        if method is None:
            self.fail(node, f"expression {type(node).__name__} is not supported")
        return method(node)

    def _e_Num(self, node: Num) -> E:
        return literal(node.text)

    def _e_InitList(self, node):
        self.fail(node, "initializer list in an expression")

    def _e_Name(self, node: Name) -> E:
        if node.id in self.function_constants:
            return self.function_constants[node.id]
        sym = self.scope.get(node.id)
        if sym is None:
            self.fail(node, f"unknown name {node.id!r}")
        if sym.kind in ("buffer", "output_struct", "texture", "sampler"):
            return E(sym.glsl, sym.ty)
        return E(sym.glsl, sym.ty, P_PRIMARY, True, sym.array)

    def _e_Field(self, node: Field) -> E:
        obj = node.obj
        if isinstance(obj, Name):
            sym = self.scope.get(obj.id)
            if sym is not None and sym.kind == "buffer":
                return self.uniform(obj.id, node.name, node)
            if sym is not None and sym.kind == "output_struct":
                if node.name not in self.output_members:
                    self.fail(node, f"unknown output {node.name}")
                glsl, ty = self.output_members[node.name]
                return E(glsl, ty)
            if obj.id == self.input_param:
                key = f"{obj.id}.{node.name}"
                sym = self.scope.get(key)
                if sym is None:
                    self.fail(node, f"unknown stage input {node.name}")
                if sym.kind == "varying":
                    self.stage.used_varyings.add(sym.glsl.split(".")[0][3:])
                return E(sym.glsl, sym.ty)
        base = self.expr(obj)
        if base.ty.base == "struct":
            struct = self.structs.get(base.ty.name)
            member = next((m for m in struct.members if m.name == node.name), None) if struct else None
            if member is None:
                self.fail(node, f"no member {node.name} in {base.ty.name}")
            ty = metal_type(member.type, self.structs)
            return E(f"{base.at(P_PRIMARY)}.{node.name}", ty, P_PRIMARY, base.pure,
                     int(member.array) if member.array else None)
        if not _SWIZZLE.match(node.name):
            self.fail(node, f"member {node.name!r} of a {base.ty.glsl()}")
        if base.ty.cols or not base.ty.numeric:
            self.fail(node, f"swizzle of a {base.ty.glsl()}")
        limit = base.ty.n
        letters = node.name.translate(str.maketrans("rgba", "xyzw"))
        if any("xyzw".index(c) >= max(limit, 1) for c in letters):
            self.fail(node, f"swizzle .{node.name} out of range for {base.ty.glsl()}")
        ty = base.ty.resized(len(letters))
        if base.ty.n == 1:
            if len(letters) == 1:
                return base
            return E(f"{ty.glsl()}({base.code})", ty, P_PRIMARY, base.pure)
        return E(f"{base.at(P_PRIMARY)}.{node.name}", ty, P_PRIMARY, base.pure)

    def uniform(self, buffer: str, member_name: str, node) -> E:
        struct, index = self.buffers[buffer]
        member = next((m for m in struct.members if m.name == member_name), None)
        if member is None:
            self.fail(node, f"no member {member_name} in constant buffer {buffer}")
        ty = metal_type(member.type, self.structs)
        if ty.base == "struct":
            self.fail(node, f"constant buffer {buffer} member {member_name} is a struct (GPU instancing data)")
        array = int(member.array) if member.array else None
        if member_name not in self.stage.uniforms:
            position = struct.members.index(member)
            self.stage.uniforms[member_name] = Uniform(member_name, ty, array, buffer, index, position)
        return E(member_name, ty, P_PRIMARY, True, array)

    def _e_Index(self, node: Index) -> E:
        base = self.expr(node.obj)
        index = self.expr(node.index)
        if index.ty not in (INT, UINT):
            if index.ty.n == 1 and index.ty.numeric:
                index = convert(index, INT)
            else:
                self.fail(node, f"index of type {index.ty.glsl()}")
        if base.array is not None:
            return E(f"{base.at(P_PRIMARY)}[{index.code}]", base.ty, P_PRIMARY, base.pure and index.pure)
        if base.ty.cols:
            return E(f"{base.at(P_PRIMARY)}[{index.code}]", Ty("float", base.ty.n), P_PRIMARY,
                     base.pure and index.pure)
        if base.ty.is_vector:
            return E(f"{base.at(P_PRIMARY)}[{index.code}]", base.ty.scalar(), P_PRIMARY, base.pure and index.pure)
        self.fail(node, f"indexing a {base.ty.glsl()}")

    def _e_Unary(self, node: Unary) -> E:
        value = self.expr(node.expr)
        if node.op in ("++", "--"):
            return E(f"{node.op}{value.at(P_UNARY)}", value.ty, P_UNARY, False)
        if node.op == "!":
            if value.ty.base != "bool":
                value = convert(value, BOOL.resized(value.ty.n))
            if value.ty.n > 1:
                return E(f"not({value.code})", value.ty, P_PRIMARY, value.pure)
            return E(f"!{value.at(P_UNARY)}", BOOL, P_UNARY, value.pure)
        if node.op == "~":
            if value.ty.base not in ("int", "uint"):
                self.fail(node, f"~ on a {value.ty.glsl()}")
            return E(f"~{value.at(P_UNARY)}", value.ty, P_UNARY, value.pure)
        if value.ty.base == "bool":
            value = convert(value, value.ty.with_base("int"))
        if node.op == "+":
            return value
        operand = value.at(P_UNARY)
        if operand.startswith(("-", "+")):
            operand = f"({operand})"
        return E(f"-{operand}", value.ty, P_UNARY, value.pure)

    def _e_Postfix(self, node: Postfix) -> E:
        value = self.expr(node.expr)
        return E(f"{value.at(P_PRIMARY)}{node.op}", value.ty, P_UNARY, False)

    def _unify(self, node, a: E, b: E, base: str | None = None) -> tuple[E, E, Ty]:
        if not (a.ty.numeric and b.ty.numeric) or a.ty.cols or b.ty.cols:
            self.fail(node, f"operands {a.ty.glsl()} and {b.ty.glsl()}")
        base = base or common_base(a.ty.base, b.ty.base)
        if a.ty.n != b.ty.n and a.ty.n != 1 and b.ty.n != 1:
            self.fail(node, f"operands of sizes {a.ty.n} and {b.ty.n}")
        n = max(a.ty.n, b.ty.n)
        a = convert(a, Ty(base, a.ty.n))
        b = convert(b, Ty(base, b.ty.n))
        return a, b, Ty(base, n)

    def _e_Binary(self, node: Binary) -> E:
        op = node.op
        a, b = self.expr(node.left), self.expr(node.right)
        pure = a.pure and b.pure
        if op in ("&&", "||"):
            a = a if a.ty.base == "bool" else convert(a, Ty("bool", a.ty.n))
            b = b if b.ty.base == "bool" else convert(b, Ty("bool", b.ty.n))
            n = max(a.ty.n, b.ty.n)
            if n == 1:
                prec = _PREC[op]
                return E(f"{a.at(prec)} {op} {b.at(prec + 1)}", BOOL, prec, pure)
            if not pure:
                self.fail(node, f"{op} of bool vectors with side effects")
            parts = []
            for i in range(n):
                pa = a.code if a.ty.n == 1 else f"{a.at(P_PRIMARY)}.{'xyzw'[i]}"
                pb = b.code if b.ty.n == 1 else f"{b.at(P_PRIMARY)}.{'xyzw'[i]}"
                parts.append(f"{pa} {op} {pb}" if a.ty.n > 1 and b.ty.n > 1 else f"({pa}) {op} ({pb})")
            return E(f"bvec{n}({', '.join(parts)})", Ty("bool", n), P_PRIMARY, pure)
        if op in ("<", ">", "<=", ">=", "==", "!="):
            a, b, ty = self._unify(node, a, b)
            if ty.n == 1:
                prec = _PREC[op]
                return E(f"{a.at(prec + 1)}{op}{b.at(prec + 1)}", BOOL, prec, pure)
            a, b = convert(a, ty), convert(b, ty)
            func = {"<": "lessThan", ">": "greaterThan", "<=": "lessThanEqual", ">=": "greaterThanEqual",
                    "==": "equal", "!=": "notEqual"}[op]
            return E(f"{func}({a.code}, {b.code})", Ty("bool", ty.n), P_PRIMARY, pure)
        if op in ("<<", ">>"):
            if a.ty.base == "bool":
                a = convert(a, a.ty.with_base("int"))
            if b.ty.base == "bool":
                b = convert(b, b.ty.with_base("int"))
            if a.ty.base not in ("int", "uint") or b.ty.base not in ("int", "uint"):
                self.fail(node, f"shift of {a.ty.glsl()} by {b.ty.glsl()}")
            if b.ty.n > 1 and a.ty.n == 1:
                a = convert(a, a.ty.resized(b.ty.n))
            if b.ty.n > 1 and b.ty.n != a.ty.n:
                self.fail(node, "shift by a vector of another size")
            prec = _PREC[op]
            return E(f"{a.at(prec)} {op} {b.at(prec + 1)}", a.ty, prec, pure)
        if op in ("&", "|", "^"):
            if a.ty.base == "bool" and b.ty.base == "bool":
                logical = {"&": "&&", "|": "||", "^": "^^"}[op]
                if a.ty.n == 1 and b.ty.n == 1:
                    prec = _PREC[logical]
                    return E(f"{a.at(prec)} {logical} {b.at(prec + 1)}", BOOL, prec, pure)
                return self._e_Binary(Binary(node.line, logical if logical != "^^" else "!=", node.left, node.right))
            a, b, ty = self._unify(node, a, b)
            if ty.base not in ("int", "uint"):
                self.fail(node, f"bitwise {op} on {ty.glsl()}")
            prec = _PREC[op]
            return E(f"{a.at(prec)} {op} {b.at(prec + 1)}", ty, prec, pure)
        if op in ("+", "-", "*", "/", "%"):
            a, b, ty = self._unify(node, a, b)
            if op == "%" and ty.base == "float":
                self.fail(node, "% on floats")
            prec = _PREC[op]
            return E(f"{a.at(prec)} {op} {b.at(prec + 1)}", ty, prec, pure)
        self.fail(node, f"operator {op}")

    def _e_Ternary(self, node: Ternary) -> E:
        cond = self.expr(node.cond)
        a, b = self.expr(node.then), self.expr(node.other)
        if cond.ty.n > 1:
            return self.select(node, b, a, cond)
        if cond.ty.base != "bool":
            cond = E(self.condition(node.cond), BOOL, 9)
        if a.ty != b.ty:
            a, b, ty = self._unify(node, a, b)
            a, b = convert(a, ty), convert(b, ty)
        return E(f"{cond.at(P_TERNARY + 1)} ? {a.at(P_TERNARY + 1)} : {b.at(P_TERNARY)}", a.ty, P_TERNARY,
                 cond.pure and a.pure and b.pure)

    def select(self, node, a: E, b: E, cond: E) -> E:
        """Metal's select(a, b, c): b where c, else a (component-wise for a bool vector c)."""
        if a.ty != b.ty:
            a, b, ty = self._unify(node, a, b)
            a, b = convert(a, ty), convert(b, ty)
        ty = a.ty
        if cond.ty.base != "bool":
            cond = convert(cond, Ty("bool", cond.ty.n))
        if cond.ty.n == 1:
            return E(f"{cond.at(P_TERNARY + 1)} ? {b.at(P_TERNARY + 1)} : {a.at(P_TERNARY)}", ty, P_TERNARY,
                     cond.pure and a.pure and b.pure)
        if ty.n == 1:
            a, b = convert(a, ty.resized(cond.ty.n)), convert(b, ty.resized(cond.ty.n))
            ty = a.ty
        if ty.n != cond.ty.n:
            self.fail(node, "select with a condition of another size")
        if ty.base == "float":
            return E(f"mix({a.code}, {b.code}, {cond.code})", ty, P_PRIMARY, cond.pure and a.pure and b.pure)
        if not (a.pure and b.pure and cond.pure):
            self.fail(node, "component-wise select with side effects")
        parts = [f"{cond.at(P_PRIMARY)}.{c} ? {b.at(P_PRIMARY)}.{c} : {a.at(P_PRIMARY)}.{c}" for c in "xyzw"[:ty.n]]
        return E(f"{ty.glsl()}({', '.join(parts)})", ty, P_PRIMARY, True)

    def _e_Assign(self, node: Assign) -> E:
        target = self.expr(node.target)
        self._check_lvalue(node.target, node)
        value = self.expr(node.value)
        op = node.op
        if op == "=":
            value = convert(value, target.ty) if target.ty.numeric else value
            return E(f"{target.code} = {value.code}", target.ty, P_ASSIGN, False)
        binop = op[:-1]
        if binop in ("<<", ">>"):
            if value.ty.base not in ("int", "uint"):
                value = convert(value, value.ty.with_base("int"))
        elif binop in ("&", "|", "^") and target.ty.base == "bool":
            self.fail(node, f"{op} on bools")
        else:
            if value.ty.n > 1 and value.ty.n != target.ty.n:
                self.fail(node, f"{op} of a {value.ty.glsl()} into a {target.ty.glsl()}")
            value = convert(value, Ty(target.ty.base, value.ty.n))
        return E(f"{target.code} {op} {value.code}", target.ty, P_ASSIGN, False)

    def _check_lvalue(self, target, node):
        root = target
        while isinstance(root, (Field, Index)):
            root = root.obj
        if isinstance(root, Name):
            sym = self.scope.get(root.id)
            if sym is not None and sym.readonly:
                self.fail(node, f"assignment to read-only {root.id}")
            if sym is not None and sym.kind == "buffer":
                self.fail(node, "assignment to a constant buffer")
            if isinstance(target, Field) and isinstance(target.obj, Name) and target.obj.id == self.input_param:
                self.fail(node, "assignment to a stage input")

    def _e_Construct(self, node: Construct) -> E:
        ty = metal_type(node.type, self.structs)
        return self.construct(ty, node.args, node)

    def construct(self, ty: Ty, args, node) -> E:
        values = [self.expr(arg) for arg in args]
        if not ty.numeric:
            self.fail(node, f"construction of {ty.glsl()}")
        if len(values) == 1 and values[0].ty == ty:
            return values[0]
        for value in values:
            if not value.ty.numeric:
                self.fail(node, f"{ty.glsl()} from a {value.ty.glsl()}")
        total = sum(v.ty.n * max(v.ty.cols, 1) for v in values)
        if len(values) == 1 and values[0].ty.n > ty.n and not ty.cols and values[0].ty.cols == 0:
            # Metal allows narrowing vector conversions only by swizzle; GLSL drops the rest.
            pass
        elif len(values) > 1 and total != ty.n * max(ty.cols, 1):
            self.fail(node, f"{ty.glsl()} built from {total} components")
        return E(f"{ty.glsl()}({', '.join(v.code for v in values)})", ty, P_PRIMARY, all(v.pure for v in values))

    def _e_Call(self, node: Call) -> E:
        func = node.func
        if func in ("as_type", "static_cast", "reinterpret_cast"):
            return self.bitcast(node)
        if msl.is_type_name(func, self.structs) and func not in self.structs:
            return self.construct(metal_type(msl.TypeName(func), self.structs), node.args, node)
        if func in _HELPERS:
            return self.helper_call(node)
        args = [self.expr(arg) for arg in node.args]
        pure = all(a.pure for a in args)
        if func in _NEEDS_310_FUNCS:
            self.fail(node, f"{func} needs {_NEEDS_310_FUNCS[func]} (GLSL ES 3.10)")
        if func == "fma":
            self._arity(node, args, 3)
            a, b, c = self._same(node, args, "float")
            return E(f"{a.at(13)} * {b.at(14)} + {c.at(13)}", a.ty, 12, pure)
        if func == "saturate":
            self._arity(node, args, 1)
            x = convert(args[0], args[0].ty.with_base("float"))
            return E(f"clamp({x.code}, 0.0, 1.0)", x.ty, P_PRIMARY, pure)
        if func == "fmod":
            self._arity(node, args, 2)
            a, b = self._same(node, args, "float")
            if not pure:
                self.fail(node, "fmod with side effects")
            return E(f"({a.at(12)} - {b.at(13)} * trunc({a.code} / {b.at(13)}))", a.ty, P_PRIMARY, pure)
        if func == "select":
            self._arity(node, args, 3)
            return self.select(node, args[0], args[1], args[2])
        if func in ("dot", "length", "distance"):
            float_args = self._same(node, args, "float")
            return E(f"{func}({', '.join(a.code for a in float_args)})", FLOAT, P_PRIMARY, pure)
        if func in ("all", "any"):
            self._arity(node, args, 1)
            x = args[0]
            if x.ty.base != "bool":
                x = convert(x, x.ty.with_base("bool"))
            if x.ty.n == 1:
                return x
            return E(f"{func}({x.code})", BOOL, P_PRIMARY, pure)
        if func in ("isnan", "isinf"):
            self._arity(node, args, 1)
            x = convert(args[0], args[0].ty.with_base("float"))
            return E(f"{func}({x.code})", x.ty.with_base("bool"), P_PRIMARY, pure)
        if func in _SIMPLE_FUNCS:
            if func in _DERIVATIVES:
                if self.stage.kind != "fragment":
                    self.fail(node, f"{func} outside a fragment stage")
                self.stage.uses.add("derivatives")
            if func in ("abs", "min", "max", "clamp") and all(a.ty.base in ("int", "uint", "bool") for a in args):
                base = common_base(*(a.ty.base for a in args))
            else:
                base = "float"
            if func in _FLOAT_ONLY:
                base = "float"
            if func == "mix" and len(args) == 3 and args[2].ty.base == "bool":
                return self.select(node, args[0], args[1], args[2])
            values = self._same(node, args, base, broadcast=func not in ("cross", "reflect", "refract"))
            ret = values[0].ty
            if func in ("refract",):
                values[2] = convert(args[2], FLOAT)
            return E(f"{_SIMPLE_FUNCS[func]}({', '.join(v.code for v in values)})", ret, P_PRIMARY, pure)
        self.fail(node, f"function {func!r} is not supported")

    def _arity(self, node, args, n):
        if len(args) != n:
            self.fail(node, f"{getattr(node, 'func', '?')} with {len(args)} arguments")

    def _same(self, node, args, base, broadcast=True) -> list[E]:
        if not args:
            return []
        for a in args:
            if not a.ty.numeric or a.ty.cols:
                self.fail(node, f"argument of type {a.ty.glsl()}")
        n = max(a.ty.n for a in args)
        out = []
        for a in args:
            target = Ty(base, n if (broadcast or a.ty.n == n) else a.ty.n)
            if a.ty.n not in (1, n):
                self.fail(node, f"arguments of sizes {[x.ty.n for x in args]}")
            out.append(convert(a, target))
        return out

    def bitcast(self, node: Call) -> E:
        if len(node.args) != 1 or len(node.template) != 1:
            self.fail(node, "as_type with unexpected arguments")
        target = metal_type(node.template[0], self.structs)
        value = self.expr(node.args[0])
        if not target.numeric or target.cols:
            self.fail(node, f"as_type to {target.glsl()}")
        if value.ty.n != target.n:
            if value.ty.n == 1:
                value = convert(value, value.ty.resized(target.n))
            else:
                self.fail(node, f"as_type from {value.ty.glsl()} to {target.glsl()} (different sizes)")
        src, dst = value.ty.base, target.base
        if src == dst:
            return value
        if node.func == "static_cast":
            return convert(value, target)
        if src == "float" and dst == "int":
            return E(f"floatBitsToInt({value.code})", target, P_PRIMARY, value.pure)
        if src == "float" and dst == "uint":
            return E(f"floatBitsToUint({value.code})", target, P_PRIMARY, value.pure)
        if src == "int" and dst == "float":
            return E(f"intBitsToFloat({value.code})", target, P_PRIMARY, value.pure)
        if src == "uint" and dst == "float":
            return E(f"uintBitsToFloat({value.code})", target, P_PRIMARY, value.pure)
        if {src, dst} == {"int", "uint"}:
            return convert(value, target)
        self.fail(node, f"as_type from {value.ty.glsl()} to {target.glsl()}")

    def helper_call(self, node: Call) -> E:
        func = node.func
        args = [self.expr(arg) for arg in node.args]
        if func not in self.stage.helpers:
            self.stage.helpers.append(func)
        if func == "bitFieldInsert":
            if len(args) != 4:
                self.fail(node, "bitFieldInsert with unexpected arguments")
            n = max(a.ty.n for a in args)
            values = [convert(a, Ty("uint", n)) for a in args]
            if n == 1:
                return E(f"bitFieldInsert({', '.join(v.code for v in values)})", UINT, P_PRIMARY)
            parts = [f"bitFieldInsert({', '.join(v.at(P_PRIMARY) + '.' + c for v in values)})" for c in "xyzw"[:n]]
            return E(f"uvec{n}({', '.join(parts)})", Ty("uint", n), P_PRIMARY)
        if len(args) != 3:
            self.fail(node, f"{func} with unexpected arguments")
        n = max(a.ty.n for a in args)
        src_base = "int" if func.endswith("I") else "uint"
        w, o = convert(args[0], Ty("uint", n)), convert(args[1], Ty("uint", n))
        s = convert(args[2], Ty(src_base, n))
        if n == 1:
            return E(f"{func}({w.code}, {o.code}, {s.code})", Ty(src_base), P_PRIMARY)
        parts = [f"{func}({w.at(P_PRIMARY)}.{c}, {o.at(P_PRIMARY)}.{c}, {s.at(P_PRIMARY)}.{c})" for c in "xyzw"[:n]]
        return E(f"{Ty(src_base, n).glsl()}({', '.join(parts)})", Ty(src_base, n), P_PRIMARY)

    # -- textures -----------------------------------------------------------------------
    def _e_Method(self, node: Method) -> E:
        if not isinstance(node.obj, Name):
            self.fail(node, f"method {node.name} on an expression")
        sym = self.scope.get(node.obj.id)
        if sym is None or sym.kind != "texture":
            self.fail(node, f"method {node.name} on {node.obj.id}")
        texture = self.stage.textures[node.obj.id]
        kind = texture.kind
        name = node.name
        args = node.args
        sample_ty = Ty(texture.sample, 4)
        depth = kind.startswith("depth")
        result = FLOAT if depth else sample_ty
        coords = _TEXTURE_COORDS[kind]
        is_array = kind.endswith("_array")
        options = {}
        plain = []
        for arg in args[1:] if name in ("sample", "sample_compare", "gather", "gather_compare") else args:
            if isinstance(arg, Call) and arg.func in ("level", "bias", "gradient2d", "gradient3d", "gradientcube",
                                                       "min_lod_clamp"):
                options[arg.func] = [self.expr(a) for a in arg.args]
            else:
                plain.append(arg)
        if name in ("sample", "sample_compare"):
            if not args:
                self.fail(node, "sample without arguments")
            sampler = self.expr(args[0])
            if sampler.ty.base != "sampler":
                self.fail(node, "sample without a sampler")
            if "min_lod_clamp" in options:
                self.fail(node, "sampling with a minimum LOD clamp")
            coord = convert(self.expr(plain[0]), Ty("float", coords))
            rest = plain[1:]
            if is_array:
                if not rest:
                    self.fail(node, "array texture sampled without a slice")
                layer = convert(self.expr(rest[0]), FLOAT)
                rest = rest[1:]
                coord = E(f"vec{coords + 1}({coord.code}, {layer.code})", Ty("float", coords + 1))
            compare = None
            if name == "sample_compare":
                if not depth:
                    self.fail(node, "sample_compare on a non-depth texture")
                if not rest:
                    self.fail(node, "sample_compare without a reference value")
                compare = convert(self.expr(rest[0]), FLOAT)
                rest = rest[1:]
            offset = None
            if rest:
                offset = self.expr(rest[0])
                if offset.ty.base != "int" or len(rest) > 1 or kind in ("texturecube", "depthcube"):
                    self.fail(node, f"{name} with unexpected arguments")
            if compare is not None:
                texture.compared = True
                sampler_name = f"hlslcc_zcmp{texture.name}"
                full = E(f"vec{coord.ty.n + 1}({coord.code}, {compare.code})", Ty("float", coord.ty.n + 1))
                if kind == "depth2d_array" and coord.ty.n == 3:
                    full = E(f"vec4({coord.code}, {compare.code})", Ty("float", 4))
                if "level" in options:
                    lod = convert(options["level"][0], FLOAT)
                    if kind != "depth2d" or offset is not None:
                        if lod.code not in ("0", "0.0"):
                            self.fail(node, f"sample_compare at a level on a {kind}")
                        call = f"texture({sampler_name}, {full.code})" if offset is None else \
                            f"textureOffset({sampler_name}, {full.code}, {offset.code})"
                    else:
                        call = f"textureLod({sampler_name}, {full.code}, {lod.code})"
                elif options:
                    self.fail(node, f"sample_compare with {sorted(options)}")
                else:
                    call = f"texture({sampler_name}, {full.code})" if offset is None else \
                        f"textureOffset({sampler_name}, {full.code}, {offset.code})"
                return E(call, FLOAT)
            texture.plain = True
            suffix = ".x" if depth else ""
            t = texture.name
            if "level" in options:
                lod = convert(options["level"][0], FLOAT)
                call = f"textureLod({t}, {coord.code}, {lod.code})" if offset is None else \
                    f"textureLodOffset({t}, {coord.code}, {lod.code}, {offset.code})"
            elif "bias" in options:
                bias = convert(options["bias"][0], FLOAT)
                call = f"texture({t}, {coord.code}, {bias.code})" if offset is None else \
                    f"textureOffset({t}, {coord.code}, {offset.code}, {bias.code})"
            elif any(k.startswith("gradient") for k in options):
                grads = next(v for k, v in options.items() if k.startswith("gradient"))
                gsize = 2 if kind in ("texture2d", "texture2d_array", "depth2d", "depth2d_array") else 3
                dx, dy = (convert(g, Ty("float", gsize)) for g in grads)
                call = f"textureGrad({t}, {coord.code}, {dx.code}, {dy.code})" if offset is None else \
                    f"textureGradOffset({t}, {coord.code}, {dx.code}, {dy.code}, {offset.code})"
            else:
                call = f"texture({t}, {coord.code})" if offset is None else \
                    f"textureOffset({t}, {coord.code}, {offset.code})"
            if self.stage.kind == "vertex" and not options:
                # Metal samples level 0 where a vertex function gives no level
                call = f"textureLod({t}, {coord.code}, 0.0)" if offset is None else \
                    f"textureLodOffset({t}, {coord.code}, 0.0, {offset.code})"
            elif self.stage.kind == "vertex" and "bias" in options:
                self.fail(node, "texture sampling with a bias in a vertex stage")
            return E(call + suffix, result, P_PRIMARY)
        if name == "read":
            texture.plain = True
            if kind in ("texturecube", "depthcube"):
                self.fail(node, "read() of a cube texture")
            size = 3 if kind == "texture3d" else 2
            coord = convert(self.expr(plain[0]), Ty("int", size))
            rest = plain[1:]
            if is_array:
                layer = convert(self.expr(rest[0]), INT)
                coord = E(f"ivec3({coord.code}, {layer.code})", Ty("int", 3))
                rest = rest[1:]
            lod = convert(self.expr(rest[0]), INT) if rest else E("0", INT)
            suffix = ".x" if depth else ""
            return E(f"texelFetch({texture.name}, {coord.code}, {lod.code}){suffix}", result, P_PRIMARY)
        if name in ("get_width", "get_height", "get_depth"):
            texture.plain = True
            lod = convert(self.expr(args[0]), INT) if args else E("0", INT)
            component = {"get_width": "x", "get_height": "y", "get_depth": "z"}[name]
            return E(f"uint(textureSize({texture.name}, {lod.code}).{component})", UINT, P_PRIMARY)
        if name in ("gather", "gather_compare"):
            self.fail(node, "texture gather needs textureGather (GLSL ES 3.10)")
        if name in ("get_num_mip_levels", "get_num_samples"):
            self.fail(node, f"{name} has no GLSL ES 3.00 equivalent")
        if name in ("write",):
            self.fail(node, "texture writes need images (GLSL ES 3.10)")
        self.fail(node, f"texture method {name}")


def translate_stage(source: str, varying_types: dict[str, Ty] | None = None) -> Stage:
    program = msl.parse(source)
    return StageTranslator(program, varying_types).run()


# -- writing a GL program -------------------------------------------------------------------

_MACROS_BUFFERS = """#define HLSLCC_ENABLE_UNIFORM_BUFFERS 1
#if HLSLCC_ENABLE_UNIFORM_BUFFERS
#define UNITY_UNIFORM
#else
#define UNITY_UNIFORM uniform
#endif
"""
_MACROS_LOCATION = """#define UNITY_SUPPORTS_UNIFORM_LOCATION 1
#if UNITY_SUPPORTS_UNIFORM_LOCATION
#define UNITY_LOCATION(x) layout(location = x)
#define UNITY_BINDING(x) layout(binding = x, std140)
#else
#define UNITY_LOCATION(x)
#define UNITY_BINDING(x) layout(std140)
#endif
"""
_GLOBALS_BUFFERS = ("VGlobals", "FGlobals", "Globals")


def _uniform_order(stage: Stage) -> list[Uniform]:
    """Unity's GL order: the engine's named buffers in Metal's order, then the shader's $Globals."""
    def key(u: Uniform):
        return (u.buffer in _GLOBALS_BUFFERS, u.buffer_index, u.order)
    return sorted(stage.uniforms.values(), key=key)


def _declare_uniform(u: Uniform) -> str:
    return f"uniform \t{u.ty.glsl()} {u.name}{f'[{u.array}]' if u.array else ''};"


def _samplers(stage: Stage, units: dict[str, int] | None = None) -> list[str]:
    units = {name: (units or {}).get(name, t.unit) for name, t in stage.textures.items()}
    lines = []
    for t in sorted(stage.textures.values(), key=lambda t: units[t.name]):
        unit = units[t.name]
        prefix = {"float": "", "int": "i", "uint": "u"}[t.sample]
        if t.compared:
            if prefix:
                raise TranslationError(f"compared depth texture {t.name} of {t.sample}")
            lines.append(f"UNITY_LOCATION({unit}) uniform highp {_SHADOW_SAMPLERS[t.kind]} hlslcc_zcmp{t.name};")
        if t.plain or not t.compared:
            lines.append(f"UNITY_LOCATION({unit}) uniform highp {prefix}{_TEXTURE_SAMPLERS[t.kind]} {t.name};")
    return lines


def _interp(v: Varying) -> str:
    return ("flat " if v.flat else "") + ("centroid " if v.centroid else "")


def missing_outputs(stage: Stage, outputs: int) -> list[int]:
    """The colour output locations below ``outputs`` a fragment stage that writes some does not
    write (none for a stage without outputs, such as a depth-only pass)."""
    if stage.kind != "fragment" or not stage.outputs:
        return []
    return [location for location in range(outputs) if location not in stage.outputs]


def write_stage(stage: Stage, varyings: dict[str, Varying], fill: list[str] | None = None,
                unread: frozenset[str] = frozenset(), units: dict[str, int] | None = None,
                outputs: int = 0) -> str:
    """One stage's GLSL ES 3.00 text. ``outputs``: a fragment stage that writes colour outputs
    also declares the missing ones below that count and writes transparent black to them (WebGL 2
    refuses a draw into a framebuffer with a draw buffer the fragment shader has no output for,
    where Metal, desktop GL and GLES leave that buffer to the hardware; with alpha, additive or
    premultiplied blending transparent black leaves the buffer as it was)."""
    out = []
    extra = missing_outputs(stage, outputs)
    out.append("#version 300 es\n")
    if stage.kind == "fragment":
        out.append("precision highp float;\nprecision highp int;\n")
    else:
        out.append("")
    uniforms = _uniform_order(stage)
    samplers = _samplers(stage, units)
    if uniforms:
        out.append(_MACROS_BUFFERS)
    if uniforms or samplers:
        out.append(_MACROS_LOCATION)
    for u in uniforms:
        out.append(_declare_uniform(u) + "\n")
    for line in samplers:
        out.append(line + "\n")
    if stage.kind == "vertex":
        for name, v in stage.inputs.items():
            out.append(f"in highp {v.ty.glsl()} in_{name};\n")
        for name, v in varyings.items():
            if name in unread:           # the fragment stage never reads it: keep it a plain global
                out.append(f"highp {v.ty.glsl()} vs_{name};\n")
            else:
                out.append(f"{_interp(v)}out highp {v.ty.glsl()} vs_{name};\n")
    else:
        for name, v in varyings.items():
            out.append(f"{_interp(v)}in highp {v.ty.glsl()} vs_{name};\n")
        for location, (name, ty) in sorted(stage.outputs.items()):
            out.append(f"layout(location = {location}) out highp {ty.glsl()} {name};\n")
        for location in extra:
            out.append(f"layout(location = {location}) out highp vec4 k2c_Target{location};\n")
    for line in stage.constants:
        out.append(line + "\n")
    for helper in stage.helpers:
        out.append(_HELPERS[helper].format())
    out.append("void main()\n{\n")
    for line in fill or []:
        out.append("    " + line + "\n")
    for location in extra:
        out.append(f"    k2c_Target{location} = vec4(0.0);\n")
    for line in stage.body:
        out.append(line + "\n")
    out.append("}\n")
    return "".join(out)


class LinkError(TranslationError):
    pass


def vertex_units(vertex: Stage, fragment: Stage) -> dict[str, int]:
    """The GL unit of each vertex-stage texture, distinct from the fragment stage's textures.

    Metal numbers textures per stage, so a vertex texture and a different fragment texture can
    both be index 0; GL texture units belong to the whole program, and two samplers on one unit
    read the same texture. A texture both stages sample takes the fragment stage's unit; any
    other vertex texture whose unit the fragment stage uses moves to the lowest free unit.
    """
    taken = {t.unit for t in fragment.textures.values()}
    units = {}
    for name, t in sorted(vertex.textures.items(), key=lambda item: item[1].unit):
        if name in fragment.textures:
            units[name] = fragment.textures[name].unit
    for name, t in sorted(vertex.textures.items(), key=lambda item: item[1].unit):
        if name in units:
            continue
        unit = t.unit if t.unit not in taken else min(set(range(len(taken) + 1)) - taken)
        units[name] = unit
        taken.add(unit)
    return units


@dataclass
class Interface:
    """The varyings two stages exchange, as :func:`match_varyings` settles them."""
    vertex: dict[str, Varying]          # what the vertex stage declares (and writes)
    fragment: dict[str, Varying]        # what the fragment stage declares (and reads)
    fill: list[str]                     # vertex-stage lines giving fragment-only varyings a value
    unread: frozenset[str]              # vertex varyings the fragment stage never reads
    resize: dict[str, Ty]               # varyings whose size the stages disagree on


def match_varyings(vertex: Stage, fragment: Stage) -> Interface:
    resize: dict[str, Ty] = {}
    merged: dict[str, Varying] = {}
    for name, v in vertex.varyings.items():
        merged[name] = Varying(name, v.ty, v.flat, v.centroid)
    fill = []
    for name, f in fragment.varyings.items():
        if name not in fragment.used_varyings:
            continue                     # declared in the Metal struct but never read
        v = merged.get(name)
        if v is None:
            merged[name] = Varying(name, f.ty, f.flat, f.centroid)
            zero = {"float": "0.0", "int": "0", "uint": "0u", "bool": "false"}[f.ty.base]
            fill.append(f"vs_{name} = {f.ty.glsl()}({zero});")
            continue
        if v.ty.base != f.ty.base:
            raise LinkError(f"varying {name} is {v.ty.glsl()} in the vertex stage and {f.ty.glsl()} in the fragment stage")
        if v.ty.n != f.ty.n:
            resize[name] = Ty(v.ty.base, max(v.ty.n, f.ty.n))
            v.ty = resize[name]
        v.flat = v.flat or f.flat
        v.centroid = v.centroid or f.centroid
    fs_varyings = {name: merged[name] for name in fragment.varyings if name in fragment.used_varyings}
    unread = frozenset(name for name in merged if name not in fs_varyings)
    return Interface(merged, fs_varyings, fill, unread, resize)


def link(vertex: Stage, fragment: Stage, outputs: int = 0) -> tuple[str, dict[str, Ty]]:
    """Match the stages' varyings and write the GL program text.

    Returns the text and, when a varying's size differs between the stages, the size each must
    declare (the caller then translates the narrower stage again with those sizes). ``outputs``:
    see :func:`write_stage` (the browser build gives every fragment stage that many outputs).
    """
    io = match_varyings(vertex, fragment)
    units = vertex_units(vertex, fragment)
    text = ("#ifdef VERTEX\n" + write_stage(vertex, io.vertex, io.fill, io.unread, units) + "\n#endif\n"
            + "#ifdef FRAGMENT\n" + write_stage(fragment, io.fragment, outputs=outputs) + "\n#endif\n")
    return text, io.resize
