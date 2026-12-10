# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal reader for Valve's text KeyValues format (appmanifest_*.acf, libraryfolders.vdf)."""
from __future__ import annotations

import re

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|//[^\n]*')
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), text)


def loads(text: str) -> dict:
    """Parse KeyValues text into nested dicts. Repeated keys keep the last value."""
    tokens = []
    for match in _TOKEN.finditer(text):
        if match.group(1) is not None:
            tokens.append(("s", _unescape(match.group(1))))
        elif match.group(2):
            tokens.append((match.group(2), None))

    position = 0

    def parse_object(depth: int) -> dict:
        nonlocal position
        result: dict = {}
        while position < len(tokens):
            kind, value = tokens[position]
            if kind == "}":
                if depth == 0:
                    raise ValueError("unbalanced '}' in KeyValues text")
                position += 1
                return result
            if kind != "s":
                raise ValueError("expected a key in KeyValues text")
            key = value
            position += 1
            if position >= len(tokens):
                raise ValueError(f"key '{key}' has no value")
            kind, value = tokens[position]
            position += 1
            if kind == "s":
                result[key] = value
            elif kind == "{":
                result[key] = parse_object(depth + 1)
            else:
                raise ValueError(f"unexpected '{kind}' after key '{key}'")
        if depth:
            raise ValueError("unterminated '{' in KeyValues text")
        return result

    return parse_object(0)


def load(path) -> dict:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return loads(handle.read())
