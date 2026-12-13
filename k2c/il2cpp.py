# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compile a desktop Mono build's managed assemblies to an Android ``libil2cpp.so``.

The game's Steam macOS build ships its code as .NET bytecode. Unity's own ahead-of-time
compiler (il2cpp, part of every editor install) turns bytecode into native code, and that is
how Unity itself builds Android players. This module drives the same three steps a Unity
Android build runs, outside the editor:

1. stage   the game's own assemblies, the Android player's UnityEngine assemblies (instead of
           the desktop ones) and the ahead-of-time class libraries (instead of desktop Mono's);
2. link    UnityLinker removes unused class-library code and keeps everything else whole;
3. compile il2cpp converts the result to C++ and builds it with the Android NDK.

The output is ``libil2cpp.so`` plus the ``Managed`` data folder (``Metadata/global-metadata.dat``
and resources) that the stock Android player loads next to it.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import AndroidSdk, ToolError
from .unity import ABI_ARCHITECTURE, UnityEditor, data_unity_version

PROFILE = "unityaot-linux"
METADATA_MAGIC = 0xFAB11BAF


@dataclass
class Staged:
    directory: Path
    game: list[str] = field(default_factory=list)        # from the user's game copy, kept whole
    engine: list[str] = field(default_factory=list)      # from the Android player, kept whole
    class_libraries: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # name -> reason

    @property
    def roots(self) -> list[str]:
        return sorted(self.game + self.engine)


def listed_assemblies(data_dir: Path) -> list[str]:
    """Assemblies the player data names as script assemblies."""
    path = Path(data_dir) / "ScriptingAssemblies.json"
    if not path.is_file():
        raise ToolError(f"{path} is missing: is this the data folder of a Unity player build?")
    return list(json.loads(path.read_text(encoding="utf-8"))["names"])


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def stage(managed: Path, listed: list[str], editor: UnityEditor, out: Path,
          overrides: dict[str, Path] | None = None, engine_dir: Path | None = None) -> Staged:
    """Collect the assemblies of an Android IL2CPP build into ``out``.

    ``overrides`` maps assembly file names to replacement files (patched game assemblies) or
    adds new ones (the mod assembly); both are treated as the game's own code. ``engine_dir``:
    the target player's UnityEngine assemblies (default: the Android player's).
    """
    overrides = dict(overrides or {})
    engine_dir = Path(engine_dir) if engine_dir else editor.android_engine_assemblies
    profile_dir = editor.class_libraries(PROFILE)
    engine_names = {p.name for p in engine_dir.glob("*.dll")}
    profile_files = {p.name: p for p in profile_dir.glob("*.dll")}
    profile_files.update({p.name: p for p in (profile_dir / "Facades").glob("*.dll") if p.name not in profile_files})
    listed_names = set(listed)

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    staged = Staged(out)
    for src in sorted(Path(managed).glob("*.dll")):
        name = src.name
        if name in overrides:
            continue
        if name in engine_names:
            _copy(engine_dir / name, out / name)
            staged.engine.append(name)
        elif name in listed_names and name.startswith("UnityEngine.") and name.endswith("Module.dll"):
            staged.skipped[name] = "engine module the target player does not have"
        elif name in listed_names:
            _copy(src, out / name)
            staged.game.append(name)
        elif name in profile_files:
            staged.skipped[name] = "desktop class library, replaced by the ahead-of-time profile"
        else:
            staged.skipped[name] = "desktop class library with no ahead-of-time counterpart"
    for name, src in sorted(overrides.items()):
        _copy(Path(src), out / name)
        staged.game.append(name)
    for name in sorted(engine_names - set(staged.engine)):
        _copy(engine_dir / name, out / name)
        staged.engine.append(name)
    for name, src in sorted(profile_files.items()):
        if not (out / name).exists():
            _copy(src, out / name)
            staged.class_libraries.append(name)
    return staged


def _response_file(path: Path, arguments: list) -> str:
    """Write tool arguments to a response file (one per line) and return the ``@file`` argument.

    The assembly lists are far longer than Windows' 32 KiB command-line limit; Unity's own
    builds pass them the same way.
    """
    lines = []
    for argument in arguments:
        text = str(argument).replace("\\", "/")
        option, separator, value = text.partition("=")
        lines.append(f'{option}="{value}"' if separator and " " in value else text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + os.linesep for line in lines), encoding="utf-8", newline="")
    return f"@{path}"


def _run_logged(tool: Path, arguments: list, log: Path, cwd: Path | None = None, env: dict | None = None) -> float:
    """Run a build tool with its output in ``log``; raise ToolError with the log's tail on failure."""
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [str(tool), _response_file(log.with_suffix(".rsp"), arguments)]
    started = time.monotonic()
    with open(log, "w", encoding="utf-8", errors="replace") as handle:
        print("$", *argv, file=handle)
        print(file=handle, flush=True)
        proc = subprocess.run(argv, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT)
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        tail = os.linesep.join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:])
        raise ToolError(f"{Path(argv[0]).name} failed with exit code {proc.returncode} "
                        f"(log: {log}):{os.linesep}{tail}")
    return elapsed


def link(editor: UnityEditor, staged: Staged, out: Path, log: Path, abi: str = "arm64-v8a",
         link_xml: list[Path] | None = None, platform: str = "Android", architecture: str | None = None) -> float:
    """Run UnityLinker the way an Android IL2CPP build with low stripping does (or, with
    ``platform``/``architecture``, a build for another player, without Android's link.xml)."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    out, directory = out.resolve(), staged.directory.resolve()
    cmd = [f"--out={out}",
           f"--search-directory={directory}",
           f"--include-directory={directory}",
           "--dotnetruntime=il2cpp",
           f"--dotnetprofile={PROFILE}",
           "--use-editor-options",
           "--rule-set=Conservative",
           f"--platform={platform}",
           f"--architecture={architecture or ABI_ARCHITECTURE[abi]}"]
    if platform == "Android":
        cmd.append(f"--include-link-xml={editor.android_player / 'Tools' / 'AndroidNativeLink.xml'}")
    cmd += [f"--include-link-xml={path}" for path in (link_xml or [])]
    cmd += [f"--include-unity-root-assembly={directory / name}" for name in staged.roots]
    cmd += [f"--allowed-assembly={path}" for path in sorted(directory.glob("*.dll"))]
    return _run_logged(editor.deploy_tool("UnityLinker"), cmd, log)


def compile_native(editor: UnityEditor, sdk: AndroidSdk, linked: Path, work: Path, out_so: Path,
                   log: Path, abi: str = "arm64-v8a", jobs: int | None = None,
                   incremental_gc_ms: int | None = None, extra: list[str] | None = None) -> float:
    """Convert the linked assemblies to C++ and build ``libil2cpp.so`` with the NDK."""
    ndk = sdk.ndk(editor.expected_ndk)
    out_so, work, linked = out_so.resolve(), work.resolve(), linked.resolve()
    out_so.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["--convert-to-cpp", "--compile-cpp", "--libil2cpp-static",
           "--emit-null-checks", "--enable-array-bounds-check",
           f"--dotnetprofile={PROFILE}",
           "--platform=Android", f"--architecture={ABI_ARCHITECTURE[abi]}",
           "--configuration=Release",
           f"--outputpath={out_so}",
           f"--cachedirectory={work / 'cache'}",
           f"--generatedcppdir={work / 'cpp'}",
           f"--data-folder={work / 'data'}",
           f"--directory={linked}",
           f"--tool-chain-path={ndk}",
           f"--baselib-directory={editor.android_static_libs(abi)}",
           f"--jobs={jobs or os.cpu_count() or 4}",
           "--verbose"]
    if incremental_gc_ms:
        cmd.append(f"--incremental-g-c-time-slice={incremental_gc_ms}")
    cmd += list(extra or [])
    return _run_logged(editor.deploy_tool("il2cpp"), cmd, log)


def path_map_arguments(editor: UnityEditor, sdk: AndroidSdk | None = None) -> list[str]:
    """``--compiler-flags`` that keep this PC's folders out of the native code: the IL2CPP runtime's
    sources are compiled from the editor's folder, and their ``__FILE__`` strings (asserts, "not
    implemented" messages) would name it (k2c/buildpaths.py). One option per flag: a comma list
    reaches clang as one argument."""
    from . import buildpaths
    extra = {editor.data: "unity"}
    if sdk is not None:
        extra[sdk.root] = "android-sdk"
        if editor.expected_ndk:
            extra[sdk.ndk(editor.expected_ndk)] = "ndk"
    return [f"--compiler-flags={flag}" for flag in buildpaths.prefix_map_flags(extra)]


def metadata_version(path: Path) -> int:
    """Check ``global-metadata.dat``'s magic and return its format version."""
    with open(path, "rb") as handle:
        magic, version = struct.unpack("<Ii", handle.read(8))
    if magic != METADATA_MAGIC:
        raise ToolError(f"{path} is not IL2CPP metadata (magic {magic:#x})")
    return version


def incremental_gc_slice(data_dir: Path) -> int | None:
    """The incremental GC time slice the game's boot.config asks for, if any."""
    config = Path(data_dir) / "boot.config"
    if config.is_file():
        for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "gc-max-time-slice" and value.strip().isdigit():
                return int(value)
    return None


def build(data_dir: Path, out: Path, work: Path, editor: UnityEditor | None = None,
          sdk: AndroidSdk | None = None, abi: str = "arm64-v8a",
          overrides: dict[str, Path] | None = None, link_xml: list[Path] | None = None,
          jobs: int | None = None, say=print) -> dict:
    """Full build from a desktop player's data folder. Returns a summary (also ``out/il2cpp.json``)."""
    data_dir = Path(data_dir)
    version = data_unity_version(data_dir)
    editor = editor or UnityEditor.locate(version)
    sdk = sdk or AndroidSdk.locate()
    work.mkdir(parents=True, exist_ok=True)

    say(f"il2cpp: Unity {version}, {abi}, class libraries {PROFILE}")
    staged = stage(data_dir / "Managed", listed_assemblies(data_dir), editor, work / "staged", overrides)
    say(f"il2cpp: staged {len(staged.game)} game, {len(staged.engine)} engine, "
        f"{len(staged.class_libraries)} class library assemblies; skipped {len(staged.skipped)}")

    link_seconds = link(editor, staged, work / "linked", work / "unitylinker.log", abi, link_xml)
    linked = sorted(p.name for p in (work / "linked").glob("*.dll"))
    missing = sorted(set(staged.roots) - set(linked))
    if missing:
        raise ToolError(f"UnityLinker dropped assemblies that must be kept: {', '.join(missing)}")
    say(f"il2cpp: UnityLinker kept {len(linked)} assemblies in {link_seconds:.0f} s")

    so = out / "lib" / abi / "libil2cpp.so"
    compile_seconds = compile_native(editor, sdk, work / "linked", work, so, work / "il2cpp.log", abi, jobs,
                                     incremental_gc_slice(data_dir), path_map_arguments(editor, sdk))
    metadata = work / "data" / "Metadata" / "global-metadata.dat"
    if not so.is_file() or not metadata.is_file():
        raise ToolError(f"il2cpp reported success but {so if not so.is_file() else metadata} is missing "
                        f"(log: {work / 'il2cpp.log'})")
    managed_out = out / "Data" / "Managed"
    shutil.rmtree(managed_out, ignore_errors=True)
    shutil.copytree(work / "data", managed_out)
    # The unstripped copy (over 1 GB) is not shipped; the build cache keeps its own for relinking.
    so.with_name("libil2cpp.dbg.so").unlink(missing_ok=True)

    summary = {
        "unity": version, "abi": abi, "profile": PROFILE, "ndk": sdk.ndk(editor.expected_ndk).name,
        "assemblies": linked, "roots": staged.roots, "skipped": staged.skipped,
        "metadata_version": metadata_version(metadata),
        "libil2cpp_bytes": so.stat().st_size, "metadata_bytes": metadata.stat().st_size,
        "seconds": {"link": round(link_seconds), "convert_and_compile": round(compile_seconds)},
    }
    (out / "il2cpp.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    say(f"il2cpp: libil2cpp.so {summary['libil2cpp_bytes'] / 2**20:.1f} MiB, metadata v{summary['metadata_version']} "
        f"{summary['metadata_bytes'] / 2**20:.1f} MiB, built in {compile_seconds:.0f} s")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c il2cpp", description=__doc__.splitlines()[0])
    parser.add_argument("--data", required=True, type=Path, help="data folder of the desktop Mono build")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--work", type=Path, help="scratch folder (default: <out>/.work)")
    parser.add_argument("--abi", default="arm64-v8a", choices=sorted(ABI_ARCHITECTURE))
    parser.add_argument("--jobs", type=int)
    args = parser.parse_args(argv)
    try:
        build(args.data, args.out, args.work or args.out / ".work", abi=args.abi, jobs=args.jobs)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
