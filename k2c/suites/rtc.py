# SPDX-License-Identifier: AGPL-3.0-or-later
"""The direct path's native library on the desktop (experiment E2 of docs/research/direct-path.md).

``rtc``  builds tests/rtc (the C# test program, which compiles the mod's binding
         port/native/rtc/cs/RtcNative.cs unchanged) and runs it against the k2c_rtc.dll that
         ``python -m k2c rtc build`` made: two connections in one process (100 MiB each way,
         bounds, refusals, close), one against a second process that is killed, and one against
         headless Chrome (100 MiB each way, both roles, closes, foreign channels, Chrome killed).
         Loopback candidates only, no STUN server: nothing leaves the machine.
         Every test has its own time limit and fails with a diagnosis of both sides; a transfer
         in which nothing moves for 30 s fails as "stalled" (tests/rtc/Program.cs, harness).
         Skips when the library has not been built or .NET is missing; when Chrome is missing the
         native results stand and the suite reports SKIPPED with the reason.
         The program's full output goes to work/rtc/test-output.txt.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .. import rtc
from ..testing import FAIL, PASS, ROOT, SKIP, register

PROJECT = ROOT / "tests" / "rtc" / "K2C.Rtc.Tests.csproj"
PAGE = ROOT / "tests" / "rtc" / "peer.html"
OUT = ROOT / "work" / "rtc-tests"
LOG = ROOT / "work" / "rtc" / "test-output.txt"


def find_chrome() -> Path | None:
    """Chrome or Chromium: K2C_CHROME, the usual install folders, or the PATH."""
    candidates = [os.environ.get("K2C_CHROME")]
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates.append(str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    candidates += [shutil.which(name) for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _run(mode: list[str], env: dict, timeout: int) -> tuple[int, str]:
    exe = OUT / ("K2C.Rtc.Tests.exe" if os.name == "nt" else "K2C.Rtc.Tests")
    argv = [str(exe)] if exe.is_file() else ["dotnet", str(OUT / "K2C.Rtc.Tests.dll")]
    try:
        proc = subprocess.run(argv + mode, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        return 124, (error.stdout or "") + f"\nFAIL {mode[0]}: the program did not end within {timeout} s\n"
    return proc.returncode, proc.stdout + proc.stderr


def suite_rtc() -> tuple[str, str]:
    library = rtc.built_library("windows-x64") if os.name == "nt" else None
    if library is None:
        return SKIP, ("k2c_rtc.dll has not been built (python -m k2c rtc build --target windows-x64)"
                      if os.name == "nt" else "the desktop library is only built for Windows")
    if shutil.which("dotnet") is None:
        return SKIP, ".NET SDK not installed"
    proc = subprocess.run(["dotnet", "build", str(PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        return FAIL, "building tests/rtc failed: " + (proc.stdout + proc.stderr).strip()[-400:]
    env = dict(os.environ, K2C_RTC_LIBRARY=str(library))
    outputs, failures = [], []
    runs = [("pair", ["pair"], 900), ("kill", ["kill"], 300)]
    chrome = find_chrome()
    if chrome is not None:
        runs.append(("chrome", ["chrome", str(chrome), str(PAGE)], 900))
    for name, mode, timeout in runs:
        code, output = _run(mode, env, timeout)
        outputs.append(f"== {name} (exit {code})\n{output}")
        failures += re.findall(r"^FAIL (.+)$", output, flags=re.M)
        if code != 0 and not failures:
            failures.append(f"{name}: exit code {code}")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(outputs)
    LOG.write_text(text, encoding="utf-8")
    passed = re.findall(r"^ok ([^:\n]+)", text, flags=re.M)
    if failures:
        return FAIL, f"{len(failures)} failed: " + " | ".join(failures)[:700] + f" (full output: {LOG})"
    numbers = []
    for test in ("transfer-native", "chrome-transfer", "kill-native-peer", "chrome-killed"):
        found = re.search(rf"^ok {re.escape(test)}: (.+)$", text, flags=re.M)
        if found:
            rate = re.search(r"\(([\d.]+ MiB/s) each way\)", found.group(1))
            closed = re.search(r"EV_CLOSED \(reason \d\) after ([\d.]+ s)", found.group(1))
            numbers.append(f"{test} {rate.group(1) if rate else closed.group(1) if closed else 'ok'}")
    summary = f"{len(passed)} tests passed ({'; '.join(numbers)}); output in {LOG}"
    if chrome is None:
        return SKIP, "Chrome not found (set K2C_CHROME): the browser part did not run; native part: " + summary
    return PASS, summary


register("rtc", suite_rtc)
