# SPDX-License-Identifier: AGPL-3.0-or-later
"""Report which build prerequisites are present on this machine.

``python -m k2c doctor`` checks what the Android build needs, ``--target web`` what the browser
build and its tests need, ``--target all`` both.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _version(cmd: list[str]) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (out.stdout or out.stderr).strip().splitlines()
    return text[0] if text else ""


def _tools(*names_and_commands: tuple[str, list[str]]) -> list[tuple[str, bool, str]]:
    rows = []
    for name, cmd in names_and_commands:
        found = shutil.which(cmd[0]) is not None or cmd[0] == sys.executable
        rows.append((name, found, (_version(cmd) or "not found") if found else "not found"))
    return rows


def checks(target: str = "android") -> list[tuple[str, bool, str]]:
    """Rows of (name, present, detail) for ``target``: "android", "web" or "all"."""
    rows = _tools(("python", [sys.executable, "--version"]), ("git", ["git", "--version"]),
                  ("dotnet", ["dotnet", "--version"]))
    if target in ("android", "all"):
        rows += _android_checks()
    if target in ("web", "all"):
        rows += _web_checks(with_common=target == "web")
    return rows


def _web_checks(with_common: bool = True) -> list[tuple[str, bool, str]]:
    """What the browser build needs (the game copy, Unity with WebGL Build Support; ffmpeg only when
    the copy has no Unity player for the audio's setup headers) and what only its tests need
    (Chrome, Node, Go for the relay)."""
    from . import steam, webaudio
    from .androidsdk import ToolError
    from .unity import UnityEditor, data_unity_version
    rows: list[tuple[str, bool, str]] = []
    ffmpeg = shutil.which("ffmpeg")
    encoders = ""
    if ffmpeg:
        try:
            encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True,
                                      timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            encoders = ""
    copy = steam.find_copy()
    # The audio's setup headers come from the game copy's own Unity player (k2c.webaudio); ffmpeg
    # is needed only without it.
    player = webaudio.player_library(copy.macos_data) if copy is not None and copy.macos_data else None
    if player:
        rows.append(("audio setup headers", True, f"from the game copy's {player.name}"))
    else:
        rows.append(("ffmpeg (libvorbis)", "libvorbis" in encoders,
                     (_version([ffmpeg, "-version"]) or ffmpeg) if "libvorbis" in encoders else
                     "the game copy has no Unity player library for the audio's setup headers, and there is "
                     "no ffmpeg with the libvorbis encoder to make them (winget install Gyan.FFmpeg)"))
    if copy is None or copy.macos_data is None:
        if with_common:
            rows.append(("game copy", False,
                         "the game's macOS depot was not found in a Steam library. In Steam's console "
                         f"(steam://open/console) run: download_depot {steam.APP_ID} {steam.DEPOT_MACOS}"))
        rows.append(("unity webgl support", False, "unknown until the game copy is found"))
    else:
        version = data_unity_version(copy.macos_data)
        if with_common:
            rows.append(("game copy", True, f"version {copy.macos_version() or 'unknown'} (Unity {version}), "
                                            f"DLC in this copy: {copy.owned_dlc_app_ids or 'none'}"))
        try:
            editor = UnityEditor.locate(version)
            if with_common:
                rows.append(("unity editor", True, f"{version} at {editor.data}"))
            rows.append(("unity webgl support", True, str(editor.webgl_support())))
        except ToolError as error:
            rows.append(("unity webgl support", False, str(error).splitlines()[0]))
    try:
        from .cdp import find_chrome
        rows.append(("chrome (tests)", True, str(find_chrome())))
    except ToolError as error:
        rows.append(("chrome (tests)", False, str(error).splitlines()[0]))
    rows += _tools(("node (tests)", ["node", "--version"]))
    if with_common:
        rows += _tools(("go (relay tests)", ["go", "version"]))
    return rows


def _android_checks() -> list[tuple[str, bool, str]]:
    sdk = Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
               or Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk")
    rows = _tools(("java", ["java", "-version"]), ("go", ["go", "version"]), ("docker", ["docker", "--version"]))
    build_tools = sorted((sdk / "build-tools").glob("*")) if (sdk / "build-tools").is_dir() else []
    rows.append(("android build-tools", bool(build_tools), build_tools[-1].name if build_tools else f"none under {sdk}"))
    ndks = sorted((sdk / "ndk").glob("*")) if (sdk / "ndk").is_dir() else []
    rows.append(("android ndk", bool(ndks), ", ".join(p.name for p in ndks) or f"none under {sdk}"))
    rows.append(("adb", (sdk / "platform-tools" / "adb.exe").exists() or shutil.which("adb") is not None,
                 str(sdk / "platform-tools")))
    # The default build makes Vulkan programs, which takes a GLSL-to-SPIR-V compiler: the NDK
    # ships one (glslc), the SDK's emulator package another (glslangValidator).
    # (Looked for here without importing the shader code: doctor runs before the pipeline's own
    # Python packages are installed.)
    candidates = [shutil.which("glslangValidator"), shutil.which("glslc")]
    candidates += [str(path) for path in sorted((sdk / "emulator" / "lib64" / "vulkan").glob("glslangValidator*"))]
    for ndk in reversed(ndks):
        candidates += [str(path) for path in sorted(ndk.glob("shader-tools/*/glslc*")) if path.stem == "glslc"]
    compiler = next((found for found in candidates if found), None)
    rows.append(("spir-v compiler", compiler is not None, compiler or
                 "none found: install an Android NDK (it ships shader-tools/glslc), or build with --graphics gles3"))
    rows.extend(_game_and_unity(ndks))
    return rows


def _game_and_unity(ndks: list[Path]) -> list[tuple[str, bool, str]]:
    """The user's game copy, the Unity editor of the game's version and the NDK that editor needs."""
    from . import steam
    from .androidsdk import ToolError
    from .unity import UnityEditor, data_unity_version
    rows: list[tuple[str, bool, str]] = []
    copy = steam.find_copy()
    if copy is None or copy.macos_data is None:
        rows.append(("game copy", False,
                     "the game's macOS depot was not found in a Steam library. In Steam's console "
                     f"(steam://open/console) run: download_depot {steam.APP_ID} {steam.DEPOT_MACOS}"))
        rows.append(("unity editor", False, "unknown until the game copy is found (the version must match the game's)"))
        return rows
    version = data_unity_version(copy.macos_data)
    rows.append(("game copy", True, f"version {copy.macos_version() or 'unknown'} (Unity {version}), "
                                    f"DLC in this copy: {copy.owned_dlc_app_ids or 'none'}"))
    try:
        editor = UnityEditor.locate(version)
    except ToolError as error:
        rows.append(("unity editor", False, str(error).splitlines()[0]))
        return rows
    android = editor.android_player.is_dir()
    rows.append(("unity editor", android, f"{version} at {editor.data}" if android else
                 f"{version} at {editor.data}, but its Android Build Support module is missing"))
    wanted = editor.expected_ndk
    if wanted:
        present = any(path.name == wanted for path in ndks)
        rows.append(("ndk for this unity", present, wanted if present else
                     f"{wanted} is not installed (sdkmanager \"ndk;{wanted}\")"))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--target", choices=("android", "web", "all"), default="android",
                        help="which build's prerequisites to check (default: android)")
    args = parser.parse_args(argv)
    rows = checks(args.target)
    width = max(len(name) for name, _, _ in rows)
    for name, ok, detail in rows:
        print(f"{'ok ' if ok else 'MISSING'}  {name:{width}s}  {detail}")
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
