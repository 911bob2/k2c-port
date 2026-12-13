# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versions a build carries (docs/patchers/patcher-versions.md, "What has a version").

One place for the two numbers the port sets itself:

* ``PATCH_VERSION``: the patch version (semantic versioning). It rises with every change of the
  mod, the patch plans, the Java shell or the build scripts. A built game is called
  ``GAME-PATCH`` (``2.5.3-0.2.0``): the game's version, a dash, this.
* ``PROTOCOL_VERSION``: an integer that rises only when co-op peers would no longer understand
  each other. It is the ``m`` number of the handshake's compatibility tag and must equal
  ``Session.ModNetVersion`` in the mod (``tests/unit/test_versions.py`` compares the two).
* ``RELAY_PROTOCOL``: the relay's wire protocol the games speak (``services/relay/PROTOCOL.md``,
  ``proto`` of the handshake); a relay's ``/healthz`` names its own, and the patchers refuse a
  server that speaks another. Not the co-op protocol above.
"""
from __future__ import annotations

import re

PATCH_VERSION = "0.2.1"
PROTOCOL_VERSION = 1
RELAY_PROTOCOL = 1

_PLAIN = re.compile(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})")


def version_code(patch: str = PATCH_VERSION) -> int:
    """The Android version code of a patch: it rises with every patch, so Android installs the
    new build over the old one and keeps the saves. ``major.minor.patch`` becomes
    ``major * 1_000_000 + minor * 1_000 + patch`` (0.2.0 is 2000); a suffix such as ``-dev`` does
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


def _known(game_version) -> str:
    return game_version if isinstance(game_version, str) and game_version and game_version != "unknown" else ""


def copy_mismatch(copy_version: str | None, parts_version: str | None) -> str | None:
    """What to tell when the player's game copy is not the version the parts were made for, or
    None when it is. An unknown version on either side counts as another version: nothing then
    says the two belong together."""
    copy, parts = _known(copy_version), _known(parts_version)
    if copy and copy == parts:
        return None
    have = f"This game copy is version {copy}" if copy else "The version of this game copy is unknown"
    if not parts:
        return (f"{have}; these parts do not name the game version they were made for. Build with parts made for "
                "your game version, or build with the copy anyway (the game may not work, and co-op players may "
                "refuse it).")
    return (f"{have}; these parts are for {parts}. Download version {parts}, or build with the copy anyway (the game "
            f"may not work, and co-op players with {parts} will refuse it).")


def copy_warning(copy_version: str | None, parts_version: str | None) -> str:
    """The log's line when a build goes on with a copy of another game version, as the player asked."""
    copy, parts = _known(copy_version) or "unknown", _known(parts_version) or "unknown"
    return (f"warning: this game copy is version {copy}; these parts are for {parts}. Building with it anyway, as "
            f"asked: the game may not work, and co-op players with {parts} will refuse it.")


def check_copy_version(copy_version: str | None, parts_version: str | None,
                       use_anyway: bool = False) -> tuple[list[str], list[str]]:
    """``(problems, notes)`` of a copy's game version against the parts' (docs/patchers/
    phone-patcher-build.md, "The copy's version"): another or an unknown version is a problem, or
    with ``use_anyway`` (the player's word) a warning note."""
    text = copy_mismatch(copy_version, parts_version)
    if text is None:
        return [], []
    if use_anyway:
        return [], [copy_warning(copy_version, parts_version)]
    return [text], []


def check_shell_record(record: dict, game_version: str | None, patch: str = PATCH_VERSION, *,
                       use_anyway: bool = False, copy: bool = True) -> tuple[list[str], list[str]]:
    """``(problems, notes)`` of a shell record against the build that packs it: a shell of another
    patch, version code or protocol is a problem (the parts and the build's Python are not one
    patch). ``game_version`` is the player's copy's: a shell made for another game version, or a
    copy whose version is unknown, is a problem too, unless ``use_anyway`` (the player chose to
    build with that copy), which makes it a warning note (:func:`check_copy_version`).
    ``copy`` False: there is no copy to compare (a patch bundle being made)."""
    problems, notes = [], []
    if not isinstance(record, dict):
        return ["the shell's record is not a JSON object"], notes
    if record.get("patch_version") != patch:
        problems.append(f"the shell was linked for patch {record.get('patch_version')}, this build is patch {patch}")
    if record.get("version_code") != version_code(patch):
        problems.append(f"the shell's version code is {record.get('version_code')}, patch {patch} has {version_code(patch)}")
    if record.get("protocol") != PROTOCOL_VERSION:
        problems.append(f"the shell was made for co-op protocol {record.get('protocol')}, this build speaks {PROTOCOL_VERSION}")
    if copy:
        found, said = check_copy_version(game_version, record.get("game_version"), use_anyway)
        problems += found
        notes += said
    return problems, notes
