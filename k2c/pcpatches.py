# SPDX-License-Identifier: AGPL-3.0-or-later
"""Patch bundles in the PC patcher: the phone patcher's ``PatchBundle`` (``Updates.kt``) for the
console program (docs/patchers/patcher-versions.md, "Patch bundles in the PC patcher").

A patch bundle (``k2c/patchbundle.py``) is one zip per game version that both patchers read: its
``parts/`` folder (the prebuilt mod and its plans, the browser parts, the port's own classes, the
shell's manifest and resources with its version record, the notices, the direct-connection
library) has the layout of the PC patcher's own ``parts/``, and its ``k2c/`` package is the build's
Python. A build with a downloaded bundle takes the stages' parts from the bundle and runs every
stage with the bundle's ``k2c`` (``pcpatcher.run_with_patch_code``); what belongs to the patcher
stays the patcher's: the patch tool (``parts/phonepatch``), the key maker (``parts/java/keygen.jar``),
the lists of Unity's files and of the game's, the stage list, the version check and the window.

Nothing is downloaded by itself. ``offer`` (``k2c.pcupdates``) says when the release file offers a
newer patch this patcher can apply; the download happens only when the player asks for it (the
window's Update, ``k2c-patcher updates patch``, the wizard's question): one GET of the bundle at the
address the release file gives (and of ``<address>.sig`` when the release file carries no
signature). The bundle is used only when its size and SHA-256 are the release file's, its
signature verifies with the public key built into this patcher at release time (none in a build
from source, unless ``K2C_PATCH_KEY`` names one: then patches are never offered), its manifest
lists exactly its files with their SHA-256, it is for this patcher's game version and needs no
newer patcher. It is unpacked beside the patch in use and only then put in its place, so a refused
or broken download leaves the patcher building the patch it had.

On disk, in the patcher's folder (``pcpatcher.home()``)::

    patch/current/          the downloaded patch in use: bundle.zip, bundle.sig, and the unpacked
                            parts/, k2c/ and patch.json (written last)
    patch/new/, patch/old/  only during an install

Every build checks the installed bundle again (signature, files) and takes it only when it is newer
than the patch this patcher carries; otherwise the carried one.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path

from . import patchbundle, pcpatcher
from . import version as versions
from .androidsdk import ToolError

#: The public key's file name: ``_internal/k2c/patch-key.pem`` in a package (``pcpatcher.package``,
#: ``--patch-key``). A build from source has none; ``K2C_PATCH_KEY`` may name one there.
KEY_NAME = "patch-key.pem"
KEY_ENVIRONMENT = "K2C_PATCH_KEY"
FOLDER = "patch"
#: Seconds the bundle's server gets for each read.
TIMEOUT = 30.0
#: What a build with a bundle reads from it; a bundle without them is refused.
NEEDED = ("patch.json", "k2c/__init__.py", "k2c/pcpatcher.py", "k2c/phonebuild.py", "k2c/phoneweb.py",
          "k2c/version.py", "parts/mod/K2C.Mod.dll", "parts/mod/plan.json", "parts/shell.apk",
          f"parts/{versions.SHELL_RECORD}", "parts/java/own.dex", "parts/web/mod/K2C.Mod.dll")


def missing_for_pc(files) -> list[str]:
    """What a bundle with these files lacks for a PC build (``NEEDED``), in order."""
    return [name for name in NEEDED if name != "patch.json" and name not in files]


class PatchRefused(ToolError):
    """A bundle this patcher does not use; the message is the player's line."""


# -- the built-in key ------------------------------------------------------------------------------

def key_file() -> Path | None:
    """The public key bundles must be signed with, or None (no downloads then)."""
    if pcpatcher.FROZEN:
        path = Path(__file__).resolve().parent / KEY_NAME
    else:
        named = os.environ.get(KEY_ENVIRONMENT, "").strip()
        path = Path(named) if named else None
    return path if path is not None and path.is_file() else None


def key_id(key: Path | None = ...) -> str | None:
    """The built-in key's id (``patchbundle.key_id``), or None when there is no key or this program
    cannot check signatures (no ``cryptography``): patches are then not offered."""
    key = key_file() if key is ... else key
    if key is None:
        return None
    try:
        return patchbundle.key_id(Path(key))
    except Exception:                                     # no cryptography, or not a key
        return None


# -- checking a bundle -----------------------------------------------------------------------------

def _verify(data: bytes, signature: str, key: Path) -> bool:
    try:
        return patchbundle.verify(data, signature, Path(key))
    except Exception:                                     # no cryptography, an unreadable key
        return False


def check(data: bytes, signature: str, key: Path | None, patcher: str = pcpatcher.PATCHER_VERSION,
          game: str = pcpatcher.GAME_VERSION, expected: str | None = None, verify=None) -> tuple[dict, dict]:
    """The bundle's manifest and files when this patcher may use it; else :class:`PatchRefused`
    with the reason, in the phone patcher's words where it has them. The signature is checked
    first, over the whole file."""
    from . import pcupdates
    verify = verify or _verify
    if key is None:
        raise PatchRefused("This patcher has no key to check patches with.")
    if not isinstance(signature, str) or not signature.strip() or not verify(data, signature.strip(), key):
        raise PatchRefused("The patch's signature does not verify.")
    try:
        listing, files = patchbundle.read(data)
    except patchbundle.PatchError as error:
        text = str(error)
        if "no manifest" in text:
            raise PatchRefused("The patch has no manifest.") from error
        if "is not what the manifest says" in text:
            raise PatchRefused("A file of the patch is not what its manifest says.") from error
        if "not the ones its manifest lists" in text or "twice" in text:
            raise PatchRefused("The patch's files are not the ones its manifest lists.") from error
        raise PatchRefused("The patch's manifest cannot be read.") from error
    version = listing.get("patch_version")
    if not patchbundle.release_version(version):
        raise PatchRefused("The patch's manifest cannot be read.")
    least = listing.get("min_patcher")
    if isinstance(least, str) and pcupdates.parse_version(least) is not None and pcupdates.is_newer(least, patcher):
        raise PatchRefused(f"This patch needs patcher {pcupdates.shown(least)} or newer.")
    games = listing.get("game_versions")
    if not isinstance(games, list) or game not in games:
        raise PatchRefused(f"This patch is not for game {game}.")
    if expected is not None and version != expected:
        raise PatchRefused(f"The downloaded patch is {version}, not the patch {expected} the release file names.")
    missing = missing_for_pc(files)
    if missing:
        raise PatchRefused("The patch lacks files a build needs: " + ", ".join(missing) + ".")
    for name in files:
        parts = name.split("/")
        if name.startswith("/") or "\\" in name or ":" in name or any(part in ("", ".", "..") for part in parts):
            raise PatchRefused("The patch holds a bad file name.")
    return listing, files


# -- where it lies ---------------------------------------------------------------------------------

def root(home: Path | None = None) -> Path:
    return Path(home or pcpatcher.home()) / FOLDER


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists():
        path.unlink()


def _recover(base: Path) -> None:
    """An install that stopped between its two renames: put the old patch back in its place."""
    current, old = base / "current", base / "old"
    if not current.exists() and (old / "patch.json").is_file():
        try:
            os.replace(old, current)
        except OSError:
            pass


def install(data: bytes, signature: str, home: Path | None = None, key: Path | None = ...,
            patcher: str = pcpatcher.PATCHER_VERSION, game: str = pcpatcher.GAME_VERSION,
            expected: str | None = None, verify=None, replace=os.replace) -> dict:
    """Check the bundle (:func:`check`) and put it in place of the downloaded patch in use, if any.
    It is unpacked into ``patch/new`` (the manifest last), and only then the patch in use moves
    aside and the new one takes its place; on any failure the patch in use stays. Returns the
    manifest. ``replace`` is ``os.replace`` (the tests make it fail)."""
    key = key_file() if key is ... else key
    listing, files = check(data, signature, key, patcher, game, expected, verify)
    base = root(home)
    base.mkdir(parents=True, exist_ok=True)
    _recover(base)
    fresh, current, old = base / "new", base / "current", base / "old"
    _remove(fresh)
    try:
        for name, content in files.items():
            target = fresh.joinpath(*name.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        (fresh / "bundle.zip").write_bytes(data)
        (fresh / "bundle.sig").write_text(signature.strip() + "\n", encoding="ascii")
        (fresh / "patch.json").write_text(json.dumps(listing, indent=1) + "\n", encoding="utf-8")
    except OSError as error:
        _remove(fresh)
        raise PatchRefused(f"The patch could not be written ({error.strerror or error}).") from error
    _remove(old)
    moved = False
    try:
        if current.exists():
            replace(current, old)
            moved = True
        replace(fresh, current)
    except OSError as error:
        if moved and not current.exists():
            try:
                os.replace(old, current)                  # the patch in use, back in its place
            except OSError:
                pass
        _remove(fresh)
        raise PatchRefused("The patch could not be put in place.") from error
    _remove(old)
    return listing


def _same_files(folder: Path, listing: dict) -> bool:
    """The unpacked files are the manifest's, byte for byte (``__pycache__`` aside)."""
    wanted = listing.get("files")
    if not isinstance(wanted, dict):
        return False
    found = set()
    for path in folder.rglob("*"):
        relative = path.relative_to(folder)
        if not path.is_file() or "__pycache__" in relative.parts:
            continue
        name = relative.as_posix()
        if relative.parts[0] in ("parts", "k2c"):
            found.add(name)
    if found != set(wanted):
        return False
    for name, digest in wanted.items():
        if hashlib.sha256(folder.joinpath(*name.split("/")).read_bytes()).hexdigest() != digest:
            return False
    return True


def installed(home: Path | None = None, key: Path | None = ..., patcher: str = pcpatcher.PATCHER_VERSION,
              game: str = pcpatcher.GAME_VERSION, verify=None) -> tuple[dict | None, str]:
    """The downloaded patch, checked again: ``({"version", "source", "parts", "code", "notes"}, "")``,
    or ``(None, why)`` (``why`` is "" when none was downloaded)."""
    key = key_file() if key is ... else key
    base = root(home)
    _recover(base)
    folder = base / "current"
    if not (folder / "patch.json").is_file():
        return None, ""
    try:
        data = (folder / "bundle.zip").read_bytes()
        signature = (folder / "bundle.sig").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None, "The downloaded patch is not complete."
    try:
        listing, _ = check(data, signature, key, patcher, game, verify=verify)
    except PatchRefused as refused:
        return None, str(refused)
    try:
        same = _same_files(folder, listing)
    except OSError:
        same = False
    if not same:
        return None, "The downloaded patch's files were changed."
    return {"version": listing["patch_version"], "source": "downloaded", "parts": str(folder / "parts"),
            "code": str(folder), "notes": str(listing.get("notes") or "")}, ""


def carried() -> dict:
    """The patch this patcher carries: its own parts and code."""
    return {"version": versions.PATCH_VERSION, "source": "built-in", "parts": None, "code": None, "notes": ""}


def current(home: Path | None = None, key: Path | None = ..., patcher: str = pcpatcher.PATCHER_VERSION,
            game: str = pcpatcher.GAME_VERSION, verify=None) -> dict:
    """The patch a build uses now: the downloaded one when it checks out and is newer than the one
    this patcher carries, else the carried one (with ``"unused"``: why a downloaded one is not used)."""
    from . import pcupdates
    own = carried()
    got, why = installed(home, key, patcher, game, verify)
    if got is not None and pcupdates.is_newer(got["version"], own["version"]):
        return got
    if got is not None:
        why = f"The downloaded patch {got['version']} is not newer than this patcher's own."
    return dict(own, unused=why) if why else own


def current_version(home: Path | None = None) -> str:
    """The patch version a build uses now; the carried one when anything goes wrong."""
    try:
        return current(home)["version"]
    except Exception:
        return versions.PATCH_VERSION


# -- the download ------------------------------------------------------------------------------------

def http_download(address: str, limit: int, progress=None) -> bytes:
    """One GET of ``address``: its body, at most ``limit`` bytes (one more is a refusal). Sends the
    version check's headers: nothing of the player or the computer."""
    from . import pcupdates
    request = urllib.request.Request(address, headers={"User-Agent": pcupdates.USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:      # noqa: S310 - the release file's address
            if answer.status != 200:
                raise PatchRefused(f"The patch could not be downloaded (HTTP {answer.status}).")
            got, chunks = 0, []
            while True:
                chunk = answer.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > limit:
                    raise PatchRefused("The patch is larger than the release file says.")
                chunks.append(chunk)
                if progress is not None:
                    progress(got, limit)
            return b"".join(chunks)
    except urllib.error.HTTPError as error:
        error.close()
        raise PatchRefused(f"The patch could not be downloaded (HTTP {error.code}).") from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", None) or error
        raise PatchRefused(f"The patch could not be downloaded ({reason}).") from error


def fetch_and_install(offer: dict, home: Path | None = None, key: Path | None = ..., fetch=None,
                      progress=None, patcher: str = pcpatcher.PATCHER_VERSION, game: str = pcpatcher.GAME_VERSION,
                      verify=None, replace=os.replace) -> dict:
    """Download the bundle ``offer`` names (``pcupdates.bundle_offer``), compare its size and
    SHA-256 with the release file's, then :func:`install`. Returns the manifest; raises
    :class:`PatchRefused`, and the patch in use stays."""
    key = key_file() if key is ... else key
    fetch = fetch or http_download
    if key is None:
        raise PatchRefused("This patcher has no key to check patches with.")
    size = int(offer["bytes"])
    data = fetch(offer["url"], size, progress)
    if len(data) > size:
        raise PatchRefused("The patch is larger than the release file says.")
    if len(data) != size or hashlib.sha256(data).hexdigest() != offer["sha256"]:
        raise PatchRefused("The downloaded patch is not the file the release file names.")
    signature = offer.get("signature") or ""
    if not signature:
        text = fetch(offer["url"] + ".sig", 8192, None)
        try:
            signature = text.decode("ascii").strip()
            base64.b64decode(signature, validate=True)
        except (UnicodeDecodeError, ValueError) as error:
            raise PatchRefused("The patch's signature does not verify.") from error
    return install(data, signature, home, key, patcher, game, offer.get("patch"), verify, replace)


def size_text(count) -> str:
    """``4.2 MB``, ``310 KB``."""
    count = int(count or 0)
    return f"{count / 2**20:.1f} MB" if count >= 2**20 else f"{max(1, round(count / 1024))} KB"


def installed_text(manifest: dict) -> str:
    """What the player is told after an install."""
    return f"Patch {manifest['patch_version']} is installed. Builds use it from now on."
