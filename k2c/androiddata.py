# SPDX-License-Identifier: AGPL-3.0-or-later
"""Convert a desktop player's data folder into the data of an Android player build.

The scenes, assets, textures and audio of a desktop build are the same serialized data an
Android build has. What differs is a small, well-defined set of platform markers and settings,
changed here (the shader programs are handled separately, see ``k2c.shaders``):

* every SerializedFile is retargeted to the Android platform id;
* the engine's built-in resources come from the Android player instead of the desktop one;
* the graphics API list and shader platform in the global settings name an Android API;
* managed assemblies are replaced by the IL2CPP metadata and resources;
* the small text files beside the data are adjusted.

Large raw files (texture and audio payloads) are hard-linked, not copied, when possible.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import textures, unitytypes
from .androidsdk import ToolError
from .sfile import SerializedFile, is_serialized_file
from .unity import UnityEditor

PLATFORM_ANDROID = 13
# UnityEngine.Rendering.GraphicsDeviceType, in the order the player tries them: "vulkan" lists
# Vulkan first and OpenGL ES 3 as the fallback for devices without (usable) Vulkan.
GRAPHICS_APIS = {"gles3": [11], "vulkan": [21, 11]}
SHADER_PLATFORMS = {"gles3": [9], "vulkan": [18, 9]}   # ShaderCompilerPlatform, one define entry each
GRAPHICS_API = {name: apis[0] for name, apis in GRAPHICS_APIS.items()}             # the first API tried
SHADER_PLATFORM = {name: platforms[0] for name, platforms in SHADER_PLATFORMS.items()}
DEFAULT_RESOURCES = Path("Resources") / "unity default resources"
BOOT_CONFIG_DROPPED = ("build-guid", "gfx-threading-mode")


@dataclass
class Converted:
    data: Path                                   # goes to assets/bin/Data
    streaming: Path | None                       # goes to assets/
    retargeted: list[str] = field(default_factory=list)
    linked: int = 0
    copied: int = 0
    notes: list[str] = field(default_factory=list)


def _place(source: Path, target: Path, result: Converted) -> None:
    """Hard-link a file into the output, falling back to a copy across volumes."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
        result.linked += 1
    except OSError:
        shutil.copyfile(source, target)
        result.copied += 1


def _global_settings(file: SerializedFile, graphics: str, result: Converted) -> dict[int, bytes]:
    """New bytes for the settings objects that name the graphics API."""
    replacements: dict[int, bytes] = {}

    def set_api(build: dict) -> None:
        result.notes.append(f"graphics APIs {build['m_GraphicsAPIs']} -> {GRAPHICS_APIS[graphics]}")
        build["m_GraphicsAPIs"] = list(GRAPHICS_APIS[graphics])

    def set_shader_platform(settings: dict) -> None:
        entries = settings["m_ShaderDefinesPerShaderCompiler"]
        if not entries:
            raise ToolError("GraphicsSettings has no shader define entry to retarget")
        result.notes.append(f"shader define platforms {[e['shaderPlatform'] for e in entries]} "
                            f"-> {SHADER_PLATFORMS[graphics]}")
        new = []
        for platform in SHADER_PLATFORMS[graphics]:
            entry = copy.deepcopy(entries[0])
            entry["shaderPlatform"] = platform
            new.append(entry)
        settings["m_ShaderDefinesPerShaderCompiler"] = new

    for class_id, change in ((unitytypes.CLASS_BUILD_SETTINGS, set_api),
                             (unitytypes.CLASS_GRAPHICS_SETTINGS, set_shader_platform)):
        entries = file.by_class(class_id)
        if len(entries) != 1:
            raise ToolError(f"{file.name}: expected one object of class {class_id}, found {len(entries)}")
        entry = entries[0]
        replacements[entry.path_id] = unitytypes.edit(class_id, file.unity_version, file.object_bytes(entry), change,
                                                      file.little_endian)
    return replacements


def convert(data_dir: Path, il2cpp_out: Path, editor: UnityEditor, out: Path, graphics: str = "gles3",
            object_replacements: dict[str, dict[int, bytes]] | None = None) -> Converted:
    """Write the Android data for ``data_dir`` (a desktop player's data folder) into ``out``.

    ``il2cpp_out`` is the output folder of ``k2c.il2cpp.build``. ``object_replacements`` maps a
    data file's relative path to new object bytes by path id (used for converted shaders).
    """
    if graphics not in GRAPHICS_APIS:
        raise ToolError(f"unknown graphics API '{graphics}' (known: {', '.join(GRAPHICS_APIS)})")
    data_dir, out = Path(data_dir), Path(out)
    object_replacements = dict(object_replacements or {})
    summary_file = Path(il2cpp_out) / "il2cpp.json"
    managed = Path(il2cpp_out) / "Data" / "Managed"
    if not summary_file.is_file() or not (managed / "Metadata" / "global-metadata.dat").is_file():
        raise ToolError(f"{il2cpp_out} is not the output of an IL2CPP build (run `k2c il2cpp` first)")
    compiled_assemblies = set(json.loads(summary_file.read_text(encoding="utf-8"))["assemblies"])

    shutil.rmtree(out, ignore_errors=True)
    result = Converted(out / "Data", None)
    result.data.mkdir(parents=True)
    texture_converter = textures.TextureConverter(data_dir, result.data)

    for source in sorted(p for p in data_dir.rglob("*") if p.is_file()):
        relative = source.relative_to(data_dir)
        top = relative.parts[0]
        if top == "Managed":
            continue
        if top == "StreamingAssets":
            result.streaming = out / "StreamingAssets"
            _place(source, result.streaming / Path(*relative.parts[1:]), result)
            continue
        target = result.data / relative
        if relative == DEFAULT_RESOURCES:
            android_copy = editor.android_player / "Data" / DEFAULT_RESOURCES
            if not android_copy.is_file():
                raise ToolError(f"{android_copy} is missing from the Unity install")
            _place(android_copy, target, result)
            result.notes.append("built-in resources taken from the Android player")
        elif is_serialized_file(source):
            file = SerializedFile.load(source)
            replacements = dict(object_replacements.pop(relative.as_posix(), {}))
            if relative.as_posix() == "globalgamemanagers":
                replacements.update(_global_settings(file, graphics, result))
            replacements.update(texture_converter.convert_file(file))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.rewrite(replacements, platform=PLATFORM_ANDROID))
            result.retargeted.append(relative.as_posix())
        elif relative.as_posix() == "boot.config":
            lines = [line for line in source.read_text(encoding="utf-8").splitlines()
                     if line.strip() and line.split("=", 1)[0].strip() not in BOOT_CONFIG_DROPPED]
            target.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="\n")
        elif relative.as_posix() == "ScriptingAssemblies.json":
            listing = json.loads(source.read_text(encoding="utf-8"))
            kept = [(name, kind) for name, kind in zip(listing["names"], listing["types"]) if name in compiled_assemblies]
            dropped = sorted(set(listing["names"]) - {name for name, _ in kept})
            listing["names"], listing["types"] = [name for name, _ in kept], [kind for _, kind in kept]
            target.write_text(json.dumps(listing, separators=(",", ":")), encoding="utf-8")
            if dropped:
                result.notes.append(f"assemblies not on Android removed from the script assembly list: {', '.join(dropped)}")
        else:
            _place(source, target, result)
    texture_converter.close()
    if texture_converter.converted:
        result.notes.append(f"{len(texture_converter.converted)} desktop-compressed textures decoded to RGBA32 "
                            f"(+{texture_converter.added_bytes / 2**20:.0f} MiB)")
    if object_replacements:
        raise ToolError(f"object replacements for files that are not in the data: {', '.join(object_replacements)}")

    shutil.copytree(managed, result.data / "Managed")
    # The player keeps this id beside its extracted IL2CPP files and re-extracts when it changes.
    (result.data / "unity_app_guid").write_text(str(uuid.uuid4()), encoding="ascii")
    return result
