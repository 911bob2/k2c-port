# SPDX-License-Identifier: AGPL-3.0-or-later
"""Locate a Unity editor install and the parts of it the pipeline uses.

The pipeline never runs the Unity editor and needs no Unity licence activation: it only
calls the command-line build tools that ship inside the editor's Data folder (UnityLinker,
il2cpp) and copies the stock Android player from the editor's Android Build Support module.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .androidsdk import ToolError

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION_PATTERN = re.compile(rb"(\d{4,}\.\d+\.\d+[abfp]\d+)")
#: NDK the stock Android player of each Unity line is built with (its ELF note says so).
NDK_FOR_UNITY_LINE = {(6000, 0): "27.2.12479018", (6000, 1): "27.2.12479018",
                      (6000, 2): "27.2.12479018", (6000, 3): "27.2.12479018"}
ABI_ARCHITECTURE = {"arm64-v8a": "ARM64", "x86_64": "x64"}


def data_unity_version(data_dir: Path) -> str:
    """Unity version a built player's data was written by, read from a serialized file header."""
    for name in ("globalgamemanagers", "mainData", "data.unity3d", "level0"):
        path = Path(data_dir) / name
        if path.is_file():
            with open(path, "rb") as handle:
                match = VERSION_PATTERN.search(handle.read(4096))
            if match:
                return match.group(1).decode("ascii")
    raise ToolError(f"could not read a Unity version from the data in {data_dir}")


@dataclass
class UnityEditor:
    """One editor install; ``data`` is its ``Editor/Data`` folder."""
    version: str
    data: Path

    @staticmethod
    def locate(version: str, explicit: str | os.PathLike | None = None) -> "UnityEditor":
        """Find the editor of exactly this version (the player must match the game data)."""
        candidates: list[Path] = []
        for value in (explicit, os.environ.get("K2C_UNITY_EDITOR")):
            if value:
                candidates.append(Path(value))
        candidates.append(REPO_ROOT / "tools" / "unity" / version)
        if os.environ.get("K2C_HOME"):
            candidates.append(Path(os.environ["K2C_HOME"]) / "unity" / version)
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(os.environ["LOCALAPPDATA"]) / "k2c" / "unity" / version)
        for base in (os.environ.get("ProgramFiles"), "/opt/unity/hub/editor", "/Applications/Unity/Hub/Editor"):
            if base:
                hub = Path(base) / "Unity" / "Hub" / "Editor" if base == os.environ.get("ProgramFiles") else Path(base)
                candidates.append(hub / version)
        tried = []
        for candidate in candidates:
            for data in (candidate, candidate / "Data", candidate / "Editor" / "Data",
                         candidate / "Unity.app" / "Contents"):
                tried.append(str(data))
                if (data / "il2cpp" / "build" / "deploy").is_dir():
                    return UnityEditor(version, data)
        raise ToolError(
            f"Unity editor {version} with IL2CPP not found. Install Unity {version} with the "
            f"'Android Build Support' module, or set K2C_UNITY_EDITOR. Looked in:\n  " + "\n  ".join(tried))

    # -- build tools -------------------------------------------------------------------
    @property
    def il2cpp_root(self) -> Path:
        return self.data / "il2cpp"

    def deploy_tool(self, name: str) -> Path:
        deploy = self.il2cpp_root / "build" / "deploy"
        for candidate in (deploy / f"{name}.exe", deploy / name):
            if candidate.is_file():
                return candidate
        raise ToolError(f"{name} not found in {deploy}")

    def class_libraries(self, profile: str = "unityaot-linux") -> Path:
        path = self.data / "MonoBleedingEdge" / "lib" / "mono" / profile
        if not (path / "mscorlib.dll").is_file():
            raise ToolError(f"class library profile '{profile}' not found at {path}")
        return path

    # -- Android player ----------------------------------------------------------------
    @property
    def android_player(self) -> Path:
        path = self.data / "PlaybackEngines" / "AndroidPlayer"
        if not (path / "Variations" / "il2cpp").is_dir():
            raise ToolError(f"Android Build Support (IL2CPP) is not installed in this editor: {path} is missing")
        return path

    @property
    def android_engine_assemblies(self) -> Path:
        return self.android_player / "Variations" / "il2cpp" / "Managed"

    def android_libs(self, abi: str = "arm64-v8a", configuration: str = "Release") -> Path:
        return self.android_player / "Variations" / "il2cpp" / configuration / "Libs" / abi

    def android_static_libs(self, abi: str = "arm64-v8a", configuration: str = "Release") -> Path:
        return self.android_player / "Variations" / "il2cpp" / configuration / "StaticLibs" / abi

    def android_classes_jar(self, configuration: str = "Release") -> Path:
        return self.android_player / "Variations" / "il2cpp" / configuration / "Classes" / "classes.jar"

    # -- WebGL player -----------------------------------------------------------------
    def webgl_support(self, explicit: str | os.PathLike | None = None) -> Path:
        """The WebGL Build Support module: ``explicit``, ``K2C_UNITY_WEBGL``, inside the editor
        (where Unity Hub installs it), or a ``webgl-<version>`` tree beside the editor's root."""
        candidates = [Path(value) for value in (explicit, os.environ.get("K2C_UNITY_WEBGL")) if value]
        candidates.append(self.data / "PlaybackEngines" / "WebGLSupport")
        for data in dict.fromkeys((self.data, self.data.resolve())):     # also behind a linked editor folder
            root = data.parent.parent if data.name == "Data" and data.parent.name == "Editor" else data
            candidates.append(root.parent / f"webgl-{self.version}")
        for candidate in candidates:
            for path in (candidate, candidate / "PlaybackEngines" / "WebGLSupport",
                         candidate / "Editor" / "Data" / "PlaybackEngines" / "WebGLSupport"):
                if (path / "BuildTools" / "Emscripten").is_dir() and (path / "Variations").is_dir():
                    return path
        raise ToolError(f"Unity {self.version} 'WebGL Build Support' not found; install it or set K2C_UNITY_WEBGL. "
                        "Looked in:\n  " + "\n  ".join(str(c) for c in candidates))

    @property
    def expected_ndk(self) -> str | None:
        numbers = [int(part) for part in re.findall(r"\d+", self.version)[:2]]
        return NDK_FOR_UNITY_LINE.get(tuple(numbers))
