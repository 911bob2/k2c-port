# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the patched game assemblies: patcher, reference copies, mod, patch plan.

    python -m k2c.mod build [--managed DIR] [--engine DIR] [--out DIR] [--target web]

Steps, all outputs under ``work/mod/`` unless told otherwise:

1. build the Cecil patcher (``port/patch-tool/``);
2. write publicized reference copies of the game assemblies the mod compiles against;
3. compile the mod (``port/mod/K2C.Mod``) against them and Unity's engine assemblies, with the
   DLC app IDs of the player's own copy baked in (its Steam manifest, or the sign-in's licences when
   a patcher calls ``build_patched``; none when the folders are given by hand);
4. apply ``port/mod/plan.json`` to a copy of the game's own assemblies.

The user's files are only read. The result is a folder holding every game assembly (patched
where the plan changed it) plus ``K2C.Mod.dll``; engine and class-library assemblies are left to
the player being assembled (desktop rig or Android build).
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import layout, version
from .androidsdk import ToolError

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work" / "mod"
PATCHER_PROJECT = layout.PATCH_TOOL / "K2C.Patcher.csproj"
MOD_PROJECT = layout.MOD / "K2C.Mod" / "K2C.Mod.csproj"
PLAN = layout.MOD / "plan.json"
#: Further plan files, one per feature, applied after the main plan in name order.
PLAN_FRAGMENTS = layout.MOD / "plan.d"
MOD_ASSEMBLY = "K2C.Mod.dll"
MOD_VERSION = version.PATCH_VERSION

#: Game assemblies the mod compiles against with every member visible.
PUBLICIZE = ("Assembly-CSharp.dll", "Assembly-CSharp-firstpass.dll", "Haglet-Assembly-CSharp-02.dll",
             "PlayFab.dll", "Rewired_Core.dll")

#: Class-library assemblies that ship with the Mono/IL2CPP runtime rather than with the game.
_BCL_PREFIXES = ("System.", "Mono.", "Microsoft.", "I18N")
_BCL_NAMES = {"mscorlib.dll", "netstandard.dll", "System.dll", "Accessibility.dll"}


def is_class_library(name: str) -> bool:
    return name in _BCL_NAMES or name.startswith(_BCL_PREFIXES)


def game_assemblies(managed_dir: Path, engine_dir: Path) -> list[str]:
    """Assemblies of ``managed_dir`` that belong to the game (not the engine, not the BCL)."""
    engine = {path.name.lower() for path in Path(engine_dir).glob("*.dll")}
    names = []
    for path in sorted(Path(managed_dir).glob("*.dll")):
        if path.name.lower() in engine or is_class_library(path.name) or path.name == MOD_ASSEMBLY:
            continue
        names.append(path.name)
    return names


def _run(cmd: list[str], what: str, cwd: Path = ROOT) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=1800)
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        raise ToolError(f"{what} failed:\n{output[-4000:]}")
    return output


def _newest_source(folder: Path, patterns: tuple[str, ...]) -> float:
    newest = 0.0
    for pattern in patterns:
        for path in folder.rglob(pattern):
            if "obj" in path.parts or "bin" in path.parts:
                continue
            newest = max(newest, path.stat().st_mtime)
    return newest


def build_patcher(work: Path = WORK) -> Path:
    """Build k2c-patcher once (again only when its sources changed). Returns the .dll."""
    out = work / "patcher"
    dll = out / "k2c-patcher.dll"
    if not dll.is_file() or dll.stat().st_mtime < _newest_source(PATCHER_PROJECT.parent, ("*.cs", "*.csproj")):
        _run(["dotnet", "build", str(PATCHER_PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(out)],
             "building the patcher")
    return dll


def _patcher(dll: Path, *args: str) -> str:
    return _run(["dotnet", str(dll), *args], f"k2c-patcher {args[0]}")


def _fresh_copy(source: Path, target: Path) -> None:
    if target.is_file() and target.stat().st_size == source.stat().st_size \
            and target.stat().st_mtime >= source.stat().st_mtime:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def write_references(patcher: Path, managed_dir: Path, engine_dir: Path, ref_dir: Path) -> Path:
    """Reference copies for compiling the mod: publicized where listed, plain otherwise."""
    ref_dir.mkdir(parents=True, exist_ok=True)
    for name in game_assemblies(managed_dir, engine_dir):
        source = managed_dir / name
        target = ref_dir / name
        if name in PUBLICIZE:
            if not target.is_file() or target.stat().st_mtime < source.stat().st_mtime \
                    or target.stat().st_mtime < patcher.stat().st_mtime:
                _patcher(patcher, "publicize", "--in", str(source), "--out", str(target),
                         "--search", str(managed_dir), "--search", str(engine_dir))
        else:
            _fresh_copy(source, target)
    return ref_dir


#: Values of ``target``: None (today's build, used by Android and the desktop rig) or "web" (the
#: browser build: port/mod/K2C.Mod/Web/** with its "__Internal" imports compiled in, symbol K2C_WEB).
TARGETS = (None, "web")


def check_target(target: str | None) -> str | None:
    if target not in TARGETS:
        raise ToolError(f"unknown mod target {target!r}; expected one of {', '.join(repr(t) for t in TARGETS)}")
    return target


def mod_build_dirs(work: Path, target: str | None) -> tuple[Path, Path]:
    """The compiled mod's output folder and MSBuild's intermediate folder for ``target``. Each
    target has its own pair, so MSBuild's up-to-date check compares a build only with an earlier
    build of the same target, and a web build never reuses the other build's objects (or the
    other way round)."""
    name = check_target(target) or "default"
    return (work / ("build" if target is None else f"build-{name}")), work / f"obj-{name}"


def mod_build_properties(ref_dir: Path, engine_dir: Path, owned_dlc: list[int], target: str | None = None,
                         extra_properties: dict[str, str] | None = None, intermediate: Path | None = None) -> dict[str, str]:
    """The MSBuild properties of one mod build (see port/mod/K2C.Mod/K2C.Mod.csproj)."""
    properties = {
        "K2CRefDir": str(ref_dir),
        "K2CEngineDir": str(engine_dir),
        "K2COwnedDlc": "+".join(str(int(app)) for app in owned_dlc),
        "K2CModVersion": MOD_VERSION,
        "K2CProtocolVersion": str(version.PROTOCOL_VERSION),
    }
    if check_target(target) is not None:
        properties["K2CTarget"] = target
    if intermediate is not None:
        properties["BaseIntermediateOutputPath"] = str(intermediate) + os.sep
    properties.update(extra_properties or {})
    return properties


def build_mod(ref_dir: Path, engine_dir: Path, owned_dlc: list[int], out: Path,
              extra_properties: dict[str, str] | None = None, target: str | None = None,
              intermediate: Path | None = None) -> Path:
    """Compile port/mod/K2C.Mod against the reference copies. Returns the path of K2C.Mod.dll.
    ``target`` "web" builds the browser flavour (see :data:`TARGETS`); ``intermediate`` is MSBuild's
    object folder (default: ``obj`` beside the project)."""
    properties = mod_build_properties(ref_dir, engine_dir, owned_dlc, target, extra_properties, intermediate)
    args = ["dotnet", "build", str(MOD_PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(out)]
    args += [f"-p:{key}={value}" for key, value in properties.items()]
    _run(args, "compiling the mod")
    dll = out / MOD_ASSEMBLY
    if not dll.is_file():
        raise ToolError(f"mod build produced no {dll}")
    return dll


def net_properties(mod_properties: dict[str, str] | None, relay_url: str | None,
                   game_version: str | None, release_url: str | None = None) -> dict[str, str] | None:
    """The mod's multiplayer build properties: ``K2CRelayUrl`` (assembly metadata
    ``K2C.RelayUrl``), ``K2CGameVersion`` (``K2C.GameVersion``) and ``K2CReleaseUrl``
    (``K2C.ReleaseUrl``, the address of the release file the patch notice reads), checked before
    anything is built. ``None`` leaves a property out (nothing baked in)."""
    if relay_url is not None:
        check_address(relay_url, "relay URL", ("ws://", "wss://"))
        mod_properties = {**(mod_properties or {}), "K2CRelayUrl": relay_url}
    if game_version is not None:
        if not re.fullmatch(r"[0-9A-Za-z._+-]{1,32}", game_version):
            raise ToolError(f"game version cannot go into the build: {game_version!r}")
        mod_properties = {**(mod_properties or {}), "K2CGameVersion": game_version}
    if release_url is not None:
        check_address(release_url, "release file address", ("https://", "http://"))
        mod_properties = {**(mod_properties or {}), "K2CReleaseUrl": release_url}
    return mod_properties


def check_address(address: str, what: str, schemes: tuple[str, ...]) -> None:
    """Refuse an address that cannot be passed to the build as a property: MSBuild reads ``;``,
    ``%`` and ``$`` itself, and an address with a user part would bake a key into the game."""
    if any(c in address for c in ';%$@"\'') or any(ord(c) < 0x21 or ord(c) > 0x7E for c in address):
        raise ToolError(f"{what} has characters that cannot go into the build: {address!r}")
    if address and not address.lower().startswith(schemes):
        raise ToolError(f"{what} must start with {' or '.join(schemes)}: {address!r}")


def build_patched(managed_dir: str | os.PathLike, engine_assemblies_dir: str | os.PathLike,
                  out_dir: str | os.PathLike, owned_dlc: list[int] | tuple[int, ...] = (),
                  *, plan: Path = PLAN, work: Path = WORK,
                  mod_properties: dict[str, str] | None = None, relay_url: str | None = None,
                  game_version: str | None = None, target: str | None = None,
                  release_url: str | None = None) -> dict:
    """Patch a copy of the game's assemblies and add the mod.

    ``managed_dir``: the game's ``Managed`` folder (read only).
    ``engine_assemblies_dir``: Unity's engine assemblies for the target player (UnityEngine*.dll).
    ``out_dir``: receives every game assembly (patched or copied) and ``K2C.Mod.dll``.
    ``owned_dlc``: Steam app IDs to write into ``K2C.OwnedDlc``; the provider maps them through
    the game's loaded ``DlcData.AllDlcIds`` table when answering availability checks.
    ``relay_url``: default multiplayer relay baked into the mod (assembly metadata
    ``K2C.RelayUrl``); ``K2C_RELAY`` / ``debug.k2c.relay`` override it at run time.
    ``game_version``: version of the game copy (assembly metadata ``K2C.GameVersion``), used in the
    multiplayer compatibility tag so that every platform built from the same game version matches.
    ``release_url``: address of the release file (assembly metadata ``K2C.ReleaseUrl``) the game
    asks once a day whether a newer patch exists; None bakes none in, and the game then asks the
    relay's own host for ``/release.json``.
    ``target``: None (default) for Android and the desktop rig, "web" for the browser build, which
    compiles the JavaScript bridge imports into the mod (``engine_assemblies_dir`` should then be the
    WebGL player's engine assemblies).

    Returns ``{"managed": out_dir, "assemblies": {name: path}, "patched": [names],
    "mod": path, "log": [lines]}``; ``assemblies`` lists every game assembly in ``out_dir``.
    """
    check_target(target)
    managed_dir, engine_dir, out_dir = Path(managed_dir), Path(engine_assemblies_dir), Path(out_dir)
    if not (managed_dir / "Assembly-CSharp.dll").is_file():
        raise ToolError(f"{managed_dir} has no Assembly-CSharp.dll")
    if not (engine_dir / "UnityEngine.CoreModule.dll").is_file():
        raise ToolError(f"{engine_dir} has no UnityEngine.CoreModule.dll")
    if out_dir.resolve() == managed_dir.resolve():
        raise ToolError("the output folder must differ from the game's Managed folder")

    mod_properties = net_properties(mod_properties, relay_url, game_version, release_url)
    with one_build_at_a_time(work):
        return _patch(managed_dir, engine_dir, out_dir, list(owned_dlc), plan, work, mod_properties, target)


def _lock_file(handle) -> None:
    """Take an exclusive lock on an open file without waiting (OSError when another process has it).
    The system drops the lock when the process ends, however it ends."""
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def one_build_at_a_time(work: Path, wait_seconds: float = 1800.0, say=None):
    """Hold ``work`` for one build. The patch step keeps the reference copies, the compiled mod
    and the patcher's staging and output there; a second build in the same folder (a rig build
    beside an APK build) would swap them under the first, which then packs unpatched game code
    without an error. The second one waits here instead, and gives up after ``wait_seconds``.
    """
    work.mkdir(parents=True, exist_ok=True)
    handle = open(work / ".lock", "a+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")         # a byte to lock
            handle.flush()
        deadline, announced = time.monotonic() + wait_seconds, False
        while True:
            try:
                _lock_file(handle)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ToolError(f"another build has held {work} for {wait_seconds / 60:.0f} minutes; "
                                    "wait for it to end, or stop it, and run this again") from None
                if not announced:
                    (say or (lambda text: print(text, file=sys.stderr)))(
                        f"k2c: another build is using {work}; waiting for it to finish")
                    announced = True
                time.sleep(1.0)
        try:
            yield
        finally:
            try:
                _unlock_file(handle)
            except OSError:
                pass
    finally:
        handle.close()


def _patch(managed_dir: Path, engine_dir: Path, out_dir: Path, owned_dlc: list[int], plan: Path, work: Path,
           mod_properties: dict[str, str] | None, target: str | None = None) -> dict:
    """The work of :func:`build_patched`, with ``work`` held."""
    patcher = build_patcher(work)
    ref_dir = write_references(patcher, managed_dir, engine_dir, work / "ref")
    build_dir, intermediate = mod_build_dirs(work, target)
    mod = build_mod(ref_dir, engine_dir, list(owned_dlc), build_dir, mod_properties, target, intermediate)

    names = game_assemblies(managed_dir, engine_dir)
    stage = work / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    for name in names:
        try:
            os.link(managed_dir / name, stage / name)
        except OSError:
            shutil.copy2(managed_dir / name, stage / name)

    patched_tmp = work / "patched-tmp"
    shutil.rmtree(patched_tmp, ignore_errors=True)
    plans = [plan] + (sorted(PLAN_FRAGMENTS.glob("*.json")) if plan == PLAN else [])
    plan_arguments = [argument for path in plans for argument in ("--plan", str(path))]
    output = _patcher(patcher, "apply", *plan_arguments, "--in", str(stage), "--out", str(patched_tmp),
                      "--search", str(managed_dir), "--search", str(engine_dir), "--search", str(mod.parent))
    log = [line for line in output.splitlines() if line.strip()]

    patched = sorted(path.name for path in patched_tmp.glob("*.dll"))
    if not patched:
        # Every plan changes the game's own assembly; none written means the step did not do its work.
        raise ToolError(f"the patcher wrote no assembly to {patched_tmp}; the game code would go out unpatched")
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    assemblies = {}
    for name in names:
        source = patched_tmp / name if name in patched else managed_dir / name
        shutil.copy2(source, out_dir / name)
        assemblies[name] = out_dir / name
    shutil.copy2(mod, out_dir / MOD_ASSEMBLY)
    pdb = mod.with_suffix(".pdb")
    if pdb.is_file():
        shutil.copy2(pdb, out_dir / pdb.name)
    shutil.rmtree(stage, ignore_errors=True)
    return {"managed": out_dir, "assemblies": assemblies, "patched": patched,
            "mod": out_dir / MOD_ASSEMBLY, "log": log, "target": target}


def default_inputs() -> tuple[Path, Path, list[int]]:
    """The user's macOS Managed folder, Windows Mono engine assemblies, and manifest-derived DLC IDs."""
    from .steam import find_copy
    from .unity import UnityEditor, data_unity_version

    copy = find_copy()
    if copy is None or copy.macos_managed is None:
        raise ToolError("the macOS depot of the game was not found (see docs: download_depot 701160 701162)")
    editor = UnityEditor.locate(data_unity_version(copy.macos_data))
    return copy.macos_managed, windows_mono_player(editor) / "Data" / "Managed", copy.owned_dlc_app_ids


def windows_mono_player(editor, development: bool = False) -> Path:
    variation = "win64_player_development_mono" if development else "win64_player_nondevelopment_mono"
    path = editor.data / "PlaybackEngines" / "windowsstandalonesupport" / "Variations" / variation
    if not (path / "WindowsPlayer.exe").is_file():
        raise ToolError(f"the Windows Mono player is missing from the Unity editor: {path}")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c mod", description="build the patched game assemblies")
    parser.add_argument("command", choices=["build"])
    parser.add_argument("--managed", type=Path, help="the game's Managed folder (default: the user's macOS depot)")
    parser.add_argument("--engine", type=Path, help="engine assemblies (default: Unity's Windows Mono player)")
    parser.add_argument("--out", type=Path, default=WORK / "managed", help="output folder")
    parser.add_argument("--target", choices=["web"], default=None,
                        help="web: the browser build of the mod (default: Android and the desktop rig)")
    args = parser.parse_args(argv)
    try:
        managed, engine, owned = default_inputs() if args.managed is None or args.engine is None else (None, None, [])
        managed = args.managed or managed
        engine = args.engine or engine
        result = build_patched(managed, engine, args.out, owned, target=args.target)
    except ToolError as error:
        print(f"k2c mod: {error}", file=sys.stderr)
        return 1
    for line in result["log"]:
        print(line)
    print(f"patched: {', '.join(result['patched'])}")
    print(f"mod: {result['mod']}")
    print(f"output: {result['managed']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
