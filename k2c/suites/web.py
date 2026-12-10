# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser build's suites.

* ``web-tools``: the tooling against a real Chrome (DevTools driver, server, WebSocket) and the
  page's loader and save screen with a stand-in for the engine. Needs Chrome, not the build.
* ``web``: the built game in desktop Chrome: boot, a new campaign, riding, a night, sound loaded,
  effect sounds (coins dropped and picked up) that start with their sound every time,
  a save that survives a reload. Needs a build in ``dist/web``.
* ``web-firefox``: the built game in Firefox, steered through the automation channel alone: boot, a
  new campaign, riding, a night, a save kept across a restart of the browser. Needs Firefox.
* ``web-coop``: the browser build and the desktop rig in one game through a local relay, each
  hosting once, state hashes compared. Needs the build, the rig and Go.
* ``web-input``: keyboard, touch (Chrome as a phone) and a stand-in gamepad ride and pay in the
  built game. Needs the build.
* ``web-extras``: the rig's tests of the Mod page, HUD numbers, zoom, debug console and its switch
  (alone and host-gated online), with browser instances. Needs the build; Go for the online classes.
* ``web-saves``: the page's ``.k2csave`` export and import on the built game, against the PC tool,
  the desktop rig and the Android app's archive code. Needs the build; the rig and a JDK for
  some legs.
* ``web-textures``: the ASTC data pack (k2c.webtextures) with the built game: in Chrome on SwiftShader
  (which samples ASTC) the same moments with each pack, the textures' memory and the screenshots
  compared; on this PC's GPU (no ASTC) the page's own choice and a forced ASTC pack. Needs a build
  with an ASTC pack; report in ``work/reports/web-textures/``.
* ``web-android``: the built game in Chrome on the Android device or emulator ``K2C_DEVICE`` names:
  boot, a new campaign, riding and paying by touch, a night, sound, a save across a reload; report
  in ``work/reports/web-android.json``. Skips when ``K2C_DEVICE`` names no connected device with Chrome.

All but ``web-android`` start browsers on this PC, headless and muted. ``web-tools`` also checks the helpers of ``web-input``
and ``web-saves`` (gamepad stand-in, touch geometry, held keys, trace, save hooks) against pages
of their own, without the build.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from ..testing import FAIL, PASS, ROOT, SKIP, register


def _discover(pattern: str, env: dict[str, str], timeout: int = 3600) -> tuple[str, str]:
    done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests/integration", "-t", ".",
                           "-p", pattern], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **env})
    output = done.stdout + done.stderr
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    skipped = re.search(r"skipped=(\d+)", output)
    summary = f"{ran.group(1)} tests in {float(ran.group(2)):.0f}s" if ran else "no tests ran"
    if done.returncode != 0:
        tail = [line for line in output.strip().splitlines() if line.strip()][-6:]
        return FAIL, summary + "; " + " | ".join(tail)
    if ran and skipped and int(skipped.group(1)) >= int(ran.group(1)):
        reason = re.search(r"skipped '([^']+)'", output) or re.search(r'skipped "([^"]+)"', output)
        return SKIP, reason.group(1) if reason else "every test was skipped"
    return PASS, summary + (f" ({skipped.group(1)} skipped)" if skipped else "")


def suite_web_tools() -> tuple[str, str]:
    status, first = _discover("test_web_browser.py", {"K2C_RUN_WEB_BROWSER": "1"})
    if status != PASS:
        return status, first
    status, second = _discover("test_web_page.py", {"K2C_RUN_WEB_BROWSER": "1"})
    if status != PASS:
        return status, f"{first}; page: {second}"
    # The input and save helpers (the game classes of these files skip without K2C_RUN_WEB).
    status, third = _discover("test_web_input.py", {"K2C_RUN_WEB_BROWSER": "1"})
    if status != PASS:
        return status, f"{first}; page: {second}; input helpers: {third}"
    status, fourth = _discover("test_web_saves.py", {"K2C_RUN_WEB_BROWSER": "1"})
    if status != PASS:
        return status, f"{first}; page: {second}; input helpers: {third}; save helpers: {fourth}"
    # The Firefox runner against a stand-in page (skipped where there is no Firefox).
    status, fifth = _discover("test_web_firefox.py", {"K2C_RUN_WEB_BROWSER": "1"})
    return (PASS if status == SKIP else status,
            f"{first}; page: {second}; input helpers: {third}; save helpers: {fourth}; Firefox runner: {fifth}")


def suite_web() -> tuple[str, str]:
    return _discover("test_web_game.py", {"K2C_RUN_WEB": "1"}, timeout=3 * 3600)


def suite_web_coop() -> tuple[str, str]:
    return _discover("test_web_coop.py", {"K2C_RUN_WEB": "1"}, timeout=3 * 3600)


def suite_web_firefox() -> tuple[str, str]:
    return _discover("test_web_firefox.py", {"K2C_RUN_WEB": "1"}, timeout=3600)


def suite_web_input() -> tuple[str, str]:
    return _discover("test_web_input.py", {"K2C_RUN_WEB": "1"}, timeout=2 * 3600)


def suite_web_extras() -> tuple[str, str]:
    return _discover("test_web_extras.py", {"K2C_RUN_WEB": "1"}, timeout=5 * 3600)


def suite_web_saves() -> tuple[str, str]:
    return _discover("test_web_saves.py", {"K2C_RUN_WEB": "1"}, timeout=3 * 3600)


def suite_web_textures() -> tuple[str, str]:
    root = Path(os.environ.get("K2C_WEB_ROOT") or ROOT / "dist" / "web")
    description = root / "k2c-build.json"
    if not description.is_file():
        return SKIP, f"no browser build in {root} (python -m k2c build --target web)"
    pack = (json.loads(description.read_text(encoding="utf-8")).get("packs") or {}).get("astc")
    if not pack or not (root / pack).is_file():
        return SKIP, f"the build in {root} has no ASTC data pack (built with --no-astc, or before k2c.webtextures)"
    return _discover("test_web_textures.py", {"K2C_RUN_WEB": "1"}, timeout=2 * 3600)


def suite_web_android() -> tuple[str, str]:
    from ..androidsdk import AndroidSdk, ToolError
    from ..webrun import android_chrome_problem
    try:
        adb = AndroidSdk.locate().adb
    except ToolError as error:
        return SKIP, str(error).splitlines()[0]
    problem = android_chrome_problem(adb, os.environ.get("K2C_DEVICE"))
    if problem:
        return SKIP, problem
    return _discover("test_web_android.py", {"K2C_RUN_WEB": "1"}, timeout=2 * 3600)


register("web-tools", suite_web_tools)
register("web", suite_web)
register("web-coop", suite_web_coop)
register("web-firefox", suite_web_firefox)
register("web-input", suite_web_input)
register("web-extras", suite_web_extras)
register("web-saves", suite_web_saves)
register("web-textures", suite_web_textures)
register("web-android", suite_web_android)
