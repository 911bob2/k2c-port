# SPDX-License-Identifier: AGPL-3.0-or-later
"""Desktop test rig: the patched game logic on Unity's Windows Mono player, headless.

    python -m k2c.rig build [--data macos|windows] [--development]
    python -m k2c.rig run [-n N] [--seconds S] [--windowed] [--automation]

``build`` assembles ``work/rig/base/`` from Unity's Windows Mono player template, the patched
macOS assemblies (k2c.mod) and the user's game data. The 2.7 GB of game data is not copied:
the big files are hard links to the user's copy (read only; the player never writes them),
the small configuration files are copies the rig may change.

``run`` starts N isolated instances from that base. Each instance has its own data folder
(``K2C_DATA_DIR``: saves and preferences, see port/mod/K2C.Mod/Isolation.cs) and its own log. The
rig's player settings also carry a company/product name of their own, so even the engine's own
files and registry values land somewhere other than the real game's.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import mod as k2c_mod
from .androidsdk import ToolError
from .automation import gate_value

ROOT = Path(__file__).resolve().parent.parent
RIG_DIR = ROOT / "work" / "rig"
EXE_NAME = "KingdomTwoCrowns"

#: The real game's player settings and what the rig uses instead (same lengths: the values are
#: patched in place inside the serialized globalgamemanagers file).
REAL_COMPANY, REAL_PRODUCT = "noio", "KingdomTwoCrowns"
RIG_COMPANY, RIG_PRODUCT = "k2cr", "K2CRig-TwoCrowns"

#: Native libraries the rig must never load, mapped to a name that does not exist.
BLOCKED_NATIVE = ("steam_api", "steam_api64", "GalaxyCSharpGlue", "Galaxy64")

#: Files of a player data folder the rig never takes from the game.
_SKIP_DATA = {"Managed", "Plugins", "il2cpp_data", "Resources"}
_SMALL_COPY = {"app.info", "boot.config", "RuntimeInitializeOnLoads.json", "ScriptingAssemblies.json"}

#: Environment variables that point every HTTP(S) client honouring them at a dead local port.
OFFLINE_ENV = {name: "http://127.0.0.1:9" for name in
               ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")}


@dataclass
class Rig:
    root: Path
    data_source: str

    @property
    def base(self) -> Path:
        return self.root / "base"

    @property
    def exe(self) -> Path:
        return self.base / f"{EXE_NAME}.exe"

    @property
    def data(self) -> Path:
        return self.base / f"{EXE_NAME}_Data"

    @property
    def instances(self) -> Path:
        return self.root / "instances"


@dataclass
class Instance:
    name: str
    root: Path
    process: subprocess.Popen
    port: int | None = None
    token: str | None = None
    args: list[str] = field(default_factory=list)

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def log(self) -> Path:
        return self.root / "player.log"

    @property
    def save_file(self) -> Path:
        return self.data_dir / "Release" / "global-v35"

    def running(self) -> bool:
        return self.process.poll() is None

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self) -> None:
        if self.running():
            self.process.kill()
            self.process.wait(30)

    def read_log(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def client(self, timeout: float = 60.0):
        """Connect an automation client (needs ``automation=True`` at launch)."""
        from .automation import Client
        if self.port is None:
            raise ToolError(f"instance {self.name} was started without automation")
        return Client.connect("127.0.0.1", self.port, self.token, timeout=timeout,
                              alive=self.running)


# ---- build -----------------------------------------------------------------------------------

def _link_or_copy(source: Path, target: Path) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    try:
        os.link(source, target)
        return "link"
    except OSError:
        shutil.copy2(source, target)
        return "copy"


def _sync_tree(source: Path, target: Path, link: bool) -> None:
    for path in source.rglob("*"):
        if path.is_dir():
            continue
        dest = target / path.relative_to(source)
        if dest.exists() and dest.stat().st_size == path.stat().st_size and dest.stat().st_mtime >= path.stat().st_mtime:
            continue
        if link:
            _link_or_copy(path, dest)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)


def rename_player_settings(data: bytes) -> bytes:
    """Give globalgamemanagers the rig's company/product names (same lengths, patched in place)."""
    def swap(blob: bytes, old: str, new: str) -> bytes:
        old_b, new_b = old.encode(), new.encode()
        assert len(old_b) == len(new_b)
        # Serialized strings are an int32 length followed by the bytes.
        needle = len(old_b).to_bytes(4, "little") + old_b
        count = blob.count(needle)
        if count != 1:
            raise ToolError(f"expected one '{old}' string in globalgamemanagers, found {count}")
        return blob.replace(needle, len(new_b).to_bytes(4, "little") + new_b)
    return swap(swap(data, REAL_COMPANY, RIG_COMPANY), REAL_PRODUCT, RIG_PRODUCT)


def _block_native_libraries(mono_config: Path) -> None:
    text = mono_config.read_text(encoding="utf-8")
    marker = "<!-- k2c rig -->"
    if marker in text:
        return
    lines = "".join(f'\t<dllmap dll="{name}" target="k2c-blocked-{name}.dll" />\n' for name in BLOCKED_NATIVE)
    text = text.replace("</configuration>", f"\t{marker}\n{lines}</configuration>")
    mono_config.write_text(text, encoding="utf-8")


def data_folders(copy) -> dict[str, Path]:
    found = {}
    if copy.macos_data is not None:
        found["macos"] = copy.macos_data
    if copy.windows_data is not None:
        found["windows"] = copy.windows_data
    return found


def build_rig(data: str = "macos", *, root: Path = RIG_DIR, development: bool = False,
              steam_copy=None, editor=None) -> Rig:
    """Assemble (or refresh) the rig. ``data`` picks the game data folder: 'macos' or 'windows'."""
    from .steam import find_copy
    from .unity import UnityEditor, data_unity_version

    copy = steam_copy or find_copy()
    if copy is None or copy.macos_managed is None:
        raise ToolError("the game's macOS depot was not found; the rig needs its Mono assemblies")
    sources = data_folders(copy)
    if data not in sources:
        raise ToolError(f"no '{data}' data folder in the user's copy (have: {', '.join(sources) or 'none'})")
    source = sources[data]
    editor = editor or UnityEditor.locate(data_unity_version(copy.macos_data))
    player = k2c_mod.windows_mono_player(editor, development)
    engine = player / "Data" / "Managed"
    bcl = editor.class_libraries("unityjit-win32")

    rig = Rig(root=Path(root).resolve(), data_source=data)
    base = rig.base
    marker = base / "k2c-rig.json"
    if marker.is_file() and json.loads(marker.read_text()).get("data") != data:
        shutil.rmtree(base)
    base.mkdir(parents=True, exist_ok=True)

    # Player executable and runtime. The crash handler is left out: it uploads crash reports.
    shutil.copy2(player / "WindowsPlayer.exe", rig.exe)
    for name in ("UnityPlayer.dll", "WinPixEventRuntime.dll"):
        if (player / name).is_file():
            shutil.copy2(player / name, base / name)
    _sync_tree(player / "MonoBleedingEdge", base / "MonoBleedingEdge", link=False)
    _block_native_libraries(base / "MonoBleedingEdge" / "etc" / "mono" / "config")

    # Game data: big files linked, small ones copied, Managed rebuilt below.
    rig.data.mkdir(exist_ok=True)
    for path in source.iterdir():
        if path.name in _SKIP_DATA:
            continue
        target = rig.data / path.name
        if path.is_dir():
            _sync_tree(path, target, link=True)
        elif path.name == "globalgamemanagers":
            target.write_bytes(rename_player_settings(path.read_bytes()))
        elif path.name in _SMALL_COPY:
            shutil.copy2(path, target)
        elif not (target.exists() and target.stat().st_size == path.stat().st_size):
            _link_or_copy(path, target)
    (rig.data / "app.info").write_text(f"{RIG_COMPANY}\n{RIG_PRODUCT}", encoding="utf-8")

    # Engine resources must match the player; the game's built-in extras come from its data.
    resources = rig.data / "Resources"
    resources.mkdir(exist_ok=True)
    shutil.copy2(player / "Data" / "Resources" / "unity default resources", resources / "unity default resources")
    if (source / "Resources" / "unity_builtin_extra").is_file():
        _link_or_copy(source / "Resources" / "unity_builtin_extra", resources / "unity_builtin_extra")

    # Managed: engine from the Windows player, class libraries for Windows, the game patched.
    managed = rig.data / "Managed"
    shutil.rmtree(managed, ignore_errors=True)
    managed.mkdir()
    result = k2c_mod.build_patched(copy.macos_managed, engine, rig.root / "managed", copy.owned_dlc_app_ids,
                                   game_version=copy.macos_version())
    for path in engine.glob("*.dll"):
        shutil.copy2(path, managed / path.name)
    for path in copy.macos_managed.glob("*.dll"):
        if (managed / path.name).exists() or path.name in result["assemblies"]:
            continue
        for candidate in (bcl / path.name, bcl / "Facades" / path.name):
            if candidate.is_file():
                shutil.copy2(candidate, managed / path.name)
                break
        else:
            shutil.copy2(path, managed / path.name)  # a package assembly that is not platform specific
    for name, path in result["assemblies"].items():
        shutil.copy2(path, managed / name)
    shutil.copy2(result["mod"], managed / k2c_mod.MOD_ASSEMBLY)

    # The direct path's native library, when it has been built (python -m k2c rtc build): where
    # Unity's Windows player looks for plug-ins. The game's own Plugins folder is never taken.
    from . import rtc
    rtc_lib = rtc.built_library("windows-x64")
    plugins = rig.data / "Plugins" / "x86_64"
    if rtc_lib is not None:
        plugins.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rtc_lib, plugins / rtc_lib.name)
    elif (plugins / "k2c_rtc.dll").exists():
        (plugins / "k2c_rtc.dll").unlink()

    marker.write_text(json.dumps({"data": data, "source": str(source), "development": development,
                                  "patched": result["patched"], "rtc": rtc_lib is not None}, indent=2))
    return rig


def existing_rig(root: Path = RIG_DIR) -> Rig:
    marker = Path(root) / "base" / "k2c-rig.json"
    if not marker.is_file():
        raise ToolError(f"no rig at {root}; run `python -m k2c.rig build` first")
    return Rig(root=Path(root).resolve(), data_source=json.loads(marker.read_text())["data"])


# ---- isolation proof -------------------------------------------------------------------------

def real_game_footprint() -> dict:
    """What the real game keeps on this machine: its save folder and its registry key.

    Returns ``{"save_dir": path, "files": {relative: [size, mtime_ns]} or None,
    "registry_key": name, "registry": {"last_write": int, "values": {name: repr}} or None}``.
    Two snapshots compare equal exactly when a rig run left the real game's state alone.
    """
    save_dir = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData" / "LocalLow" / REAL_COMPANY / REAL_PRODUCT
    files = None
    if save_dir.exists():
        files = {}
        for path in sorted(save_dir.rglob("*")):
            stat = path.stat()
            files[str(path.relative_to(save_dir))] = [stat.st_size if path.is_file() else -1, stat.st_mtime_ns]
    key_name = rf"Software\{REAL_COMPANY}\{REAL_PRODUCT}"
    registry = None
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name) as key:
                subkeys, count, last_write = winreg.QueryInfoKey(key)
                values = {}
                for index in range(count):
                    name, data, kind = winreg.EnumValue(key, index)
                    values[name] = f"{kind}:{data!r}"
                registry = {"last_write": last_write, "values": values, "subkeys": subkeys}
        except FileNotFoundError:
            registry = None
    return {"save_dir": str(save_dir), "files": files, "registry_key": rf"HKCU\{key_name}", "registry": registry}


# ---- run -------------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch(rig: Rig, name: str, *, automation: bool = False, headless: bool = True,
           fresh: bool = True, extra_args: list[str] | None = None,
           extra_env: dict[str, str] | None = None, hashed_gate: bool = False) -> Instance:
    """Start one isolated instance. ``fresh`` empties its data folder first.

    ``hashed_gate`` hands the game the automation token as its SHA-256, the form a device takes
    (there the value is readable by every app); the default is the token itself, in an
    environment variable only this process's child sees.
    """
    root = rig.instances / name
    if fresh:
        shutil.rmtree(root, ignore_errors=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    log = root / "player.log"
    args = [str(rig.exe), "-logFile", str(log)]
    if headless:
        args += ["-batchmode", "-nographics"]
    else:
        args += ["-screen-fullscreen", "0", "-screen-width", "320", "-screen-height", "180", "-popupwindow"]
    args += list(extra_args or [])

    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("K2C_")}
    env.update(OFFLINE_ENV)
    env["K2C_DATA_DIR"] = str(root / "data")
    env["K2C_MUTE"] = "1"
    port = token = None
    if automation:
        port, token = free_port(), secrets.token_hex(16)
        env["K2C_AUTOMATION"] = gate_value(port, token) if hashed_gate else f"{port}:{token}"
    env.update(extra_env or {})
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" and headless else 0
    process = subprocess.Popen(args, cwd=rig.base, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    return Instance(name=name, root=root, process=process, port=port, token=token, args=args)


def run(count: int = 1, *, seconds: float = 30.0, automation: bool = False, headless: bool = True,
        rig: Rig | None = None) -> list[Instance]:
    """Start ``count`` instances, let them run ``seconds``, stop them. Returns the instances."""
    rig = rig or existing_rig()
    instances = [launch(rig, f"i{n}", automation=automation, headless=headless) for n in range(count)]
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and any(i.running() for i in instances):
        time.sleep(0.5)
    for instance in instances:
        instance.kill()
    return instances


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c rig", description="desktop test rig for the patched game")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="assemble work/rig/base")
    build.add_argument("--data", choices=["macos", "windows"], default="macos",
                       help="which of the user's data folders the rig uses (default: macos)")
    build.add_argument("--development", action="store_true", help="use Unity's development player")
    runner = sub.add_parser("run", help="start N isolated instances")
    runner.add_argument("-n", "--count", type=int, default=1)
    runner.add_argument("--seconds", type=float, default=30.0, help="how long to let them run")
    runner.add_argument("--windowed", action="store_true", help="opt-in: small visible windows instead of -batchmode -nographics (still muted)")
    runner.add_argument("--automation", action="store_true", help="enable the automation channel")
    footprint = sub.add_parser("footprint", help="print the real game's save folder and registry state (JSON)")
    footprint.add_argument("--out", type=Path, help="also write it to this file")
    args = parser.parse_args(argv)
    try:
        if args.command == "footprint":
            text = json.dumps(real_game_footprint(), indent=2)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(text, encoding="utf-8")
            print(text)
            return 0
        if args.command == "build":
            rig = build_rig(args.data, development=args.development)
            carries = (rig.data / "Plugins" / "x86_64" / "k2c_rtc.dll").is_file()
            print(f"rig ready: {rig.exe} (data: {rig.data_source}; direct connections: "
                  + ("k2c_rtc.dll included" if carries else "library not built, relay only (python -m k2c rtc build)") + ")")
            return 0
        instances = run(args.count, seconds=args.seconds, automation=args.automation, headless=not args.windowed)
    except ToolError as error:
        print(f"k2c rig: {error}", file=sys.stderr)
        return 1
    for instance in instances:
        print(f"{instance.name}: exit {instance.process.returncode}, log {instance.log}, data {instance.data_dir}")
        if instance.port:
            print(f"  automation 127.0.0.1:{instance.port}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
