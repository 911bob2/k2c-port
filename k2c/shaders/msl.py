# SPDX-License-Identifier: AGPL-3.0-or-later
"""A reader for the subset of the Metal Shading Language that Unity's HLSLcc writes.

Unity compiles a shader's HLSL with its DXBC front end and turns the bytecode into MSL with
HLSLcc. The result is regular: a few structs (one per constant buffer, the vertex inputs, the
stage outputs), function constants, and one entry function ``xlatMtlMain`` whose body is one
statement per bytecode instruction on temporaries named ``u_xlat<n>``. This module parses that
text into a small syntax tree (``Program``); ``k2c.shaders.glsl`` writes GLSL ES from it.

Anything outside the subset raises :class:`MslError` with the line it was found on, so a
translation never guesses.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class MslError(ValueError):
    pass


# -- tokens ----------------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<ws>[ \t\r\n]+)
  | (?P<comment>//[^\n]*|/\*.*?\*/)
  | (?P<attr_open>\[\[)
  | (?P<num>0[xX][0-9a-fA-F]+[uU]?|(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?[fFhHuU]?)
  | (?P<id>[A-Za-z_]\w*)
  | (?P<op><<=|>>=|::|->|\+\+|--|<=|>=|==|!=|&&|\|\||<<|>>|[-+*/%&|^]=|[-+*/%<>=!~&|^?:;,.(){}\[\]])
""", re.VERBOSE | re.DOTALL)


@dataclass
class Token:
    kind: str
    text: str
    line: int


def tokenize(text: str) -> list[Token]:
    tokens, at, line = [], 0, 1
    while at < len(text):
        match = _TOKEN.match(text, at)
        if not match:
            raise MslError(f"line {line}: unexpected character {text[at]!r}")
        kind = match.lastgroup
        value = match.group()
        if kind not in ("ws", "comment"):
            tokens.append(Token(kind, value, line))
        line += value.count("\n")
        at = match.end()
    tokens.append(Token("eof", "", line))
    return tokens


# -- syntax tree -----------------------------------------------------------------------------

@dataclass
class TypeName:
    """A type as written: base name, template arguments (textures, vec<>), address space."""
    name: str
    args: list[str] = field(default_factory=list)
    space: str = ""                 # constant / device / thread / ...
    const: bool = False
    reference: bool = False
    pointer: bool = False

    def __str__(self) -> str:
        return self.name + (f"<{', '.join(self.args)}>" if self.args else "")


@dataclass
class Attr:
    name: str
    args: list[str]


@dataclass
class Member:
    type: TypeName
    name: str
    array: str | None
    attrs: list[Attr]
    line: int


@dataclass
class Struct:
    name: str
    members: list[Member]


@dataclass
class GlobalConst:
    type: TypeName
    name: str
    array: str | None
    attrs: list[Attr]
    init: "Node | None"
    line: int


@dataclass
class Param:
    type: TypeName
    name: str
    attrs: list[Attr]
    line: int


@dataclass
class Function:
    stage: str                      # vertex / fragment / "" for a helper
    ret: TypeName
    name: str
    params: list[Param]
    body: "Block"
    template: list[str] = field(default_factory=list)


@dataclass
class Program:
    structs: dict[str, Struct]
    constants: list[GlobalConst]
    helpers: list[Function]
    entry: Function


# expression nodes
@dataclass
class Node:
    line: int


@dataclass
class Num(Node):
    text: str


@dataclass
class Name(Node):
    id: str


@dataclass
class Field(Node):
    obj: Node
    name: str


@dataclass
class Index(Node):
    obj: Node
    index: Node


@dataclass
class Call(Node):
    func: str
    args: list[Node]
    template: list[TypeName] = field(default_factory=list)


@dataclass
class Method(Node):
    obj: Node
    name: str
    args: list[Node]


@dataclass
class Unary(Node):
    op: str
    expr: Node


@dataclass
class Postfix(Node):
    op: str
    expr: Node


@dataclass
class Binary(Node):
    op: str
    left: Node
    right: Node


@dataclass
class Ternary(Node):
    cond: Node
    then: Node
    other: Node


@dataclass
class Assign(Node):
    op: str
    target: Node
    value: Node


@dataclass
class InitList(Node):
    items: list[Node]


@dataclass
class Construct(Node):
    """A constructor or conversion of a type with template arguments, e.g. vec<uint, 4>(x)."""
    type: TypeName
    args: list[Node]


# statements
@dataclass
class Decl(Node):
    type: TypeName
    names: list[tuple[str, str | None, Node | None]]      # (name, array size, initializer)
    attrs: list[Attr] = field(default_factory=list)       # constexpr sampler: its state


@dataclass
class ExprStmt(Node):
    expr: Node


@dataclass
class Block(Node):
    body: list[Node]


@dataclass
class If(Node):
    cond: Node
    then: Node
    other: Node | None


@dataclass
class While(Node):
    cond: Node
    body: Node


@dataclass
class DoWhile(Node):
    body: Node
    cond: Node


@dataclass
class For(Node):
    init: Node | None
    cond: Node | None
    step: Node | None
    body: Node


@dataclass
class Switch(Node):
    expr: Node
    body: Block


@dataclass
class Case(Node):
    value: Node | None              # None: default


@dataclass
class Jump(Node):
    kind: str                       # break / continue / discard
    value: Node | None = None


@dataclass
class Return(Node):
    value: Node | None


# -- parser ----------------------------------------------------------------------------------

SCALAR_TYPES = {"float", "half", "int", "uint", "short", "ushort", "bool", "char", "uchar",
                "uint32_t", "int32_t", "uint16_t", "int16_t", "void", "size_t"}
_VECTOR = re.compile(r"(float|half|int|uint|short|ushort|bool|char|uchar)([234])(?:x([234]))?$")
TEXTURE_TYPES = {"texture1d", "texture2d", "texture3d", "texturecube", "texture2d_array", "texturecube_array",
                 "texture2d_ms", "texture2d_ms_array", "depth2d", "depthcube", "depth2d_array",
                 "depthcube_array", "depth2d_ms", "texture_buffer", "texture1d_array"}
OTHER_TYPES = {"sampler", "vec", "matrix", "atomic_uint", "atomic_int"}
ADDRESS_SPACES = {"constant", "device", "thread", "threadgroup", "const", "static", "volatile"}


def is_type_name(name: str, structs) -> bool:
    return (name in SCALAR_TYPES or name in TEXTURE_TYPES or name in OTHER_TYPES
            or bool(_VECTOR.match(name)) or name in structs)


_PRECEDENCE = {
    "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6,
    "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10,
}
_ASSIGN = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}


class Parser:
    def __init__(self, text: str):
        self.text = text
        self.tokens = tokenize(self._preprocess(text))
        self.at = 0
        self.structs: dict[str, Struct] = {}
        self.template_types: set[str] = set()

    # Unity's MSL has two kinds of preprocessor lines: the includes, and `#if __METAL_VERSION__`
    # blocks around features of newer Metal versions; those are left out (the code works
    # without them, as on older Metal). Anything else is refused.
    @staticmethod
    def _preprocess(text: str) -> str:
        out, skipping = [], []
        for number, line in enumerate(text.split("\n"), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                directive = stripped[1:].strip()
                if directive.startswith("include"):
                    out.append("")
                elif directive.startswith("if") and "__METAL_VERSION__" in directive:
                    skipping.append(True)
                    out.append("")
                elif directive.startswith("else") and skipping:
                    skipping[-1] = not skipping[-1]
                    out.append("")
                elif directive.startswith("endif") and skipping:
                    skipping.pop()
                    out.append("")
                else:
                    raise MslError(f"line {number}: preprocessor directive {stripped!r} is not supported")
            elif any(skipping):
                out.append("")
            else:
                out.append(line)
        return "\n".join(out)

    # -- token helpers ------------------------------------------------------------------
    @property
    def tok(self) -> Token:
        return self.tokens[self.at]

    def peek(self, offset: int = 1) -> Token:
        return self.tokens[min(self.at + offset, len(self.tokens) - 1)]

    def next(self) -> Token:
        token = self.tokens[self.at]
        self.at += 1
        return token

    def accept(self, text: str) -> bool:
        if self.tok.text == text and self.tok.kind != "eof":
            self.at += 1
            return True
        return False

    def expect(self, text: str) -> Token:
        if self.tok.text != text:
            self.fail(f"expected {text!r}, found {self.tok.text!r}")
        return self.next()

    def ident(self) -> str:
        if self.tok.kind != "id":
            self.fail(f"expected a name, found {self.tok.text!r}")
        return self.next().text

    def fail(self, message: str):
        raise MslError(f"line {self.tok.line}: {message}")

    # -- top level ----------------------------------------------------------------------
    def program(self) -> Program:
        constants, helpers, entry = [], [], None
        while self.tok.kind != "eof":
            if self.accept(";"):
                continue
            if self.tok.text == "using":
                while not self.accept(";"):
                    self.next()
                continue
            if self.tok.text == "struct":
                struct = self.struct()
                self.structs[struct.name] = struct
                continue
            if self.tok.text in ("vertex", "fragment", "kernel"):
                if entry is not None:
                    self.fail("more than one entry function")
                stage = self.next().text
                if stage == "kernel":
                    self.fail("compute kernels are not supported")
                entry = self.function(stage)
                continue
            if self.tok.text == "template":
                helpers.append(self.template_function())
                continue
            if self.tok.text in ("inline", "static") and self._looks_like_function():
                self.next()
                helpers.append(self.function(""))
                continue
            if self.tok.text == "constant" or self.tok.text == "constexpr":
                constants.append(self.global_constant())
                continue
            if self._looks_like_function():
                helpers.append(self.function(""))
                continue
            self.fail(f"unexpected {self.tok.text!r} at the top level")
        if entry is None:
            raise MslError("no vertex or fragment entry function")
        return Program(self.structs, constants, helpers, entry)

    def _looks_like_function(self) -> bool:
        at = self.at
        while self.tokens[at].text in ("inline", "static"):
            at += 1
        if self.tokens[at].kind != "id":
            return False
        at += 1
        if self.tokens[at].text == "<":                     # vec<uint, N>
            depth = 0
            while True:
                text = self.tokens[at].text
                depth += text == "<"
                depth -= text == ">"
                at += 1
                if depth == 0 or self.tokens[at].kind == "eof":
                    break
        return self.tokens[at].kind == "id" and self.tokens[at + 1].text == "("

    def attrs(self) -> list[Attr]:
        out = []
        while self.tok.kind == "attr_open":
            self.next()
            while True:
                name = self.ident()
                args: list[str] = []
                if self.accept("("):
                    depth, buf = 0, []
                    while depth > 0 or self.tok.text != ")":
                        if self.tok.kind == "eof":
                            self.fail("unterminated attribute")
                        depth += self.tok.text == "("
                        depth -= self.tok.text == ")"
                        buf.append(self.next().text)
                    self.expect(")")
                    args = [arg for arg in "".join(
                        t if t != "," else "\0" for t in buf).split("\0")]
                out.append(Attr(name, args))
                if not self.accept(","):
                    break
            self.expect("]")
            self.expect("]")
        return out

    def type_name(self) -> TypeName:
        space, const = "", False
        while self.tok.text in ADDRESS_SPACES:
            word = self.next().text
            if word == "const":
                const = True
            elif word not in ("static", "volatile"):
                space = word
        if self.tok.text == "metal" and self.peek().text == "::":
            self.next()
            self.next()
        name = self.ident()
        args: list[str] = []
        if self.tok.text == "<" and (name in TEXTURE_TYPES or name in ("vec", "matrix")):
            self.next()
            depth, buf = 1, []
            while True:
                text = self.tok.text
                if text == "<":
                    depth += 1
                elif text == ">":
                    depth -= 1
                    if depth == 0:
                        self.next()
                        break
                elif text == ">>":
                    self.fail("nested templates are not supported")
                if self.tok.kind == "eof":
                    self.fail("unterminated template arguments")
                buf.append(self.next().text)
            args = [part.strip() for part in " ".join(buf).replace(" :: ", "::").split(",")]
        while self.tok.text == "const":
            self.next()
            const = True
        reference = self.accept("&")
        pointer = self.accept("*")
        return TypeName(name, args, space, const, reference, pointer)

    def struct(self) -> Struct:
        self.expect("struct")
        name = self.ident()
        self.expect("{")
        members = []
        while not self.accept("}"):
            line = self.tok.line
            mtype = self.type_name()
            mname = self.ident()
            array = None
            if self.accept("["):
                array = self.next().text
                self.expect("]")
            attrs = self.attrs()
            self.expect(";")
            members.append(Member(mtype, mname, array, attrs, line))
        self.expect(";")
        return Struct(name, members)

    def global_constant(self) -> GlobalConst:
        line = self.tok.line
        if self.accept("constexpr"):
            ctype = self.type_name()
            name = self.ident()
            if ctype.name != "sampler":
                self.fail(f"constexpr {ctype} is not supported")
            self.expect("(")
            depth, args = 1, []
            while depth:
                text = self.next().text
                depth += text == "("
                depth -= text == ")"
                args.append(text)
            self.expect(";")
            return GlobalConst(ctype, name, None, [Attr("constexpr_sampler", ["".join(args[:-1])])], None, line)
        ctype = self.type_name()
        name = self.ident()
        array = None
        if self.accept("["):
            array = self.next().text
            self.expect("]")
        attrs = self.attrs()
        init = None
        if self.accept("="):
            init = self.initializer()
        self.expect(";")
        return GlobalConst(ctype, name, array, attrs, init, line)

    def initializer(self) -> Node:
        if self.tok.text == "{":
            line = self.next().line
            items = []
            while not self.accept("}"):
                items.append(self.initializer())
                if not self.accept(","):
                    self.expect("}")
                    break
            return InitList(line, items)
        return self.assignment()

    def template_function(self) -> Function:
        self.expect("template")
        self.expect("<")
        names = []
        while not self.accept(">"):
            self.next()
            names.append(self.ident())
            self.accept(",")
        self.template_types = set(names)
        try:
            function = self.function("")
        finally:
            self.template_types = set()
        function.template = names
        return function

    def function(self, stage: str) -> Function:
        while self.tok.text in ("inline", "static"):
            self.next()
        ret = self.type_name()
        name = self.ident()
        self.expect("(")
        params = []
        while not self.accept(")"):
            line = self.tok.line
            ptype = self.type_name()
            pname = self.ident()
            attrs = self.attrs()
            params.append(Param(ptype, pname, attrs, line))
            if not self.accept(","):
                self.expect(")")
                break
        body = self.block()
        return Function(stage, ret, name, params, body)

    # -- statements ---------------------------------------------------------------------
    def block(self) -> Block:
        line = self.expect("{").line
        body = []
        while not self.accept("}"):
            if self.tok.kind == "eof":
                self.fail("unterminated block")
            body.append(self.statement())
        return Block(line, body)

    def _starts_declaration(self) -> bool:
        tok = self.tok
        if tok.text in ("const", "thread", "constant", "static"):
            return True
        if tok.kind != "id" or not (is_type_name(tok.text, self.structs) or tok.text in self.template_types):
            return False
        nxt = self.peek()
        if nxt.kind == "id":
            return True
        if tok.text in ("vec", "matrix") and nxt.text == "<":
            # vec<uint, 4> name ... vs vec<uint, 4>(x): find the closing '>'
            at = self.at + 1
            depth = 0
            while True:
                depth += self.tokens[at].text == "<"
                depth -= self.tokens[at].text == ">"
                at += 1
                if depth == 0:
                    break
            return self.tokens[at].kind == "id"
        return False

    def statement(self) -> Node:
        tok = self.tok
        line = tok.line
        if tok.text == "{":
            return self.block()
        if tok.text == "constexpr":
            const = self.global_constant()
            return Decl(line, const.type, [(const.name, None, None)], const.attrs)
        if tok.text == ";":
            self.next()
            return Block(line, [])
        if tok.text == "if":
            self.next()
            self.expect("(")
            cond = self.expression()
            self.expect(")")
            then = self.statement()
            other = self.statement() if self.accept("else") else None
            return If(line, cond, then, other)
        if tok.text == "while":
            self.next()
            self.expect("(")
            cond = self.expression()
            self.expect(")")
            return While(line, cond, self.statement())
        if tok.text == "do":
            self.next()
            body = self.statement()
            self.expect("while")
            self.expect("(")
            cond = self.expression()
            self.expect(")")
            self.expect(";")
            return DoWhile(line, body, cond)
        if tok.text == "for":
            self.next()
            self.expect("(")
            init = None if self.tok.text == ";" else (
                self.declaration() if self._starts_declaration() else ExprStmt(line, self.expression()))
            if isinstance(init, Decl):
                pass                                    # declaration consumed its ';'
            else:
                self.expect(";")
            cond = None if self.tok.text == ";" else self.expression()
            self.expect(";")
            step = None if self.tok.text == ")" else self.expression()
            self.expect(")")
            return For(line, init, cond, step, self.statement())
        if tok.text == "switch":
            self.next()
            self.expect("(")
            expr = self.expression()
            self.expect(")")
            return Switch(line, expr, self.block())
        if tok.text == "case":
            self.next()
            value = self.expression()
            self.expect(":")
            return Case(line, value)
        if tok.text == "default":
            self.next()
            self.expect(":")
            return Case(line, None)
        if tok.text in ("break", "continue"):
            self.next()
            self.expect(";")
            return Jump(line, tok.text)
        if tok.text == "return":
            self.next()
            value = None if self.tok.text == ";" else self.expression()
            self.expect(";")
            return Return(line, value)
        if tok.text == "discard_fragment" and self.peek().text == "(":
            self.next()
            self.expect("(")
            self.expect(")")
            self.expect(";")
            return Jump(line, "discard")
        if self._starts_declaration():
            return self.declaration()
        expr = self.expression()
        self.expect(";")
        return ExprStmt(line, expr)

    def declaration(self) -> Decl:
        line = self.tok.line
        dtype = self.type_name()
        names = []
        while True:
            name = self.ident()
            array = None
            if self.accept("["):
                array = self.next().text
                self.expect("]")
            init = None
            if self.accept("="):
                init = self.initializer()
            elif self.tok.text == "(":                   # C++ direct initialisation
                self.next()
                args = []
                while not self.accept(")"):
                    args.append(self.expression())
                    self.accept(",")
                init = Construct(line, dtype, args)
            names.append((name, array, init))
            if not self.accept(","):
                break
        self.expect(";")
        return Decl(line, dtype, names)

    # -- expressions --------------------------------------------------------------------
    def expression(self) -> Node:
        expr = self.assignment()
        if self.tok.text == ",":
            self.fail("the comma operator is not supported")
        return expr

    def assignment(self) -> Node:
        left = self.ternary()
        if self.tok.text in _ASSIGN:
            op = self.next()
            return Assign(op.line, op.text, left, self.assignment())
        return left

    def ternary(self) -> Node:
        cond = self.binary(1)
        if self.tok.text == "?":
            line = self.next().line
            then = self.assignment()
            self.expect(":")
            other = self.assignment()
            return Ternary(line, cond, then, other)
        return cond

    def binary(self, level: int) -> Node:
        left = self.unary()
        while True:
            op = self.tok.text
            prec = _PRECEDENCE.get(op)
            if prec is None or prec < level or self.tok.kind != "op":
                return left
            line = self.next().line
            right = self.binary(prec + 1)
            left = Binary(line, op, left, right)

    def unary(self) -> Node:
        tok = self.tok
        if tok.text in ("-", "+", "!", "~", "++", "--") and tok.kind == "op":
            self.next()
            return Unary(tok.line, tok.text, self.unary())
        if tok.text == "(" and self.peek().kind == "id" and is_type_name(self.peek().text, self.structs) \
                and self.peek(2).text == ")":
            self.next()
            ctype = self.type_name()
            self.expect(")")
            return Construct(tok.line, ctype, [self.unary()])
        return self.postfix(self.primary())

    def postfix(self, expr: Node) -> Node:
        while True:
            tok = self.tok
            if tok.text == ".":
                self.next()
                name = self.ident()
                if self.tok.text == "(":
                    expr = Method(tok.line, expr, name, self.arguments())
                else:
                    expr = Field(tok.line, expr, name)
            elif tok.text == "[" and tok.kind == "op":
                self.next()
                index = self.expression()
                self.expect("]")
                expr = Index(tok.line, expr, index)
            elif tok.text in ("++", "--"):
                self.next()
                expr = Postfix(tok.line, tok.text, expr)
            else:
                return expr

    def arguments(self) -> list[Node]:
        self.expect("(")
        args = []
        while not self.accept(")"):
            args.append(self.assignment())
            if not self.accept(","):
                self.expect(")")
                break
        return args

    def primary(self) -> Node:
        tok = self.tok
        if tok.kind == "num":
            self.next()
            return Num(tok.line, tok.text)
        if tok.text == "(":
            self.next()
            expr = self.assignment()
            self.expect(")")
            return expr
        if tok.kind == "id":
            if tok.text in ("true", "false"):
                self.next()
                return Num(tok.line, tok.text)
            if tok.text in ("precise", "fast", "metal") and self.peek().text == "::":
                self.next()
                self.next()
                return self.primary()
            if tok.text in ("vec", "matrix") and self.peek().text == "<":
                ctype = self.type_name()
                return Construct(tok.line, ctype, self.arguments())
            if tok.text in ("as_type", "static_cast", "reinterpret_cast") and self.peek().text == "<":
                self.next()
                self.expect("<")
                target = self.type_name()
                self.expect(">")
                return Call(tok.line, tok.text, self.arguments(), [target])
            self.next()
            if self.tok.text == "(":
                return Call(tok.line, tok.text, self.arguments())
            return Name(tok.line, tok.text)
        self.fail(f"unexpected {tok.text!r} in an expression")


def parse(text: str) -> Program:
    return Parser(text).program()
