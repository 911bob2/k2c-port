# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the browser build from the user's own copy of the game: ``python -m k2c build --target web``.

Steps, each skipped when its inputs have not changed since the last run:

1. find the game copy (Steam library), the matching Unity editor and its WebGL Build Support;
2. patch the game's bytecode and compile the mod for the browser, compile both to WebAssembly
   with Unity's IL2CPP and Emscripten, and link them with Unity's WebGL player libraries and
   the port's own JavaScript libraries (:mod:`k2c.webbuild`, ``port/web-shell/lib``);
3. write every audio clip as a file of its own (:mod:`k2c.webaudio`), translate the shader
   programs, convert the game data for the WebGL player (:mod:`k2c.webdata`) and cut it into
   the data pack (:mod:`k2c.webpack`);
4. put the page (``port/web-shell/page``), the code and the data together with ``k2c-build.json``.

The result is a folder (default ``dist/web``) that ``python -m k2c web serve`` serves on this
computer. Nothing from the game ends up in the repository: inputs are read from the user's Steam
library, intermediate files go to ``work/web`` and the build to ``dist/`` (both git-ignored).
The build is for the owner of the game copy; it must not be published or hosted for others.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib
import json
import os
import shutil
import sys
from pathlib import Path

from . import layout
from .androidsdk import ToolError
from .build import PORT_VERSION, REPO_ROOT, Steps
from .env import ensure_python_packages

FORMAT = 1
PAGE = layout.WEB_SHELL / "page"
PAGE_FILES = ("index.html", "k2c-page.css", "k2c-host.js", "k2c-loader.js", "k2c-archive.js", "k2c-saves.js", "k2c-cloud.js",
              "k2c-icon.svg")
COMPANY, PRODUCT = "k2c", "K2C Port"
CODE_NAME = "k2c"
HASH_LENGTH = 16
BROTLI_QUALITY = 11
#: Modules whose code decides what the converted data looks like; part of the data step's key.
DATA_SOURCES = ("webgame.py", "webdata.py", "androiddata.py", "textures.py", "sfile.py", "unitytypes.py",
                "webaudio.py", "fsbvorbis.py", "webpack.py", "webtextures.py")
#: The second data pack, for browsers whose WebGL samples ASTC (k2c.webtextures): its pack name and
#: its key in ``k2c-build.json``'s ``packs``.
ASTC_PACK = "pack-astc"


# -- small helpers ------------------------------------------------------------------------------
def file_hash(*paths: Path, length: int = HASH_LENGTH) -> str:
    digest = hashlib.sha256()
    for path in paths:
        with open(path, "rb") as handle:
            while True:
                block = handle.read(1 << 20)
                if not block:
                    break
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()[:length]


def sources_digest(package: Path | None = None) -> str:
    """Hash of the conversion code, so a change to it converts the data again."""
    package = package or Path(__file__).resolve().parent
    digest = hashlib.sha256()
    files = [package / name for name in DATA_SOURCES] + sorted((package / "shaders").rglob("*.py"))
    for path in files:
        if path.is_file():
            digest.update(path.relative_to(package).as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def data_key(data: Path, metadata: Path, extra: str = "") -> str:
    """What the data step's output depends on: the game's data files (name, size, time), the
    IL2CPP metadata, the conversion code and ``extra`` (options)."""
    digest = hashlib.sha256((extra + "|" + sources_digest()).encode())
    for path in sorted(p for p in Path(data).rglob("*") if p.is_file()):
        relative = path.relative_to(data).as_posix()
        if relative.split("/", 1)[0] == "Managed":
            continue
        stat = path.stat()
        digest.update(f"{relative}|{stat.st_size}|{stat.st_mtime_ns}\n".encode())
    digest.update(hashlib.sha256(Path(metadata).read_bytes()).digest())
    return digest.hexdigest()


def merge_replacements(*maps: dict[str, dict[int, bytes]] | None) -> dict[str, dict[int, bytes]]:
    """Object replacements from several sources (shaders, audio) in one map; an object may be
    replaced by one source only."""
    merged: dict[str, dict[int, bytes]] = {}
    for current in maps:
        for name, objects in (current or {}).items():
            target = merged.setdefault(name, {})
            clash = sorted(set(target) & set(objects))
            if clash:
                raise ToolError(f"{name}: object {clash[0]} is replaced twice")
            target.update(objects)
    return merged


def compress(path: Path, quality: int = BROTLI_QUALITY, brotli: bool = True) -> dict[str, int]:
    """Write ``<path>.gz`` and, when the brotli package is there, ``<path>.br`` (the server picks
    by ``Accept-Encoding``); files that exist and are not older than ``path`` are kept. Returns
    the sizes by encoding (``raw``, ``gzip``, ``br``). ``brotli`` False: gzip only (the browser
    file stores no brotli copies)."""
    path = Path(path)
    sizes = {"raw": path.stat().st_size}
    data = None
    targets = [("gzip", path.with_name(path.name + ".gz"))]
    try:
        if not brotli:
            raise ImportError("not wanted")
        brotli = importlib.import_module("brotli")
        targets.append(("br", path.with_name(path.name + ".br")))
    except ImportError:
        brotli = None
    for encoding, target in targets:
        if not target.is_file() or target.stat().st_mtime < path.stat().st_mtime:
            if data is None:
                data = path.read_bytes()
            packed = gzip.compress(data, 9, mtime=0) if encoding == "gzip" \
                else brotli.compress(data, quality=quality, lgwin=24)
            temporary = target.with_name(target.name + ".writing")
            temporary.write_bytes(packed)
            os.replace(temporary, target)
        sizes[encoding] = target.stat().st_size
    return sizes


def _remove_others(folder: Path, keep: set[str]) -> int:
    removed = 0
    for path in Path(folder).iterdir():
        if path.is_file() and path.name not in keep:
            path.unlink()
            removed += 1
    return removed


# -- output folder ------------------------------------------------------------------------------
def write_code(out: Path, framework: Path, wasm: Path, quality: int = BROTLI_QUALITY, brotli: bool = True) -> dict:
    """Copy the linked code into ``out/code`` under names that carry its hash, compressed for
    the server; older builds' files are removed. Returns the entries for ``k2c-build.json``."""
    code = Path(out) / "code"
    code.mkdir(parents=True, exist_ok=True)
    tag = file_hash(framework, wasm)
    names = {"framework": f"{CODE_NAME}.{tag}.framework.js", "wasm": f"{CODE_NAME}.{tag}.wasm"}
    sizes = {}
    for kind, source in (("framework", framework), ("wasm", wasm)):
        target = code / names[kind]
        if not target.is_file() or target.stat().st_size != Path(source).stat().st_size:
            shutil.copyfile(source, target)
        sizes[kind] = compress(target, quality, brotli)
    keep = {name + suffix for name in names.values() for suffix in ("", ".gz", ".br")}
    _remove_others(code, keep)
    return {"framework": f"code/{names['framework']}", "wasm": f"code/{names['wasm']}",
            "wasm_bytes": sizes["wasm"]["raw"], "sizes": sizes}


def write_page(out: Path, page: Path = PAGE, brotli: bool = True) -> dict[str, dict[str, int]]:
    """Copy the page's own files into ``out`` (with ``.gz``/``.br`` beside each)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    sizes = {}
    for name in PAGE_FILES:
        source, target = page / name, out / name
        if not source.is_file():
            raise ToolError(f"{source} is missing")
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            shutil.copyfile(source, target)
        sizes[name] = compress(target, brotli=brotli)
    return sizes


def write_description(out: Path, description: dict) -> Path:
    """``k2c-build.json``, the file the page's loader reads first (docs/port/web-port.md, Formats)."""
    for field in ("framework", "wasm", "wasm_bytes", "pack"):
        if not description.get(field):
            raise ToolError(f"the build description lacks {field!r}")
    target = Path(out) / "k2c-build.json"
    target.write_text(json.dumps({"format": FORMAT, **description}, indent=2) + "\n", encoding="utf-8")
    for stale in (target.with_name(target.name + ".gz"), target.with_name(target.name + ".br")):
        stale.unlink(missing_ok=True)          # it is read fresh on every load; never served from an old copy
    return target


def first_load_bytes(out: Path, description: dict, encoding: str = "gzip", pack: str | None = None) -> dict[str, int]:
    """Bytes a first visit downloads before Play, by kind, as sent with ``encoding`` (``gzip``,
    ``br`` or ``raw``); a file without that encoding counts with the best one it has. ``pack``:
    one of the build's ``packs`` (e.g. ``astc``) instead of the plain pack."""
    if pack is not None:
        description = {**description, "pack": description["packs"][pack]}
    out = Path(out)
    suffix = {"gzip": ".gz", "br": ".br", "raw": ""}[encoding]

    def sent(relative: str) -> int:
        plain = out / relative
        for candidate in (plain.with_name(plain.name + suffix), plain.with_name(plain.name + ".gz"), plain):
            if candidate.is_file():
                return candidate.stat().st_size
        raise ToolError(f"{plain} is missing from the build")

    pack_index = json.loads((out / description["pack"]).read_text(encoding="utf-8"))
    pack_dir = Path(description["pack"]).parent.as_posix()
    result = {
        "page": sum(sent(name) for name in PAGE_FILES) + (out / "k2c-build.json").stat().st_size,
        "code": sent(description["framework"]) + sent(description["wasm"]),
        "pack": sent(description["pack"]) + sum(sent(f"{pack_dir}/{part['name']}") for part in pack_index["parts"]),
        "audio_list": sent(description["audio"]) if description.get("audio") else 0,
    }
    result["total"] = sum(result.values())
    return result


# -- the data step ------------------------------------------------------------------------------
CLASS_VIDEO_CLIP = 329


def other_readers(data: Path, sources: set[str]) -> dict | None:
    """Video clips whose bytes live in one of ``sources`` (resource files the audio export makes
    unnecessary and the build therefore leaves out): how many, how large, in which files."""
    from . import unitytypes
    from .sfile import SerializedFile, is_serialized_file
    clips, size, used = 0, 0, set()
    for path in sorted(p for p in Path(data).iterdir() if p.is_file() and is_serialized_file(p)):
        file = SerializedFile.load(path)
        for entry in file.by_class(CLASS_VIDEO_CLIP):
            value = unitytypes.decode(CLASS_VIDEO_CLIP, file.unity_version, file.object_bytes(entry), file.little_endian)
            resource = value.get("m_ExternalResources") or {}
            name = Path(resource.get("m_Source") or "").name
            if name in sources and resource.get("m_Size"):
                clips, size = clips + 1, size + resource["m_Size"]
                used.add(name)
    return {"clips": clips, "bytes": size, "sources": sorted(used)} if clips else None


def write_astc_pack(tree: Path, files: list[tuple[str, Path]], data_out: Path, work: Path,
                    jobs: int | None = None, keep_tree: bool = False, steps: Steps | None = None, say=print) -> dict:
    """The second pack (:data:`ASTC_PACK`): ``files`` (the plain pack's) with the textures that
    :mod:`k2c.webtextures` accepts stored as ASTC 4x4. Encoded textures are kept in
    ``work/astc-cache`` (keyed by their pixels and the settings), so an unchanged texture is
    not encoded again; the conversion's report goes to ``work/astc.json``. Returns the stamp's
    entry for the pack."""
    from . import webpack, webtextures
    steps = steps or Steps(say)
    try:
        linear = webtextures.linear_rendering(Path(tree) / "globalgamemanagers")
    except (ToolError, OSError) as error:
        linear = False
        say(f"  colour space not read ({error}); textures encoded for gamma rendering")
    converted_tree = Path(work) / "tree-astc"
    cache = Path(work) / "astc-cache"
    converted = steps.run("convert textures to ASTC 4x4", lambda: webtextures.convert_tree(
        tree, converted_tree, linear=linear, jobs=jobs, cache=cache, say=say))
    webtextures.prune_cache(cache, converted.used_cache)
    report = converted.report()
    (Path(work) / "astc.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    say(f"  {report['converted']} textures to ASTC 4x4, {report['rejected']} kept (the rule), "
        f"{sum(item['textures'] for item in report['skipped'].values())} not tried; pixels "
        f"{report['pixel_bytes_before'] / 2**20:.0f} -> {report['pixel_bytes_after'] / 2**20:.0f} MiB "
        f"in {report['seconds']:.0f} s (details: {Path(work) / 'astc.json'})")
    pack = steps.run("write the ASTC data pack", lambda: webpack.write_pack(
        [(relative, converted.files.get(relative, path)) for relative, path in files], data_out, jobs=jobs,
        name=ASTC_PACK))
    sent = sum(webpack.precompress(part, keep_original=False).stat().st_size for part in pack.parts)
    if not keep_tree:
        shutil.rmtree(converted_tree, ignore_errors=True)
    say(f"  ASTC pack: {pack.raw_bytes / 2**20:.0f} MiB -> {pack.stored_bytes / 2**20:.0f} MiB in {len(pack.parts)} "
        f"parts, {sent / 2**20:.0f} MiB as sent (gzip)")
    return {"pack": f"data/{pack.index.name}", "parts": [f"data/{part.name}.gz" for part in pack.parts],
            "pack_files": pack.files, "pack_raw_bytes": pack.raw_bytes, "pack_stored_bytes": pack.stored_bytes,
            "pack_sent_bytes": sent, "colour_space": "linear" if linear else "gamma",
            "textures": {name: report[name] for name in ("textures", "converted", "rejected", "pixel_bytes_before",
                                                          "pixel_bytes_after", "seconds")}}


def build_data(data: Path, metadata_dir: Path, default_resources: Path, compiled_assemblies: set[str], out: Path,
               work: Path, with_shaders: bool = True, jobs: int | None = None, keep_tree: bool = False,
               force: bool = False, steps: Steps | None = None, say=print, astc: bool = True,
               ffmpeg: str | None = None, vorbis_library: Path | None = None) -> dict:
    """Audio files, converted data and the data pack in ``out`` (with ``astc``, also the ASTC
    pack, :func:`write_astc_pack`); returns the stamp (names and sizes). Skipped when nothing it
    depends on changed and its output is still there. ``vorbis_library``: a library that carries
    FMOD (the Android player's ``libunity.so`` on the phone; default: the game copy's own Unity
    player, :func:`k2c.webaudio.player_library`): the clips' setup headers are read from it and
    every clip is rebuilt (:mod:`k2c.fsbvorbis`). ``ffmpeg``: an audio encoder asked for a header
    the library does not have (the PC patcher fetches one); no clip is ever encoded again."""
    from . import webaudio, webdata, webpack, webtextures
    steps = steps or Steps(say)
    vorbis_library = vorbis_library or webaudio.player_library(data)
    out, work = Path(out), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    stamp_file = work / "data.json"
    key = data_key(data, Path(metadata_dir) / "Metadata" / "global-metadata.dat",
                   f"shaders={with_shaders}|assemblies={','.join(sorted(compiled_assemblies))}"
                   + (f"|astc={webtextures.RULE.key()}" if astc else "")
                   + ("|vorbis=library" if vorbis_library else ""))
    if not force and stamp_file.is_file():
        try:
            stamp = json.loads(stamp_file.read_text(encoding="utf-8"))
        except ValueError:
            stamp = {}
        wanted = [stamp.get("pack"), stamp.get("audio"), *stamp.get("parts", [])]
        for extra in (stamp.get("packs") or {}).values():
            wanted += [extra.get("pack"), *extra.get("parts", [])]
        if stamp.get("key") == key and all(name and (out / name).is_file() for name in wanted):
            say("build: audio and data pack are up to date")
            return stamp

    exported = steps.run("export audio clips", lambda: webaudio.export(
        data, out / "audio", work / "audio-cache", jobs=jobs, say=say, ffmpeg=ffmpeg, library=vorbis_library))
    say(f"  {exported.clips} clips, {exported.bytes / 2**20:.0f} MiB ({exported.rebuilt} rebuilt, "
        f"{exported.reused} already there)")
    for note in exported.notes:
        say(f"  {note}")
    pruned = webaudio.prune(out / "audio", exported.manifest)
    if pruned:
        say(f"  removed {pruned} clip files of an earlier build")

    shader_replacements, shader_summary = None, None
    if with_shaders:
        shaders = importlib.import_module("k2c.shaders")
        shader_replacements, report = steps.run("translate shaders", lambda: shaders.convert_data(
            data, fill_outputs=shaders.WEBGL_OUTPUTS))
        shader_summary = "; ".join(report.summary().splitlines()[:2])
        say("  " + shader_summary)
        for failed in report.failed:
            say(f"  no programs for {failed.name} (it needs features OpenGL ES 3.0 does not have)")
        (work / "shaders.txt").write_text(report.summary() + os.linesep, encoding="utf-8")
    else:
        say("build: --no-shaders given, shader programs are left as they are (nothing will render)")

    tree = work / "tree"
    streaming_work = tree.parent / "StreamingAssets"
    shutil.rmtree(streaming_work, ignore_errors=True)
    replacements = merge_replacements(shader_replacements, exported.replacements)
    # Every .resource file is left out here: the clips no longer read them (those that still
    # are needed are put back below).
    converted = steps.run("convert game data", lambda: webdata.convert(
        data, metadata_dir, default_resources, tree, replacements, set(compiled_assemblies),
        max_resource_bytes=0, omit_large_resources=True))
    notes = [note for note in converted.notes if "of audio) left out" not in note]
    for source in sorted(Path(data).rglob("*.resource")):
        relative = source.relative_to(data).as_posix()
        if relative.split("/", 1)[0] in ("Managed", "StreamingAssets") or not source.stat().st_size:
            continue
        if source.name not in exported.replaced_sources or "/" in relative:
            webdata._place(source, tree / relative, converted)
            notes.append(f"{relative} kept: not every reader of it is an audio clip of the main data")
    shutil.move(str(exported.marker_file), str(tree / webaudio.MARKER_FILE))
    video = other_readers(data, exported.replaced_sources)
    if video:
        notes.append(f"{video['clips']} video clips ({video['bytes'] / 2**20:.1f} MiB in {', '.join(video['sources'])}) "
                     "left out with the audio files: Unity's web player plays video from a URL only, not from the data")
    for note in notes:
        say(f"  {note}")

    files = sorted((path.relative_to(tree).as_posix(), path) for path in tree.rglob("*") if path.is_file())
    data_out = out / "data"
    pack = steps.run("write the data pack", lambda: webpack.write_pack(files, data_out, jobs=jobs))
    sent = 0
    for part in pack.parts:
        sent += webpack.precompress(part, keep_original=False).stat().st_size
    say(f"  {pack.files} files, {pack.raw_bytes / 2**20:.0f} MiB -> {pack.stored_bytes / 2**20:.0f} MiB in "
        f"{len(pack.parts)} parts, {sent / 2**20:.0f} MiB as sent (gzip)")
    keep = {pack.index.name} | {part.name + ".gz" for part in pack.parts}
    packs = {}
    if astc:
        packs["astc"] = write_astc_pack(tree, files, data_out, work, jobs, keep_tree, steps, say)
        keep |= {Path(name).name for name in (packs["astc"]["pack"], *packs["astc"]["parts"])}
    else:
        say("build: --no-astc given, no ASTC texture pack")
    _remove_others(data_out, keep)

    streaming = False
    target = out / "StreamingAssets"
    shutil.rmtree(target, ignore_errors=True)
    if streaming_work.is_dir():
        shutil.copytree(streaming_work, target)
        shutil.rmtree(streaming_work, ignore_errors=True)
        streaming = True
    if not keep_tree:
        shutil.rmtree(tree, ignore_errors=True)

    stamp = {
        "key": key, "pack": f"data/{pack.index.name}", "parts": [f"data/{part.name}.gz" for part in pack.parts],
        "audio": f"audio/{exported.manifest.name}", "streaming": streaming,
        "pack_files": pack.files, "pack_raw_bytes": pack.raw_bytes, "pack_stored_bytes": pack.stored_bytes,
        "pack_sent_bytes": sent, "audio_clips": exported.clips, "audio_bytes": exported.bytes,
        "shaders": shader_summary, "notes": notes, "packs": packs,
    }
    stamp_file.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
    return stamp


# -- the build ----------------------------------------------------------------------------------
def compile_jobs(cores: int | None = None, free_bytes: int | None = None) -> int:
    """How many compilers to run at once when the user does not say: one per processor thread up
    to twelve, and no more than the free memory carries (measured: about 0.4 GiB each beside
    the 3.6 GiB of the conversion step, counted here as 0.75 GiB a job)."""
    cores = cores or os.cpu_count() or 4
    jobs = max(2, min(cores, 12))
    if free_bytes is not None:
        jobs = max(2, min(jobs, int(free_bytes / (0.75 * 2**30))))
    return jobs


def build(out: Path | None = None, work: Path | None = None, game: Path | None = None, unity: Path | None = None,
          webgl: Path | None = None, relay: str | None = None, opt: str = "O2", jobs: int | None = None,
          with_shaders: bool = True, min_start_gb: float = 3.0, wait_minutes: float = 0.0,
          keep_tree: bool = False, force: bool = False, astc: bool = True, say=print) -> dict:
    from . import steam, webbuild
    from .unity import UnityEditor, data_unity_version

    steps = Steps(say)
    out = Path(out or REPO_ROOT / "dist" / "web").resolve()
    work = Path(work or REPO_ROOT / "work" / "web").resolve()
    work.mkdir(parents=True, exist_ok=True)
    jobs = jobs or compile_jobs(free_bytes=webbuild.commit_left())

    copy = steam.find_copy([Path(game)] if game else None)
    if copy is None or copy.macos_data is None or copy.macos_managed is None:
        raise ToolError(
            "The game's macOS build was not found in your Steam library. It is the build whose code can be "
            "compiled for other platforms. In Steam, open the console (Win+R, steam://open/console) and run\n"
            f"    download_depot {steam.APP_ID} {steam.DEPOT_MACOS}\n"
            "then run this command again.")
    data = copy.macos_data
    unity_version = data_unity_version(data)
    editor = UnityEditor.locate(unity_version, unity)
    variant = webbuild.Variant(webbuild.DEFAULT_VARIANT)
    module = webbuild.WebGLModule(editor.webgl_support(webgl))
    module.check(variant)
    game_version = copy.macos_version() or "unknown"
    say(f"build: game {game_version} (Unity {unity_version}), editor {editor.data}, WebGL module {module.root}, "
        f"owned DLC {copy.owned_dlc_app_ids or 'none'}")

    # 2. code
    native_build = webbuild.WebBuild(
        work / "b", work / "native", variant, module, editor, data, copy.macos_managed, copy.owned_dlc_app_ids,
        copy.macos_version(), jobs=jobs, link=webbuild.LinkOptions(opt), force=force,
        min_start_bytes=int(min_start_gb * 2**30), max_wait=wait_minutes * 60, say=say)
    steps.run("patch game code and build the mod", native_build.stage)
    linked = steps.run("strip unused code (UnityLinker)", native_build.unitylinker)
    converted_code = steps.run("compile game code to WebAssembly objects (IL2CPP)", native_build.il2cpp)
    native = steps.run("link the WebAssembly module", native_build.native)
    framework = Path(native.get("framework") or native_build.out / "Build" / f"{webbuild.BASE_NAME}.framework.js")
    wasm = Path(native.get("wasm") or native_build.out / "Build" / f"{webbuild.BASE_NAME}.wasm")

    # 3. audio and data
    stamp = build_data(data, native_build.metadata_dir(), module.default_resources, set(linked["assemblies"]),
                       out, work, with_shaders, jobs, keep_tree, force, steps, say, astc=astc)

    # 4. page, code, description
    # A trial link (-O1) is not worth minutes of brotli; the delivered levels get the best it has.
    code = steps.run("compress the code", lambda: write_code(out, framework, wasm,
                                                             5 if opt == "O1" else BROTLI_QUALITY))
    page_sizes = write_page(out)
    description = {
        "game_version": game_version, "port_version": PORT_VERSION, "unity": unity_version,
        "framework": code["framework"], "wasm": code["wasm"], "wasm_bytes": code["wasm_bytes"],
        "pack": stamp["pack"], "audio": stamp["audio"],
        **({"packs": {name: entry["pack"] for name, entry in stamp["packs"].items()}} if stamp.get("packs") else {}),
        "memory": {"initial": native.get("initial_memory", native_build.link.initial_memory),
                   "maximum": native.get("maximum_memory", native_build.link.maximum_memory)},
        # The relay is a setting of the page, not part of the compiled game: one build of the
        # code serves any relay, and the game takes it as its default, under the player's own choice.
        "config": {"K2C_RELAY_DEFAULT": relay} if relay else {},
        "company": COMPANY, "product": PRODUCT,
    }
    write_description(out, description)

    report = {
        "out": str(out), "game_version": game_version, "port_version": PORT_VERSION, "unity": unity_version,
        "variant": variant.name, "opt": opt, "owned_dlc": copy.owned_dlc_app_ids, "relay_url": relay,
        "wasm_bytes": code["wasm_bytes"], "code_sizes": code["sizes"], "page_sizes": page_sizes,
        "functions": native.get("functions"), "metadata_version": converted_code.get("metadata_version"),
        "assemblies": len(linked["assemblies"]),
        "first_load_bytes": {encoding: first_load_bytes(out, description, encoding) for encoding in ("gzip", "br")},
        **{f"first_load_bytes_{name}": {encoding: first_load_bytes(out, description, encoding, name)
                                         for encoding in ("gzip", "br")} for name in description.get("packs", {})},
        "data": {name: value for name, value in stamp.items() if name not in ("key", "parts")},
        "seconds": steps.timings,
    }
    (out.parent / (out.name + ".json")).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    first = report["first_load_bytes"]
    say(f"build: {out}: code {code['wasm_bytes'] / 2**20:.1f} MiB of WebAssembly, "
        f"first load {first['gzip']['total'] / 2**20:.0f} MiB with gzip, {first['br']['total'] / 2**20:.0f} MiB "
        f"with brotli, audio {stamp['audio_bytes'] / 2**20:.0f} MiB fetched clip by clip")
    for name in description.get("packs", {}):
        extra = report[f"first_load_bytes_{name}"]
        say(f"build: with the {name} pack (chosen by browsers that can use it) the first load is "
            f"{extra['gzip']['total'] / 2**20:.0f} MiB with gzip, {extra['br']['total'] / 2**20:.0f} MiB with brotli")
    say("build: serve it with `python -m k2c web serve`")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c build --target web",
                                     description="Build the browser build from your own copy of the game.")
    parser.add_argument("--out", type=Path, help="folder to write (default: dist/web)")
    parser.add_argument("--work", type=Path, help="folder for intermediate files (default: work/web; an IL2CPP "
                                                  "cache cannot be moved afterwards)")
    parser.add_argument("--game", type=Path, help="Steam folder to search first for the game")
    parser.add_argument("--unity", type=Path, help="Unity editor folder (default: found automatically)")
    parser.add_argument("--webgl", type=Path, help="Unity's WebGL Build Support folder (default: found "
                                                   "automatically, or K2C_UNITY_WEBGL)")
    parser.add_argument("--relay", metavar="URL",
                        help="multiplayer relay the build comes with (ws:// or wss://), written into its config "
                             "file; players can still change it")
    parser.add_argument("--opt", default="O2", choices=("O1", "O2", "O3", "Os", "Oz"),
                        help="optimisation level of the WebAssembly link (default O2)")
    parser.add_argument("--jobs", type=int, help="parallel compiles and conversions (default: one per "
                                                 "processor thread up to 12, fewer when memory is short)")
    parser.add_argument("--min-start-gb", type=float, default=3.0,
                        help="free memory (commit) a heavy step needs before it starts (default 3); a running "
                             "step is stopped when less than 1.5 GB is left")
    parser.add_argument("--wait-minutes", type=float, default=0.0, help="how long to wait for that memory")
    parser.add_argument("--keep-tree", action="store_true",
                        help="diagnostic: keep the converted file tree (work/web/tree) after packing")
    parser.add_argument("--force", action="store_true", help="redo every step")
    parser.add_argument("--no-astc", action="store_true",
                        help="leave out the second data pack with ASTC 4x4 textures (for phones; saves the "
                             "encoding time and about 80 MiB of disk)")
    parser.add_argument("--no-shaders", action="store_true",
                        help="diagnostic: keep the desktop shader programs (the game boots but draws nothing)")
    args = parser.parse_args(argv)
    try:
        ensure_python_packages("build", ["--target", "web", *(sys.argv[2:] if argv is None else argv)])
        build(args.out, args.work, args.game, args.unity, args.webgl, args.relay, args.opt, args.jobs,
              with_shaders=not args.no_shaders, min_start_gb=args.min_start_gb, wait_minutes=args.wait_minutes,
              keep_tree=args.keep_tree, force=args.force, astc=not args.no_astc)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
