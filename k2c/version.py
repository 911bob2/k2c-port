# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versions a build carries (docs/patchers/patcher-versions.md, "What has a version").

One place for the two numbers the port sets itself:

* ``PATCH_VERSION``: the patch version (semantic versioning). It rises with every change of the
  mod, the patch plans, the Java shell or the build scripts. A built game is called
  ``GAME-PATCH`` (``2.5.0-0.1.0``): the game's version, a dash, this.
* ``PROTOCOL_VERSION``: an integer that rises only when co-op peers would no longer understand
  each other. It is the ``m`` number of the handshake's compatibility tag and must equal
  ``Session.ModNetVersion`` in the mod (``tests/unit/test_versions.py`` compares the two).
* ``RELAY_PROTOCOL``: the relay's wire protocol the games speak (``services/relay/PROTOCOL.md``,
  ``proto`` of the handshake); a relay's ``/healthz`` names its own, and the patchers refuse a
  server that speaks another. Not the co-op protocol above.
"""
from __future__ import annotations

import re

PATCH_VERSION = "0.1.2"
PROTOCOL_VERSION = 1
RELAY_PROTOCOL = 1

_PLAIN = re.compile(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})")


def version_code(patch: str = PATCH_VERSION) -> int:
    """The Android version code of a patch: it rises with every patch, so Android installs the
    new build over the old one and keeps the saves. ``major.minor.patch`` becomes
    ``major * 1_000_000 + minor * 1_000 + patch`` (0.1.0 is 1000); a suffix such as ``-dev`` does
    not change it."""
    found = _PLAIN.match(patch)
    if not found or patch[found.end():found.end() + 1] not in ("", "-", "+"):
        raise ValueError(f"not a patch version: {patch!r}")
    major, minor, fix = (int(part) for part in found.groups())
    code = major * 1_000_000 + minor * 1_000 + fix
    if code <= 0 or code > 2_100_000_000:
        raise ValueError(f"no version code for patch version {patch!r}")
    return code


def game_patch(game_version: str | None, patch: str = PATCH_VERSION) -> str:
    """What a build is called: ``GAME-PATCH``; the patch version alone when the game's is unknown."""
    return f"{game_version}-{patch}" if game_version else patch


#: The file beside a linked ``shell.apk`` (the game's manifest and resources) that says which
#: version name and code were linked into it. The patchers ship it in their parts, and the phone
#: build's packaging step checks it: the shell is linked on a PC, the APK is put together later.
SHELL_RECORD = "shell.json"


def shell_record(game_version: str | None, patch: str = PATCH_VERSION, code: int | None = None) -> dict:
    """The record of a shell linked for ``game_version`` and ``patch``: the Android version name
    (``GAME-PATCH``), the version code, and what they were made from."""
    game = game_version if game_version and game_version != "unknown" else ""
    return {"version_name": game_patch(game or None, patch), "version_code": version_code(patch) if code is None else code,
            "patch_version": patch, "game_version": game, "protocol": PROTOCOL_VERSION}


def check_shell_record(record: dict, game_version: str | None, patch: str = PATCH_VERSION) -> tuple[list[str], list[str]]:
    """``(problems, notes)`` of a shell record against the build that packs it: a shell of another
    patch, version code or protocol is a problem (the parts and the build's Python are not one
    patch); a shell named for another game version is a note (the player's copy is not the one
    the parts were made for, which the file check has said already)."""
    problems, notes = [], []
    if not isinstance(record, dict):
        return ["the shell's record is not a JSON object"], notes
    if record.get("patch_version") != patch:
        problems.append(f"the shell was linked for patch {record.get('patch_version')}, this build is patch {patch}")
    if record.get("version_code") != version_code(patch):
        problems.append(f"the shell's version code is {record.get('version_code')}, patch {patch} has {version_code(patch)}")
    if record.get("protocol") != PROTOCOL_VERSION:
        problems.append(f"the shell was made for co-op protocol {record.get('protocol')}, this build speaks {PROTOCOL_VERSION}")
    game = game_version if game_version and game_version != "unknown" else ""
    if game and record.get("game_version") and record.get("game_version") != game:
        notes.append(f"the app is named {record.get('version_name')}: the parts were made for game version "
                     f"{record.get('game_version')}, this copy is {game}")
    return problems, notes
