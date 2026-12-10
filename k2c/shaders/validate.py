# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compile and link GL programs with Khronos' reference compiler (glslangValidator).

The validator is looked up in ``K2C_GLSLANG``, on ``PATH``, and in the Android SDK (the
emulator package ships one in ``emulator/lib64/vulkan``). Each program is checked as a GLES
driver gets it from Unity on an OpenGL ES 3.0 device: the stage text between ``#ifdef
<STAGE>`` and ``#endif``, with ``UNITY_SUPPORTS_UNIFORM_LOCATION`` off (GLSL ES 3.00 has no
explicit uniform locations; Unity's own GLES3 programs carry the same switch). Both stages are
compiled and linked together (``-l``), which also checks that the varyings match.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .glparams import stages


def find_glslang() -> Path | None:
    candidates = []
    if os.environ.get("K2C_GLSLANG"):
        candidates.append(Path(os.environ["K2C_GLSLANG"]))
    for name in ("glslangValidator", "glslang"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    sdk_roots = [os.environ.get(v) for v in ("ANDROID_SDK_ROOT", "ANDROID_HOME")]
    if os.environ.get("LOCALAPPDATA"):
        sdk_roots.append(str(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"))
    sdk_roots.append(str(Path.home() / "Android" / "Sdk"))
    sdk_roots.append(str(Path.home() / "Library" / "Android" / "sdk"))
    for root in filter(None, sdk_roots):
        for exe in ("glslangValidator.exe", "glslangValidator"):
            candidates.append(Path(root) / "emulator" / "lib64" / "vulkan" / exe)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def as_driver_sees(stage_text: str) -> str:
    return stage_text.lstrip("\n").replace("#define UNITY_SUPPORTS_UNIFORM_LOCATION 1",
                                           "#define UNITY_SUPPORTS_UNIFORM_LOCATION 0")


def check_program(code: str, glslang: Path, workdir: Path | None = None) -> str | None:
    """None when both stages compile and link; else the compiler's messages."""
    parts = stages(code)
    if "VERTEX" not in parts or "FRAGMENT" not in parts:
        return "program lacks a vertex or fragment stage"
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        vert, frag = Path(tmp) / "p.vert", Path(tmp) / "p.frag"
        vert.write_text(as_driver_sees(parts["VERTEX"]), encoding="utf-8", newline="\n")
        frag.write_text(as_driver_sees(parts["FRAGMENT"]), encoding="utf-8", newline="\n")
        proc = subprocess.run([str(glslang), "-l", str(vert), str(frag)], capture_output=True, text=True)
        if proc.returncode != 0:
            return (proc.stdout + proc.stderr).strip()
    return None


def check_programs(codes, glslang: Path, threads: int = 8) -> dict[str, str]:
    """{program text: messages} for the programs that fail."""
    codes = list(dict.fromkeys(codes))
    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(lambda c: check_program(c, glslang), codes))
    return {code: message for code, message in zip(codes, results) if message}
