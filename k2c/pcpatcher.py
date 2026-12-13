# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher: the player's own copy of the game in, an Android APK out, nothing installed.

``python -m k2c build`` is the developer's build: it wants a Unity editor, an Android SDK and NDK,
a JDK and a .NET SDK on the machine. This is the build a player runs. It is the phone's pipeline
(``k2c.phonebuild``, one stage at a time, the mod prebuilt on our side) with desktop builds of the
same tools, which ``k2c.pctools`` fetches from their makers on first use into the patcher's own
folder. The five steps are the phone patcher's (docs/patchers/phone-patcher-flow.md):

    python -m k2c.pcpatcher wizard                       the five steps, asked on the console
    python -m k2c.pcpatcher build --target android --out <apk> [--depot <folder or zip> | --steam] [--low-memory]
    python -m k2c.pcpatcher provision                    only fetch the tools and Unity's parts
    python -m k2c.pcpatcher source find | check <path>   the game copy: where it is, is it the right one
    python -m k2c.pcpatcher updates [on|off|check|url]   the daily check for a newer patcher (k2c.pcupdates)
    python -m k2c.pcpatcher updates patch                download and install the newer patch on offer (k2c.pcpatches)
    python -m k2c.pcpatcher parts --out <folder>         (ours, not the player's) what the patcher ships
    python -m k2c.pcpatcher package --out <folder>       (ours) the programs: PyInstaller, one folder

Packaged, this is the console program, ``K2C_Patcher_cli.exe`` (Linux ``k2c-patcher``). The window
(``k2c.pcgui``, ``K2C_Patcher_gui.exe``) does no work itself: it starts this program for each job
(``frontend <job>``, JSON lines on stdin and stdout; ``k2c.pcengine``).

A stage runs in a process of its own (``stage <id> --config <file>``), started with an
environment in which nothing installed can be found by name; every program a stage starts is
recorded, and the build report says whether one of them lay outside the patcher's folders. With a
downloaded patch bundle (``k2c.pcpatches``) the stages read the bundle's parts and run the bundle's
``k2c`` package (``--patch-code``, :func:`run_with_patch_code`).

See docs/patchers/pc-patcher.md.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from . import layout
from . import version as versions
from .androidsdk import ToolError

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
DEFAULT_SERVER = "k2c.911bob.dev"
#: This patcher's version: the one release.json lists as ``patcher.pc.version`` (the phone patcher's
#: ``VERSION_NAME`` in k2c/patcherapp.py is held equal by a unit test: both are released together).
PATCHER_VERSION = "0.2.2"
APP_ID, DEPOT_MACOS = 701160, 701162
#: Steam's manifest of the macOS depot for the game version the shipped mod was made for
#: (game 2.5.3, Steam's public build 27314101 of 2026-12-11).
DEPOT_MANIFEST = "8192917642263231940"
#: The game version of that manifest: the version this patcher builds, whose ``games.<version>.patch``
#: the version check reads (``k2c.pcupdates``).
GAME_VERSION = "2.5.3"
TARGETS = ("android", "web", "both")
#: "browser" is the wizard's word for "web".
TARGET_ALIASES = {"browser": "web"}
ABIS = ("arm64-v8a", "x86_64")
HEAVY_STAGES = {"link-managed": 2200, "convert": 3600, "compile": 1800, "link-native": 1200}   # MiB wanted free
HEAVY_WEB_STAGES = {"link-managed": 2200, "convert": 3600, "compile": 1800, "link": 2400, "optimize": 3000,
                    "data": 2500}


# -- folders ------------------------------------------------------------------------------------

def home() -> Path:
    """The patcher's own folder for this user: tools, work files, the signing key."""
    explicit = os.environ.get("K2C_PATCHER_HOME")
    if explicit:
        return Path(explicit)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "k2c-patcher"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "k2c-patcher"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "k2c-patcher"


def program_name() -> str:
    """How the player starts the console program, for the lines that name a command."""
    return Path(sys.executable).stem if FROZEN else "python -m k2c.pcpatcher"


def default_parts() -> Path:
    """What the patcher ships: beside the program when packaged, the dev build's folder otherwise."""
    return ROOT / "parts" if FROZEN else ROOT / "work" / "pc-patcher" / "parts"


# -- step 2: the game copy ----------------------------------------------------------------------

SELF_DOWNLOAD_STEPS = """\
Download the Mac version of the game with Steam, then give this patcher the folder.

1. Open the Steam console on a computer where Steam is signed in.
     Windows: press Win+R, type  steam://open/console  and press Enter.
     Mac:     in Terminal:  open steam://open/console
     Linux:   in a terminal:  steam steam://open/console
2. In the console, type this and wait for "Depot download complete":
     download_depot {app} {depot} {manifest}
   It is about 2.9 GB.
3. Steam prints the folder it saved to. It is called depot_{depot}. The usual places:
     Windows: C:\\Program Files (x86)\\Steam\\steamapps\\content\\app_{app}\\depot_{depot}
     Mac:     ~/Library/Application Support/Steam/steamapps/content/app_{app}/depot_{depot}
     Linux:   ~/.steam/steam/steamapps/content/app_{app}/depot_{depot}
4. Give that folder here. A zip of the folder works too."""


def self_download_steps() -> str:
    return SELF_DOWNLOAD_STEPS.format(app=APP_ID, depot=DEPOT_MACOS, manifest=DEPOT_MANIFEST)


def find_source() -> dict | None:
    """A Mac copy of the game Steam already has on this machine (``k2c.steam``, and on Linux also
    Steam's Flatpak and Snap folders), or None."""
    from . import pctools
    from .steam import find_copy
    copy = find_copy(pctools.steam_roots())
    if copy is None or copy.macos_app is None:
        return None
    return {"depot": copy.macos_app.parent, "version": copy.macos_version(),
            "dlc": list(copy.owned_dlc_app_ids)}


def game_files(depot: Path) -> dict[str, Path]:
    """The files of a depot folder the build reads, by their path below the depot folder."""
    from .phonebuild import find_data
    data = find_data(depot)
    contents = data.parent.parent
    base = contents.parent.parent if contents.parent.suffix == ".app" else contents
    out = {}
    # The Unity player: the browser build reads the audio's setup headers from its FMOD (k2c.webaudio).
    for path in (contents / "Info.plist", contents / "Frameworks" / "UnityPlayer.dylib"):
        if path.is_file():
            out[path.relative_to(base).as_posix()] = path
    for folder, _, names in os.walk(data):
        for name in names:
            path = Path(folder) / name
            out[path.relative_to(base).as_posix()] = path
    return out


def _sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def make_expected(depot: Path, progress=None) -> dict:
    """The list the check compares with: size and SHA-1 (Steam's manifests use it too) of every
    file the build reads. Hashes and names only; none of the game's content."""
    from .phonebuild import find_data, game_version
    files = game_files(depot)
    listed = {}
    for index, (name, path) in enumerate(sorted(files.items()), 1):
        listed[name] = [path.stat().st_size, _sha1(path)]
        if progress:
            progress(index, len(files), name.rsplit("/", 1)[-1])
    return {"app": APP_ID, "depot": DEPOT_MACOS, "manifest": DEPOT_MANIFEST,
            "game_version": game_version(find_data(depot)), "algorithm": "sha1", "files": listed}


def pinned_list_problems(depot: Path) -> list[str]:
    """The files of ``depot`` that are missing or differ from the list of the pinned game version
    (``k2c/data/depot-<manifest>.json``, which the phone patcher carries and which was checked
    against Steam's own manifest when it was made). The parts' list is made from the build PC's
    copy (``make_expected``), so a copy that is not Steam's would give the PC patcher a list that
    refuses every correct copy."""
    from . import patcherapp
    listed = json.loads((patcherapp.DATA_DIR / f"depot-{patcherapp.GAME_MANIFEST}.json").read_text(encoding="utf-8"))
    wrong = []
    for item in listed["files"]:
        path = Path(depot) / item["path"]
        if not path.is_file() or path.stat().st_size != item["size"] or patcherapp._sha256(path) != item["sha256"]:
            wrong.append(item["path"])
    return wrong


def other_version_text(version: str | None, expected: dict) -> str:
    """What step 2 says of a copy of another game version than the list's: both versions, and how
    to get the right one (the sign-in, or the Steam console line for that version's manifest)."""
    want = expected.get("game_version")
    have = f"This is Kingdom Two Crowns {version}" if version else "The game version of this copy is unknown"
    command = (f"download_depot {expected.get('app') or APP_ID} {expected.get('depot') or DEPOT_MACOS} "
               f"{expected.get('manifest') or DEPOT_MANIFEST}")
    return (f"{have}; this patcher builds version {want}. Sign in with Steam in the patcher to download version "
            f"{want}, or download it yourself in the Steam console: {command}")


def check_source(depot: Path, expected: dict | None, progress=None) -> dict:
    """Compare a game copy with the expected list.

    ``state``: ``ok`` (every file matches), ``other-version`` (it is the game, but another or an
    unknown version than the list's: the text names both and how to get the right one),
    ``differs`` (the list's version, some files differ or are missing), ``not-the-game`` (no
    bypass), ``unchecked`` (this patcher ships no list for the copy's version). ``other-version``
    and ``differs`` may be built anyway, on the user's word.
    """
    from .phonebuild import find_data, game_version
    try:
        data = find_data(depot)
    except ToolError:
        return {"state": "not-the-game", "text": "This is not the Mac version of Kingdom Two Crowns."}
    version = game_version(data)
    if not expected:
        return {"state": "unchecked", "version": version,
                "text": f"This is Kingdom Two Crowns {version or '(version unknown)'}. The files were not checked: "
                        "this patcher has no list for them."}
    if expected.get("game_version") and version != expected["game_version"]:
        return {"state": "other-version", "version": version, "expected_version": expected["game_version"],
                "manifest": expected.get("manifest") or DEPOT_MANIFEST, "text": other_version_text(version, expected)}
    files = game_files(depot)
    wanted = expected["files"]
    differ, missing = [], sorted(set(wanted) - set(files))
    present = sorted(set(wanted) & set(files))
    for index, name in enumerate(present, 1):
        size, digest = wanted[name]
        path = files[name]
        if path.stat().st_size != size or _sha1(path) != digest:
            differ.append(name)
        if progress:
            progress(index, len(present), name.rsplit("/", 1)[-1])
    if not differ and not missing:
        return {"state": "ok", "version": version, "checked": len(present),
                "text": f"This is Kingdom Two Crowns {expected.get('game_version') or version}. All files match."}
    return {"state": "differs", "version": version, "differ": differ, "missing": missing, "checked": len(present),
            "text": f"{len(differ)} files differ from version {expected.get('game_version')} and {len(missing)} are "
                    "missing. The build may fail, or the game may not work."}


def import_zip(archive: Path, target: Path, progress=None) -> Path:
    """Unpack a zip of the depot folder into the patcher's storage. Returns the depot folder."""
    target = Path(target)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    root = target.resolve()
    with zipfile.ZipFile(archive) as source:
        members = [item for item in source.infolist() if not item.is_dir()]
        for index, item in enumerate(members, 1):
            path = (target / item.filename).resolve()
            if not path.is_relative_to(root):
                raise ToolError(f"the zip names a file outside its own folder: {item.filename}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as reader, open(path, "wb") as writer:
                shutil.copyfileobj(reader, writer, 1 << 20)
            if progress and (index % 20 == 0 or index == len(members)):
                progress(index, len(members), item.filename.rsplit("/", 1)[-1])
    return target


def own_copy(source: Path, storage: Path) -> Path | None:
    """The folder of the patcher's own (under ``storage``) that holds a game copy: the Steam
    sign-in's download (``steam/depot``) or an unpacked zip (``depot``); None for any other copy.
    Only those are ever offered for deletion; a folder the player gave is never one of them."""
    try:
        source, storage = Path(source).resolve(), Path(storage).resolve()
    except OSError:
        return None
    return next((own for own in (storage / "steam" / "depot", storage / "depot")
                 if source == own or source.is_relative_to(own)), None)


def gb_text(size: int) -> str:
    """A copy's size as the player reads it: "2.9 GB"."""
    return f"{size / 2**30:.1f} GB"


def delete_copy(source: Path, storage: Path) -> int:
    """Delete a game copy from the patcher's own folder (:func:`own_copy`), with what its download
    left beside it (the sign-in's DLC list). Returns the bytes deleted. Any
    other folder is refused."""
    from . import pcsteam, pctools
    own = own_copy(source, storage)
    if own is None:
        raise ToolError(f"{source} is not in the patcher's own folder: it is not deleted")
    size = pctools.folder_bytes(own)
    shutil.rmtree(own)              # refuses a folder that is a link (it would point elsewhere)
    if own.parent.name == "steam":
        pcsteam.forget_owned(own.parent)
    return size


def load_expected(parts: Path, version: str | None = None) -> dict | None:
    """The shipped list for a game version (``parts/game-<version>.json``), or the only one there is."""
    candidates = sorted(Path(parts).glob("game-*.json"))
    for path in candidates:
        if version and path.stem == f"game-{version}":
            return json.loads(path.read_text(encoding="utf-8"))
    if candidates and version is None:
        return json.loads(candidates[-1].read_text(encoding="utf-8"))
    return json.loads(candidates[-1].read_text(encoding="utf-8")) if candidates else None


# -- step 4: the server -------------------------------------------------------------------------

#: What a K2C relay's ``/healthz`` says it is (docs/services/relay.md).
RELAY_SERVICE = "k2c-relay"
#: A closed server's key (docs/services/relay.md, "The key"): 16 to 128 printable ASCII characters
#: without space, ``@``, ``/``, ``:``, ``?``, ``#``, ``%`` and backslash.
SERVER_KEY = re.compile(r"[!-~]{16,128}")
SERVER_KEY_REFUSED = set(" @/:?#%\\")


def split_server(text: str | None) -> tuple[str | None, str | None]:
    """What the player typed in step 4 as ``(relay address, key)``.

    A host name becomes ``wss://host``; ``https://`` and ``http://`` become ``wss://`` and ``ws://``.
    A closed server is written ``KEY@host`` (also ``wss://KEY@host/...``): the key is taken out of
    the address. The address goes into the build without it (the mod's build refuses a user part,
    so a key is never baked into a game); the player types ``KEY@host`` in the game's network panel,
    where the game keeps it. Empty: ``(None, None)``.
    """
    text = (text or "").strip().rstrip("/")
    if not text:
        return None, None
    scheme, sep, rest = text.partition("://")
    if not sep:
        scheme, rest = "", text
    scheme = {"https": "wss", "http": "ws"}.get(scheme.lower(), scheme.lower())
    if scheme not in ("", "ws", "wss"):
        raise ToolError(f"'{text}' is not a server address (a host name, host:port, or a wss:// address)")
    authority, slash, path = rest.partition("/")
    key = None
    if "@" in authority:
        key, authority = authority.rsplit("@", 1)
        if not SERVER_KEY.fullmatch(key) or SERVER_KEY_REFUSED & set(key):
            raise ToolError("a server key is 16 to 128 letters, digits or signs, without space, @, /, :, ?, #, % "
                            "or backslash (write it as KEY@host)")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]*(:\d{1,5})?", authority) or (path and re.search(r"\s", path)):
        raise ToolError(f"'{text}' is not a server address (a host name, host:port, or a wss:// address)")
    return f"{scheme or 'wss'}://{authority}{slash}{path}", key


def normalize_server(text: str | None) -> str | None:
    """A relay address as the build takes it, without a key (see :func:`split_server`). Empty: none."""
    return split_server(text)[0]


def describe_health(health, key_given: bool = False) -> tuple[bool, str]:
    """The relay's ``/healthz`` answer as ``(usable?, a line for the user)``.

    ``service`` tells a K2C relay from any other server, ``protocol`` must be the relay protocol the
    games speak, ``open`` false means the server needs a key (docs/services/relay.md).
    """
    if not isinstance(health, dict):
        return False, "This address answers, but it is not a K2C Port server"
    if health.get("service") != RELAY_SERVICE:
        if health.get("status") == "ok" and "version" in health:
            return False, "This address answers as an older K2C Port server; its owner needs to update it"
        return False, "This address answers, but it is not a K2C Port server"
    found = str(health.get("version") or "").strip()
    reachable = "Reachable" + (f", version {found}" if found else "")
    protocol = health.get("protocol")
    if protocol is None:
        return False, f"This server does not name its relay protocol; this patcher builds games for protocol {versions.RELAY_PROTOCOL}"
    if isinstance(protocol, bool) or protocol != versions.RELAY_PROTOCOL:
        return False, (f"This server speaks relay protocol {protocol}; this patcher builds games for protocol "
                       f"{versions.RELAY_PROTOCOL}")
    if health.get("open") is False:
        if key_given:
            return True, (f"{reachable}. A closed server: the key is not built into the game; type the same "
                          f"KEY@host once in the game's network panel")
        return True, f"{reachable}. This server needs a key: type it in front of the address, KEY@host"
    return True, reachable


def check_server(relay: str, timeout: float = 6.0, key: str | None = None) -> tuple[bool, str]:
    """Ask the server for its health. (usable?, a line for the user). ``relay`` has no key in it;
    ``key`` is the one the player typed, which is never sent here."""
    import urllib.error
    import urllib.request
    scheme, rest = relay.split("://", 1)
    host = rest.split("/", 1)[0]
    url = f"{'https' if scheme == 'wss' else 'http'}://{host}/healthz"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "k2c-pcpatcher/1"})
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            body = reply.read(4096).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        error.close()
        return False, f"No answer from this address (HTTP {error.code})"
    except (urllib.error.URLError, OSError, ValueError):
        return False, "No answer from this address"
    try:
        health = json.loads(body)
    except ValueError:
        health = None
    return describe_health(health, key_given=bool(key))


# -- the tools ----------------------------------------------------------------------------------

def provision(tools_root: Path, parts: Path, abis=("arm64-v8a",), say=print, progress=None) -> dict:
    """Step 3's second half: fetch the build tools and Unity's parts, and lay them out."""
    from . import pctools, unityfetch
    tools_root = Path(tools_root)
    tools = pctools.Tools(tools_root)
    report = pctools.provision(tools_root, say=say, progress=progress)
    # The list of expected sums for Unity's files: the patcher's own copy, else the package's.
    manifest_file = next((path for path in (Path(parts) / "unity-manifest.json",
                                            Path(unityfetch.__file__).parent / "data"
                                            / f"unity-manifest-{unityfetch.VERSION}.json") if path.is_file()), None)
    manifest = unityfetch.load_manifest(manifest_file) if manifest_file else None
    libraries = [tools.unity / "PlaybackEngines" / "AndroidPlayer" / "Variations" / "il2cpp" / "Release" / "Libs" / abi
                 / "libunity.so" for abi in abis]
    stamp = tools_root / "unity" / ".k2c-abis.json"
    try:
        have = set(json.loads(stamp.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        have = set()
    if set(abis) <= have and all(path.is_file() for path in libraries) and \
            (tools.unity_deploy / "il2cpp.dll").is_file():
        report["unity"] = {"bytes_downloaded": 0}
    else:
        say("getting Unity's engine parts from Unity")
        quiet = (lambda text, **_: progress(*_parse_progress(text))) if progress else (lambda *a, **k: None)
        try:
            fetched = unityfetch.fetch(tools_root / "unity", manifest, abis=tuple(abis), say=quiet)
        except unityfetch.FetchError as error:
            raise ToolError(str(error)) from error
        report["unity"] = {"bytes_downloaded": sum(entry.get("bytes_downloaded", 0)
                                                   for entry in fetched["components"].values()),
                           "checked_against_list": manifest is not None, "seconds": fetched["seconds"]}
        stamp.write_text(json.dumps(sorted(have | set(abis))), encoding="utf-8")
    try:
        report["unity_host"] = pctools.fetch_unity_host_runtime(tools_root / "unity", say)
        tools.lay_out(Path(parts) / "java" / "keygen.jar")
    except pctools.ProvisionError as error:
        raise ToolError(str(error)) from error
    report["bytes_downloaded"] = (report.get("bytes_downloaded", 0) + report["unity"]["bytes_downloaded"]
                                  + report["unity_host"].get("bytes_downloaded", 0))
    report["bytes_on_disk"] = pctools.folder_bytes(tools_root)
    return report


def _parse_progress(line: str) -> tuple[int, int, str]:
    words = str(line).split(None, 3)
    if len(words) >= 3 and words[0] == "@progress":
        try:
            text = words[3] if len(words) > 3 else ""
            # The fetcher says "getting <part>: <file>"; the patcher's own line already says "downloading".
            return int(words[1]), int(words[2]), text[len("getting "):] if text.startswith("getting ") else text
        except ValueError:
            pass
    return 0, 0, str(line)


def _unity_list(parts: Path, web: bool = False) -> Path | None:
    """The list of expected sums for Unity's files: the patcher's own copy, else the package's."""
    from . import unityfetch
    name = "unity-manifest-webgl.json" if web else "unity-manifest.json"
    shipped = unityfetch.WEB_MANIFEST if web else unityfetch.DEFAULT_MANIFEST
    return next((path for path in (Path(parts) / name, shipped) if path.is_file()), None)


def provision_web(tools_root: Path, parts: Path, say=print, progress=None) -> dict:
    """Step 3 for the browser build: Unity's tools (the part of the editor the Android build
    fetches too), Unity's WebGL parts and its Emscripten for Windows, the audio encoder; laid out.
    Everything already there and correct is kept, so after an Android build only the WebGL parts
    and the encoder are new."""
    from . import pctools, unityfetch
    tools_root = Path(tools_root)
    tools = pctools.Tools(tools_root)
    out = tools_root / "unity"
    quiet = (lambda text, **_: progress(*_parse_progress(text))) if progress else (lambda *a, **k: None)
    android_file, web_file = _unity_list(parts), _unity_list(parts, web=True)
    if web_file is None:
        raise ToolError("the list of Unity's WebGL files is missing from this patcher")
    android_list = unityfetch.load_manifest(android_file) if android_file else None
    web_list = unityfetch.load_manifest(web_file)
    editor_rules = tuple(rule for rule in unityfetch.rules(()) if rule.component == "editor")
    by_part = {"unity_tools": 0, "unity_webgl": 0, "unity_host": 0, "encoder": 0}
    try:
        need_tools = (unityfetch.missing_files(out, android_list, (), editor_rules) if android_list
                      else not (tools.unity_deploy / "il2cpp.dll").is_file())
        if need_tools:
            say("getting Unity's build tools from Unity")
            fetched = unityfetch.fetch(out, android_list, (), components=("editor",), say=quiet, rule_set=editor_rules)
            by_part["unity_tools"] = sum(entry.get("bytes_downloaded", 0) for entry in fetched["components"].values())
        web_rules = unityfetch.web_rules()
        if unityfetch.missing_files(out, web_list, rule_set=web_rules):
            say("getting Unity's WebGL parts and its compiler for the browser from Unity")
            fetched = unityfetch.fetch(out, web_list, components=("editor", "webgl"), say=quiet, rule_set=web_rules)
            by_part["unity_webgl"] = sum(entry.get("bytes_downloaded", 0) for entry in fetched["components"].values())
            still = unityfetch.missing_files(out, web_list, rule_set=web_rules)
            if still:
                raise ToolError(f"{len(still)} of Unity's WebGL files are missing or wrong after the download, "
                                f"first: {still[0]}")
    except unityfetch.FetchError as error:
        raise ToolError(str(error)) from error
    try:
        host = pctools.fetch_unity_host_runtime(out, say)
        by_part["unity_host"] = host.get("bytes_downloaded", 0)
        encoder = pctools.provision_web(tools_root, say=say, progress=progress)
        by_part["encoder"] = encoder["bytes_downloaded"]
        tools.lay_out_web()
    except pctools.ProvisionError as error:
        raise ToolError(str(error)) from error
    return {"bytes_downloaded": sum(by_part.values()), "by_part": by_part,
            "bytes_on_disk": pctools.folder_bytes(tools_root)}


# -- the configuration and the stages -----------------------------------------------------------

def patch_tool_folder(parts: Path, tools_root: Path) -> Path:
    """The folder of the patch tool with the program under the name the build starts
    (``k2c-phonepatch``, no extension). The package ships ``k2c-phonepatch.exe`` only; the second
    name is made here, in place, or in a copy under the tools folder when the package cannot be
    written to. On a host whose programs have no ending (Linux) the parts' program is used as it is,
    after a look at its first bytes: parts made for another host are refused."""
    from . import pctools
    source = Path(parts) / "phonepatch"
    spec = pctools.host_spec()
    if not spec.exe:
        program = source / "k2c-phonepatch"
        if program.is_file():
            with open(program, "rb") as handle:
                if handle.read(len(spec.program_magic)) != spec.program_magic:
                    raise ToolError(f"the patch tool in {source} is not made for {pctools.host_name()}: these parts "
                                    f"belong to a patcher for another system")
        return source
    program = source / "k2c-phonepatch.exe"
    if not program.is_file():
        return source
    try:
        pctools._hard_link(program, source / "k2c-phonepatch")
        return source
    except OSError:
        target = Path(tools_root) / "phonepatch"
        if not (target / "k2c-phonepatch.exe").is_file():
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(source, target)
        pctools._hard_link(target / "k2c-phonepatch.exe", target / "k2c-phonepatch")
        return target


def build_config(depot: Path, tools_root: Path, parts: Path, work: Path, out: Path, key: Path, abi: str = "arm64-v8a",
                 dlc=(), relay: str | None = None, low_memory: bool = False, jobs: int | None = None,
                 memory_mb: int | None = None, generics: str = "default", graphics: str = "vulkan",
                 keep_intermediates: bool = True, release_url: str | None = None,
                 tool_parts: Path | None = None, use_anyway: bool = False) -> dict:
    """A ``k2c.phonebuild`` configuration for this PC (docs/patchers/phone-patcher-build.md).
    ``relay`` is an address without a key (:func:`split_server`); ``release_url`` the release file
    the game's patch notice reads (none: the game asks the relay's host for ``/release.json``).
    ``parts`` are the stages' (a downloaded patch's, ``k2c.pcpatches``); ``tool_parts`` the
    patcher's own, which hold the patch tool (default: ``parts``). ``use_anyway``: the player chose
    to build with a copy that did not pass the check (:func:`prepare_source`)."""
    from . import pctools
    tools = pctools.Tools(Path(tools_root).resolve())
    cores = os.cpu_count() or 4
    if jobs is None:
        jobs = 2 if low_memory else max(2, min(8, cores // 2))
    if memory_mb is None:
        memory_mb = 1800 if low_memory else 600 * jobs
    tool_config = tools.config()
    tool_config["phonepatch"] = str(patch_tool_folder(Path(tool_parts or parts).resolve(), tools.root))
    return {"depot": str(Path(depot).resolve()), "unity": str(tools.unity), "tools": tool_config,
            "parts": str(Path(parts).resolve()), "work": str(Path(work).resolve()), "out": str(Path(out).resolve()),
            "abi": abi, "dlc": sorted(int(app) for app in dlc), "relay": relay, "jobs": int(jobs),
            "memory_mb": int(memory_mb), "low_memory": bool(low_memory), "generics": generics,
            "key": str(Path(key).resolve()), "graphics": graphics, "keep_intermediates": bool(keep_intermediates),
            "release_url": release_url or None, "use_anyway": bool(use_anyway)}


#: The browser build's settings on this PC: link at -O1 and run binaryen's -O2 passes as a stage
#: of their own (docs/patchers/phone-patcher-web.md, "Link at -O1 and optimise separately").
WEB_LINK_OPT, WEB_OPTIMIZE = "O1", "O2"


def web_build_config(depot: Path, tools_root: Path, parts: Path, work: Path, bundle: Path, dlc=(),
                     relay: str | None = None, low_memory: bool = False, jobs: int | None = None,
                     memory_mb: int | None = None, generics: str = "default", release_url: str | None = None,
                     optimize: str | None = None, tool_parts: Path | None = None, use_anyway: bool = False) -> dict:
    """A ``k2c.phoneweb`` configuration for this PC: the fetched tools, the parts, the copy, the
    DLC list the copy's route gave, and the relay (written into the browser build's
    ``k2c-build.json``). ``tool_parts`` and ``use_anyway``: as in :func:`build_config`."""
    from . import pctools
    tools = pctools.Tools(Path(tools_root).resolve())
    cores = os.cpu_count() or 4
    if jobs is None:
        jobs = 2 if low_memory else max(2, min(8, cores // 2))
    if memory_mb is None:
        memory_mb = 1800 if low_memory else 600 * jobs
    tool_config = tools.web_config()
    tool_config["phonepatch"] = str(patch_tool_folder(Path(tool_parts or parts).resolve(), tools.root))
    work = Path(work).resolve()
    return {"depot": str(Path(depot).resolve()), "unity": str(tools.unity), "webgl": str(tools.webgl),
            "parts": str(Path(parts).resolve()), "work": str(work), "out": str(work / "site"),
            "bundle": str(Path(bundle).resolve()), "tools": tool_config, "dlc": sorted(int(app) for app in dlc),
            "relay": relay, "release_url": release_url or None, "jobs": int(jobs), "memory_mb": int(memory_mb),
            "low_memory": bool(low_memory), "generics": generics, "link_opt": WEB_LINK_OPT,
            "optimize": optimize or WEB_OPTIMIZE, "astc": True, "use_anyway": bool(use_anyway)}


def _place_by_hard_link(source: Path, target: Path, result) -> None:
    """In place of the phone's symbolic link: Windows refuses those to an ordinary user and takes
    hard links, which is what the developer's build uses for the 2.6 GB that go in unchanged."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    try:
        os.link(source, target)
        result.linked += 1
    except OSError:
        try:
            os.symlink(os.path.abspath(source), target)
            result.linked += 1
        except OSError:
            shutil.copyfile(source, target)
            result.copied += 1


def apply_host_wrappers(low_memory: bool) -> None:
    """What ``k2c.phonebuild`` does differently on a desktop. It is not edited; these four are set
    from here (and listed in docs/patchers/pc-patcher.md as changes to merge)."""
    from . import pctools, phonebuild
    if os.name == "nt":
        phonebuild.TreeSampler = pctools.WinTreeSampler          # its own reads /proc
    phonebuild._place_by_link = _place_by_hard_link
    if low_memory:
        # Unity's tools run on the desktop .NET here, whose server collector takes over 4 GiB for
        # the conversion; the workstation collector does it in under 3.
        os.environ.setdefault("DOTNET_gcServer", "0")
        os.environ.setdefault("DOTNET_GCConserveMemory", "5")


def run_stage_here(stage_id: str, config_path: Path, web: bool = False) -> int:
    """The body of ``stage``: one stage in this process, the programs it starts recorded. ``web``:
    a stage of the browser build (``k2c.phoneweb``)."""
    from . import pctools, phonebuild, phoneweb
    module = phoneweb if web else phonebuild
    try:
        config = module.Config.load(config_path)
        apply_host_wrappers(config.low_memory)
        with pctools.Audit() as audit:
            try:
                module.run_stage(config, stage_id)
            finally:
                # A stage that was done already starts nothing; its earlier record stays.
                record = config.work / "audit" / f"{stage_id}.json"
                if audit.programs or not record.is_file():
                    record.parent.mkdir(parents=True, exist_ok=True)
                    record.write_text(json.dumps(audit.programs, indent=1), encoding="utf-8")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def stage_command(stage_id: str, config_path: Path, web: bool = False, code: Path | None = None) -> list[str]:
    """The command of one stage's process; ``code``: the folder of a downloaded patch whose ``k2c``
    package runs the stage (:func:`run_with_patch_code`)."""
    command = [sys.executable] if FROZEN else [sys.executable, "-m", "k2c.pcpatcher"]
    return (command + ["stage", stage_id, "--config", str(config_path)] + (["--web"] if web else [])
            + (["--patch-code", str(code)] if code else []))


def run_with_patch_code(code: Path, argv: list[str]) -> int:
    """Run this program's command ``argv`` (a ``stage``) with the ``k2c`` package of a downloaded
    patch (``<code>/k2c``) in place of this program's own: the modules loaded so far are dropped,
    the patch's folder goes first on the import path, and its ``k2c.pcpatcher`` takes the command.
    The patch's Python is the build's (as on the phone, where the bundle's ``k2c`` comes first on
    ``PYTHONPATH``); its parts are named in the stage's configuration. No bytecode is written into
    the patch's folder, so its files stay the ones its manifest lists."""
    code = Path(code).resolve()
    if not (code / "k2c" / "pcpatcher.py").is_file():
        print(f"error: {code} holds no patch code (k2c/pcpatcher.py)", file=sys.stderr, flush=True)
        return 1
    sys.dont_write_bytecode = True
    for name in [name for name in sys.modules if name == "k2c" or name.startswith("k2c.")]:
        del sys.modules[name]
    sys.path.insert(0, str(code))
    importlib.invalidate_caches()
    patched = importlib.import_module("k2c.pcpatcher")
    if Path(patched.__file__).resolve().parent != code / "k2c":
        print(f"error: the patch's code in {code} was not the one loaded", file=sys.stderr, flush=True)
        return 1
    return patched.main(list(argv))


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


class Console:
    """Progress for a person: one line per stage that moves, and a plain line when it ends.

    The window gets the same lines through a subclass (``k2c.pcengine.MachineConsole``, in the console
    program the window starts), plus :meth:`event`, which says the same things as data (a stage
    starts, a share is done); here events print nothing. The stages share this program's console
    (the window starts this program with a console that is never shown)."""

    def __init__(self, machine: bool = False, stream=None):
        self.machine, self.stream = machine, stream or sys.stdout
        self.live = (not machine) and getattr(self.stream, "isatty", lambda: False)()
        self._last = 0.0
        self._width = 0

    def event(self, kind: str, **fields) -> None:
        """What a line said, as data: ``plan``, ``stage``, ``progress``, ``process``, ``output``,
        ``check``, ``verdict``, ``unpack``, ``download`` (docs/patchers/pc-patcher.md, "The window")."""

    def line(self, text: str) -> None:
        self._clear()
        print(text, file=self.stream, flush=True)

    def moving(self, text: str, force: bool = False) -> None:
        if self.machine:
            return
        now = time.monotonic()
        if not self.live:
            if force or now - self._last >= 20:
                self._last = now
                print("  " + text, file=self.stream, flush=True)
            return
        if not force and now - self._last < 0.2:
            return
        self._last = now
        text = text[:110]
        self.stream.write("\r" + text + " " * max(0, self._width - len(text)))
        self.stream.flush()
        self._width = len(text)

    def _clear(self) -> None:
        if self.live and self._width:
            self.stream.write("\r" + " " * self._width + "\r")
            self.stream.flush()
            self._width = 0


def _reporter(console: Console, kind: str, line_of):
    """A progress callback ``(done, total, text)``: the moving line ``line_of`` gives (none when it
    gives None) and the same as an event of ``kind``."""
    def progress(done, total, text=""):
        console.event(kind, done=done, total=total, text=text)
        line = line_of(done, total, text)
        if line is not None:
            console.moving(line)
    return progress


def _duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 90:
        return f"{seconds} s"
    return f"{seconds // 60} min {seconds % 60:02d} s" if seconds < 3600 else f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


def run_stages(config_path: Path, console: Console | None = None, isolated: bool = True,
               wait_for_memory: bool = False, stages: list[str] | None = None, web: bool = False,
               code: Path | None = None) -> dict:
    """Run every stage that is not done, each in its own process. Returns the build's record.
    ``web``: the browser build's stages (``k2c.phoneweb``) instead of the APK's. ``code``: a
    downloaded patch's folder, whose ``k2c`` runs each stage (:func:`stage_command`)."""
    from . import pctools, phonebuild, phoneweb
    module = phoneweb if web else phonebuild
    heavy = HEAVY_WEB_STAGES if web else HEAVY_STAGES
    console = console or Console()
    config = module.Config.load(config_path)
    plan = [stage for stage in module.STAGES if stages is None or stage.id in stages]
    total_weight = sum(stage.weight for stage in plan) or 1
    environment = pctools.clean_environment() if isolated else dict(os.environ)
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    for name in ("K2C_KS_PASS",):
        if name in os.environ:
            environment[name] = os.environ[name]
    logs = config.work / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    done_weight = 0
    record = {"stages": {}, "isolated": isolated}
    console.event("plan", stages=[(stage.id, stage.title) for stage in plan], web=web)
    for number, stage in enumerate(plan, 1):
        if wait_for_memory and stage.id in heavy:
            waited = time.monotonic()
            while (pctools.commit_headroom_mb() or 1e9) < heavy[stage.id] and time.monotonic() - waited < 900:
                console.moving(f"waiting for memory before '{stage.title}' "
                               f"({pctools.commit_headroom_mb():.0f} MiB free to promise)", force=True)
                time.sleep(20)
        head = f"[{number}/{len(plan)}] {stage.title}"
        stage_started = time.monotonic()
        log_path = logs / f"stage-{stage.id}.log"
        errors: list[str] = []
        console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan), state="running")
        with open(log_path, "a", encoding="utf-8", errors="replace") as log:
            log.write(f"\n==== {stage.id} {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
            proc = subprocess.Popen(stage_command(stage.id, config_path, web, code), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=environment,
                                    cwd=None if FROZEN else str(ROOT), text=True, encoding="utf-8", errors="replace")
            try:
                console.event("process", process=proc)
                for line in proc.stdout:
                    line = line.rstrip("\n")
                    log.write(line + "\n")
                    if console.machine:
                        print(line, flush=True)
                        continue
                    if line.startswith("@progress "):
                        done, total, text = _parse_progress(line)
                        share = (done / total) if total else 0.0
                        overall = (done_weight + stage.weight * share) / total_weight
                        elapsed = time.monotonic() - started
                        left = f", about {_duration(elapsed * (1 - overall) / overall)} left" if overall > 0.05 else ""
                        count = f" {done} of {total}" if total > 1 else ""
                        console.event("progress", overall=overall, done=done, total=total, text=text)
                        console.moving(f"{head}{count}  ({overall:.0%}{left})")
                    else:
                        console.event("output", text=line)
                        if line.startswith("error:"):
                            errors.append(line)
                code = proc.wait()
            except KeyboardInterrupt:
                _kill_tree(proc)
                console.line("Stopped. Run the same command again to go on from this stage.")
                raise
        seconds = time.monotonic() - stage_started
        marker = {}
        try:
            marker_file = phoneweb.marker_path(config, stage.id) if web else config.work / "stages" / f"{stage.id}.json"
            marker = json.loads(marker_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        record["stages"][stage.id] = {"exit": code, "seconds": round(seconds, 1),
                                      "stage_seconds": marker.get("seconds"),
                                      "peak_tree_mb": round((marker.get("peak_tree_kb") or 0) / 1024),
                                      "peak_single_mb": round((marker.get("peak_single_kb") or 0) / 1024),
                                      "written_mb": round((marker.get("bytes_written") or 0) / 2**20),
                                      "min_free_gb": round((marker.get("min_free") or 0) / 2**30, 1) or None}
        if code != 0:
            tail = errors or log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
            console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan), state="failed",
                          seconds=seconds, log=str(log_path))
            console.line(f"{head}: failed after {_duration(seconds)}")
            for line in tail[-12:]:
                console.line("  " + line)
            raise ToolError(f"the build stopped at '{stage.title}' (log: {log_path}). Run the same command again "
                            "to go on from this stage.")
        skipped = seconds < 3 and marker and not marker.get("skipped") and \
            (time.time() - _finished(marker)) > 30
        console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan),
                      state="skipped" if skipped else "done", seconds=seconds)
        console.line(f"{head}: {'already done' if skipped else 'done in ' + _duration(seconds)}")
        done_weight += stage.weight
        console.event("progress", overall=done_weight / total_weight, done=0, total=0, text="")
    record["seconds"] = round(time.monotonic() - started, 1)
    record["audit"] = audit_report_web(config) if web else audit_report(config)
    return record


def _finished(marker: dict) -> float:
    try:
        return time.mktime(time.strptime(marker["finished"], "%Y-%m-%dT%H:%M:%S"))
    except (KeyError, ValueError):
        return time.time()


def audit_report(config) -> dict:
    """Every program the stages started, and those that are not the patcher's own."""
    from . import pctools
    programs: dict[str, int] = {}
    for path in sorted((config.work / "audit").glob("*.json")):
        try:
            for program, count in json.loads(path.read_text(encoding="utf-8")).items():
                programs[program] = programs.get(program, 0) + count
        except (OSError, ValueError):
            continue
    audit = pctools.Audit()
    audit.programs = programs
    tools_root = Path(config.tools["clang"]).parents[4] if len(Path(config.tools["clang"]).parents) > 4 else None
    allowed = [config.parts, config.unity, Path(config.tools["java"]), Path(config.tools["clang"]),
               Path(config.tools["java_vm"][0]).parent, Path(config.tools.get("glslang", config.parts)).parent,
               Path(config.tools.get("phonepatch", config.parts)),
               # Linux: Unity's tools laid out with the fetched .NET packs in the work folder (k2c.phonebuild)
               config.work / "il2cpp-tools"]
    if tools_root:
        allowed.append(tools_root)
    return {"programs": {os.path.basename(program): count for program, count in sorted(programs.items())},
            "started": sum(programs.values()), "outside_the_patcher": audit.outside(allowed)}


def audit_report_web(config) -> dict:
    """:func:`audit_report` for the browser build: its programs are Unity's (tools, Emscripten),
    the patch tool and the audio encoder."""
    from . import pctools
    programs: dict[str, int] = {}
    for path in sorted((config.work / "audit").glob("*.json")):
        try:
            for program, count in json.loads(path.read_text(encoding="utf-8")).items():
                programs[program] = programs.get(program, 0) + count
        except (OSError, ValueError):
            continue
    audit = pctools.Audit()
    audit.programs = programs
    allowed = [config.parts, config.unity, config.webgl, Path(config.tools["dotnet"]), Path(config.tools["llvm"]),
               Path(config.tools.get("phonepatch", config.parts))]
    allowed += [Path(config.tools[name]).parent for name in ("node", "ffmpeg") if config.tools.get(name)]
    allowed += [Path(config.tools["python"][0]).parent]
    return {"programs": {os.path.basename(program): count for program, count in sorted(programs.items())},
            "started": sum(programs.values()), "outside_the_patcher": audit.outside(allowed)}


# -- one command: build -------------------------------------------------------------------------

def resolve_source(depot: Path | None, storage: Path, console: Console, steam: bool = False,
                   tools_root: Path | None = None, steam_command=None, ask=input,
                   ask_secret=getpass.getpass, signed_in: bool = False) -> tuple[Path, list[int], str]:
    """The depot folder to build from, the DLC it comes with, and the route: the one given (a folder
    or a zip: the base game), a Steam sign-in and download (``steam``: the DLC the account's licences
    name), else the copy Steam has on this computer (the DLC its manifest lists).

    ``signed_in``: the copy this patcher's own sign-in downloaded, with the list that sign-in wrote
    to ``owned.json`` after its copy passed the check (the window signs in at step 2 and builds at
    step 5; the phone patcher's build reads the same file)."""
    if signed_in:
        from . import pcsteam
        steam_folder = pcsteam.folder(storage)
        owned = pcsteam.read_owned(steam_folder)
        dlc = owned.get("dlc") if isinstance(owned, dict) and owned.get("app") == APP_ID \
            and owned.get("game") is True else None
        if depot is not None or steam:
            raise ToolError("a build from the signed-in download takes no other copy")
        if not isinstance(dlc, list) or not all(isinstance(app, int) and not isinstance(app, bool) for app in dlc) \
                or not (steam_folder / "depot").is_dir():
            raise ToolError("there is no checked download from a Steam sign-in here: sign in with Steam again")
        return steam_folder / "depot", list(dlc), "signed-in"
    if steam:
        from . import pcsteam
        if depot is not None:
            raise ToolError("--steam downloads the game itself; leave out --depot")
        try:
            signed = pcsteam.sign_in_and_download(
                storage, steam_command, tools_root, ask, ask_secret, console.line,
                _reporter(console, "game", lambda done, total, text: f"downloading the game, {done:,} of {total:,} MB"),
                _reporter(console, "download", lambda done, total, text:
                          f"downloading {text}: {done / 2**20:.0f} of {total / 2**20:.0f} MB" if total else None),
                DEPOT_MANIFEST)
        except pcsteam.SteamError as error:
            if error.kind == "failed":
                raise pcsteam.SteamError(error.kind, f"the download stopped: {error}. Run the patcher again: it goes "
                                                     "on from where it stopped.") from error
            raise
        done = signed.done
        console.line(f"Downloaded {done['bytes'] / 2**20:,.0f} MB ({done['fetched'] / 2**20:,.0f} MB now, "
                     f"{done['kept'] / 2**20:,.0f} MB kept from before).")
        return signed.depot, list(signed.owned["dlc"]), "sign-in"
    if depot is None:
        found = find_source()
        if found is None:
            raise ToolError("no Mac copy of the game was found on this computer.\n\n" + self_download_steps()
                            + "\n\nThen run this again with --depot <that folder>.")
        return Path(found["depot"]), found["dlc"], "steam"
    depot = Path(depot)
    if depot.is_file() and zipfile.is_zipfile(depot):
        console.line(f"unpacking {depot.name}")
        return import_zip(depot, storage / "depot",
                          _reporter(console, "unpack", lambda done, total, text: f"unpacking {done} of {total}")), [], "zip"
    if not depot.is_dir():
        raise ToolError(f"{depot} is neither a folder nor a zip file")
    return depot, [], "folder"


#: The end of the error when a copy did not pass the check (the window says it in its own words).
USE_ANYWAY_TEXT = "Use --use-anyway to build with them all the same."
#: Answers of a ``use_anyway`` function besides True and False: delete the copy in the patcher's folder.
DELETE = "delete"


def deleted_text(size: int, checked: dict) -> str:
    """What is said after the old copy in the patcher's folder was deleted, and what to do next."""
    want = checked.get("expected_version")
    get = (f"Sign in with Steam to download version {want}, or give a copy of version {want}." if want else
           "Sign in with Steam to download the game again, or give another copy.")
    return f"Deleted the old copy ({gb_text(size)}). {get}"


def prepare_source(depot: Path | None, storage: Path, parts: Path, console: Console, use_anyway=False,
                   report: dict | None = None, steam: bool = False, tools_root: Path | None = None, steam_command=None,
                   ask=input, ask_secret=getpass.getpass, signed_in: bool = False,
                   delete_old: bool = False) -> tuple[Path, list[int]]:
    """Step 2: the game copy, checked against the expected files, and the DLC the build enables.

    A signed-in download's DLC list is written to ``<storage>/steam/owned.json`` only after its copy
    passed the check (or was used anyway, on the player's word); the build takes the list from there.
    ``use_anyway`` is the player's word, or a function of the check's result that asks for it (the
    window, the wizard) and answers True, False or :data:`DELETE`. A copy that did not pass the check
    and is one the patcher keeps in its own folder (:func:`own_copy`) may be deleted instead:
    ``checked["delete"]`` gives its size to the function, and ``delete_old`` (``--delete-old-copy``)
    deletes it without a question. Either way the build stops after the deletion.
    ``report["source"]["use_anyway"]`` says whether the build goes on with the player's word, which
    the stages get as the configuration's ``use_anyway`` (k2c.phonebuild, k2c.phoneweb)."""
    report = report if report is not None else {}
    if delete_old and use_anyway is True:
        raise ToolError("--use-anyway and --delete-old-copy do not go together: choose one")
    source, found_dlc, how = resolve_source(depot, storage, console, steam, tools_root, steam_command, ask, ask_secret,
                                            signed_in)
    expected = load_expected(parts)
    console.line(f"checking the game files in {source}")
    checked = check_source(source, expected,
                           _reporter(console, "check", lambda done, total, text: f"checking files, {done} of {total}"))
    failed = checked["state"] in ("differs", "other-version")
    own = own_copy(source, storage) if failed else None
    if own is not None:
        from . import pctools
        checked["delete"] = {"bytes": pctools.folder_bytes(own)}
    console.line(checked["text"])
    console.event("verdict", state=checked["state"], text=checked["text"],
                  names=(checked.get("differ", []) + checked.get("missing", []))[:10],
                  **({"delete": checked["delete"]} if "delete" in checked else {}))
    report["source"] = {"from": how, "check": checked["state"], "version": checked.get("version"),
                        "use_anyway": use_anyway is True}
    if checked["state"] == "not-the-game":
        raise ToolError(checked["text"])
    if failed:
        for name in (checked.get("differ", []) + checked.get("missing", []))[:10]:
            console.line(f"  {name}")
        answer = DELETE if delete_old and "delete" in checked else \
            (use_anyway(checked) if callable(use_anyway) else use_anyway)
        if answer == DELETE and "delete" in checked:
            size = delete_copy(source, storage)
            raise ToolError(deleted_text(size, checked))
        if answer is not True:
            if "delete" in checked:
                console.line(f"The copy is in the patcher's folder: --delete-old-copy deletes it "
                             f"({gb_text(checked['delete']['bytes'])}).")
            lead = ("the game files are of another version than this patcher builds"
                    if checked["state"] == "other-version" else "the game files did not pass the check")
            raise ToolError(f"{lead}. {USE_ANYWAY_TEXT}")
        if checked["state"] == "other-version":
            want = checked["expected_version"]
            console.line(f"warning: building with game version {checked.get('version') or 'unknown'} all the same, as "
                         f"asked: the game may not work, and co-op players with {want} will refuse it.")
        else:
            console.line("Building with files that did not pass the check, as asked.")
        report["source"]["check"] = "bypassed"
        report["source"]["use_anyway"] = True
    if how == "sign-in":
        from . import pcsteam
        steam_folder = pcsteam.folder(storage)
        pcsteam.write_owned(steam_folder, {"app": APP_ID, "game": True, "dlc": found_dlc})
        found_dlc = pcsteam.read_owned(steam_folder)["dlc"]
        report["source"]["owned_file"] = str(steam_folder / pcsteam.OWNED_FILE)
    elif how == "signed-in":
        from . import pcsteam
        report["source"]["owned_file"] = str(pcsteam.folder(storage) / pcsteam.OWNED_FILE)
    report["source"]["dlc"] = sorted(int(app) for app in found_dlc)
    return source, found_dlc


#: The results' default names. ``--target both`` and the wizard's "Both" make the APK, then the
#: browser file; the copy and the tools fetched once serve both.
APK_NAME, BUNDLE_NAME = "k2c-port.apk", "game.k2cweb"


def terms_text(target: str) -> str:
    """What a build downloads and under which terms (the error without ``--accept-terms``)."""
    android = target in ("android", "both")
    web = target in ("web", "both")
    text = "the build downloads files from Unity (under Unity's terms: https://unity.com/legal)"
    if android:
        text += " and from Google (under the Android SDK licence: https://developer.android.com/studio/terms)"
    from . import pctools
    text += pctools.host_note("terms", "")
    if web:
        text += ("; the browser build also gets Unity's WebGL parts and Emscripten from Unity, and an audio encoder "
                 "(FFmpeg, GPL-3.0) from its publisher")
    return text + ". Run again with --accept-terms to agree and go on."


def outputs_for(target: str, out: Path | None) -> dict[str, Path | None]:
    """Where each target's result goes. One target: ``out`` is the file (default: in the current
    folder). Both: ``out`` is a folder (default: the current folder) for ``k2c-port.apk`` and
    ``game.k2cweb``."""
    if target == "both":
        folder = Path(out) if out else Path.cwd()
        if folder.suffix.lower() in (".apk", ".k2cweb"):
            raise ToolError("with --target both, --out is a folder: the APK and the browser file are written into it")
        return {"android": folder / APK_NAME, "web": folder / BUNDLE_NAME}
    if target == "web":
        path = Path(out) if out else Path.cwd() / BUNDLE_NAME
        if path.suffix.lower() != ".k2cweb":
            raise ToolError(f"the browser file's name must end in .k2cweb: {path.name}")
        return {"web": path}
    return {"android": Path(out) if out else None}


def patch_for_build(base: Path, parts_given: bool, console: Console | None = None) -> dict:
    """The patch a build uses (``k2c.pcpatches.current``): ``{"version", "source", "parts", "code"}``;
    ``parts`` and ``code`` None for this patcher's own. With parts given (``--parts``) those parts
    and this program's code. A downloaded patch that is not used is said in one line."""
    from . import pcpatches
    if parts_given:
        return pcpatches.carried()
    patch = pcpatches.current(base)
    if console is not None:
        if patch["source"] == "downloaded":
            console.line(f"building with the downloaded patch {patch['version']}")
        elif patch.get("unused"):
            console.line(f"note: {patch['unused']} Building with this patcher's own patch {patch['version']}.")
    return patch


def build(target: str, out_apk: Path | None, depot: Path | None = None, tools_root: Path | None = None,
          parts: Path | None = None, work: Path | None = None, abi: str = "arm64-v8a", server: str | None = DEFAULT_SERVER,
          low_memory: bool = False, jobs: int | None = None, generics: str = "default", graphics: str = "vulkan",
          use_anyway: bool = False, accept_terms: bool = False, console: Console | None = None,
          isolated: bool = True, wait_for_memory: bool = False,
          keep_intermediates: bool = True, release_url: str | None = None, steam: bool = False, ask=input,
          ask_secret=getpass.getpass, optimize: str | None = None, signed_in: bool = False,
          delete_old: bool = False) -> dict:
    """Steps 2 to 5 for ``target`` (``android``, ``web`` or ``both``). Returns the report (also
    written beside each result). Asks nothing, except the Steam sign-in's questions with ``steam``.
    ``out_apk`` is the APK (android), the ``.k2cweb`` file (web), or the folder for both.

    DLC: exactly what the game copy's own Steam manifest lists, or with ``steam`` what the account's
    licences name (:func:`resolve_source`, :func:`prepare_source`; ``signed_in``: the list that
    sign-in wrote to ``owned.json``); a copy given as a folder or a zip builds the base game. There is
    no other way to name DLC; with ``both`` the two builds get the same list from the same copy.

    The patch: a downloaded patch bundle when it checks out and is newer than this patcher's own
    (``k2c.pcpatches.current``; not with ``parts`` given): its parts go to the stages and its code
    runs them; the patch tool, the lists of expected files and the key maker stay this patcher's."""
    target = TARGET_ALIASES.get(target, target)
    if target not in TARGETS:
        raise ToolError(f"unknown target {target!r}: android, web or both")
    if not accept_terms:
        raise ToolError(terms_text(target))
    outputs = outputs_for(target, out_apk)
    console = console or Console()
    base = home()
    tools_root = Path(tools_root or base / "tools")
    patch = patch_for_build(base, parts is not None, console)
    parts = Path(parts or default_parts())
    stage_parts = Path(patch["parts"]) if patch.get("parts") else parts
    code = Path(patch["code"]) if patch.get("code") else None
    if "android" in outputs and not (stage_parts / "mod" / "K2C.Mod.dll").is_file():
        raise ToolError(f"the patcher's own parts are missing from {stage_parts} (a packaged patcher brings them)")
    if "web" in outputs and not (stage_parts / "web" / "mod" / "K2C.Mod.dll").is_file():
        raise ToolError(f"the patcher's parts for the browser build are missing from {stage_parts} (web/mod)")
    report: dict = {"target": target, "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "patch": {"version": patch["version"], "source": patch["source"]}}
    if target == "both":
        console.line(f"Building both, one after the other: {estimate_text('both', low_memory)}. "
                     "The game copy and the tools are fetched and checked once for both.")

    console.event("phase", name="source")
    source, found_dlc = prepare_source(depot, base, parts, console, use_anyway, report, steam, tools_root,
                                       ask=ask, ask_secret=ask_secret, signed_in=signed_in, delete_old=delete_old)

    relay, server_key = split_server(server)
    if relay:
        console.event("phase", name="server")
        ok, text = check_server(relay, key=server_key)
        console.line(f"server {relay}: {text}"
                     + ("" if ok else ". The game will not be able to play online with this address until it answers."))
        report["server"] = {"relay": relay, "reachable": ok, "closed_key_given": bool(server_key)}

    # The player's word on a copy that did not pass the check goes to the stages too: they compare
    # the copy's game version with the parts' and stop on another one without it.
    bypass = use_anyway is True or bool(report.get("source", {}).get("use_anyway"))
    staged = {"stage_parts": stage_parts, "code": code, "use_anyway": bypass}
    if target == "android":
        return _build_android(report, source, found_dlc, relay, outputs["android"], tools_root, parts,
                              Path(work or base / "work" / abi), abi, low_memory, jobs, generics, graphics, console,
                              isolated, wait_for_memory, keep_intermediates, release_url, **staged)
    if target == "web":
        return _build_web(report, source, found_dlc, relay, outputs["web"], tools_root, parts,
                          Path(work or base / "work" / "web"), low_memory, jobs, generics, console, isolated,
                          wait_for_memory, release_url, optimize, **staged)
    shared = {name: report[name] for name in ("source", "server", "patch") if name in report}
    report["android"] = _build_android(dict(shared, target="android"), source, found_dlc, relay, outputs["android"],
                                       tools_root, parts, Path(work or base / "work") / abi, abi, low_memory, jobs,
                                       generics, graphics, console, isolated, wait_for_memory, keep_intermediates,
                                       release_url, **staged)
    report["web"] = _build_web(dict(shared, target="web"), source, found_dlc, relay, outputs["web"], tools_root,
                               parts, Path(work or base / "work") / "web", low_memory, jobs, generics, console,
                               isolated, wait_for_memory, release_url, optimize, **staged)
    report["shared"] = {"game_copy": str(source), "dlc": sorted(int(app) for app in found_dlc),
                        "tools": str(tools_root), "unity_parts": str(tools_root / "unity"),
                        "second_target_downloaded_bytes": report["web"]["downloads"]["bytes"]}
    (outputs["web"].parent / "k2c-both.patcher.json").write_text(json.dumps(report, indent=1) + "\n",
                                                                  encoding="utf-8")
    console.line(f"Both are ready: {outputs['android']} and {outputs['web']}.")
    return report


def _build_android(report: dict, source: Path, found_dlc: list[int], relay: str | None, out_apk: Path | None,
                   tools_root: Path, parts: Path, work: Path, abi: str, low_memory: bool, jobs: int | None,
                   generics: str, graphics: str, console: Console, isolated: bool, wait_for_memory: bool,
                   keep_intermediates: bool, release_url: str | None, stage_parts: Path | None = None,
                   code: Path | None = None, use_anyway: bool = False) -> dict:
    """Steps 3 and 5 for the APK (``k2c.phonebuild``'s stages). ``parts`` are the patcher's own (the
    tools' lists, the key maker, the patch tool), ``stage_parts`` and ``code`` the patch's
    (:func:`patch_for_build`)."""
    from . import pctools
    report.setdefault("abi", abi)
    console.event("phase", name="tools", target="android")
    console.line("getting the build tools (once)")
    fetched = provision(tools_root, parts, (abi,), console.line,
                        _reporter(console, "download", lambda done, total, text:
                                  f"downloading {text}: {done / 2**20:.0f} of {total / 2**20:.0f} MB" if total else None))
    report["downloads"] = {"bytes": fetched["bytes_downloaded"], "tools_on_disk": fetched["bytes_on_disk"]}
    missing = pctools.Tools(tools_root.resolve()).missing(abi, graphics)
    if missing:
        raise ToolError("the tools are not complete: " + "; ".join(missing))
    key = home() / "keys" / "k2c-patcher.p12"
    out_dir = Path(out_apk).resolve().parent if out_apk else Path.cwd()
    config = build_config(source, tools_root, stage_parts or parts, work, work / "out", key, abi, found_dlc,
                          relay, low_memory, jobs, None, generics, graphics, keep_intermediates, release_url,
                          tool_parts=parts, use_anyway=use_anyway)
    config_path = work / "phonebuild.json"
    work.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, indent=1), encoding="utf-8")
    console.line(f"building for {abi} with {config['jobs']} compilers at a time"
                 + (" (low-memory settings)" if low_memory else ""))
    record = run_stages(config_path, console, isolated, wait_for_memory, code=code)
    report.update(record)
    built = sorted((work / "out").glob("*.apk"))
    if not built:
        raise ToolError(f"the stages finished but there is no APK in {work / 'out'}")
    final = Path(out_apk).resolve() if out_apk else out_dir / built[-1].name
    final.parent.mkdir(parents=True, exist_ok=True)
    if final != built[-1]:
        final.unlink(missing_ok=True)
        try:
            os.link(built[-1], final)
        except OSError:
            shutil.copyfile(built[-1], final)
    report["apk"] = {"path": str(final), "bytes": final.stat().st_size}
    report["key"] = str(key)
    report["work_bytes"] = pctools.folder_bytes(work)
    final.with_suffix(".patcher.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    console.line(f"Your game is ready: {final} ({final.stat().st_size / 2**30:.2f} GB).")
    console.line(f"Updates must be signed with the same key, or Android makes you uninstall first and your saves "
                 f"are lost. Keep a copy of {key.parent}.")
    outside = record["audit"]["outside_the_patcher"]
    if outside:
        console.line("note: these programs were started from outside the patcher's folders: " + ", ".join(outside))
    return report


def _build_web(report: dict, source: Path, found_dlc: list[int], relay: str | None, bundle: Path, tools_root: Path,
               parts: Path, work: Path, low_memory: bool, jobs: int | None, generics: str, console: Console,
               isolated: bool, wait_for_memory: bool, release_url: str | None, optimize: str | None,
               stage_parts: Path | None = None, code: Path | None = None, use_anyway: bool = False) -> dict:
    """Steps 3 and 5 for the browser file (``k2c.phoneweb``'s stages, ``patch`` to ``bundle``);
    ``parts``, ``stage_parts`` and ``code`` as in :func:`_build_android`."""
    from . import pctools
    console.event("phase", name="tools", target="web")
    console.line("getting the build tools for the browser build (once)")
    fetched = provision_web(tools_root, parts, console.line,
                            _reporter(console, "download", lambda done, total, text:
                                      f"downloading {text}: {done / 2**20:.0f} of {total / 2**20:.0f} MB" if total else None))
    report["downloads"] = {"bytes": fetched["bytes_downloaded"], "tools_on_disk": fetched["bytes_on_disk"],
                           "by_part": fetched["by_part"]}
    missing = pctools.Tools(tools_root.resolve()).missing_web()
    if missing:
        raise ToolError("the tools are not complete: " + "; ".join(missing))
    bundle = Path(bundle).resolve()
    config = web_build_config(source, tools_root, stage_parts or parts, work, bundle, found_dlc, relay, low_memory,
                              jobs, None, generics, release_url, optimize, tool_parts=parts, use_anyway=use_anyway)
    config_path = work / "phoneweb.json"
    work.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, indent=1), encoding="utf-8")
    console.line(f"building the browser build with {config['jobs']} compilers at a time"
                 + (" (low-memory settings)" if low_memory else ""))
    record = run_stages(config_path, console, isolated, wait_for_memory, web=True, code=code)
    report.update(record)
    if not bundle.is_file():
        raise ToolError(f"the stages finished but there is no browser file at {bundle}")
    report["bundle"] = {"path": str(bundle), "bytes": bundle.stat().st_size}
    report["work_bytes"] = pctools.folder_bytes(work)
    bundle.with_name(bundle.stem + ".patcher.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    console.line(f"Your browser file is ready: {bundle} ({bundle.stat().st_size / 2**30:.2f} GB).")
    console.line("Copy it to the computer you want to play on, open the Play page of the K2C Port website there and "
                 "pick the file. Nothing is uploaded.")
    outside = record["audit"]["outside_the_patcher"]
    if outside:
        console.line("note: these programs were started from outside the patcher's folders: " + ", ".join(outside))
    return report


# -- what the player is told before the start -------------------------------------------------------

#: Free disk a build needs, in GB, measured (docs/patchers/pc-patcher.md: "Disk", "The browser
#: build" and "--target both"): the build's folders at their peak, the tools, a downloaded game copy
#: and the unpacked patcher, rounded up (11.8, 10.1 and 20.2).
DISK_GB = {"android": 12, "web": 11, "both": 21}
#: Minutes for a whole first build (pc-patcher.md): (with enough memory and 8 or more cores, with the
#: low-memory settings or fewer cores). Measured with the low-memory settings on a 12-core PC: the
#: APK 12, the browser file 31, both 46 minutes; the rest allows for slower PCs.
MINUTES = {"android": ((10, 20), (30, 60)), "web": ((20, 40), (30, 90)), "both": ((30, 60), (45, 150))}
#: Downloaded once, in MB (pc-patcher.md, "What the patcher fetches"): measured 229, 232 and 419.
DOWNLOAD_MB = {"android": 230, "web": 230, "both": 420}


def disk_text(target: str) -> str:
    if target == "android":
        return "Needs about 12 GB free."                          # one figure everywhere (DISK_GB)
    if target == "web":
        return f"The browser build needs about {DISK_GB['web']} GB free."
    return f"Both together need about {DISK_GB['both']} GB free."


def estimate_text(target: str, low_memory: bool, cores: int | None = None) -> str:
    """The time a build takes, as the wizard and ``--target both`` say it: "about N to M minutes"."""
    cores = cores or os.cpu_count() or 4
    slow = low_memory or cores < 8

    low, high = MINUTES[target][1 if slow else 0]
    return f"about {low} to {high} minutes" + (" (in all)" if target == "both" else "")


def download_text(target: str) -> list[str]:
    """Step 3's lines: what is fetched, from whom, under which terms."""
    from . import pctools
    lines = []
    if target == "android":
        lines.append(f"About {pctools.host_note('android_mb', DOWNLOAD_MB['android'])} MB, once: the Android compiler "
                     "and Java tools from Google, a Java runtime, and engine parts from Unity.")
    elif target == "web":
        lines.append(f"About {DOWNLOAD_MB['web']} MB, once: Unity's build tools, its WebGL engine parts and its "
                     "compiler for the browser (about 155 MB of it) from Unity, and an audio encoder (FFmpeg, 35 MB).")
    else:
        lines.append(f"About {DOWNLOAD_MB['both']} MB, once: the Android compiler and Java tools from Google, a Java "
                     "runtime, Unity's engine parts for Android and for the browser with its compiler for the browser "
                     "(about 155 MB of it), and an audio encoder (FFmpeg, 35 MB).")
    if target in ("android", "both"):
        lines.append("Google's files come under the Android SDK licence: https://developer.android.com/studio/terms")
    lines.append("Unity's files come under Unity's terms: https://unity.com/legal")
    if pctools.host_note("download"):
        lines.append(pctools.host_note("download"))
    if target in ("web", "both"):
        lines.append("FFmpeg comes from gyan.dev's release on GitHub, under the GPL: https://ffmpeg.org/legal.html")
    return lines


# -- the five steps, asked ----------------------------------------------------------------------

#: Step 5's first sentence, in the wizard and the window.
BUILD_TEXT = {"android": "This turns the game's code into an app for your phone.",
              "web": "This turns the game's code and data into one file for the browser.",
              "both": "This makes the app for your phone, then the file for the browser."}
#: Step 2's sentence for a copy given as a folder or a zip (the phone patcher's).
NO_DLC_TEXT = ("DLC ownership can't be verified this way. You won't be able to access DLC content. "
               "To play with your DLC, go back and sign in with Steam.")
#: When the wizard and the window choose the low-memory settings by themselves: less than this many
#: MiB that Windows will still promise to programs.
LOW_MEMORY_BELOW_MB = 6000


def ask_on_console(ask=input, say=print):
    """The wizard's question when the copy did not pass the check: a function of the check's result
    for :func:`prepare_source` that answers True (use it anyway), False (stop) or :data:`DELETE`
    (delete the old copy, offered only for a copy in the patcher's own folder, with its size)."""
    def decide(checked: dict) -> bool | str:
        want = checked.get("expected_version")
        options = {"1": False, "stop": False, "2": True, "anyway": True}
        say("\nThis copy did not pass the check. What now?")
        say("  1  Stop                Nothing is built. Choose another copy and run the patcher again.")
        say("  2  Use it anyway       The game may not work"
            + (f", and co-op players with {want} will refuse it." if want else "."))
        if checked.get("delete"):
            say(f"  3  Delete the old copy ({gb_text(checked['delete']['bytes'])})   It is in the patcher's folder; "
                "then sign in with Steam again.")
            options.update({"3": DELETE, "delete": DELETE})
        while True:
            reply = (ask(f"{', '.join(key for key in options if key.isdigit())} [1]: ") or "1").strip().lower()
            if reply in options:
                return options[reply]
            say("  Type one of: " + ", ".join(key for key in options if key.isdigit()))
    return decide


def wizard(ask=input, say=print, defaults: dict | None = None) -> dict:
    """The phone patcher's five steps on a console. Returns the answers; ``build`` does the work."""
    defaults = defaults or {}
    answers: dict = {}

    def choice(prompt: str, options: dict, default: str) -> str:
        while True:
            reply = (ask(f"{prompt} [{default}]: ") or default).strip().lower()
            if reply in options:
                return options[reply]
            say("  Type one of: " + ", ".join(options))

    say("Step 1 of 5: What do you want to build?")
    say("Pick what to make from your copy of the game.")
    say("  1  Android game    An APK for your phone.")
    say("  2  Browser build   One file you open on the K2C Port website from any computer.")
    say("  3  Both            The APK and the browser file, one after the other.")
    answers["target"] = choice("1, 2 or 3", {"1": "android", "android": "android", "2": "web", "browser": "web",
                                             "web": "web", "3": "both", "both": "both"}, "1")
    free = shutil.disk_usage(home().anchor or ".").free / 2**30
    say(f"{disk_text(answers['target'])} You have {free:.0f} GB.")

    say("\nStep 2 of 5: Your copy of the game")
    found = defaults.get("found", find_source())
    say("  1  Sign in with Steam       The patcher downloads the Mac version (2.9 GB) with your account.")
    routes = {"1": "steam", "steam": "steam"}
    if found:
        say(f"  2  The copy Steam has here  {found['depot']} (version {found.get('version') or 'unknown'}).")
        routes.update({"2": "found", "3": "self"})
    say(f"  {3 if found else 2}  Download it yourself     With the Steam console, then give the folder or a zip.")
    routes.setdefault("2", "self")
    route = choice("1, 2 or 3" if found else "1 or 2", routes, "2" if found else "1")
    answers["steam"] = route == "steam"
    answers["depot"] = None
    if route == "steam":
        say("You sign in when the build starts. Your password goes to Steam only and is not saved.")
        say("The build enables the DLC this account owns.")
    elif route == "self":
        say(self_download_steps())
        say(NO_DLC_TEXT)
        answers["depot"] = Path(ask("Folder or zip of the game: ").strip().strip('"'))

    say("\nStep 3 of 5: Download")
    for line in download_text(answers["target"]):
        say(line)
    answers["accept_terms"] = choice("I agree. y or n", {"y": True, "yes": True, "n": False, "no": False}, "n")
    if not answers["accept_terms"]:
        say("Nothing was downloaded.")
        return answers

    say("\nStep 4 of 5: Server")
    say("Online play goes through a relay server. Leave this unless you host your own.")
    while True:
        try:
            answers["server"] = ask(f"Server [{DEFAULT_SERVER}]: ").strip() or DEFAULT_SERVER
            relay, key = split_server(answers["server"])
            break
        except ToolError as error:
            say(f"  {error}")
    ok, text = check_server(relay, key=key) if relay else (False, "No server")
    say(text + ("" if ok else ". The game will not be able to play online with this address until it answers."))

    say("\nStep 5 of 5: Build")
    from . import pctools
    headroom = pctools.commit_headroom_mb()
    answers["low_memory"] = bool(headroom is not None and headroom < LOW_MEMORY_BELOW_MB)
    what = BUILD_TEXT[answers["target"]]
    say(f"{what} It takes {estimate_text(answers['target'], answers['low_memory'])} on this computer.")
    if answers["low_memory"]:
        say("This computer has little memory free, so the build runs a few pieces at a time.")
    say("You can stop it with Ctrl+C and run the patcher again: it carries on from where it was.")
    if answers.get("steam"):
        say("The patcher keeps no Steam sign-in: running it again asks you to sign in again.")
    prompt, default = {"android": ("Save the APK as", APK_NAME), "web": ("Save the browser file as", BUNDLE_NAME),
                       "both": ("Folder for the APK and the browser file", ".")}[answers["target"]]
    answers["out"] = Path(ask(f"{prompt} [{default}]: ").strip().strip('"') or default)
    answers["start"] = choice("Start? y or n", {"y": True, "yes": True, "n": False, "no": False}, "y")
    return answers


# -- ours, not the player's: what the patcher ships ------------------------------------------------

def _dev_run(command: list, what: str, cwd: Path | None = None) -> str:
    proc = subprocess.run([str(word) for word in command], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise ToolError(f"{what} failed:\n{(proc.stdout + proc.stderr)[-3000:]}")
    return proc.stdout + proc.stderr


def make_web_parts(out: Path, tools, sources: Path, patcher: Path, managed: Path, work: Path, say=print,
                   web: bool | None = None, webgl: Path | None = None) -> dict | None:
    """The browser target's parts (``parts/web``): the browser flavour of the mod (``K2CTarget=web``,
    compiled against the WebGL player's engine assemblies) with the plans, the port's JavaScript
    libraries (``lib``) and the game page (``page``). ``web`` None makes them when the WebGL parts
    are fetched; True requires them; False skips them. ``webgl``: the ``WebGLSupport`` folder to
    compile against (default: the fetched one)."""
    from . import mod, pctools, phonetools, phoneweb, webbuild, webgame
    engine = Path(webgl or tools.webgl).resolve() / phoneweb.ENGINE_ASSEMBLIES     # MSBuild reads a relative path from the project
    if web is False or (web is None and not (engine / "UnityEngine.CoreModule.dll").is_file()):
        return None
    if not (engine / "UnityEngine.CoreModule.dll").is_file():
        raise ToolError(f"{engine} is missing: fetch the WebGL parts first (provision --target web)")
    say("parts: the browser mod")
    references = mod.write_references(patcher, managed, engine, work / "ref-web")
    properties = {**mod.mod_build_properties(references, engine, [], "web", intermediate=work / "obj-web"),
                  **phonetools.PREBUILT_MOD_PROPERTIES}
    mod_out = work / "mod-web"
    shutil.rmtree(mod_out, ignore_errors=True)
    _dev_run(["dotnet", "build", sources / "mod" / "K2C.Mod" / "K2C.Mod.csproj", "-c", "Release", "--nologo", "-v", "q",
              "-o", mod_out] + [f"-p:{key}={value}" for key, value in properties.items()], "compiling the browser mod")
    target = out / "web"
    shutil.rmtree(target, ignore_errors=True)
    (target / "mod").mkdir(parents=True)
    shutil.copyfile(mod_out / mod.MOD_ASSEMBLY, target / "mod" / mod.MOD_ASSEMBLY)
    shutil.copyfile(mod.PLAN, target / "mod" / "plan.json")
    shutil.copytree(mod.PLAN_FRAGMENTS, target / "mod" / "plan.d")
    (target / "lib").mkdir()
    for path in sorted(webbuild.WEB_LIB.glob("*.jslib")) + sorted(webbuild.WEB_LIB.glob("*.jspre")):
        shutil.copyfile(path, target / "lib" / path.name)
    (target / "page").mkdir()
    for name in webgame.PAGE_FILES:
        shutil.copyfile(webgame.PAGE / name, target / "page" / name)
    return {"mod_bytes": (target / "mod" / mod.MOD_ASSEMBLY).stat().st_size,
            "lib": sorted(path.name for path in (target / "lib").iterdir()), "bytes": pctools.folder_bytes(target)}


def make_parts(out: Path, tools_root: Path, depot: Path | None = None, work: Path | None = None, say=print,
               java_home: Path | None = None, web: bool | None = None, webgl: Path | None = None) -> dict:
    """Build what the patcher ships, on a developer's machine (this needs the .NET SDK, a JDK and
    the Android SDK's aapt2): the prebuilt mod, the patch tool, the port's own dex, the manifest
    and resources, the licence notices, the direct-connection library, the key maker, and the two
    lists of expected hashes. The fetched tools must be there (``provision`` without parts first).
    """
    from . import androidshell, build as pcbuild, buildpaths, mod, notices, pctools, phonetools, rtc
    from .androidsdk import AndroidSdk
    from .phonebuild import find_data, game_version
    out, tools = Path(out).resolve(), pctools.Tools(Path(tools_root).resolve())
    work = Path(work or out.parent / "parts-work").resolve()      # MSBuild reads a relative path from the project
    depot = Path(depot) if depot else Path((find_source() or {}).get("depot") or "")
    data = find_data(depot)
    version = game_version(data)
    say("parts: the game copy against the list of the pinned version")
    wrong = pinned_list_problems(depot)
    if wrong:
        raise ToolError(f"{len(wrong)} files of {depot} differ from k2c/data's list of the pinned version, which "
                        f"matches Steam's manifest: {', '.join(wrong[:5])}. The parts' list of expected files is made "
                        "from this copy, so it would refuse correct copies. Download the version again into an empty "
                        "folder (Steam can leave old bytes at the end of a file when it updates an earlier download).")
    managed = data / "Managed"
    engine = tools.unity / "PlaybackEngines" / "AndroidPlayer" / "Variations" / "il2cpp" / "Managed"
    player = tools.unity / "PlaybackEngines" / "AndroidPlayer"
    for required in (engine, tools.java / "android.jar", tools.java / "d8.jar"):
        if not required.exists():
            raise ToolError(f"{required} is missing: fetch the tools first (provision)")
    report: dict = {"game_version": version, "mod_version": mod.MOD_VERSION}

    # Copies of the sources: the mod's and the patcher's own folders keep other builds' files.
    sources = work / "src"
    shutil.rmtree(sources, ignore_errors=True)
    skip = shutil.ignore_patterns("obj", "bin", "*.user")
    for relative in ("mod", "patch-tool", "phone-patch/K2C.PhonePatch", "native/rtc/cs"):
        shutil.copytree(layout.PORT / relative, sources / relative, ignore=skip)
    say("parts: the patch tool and the mod")
    patcher_out = work / "patcher"
    _dev_run(["dotnet", "build", sources / "patch-tool" / "K2C.Patcher.csproj", "-c", "Release", "--nologo", "-v", "q",
              "-o", patcher_out], "building the patcher")
    references = mod.write_references(patcher_out / "k2c-patcher.dll", managed, engine, work / "ref")
    # No DLC and no addresses: the stamp tool writes the player's values at build time. The patch
    # version and the co-op protocol are compiled in (k2c/version.py).
    properties = {**mod.mod_build_properties(references, engine, []), **phonetools.PREBUILT_MOD_PROPERTIES}
    mod_out = work / "mod"
    shutil.rmtree(mod_out, ignore_errors=True)
    _dev_run(["dotnet", "build", sources / "mod" / "K2C.Mod" / "K2C.Mod.csproj", "-c", "Release", "--nologo", "-v", "q",
              "-o", mod_out] + [f"-p:{key}={value}" for key, value in properties.items()], "compiling the mod")
    shutil.rmtree(out / "mod", ignore_errors=True)
    (out / "mod").mkdir(parents=True)
    shutil.copyfile(mod_out / mod.MOD_ASSEMBLY, out / "mod" / mod.MOD_ASSEMBLY)
    shutil.copyfile(mod.PLAN, out / "mod" / "plan.json")
    shutil.copytree(mod.PLAN_FRAGMENTS, out / "mod" / "plan.d")
    report["mod_bytes"] = (out / "mod" / mod.MOD_ASSEMBLY).stat().st_size
    report["web"] = make_web_parts(out, tools, sources, patcher_out / "k2c-patcher.dll", managed, work, say, web, webgl)

    # The patch tool for the host these parts are packaged on (PyInstaller does not cross-build either).
    spec = pctools.host_spec()
    patch_out = out / "phonepatch"
    shutil.rmtree(patch_out, ignore_errors=True)
    # No debug information: an assembly's debug directory names the folder it was compiled in.
    _dev_run(["dotnet", "publish", sources / "phone-patch" / "K2C.PhonePatch" / "K2C.PhonePatch.csproj", "-c", "Release",
              "-r", spec.patch_rid, "--self-contained", "true", "--nologo", "-v", "q", *buildpaths.DOTNET_NO_DEBUG,
              "-o", patch_out], "publishing the patch tool")
    for path in list(patch_out.glob("*.pdb")):
        path.unlink()
    if spec.exe:
        pctools._hard_link(patch_out / f"k2c-phonepatch{spec.exe}", patch_out / "k2c-phonepatch")
    report["phonepatch_bytes"] = pctools.folder_bytes(patch_out)
    report["phonepatch_rid"] = spec.patch_rid

    say("parts: the Java side")
    if java_home is None:
        candidates = [os.environ.get("JAVA_HOME")] + sorted(
            str(path) for path in Path("C:/Program Files/Eclipse Adoptium").glob("jdk-17*"))
        java_home = next((Path(item) for item in candidates if item and (Path(item) / "bin" / "javac.exe").is_file()
                          or item and (Path(item) / "bin" / "javac").is_file()), None)
    if java_home is None:
        raise ToolError("a JDK 17 is needed to make the patcher's parts (set JAVA_HOME)")
    activity = player / "Source" / "com" / "unity3d" / "player" / "UnityPlayerActivity.java"
    classes_jar = player / "Variations" / "il2cpp" / "Release" / "Classes" / "classes.jar"
    report["own_dex"] = phonetools.own_classes_dex(tools.java / "android.jar", tools.java / "d8.jar", classes_jar,
                                                   activity, layout.ANDROID_SHELL / "java", work / "own",
                                                   out / "java" / "own.dex", java_home)
    key_classes = work / "keygen"
    shutil.rmtree(key_classes, ignore_errors=True)
    key_classes.mkdir(parents=True)
    key_sources = [phonetools.KEYGEN_SOURCE]
    env_source = getattr(phonetools, "KEYGEN_ENV_SOURCE", None)     # the maker that reads its password from the environment
    if env_source is not None and Path(env_source).is_file():
        key_sources.append(env_source)
    _dev_run([java_home / "bin" / "javac", "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8",
              "-d", key_classes, *key_sources], "compiling KeyGen")
    with zipfile.ZipFile(out / "java" / "keygen.jar", "w", zipfile.ZIP_STORED) as jar:
        for path in sorted(key_classes.rglob("*.class")):
            jar.write(path, path.relative_to(key_classes).as_posix())

    say("parts: manifest, resources, notices")
    shell = androidshell.link_shell(AndroidSdk.locate(), work / "shell", pcbuild.DEFAULT_PACKAGE, pcbuild.DEFAULT_LABEL,
                                    pcbuild.VERSION_CODE, pcbuild.PORT_VERSION, version or "")
    shutil.copyfile(shell, out / "shell.apk")
    shutil.copyfile(shell.with_name(versions.SHELL_RECORD), out / versions.SHELL_RECORD)
    libraries = {abi: rtc.built_library(f"android-{abi}") for abi in ABIS}
    shutil.rmtree(out / "lib", ignore_errors=True)
    for abi, library in libraries.items():
        if library is not None:
            (out / "lib" / abi).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(library, out / "lib" / abi / "libk2c_rtc.so")
    report["rtc"] = sorted(abi for abi, library in libraries.items() if library is not None)
    shutil.rmtree(out / "apk", ignore_errors=True)
    assets = pcbuild.notice_assets(bool(report["rtc"]), notices.source_location(notices.load(), None))
    for name, content in assets.items():
        target = out / "apk" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    say("parts: lists of expected hashes")
    unity_list = mod.ROOT / "tools" / "phone" / "unity-dl" / "manifest-6000.3.8f1.json"
    if unity_list.is_file():
        shutil.copyfile(unity_list, out / "unity-manifest.json")
    report["unity_list"] = unity_list.is_file()
    expected = make_expected(depot)
    (out / f"game-{version}.json").write_text(json.dumps(expected), encoding="utf-8")
    report["game_files_listed"] = len(expected["files"])
    report["bytes"] = pctools.folder_bytes(out)
    (out / "parts.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


# -- ours, not the player's: the packaged program --------------------------------------------------

#: The packaging tools, pinned (``python -m k2c pcpatcher package``); the pipeline's own packages come
#: from requirements.txt, pinned there. Installed into a private environment under the ignored
#: ``tools/pc-patcher/``, never into the Python that runs this command.
PACKAGING_PINS = ("pyinstaller==6.22.3", "pyinstaller-hooks-contrib==2026.10", "altgraph==0.17.5",
                  "pefile==2024.8.26", "pywin32-ctypes==0.2.3", "packaging==26.4", "setuptools==84.2.1")
#: Linux: the package is made from conda-forge's Python, whose Tk has an "xft" build that draws the
#: system's fonts (python-build-standalone's, which uv and similar installers give, is built without
#: Xft and gets only the X server's core fonts). The environment's packages are pinned with their
#: SHA-256 in this explicit list; micromamba, pinned below, installs it and checks every sum.
LINUX_PYTHON_LOCK = layout.PC_PATCHER / "linux-python.lock"
#: micromamba's static program for Linux x64 (mamba-org/micromamba-releases, BSD-3-Clause).
MICROMAMBA = {"version": "2.10.0-0", "bytes": 19028608,
              "url": "https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-0/micromamba-linux-64",
              "sha256": "701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd"}
#: The Linux console program's name.
PROGRAM = "k2c-patcher"
#: The patcher's name in ``--version`` (the release checks the line).
NAME = "K2C Port Patcher"
#: The two programs (docs/patchers/pc-patcher.md, "The window and the console program"). The console
#: program is the patcher: every command, and every job the window gives it (``frontend``,
#: ``k2c.pcengine``). The windowed one is the window alone (``k2c.pcgui``): for each job it starts the
#: console program beside it, without a console window, and shows what that says.
CLI_PROGRAM, GUI_PROGRAM = "K2C_Patcher_cli", "K2C_Patcher_gui"
#: Linux names: no capitals, no ending; the window is the one the launcher file starts.
LINUX_GUI_PROGRAM = "k2c-patcher-gui"
#: The programs of the package, as data a plan for another host can reuse: the name, whether it is a
#: windowed program (no console window), its entry (:data:`ENTRIES`), and whether it carries the
#: patcher's icon. The first is the console program. They share one ``_internal/`` that holds all the
#: code, as files (PyInstaller's ``--debug noarchive``): each program file is PyInstaller's starter and its
#: entry script, so the second costs about 1 MB, not a second copy of the code.
PROGRAMS = ({"name": CLI_PROGRAM, "windowed": False, "entry": "console", "icon": False},
            {"name": GUI_PROGRAM, "windowed": True, "entry": "window", "icon": True})
#: Written into a package folder, so a later run knows it may replace it.
PACKAGE_MARKER = ".k2c-pcpatcher-package"
#: Linux: PyInstaller's starter points LD_LIBRARY_PATH at the package's own libraries; the programs
#: this one starts (the console program the window starts, the build's tools) get the caller's value back.
_RESTORE_LIBRARY_PATH = ('    if "LD_LIBRARY_PATH_ORIG" in os.environ:\n'
                         '        os.environ["LD_LIBRARY_PATH"] = os.environ.pop("LD_LIBRARY_PATH_ORIG")\n'
                         '    else:\n'
                         '        os.environ.pop("LD_LIBRARY_PATH", None)\n')


def _entry_script(role: str, module: str, function: str, linux: bool) -> str:
    """A program's entry script: ``function`` of ``module`` runs, after freeze_support() (the browser
    target's audio export uses a process pool, whose workers start the program again and end there:
    such a start never opens the window)."""
    return (f'# Made by python -m k2c pcpatcher package: the {role} program\'s entry point.\n'
            f'import multiprocessing\nimport os\nimport sys\n\nfrom {module} import {function}\n\n\n'
            'def start():\n'
            + (_RESTORE_LIBRARY_PATH if linux else '')
            + f'    return {function}()\n\n\n'
            'if __name__ == "__main__":\n    multiprocessing.freeze_support()\n    sys.exit(start())\n')


ENTRIES = {"console": _entry_script("console", "k2c.pcpatcher", "main", False),
           "window": _entry_script("windowed", "k2c.pcgui", "launch", False),
           "console-linux": _entry_script("console", "k2c.pcpatcher", "main", True),
           "window-linux": _entry_script("windowed", "k2c.pcgui", "launch", True)}
ENTRY_SCRIPT, WINDOW_ENTRY_SCRIPT = ENTRIES["console"], ENTRIES["window"]
#: Linux: ``k2c-patcher`` (the console program) and ``k2c-patcher-gui`` (the window, which the
#: launcher file starts).
LINUX_PROGRAMS = ({"name": PROGRAM, "windowed": False, "entry": "console-linux", "icon": False},
                  {"name": LINUX_GUI_PROGRAM, "windowed": True, "entry": "window-linux", "icon": False})
#: The icon's source; the .ico and the window's PNG are drawn from it at packaging time.
ICON_SVG = layout.ROOT / "design" / "icons" / "chosen" / "patcher.svg"
#: What each host's package holds and how it is handed out. ``programs``: the programs PyInstaller
#: makes (the first is the one ``package`` checks with ``--version`` and the release starts);
#: ``hidden``: modules named to PyInstaller besides what it finds (Linux: the window's toolkit);
#: ``strip``: the libraries' symbol tables taken out (Linux: the package is 201 MB with them, 153 MB
#: without); ``release``: the archive the release makes; ``python``: where the packaging Python
#: comes from (``venv``: a venv of the Python running the command; ``conda``: the environment of
#: :data:`LINUX_PYTHON_LOCK`); ``system``: libraries PyInstaller collects that are taken out of the
#: package again, so the player's own are used (Linux: X11 and the fonts: fontconfig must read the
#: system's configuration and fonts, and every X desktop has these); ``fonts``: the font system the
#: window's self-test must report (Tk's ``fontsystem``), else the package is refused. The window's
#: toolkit (tkinter) goes into every host's package.
PACKAGE_HOSTS = {
    "windows-x64": {"programs": PROGRAMS, "hidden": (), "strip": False, "release": "zip", "python": "venv",
                    "system": (), "fonts": None},
    "linux-x64": {"programs": LINUX_PROGRAMS, "hidden": ("tkinter",), "strip": True, "release": "tar.gz",
                  "python": "conda",
                  "system": ("libX11.so.6", "libXau.so.6", "libXdmcp.so.6", "libxcb.so.1", "libfontconfig.so.1",
                             "libfreetype.so.6", "libpng16.so.16"),
                  "fonts": "xft"},
}


def packaging_root() -> Path:
    """Where the packaging environment and its scratch folder live (ignored by git)."""
    return layout.ROOT / "tools" / "pc-patcher"


def package_host(host: str | None = None) -> dict:
    """:data:`PACKAGE_HOSTS` for a host (default: this one); a host without an entry is refused."""
    from . import pctools
    host = host or pctools.host_name()
    if host not in PACKAGE_HOSTS:
        raise ToolError(f"the PC patcher is not packaged for {host} (it is for: {', '.join(PACKAGE_HOSTS)}; "
                        "docs/patchers/pc-patcher.md, 'macOS (not built)')")
    return PACKAGE_HOSTS[host]


def executable_name(name: str, host: str | None = None) -> str:
    """A program's file name on a host (default: this one)."""
    from . import pctools
    return f"{name}.exe" if (host or pctools.host_name()).startswith("windows") else name


def first_program(host: str | None = None) -> str:
    """The file name of the program ``package`` checks and the release starts, on a host."""
    return executable_name(package_host(host)["programs"][0]["name"], host)


def package_plan(out: Path, work: Path, host: str | None = None, programs=None) -> dict:
    """What goes into the package and how: for each program the PyInstaller command line (without the
    interpreter) and its entry script, and the data. Pure, so a unit test can read it. ``host``: whose
    package (default: this computer's; PyInstaller makes programs for the computer it runs on only);
    ``programs``: instead of the host's own list. ``pyinstaller`` and ``entry`` at the top are the
    first program's (the console program)."""
    repo = layout.ROOT
    data = repo / "k2c" / "data"
    spec = package_host(host)
    programs = spec["programs"] if programs is None else programs
    shared = [
        "--onedir", "--noconfirm", "--clean", "--noupx",
        # The code as files in the shared _internal/, not as an archive inside each program file: the
        # programs share it, so it ships once (the archive made each program 7.6 MB). PyInstaller 6
        # names it a debug option; it changes only where the compiled modules are stored.
        "--debug", "noarchive",
        "--paths", str(repo),
        # The stages are imported by name in the stage processes (k2c.phonebuild and what it loads).
        "--collect-submodules", "k2c",
        "--collect-all", "UnityPy", "--collect-data", "archspec", "--collect-data", "texture2ddecoder",
        # The browser target's data stage: the ASTC encoder for the textures. The sounds need no FMOD
        # (k2c.webaudio reads the setup headers from the game's own player): UnityPy's audio export
        # imports fmod_toolkit, which brings FMOD's proprietary library, so it is kept out (FMOD_MODULES).
        "--collect-all", "astc_encoder",
        *(argument for module in FMOD_MODULES for argument in ("--exclude-module", module)),
        # The lists of expected sums that ship with the package (k2c/data: Unity's files, the depot).
        "--add-data", f"{data}{os.pathsep}k2c/data",
        # The Steam sign-in tool, compiled by package(), and the pin list of the jars it fetches at run time.
        "--add-data", f"{work / 'steamtool'}{os.pathsep}k2c/steamtool",
        # The window's icon (.ico) and picture (.png), drawn from the SVG by package().
        "--add-data", f"{work / 'icons'}{os.pathsep}k2c/icons",
        # tkinter stays in: the window (k2c.pcgui) is made with it.
        *(argument for module in spec["hidden"] for argument in ("--hidden-import", module)),
        # Checking patch bundles' signatures (k2c.patchbundle, k2c.pcpatches): named, though the
        # analysis finds them, because a package without them would quietly offer no patch download.
        "--hidden-import", "cryptography.hazmat.primitives.asymmetric.ec",
        "--hidden-import", "cryptography.hazmat.primitives.serialization",
        "--exclude-module", "unittest", "--exclude-module", "pytest",
        *(["--strip"] if spec["strip"] else []),
    ]
    made = []
    for program in programs:
        slug = program["entry"]                   # the scratch folders by role
        script = work / f"{program['name']}.py"
        arguments = [str(script), "--name", program["name"], "--windowed" if program["windowed"] else "--console",
                     "--distpath", str(work / "dist" / slug), "--workpath", str(work / "build" / slug),
                     "--specpath", str(work)] + shared
        if program.get("icon"):
            arguments += ["--icon", str(work / "icons" / "patcher.ico")]
        made.append(dict(program, script=str(script), entry_script=ENTRIES[program["entry"]], pyinstaller=arguments,
                         program=executable_name(program["name"], host),
                         dist=str(work / "dist" / slug / program["name"])))
    return {"programs": made, "pyinstaller": made[0]["pyinstaller"], "entry": made[0]["entry_script"],
            "program": made[0]["program"], "release": spec["release"], "python": spec["python"],
            "system": list(spec["system"]), "fonts": spec["fonts"],
            "icon": {"svg": str(ICON_SVG), "ico": str(work / "icons" / "patcher.ico"),
                     "png": str(work / "icons" / "patcher.png")},
            "out": str(out), "data": sorted(path.name for path in data.iterdir() if path.is_file())}


def packaging_python(root: Path | None = None, say=print) -> Path:
    """The private environment with PyInstaller and the pipeline's packages, made or brought up to the
    pins when they changed (a stamp holds the SHA-256 of the pins). Its Python is the one running this
    command (a venv), or on Linux conda-forge's (:func:`conda_python`)."""
    root = Path(root or packaging_root())
    if package_host()["python"] == "conda":
        return conda_python(root, say)
    venv = root / "package-venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    requirements = layout.ROOT / "requirements.txt"
    wanted = hashlib.sha256(("\n".join(PACKAGING_PINS) + "\n").encode() + requirements.read_bytes()).hexdigest()
    stamp = venv / "k2c-pins.sha256"
    if python.is_file() and stamp.is_file() and stamp.read_text(encoding="ascii").strip() == wanted:
        return python
    if not python.is_file():
        say(f"making the packaging environment in {venv}")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    say("installing the pinned packaging tools and the pipeline's packages")
    subprocess.run([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    *PACKAGING_PINS, "-r", str(requirements)], check=True)
    stamp.write_text(wanted + "\n", encoding="ascii")
    return python


def lock_packages(lock: Path | None = None) -> list[str]:
    """The package addresses of an explicit conda list (each ``<url>#sha256:<sum>``)."""
    text = Path(lock or LINUX_PYTHON_LOCK).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith(("#", "@"))]


def conda_python(root: Path, say=print) -> Path:
    """Linux: the packaging environment ``<root>/package-env``, made from :data:`LINUX_PYTHON_LOCK` by
    micromamba (:data:`MICROMAMBA`, fetched once into ``<root>/micromamba`` and checked by its sum),
    then the pinned packaging tools and the pipeline's packages from PyPI, as on Windows. Made again
    when a pin changes (a stamp holds the SHA-256 of the pins, the list and micromamba's sum).
    micromamba reads no configuration of the user's (``--no-rc``) and keeps its download cache in
    ``<root>``; the cache is deleted afterwards."""
    from . import pctools
    env = root / "package-env"
    python = env / "bin" / "python"
    requirements = layout.ROOT / "requirements.txt"
    wanted = hashlib.sha256(("\n".join(PACKAGING_PINS) + "\n").encode() + requirements.read_bytes()
                            + LINUX_PYTHON_LOCK.read_bytes() + MICROMAMBA["sha256"].encode()).hexdigest()
    stamp = env / "k2c-pins.sha256"
    if python.is_file() and stamp.is_file() and stamp.read_text(encoding="ascii").strip() == wanted:
        return python
    tool = root / "micromamba"
    program = tool / "micromamba"
    if not program.is_file() or hashlib.sha256(program.read_bytes()).hexdigest() != MICROMAMBA["sha256"]:
        say(f"downloading micromamba {MICROMAMBA['version']} ({MICROMAMBA['bytes'] / 2**20:.0f} MB) from "
            f"{MICROMAMBA['url']}")
        pctools.fetch_whole(pctools.WholePackage("micromamba", f"micromamba {MICROMAMBA['version']}", MICROMAMBA["url"],
                                                 MICROMAMBA["bytes"], MICROMAMBA["sha256"], "BSD-3-Clause", False,
                                                 "micromamba"), tool, root / "micromamba-download", say=say)
        shutil.rmtree(root / "micromamba-download", ignore_errors=True)
        program.chmod(0o755)
    shutil.rmtree(env, ignore_errors=True)
    cache = root / "micromamba-cache"
    say(f"making the packaging environment in {env}: {len(lock_packages())} conda-forge packages pinned in "
        f"{LINUX_PYTHON_LOCK.relative_to(layout.ROOT)}")
    try:
        subprocess.run([str(program), "create", "--yes", "--quiet", "--no-rc", "--prefix", str(env),
                        "--file", str(LINUX_PYTHON_LOCK)],
                       env=dict(os.environ, MAMBA_ROOT_PREFIX=str(cache)), check=True)
    finally:
        shutil.rmtree(cache, ignore_errors=True)
    say("installing the pinned packaging tools and the pipeline's packages")
    subprocess.run([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    *PACKAGING_PINS, "-r", str(requirements)], check=True)
    stamp.write_text(wanted + "\n", encoding="ascii")
    return python


def package_steam_tool(folder: Path, libs_folder: Path, say=print) -> Path:
    """What the package carries for the Steam sign-in: the compiled tool (our code only: the PC front
    and the phone app's shared Steam classes, not the tests' made-up Steam) and the pin list. The
    third-party jars are not in the package: the patcher fetches them on first sign-in and checks
    every sum (docs/patchers/pc-patcher.md, "Steam sign-in")."""
    from . import pcsteam
    folder.mkdir(parents=True, exist_ok=True)
    libs = pcsteam.fetch_libraries(libs_folder, say)      # to compile against
    jar = pcsteam.compile_tool(folder / pcsteam.TOOL_JAR, libs)
    shutil.copyfile(pcsteam.pin_file(), folder / "steam-libs.json")
    return jar


#: Linux: a launcher file beside the programs that starts the window (a file manager starts it after
#: "Allow Launching"; %k is the launcher's own path, so the folder can be anywhere) and a short note
#: on starting it.
LINUX_LAUNCHER = r"""[Desktop Entry]
Type=Application
Name=K2C Port Patcher
Comment=Build Kingdom Two Crowns for Android or the browser from your own Steam copy
Exec=sh -c "exec \\"\\$(dirname \\"\\$1\\")/k2c-patcher-gui\\"" sh %k
Terminal=false
Categories=Game;Utility;
"""
LINUX_README = """\
K2C Port patcher {version} for Linux (x64)

Start it
  Double-click "K2C Patcher.desktop" (or k2c-patcher-gui): the window. Some file managers first
  ask whether to trust it, or need it allowed to launch (right-click it and look for "Allow
  Launching" or Properties).
  Or in a terminal, in this folder:   ./k2c-patcher wizard     (the steps, asked one by one)
                                      ./k2c-patcher --help     (every command)
  The window does its work through k2c-patcher: keep the two together.

Keep the folder together: the programs need _internal/ and parts/ beside them.
Nothing is installed. The tools the patcher downloads go to ~/.local/share/k2c-patcher
(or $XDG_DATA_HOME/k2c-patcher). Delete that folder and this one to remove everything.

Needs: Linux on x64 with glibc 2.35 or newer (made and tested on Ubuntu 22.04), about 12 GB
free for the Android game, and an internet connection for the first build.
"""


def desktop_files(host: str) -> dict[str, str]:
    """Files written beside the program for a host's players (none on Windows)."""
    if not host.startswith("linux"):
        return {}
    return {"K2C Patcher.desktop": LINUX_LAUNCHER, "README.txt": LINUX_README.format(version=PATCHER_VERSION)}


#: Python packages that bring FMOD's library (Firelight's, not open source); never in the package.
FMOD_MODULES = ("fmod_toolkit", "pyfmodex")


def fmod_files(folder: Path) -> list[str]:
    """Files under ``folder`` (a package) that are FMOD's library or its Python bindings."""
    return sorted(path.relative_to(folder).as_posix() for path in Path(folder).rglob("*")
                  if "fmod" in path.name.lower() and (path.is_file() or path.name.lower() in FMOD_MODULES))


def package(out: Path, parts: Path | None, python: Path | None = None, say=print,
            patch_key: Path | None = None) -> dict:
    """Package the PC patcher into ``out``: the host's programs (Windows: ``K2C_Patcher_cli.exe``, the
    console program, and ``K2C_Patcher_gui.exe``, the window) sharing one ``_internal/``, and ``parts/``
    (the folder ``make_parts`` writes; ``None`` leaves it out, for a test of the program alone). ``out``
    must be new, empty, or a package this function made. Checks ``--version`` and the window's
    ``--self-test``. ``patch_key``: the public key patch bundles must be signed with, written to
    ``_internal/k2c/patch-key.pem`` (``k2c.pcpatches.key_file``); without one the package never
    offers a patch download. Returns what was made, with sizes."""
    from . import pctools
    package_host()                         # refuses a host this patcher is not packaged for
    out = Path(out).resolve()
    key_text = None
    if patch_key is not None:
        key_text = Path(patch_key).read_bytes()
        if b"PRIVATE KEY" in key_text or b"BEGIN PUBLIC KEY" not in key_text:
            raise ToolError(f"{patch_key} is not a public key (PEM): give public.pem, never the private half")
    if parts is not None:
        parts = Path(parts).resolve()
        if not (parts / "mod" / "K2C.Mod.dll").is_file():
            raise ToolError(f"{parts} holds no parts: make them first (python -m k2c.pcpatcher parts --out {parts} "
                            "--tools tools/pc-patcher), or pass --without-parts for a package to test the program alone")
    if out.exists() and any(out.iterdir()) and not (out / PACKAGE_MARKER).is_file():
        raise ToolError(f"{out} is not empty and is not a package made here; pick a new folder")
    if layout.ROOT in out.parents and not any(part in ("work", "dist", "tools", "out") for part in
                                                 out.relative_to(layout.ROOT).parts[:1]):
        raise ToolError(f"{out} lies in the tracked tree; use work/, dist/ or a folder outside the repository")
    root = packaging_root()
    python = Path(python) if python else packaging_python(root, say)
    work = root / "package-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        from . import pcgui
        plan = package_plan(out, work)
        for program in plan["programs"]:
            Path(program["script"]).write_text(program["entry_script"], encoding="utf-8")
        say("drawing the icon from " + str(ICON_SVG.relative_to(layout.ROOT)))
        pcgui.write_icon(ICON_SVG, Path(plan["icon"]["ico"]), Path(plan["icon"]["png"]))
        say("compiling the Steam sign-in tool")
        package_steam_tool(work / "steamtool", root / "steam", say)
        started = time.monotonic()
        env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "K2C_"))}
        for program in plan["programs"]:
            say(f"packaging {program['program']} (PyInstaller, one folder)")
            result = subprocess.run([str(python), "-m", "PyInstaller", "--log-level", "WARN", *program["pyinstaller"]],
                                    cwd=str(work), env=env, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace")
            if result.returncode != 0:
                raise ToolError(f"PyInstaller failed for {program['program']}:\n" + (result.stdout + result.stderr)[-3000:])
        if out.exists():
            shutil.rmtree(out)
        first, *others = plan["programs"]
        shutil.copytree(first["dist"], out)
        for program in others:           # the programs share one _internal (the code too): the same files
            mine, theirs = _folder_list(out / "_internal"), _folder_list(Path(program["dist"]) / "_internal")
            if mine != theirs:
                differ = sorted(set(mine.items()) ^ set(theirs.items()))[:8]
                raise ToolError(f"{program['program']} needs other files in _internal than {first['program']}: {differ}")
            shutil.copy2(Path(program["dist"]) / program["program"], out / program["program"])
        for name in plan["system"]:      # the player's own libraries are used (PACKAGE_HOSTS, "system")
            (out / "_internal" / name).unlink(missing_ok=True)
        if not (out / "_internal" / "k2c" / "steamtool" / "k2c-steam.jar").is_file():
            raise ToolError("the package lacks the Steam sign-in tool (_internal/k2c/steamtool/k2c-steam.jar)")
        fmod = fmod_files(out)
        if fmod:
            raise ToolError(f"the package carries FMOD, which it must not ship: {', '.join(fmod[:5])}")
        (out / PACKAGE_MARKER).write_text("made by python -m k2c pcpatcher package; replaced by the next run\n",
                                          encoding="utf-8")
        if parts is not None:
            shutil.copytree(parts, out / "parts")
        key_path = out / "_internal" / "k2c" / "patch-key.pem"           # k2c.pcpatches.KEY_NAME
        key_path.unlink(missing_ok=True)
        if key_text is not None:
            key_path.write_bytes(key_text)
        for name, text in desktop_files(pctools.host_name()).items():
            (out / name).write_text(text, encoding="utf-8", newline="\n")
            if name.endswith(".desktop"):
                os.chmod(out / name, 0o755)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    program = out / plan["program"]
    answer = subprocess.run([str(program), "--version"], capture_output=True, text=True, timeout=120)
    if answer.returncode != 0 or not answer.stdout.startswith(f"{NAME} {PATCHER_VERSION}"):
        raise ToolError(f"the packaged program does not start: {answer.returncode} {answer.stdout}{answer.stderr}")
    # The window's self-test, through the console program beside it. Linux: it needs a display (else
    # it is skipped).
    has_display = os.name == "nt" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    windows = [out / made["program"] for made in plan["programs"] if made["windowed"] and has_display]
    self_test = None
    for window in windows:               # the window's own smoke test: every screen with the stand-in engine
        say(f"running {window.name} --self-test")
        pictures = Path(tempfile.mkdtemp(prefix="k2c-gui-self-test-"))
        try:
            ran = subprocess.run([str(window), "--self-test", str(pictures)], timeout=600)
            failed = pictures / "self-test-failed.txt"
            if ran.returncode != 0 or not (pictures / "self-test.json").is_file():
                why = failed.read_text(encoding="utf-8")[-3000:] if failed.is_file() else "no answer"
                raise ToolError(f"{window.name} --self-test failed ({ran.returncode}): {why}")
            report = json.loads((pictures / "self-test.json").read_text(encoding="utf-8"))
            fonts = report.get("fonts") or {}
            if plan["fonts"] and fonts.get("system") != plan["fonts"]:
                raise ToolError(f"{window.name}'s window draws its text with Tk's '{fonts.get('system')}' font "
                                f"system, not '{plan['fonts']}': it would not use the system's fonts "
                                "(docs/patchers/pc-patcher.md, 'Linux x64')")
            self_test = {"program": window.name, "pictures": len(report["pictures"]), "fonts": fonts}
        finally:
            shutil.rmtree(pictures, ignore_errors=True)
    sizes = {"program_and_internal": pctools.folder_bytes(out) - (pctools.folder_bytes(out / "parts")
                                                                  if (out / "parts").is_dir() else 0),
             "parts": pctools.folder_bytes(out / "parts") if (out / "parts").is_dir() else 0}
    sizes["total"] = sizes["program_and_internal"] + sizes["parts"]
    sizes["programs"] = {made["program"]: (out / made["program"]).stat().st_size for made in plan["programs"]}
    return {"out": str(out), "program": str(program), "programs": [made["program"] for made in plan["programs"]],
            "window": str(windows[0]) if windows else None, "self_test": self_test, "version": answer.stdout.strip(),
            "bytes": sizes, "seconds": round(time.monotonic() - started, 1), "with_parts": parts is not None,
            "patch_key": key_text is not None}


def _folder_list(folder: Path) -> dict[str, int]:
    """Every file under ``folder``, by relative path, with its size."""
    return {path.relative_to(folder).as_posix(): path.stat().st_size for path in folder.rglob("*") if path.is_file()}


# -- command line -------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=Path(sys.executable).stem if FROZEN else "python -m k2c.pcpatcher",
                                     description="Build the Android game and the browser build from your own Steam "
                                                 "copy of Kingdom Two Crowns.")
    parser.add_argument("--version", action="version",
                        version=f"{NAME} {PATCHER_VERSION} (patch {versions.PATCH_VERSION}, co-op protocol "
                                f"{versions.PROTOCOL_VERSION}, relay protocol {versions.RELAY_PROTOCOL})")
    sub = parser.add_subparsers(dest="command", required=True,
                                metavar="{wizard,build,provision,source,server,updates}")

    def common(command, with_out=True):
        command.add_argument("--depot", type=Path, help="the game: the depot_701162 folder, or a zip of it "
                                                        "(default: the Mac copy Steam has on this computer)")
        command.add_argument("--tools", type=Path, help="folder for the fetched tools (default: the patcher's own)")
        command.add_argument("--parts", type=Path, help="the patcher's own parts (default: shipped with it)")
        command.add_argument("--work", type=Path, help="folder for the build's intermediate files")
        if with_out:
            command.add_argument("--out", type=Path, help="where to save the APK or the browser file (.k2cweb); "
                                                          "with --target both, a folder for the two")

    def no_check(command):
        command.add_argument("--no-update-check", action="store_true",
                             help="do not ask release.json whether a newer patcher exists (this run only; "
                                  "'updates off' turns the daily check off for good)")

    wizard_parser = sub.add_parser("wizard", help="the five steps, asked one after the other")
    common(wizard_parser, with_out=False)
    no_check(wizard_parser)
    build_parser = sub.add_parser("build", help="build without questions")
    common(build_parser)
    no_check(build_parser)
    build_parser.add_argument("--target", choices=TARGETS + tuple(TARGET_ALIASES), default="android",
                              help="android: the APK; web (or browser): the browser file game.k2cweb; both")
    build_parser.add_argument("--optimize", choices=("O2", "roundtrip", "none"), help=argparse.SUPPRESS)
    build_parser.add_argument("--abi", choices=ABIS, default="arm64-v8a", help="phones are arm64-v8a")
    build_parser.add_argument("--server", default=DEFAULT_SERVER, help="the relay for online play (a host name or a "
                              f"wss:// address; default {DEFAULT_SERVER}); 'none' bakes none in")
    build_parser.add_argument("--release-url", metavar="URL", help="the release file the game asks once a day whether "
                              "a newer patch exists (https://); default: /release.json on the server's host")
    build_parser.add_argument("--low-memory", action="store_true", help="for computers with little memory: fewer "
                              "compilers at a time, the memory-saving settings of the tools")
    build_parser.add_argument("--jobs", type=int, help="compilers at a time")
    build_parser.add_argument("--generics", choices=("default", "full"), default="default",
                              help="full: less code to compile and a smaller game library")
    build_parser.add_argument("--graphics", choices=("vulkan", "gles3"), default="vulkan")
    build_parser.add_argument("--steam", action="store_true", help="sign in with Steam and download the game into the "
                              "patcher's folder (asks the account name, the password and the Steam Guard code)")
    build_parser.add_argument("--use-anyway", action="store_true", help="build with game files that did not pass "
                              "the check (another game version, or changed files); the game may not work")
    build_parser.add_argument("--delete-old-copy", action="store_true", help="when the game copy in the patcher's own "
                              "folder (a Steam download or an unpacked zip) does not pass the check, delete it and "
                              "stop; a folder you gave is never deleted")
    build_parser.add_argument("--accept-terms", action="store_true", help="agree to Unity's terms and the Android SDK "
                              "licence, under which the tools are downloaded")
    build_parser.add_argument("--machine", action="store_true", help="print the stages' own lines (@progress ...)")
    build_parser.add_argument("--no-isolation", action="store_true", help=argparse.SUPPRESS)
    build_parser.add_argument("--wait-for-memory", action="store_true", help=argparse.SUPPRESS)
    provision_parser = sub.add_parser("provision", help="fetch the tools and Unity's parts")
    common(provision_parser, with_out=False)
    provision_parser.add_argument("--abi", action="append", choices=ABIS)
    provision_parser.add_argument("--accept-terms", action="store_true")
    provision_parser.add_argument("--target", choices=TARGETS + tuple(TARGET_ALIASES), default="android")
    source_parser = sub.add_parser("source", help="the game copy")
    source_sub = source_parser.add_subparsers(dest="what", required=True)
    source_sub.add_parser("find", help="where Steam has the Mac version on this computer")
    source_sub.add_parser("steps", help="how to download it yourself")
    check_parser = source_sub.add_parser("check", help="compare a copy with the expected files")
    check_parser.add_argument("path", type=Path)
    check_parser.add_argument("--parts", type=Path)
    server_parser = sub.add_parser("server", help="check a server address")
    server_parser.add_argument("address", nargs="?", default=DEFAULT_SERVER)
    updates_parser = sub.add_parser("updates", help="the daily check for a newer patcher: on, off, check, url, patch")
    updates_parser.add_argument("what", nargs="?", choices=("on", "off", "check", "url", "patch"),
                                help="on or off: the daily check; check: ask now; url: ask this release.json "
                                     "first (none: only the server's); patch: download and install the newer "
                                     "patch on offer; nothing: what it does and last saw")
    updates_parser.add_argument("address", nargs="?", help="with url: https://.../release.json, or none")
    # The hidden commands are added without help: argparse lists a command with help=SUPPRESS as
    # "==SUPPRESS==" in --help, and leaves one without help out.
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("id")
    stage_parser.add_argument("--config", required=True, type=Path)
    stage_parser.add_argument("--web", action="store_true")
    stage_parser.add_argument("--patch-code", type=Path)
    # The window's jobs, in JSON lines on stdin and stdout (k2c.pcengine; docs/patchers/pc-patcher.md).
    frontend_parser = sub.add_parser("frontend")
    frontend_parser.add_argument("job", choices=("find", "prepare", "server", "build", "updates", "patch"))
    run_parser = sub.add_parser("run")      # stages of an existing configuration
    run_parser.add_argument("--config", required=True, type=Path)
    run_parser.add_argument("--web", action="store_true")
    run_parser.add_argument("--machine", action="store_true")
    run_parser.add_argument("--no-isolation", action="store_true")
    run_parser.add_argument("--wait-for-memory", action="store_true")
    run_parser.add_argument("--report", type=Path)
    parts_parser = sub.add_parser("parts")  # ours: what the patcher ships
    parts_parser.add_argument("--out", type=Path, required=True)
    parts_parser.add_argument("--tools", type=Path, required=True)
    parts_parser.add_argument("--depot", type=Path)
    parts_parser.add_argument("--web", dest="web", action="store_true", default=None,
                              help="make the browser parts too (default: when the WebGL parts are fetched)")
    parts_parser.add_argument("--no-web", dest="web", action="store_false")
    parts_parser.add_argument("--webgl", type=Path, help="the WebGLSupport folder to compile the browser mod against")
    package_parser = sub.add_parser("package")  # ours: the programs
    package_parser.add_argument("--out", type=Path, required=True, help="the package folder (new, or made here before)")
    package_parser.add_argument("--parts", type=Path, help="the parts (default: work/pc-patcher/parts)")
    package_parser.add_argument("--without-parts", action="store_true", help="the program alone, to test it")
    package_parser.add_argument("--patch-key", type=Path, metavar="PEM",
                                help="the public key patch bundles must be signed with (without one the patcher "
                                     "never offers a patch download)")
    args = parser.parse_args(argv)

    try:
        if args.command == "stage":
            if args.patch_code:
                return run_with_patch_code(args.patch_code, ["stage", args.id, "--config", str(args.config)]
                                           + (["--web"] if args.web else []))
            return run_stage_here(args.id, args.config, args.web)
        if args.command == "frontend":
            from . import pcengine
            return pcengine.serve(args.job)
        if args.command == "run":
            record = run_stages(args.config, Console(args.machine), not args.no_isolation, args.wait_for_memory,
                                web=args.web)
            if args.report:
                args.report.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
            return 0
        if args.command == "parts":
            print(json.dumps(make_parts(args.out, args.tools, args.depot, web=args.web, webgl=args.webgl), indent=1))
            return 0
        if args.command == "package":
            made = package(args.out, None if args.without_parts else (args.parts or default_parts()),
                           patch_key=args.patch_key)
            print(json.dumps(made, indent=1))
            return 0
        if args.command == "source":
            if args.what == "steps":
                print(self_download_steps())
            elif args.what == "find":
                found = find_source()
                print(f"{found['depot']} (version {found['version']})" if found else
                      "No Mac copy of the game was found on this computer.\n\n" + self_download_steps())
                return 0 if found else 1
            else:
                result = check_source(args.path, load_expected(args.parts or default_parts()))
                print(result["text"])
                for name in (result.get("differ", []) + result.get("missing", []))[:20]:
                    print(f"  {name}")
                return 0 if result["state"] in ("ok", "unchecked") else 1
            return 0
        if args.command == "updates":
            from . import pcupdates
            if args.address and args.what != "url":
                raise ToolError("an address goes only with: updates url <address|none>")
            return pcupdates.command(args.what, args.address)
        if args.command == "server":
            relay, key = split_server(args.address)
            ok, text = check_server(relay, key=key) if relay else (False, "No server")
            print(text)
            return 0 if ok else 1
        if args.command == "provision":
            if not args.accept_terms:
                raise ToolError("run again with --accept-terms: the files come from Unity (https://unity.com/legal) and "
                                "from Google (https://developer.android.com/studio/terms) under their terms")
            console = Console()
            target = TARGET_ALIASES.get(args.target, args.target)
            progress = (lambda done, total, text: console.moving(
                f"downloading {text}: {done / 2**20:.0f} of {total / 2**20:.0f} MB") if total else None)
            reports = []
            if target in ("android", "both"):
                reports.append(provision(args.tools or home() / "tools", args.parts or default_parts(),
                                         tuple(args.abi or ("arm64-v8a",)), console.line, progress))
            if target in ("web", "both"):
                reports.append(provision_web(args.tools or home() / "tools", args.parts or default_parts(),
                                             console.line, progress))
            console.line(f"The tools are ready: {sum(r['bytes_downloaded'] for r in reports) / 2**20:.0f} MB downloaded, "
                         f"{max(r['bytes_on_disk'] for r in reports) / 2**20:.0f} MB on disk.")
            return 0
        from . import pcupdates
        if args.command == "wizard":
            if not args.no_update_check:
                # The server of the last build, else the default. A patcher older than the release's
                # least one stops here, before any question (k2c.pcupdates.too_old). A newer patch this
                # patcher can apply is offered: downloaded only on yes.
                told = pcupdates.at_start(hint=False)
                pcupdates.refuse_if_too_old(told)
                pcupdates.offer_in_wizard(told)
            answers = wizard()
            if not answers.get("accept_terms") or not answers.get("start"):
                return 1
            pcupdates.remember_server(answers["server"])
            build(answers["target"], answers["out"], None if answers.get("steam") else answers["depot"] or args.depot,
                  args.tools, args.parts, args.work, server=answers["server"], low_memory=answers["low_memory"],
                  use_anyway=ask_on_console(), accept_terms=True, steam=bool(answers.get("steam")))
            return 0
        if not args.no_update_check:
            pcupdates.refuse_if_too_old(pcupdates.at_start(args.server))
        pcupdates.remember_server(args.server)
        build(args.target, args.out, args.depot, args.tools, args.parts, args.work, args.abi,
              None if str(args.server).lower() == "none" else args.server, args.low_memory, args.jobs, args.generics,
              args.graphics, args.use_anyway, args.accept_terms, Console(args.machine), not args.no_isolation,
              args.wait_for_memory, release_url=args.release_url, steam=args.steam, optimize=args.optimize,
              delete_old=args.delete_old_copy)
        return 0
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        return 1
    except EOFError:
        # A question got no answer because the input ended (a closed or redirected stdin).
        print("error: the input ended before a question was answered", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
