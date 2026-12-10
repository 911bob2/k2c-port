# SPDX-License-Identifier: AGPL-3.0-or-later
"""Convert a desktop player's data folder into the data of a Unity WebGL player.

The WebGL counterpart of :mod:`k2c.androiddata` (same per-file changes, other values):

* every SerializedFile is retargeted to the WebGL platform id (``BuildTarget.WebGL`` = 20);
* the graphics API list names OpenGL ES 3 (= WebGL 2) only and the shader define entry the
  GLES3 shader platform (9), as the Android ``gles3`` build; shader programs from ``k2c.shaders``;
* block-compressed textures are decoded to RGBA32, as for Android (one data set for all devices);
* the built-in resources come from the WebGL module (``unity default resources webgl``);
* the IL2CPP metadata goes to ``Il2CppData/Metadata/global-metadata.dat`` (the WebGL player's
  ``PlayerIl2CppDataDir``), not ``Managed``;
* ``boot.config`` loses the settings a single-threaded browser player has no use for.

The output is a folder laid out exactly as the player's Emscripten file system sees it (the
player's working directory is ``/``), and :func:`pack` writes such a folder (or any list of
files) as a ``UnityWebData1.0`` container, the ``.data`` format of Unity's loader.

Audio: the ``.resource`` files hold FSB5 sound banks the WebGL player cannot decode, and the big
one (1.4 GB) must not go through Unity's loader. Until the audio delivery exists, files above
``max_resource_bytes`` are written empty (or left out), smaller ones are kept as they are.
"""
from __future__ import annotations

import argparse
import json
import shutil
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from . import textures, unitytypes
from .androiddata import Converted, _global_settings, _place
from .androidsdk import ToolError
from .sfile import SerializedFile, is_serialized_file

PLATFORM_WEBGL = 20
GRAPHICS = "gles3"                      # GRAPHICS_APIS [11] = OpenGLES3 (WebGL 2), SHADER_PLATFORMS [9]
DEFAULT_RESOURCES = "Resources/unity default resources"
BUILTIN_EXTRA = "Resources/unity_builtin_extra"
IL2CPP_DATA = "Il2CppData"
BOOT_CONFIG_DROPPED = ("gfx-threading-mode",)
MAX_RESOURCE_BYTES = 64 * 2**20
MAGIC = b"UnityWebData1.0\0"


# -- UnityWebData1.0 ---------------------------------------------------------------------------
def header_size(names: list[str]) -> int:
    return len(MAGIC) + 4 + sum(12 + len(name.encode("utf-8")) for name in names)


def pack(entries: list[tuple[str, Path | bytes]], out: Path, chunk: int = 16 * 2**20) -> dict:
    """Write ``entries`` (container path, file or bytes) as a UnityWebData1.0 file.

    Layout (all little-endian u32): magic, header size, then per entry offset, size, path
    length and the UTF-8 path; then the contents in entry order, unpadded.
    """
    names = [name for name, _ in entries]
    if len(set(names)) != len(names):
        raise ToolError("duplicate paths in the data container")
    for name in names:
        if not name or name.startswith("/") or "\\" in name:
            raise ToolError(f"bad container path {name!r}")
    sizes = [len(src) if isinstance(src, (bytes, bytearray)) else Path(src).stat().st_size for _, src in entries]
    offset = header_size(names)
    if offset + sum(sizes) >= 2**32:
        raise ToolError("a UnityWebData1.0 container cannot exceed 4 GiB")
    header = bytearray(MAGIC + struct.pack("<I", offset))
    for name, size in zip(names, sizes):
        encoded = name.encode("utf-8")
        header += struct.pack("<III", offset, size, len(encoded)) + encoded
        offset += size
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as handle:
        handle.write(header)
        for (_, src), size in zip(entries, sizes):
            if isinstance(src, (bytes, bytearray)):
                handle.write(src)
                continue
            with open(src, "rb") as source:
                copied = 0
                while True:
                    block = source.read(chunk)
                    if not block:
                        break
                    handle.write(block)
                    copied += len(block)
            if copied != size:
                raise ToolError(f"{src} changed size while it was packed")
    return {"bytes": offset, "entries": len(entries)}


def read_index(path: Path) -> list[tuple[str, int, int]]:
    """(path, offset, size) of every entry of a UnityWebData1.0 file."""
    with open(path, "rb") as handle:
        if handle.read(16) != MAGIC:
            raise ToolError(f"{path} is not a UnityWebData1.0 file")
        (size,) = struct.unpack("<I", handle.read(4))
        header, pos, entries = handle.read(size - 20), 0, []
    while pos < len(header):
        offset, length, name_length = struct.unpack_from("<III", header, pos)
        pos += 12
        entries.append((header[pos:pos + name_length].decode("utf-8"), offset, length))
        pos += name_length
    return entries


def folder_entries(folder: Path) -> list[tuple[str, Path]]:
    """Every file under ``folder`` with its container path; ``boot.config`` first."""
    files = sorted((p.relative_to(folder).as_posix(), p) for p in Path(folder).rglob("*") if p.is_file())
    return sorted(files, key=lambda item: (item[0] != "boot.config", item[0]))


# -- data.unity3d (uncompressed UnityFS archive) -------------------------------------------------
UNITYFS_BLOCK = 128 * 1024
NODE_SERIALIZED = 4


def write_unityfs(entries: list[tuple[str, Path, bool]], out: Path, unity_version: str,
                  block: int = UNITYFS_BLOCK) -> dict:
    """An uncompressed UnityFS (format 8) archive of ``entries`` (name, file, is serialized file),
    the layout of the ``data.unity3d`` a player build can hold instead of loose files."""
    sizes = [Path(src).stat().st_size for _, src, _ in entries]
    total = sum(sizes)
    blocks = [min(block, total - at) for at in range(0, total, block)]
    info = bytearray(16) + struct.pack(">i", len(blocks))
    for size in blocks:
        info += struct.pack(">IIH", size, size, 0)
    info += struct.pack(">i", len(entries))
    offset = 0
    for (name, _, serialized), size in zip(entries, sizes):
        info += struct.pack(">qqI", offset, size, NODE_SERIALIZED if serialized else 0) + name.encode("utf-8") + b"\0"
        offset += size
    header = bytearray(b"UnityFS\0" + struct.pack(">I", 8) + b"5.x.x\0" + unity_version.encode("ascii") + b"\0")
    fixed = len(header) + 8 + 12
    start_info = (fixed + 15) & ~15
    start_data = (start_info + len(info) + 15) & ~15
    file_size = start_data + total
    flags = 0x40 | 0x200                    # blocks and directory combined; padding before the data
    header += struct.pack(">qIII", file_size, len(info), len(info), flags)
    with open(out, "wb") as handle:
        handle.write(header + b"\0" * (start_info - len(header)))
        handle.write(info + b"\0" * (start_data - start_info - len(info)))
        for _, src, _ in entries:
            with open(src, "rb") as source:
                shutil.copyfileobj(source, handle, 16 * 2**20)
    return {"bytes": file_size, "nodes": len(entries), "blocks": len(blocks)}


def archive_tree(tree: Path, unity_version: str) -> dict:
    """Move the top-level serialized files and their .resS/.resource streams of a converted tree
    into ``data.unity3d`` (built-in resources, metadata and small text files stay loose)."""
    tree = Path(tree)
    members = []
    for path in sorted(tree.iterdir()):
        if path.is_file() and (is_serialized_file(path) or path.suffix in (".resS", ".resource")):
            members.append((path.name, path, is_serialized_file(path)))
    info = write_unityfs(members, tree / "data.unity3d", unity_version)
    for _, path, _ in members:
        path.unlink()
    return info


# -- conversion --------------------------------------------------------------------------------
CLASS_UNITY_CONNECT_SETTINGS = 310
#: Members the WebGL player's serialization leaves out, per class: their code lives in engine
#: modules the WebGL player does not have (read from the player's own Transfer functions).
WEBGL_ABSENT_MEMBERS = {CLASS_UNITY_CONNECT_SETTINGS: ("InsightsSettings",)}


def drop_members(class_id: int, unity_version: str, raw: bytes, members: tuple[str, ...],
                 little_endian: bool = True) -> bytes:
    """Re-encode an object without the top-level ``members`` (checked by round trip first)."""
    from UnityPy.helpers.TypeTreeNode import TYPETREENODE_KEYS
    value = unitytypes.decode(class_id, unity_version, raw, little_endian)
    if unitytypes.encode(class_id, unity_version, value, little_endian) != raw:
        raise ToolError(f"class {class_id}: the Unity {unity_version} layout does not reproduce the object")
    full = unitytypes._node(class_id, unity_version)
    missing = set(members) - {child.m_Name for child in full.m_Children}
    if missing:
        raise ToolError(f"class {class_id} has no member {', '.join(sorted(missing))}")
    # A new root node (the cached one stays as it is) sharing the kept children.
    fields = {key: getattr(full, key) for key in TYPETREENODE_KEYS}
    fields["m_Children"] = [child for child in full.m_Children if child.m_Name not in members]
    node = type(full)(**fields)
    _, helper, _, _, writer_type = unitytypes._unitypy()
    writer = writer_type(endian="<" if little_endian else ">")
    helper.write_typetree({k: v for k, v in value.items() if k not in members}, node, writer)
    return bytes(writer.bytes)


@dataclass
class InlineTextureConverter(textures.TextureConverter):
    """The Android texture converter, keeping decoded pixels in memory for :func:`inline_textures`
    instead of writing them to a stream file (the WebGL player reads no texture streams)."""

    def __post_init__(self):
        self.pending: dict[int, bytes] = {}
        self._appended = 0

    def _append(self, pixels: bytes) -> int:
        key = self._appended                 # a key, not an offset: only used to find the pixels again
        self._appended += 1
        self.pending[key] = pixels
        self.added_bytes += len(pixels)
        return key


def inline_textures(file: SerializedFile, replacements: dict[int, bytes], source_dir: Path,
                    pending: dict[int, bytes]) -> int:
    """Move the pixels of every streamed 2D texture of ``file`` into the object ("image data").

    The WebGL player has no asynchronous upload: its Texture2D reader ignores ``m_StreamData``
    and reports "The image data of Texture ... has an unexpected size (expected N, got 0)", and
    the first scene then never finishes loading. A WebGL build from the editor stores texture
    pixels inline, so the converted data does too. Returns the number of bytes moved.
    """
    moved = 0
    handles: dict[str, object] = {}
    try:
        for entry in file.by_class(unitytypes.CLASS_TEXTURE2D):
            raw = replacements.get(entry.path_id) or file.object_bytes(entry)
            value = unitytypes.decode(unitytypes.CLASS_TEXTURE2D, file.unity_version, raw, file.little_endian)
            stream = value["m_StreamData"]
            if not stream["size"]:
                continue
            if stream["path"] == textures.STREAM_NAME:
                data = pending.pop(stream["offset"])
            else:
                name = Path(stream["path"]).name
                if name not in handles:
                    if not (source_dir / name).is_file():
                        raise ToolError(f"{file.name}:{value['m_Name']}: stream file {stream['path']} not found")
                    handles[name] = open(source_dir / name, "rb")
                handles[name].seek(stream["offset"])
                data = handles[name].read(stream["size"])
            if len(data) != stream["size"] or len(value["image data"]):
                raise ToolError(f"{file.name}:{value['m_Name']}: unexpected texture stream layout")
            value["image data"] = data
            value["m_StreamData"] = {"offset": 0, "size": 0, "path": ""}
            replacements[entry.path_id] = unitytypes.encode(unitytypes.CLASS_TEXTURE2D, file.unity_version, value,
                                                            file.little_endian)
            moved += len(data)
    finally:
        for handle in handles.values():
            handle.close()
    for entry in file.objects:
        if entry.class_id != unitytypes.CLASS_TEXTURE2D and b".resS" in file.object_bytes(entry):
            raise ToolError(f"{file.name}: object {entry.path_id} (class {entry.class_id}) refers to a stream "
                            "file; only texture streams are inlined for WebGL")
    return moved


def boot_config(text: str) -> str:
    lines = [line for line in text.splitlines()
             if line.strip() and line.split("=", 1)[0].strip() not in BOOT_CONFIG_DROPPED]
    return "".join(line + "\n" for line in lines)


def convert(data_dir: Path, il2cpp_data: Path, default_resources: Path, out: Path,
            object_replacements: dict[str, dict[int, bytes]] | None = None,
            compiled_assemblies: set[str] | None = None, max_resource_bytes: int | None = MAX_RESOURCE_BYTES,
            omit_large_resources: bool = False, only: set[str] | None = None) -> Converted:
    """Write the WebGL player's file tree for ``data_dir`` into ``out``.

    ``il2cpp_data``: il2cpp's data folder (``Metadata/global-metadata.dat`` ...).
    ``default_resources``: the WebGL module's ``unity default resources webgl``.
    ``only``: if given, just these data-relative paths (plus boot.config, the metadata and the
    built-in resources), for experiments with a partial data set.
    """
    data_dir, out, il2cpp_data = Path(data_dir), Path(out), Path(il2cpp_data)
    object_replacements = dict(object_replacements or {})
    if not (il2cpp_data / "Metadata" / "global-metadata.dat").is_file():
        raise ToolError(f"{il2cpp_data} has no Metadata/global-metadata.dat (run the il2cpp step first)")
    if not Path(default_resources).is_file():
        raise ToolError(f"{default_resources} is missing")

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    result = Converted(out, None)
    texture_converter = InlineTextureConverter(data_dir, out)
    inlined = 0
    for source in sorted(p for p in data_dir.rglob("*") if p.is_file()):
        relative = source.relative_to(data_dir).as_posix()
        top = relative.split("/", 1)[0]
        if top == "Managed":
            continue
        if top == "StreamingAssets":            # fetched by URL on the web (streamingAssetsUrl)
            result.streaming = Path(out.parent / "StreamingAssets")
            _place(source, result.streaming / relative.split("/", 1)[1], result)
            continue
        if only is not None and relative not in only and relative not in ("boot.config", DEFAULT_RESOURCES):
            object_replacements.pop(relative, None)
            continue
        target = out / relative
        if relative == DEFAULT_RESOURCES:
            _place(Path(default_resources), target, result)
            result.notes.append("built-in resources taken from the WebGL module")
        elif is_serialized_file(source):
            file = SerializedFile.load(source)
            replacements = dict(object_replacements.pop(relative, {}))
            if relative == "globalgamemanagers":
                replacements.update(_global_settings(file, GRAPHICS, result))
                for class_id, members in WEBGL_ABSENT_MEMBERS.items():
                    for entry in file.by_class(class_id):
                        replacements[entry.path_id] = drop_members(class_id, file.unity_version,
                                                                   file.object_bytes(entry), members, file.little_endian)
                        result.notes.append(f"class {class_id}: {', '.join(members)} removed (not in the WebGL player)")
            replacements.update(texture_converter.convert_file(file))
            inlined += inline_textures(file, replacements, data_dir, texture_converter.pending)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.rewrite(replacements, platform=PLATFORM_WEBGL))
            result.retargeted.append(relative)
            if relative == BUILTIN_EXTRA:      # the editor ships it as Data/Resources/... (unverified which)
                _place(target, out / "Data" / BUILTIN_EXTRA, result)
        elif relative == "boot.config":
            target.write_text(boot_config(source.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
        elif relative == "ScriptingAssemblies.json" and compiled_assemblies is not None:
            listing = json.loads(source.read_text(encoding="utf-8"))
            kept = [(n, k) for n, k in zip(listing["names"], listing["types"]) if n in compiled_assemblies]
            dropped = sorted(set(listing["names"]) - {n for n, _ in kept})
            listing["names"], listing["types"] = [n for n, _ in kept], [k for _, k in kept]
            target.write_text(json.dumps(listing, separators=(",", ":")), encoding="utf-8")
            if dropped:
                result.notes.append(f"assemblies not compiled removed from the script assembly list: {', '.join(dropped)}")
        elif source.suffix == ".resS":
            continue                            # texture streams: inlined into their textures (above)
        elif source.suffix == ".resource" and max_resource_bytes is not None and source.stat().st_size > max_resource_bytes:
            if not omit_large_resources:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"")
            result.notes.append(f"{relative} ({source.stat().st_size / 2**20:.0f} MiB of audio) "
                                f"{'left out' if omit_large_resources else 'written empty'}")
        else:
            _place(source, target, result)
    texture_converter.close()
    if texture_converter.pending:
        raise ToolError(f"{len(texture_converter.pending)} decoded textures were not inlined")
    if inlined:
        result.notes.append(f"texture streams (.resS) inlined into their textures: {inlined / 2**20:.0f} MiB")
    if texture_converter.converted:
        result.notes.append(f"{len(texture_converter.converted)} desktop-compressed textures decoded to RGBA32 "
                            f"(+{texture_converter.added_bytes / 2**20:.0f} MiB)")
    if object_replacements:
        raise ToolError(f"object replacements for files that are not in the data: {', '.join(object_replacements)}")
    shutil.copytree(il2cpp_data, out / IL2CPP_DATA)
    return result


def main(argv: list[str] | None = None) -> int:
    """Convert the game's data for the WebGL player and pack it (smoke tests)."""
    parser = argparse.ArgumentParser(prog="python -m k2c.webdata", description=main.__doc__)
    parser.add_argument("--build-work", type=Path, required=True,
                        help="the per-variant work folder of k2c.webbuild (holds il2cpp/data and linked/)")
    parser.add_argument("--tree", type=Path, required=True, help="folder for the converted file tree")
    parser.add_argument("--data-file", type=Path, help="UnityWebData1.0 file to write from the tree")
    parser.add_argument("--webgl", type=Path, help="WebGL Build Support module folder")
    parser.add_argument("--no-shaders", action="store_true")
    parser.add_argument("--only", nargs="*", help="data-relative paths to include (default: all)")
    parser.add_argument("--max-resource-mib", type=int, default=MAX_RESOURCE_BYTES // 2**20)
    parser.add_argument("--omit-large-resources", action="store_true")
    parser.add_argument("--pack-only", action="store_true", help="only pack an existing tree")
    parser.add_argument("--archive", action="store_true",
                        help="put the serialized files and streams into one data.unity3d instead of loose files")
    args = parser.parse_args(argv)
    try:
        if not args.pack_only:
            from . import steam
            from .unity import UnityEditor, data_unity_version
            copy = steam.find_copy()
            if copy is None or copy.macos_data is None:
                raise ToolError("the game's macOS build was not found in your Steam library")
            data = copy.macos_data
            editor = UnityEditor.locate(data_unity_version(data))
            webgl = editor.webgl_support(args.webgl)
            replacements = None
            if not args.no_shaders:
                from . import shaders
                replacements, report = shaders.convert_data(data, fill_outputs=shaders.WEBGL_OUTPUTS)
                print("webdata: " + "; ".join(report.summary().splitlines()[:2]))
            linked = json.loads((args.build_work / "unitylinker.json").read_text(encoding="utf-8"))
            only = set(args.only) if args.only is not None else None
            if only is not None and replacements:
                replacements = {k: v for k, v in replacements.items() if k in only}
            result = convert(data, args.build_work / "il2cpp" / "data",
                             webgl / "BuildTools" / "Resources" / "unity default resources webgl", args.tree,
                             replacements, set(linked["assemblies"]), args.max_resource_mib * 2**20,
                             args.omit_large_resources, only)
            for note in result.notes:
                print(f"  {note}")
            if args.archive:
                info = archive_tree(args.tree, data_unity_version(data))
                print(f"webdata: data.unity3d {info['bytes'] / 2**20:.0f} MiB, {info['nodes']} files")
        if args.data_file:
            packed = pack(folder_entries(args.tree), args.data_file)
            print(f"webdata: {args.data_file} {packed['bytes'] / 2**20:.0f} MiB, {packed['entries']} files")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
