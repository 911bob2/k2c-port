# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed view of single Unity objects, using UnityPy's type layout database.

Player builds carry no type information, so the layout of each class for a given Unity
version comes from UnityPy (MIT), which ships a database of them. Only the decode and encode
of one object's bytes is delegated; reading and writing the files stays in ``k2c.sfile``.

Every edit goes through :func:`edit`, which first checks that decoding and re-encoding the
untouched object reproduces its bytes exactly. A layout that does not fit this Unity version
is therefore reported instead of silently corrupting data.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable

CLASS_BUILD_SETTINGS = 141
CLASS_GRAPHICS_SETTINGS = 30
CLASS_PLAYER_SETTINGS = 129
CLASS_SHADER = 48
CLASS_TEXTURE2D = 28
CLASS_MONO_SCRIPT = 115


class LayoutError(ValueError):
    pass


def _unitypy():
    try:
        import UnityPy  # noqa: F401
        from UnityPy.helpers import Tpk, TypeTreeHelper
        from UnityPy.helpers.UnityVersion import UnityVersion
        from UnityPy.streams import EndianBinaryReader, EndianBinaryWriter
    except ImportError as error:  # pragma: no cover - environment problem
        raise LayoutError("the UnityPy package is required for data conversion "
                          "(pip install -r requirements.txt)") from error
    return Tpk, TypeTreeHelper, UnityVersion, EndianBinaryReader, EndianBinaryWriter


@lru_cache(maxsize=None)
def _node(class_id: int, unity_version: str):
    tpk, _, version_type, _, _ = _unitypy()
    try:
        return tpk.get_typetree_node(class_id, version_type.from_str(unity_version))
    except Exception as error:
        raise LayoutError(f"no type layout for class {class_id} in Unity {unity_version}: {error}") from error


def decode(class_id: int, unity_version: str, raw: bytes, little_endian: bool = True) -> dict[str, Any]:
    _, helper, _, reader_type, _ = _unitypy()
    reader = reader_type(raw, endian="<" if little_endian else ">")
    try:
        return helper.read_typetree(_node(class_id, unity_version), reader, as_dict=True, byte_size=len(raw),
                                    check_read=True)
    except LayoutError:
        raise
    except Exception as error:
        raise LayoutError(f"class {class_id} does not decode with the Unity {unity_version} layout: {error}") from error


def encode(class_id: int, unity_version: str, value: dict[str, Any], little_endian: bool = True) -> bytes:
    _, helper, _, _, writer_type = _unitypy()
    writer = writer_type(endian="<" if little_endian else ">")
    helper.write_typetree(value, _node(class_id, unity_version), writer)
    return bytes(writer.bytes)


def edit(class_id: int, unity_version: str, raw: bytes, change: Callable[[dict[str, Any]], None],
         little_endian: bool = True) -> bytes:
    """Decode an object, check the layout by round trip, apply ``change`` to the dict, encode."""
    value = decode(class_id, unity_version, raw, little_endian)
    if encode(class_id, unity_version, value, little_endian) != raw:
        raise LayoutError(f"class {class_id}: the Unity {unity_version} layout does not reproduce the object's "
                          f"bytes, refusing to edit it")
    change(value)
    return encode(class_id, unity_version, value, little_endian)
