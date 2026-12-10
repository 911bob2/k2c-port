# SPDX-License-Identifier: AGPL-3.0-or-later
"""Save transfer: pack, check and unpack ``.k2csave`` archives, and move them to and from a device.

A ``.k2csave`` file is a zip archive holding the game's own save files unchanged, under
``Release/``, and a small manifest (``k2c-save.json``) with a SHA-256 per file. The port's
Android app writes and reads the same format from its "saves" screen
(``port/android-shell/java/org/k2c/port/SavesActivity.java``), so a save can travel

* phone -> file -> phone (backup, new phone),
* PC -> phone and phone -> PC: the port is compiled from the PC build's code, so the save
  files are the same format; ``pack`` wraps a PC save folder and ``unpack`` writes one.

The save files are the user's own progress. They are never written into the repository.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import sys
import time
import zipfile
import zlib
from pathlib import Path

from .androidsdk import ToolError
from .automation import GATE_PROPERTY, gate_value

FORMAT = 1
EXTENSION = ".k2csave"
MANIFEST = "k2c-save.json"
FOLDER = "Release"
#: The one file the game loads (its save data version is part of the name).
GLOBAL_NAME = "global-v35"
#: The newest save-data version this game version can load (``GlobalSaveData.currentSaveDataVersion``).
MAX_SAVE_VERSION = 16
# Bounds, the same as in the app's SaveArchive.java. An archive is a file from someone else.
MAX_FILES = 64
MAX_FILE_BYTES = 16 * 1024 * 1024           # one save file as stored
MAX_TOTAL_BYTES = 64 * 1024 * 1024          # all save files together
MAX_UNPACKED_BYTES = 128 * 1024 * 1024      # one save file's JSON
MAX_MANIFEST_BYTES = 256 * 1024
MAX_ARCHIVE_BYTES = MAX_TOTAL_BYTES + 4 * 1024 * 1024
MAX_JSON_DEPTH = 256
#: The game's save files: the global file (campaigns, challenges, preferences) and the per-island
#: files older game versions wrote, which the game migrates into the global file at boot.
SAVE_NAME = re.compile(r"(?:demo-)?global-v[0-9]{1,4}|island-v[0-9]{1,4}-(?:c[0-9]{1,4}|ch[0-9]{1,6})-l[0-9]{1,4}")
VERSION_MEMBER = "serializedSaveDataVersion"
#: The mark the port's cheat console leaves in a campaign it was used in: an entry in the campaign's
#: list of oracle hints already shown, which the game only asks for hint keys (docs/port/debug-console.md).
CHEAT_MARK = "k2c.cheated"
CHEAT_MARK_MEMBER = "shownOracleHints"

#: Where the automation-only actions of the Android saves screen read and write archives.
TRANSFER_FOLDER = "transfer"
SAVES_ACTIVITY = "org.k2c.port.SavesActivity"
ACTION_EXPORT = "org.k2c.port.saves.EXPORT"
ACTION_IMPORT = "org.k2c.port.saves.IMPORT"
LOG_TAG = "K2CSaves"


class SaveError(ToolError):
    """A save file or archive that must not be installed, with the reason."""


def is_save_name(name: str) -> bool:
    return isinstance(name, str) and SAVE_NAME.fullmatch(name) is not None


class _Object(dict):
    """A parsed JSON object that remembers whether the save-version member was given twice."""
    __slots__ = ("version_twice",)


def _pairs(pairs: list) -> _Object:
    parsed = _Object(pairs)
    parsed.version_twice = sum(1 for key, _ in pairs if key == VERSION_MEMBER) > 1
    return parsed


def _refuse_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _depth(value) -> int:
    """Nesting depth of parsed JSON, without recursion."""
    deepest, stack = 0, [(value, 1)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, dict):
            children = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        deepest = max(deepest, level)
        if deepest > MAX_JSON_DEPTH:
            return deepest
        stack.extend((child, level + 1) for child in children)
    return deepest


def parse_json(data: bytes):
    """Strict JSON (RFC 8259, UTF-8), judged the way the app's readers judge it.

    Refused: invalid UTF-8, ``NaN``/``Infinity``, nesting deeper than 256. Raises ValueError.
    """
    try:
        parsed = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_refuse_constant)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if _depth(parsed) > MAX_JSON_DEPTH:
        raise ValueError("nested too deeply")
    return parsed


def inspect_file(name: str, raw: bytes) -> dict:
    """Check one save file and describe it. Raises :class:`SaveError` when it is not loadable."""
    if not is_save_name(name):
        raise SaveError(f"'{name}' is not one of the game's save files")
    if not raw:
        raise SaveError(f"{name} is empty")
    if len(raw) > MAX_FILE_BYTES:
        raise SaveError(f"{name} is too large")
    compressed = raw[:2] == b"\x1f\x8b"
    if compressed:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                body = stream.read(MAX_UNPACKED_BYTES + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise SaveError(f"{name} is not a save file of this game ({error})") from None
        if len(body) > MAX_UNPACKED_BYTES:
            raise SaveError(f"{name} unpacks to more than {MAX_UNPACKED_BYTES // 2**20} MiB")
    else:
        body = raw
    try:
        data = parse_json(body)
    except (UnicodeDecodeError, ValueError) as error:
        raise SaveError(f"{name} is not a save file of this game ({str(error)[:80]})") from None
    if not isinstance(data, dict):
        raise SaveError(f"{name} is not a save file of this game (not an object)")
    if data.version_twice:
        raise SaveError(f"{name} is not a save file of this game (member '{VERSION_MEMBER}' appears twice)")
    described = {"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "compressed": compressed}
    if name == GLOBAL_NAME:
        version = data.get(VERSION_MEMBER, 0)
        if not isinstance(version, int) or isinstance(version, bool):
            raise SaveError(f"{name} has no usable save version")
        if version > MAX_SAVE_VERSION:
            raise SaveError(f"{name} was written by a newer game version (save version {version}, "
                            f"this game reads up to {MAX_SAVE_VERSION})")
        described["save_version"] = version
        campaigns = data.get("campaigns")
        described["campaigns"] = len(campaigns) if isinstance(campaigns, list) else 0
        described["cheated_campaigns"] = cheated_campaigns(data)
        described["cheated_challenges"] = cheated_challenges(data)
    return described


def is_cheated(campaign) -> bool:
    """Whether one campaign object of the global save carries the cheat console's mark."""
    hints = campaign.get(CHEAT_MARK_MEMBER) if isinstance(campaign, dict) else None
    return isinstance(hints, list) and CHEAT_MARK in hints


def cheated_campaigns(data) -> list[int]:
    """Slots (indexes in ``campaigns``) of the campaigns marked as cheated."""
    campaigns = data.get("campaigns") if isinstance(data, dict) else None
    return [index for index, campaign in enumerate(campaigns) if is_cheated(campaign)] if isinstance(campaigns, list) else []


def cheated_challenges(data) -> list:
    """Challenge ids of the challenge runs marked as cheated."""
    challenges = data.get("challenges") if isinstance(data, dict) else None
    if not isinstance(challenges, list):
        return []
    return [challenge.get("challengeId") for challenge in challenges if is_cheated(challenge)]


def _check_set(files: dict[str, bytes]) -> list[dict]:
    if len(files) > MAX_FILES:
        raise SaveError("too many save files")
    described = [inspect_file(name, raw) for name, raw in sorted(files.items())]
    if sum(len(raw) for raw in files.values()) > MAX_TOTAL_BYTES:
        raise SaveError("the saves are too large")
    if GLOBAL_NAME not in files:
        raise SaveError(f"there is no {GLOBAL_NAME} among the saves; it is the file the game loads")
    return described


def collect(release_dir: Path) -> dict[str, bytes]:
    """The save files in a ``Release`` folder (anything else in it, such as temp files, is left out)."""
    release_dir = Path(release_dir)
    if not release_dir.is_dir():
        raise SaveError(f"{release_dir} is not a folder")
    files, total = {}, 0
    for path in sorted(release_dir.iterdir()):
        if not path.is_file() or not is_save_name(path.name):
            continue
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
            raise SaveError(f"the saves in {release_dir} are too large to pack")
        files[path.name] = path.read_bytes()
    if not files:
        raise SaveError(f"no save files in {release_dir}")
    return files


def write_archive(files: dict[str, bytes], out: Path | io.IOBase, *, origin: str, game_version: str = "",
                  port_version: str = "", created: str | None = None) -> dict:
    """Write an archive holding ``files`` (name -> content). Returns the manifest."""
    described = _check_set(files)
    manifest = {
        "format": FORMAT, "origin": origin, "game_version": game_version, "port_version": port_version,
        "created": created or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": [{"name": item["name"], "bytes": item["bytes"], "sha256": item["sha256"]} for item in described],
    }
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST, json.dumps(manifest, indent=2) + "\n")
        for name, raw in sorted(files.items()):
            # The save files are gzip already; storing them keeps the archive trivially readable.
            archive.writestr(zipfile.ZipInfo(f"{FOLDER}/{name}", date_time=time.gmtime()[:6]), raw, zipfile.ZIP_STORED)
    return manifest


def _read_entry(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, limit: int) -> bytes:
    if entry.file_size > limit:
        raise SaveError(f"{entry.orig_filename} is too large")
    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or entry.flag_bits & 0x1:
        raise SaveError("not a save archive (an entry is packed in a way this format does not use)")
    try:
        with archive.open(entry) as stream:
            data = stream.read(limit + 1)
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, NotImplementedError, EOFError) as error:
        raise SaveError(f"not a save archive ({error})") from None
    if len(data) > limit:
        raise SaveError(f"{entry.orig_filename} is too large")
    return data


def read_archive(source: Path | io.IOBase) -> tuple[dict, dict[str, bytes]]:
    """Read and check an archive. Returns the manifest and the save files (name -> content).

    Nothing is trusted: sizes are bounded before anything is read, the entries must be exactly
    the manifest's, every file is checked. The app's reader applies the same rules.
    """
    if isinstance(source, (str, os.PathLike)):
        if Path(source).stat().st_size > MAX_ARCHIVE_BYTES:
            raise SaveError("the file is too large to be a save archive")
    else:
        end = source.seek(0, io.SEEK_END)
        source.seek(0)
        if end > MAX_ARCHIVE_BYTES:
            raise SaveError("the file is too large to be a save archive")
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as error:
        raise SaveError(f"not a save archive ({error})") from None
    with archive:
        listed = archive.infolist()
        if len(listed) > MAX_FILES + 1:
            raise SaveError("the archive holds too many files")
        # The names as the archive stores them: zipfile itself cuts names at a NUL and turns
        # backslashes into slashes on Windows, which the app's reader does not.
        entries = {}
        for entry in listed:
            if entry.orig_filename in entries:
                raise SaveError("the archive lists a file twice")
            entries[entry.orig_filename] = entry
        manifest_entry = entries.pop(MANIFEST, None)
        if manifest_entry is None:
            raise SaveError(f"the archive has no {MANIFEST}; it was not written by this port")
        try:
            manifest = parse_json(_read_entry(archive, manifest_entry, MAX_MANIFEST_BYTES))
        except (UnicodeDecodeError, ValueError):
            raise SaveError(f"{MANIFEST} is not readable") from None
        if not isinstance(manifest, dict):
            raise SaveError(f"{MANIFEST} is not readable")
        if type(manifest.get("format")) is not int or manifest["format"] != FORMAT:
            raise SaveError(f"unsupported archive format {manifest.get('format')!r} (this tool reads format {FORMAT})")
        files_listed = manifest.get("files")
        if not isinstance(files_listed, list) or not files_listed:
            raise SaveError(f"{MANIFEST} lists no files")
        if len(files_listed) > MAX_FILES:
            raise SaveError("the archive holds too many files")
        expected = {}
        for item in files_listed:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) \
                    or not isinstance(item.get("sha256"), str):
                raise SaveError(f"{MANIFEST} has a malformed file entry")
            if not is_save_name(item["name"]):
                raise SaveError(f"'{item['name']}' is not one of the game's save files")
            if item["name"] in expected:
                raise SaveError(f"{MANIFEST} lists a file twice")
            expected[item["name"]] = item["sha256"].lower()
        if set(entries) != {f"{FOLDER}/{name}" for name in expected}:
            raise SaveError("the archive's contents do not match its manifest")
        if sum(entry.file_size for entry in entries.values()) > MAX_TOTAL_BYTES:
            raise SaveError("the saves in the archive are too large")
        files = {}
        for name, digest in sorted(expected.items()):
            raw = _read_entry(archive, entries[f"{FOLDER}/{name}"], MAX_FILE_BYTES)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise SaveError(f"{name} does not match its checksum; the archive is damaged")
            files[name] = raw
    _check_set(files)
    return manifest, files


def _save_files(folder: Path) -> list[Path]:
    return [path for path in sorted(folder.iterdir()) if path.is_file() and is_save_name(path.name)] \
        if folder.is_dir() else []


def _clear(folder: Path) -> None:
    """Remove a folder this module owns (staging, backup): its plain files, then the folder."""
    if folder.is_dir():
        for path in folder.iterdir():
            if path.is_file():
                path.unlink()
        try:
            folder.rmdir()
        except OSError:
            pass


def install(files: dict[str, bytes], release_dir: Path) -> Path | None:
    """Replace the save files in ``release_dir`` with ``files``.

    The new files are first written completely to a staging folder. Only then are the files that
    were there moved to a sibling ``Release.backup`` folder and the new ones moved in; if moving
    in fails, the old files are put back. The backup is replaced only by saves that include the
    file the game loads, so a second import after a bad one cannot replace a good backup with
    nothing. Returns the folder the previous saves were kept in, or None when there were none.
    """
    _check_set(files)
    release_dir = Path(release_dir)
    staging = release_dir.with_name(release_dir.name + ".incoming")
    backup = release_dir.with_name(release_dir.name + ".backup")
    _clear(staging)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        for name, raw in files.items():
            with open(staging / name, "wb") as out:
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
        release_dir.mkdir(parents=True, exist_ok=True)
        existing = _save_files(release_dir)
        kept_in = None
        if existing:
            # Saves the game could not load never push a loadable backup out.
            loadable_now, loadable_backup = (release_dir / GLOBAL_NAME).is_file(), (backup / GLOBAL_NAME).is_file()
            kept_in = backup if loadable_now or not loadable_backup else release_dir.with_name(release_dir.name + ".backup-2")
            _clear(kept_in)
            kept_in.mkdir(parents=True, exist_ok=True)
            for path in existing:
                path.replace(kept_in / path.name)
        placed = []
        try:
            for name in files:
                (staging / name).replace(release_dir / name)
                placed.append(name)
        except OSError as error:
            for name in placed:
                (release_dir / name).unlink(missing_ok=True)
            if kept_in is not None:
                for path in _save_files(kept_in):
                    path.replace(release_dir / path.name)
            raise SaveError(f"could not write the new saves ({error}); the saves that were there have been put back") \
                from None
        return kept_in
    finally:
        _clear(staging)


def pack(release_dir: Path, out: Path, *, origin: str = "pc", game_version: str = "", port_version: str = "") -> dict:
    files = collect(release_dir)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    return write_archive(files, out, origin=origin, game_version=game_version, port_version=port_version)


def unpack(archive: Path, release_dir: Path) -> dict:
    manifest, files = read_archive(Path(archive))
    backup = install(files, release_dir)
    return {"manifest": manifest, "installed": sorted(files), "backup": str(backup) if backup else None}


def pc_release_dir(company: str = "noio", product: str = "KingdomTwoCrowns") -> Path:
    """Where the PC game keeps its saves on this machine (Unity's persistent data path + ``Release``)."""
    if os.name == "nt":
        base = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData" / "LocalLow"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "unity3d"
    return base / company / product / FOLDER


# -- device --------------------------------------------------------------------------------------

def _device_transfer_dir(package: str) -> str:
    return f"/sdcard/Android/data/{package}/files/{TRANSFER_FOLDER}"


@contextlib.contextmanager
def _test_actions_enabled(device):
    """Switch the saves screen's test actions on for one call and yield the token it wants.

    The app honours them only for a caller that presents the token whose SHA-256 the system
    property holds. A fresh token is used each time and the property gets its previous value
    back afterwards (a running game read it at its start and is not affected). Port 0: the game
    opens no automation channel for this value.
    """
    previous = device.prop(GATE_PROPERTY)
    token = secrets.token_hex(16)
    device.shell(f"setprop {GATE_PROPERTY} {gate_value(0, token)}")
    try:
        yield token
    finally:
        restored = previous if re.fullmatch(r"[0-9A-Za-z:=]{1,91}", previous) else ""
        device.shell(f"setprop {GATE_PROPERTY} '{restored}'")


def _run_saves_action(device, package: str, action: str, file_name: str, timeout: float = 60.0) -> dict:
    """Start the saves screen with an automation action and wait for the result it logs."""
    marker = f"k2c-{int(time.time() * 1000)}"
    device.adb("logcat", "-c", check=False)
    with _test_actions_enabled(device) as token:
        device.shell(f"am start -W -n {package}/{SAVES_ACTIVITY} -a {action} --es file {file_name} "
                     f"--es marker {marker} --es token {token}")
        return _saves_action_result(device, marker, timeout)


def _saves_action_result(device, marker: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        log = device.adb("logcat", "-d", "-s", f"{LOG_TAG}:I", check=False)
        for line in log.splitlines():
            start = line.find("{")
            if start < 0 or marker not in line:
                continue
            try:
                result = json.loads(line[start:])
            except ValueError:
                continue
            if result.get("marker") == marker:
                if not result.get("ok"):
                    raise SaveError(f"the device refused the {result.get('action', 'save')} request: "
                                    f"{result.get('error', 'no reason given')}")
                return result
        time.sleep(0.5)
    raise SaveError("the device's saves screen did not answer (is this APK older than the tools? "
                    "rebuild and install it, then try again)")


def export_from_device(device, out: Path, package: str) -> dict:
    """Ask the app for an archive of its saves and pull it to ``out``."""
    name = f"export-{int(time.time())}{EXTENSION}"
    result = _run_saves_action(device, package, ACTION_EXPORT, name)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    remote = f"{_device_transfer_dir(package)}/{name}"
    device.adb("pull", remote, str(out))
    device.shell(f"rm -f {remote}")
    manifest, files = read_archive(out)
    return {"archive": str(out), "manifest": manifest, "files": sorted(files), "device": result}


def import_to_device(device, archive: Path, package: str) -> dict:
    """Push an archive and have the app install it (the app stops the running game first)."""
    read_archive(Path(archive))  # refuse a bad archive before it travels
    name = f"import-{int(time.time())}{EXTENSION}"
    folder = _device_transfer_dir(package)
    device.shell(f"mkdir -p {folder}")
    remote = f"{folder}/{name}"
    device.adb("push", str(archive), remote)
    try:
        return _run_saves_action(device, package, ACTION_IMPORT, name)
    finally:
        device.shell(f"rm -f {remote}")


# -- command line --------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c saves", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    info = sub.add_parser("info", help="check an archive and list what is in it")
    info.add_argument("archive", type=Path)
    packer = sub.add_parser("pack", help="wrap a save folder (default: this PC's own) into an archive")
    packer.add_argument("out", type=Path)
    packer.add_argument("--from", dest="source", type=Path, help="the game's Release folder (default: the PC game's)")
    unpacker = sub.add_parser("unpack", help="write an archive's saves into a save folder (default: this PC's own)")
    unpacker.add_argument("archive", type=Path)
    unpacker.add_argument("--to", dest="target", type=Path, help="the game's Release folder (default: the PC game's)")
    exporter = sub.add_parser("export", help="fetch the saves of the port on a connected device")
    exporter.add_argument("out", type=Path)
    importer = sub.add_parser("import", help="install an archive into the port on a connected device")
    importer.add_argument("archive", type=Path)
    for device_command in (exporter, importer):
        device_command.add_argument("--package", default=None, help="application id (default: org.k2c.port)")
    args = parser.parse_args(argv)
    try:
        if args.action == "info":
            manifest, files = read_archive(args.archive)
            described = [inspect_file(name, raw) for name, raw in sorted(files.items())]
            marks = [f"{item['name']}: campaign slot {slot}" for item in described for slot in item.get("cheated_campaigns", [])]
            marks += [f"{item['name']}: challenge {cid}" for item in described for cid in item.get("cheated_challenges", [])]
            print(json.dumps({"manifest": manifest, "files": described, "cheated": marks}, indent=2))
            if marks:
                print(f"saves: marked as cheated: {'; '.join(marks)}", file=sys.stderr)
        elif args.action == "pack":
            manifest = pack(args.source or pc_release_dir(), args.out)
            print(f"saves: {args.out} holds {', '.join(item['name'] for item in manifest['files'])}")
        elif args.action == "unpack":
            result = unpack(args.archive, args.target or pc_release_dir())
            print(f"saves: installed {', '.join(result['installed'])} into {args.target or pc_release_dir()}"
                  + (f" (previous saves kept in {result['backup']})" if result["backup"] else ""))
        else:
            from . import devicelock
            from .device import PORT_PACKAGE, Device
            device = Device.pick()
            package = args.package or PORT_PACKAGE
            # Not while a test run has the device: it stops the port and swaps its saves.
            with devicelock.one_run_at_a_time(device.serial, f"saves {args.action}", wait_seconds=600):
                if args.action == "export":
                    result = export_from_device(device, args.out, package)
                    print(f"saves: {args.out} holds {', '.join(result['files'])}")
                else:
                    result = import_to_device(device, args.archive, package)
                    print(f"saves: the device installed {', '.join(result.get('installed', []))}")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
