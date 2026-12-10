# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audio for the browser build: one file per clip, and clips that point at markers.

The desktop data holds 1.4 GiB of audio: every AudioClip's bytes are an FMOD container with a
Vorbis stream, in the ``.resource`` files beside the data. A browser cannot play that container,
and Unity's web player does not try: it hands a clip's bytes to JavaScript, which decodes or
plays them. That hand-over is where this build steps in.

* Every clip is written as a file of its own, Ogg Vorbis, named by the hash of its content.
  The stream is rebuilt from the container without re-encoding (:mod:`k2c.fsbvorbis`): the
  codec's setup header each clip names is read from the FMOD inside a Unity player library (the
  game copy's own player, :func:`player_library`, or the Android player's ``libunity.so`` the
  phone patcher fetches), else asked from an encoder. Nothing is decoded or encoded again: a
  clip whose header neither has is an error, not a re-encode (it does not happen with the game
  version the patch is made for: every one of its 3,652 clips is rebuilt).
* Every AudioClip object is changed to read 16 bytes from a small new resource file instead of
  its real data: a marker with the clip's index. The page's replacement for Unity's sound
  loader recognises the marker and fetches the clip's file by URL (``port/web-shell/lib/k2c_audio.jslib``).
  Clips marked for streaming become "compressed in memory", the nearest thing the web player
  has; how a clip is actually played is decided by the page from its length.

So the audio never enters the data pack or the WebAssembly memory, and a session downloads only
the clips the game loads.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import fsbvorbis, unitytypes
from .androidsdk import ToolError
from .sfile import SerializedFile, is_serialized_file

FORMAT = 1
VERSION = 2                              # of the conversion; part of the cache key (2: nothing re-encoded)
CLASS_AUDIO_CLIP = 83
MARKER = b"K2CAUDIO"
MARKER_SIZE = 16
MARKER_FILE = "k2c-audio.resource"
COMPRESSION_AAC = 7                      # what a web build's clips say; the bytes are never read as AAC
LOAD_COMPRESSED_IN_MEMORY, LOAD_STREAMING = 1, 2
HASH_LENGTH = 16
#: The game copy's own Unity player, which carries FMOD and with it the setup headers, by where it
#: is from the data folder: a macOS app (``<app>/Contents/Resources/Data``), Windows, Linux.
PLAYER_LIBRARIES = (("..", "..", "Frameworks", "UnityPlayer.dylib"), ("..", "UnityPlayer.dll"),
                    ("..", "UnityPlayer.so"))


def marker(index: int) -> bytes:
    """The 16 bytes a clip's data is replaced with: the tag, the index, the index's complement."""
    return MARKER + struct.pack("<II", index, index ^ 0xFFFFFFFF)


@dataclass
class Clip:
    file: str                            # the serialized file that holds the AudioClip object
    path_id: int
    source: str                          # the resource file with its bytes
    offset: int
    size: int
    channels: int
    frequency: int
    seconds: float
    load: int


@dataclass
class Exported:
    manifest: Path                       # audio.<hash>.json in the output folder
    marker_file: Path                    # the new resource file, to be shipped with the data
    replacements: dict[str, dict[int, bytes]] = field(default_factory=dict)   # file -> path id -> object bytes
    replaced_sources: set[str] = field(default_factory=set)                   # resource files no longer needed
    clips: int = 0
    rebuilt: int = 0
    reused: int = 0
    bytes: int = 0
    notes: list[str] = field(default_factory=list)


def scan(data_dir: Path) -> tuple[list[Clip], dict[tuple[str, int], tuple[SerializedFile, bytes]]]:
    """Every AudioClip of the data, in a fixed order, and the object bytes they came from."""
    clips, objects = [], {}
    for path in sorted(p for p in Path(data_dir).iterdir() if p.is_file() and is_serialized_file(p)):
        file = SerializedFile.load(path)
        for entry in sorted(file.by_class(CLASS_AUDIO_CLIP), key=lambda e: e.path_id):
            raw = file.object_bytes(entry)
            value = unitytypes.decode(CLASS_AUDIO_CLIP, file.unity_version, raw, file.little_endian)
            resource = value["m_Resource"]
            if not resource["m_Size"]:
                continue                                    # a clip without data has nothing to export
            clips.append(Clip(path.name, entry.path_id, Path(resource["m_Source"]).name, resource["m_Offset"],
                              resource["m_Size"], value["m_Channels"], value["m_Frequency"], value["m_Length"],
                              value["m_LoadType"]))
            objects[(path.name, entry.path_id)] = (file, raw)
    return clips, objects


def _store(ogg: bytes, out_dir: Path) -> str:
    name = hashlib.sha256(ogg).hexdigest()[:HASH_LENGTH]
    relative = f"{name[:2]}/{name}.ogg"
    target = out_dir / relative
    if not target.is_file() or target.stat().st_size != len(ogg):
        target.parent.mkdir(parents=True, exist_ok=True)
        # Per process and thread: two workers (processes, or threads on a phone) can store the same content.
        temporary = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        temporary.write_bytes(ogg)
        for attempt in range(20):
            try:
                os.replace(temporary, target)
                break
            except PermissionError:              # Windows: another worker is putting the same file there
                if target.is_file() and target.stat().st_size == len(ogg):
                    temporary.unlink(missing_ok=True)
                    break
                if attempt == 19:
                    raise
                time.sleep(0.05)
    return relative


def _rebuild_batch(job: tuple) -> list[tuple[int, str | None, int]]:
    """Worker: rebuild a batch of clips; (index, stored file or None when it cannot be rebuilt, bytes)."""
    data_dir, out_dir, cache_dir, items, library, ffmpeg = job
    headers = fsbvorbis.SetupHeaders(cache=Path(cache_dir), ffmpeg=ffmpeg, library=Path(library) if library else None)
    handles: dict[str, object] = {}
    results = []
    try:
        for index, source, offset, size in items:
            handle = handles.get(source)
            if handle is None:
                handle = handles[source] = open(Path(data_dir) / source, "rb")
            handle.seek(offset)
            ogg = fsbvorbis.to_ogg(handle.read(size), headers)
            if ogg is None:
                results.append((index, None, 0))
            else:
                results.append((index, _store(ogg, Path(out_dir)), len(ogg)))
    finally:
        for handle in handles.values():
            handle.close()
    return results


def player_library(data_dir: Path) -> Path | None:
    """The Unity player library of the game copy whose data is ``data_dir`` (on macOS
    ``<app>/Contents/Frameworks/UnityPlayer.dylib``), or None when the copy has none. Its FMOD
    holds the setup headers of the game's audio (:func:`k2c.fsbvorbis.library_headers`)."""
    for parts in PLAYER_LIBRARIES:
        path = Path(data_dir).joinpath(*parts).resolve()
        if path.is_file():
            return path
    return None


def _cache_key(clip: Clip, stat: os.stat_result) -> str:
    return f"{VERSION}:{clip.source}:{stat.st_size}:{stat.st_mtime_ns}:{clip.offset}:{clip.size}"


def _pool(workers: int):
    """Processes where the platform has them; threads where it has none (Android's Python has no
    semaphores for process pools). The rebuild is Python, so threads share one core."""
    try:
        return ProcessPoolExecutor(max_workers=workers)
    except (ImportError, NotImplementedError, OSError):
        return ThreadPoolExecutor(max_workers=workers)


def _wanted_headers(data_dir: Path, clips: list[Clip], indices: list[int]) -> dict[int, int]:
    """The setup headers the clips name (CRC-32 -> channel count), read from their containers' heads."""
    wanted: dict[int, int] = {}
    handles: dict[str, object] = {}
    try:
        for index in indices:
            clip = clips[index]
            handle = handles.get(clip.source) or handles.setdefault(clip.source, open(data_dir / clip.source, "rb"))
            handle.seek(clip.offset)
            sample = fsbvorbis.parse(handle.read(min(clip.size, 8192)))
            wanted[sample.setup_crc] = sample.channels
    finally:
        for handle in handles.values():
            handle.close()
    return wanted


def export(data_dir: Path, out_dir: Path, cache_dir: Path, jobs: int | None = None, say=print,
           ffmpeg: str | None = None, library: Path | None = None) -> Exported:
    """Write the clips of ``data_dir`` into ``out_dir`` and return the changes for the data files.

    ``cache_dir`` keeps the setup headers found and a record of what each clip became, so a second
    run only checks that the files are still there. ``library``: a library that carries FMOD (the
    Android player's ``libunity.so``); default: the game copy's own player (:func:`player_library`).
    The setup headers are read from it (:mod:`k2c.fsbvorbis`). ``ffmpeg``: an encoder asked for a
    header the library does not have (never needed with the game version the patch is made for);
    without a library, the one on the PATH. A clip whose header neither has stops the export.
    """
    data_dir, out_dir, cache_dir = Path(data_dir), Path(out_dir), Path(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    library = Path(library) if library else player_library(data_dir)
    headers = fsbvorbis.SetupHeaders(cache=cache_dir, ffmpeg=ffmpeg, library=library)
    if not headers.available():
        if library:
            raise ToolError(f"{library} is missing: the game's audio cannot be prepared for the browser")
        raise ToolError("the game copy has no Unity player library (on the Mac version "
                        "KingdomTwoCrowns.app/Contents/Frameworks/UnityPlayer.dylib), whose FMOD holds the setup "
                        "headers of the game's audio: use a complete copy of the game")
    clips, objects = scan(data_dir)
    stats = {source: (data_dir / source).stat() for source in {clip.source for clip in clips}}
    record_file = cache_dir / "audio-clips.json"
    record: dict[str, list] = {}
    if record_file.is_file():
        try:
            record = json.loads(record_file.read_text(encoding="utf-8"))
        except ValueError:
            record = {}
    stored: dict[int, tuple[str, int]] = {}
    result = Exported(out_dir / "audio.json", out_dir / MARKER_FILE, clips=len(clips))
    todo = []
    for index, clip in enumerate(clips):
        known = record.get(_cache_key(clip, stats[clip.source]))
        if known and (out_dir / known[0]).is_file() and (out_dir / known[0]).stat().st_size == known[1]:
            stored[index] = (known[0], known[1])
            result.reused += 1
        else:
            todo.append(index)
    if todo:
        say(f"k2c: audio: {len(todo)} of {len(clips)} clips to export")
        missing = None
        if library:
            missing = headers.from_library(_wanted_headers(data_dir, clips, todo), say)   # the workers read the cache
            if missing:
                say(f"k2c: audio: {len(missing)} setup headers are not in {Path(library).name}"
                    + (": asking the encoder for them" if headers.ffmpeg else ""))
        if headers.ffmpeg and (missing is None or missing):
            for channels, frequency in sorted({(clips[i].channels, clips[i].frequency) for i in todo}):
                headers.candidates(channels, frequency)         # once, here; the workers read the cache
        workers = jobs or min(16, os.cpu_count() or 4)
        batches = [[(i, clips[i].source, clips[i].offset, clips[i].size) for i in todo[start::workers * 4]]
                   for start in range(workers * 4)]
        failed = []
        with _pool(workers) as pool:
            for batch in pool.map(_rebuild_batch, [(str(data_dir), str(out_dir), str(cache_dir), items,
                                                    str(library) if library else None, headers.ffmpeg)
                                                   for items in batches if items]):
                for index, relative, size in batch:
                    if relative is None:
                        failed.append(index)
                    else:
                        stored[index] = (relative, size)
                        result.rebuilt += 1
        if failed:
            crcs = sorted(_wanted_headers(data_dir, clips, sorted(failed)))
            places = [place for place in (f"in {Path(library).name}" if library else None,
                                          "by the encoder" if headers.ffmpeg else None) if place]
            looked = f"neither {' nor '.join(places)}" if len(places) > 1 else f"not {places[0]}"
            raise ToolError(f"{len(failed)} of the game's {len(clips)} audio clips name a Vorbis setup header that "
                            f"was found {looked} (CRC-32 {', '.join(f'{crc:08x}' for crc in crcs)}), "
                            "so they cannot be rebuilt. Every clip of the game version the patch is made for is "
                            "rebuilt: is this another version of the game?")
        for index in todo:
            record[_cache_key(clips[index], stats[clips[index].source])] = list(stored[index])
        record_file.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")

    listing = [{"file": stored[i][0], "bytes": stored[i][1], "seconds": round(clip.seconds, 3),
                "channels": clip.channels, "rate": clip.frequency, "load": clip.load}
               for i, clip in enumerate(clips)]
    text = json.dumps({"format": FORMAT, "clips": listing}, separators=(",", ":"))
    result.manifest = out_dir / f"audio.{hashlib.sha256(text.encode()).hexdigest()[:HASH_LENGTH]}.json"
    result.manifest.write_text(text, encoding="utf-8")
    result.marker_file.write_bytes(b"".join(marker(index) for index in range(len(clips))))
    result.bytes = sum(size for _, size in set(stored.values()))

    for index, clip in enumerate(clips):
        file, raw = objects[(clip.file, clip.path_id)]

        def change(value: dict, index=index) -> None:
            value["m_Resource"] = {"m_Source": MARKER_FILE, "m_Offset": index * MARKER_SIZE, "m_Size": MARKER_SIZE}
            value["m_CompressionFormat"] = COMPRESSION_AAC
            if value["m_LoadType"] == LOAD_STREAMING:
                value["m_LoadType"] = LOAD_COMPRESSED_IN_MEMORY

        result.replacements.setdefault(clip.file, {})[clip.path_id] = unitytypes.edit(
            CLASS_AUDIO_CLIP, file.unity_version, raw, change, file.little_endian)
        result.replaced_sources.add(clip.source)
    return result


def prune(out_dir: Path, manifest: Path) -> int:
    """Delete clip files in ``out_dir`` that ``manifest`` does not list; returns how many."""
    wanted = {clip["file"] for clip in json.loads(Path(manifest).read_text(encoding="utf-8"))["clips"]}
    removed = 0
    for path in Path(out_dir).glob("??/*.ogg"):
        if path.relative_to(out_dir).as_posix() not in wanted:
            path.unlink()
            removed += 1
    for path in Path(out_dir).glob("audio.*.json"):
        if path != Path(manifest):
            path.unlink()
    return removed


def available(data_dir: Path | None = None) -> bool:
    """Whether the audio can be exported: the game copy has its player library, or there is an encoder."""
    return bool(data_dir and player_library(data_dir)) or (bool(shutil.which("ffmpeg"))
                                                            and fsbvorbis.SetupHeaders().available())
