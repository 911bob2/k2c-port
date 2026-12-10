# SPDX-License-Identifier: AGPL-3.0-or-later
"""Locate the Android SDK tools the pipeline calls (aapt2, d8, zipalign, apksigner, adb)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ToolError(RuntimeError):
    """An external tool failed; the message carries its output."""


def _version_key(path: Path) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", path.name))


@dataclass
class AndroidSdk:
    root: Path

    @staticmethod
    def locate(explicit: str | os.PathLike | None = None) -> "AndroidSdk":
        candidates = [explicit, os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME")]
        if os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
        candidates += [Path.home() / "Android" / "Sdk", Path.home() / "Library" / "Android" / "sdk"]
        for candidate in candidates:
            if candidate and Path(candidate).is_dir() and (Path(candidate) / "build-tools").is_dir():
                return AndroidSdk(Path(candidate))
        raise ToolError("Android SDK not found. Set ANDROID_SDK_ROOT or install the SDK build-tools.")

    @property
    def build_tools(self) -> Path:
        versions = sorted((p for p in (self.root / "build-tools").iterdir() if p.is_dir()), key=_version_key)
        if not versions:
            raise ToolError(f"no build-tools under {self.root}")
        return versions[-1]

    def tool(self, name: str) -> Path:
        """Path of a build tool, with the platform's executable suffix."""
        for suffix in ("", ".exe", ".bat"):
            path = self.build_tools / f"{name}{suffix}"
            if path.is_file():
                return path
        raise ToolError(f"'{name}' not found in {self.build_tools}")

    @property
    def adb(self) -> Path:
        for suffix in ("", ".exe"):
            path = self.root / "platform-tools" / f"adb{suffix}"
            if path.is_file():
                return path
        found = shutil.which("adb")
        if found:
            return Path(found)
        raise ToolError("adb not found (install the SDK platform-tools)")

    def android_jar(self) -> Path:
        platforms = sorted((p for p in (self.root / "platforms").iterdir() if (p / "android.jar").is_file()),
                           key=_version_key)
        if not platforms:
            raise ToolError(f"no platform with android.jar under {self.root / 'platforms'}")
        return platforms[-1] / "android.jar"

    def ndk(self, version: str | None = None) -> Path:
        base = self.root / "ndk"
        versions = sorted((p for p in base.iterdir() if p.is_dir()), key=_version_key) if base.is_dir() else []
        if version:
            for path in versions:
                if path.name == version:
                    return path
            raise ToolError(f"NDK {version} not installed under {base}")
        if not versions:
            raise ToolError(f"no NDK under {base}")
        return versions[-1]


def run(cmd: list, cwd: Path | None = None, timeout: int = 3600, env: dict | None = None) -> str:
    """Run a tool and return its combined output; raise ToolError with that output on failure."""
    argv = [str(part) for part in cmd]
    # .bat wrappers (apksigner, d8) need the command interpreter on Windows.
    if os.name == "nt" and argv[0].lower().endswith((".bat", ".cmd")):
        argv = ["cmd", "/c", *argv]
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        raise ToolError(f"{Path(str(cmd[0])).name} failed with exit code {proc.returncode}:\n{output.strip()}")
    return output
