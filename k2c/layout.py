# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the repository's folders are: the monorepo layout of D28 (docs/decisions.md), in one place.

Code that needs a folder of the repository takes it from here instead of spelling the path out.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# What becomes the game.
PORT = ROOT / "port"
MOD = PORT / "mod"                      # the mod (C#), its patch plan and plan fragments
PATCH_TOOL = PORT / "patch-tool"        # the DLL patch tool (C#, Cecil)
PHONE_PATCH = PORT / "phone-patch"      # the patch tool's on-device twin and the key tool
NATIVE = PORT / "native"                # the rtc library
ANDROID_SHELL = PORT / "android-shell"  # the game's manifest, Java and resources
WEB_SHELL = PORT / "web-shell"          # the browser loader: JavaScript libraries and the page

# Servers.
SERVICES = ROOT / "services"
RELAY = SERVICES / "relay"
STUN = SERVICES / "stun"

# Applications around the port.
APPS = ROOT / "apps"
SITE = APPS / "site"
ANDROID_PATCHER = APPS / "android-patcher"  # the phone patcher app: a Gradle project (Kotlin, Compose)
PC_PATCHER = APPS / "pc-patcher"            # what only the PC patcher ships (its front end is k2c/pcpatcher.py)
PC_STEAM = PC_PATCHER / "steam"             # its Steam sign-in tool (Java), built with the phone app's Steam classes

DOCS = ROOT / "docs"


def relative(path: Path) -> str:
    """``path`` relative to the repository, with forward slashes (as git and the docs name it)."""
    return path.relative_to(ROOT).as_posix()
