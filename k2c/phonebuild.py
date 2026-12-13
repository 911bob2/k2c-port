# SPDX-License-Identifier: AGPL-3.0-or-later
"""The per-user build as separate stages, for a host that is the phone itself.

``python -m k2c build`` is one command for a PC: it finds a Steam library, a Unity editor and an
Android SDK, and runs every step in one process. A phone has none of the three. There the
patcher app fetches the game's files and Unity's parts, carries the tools itself, and wants to
show each step with its own progress, stop at any time and go on later. This module is that
build: the same steps, by the same code (the modules of the PC build are imported, not copied),
each one a command of its own.

    python -m k2c.phonebuild plan  --config <config.json>         the stages, as JSON
    python -m k2c.phonebuild stage <id> --config <config.json>    run ONE stage; exit 0 on success

Stages, in order: ``patch``, ``link-managed``, ``convert``, ``compile``, ``link-native``,
``shaders``, ``data``, ``java``, ``package``, ``sign``. (Getting the game and Unity's parts comes
before these and is the app's work.) A finished stage leaves a marker; running it again does
nothing and says so. A stage prints ``@progress <done> <total> <text>`` lines and plain log
lines on standard output.

The configuration file names everything the build is given, so nothing is searched for:

    depot, unity          the game's macOS build and Unity's parts (the editor's ``Data`` sub-paths)
    tools                 dotnet, clang, python, java (folders); optionally phonepatch, glslang,
                          sysroot, rt, java_vm
    parts                 what the patcher ships: the prebuilt mod and its plans, the port's own
                          dex, the manifest and resources, notices, the direct-path library
    work, out             folder for intermediate files, folder for the APK
    abi, dlc, relay       target ABI, owned DLC app IDs, relay address (without a key)
    release_url           optional: the release file the game's patch notice reads
    jobs, memory_mb, low_memory, generics, key
                          how to build on this device, and the signing key file
    use_anyway            optional, default false: true only when the player chose to build with a
                          game copy that did not pass the check; a copy of another game version than
                          the parts' then gives a warning instead of stopping the build

See docs/patchers/phone-patcher-build.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import secrets
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import gameversion
from . import version as versions
from .androidsdk import ToolError
from .unity import UnityEditor, data_unity_version

#: Part of every stage's marker: raise it when a change to this code makes finished stages stale.
FORMAT = 2
ABIS = {"arm64-v8a": {"triple": "aarch64-linux-android", "rt": "aarch64"},
        "x86_64": {"triple": "x86_64-linux-android", "rt": "x86_64"}}
GENERICS = {"default": None, "full": "EnableFullSharing"}
GRAPHICS = ("vulkan", "gles3")
#: With ``low_memory``: generated C++ files larger than this are compiled without optimisation
#: (only il2cpp's invoker table is; optimised it needs over 2 GiB in one compiler).
LOW_MEMORY_UNOPTIMIZED_OVER_MB = 16.0
JAVA_HEAP = "-Xmx768m"
MIN_SDK = 25
KEY_ALIAS = "k2c"
PASSWORD_VARIABLE = "K2C_KS_PASS"
#: The two tools of Unity that need a starter beside their .dll.
STARTERS = ("UnityLinker", "il2cpp")


@dataclass(frozen=True)
class Stage:
    id: str
    title: str
    weight: int                       # share of the whole build's time, for an overall progress bar
    resumable: bool                   # True: killed half-way, it goes on where it stopped
    needs: tuple[str, ...]            # stages whose output it reads


STAGES = (
    Stage("patch", "Add the mod to the game's code", 1, False, ()),
    Stage("link-managed", "Remove unused library code", 3, False, ("patch",)),
    Stage("convert", "Turn the game's code into C++", 12, False, ("link-managed",)),
    Stage("compile", "Compile for this phone", 55, True, ("convert",)),
    Stage("link-native", "Link the game's library", 3, False, ("compile",)),
    Stage("shaders", "Translate the shaders", 3, False, ()),
    Stage("data", "Convert graphics and sound", 5, False, ("link-native", "shaders")),
    Stage("java", "Build the Java side", 1, False, ()),
    Stage("package", "Pack the APK", 9, False, ("data", "java", "link-native")),
    Stage("sign", "Sign the APK", 8, False, ("package",)),
)
STAGE_BY_ID = {stage.id: stage for stage in STAGES}
#: For each stage, the stages that read its result.
DEPENDANTS = {stage.id: tuple(other.id for other in STAGES if stage.id in other.needs) for stage in STAGES}


def plan() -> list[dict]:
    """The stage list a front end shows (also ``python -m k2c.phonebuild plan``)."""
    return [{"id": s.id, "title": s.title, "weight": s.weight, "resumable": s.resumable, "needs": list(s.needs)}
            for s in STAGES]


# -- configuration -----------------------------------------------------------------------------

def _plain_address(address: str) -> bool:
    """An address the mod's stamp takes (``k2c/mod.py`` ``check_address``, ``ModValues.Checked``):
    printable ASCII without ``; % $ @ " '`` (``@`` would bake a key into the game)."""
    return all(0x21 <= ord(c) <= 0x7E and c not in ';%$@"\'' for c in address)


REQUIRED_TOOLS = ("dotnet", "clang", "python", "java")


@dataclass(frozen=True)
class Config:
    depot: Path
    unity: Path
    tools: dict
    parts: Path
    work: Path
    out: Path
    abi: str
    dlc: tuple[int, ...]
    relay: str | None
    jobs: int
    memory_mb: int
    low_memory: bool
    generics: str
    key: Path
    graphics: str = "vulkan"
    keep_intermediates: bool = True
    release_url: str | None = None
    use_anyway: bool = False

    @staticmethod
    def from_dict(raw: dict) -> "Config":
        if not isinstance(raw, dict):
            raise ToolError("the configuration must be a JSON object")
        problems = []

        def folder(name: str, source: dict = raw, label: str | None = None) -> Path:
            value = source.get(name)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"'{label or name}' is missing (a path)")
                return Path(".")
            return Path(value)

        depot, unity, parts = folder("depot"), folder("unity"), folder("parts")
        work, out, key = folder("work"), folder("out"), folder("key")
        tools_raw = raw.get("tools")
        tools: dict = {}
        if not isinstance(tools_raw, dict):
            problems.append("'tools' is missing (an object with dotnet, clang, python, java)")
        else:
            for name in REQUIRED_TOOLS:
                tools[name] = folder(name, tools_raw, f"tools.{name}")
            for name in ("phonepatch", "glslang", "sysroot", "rt"):
                if tools_raw.get(name):
                    tools[name] = Path(str(tools_raw[name]))
            vm = tools_raw.get("java_vm", ["dalvikvm"])
            if not isinstance(vm, list) or not vm or not all(isinstance(word, str) and word for word in vm):
                problems.append("'tools.java_vm' must be a list of words (the command that starts a Java program)")
                vm = ["dalvikvm"]
            tools["java_vm"] = tuple(vm)
            host = tools_raw.get("dotnet_host")
            if host is not None:
                if not isinstance(host, list) or len(host) != 1 or not isinstance(host[0], str) or not host[0]:
                    problems.append("'tools.dotnet_host' must be a list of one word: the program that starts "
                                    "a .NET tool under the tool's own name")
                else:
                    tools["dotnet_host"] = (host[0],)
        abi = raw.get("abi")
        if abi not in ABIS:
            problems.append(f"'abi' must be one of {', '.join(ABIS)}")
        dlc_raw = raw.get("dlc", [])
        if not isinstance(dlc_raw, list) or not all(isinstance(app, int) and not isinstance(app, bool) and app > 0
                                                     for app in dlc_raw):
            problems.append("'dlc' must be a list of Steam app IDs (numbers)")
            dlc_raw = []
        relay = raw.get("relay")
        if relay is not None and not (isinstance(relay, str) and relay.startswith(("ws://", "wss://"))):
            problems.append("'relay' must be a ws:// or wss:// address, or null")
        elif relay is not None and not _plain_address(relay):
            problems.append("'relay' has characters that cannot go into the build (a key is never built in: "
                            "the player types KEY@host in the game)")
        release_url = raw.get("release_url") or None
        if release_url is not None and not (isinstance(release_url, str) and release_url.startswith(("https://", "http://"))
                                            and _plain_address(release_url)):
            problems.append("'release_url' must be an https:// or http:// address without a user part, or null")
        jobs = raw.get("jobs", 1)
        if not isinstance(jobs, int) or isinstance(jobs, bool) or jobs < 1:
            problems.append("'jobs' must be a number, 1 or more")
            jobs = 1
        memory = raw.get("memory_mb")
        if not isinstance(memory, int) or isinstance(memory, bool) or memory < 512:
            problems.append("'memory_mb' must be a number of MiB, 512 or more")
            memory = 512
        generics = raw.get("generics", "default")
        if generics not in GENERICS:
            problems.append(f"'generics' must be one of {', '.join(GENERICS)}")
        graphics = raw.get("graphics", "vulkan")
        if graphics not in GRAPHICS:
            problems.append(f"'graphics' must be one of {', '.join(GRAPHICS)}")
        for name in ("low_memory", "keep_intermediates", "use_anyway"):
            if name in raw and not isinstance(raw[name], bool):
                problems.append(f"'{name}' must be true or false")
        if problems:
            raise ToolError("the configuration is not usable:\n  " + "\n  ".join(problems))
        return Config(depot, unity, tools, parts, work, out, abi, tuple(sorted(set(dlc_raw))), relay, jobs, memory,
                      bool(raw.get("low_memory", False)), generics, key, graphics,
                      bool(raw.get("keep_intermediates", True)), release_url, bool(raw.get("use_anyway", False)))

    @staticmethod
    def load(path: Path) -> "Config":
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except OSError as error:
            raise ToolError(f"the configuration {path} cannot be read: {error}") from error
        except ValueError as error:
            raise ToolError(f"the configuration {path} is not JSON: {error}") from error
        return Config.from_dict(raw)


@dataclass
class PhoneEditor(UnityEditor):
    """Unity's parts as the patcher fetched them (the editor's ``Data`` sub-paths), with the
    build tools started through a .NET host for this device instead of the desktop programs."""
    tool_dir: Path | None = None

    def deploy_tool(self, name: str) -> Path:
        tool = Path(self.tool_dir or "") / name
        if self.tool_dir is None or not tool.is_file():
            raise ToolError(f"{name} is not prepared for this device in {self.tool_dir}: run the 'link-managed' stage")
        return tool


def find_data(depot: Path) -> Path:
    """The player's data folder inside the game's macOS build."""
    depot = Path(depot)
    candidates = [depot, depot / "Contents" / "Resources" / "Data", depot / "Resources" / "Data", depot / "Data"]
    if depot.is_dir():
        candidates += sorted(depot.glob("*.app/Contents/Resources/Data"))
        candidates += sorted(depot.glob("*/*.app/Contents/Resources/Data"))
    for candidate in candidates:
        if (candidate / "globalgamemanagers").is_file() and (candidate / "Managed").is_dir():
            return candidate
    raise ToolError(f"the game's macOS build was not found in {depot} (no .../Contents/Resources/Data with "
                    "globalgamemanagers and Managed)")


def game_version(data: Path) -> str | None:
    """The game's version (``Data`` is at ``<app>/Contents/Resources/Data``): the constant in the
    game's assembly, else what the app's Info.plist says (:mod:`k2c.gameversion`)."""
    return gameversion.of_data(Path(data))


def parts_game_version(parts: Path) -> str | None:
    """The game version the parts were made for: the one in the record beside their shell
    (``k2c/version.py`` ``SHELL_RECORD``). A list of expected files in the parts (the PC patcher's
    ``game-<version>.json``) must include that version. None: the record names no version."""
    path = Path(parts) / versions.SHELL_RECORD
    if not path.is_file():
        raise ToolError(f"the parts carry no {versions.SHELL_RECORD}: they are not parts of patch "
                        f"{versions.PATCH_VERSION}")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ToolError(f"{path} is not JSON: {error}") from error
    game = record.get("game_version") if isinstance(record, dict) else None
    game = game if isinstance(game, str) and game and game != "unknown" else None
    listed = []
    for item in sorted(Path(parts).glob("game-*.json")):
        try:
            listed.append(json.loads(item.read_text(encoding="utf-8")).get("game_version"))
        except (OSError, ValueError, AttributeError) as error:
            raise ToolError(f"{item} is not a list of expected files: {error}") from error
    if game and listed and game not in listed:
        raise ToolError(f"the parts do not agree on the game version: the shell was made for {game}, the list of "
                        f"expected files names {', '.join(str(item) for item in listed)}")
    return game


# -- measuring a stage -------------------------------------------------------------------------

class TreeSampler(threading.Thread):
    """Samples this process and everything it started: the most memory in use at once, the
    largest single process, and the least free storage. Linux and Android only (``/proc``)."""

    def __init__(self, storage: Path, interval: float = 0.5):
        super().__init__(daemon=True)
        self.storage, self.interval = storage, interval
        self.peak_tree_kb = self.peak_single_kb = 0
        self.min_free: int | None = None
        self._halt = threading.Event()
        self._page_kb = (os.sysconf("SC_PAGE_SIZE") // 1024) if hasattr(os, "sysconf") else 4

    def sample(self) -> None:
        try:
            free = shutil.disk_usage(self.storage).free
            self.min_free = free if self.min_free is None else min(self.min_free, free)
        except OSError:
            pass
        if not os.path.isdir("/proc/self"):
            return
        parents: dict[int, int] = {}
        memory: dict[int, int] = {}
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", "rb") as handle:
                    fields = handle.read().rsplit(b")", 1)[1].split()
                parents[int(name)] = int(fields[1])
                memory[int(name)] = int(fields[21]) * self._page_kb
            except (OSError, ValueError, IndexError):
                continue
        children: dict[int, list[int]] = {}
        for pid, parent in parents.items():
            children.setdefault(parent, []).append(pid)
        total, largest, frontier, seen = 0, 0, [os.getpid()], set()
        while frontier:
            pid = frontier.pop()
            if pid in seen:
                continue
            seen.add(pid)
            total += memory.get(pid, 0)
            largest = max(largest, memory.get(pid, 0))
            frontier += children.get(pid, [])
        self.peak_tree_kb = max(self.peak_tree_kb, total)
        self.peak_single_kb = max(self.peak_single_kb, largest)

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            self.sample()

    def finish(self) -> None:
        self._halt.set()
        self.sample()


def tree_bytes(paths: list[Path]) -> int:
    """Bytes in files under ``paths``; a link counts as a link, not as what it points to."""
    total = 0
    for root in paths:
        root = Path(root)
        if root.is_symlink() or root.is_file():
            total += root.lstat().st_size
        elif root.is_dir():
            for folder, _, files in os.walk(root):
                for name in files:
                    try:
                        total += os.lstat(os.path.join(folder, name)).st_size
                    except OSError:
                        pass
    return total


def _stamp(*paths: Path) -> list:
    """Name, size and time of files (a folder: of the files directly in it): cheap identity of an input."""
    out = []
    for path in paths:
        path = Path(path)
        entries = sorted(path.iterdir()) if path.is_dir() else [path]
        for entry in entries:
            if entry.is_file():
                stat = entry.stat()
                out.append([entry.name, stat.st_size, stat.st_mtime_ns])
            elif not entry.exists():
                out.append([entry.name, None, None])
    return out


# -- the build ---------------------------------------------------------------------------------

@dataclass
class Build:
    """One configuration and the paths every stage agrees on."""
    config: Config
    say: object = print
    _data: Path | None = None
    _version: str | None = None
    _copy_check: str | None = None
    markers: dict = field(default_factory=dict)

    # paths
    @property
    def data(self) -> Path:
        if self._data is None:
            self._data = find_data(self.config.depot)
        return self._data

    @property
    def unity_version(self) -> str:
        if self._version is None:
            self._version = data_unity_version(self.data)
        return self._version

    def copy_check(self) -> str:
        """The copy's game version against the version the parts were made for
        (``versions.check_copy_version``): ``"ok"``, or ``"bypassed"`` when they differ and the
        configuration says ``use_anyway`` (a warning line says so). Without it a copy of another
        or an unknown version stops the build with what to do."""
        if self._copy_check is None:
            copy, parts = game_version(self.data), parts_game_version(self.config.parts)
            problems, notes = versions.check_copy_version(copy, parts, self.config.use_anyway)
            if problems:
                raise ToolError(problems[0])
            for note in notes:
                self.say(note)
            self._copy_check = "bypassed" if notes else "ok"
        return self._copy_check

    @property
    def il2cpp_work(self) -> Path:
        return self.config.work / "il2cpp-work"

    @property
    def il2cpp_out(self) -> Path:
        return self.config.work / "il2cpp"

    @property
    def library(self) -> Path:
        return self.il2cpp_out / "lib" / self.config.abi / "libil2cpp.so"

    @property
    def unsigned(self) -> Path:
        return self.config.work / "unsigned.apk"

    @property
    def apk(self) -> Path:
        from .build import PORT_VERSION
        return self.config.out / f"k2c-port-{game_version(self.data) or 'unknown'}-{PORT_VERSION}-{self.config.abi}.apk"

    def log(self, name: str) -> Path:
        path = self.config.work / "logs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def tool(self, name: str) -> Path:
        tools = self.config.tools
        if name in tools:
            return Path(tools[name])
        defaults = {"phonepatch": Path(tools["dotnet"]) / "phonepatch", "sysroot": Path(tools["clang"]) / "sysroot",
                    "rt": Path(tools["clang"]) / "rt"}
        if name in defaults:
            return defaults[name]
        raise ToolError(f"the configuration names no '{name}' tool")

    # the .NET tools
    @property
    def dotnet_dir(self) -> Path:
        """Where Unity's managed tools sit with a .NET runtime for this device: the configured
        folder when it is such a layout already, else a layout this build makes in its work folder."""
        configured = Path(self.config.tools["dotnet"])
        if (configured / "il2cpp.dll").is_file():
            return configured
        # Unity's tools find the rest of their install (link descriptions, type lists) by walking
        # up from their own folder to the one that holds "il2cpp_root": the layout keeps that shape.
        return self.config.work / "il2cpp-tools" / "build" / "deploy"

    @property
    def editor(self) -> PhoneEditor:
        return PhoneEditor(self.unity_version, self.config.unity, self.dotnet_dir)

    def prepare_dotnet(self) -> Path:
        """Merge Unity's tool folder with the device's .NET runtime (docs/patchers/phone-patcher-tools.md)."""
        from . import phonetools
        target = self.dotnet_dir
        configured = Path(self.config.tools["dotnet"])
        if target == configured:
            return target
        deploy = self.config.unity / "il2cpp" / "build" / "deploy"
        runtime, host = configured / "runtime", configured / "host"
        for required in (deploy / "il2cpp.dll", runtime / "runtimes", host / "runtimes"):
            if not required.exists():
                raise ToolError(f"{required} is missing: the .NET tools cannot be prepared")
        starter = self.config.tools.get("dotnet_host")
        key = hashlib.sha256(json.dumps([_stamp(deploy), str(runtime), str(host), starter]).encode()).hexdigest()
        stamp = target / "k2c-layout.json"
        if stamp.is_file() and json.loads(stamp.read_text(encoding="utf-8")).get("key") == key:
            if starter:
                self._link_starters(target, starter[0])     # the program's place moves when the app is updated
            return target
        try:
            # With the app's own starter no program is written into the work folder at all.
            counts = phonetools.dotnet_layout(deploy, runtime, host, target, [] if starter else list(STARTERS))
        except SystemExit as error:
            raise ToolError(f"preparing the .NET tools failed: {error}") from error
        # The rest of Unity's il2cpp folder, by link, beside the "build" folder the layout is in.
        for entry in sorted((self.config.unity / "il2cpp").iterdir()):
            if entry.name != "build":
                _link_or_copy(entry, target.parent.parent / entry.name)
        if starter:
            self._link_starters(target, starter[0])
        else:
            for name in STARTERS:
                os.chmod(target / name, 0o755)
        stamp.write_text(json.dumps({"key": key, "counts": counts}), encoding="utf-8")
        self.say(f"dotnet: {counts['unity']} of Unity's files, {counts['framework']} framework assemblies, "
                 f"{counts['native']} runtime files in {target}")
        return target

    @staticmethod
    def _link_starters(target: Path, host: str) -> None:
        """Inside an app a program cannot be started from the work folder, so the two tools get
        links to the app's own .NET starter (in its native library directory) instead of starter
        programs. Started under the name ``<folder>/UnityLinker`` it runs
        ``<folder>/UnityLinker.dll``, as Microsoft's starter would."""
        for name in STARTERS:
            link = target / name
            if link.is_symlink() and os.readlink(link) == host:
                continue
            if link.is_symlink() or link.exists():
                link.unlink()
            os.symlink(host, link)

    # environments of the tools
    def scratch(self) -> tuple[Path, Path]:
        home, tmp = self.config.work / "home", self.config.work / "tmp"
        home.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)
        return home, tmp

    def plain_env(self) -> dict:
        """For tools that bring everything along (the patch tool, Java programs): no library path
        of ours, which would put this Python's or the compiler's libraries in front of the system's."""
        home, tmp = self.scratch()
        env = {key: value for key, value in os.environ.items()
               if key not in ("LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH", "PYTHONPYCACHEPREFIX")}
        env.update(HOME=str(home), TMPDIR=str(tmp))
        return env

    def native_env(self) -> dict:
        """For Unity's .NET tools (they need a real OpenSSL) and the compiler: the toolchain's libraries."""
        env = self.plain_env()
        env["LD_LIBRARY_PATH"] = str(Path(self.config.tools["clang"]) / "lib")
        return env

    def java(self, jar: str, main_class: str, arguments: list, log: Path, what: str, env: dict | None = None):
        tool = Path(self.config.tools["java"]) / jar
        if not tool.is_file():
            raise ToolError(f"{tool} is missing")
        env = dict(env or self.plain_env())
        if Path(self.config.tools["java_vm"][0]).name == "dalvikvm":
            # Android's runtime wants a writable data folder with a dalvik-cache in it; an app has
            # none at the default place.
            cache = self.config.work / "art" / "dalvik-cache"
            cache.mkdir(parents=True, exist_ok=True)
            env["ANDROID_DATA"] = str(cache.parent)
        return run_tool([*self.config.tools["java_vm"], JAVA_HEAP, "-cp", tool, main_class, *arguments], log, what,
                        env, cwd=self.config.work)

    def toolchain(self):
        """The device's clang as ``nativebuild`` wants it, with a resource folder made for it."""
        from . import nativebuild
        clang_root = Path(self.config.tools["clang"])
        clang = clang_root / "bin" / "clang++"
        sysroot, rt = self.tool("sysroot"), self.tool("rt") / ABIS[self.config.abi]["rt"]
        builtins = rt / f"libclang_rt.builtins-{ABIS[self.config.abi]['rt']}-android.a"
        for required in (clang, sysroot / "usr" / "include", builtins):
            if not required.exists():
                raise ToolError(f"{required} is missing from the compiler the configuration names")
        versions = sorted((p for p in (clang_root / "lib" / "clang").iterdir()
                           if p.is_dir() and not p.is_symlink() and (p / "include").is_dir()), key=lambda p: p.name)
        if not versions:
            raise ToolError(f"clang's own headers were not found under {clang_root / 'lib' / 'clang'}")
        # clang looks for the compiler runtime in its resource folder; an NDK's is elsewhere.
        resource = self.config.work / "clang-resource"
        (resource / "lib" / "linux").mkdir(parents=True, exist_ok=True)
        _link_or_copy(versions[-1] / "include", resource / "include")
        _link_or_copy(builtins, resource / "lib" / "linux" / builtins.name)
        runtime = sysroot / "usr" / "lib" / ABIS[self.config.abi]["triple"]
        for required in (runtime / "libc++_static.a", runtime / "libc++abi.a", rt / "libunwind.a"):
            if not required.is_file():
                raise ToolError(f"{required} is missing from the compiler the configuration names")
        # The C++ runtime by path, and only the unwinder's folder to search: see static_cxx_runtime.
        return nativebuild.Toolchain(clang, sysroot, "lld", (f"-resource-dir={resource.as_posix()}",), (),
                                     nativebuild.static_cxx_runtime(runtime), (f"-L{rt.as_posix()}",))

    # markers
    def marker_path(self, stage_id: str) -> Path:
        return self.config.work / "stages" / f"{stage_id}.json"

    def marker(self, stage_id: str) -> dict | None:
        if stage_id not in self.markers:
            path = self.marker_path(stage_id)
            try:
                self.markers[stage_id] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
            except (OSError, ValueError):
                self.markers[stage_id] = None
        return self.markers[stage_id]

    def key(self, stage_id: str) -> str:
        """What a stage's result depends on: its own settings and the results it reads."""
        stage = STAGE_BY_ID[stage_id]
        upstream = [(self.marker(need) or {}).get("key") for need in stage.needs]
        own = _STAGE_INPUTS[stage_id](self)
        return hashlib.sha256(json.dumps([FORMAT, stage_id, own, upstream], default=str).encode()).hexdigest()

    def done(self, stage_id: str) -> bool:
        """Finished with these inputs: the marker matches, every stage it reads is done, and its
        output is there (or was deleted on purpose to save storage)."""
        stage = STAGE_BY_ID[stage_id]
        if not all(self.done(need) for need in stage.needs):
            return False
        marker = self.marker(stage_id)
        if not marker or marker.get("key") != self.key(stage_id):
            return False
        return bool(marker.get("released")) or all(Path(path).exists() for path in marker.get("outputs", []))

    def usable(self, stage_id: str) -> bool:
        marker = self.marker(stage_id)
        return self.done(stage_id) and not marker.get("released") \
            and all(Path(path).exists() for path in marker.get("outputs", []))

    def must_run(self, stage_id: str) -> bool:
        """False when asking for this stage is a no-op. A finished stage whose output was deleted
        to save storage stays finished only while everything that reads it is finished too."""
        if not self.done(stage_id):
            return True
        if self.usable(stage_id):
            return False
        return any(self.must_run(other) for other in DEPENDANTS[stage_id])

    def release(self, stage_id: str, paths: list[Path]) -> None:
        """Delete a finished stage's output that nothing later reads, and say so in its marker."""
        marker = self.marker(stage_id)
        if marker is None:
            return
        for path in paths:
            if Path(path).is_dir() and not Path(path).is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                Path(path).unlink(missing_ok=True)
        marker["released"] = True
        _write_json(self.marker_path(stage_id), marker)


def _link_or_copy(source: Path, target: Path) -> None:
    if target.is_symlink() or target.exists():
        if target.is_symlink() and os.readlink(target) == str(source):
            return
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()
    try:
        os.symlink(source, target)
    except OSError:
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copyfile(source, target)


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def progress(done: int, total: int, text: str) -> None:
    print(f"@progress {int(done)} {int(total)} {' '.join(str(text).split())}", flush=True)


def run_tool(command: list, log: Path, what: str, env: dict | None = None, cwd: Path | None = None):
    """Run a tool to its end with its output in ``log``; ToolError with the log's tail when it fails."""
    from . import nativebuild
    measured = nativebuild.run_measured([str(word) for word in command], log, cwd=cwd, env=env,
                                        crash_tries=nativebuild.CRASH_TRIES)
    if measured.returncode != 0:
        tail = "\n".join(Path(log).read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
        raise ToolError(f"{what} failed with exit code {measured.returncode} (log: {log}):\n{tail}")
    return measured


# -- the stages --------------------------------------------------------------------------------
# Each returns the paths it wrote (its output: what "done" checks and what "bytes written" counts).

def _patch(build: Build) -> list[Path]:
    config = build.config
    managed = build.data / "Managed"
    mod_dir = config.parts / "mod"
    plans = [mod_dir / "plan.json"] + sorted((mod_dir / "plan.d").glob("*.json"))
    for required in (mod_dir / "K2C.Mod.dll", plans[0], build.tool("phonepatch") / "k2c-phonepatch"):
        if not required.is_file():
            raise ToolError(f"{required} is missing")
    out = config.work / "patched"
    shutil.rmtree(out, ignore_errors=True)
    command = [build.tool("phonepatch") / "k2c-phonepatch", "patch", "--managed", managed,
               "--engine", build.editor.android_engine_assemblies, "--mod", mod_dir / "K2C.Mod.dll"]
    for item in plans:
        command += ["--plan", item]
    command += ["--out", out, "--work", config.work / "patch-work",
                "--owned-dlc", "+".join(str(app) for app in config.dlc) or "+"]
    if config.relay:
        command += ["--relay", config.relay]
    version = game_version(build.data)
    if version:
        command += ["--game-version", version]
    if config.release_url:
        command += ["--release-url", config.release_url]
    # The patch this build's Python belongs to and the co-op protocol of its mod (k2c/version.py):
    # the stamp tool refuses a protocol other than the one the prebuilt mod was compiled with.
    command += ["--patch-version", versions.PATCH_VERSION, "--protocol", str(versions.PROTOCOL_VERSION)]
    run_tool(command, build.log("patch.log"), "patching the game's code", build.plain_env(), cwd=config.work)
    shutil.rmtree(config.work / "patch-work", ignore_errors=True)
    # As on a PC, only what the patcher changed (and the mod) replaces the game's own files.
    changed = sorted(path.name for path in out.glob("*.dll")
                     if not (managed / path.name).is_file()
                     or (managed / path.name).read_bytes() != path.read_bytes())
    if "K2C.Mod.dll" not in changed:
        raise ToolError(f"the patch tool wrote no K2C.Mod.dll into {out}")
    summary = config.work / "patched.json"
    _write_json(summary, {"changed": changed, "owned_dlc": list(config.dlc), "relay": config.relay,
                          "game_version": version, "copy_check": build.copy_check(), "release_url": config.release_url,
                          "patch_version": versions.PATCH_VERSION, "protocol": versions.PROTOCOL_VERSION,
                          "plans": [item.name for item in plans]})
    build.say(f"patch: {', '.join(changed)}; owned DLC {list(config.dlc) or 'none'}")
    return [out, summary]


def _link_managed(build: Build) -> list[Path]:
    from . import il2cpp
    config = build.config
    tool_dir = build.prepare_dotnet()
    changed = json.loads((config.work / "patched.json").read_text(encoding="utf-8"))["changed"]
    overrides = {name: config.work / "patched" / name for name in changed}
    work = build.il2cpp_work
    work.mkdir(parents=True, exist_ok=True)
    staged = il2cpp.stage(build.data / "Managed", il2cpp.listed_assemblies(build.data), build.editor,
                          work / "staged", overrides)
    build.say(f"link-managed: staged {len(staged.game)} game, {len(staged.engine)} engine, "
              f"{len(staged.class_libraries)} class library assemblies; skipped {len(staged.skipped)}")
    # il2cpp.link starts the tool with this process's environment.
    os.environ.update(build.native_env())
    os.chdir(config.work)     # the .NET host must not be started from its own folder
    seconds = il2cpp.link(build.editor, staged, work / "linked", work / "unitylinker.log", config.abi)
    linked = sorted(path.name for path in (work / "linked").glob("*.dll"))
    missing = sorted(set(staged.roots) - set(linked))
    if missing:
        raise ToolError(f"UnityLinker dropped assemblies that must be kept: {', '.join(missing)}")
    shutil.rmtree(work / "staged", ignore_errors=True)      # read once; the linked set is what goes on
    summary = work / "linked.json"
    _write_json(summary, {"assemblies": linked, "roots": staged.roots, "skipped": staged.skipped,
                          "seconds": round(seconds, 1)})
    build.say(f"link-managed: UnityLinker kept {len(linked)} assemblies in {seconds:.0f} s")
    return [work / "linked", summary, tool_dir]


def _convert(build: Build) -> list[Path]:
    from . import il2cpp, nativebuild
    config = build.config
    work = build.il2cpp_work
    option = GENERICS[config.generics]
    extra = [f"--generics-option={option}"] if option else []
    nativebuild._fresh_cpp_folder(work, f"{config.abi};{extra}")
    shutil.rmtree(work / "cpp", ignore_errors=True)     # a conversion that was cut off leaves half a folder
    shutil.rmtree(work / "data", ignore_errors=True)
    halt = threading.Event()

    def heartbeat() -> None:
        started = time.monotonic()
        while not halt.wait(15):
            try:
                count = sum(1 for _ in (work / "cpp").iterdir())
            except OSError:
                count = 0
            build.say(f"convert: {count} files written after {time.monotonic() - started:.0f} s")

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        os.chdir(config.work)
        measured = nativebuild.convert(build.editor, work / "linked", work, config.abi, config.jobs,
                                       il2cpp.incremental_gc_slice(build.data), extra, build.native_env(),
                                       named_assemblies=True)
    finally:
        halt.set()
    metadata = work / "data" / "Metadata" / "global-metadata.dat"
    if not metadata.is_file():
        raise ToolError(f"il2cpp reported success but {metadata} is missing")
    files = sum(1 for _ in (work / "cpp").iterdir())
    build.say(f"convert: {files} files of C++ in {measured.seconds:.0f} s"
              + (f", generics {option}" if option else ""))
    return [work / "cpp", work / "data"]


def _native(build: Build, steps: tuple[str, ...]) -> dict:
    from . import nativebuild
    config = build.config
    os.environ.update(build.native_env())
    os.chdir(config.work)
    low = config.low_memory
    return nativebuild.build(
        build.il2cpp_work / "cpp", build.editor.il2cpp_root, build.library, build.il2cpp_work / "native",
        build.toolchain(), [build.editor.android_static_libs(config.abi) / "baselib.a"], config.abi, config.jobs,
        link_threads=1 if low else None, memory_budget_mb=float(config.memory_mb),
        report=build.il2cpp_work / f"native-{'-'.join(steps)}.json", say=build.say,
        unoptimized_over_mb=LOW_MEMORY_UNOPTIMIZED_OVER_MB if low else None, steps=steps)


def _compile(build: Build) -> list[Path]:
    report = _native(build, ("compile",))
    build.say(f"compile: {report['compiled']} of {report['files']} files compiled, "
              f"largest compiler {report['compile_peak_bytes'] / 2**20:.0f} MiB")
    return [build.il2cpp_work / "native" / "obj"]


def _link_native(build: Build) -> list[Path]:
    from . import il2cpp
    from .elf import Elf
    config = build.config
    _native(build, ("link",))
    # A library with the C library built in links without an error and cannot be loaded.
    needed = Elf.read(build.library).needed
    missing = sorted({"libc.so", "libm.so", "libdl.so", "liblog.so"} - set(needed))
    if missing:
        build.library.unlink()
        (build.il2cpp_work / "native" / "link.json").unlink(missing_ok=True)
        raise ToolError(f"libil2cpp.so was linked without {', '.join(missing)} as shared libraries (it names "
                        f"{', '.join(needed) or 'none'}): the toolchain's library folders are wrong")
    work = build.il2cpp_work
    metadata = work / "data" / "Metadata" / "global-metadata.dat"
    managed_out = build.il2cpp_out / "Data" / "Managed"
    shutil.rmtree(managed_out, ignore_errors=True)
    shutil.copytree(work / "data", managed_out)
    linked = json.loads((work / "linked.json").read_text(encoding="utf-8"))
    summary = {"unity": build.unity_version, "abi": config.abi, "profile": il2cpp.PROFILE, "driver": "own",
               "generics": config.generics, "assemblies": linked["assemblies"], "roots": linked["roots"],
               "skipped": linked["skipped"], "metadata_version": il2cpp.metadata_version(metadata),
               "libil2cpp_bytes": build.library.stat().st_size, "metadata_bytes": metadata.stat().st_size}
    _write_json(build.il2cpp_out / "il2cpp.json", summary)
    build.say(f"link-native: libil2cpp.so {summary['libil2cpp_bytes'] / 2**20:.1f} MiB, "
              f"metadata v{summary['metadata_version']}")
    if not config.keep_intermediates:
        build.release("convert", [work / "cpp", work / "data"])
        build.release("compile", [work / "native" / "obj"])
    return [build.library, managed_out, build.il2cpp_out / "il2cpp.json"]


def _shaders(build: Build) -> list[Path]:
    from . import shaders
    config = build.config
    compiler = None
    if config.graphics == "vulkan":
        if "glslang" not in config.tools or not Path(config.tools["glslang"]).is_file():
            raise ToolError("graphics 'vulkan' needs tools.glslang (a glslangValidator for this device); "
                            "'gles3' builds without it")
        compiler = Path(config.tools["glslang"])
        os.environ.update({key: value for key, value in build.plain_env().items() if key in ("HOME", "TMPDIR")})
    replacements, report = shaders.convert_data(build.data, vulkan_compiler=compiler)
    out = config.work / "shaders"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "replacements.pickle", "wb") as handle:
        pickle.dump(replacements, handle)
    (out / "shaders.txt").write_text(report.summary() + "\n", encoding="utf-8")
    build.say("shaders: " + "; ".join(report.summary().splitlines()[:2]))
    for failed in report.failed:
        build.say(f"  no programs for {failed.name} (it needs features OpenGL ES 3.0 does not have)")
    return [out]


def _place_by_link(source: Path, target: Path, result) -> None:
    """In place of ``androiddata._place``: the files that go into the APK unchanged (texture and
    audio payloads, 2.6 GB) are not copied. A phone's storage refuses hard links, so the output
    names them by symbolic link; the packer reads through it. A copy is the last resort."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    try:
        os.symlink(os.path.abspath(source), target)
        result.linked += 1
    except OSError:
        shutil.copyfile(source, target)
        result.copied += 1


def _data(build: Build) -> list[Path]:
    from . import androiddata
    config = build.config
    with open(config.work / "shaders" / "replacements.pickle", "rb") as handle:
        replacements = pickle.load(handle)
    androiddata._place = _place_by_link
    out = config.work / "android"
    converted = androiddata.convert(build.data, build.il2cpp_out, build.editor, out, config.graphics, replacements)
    for note in converted.notes:
        build.say(f"  {note}")
    summary = config.work / "android.json"
    _write_json(summary, {"data": str(converted.data), "streaming": str(converted.streaming) if converted.streaming
                          else None, "retargeted": len(converted.retargeted), "linked": converted.linked,
                          "copied": converted.copied, "notes": converted.notes})
    build.say(f"data: {len(converted.retargeted)} files rewritten, {converted.linked} taken by link, "
              f"{converted.copied} copied")
    return [out, summary]


def _java(build: Build) -> list[Path]:
    config = build.config
    editor = build.editor
    classes_jar = editor.android_classes_jar()
    activity = editor.android_player / "Source" / "com" / "unity3d" / "player" / "UnityPlayerActivity.java"
    android_jar = Path(config.tools["java"]) / "android.jar"
    own_dex = config.parts / "java" / "own.dex"
    for required in (classes_jar, activity, android_jar, own_dex):
        if not required.is_file():
            raise ToolError(f"{required} is missing")
    work = config.work / "java"
    shutil.rmtree(work, ignore_errors=True)
    (work / "classes").mkdir(parents=True)
    (work / "dex").mkdir()
    # Unity's activity ships as source and may not be passed on compiled: it is compiled here.
    build.java("ecj.jar", "org.eclipse.jdt.internal.compiler.batch.Main",
               ["-source", "1.8", "-target", "1.8", "-encoding", "UTF-8", "-nowarn", "-proc:none",
                "-bootclasspath", android_jar, "-classpath", classes_jar, "-d", work / "classes", activity],
               build.log("java-compile.log"), "compiling Unity's activity")
    compiled = sorted(str(path) for path in (work / "classes").rglob("*.class"))
    if not compiled:
        raise ToolError(f"the Java compiler wrote no class into {work / 'classes'}")
    progress(1, 2, "compiled")
    build.java("d8.jar", "com.android.tools.r8.D8",
               ["--release", "--min-api", str(MIN_SDK), "--lib", android_jar, "--output", work / "dex",
                classes_jar, *compiled, own_dex],
               build.log("java-dex.log"), "converting the Java classes to dex")
    dex = work / "dex" / "classes.dex"
    if not dex.is_file():
        raise ToolError(f"d8 produced no classes.dex in {dex.parent}")
    if (work / "dex" / "classes2.dex").exists():
        raise ToolError("d8 produced more than one dex file; the packer expects a single one")
    progress(2, 2, "classes.dex")
    build.say(f"java: classes.dex {dex.stat().st_size} bytes")
    return [dex]


def _package(build: Build) -> list[Path]:
    from . import package as packer
    from .zipwriter import ApkZipWriter
    config = build.config
    editor = build.editor
    converted = json.loads((config.work / "android.json").read_text(encoding="utf-8"))
    data, streaming = Path(converted["data"]), Path(converted["streaming"]) if converted["streaming"] else None
    shell = config.parts / "shell.apk"
    dex = config.work / "java" / "dex" / "classes.dex"
    libraries = [editor.android_libs(config.abi) / "libmain.so", editor.android_libs(config.abi) / "libunity.so",
                 build.library]
    rtc = config.parts / "lib" / config.abi / "libk2c_rtc.so"
    if rtc.is_file():
        libraries.append(rtc)
    build.say("package: direct connections: " + (f"libk2c_rtc.so included ({rtc.stat().st_size} bytes)"
                                                 if rtc.is_file() else "no libk2c_rtc.so for this ABI in the parts; "
                                                 "the game plays over the relay only"))
    for required in (shell, dex, *libraries):
        if not required.is_file():
            raise ToolError(f"{required} is missing")
    names = shell_versions(config.parts, game_version(build.data), build.say, config.use_anyway)
    extra_root = config.parts / "apk"
    extra = {path.relative_to(extra_root).as_posix(): path.read_bytes()
             for path in sorted(extra_root.rglob("*")) if path.is_file()} if extra_root.is_dir() else {}
    total = len(libraries) + sum(1 for root in (data, streaming) if root for path in root.rglob("*") if path.is_file())
    counted = [0]

    class Reporting(ApkZipWriter):
        def add_file(self, source, name, compress=False, alignment=4):
            super().add_file(source, name, compress=compress, alignment=alignment)
            if name != "classes.dex":
                counted[0] += 1
                progress(counted[0], total, name.rsplit("/", 1)[-1])

    build.unsigned.unlink(missing_ok=True)
    partial = build.unsigned.with_name(build.unsigned.name + ".part")
    packer.ApkZipWriter = Reporting
    try:
        packed = packer.assemble(partial, shell, dex, {config.abi: libraries}, data, streaming, extra)
    finally:
        packer.ApkZipWriter = ApkZipWriter
    os.replace(partial, build.unsigned)
    _write_json(config.work / "package.json", {"entries": packed["entries"], "bytes": packed["bytes"],
                                               "rtc": rtc.is_file(), "notices": sorted(extra), **names})
    build.say(f"package: {packed['entries']} entries, {packed['bytes'] / 2**30:.2f} GiB")
    if not config.keep_intermediates:
        build.release("data", [config.work / "android"])
    return [build.unsigned, config.work / "package.json"]


def shell_versions(parts: Path, game: str | None, say=print, use_anyway: bool = False) -> dict:
    """The Android version name and code the game gets, from the record beside the parts' shell
    (``k2c/version.py`` ``SHELL_RECORD``; the shell is linked on a PC with ``GAME-PATCH`` and the
    patch's version code). Parts without the record, or with a shell of another patch or protocol
    than this build's Python, stop the build: the parts and the scripts would not be one patch.
    A shell made for another game version than ``game`` (the copy's) stops it too, unless
    ``use_anyway``: then it is a warning, and the app keeps the shell's name."""
    path = Path(parts) / versions.SHELL_RECORD
    if not path.is_file():
        raise ToolError(f"the parts carry no {versions.SHELL_RECORD}: they are not parts of patch "
                        f"{versions.PATCH_VERSION}")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ToolError(f"{path} is not JSON: {error}") from error
    own, _ = versions.check_shell_record(record, game, copy=False)
    if own:
        raise ToolError("the parts do not belong to this patch: " + "; ".join(own))
    problems, notes = versions.check_shell_record(record, game, use_anyway=use_anyway)
    if problems:
        raise ToolError(problems[0])
    for note in notes:
        say(f"package: {note}")
    say(f"package: version {record['version_name']} (code {record['version_code']})")
    return {"version_name": record["version_name"], "version_code": record["version_code"]}


def key_password(config: Config, create: bool = False) -> str:
    """The key file's password: from the environment, else from the ``.pass`` file beside the key
    (made with the key, readable by its owner only), as the PC build keeps its key."""
    if os.environ.get(PASSWORD_VARIABLE):
        return os.environ[PASSWORD_VARIABLE]
    secret = config.key.with_suffix(".pass")
    if secret.is_file():
        return secret.read_text(encoding="ascii").strip()
    if not create:
        raise ToolError(f"the signing key {config.key} has no password: set {PASSWORD_VARIABLE} or put it in {secret}")
    password = secrets.token_hex(16)
    secret.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(password + "\n")
    return password


def _jar_has_class(jar: Path, name: str) -> bool:
    """Whether a jar of dex files (or class files) holds the class ``a/b/C``. A jar that is not
    there counts as having it: the step that runs it names the missing file."""
    import zipfile
    if not jar.is_file():
        return True
    needle = f"L{name};".encode()
    with zipfile.ZipFile(jar) as archive:
        return any(entry == name + ".class" or (entry.endswith(".dex") and needle in archive.read(entry))
                   for entry in archive.namelist())


def _sign(build: Build) -> list[Path]:
    from .package import NATIVE_ALIGNMENT
    from .zipwriter import check_alignment
    config = build.config
    if not config.key.is_file():
        # A signing key is made once and never replaced: an APK signed with another key does not
        # install over this one.
        password = key_password(config, create=True)
        config.key.parent.mkdir(parents=True, exist_ok=True)
        # The password goes to the key maker in its environment, never on its command line
        # (which every process of the same user can read while it runs).
        key_env = build.plain_env()
        key_env[PASSWORD_VARIABLE] = password
        if _jar_has_class(Path(config.tools["java"]) / "keygen.jar", "org/k2c/phone/KeyGenEnv"):
            build.java("keygen.jar", "org.k2c.phone.KeyGenEnv", ["new", config.key], build.log("keygen.log"),
                       "making the signing key", key_env)
        else:
            # A key maker built before that entry point existed knows only the earlier one, which
            # takes the password as an argument. Both stay usable; the tools should be rebuilt.
            build.say("sign: this keygen.jar is an older one without KeyGenEnv: its earlier entry point is used, "
                      "which takes the password as an argument. Rebuild the Java tools (k2c.phonetools).")
            build.java("keygen.jar", "org.k2c.phone.KeyGen", ["new", config.key, password], build.log("keygen.log"),
                       "making the signing key", key_env)
        os.chmod(config.key, 0o600)
        build.say(f"sign: made a new signing key, {config.key} (keep it: updates must be signed with it)")
    password = key_password(config)
    progress(1, 4, "key ready")
    apk = build.apk
    apk.parent.mkdir(parents=True, exist_ok=True)
    apk.unlink(missing_ok=True)
    env = build.plain_env()
    env[PASSWORD_VARIABLE] = password
    build.java("apksigner.jar", "com.android.apksigner.ApkSignerTool",
               ["sign", "--ks", config.key, "--ks-type", "PKCS12", "--ks-key-alias", KEY_ALIAS,
                "--ks-pass", f"env:{PASSWORD_VARIABLE}", "--key-pass", f"env:{PASSWORD_VARIABLE}",
                "--v1-signing-enabled", "false", "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
                "--v4-signing-enabled", "false", "--alignment-preserved", "true", "--out", apk, build.unsigned],
               build.log("sign.log"), "signing the APK", env)
    Path(str(apk) + ".idsig").unlink(missing_ok=True)
    progress(2, 4, "signed")
    build.unsigned.unlink(missing_ok=True)       # the signed copy is the product; the other 3 GB can go
    problems = check_alignment(apk, NATIVE_ALIGNMENT)
    if problems:
        raise ToolError("APK entries are not aligned: " + "; ".join(problems[:5]))
    progress(3, 4, "alignment checked")
    verify_log = build.log("verify.log")
    build.java("apksigner.jar", "com.android.apksigner.ApkSignerTool", ["verify", "--verbose", "--print-certs", apk],
               verify_log, "verifying the APK's signature")
    schemes = [line.strip() for line in verify_log.read_text(encoding="utf-8", errors="replace").splitlines()
               if "scheme" in line and line.strip().endswith("true")]
    package_summary = json.loads((config.work / "package.json").read_text(encoding="utf-8"))
    il2cpp_summary = json.loads((build.il2cpp_out / "il2cpp.json").read_text(encoding="utf-8"))
    from .build import PORT_VERSION
    report = {"apk": str(apk), "bytes": apk.stat().st_size, "abi": config.abi, "graphics": config.graphics,
              "game_version": game_version(build.data), "copy_check": build.copy_check(),
              "port_version": PORT_VERSION, "unity": build.unity_version,
              "owned_dlc": list(config.dlc), "entries": package_summary["entries"],
              "libil2cpp_bytes": il2cpp_summary["libil2cpp_bytes"],
              "metadata_version": il2cpp_summary["metadata_version"], "signature_schemes": schemes,
              "generics": config.generics, "relay_url": config.relay, "release_url": config.release_url,
              "version_name": package_summary.get("version_name"), "version_code": package_summary.get("version_code"),
              "protocol": versions.PROTOCOL_VERSION, "rtc": package_summary["rtc"],
              "notices": package_summary["notices"], "built_on": sys.platform,
              "stages": {stage.id: {name: (build.marker(stage.id) or {}).get(name)
                                    for name in ("seconds", "peak_tree_kb", "peak_single_kb", "bytes_written")}
                         for stage in STAGES if stage.id != "sign"}}
    summary = apk.with_suffix(".json")
    _write_json(summary, report)
    progress(4, 4, "signature verified")
    build.say(f"sign: {apk} ({report['bytes'] / 2**30:.2f} GiB), signed ({'; '.join(schemes)})")
    # `package` wrote the unsigned copy; this stage deleted it, on purpose.
    marker = build.marker("package")
    if marker is not None:
        marker["released"] = True
        _write_json(build.marker_path("package"), marker)
    return [apk, summary]


_STAGE_RUN = {"patch": _patch, "link-managed": _link_managed, "convert": _convert, "compile": _compile,
              "link-native": _link_native, "shaders": _shaders, "data": _data, "java": _java,
              "package": _package, "sign": _sign}
#: Stages that print their own ``@progress`` lines (one per file); the others get a start and an end line.
_OWN_PROGRESS = {"compile", "link-native", "package", "java", "sign"}
#: Per stage: the settings and input files its result depends on (beside the stages it reads).
_STAGE_INPUTS = {
    "patch": lambda b: [str(b.data), _stamp(b.data / "Managed")[:400], list(b.config.dlc), b.config.relay,
                        b.config.release_url, versions.PATCH_VERSION, versions.PROTOCOL_VERSION,
                        _stamp(b.config.parts / "mod", b.config.parts / "mod" / "plan.d")],
    "link-managed": lambda b: [b.config.abi, str(b.config.unity), _stamp(b.config.unity / "il2cpp" / "build" / "deploy")[:50]],
    "convert": lambda b: [b.config.abi, b.config.generics],
    "compile": lambda b: [b.config.abi, b.config.low_memory, str(b.config.tools["clang"])],
    "link-native": lambda b: [b.config.abi],
    "shaders": lambda b: [str(b.data), b.config.graphics, _stamp(b.data)],
    "data": lambda b: [b.config.graphics],
    "java": lambda b: [str(b.config.unity), _stamp(b.config.parts / "java")],
    "package": lambda b: [b.config.abi, _stamp(b.config.parts / "shell.apk", b.config.parts / versions.SHELL_RECORD,
                                               b.config.parts / "lib" / b.config.abi)],
    "sign": lambda b: [str(b.config.key), str(b.config.out)],
}


def run_stage(config: Config, stage_id: str, say=print) -> dict:
    """Run one stage to its end. Returns its marker (``"skipped": True`` when it was done already)."""
    if stage_id not in STAGE_BY_ID:
        raise ToolError(f"unknown stage '{stage_id}': expected one of {', '.join(stage.id for stage in STAGES)}")
    stage = STAGE_BY_ID[stage_id]
    build = Build(config, say)
    config.work.mkdir(parents=True, exist_ok=True)
    if not build.must_run(stage_id):
        say(f"{stage_id}: already done, nothing to do")
        progress(1, 1, "already done")
        return dict(build.marker(stage_id), skipped=True)
    for need in stage.needs:
        if not build.done(need):
            raise ToolError(f"stage '{stage_id}' reads the result of '{need}', which is not finished: run it first")
        if not build.usable(need):
            raise ToolError(f"stage '{stage_id}' reads the result of '{need}', which was deleted to save storage: "
                            f"run '{need}' again")
    # Before any work: a copy of another game version than the parts' stops here, not after the
    # long stages (or goes on with a warning when the player chose to use it anyway).
    build.copy_check()
    key = build.key(stage_id)
    build.marker_path(stage_id).unlink(missing_ok=True)
    build.markers.pop(stage_id, None)
    sampler = TreeSampler(config.work)
    free_before = shutil.disk_usage(config.work).free
    started = time.monotonic()
    say(f"{stage_id}: {stage.title}")
    if stage_id not in _OWN_PROGRESS:
        progress(0, 1, stage.title)
    sampler.start()
    try:
        outputs = _STAGE_RUN[stage_id](build)
    finally:
        sampler.finish()
    seconds = time.monotonic() - started
    children_kb = None
    try:
        import resource
        children_kb = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    except (ImportError, OSError):
        pass
    marker = {"stage": stage_id, "key": key, "outputs": [str(path) for path in outputs],
              "seconds": round(seconds, 1), "peak_tree_kb": sampler.peak_tree_kb,
              "peak_single_kb": max(sampler.peak_single_kb, children_kb or 0),
              "bytes_written": tree_bytes(outputs), "free_before": free_before, "min_free": sampler.min_free,
              "free_after": shutil.disk_usage(config.work).free,
              "finished": time.strftime("%Y-%m-%dT%H:%M:%S")}
    # A stage may have marked an earlier one (released); re-read before writing our own.
    build.markers.pop(stage_id, None)
    _write_json(build.marker_path(stage_id), marker)
    if stage_id not in _OWN_PROGRESS:
        progress(1, 1, stage.title)
    say(f"{stage_id}: done in {seconds:.0f} s, peak memory {marker['peak_tree_kb'] / 1024:.0f} MiB "
        f"(largest process {marker['peak_single_kb'] / 1024:.0f} MiB), {marker['bytes_written'] / 2**20:.0f} MiB written")
    return marker


def status(config: Config) -> list[dict]:
    build = Build(config)
    rows = []
    for stage in STAGES:
        marker = build.marker(stage.id) or {}
        rows.append({"id": stage.id, "done": build.done(stage.id),
                     **{name: marker.get(name) for name in ("seconds", "peak_tree_kb", "peak_single_kb",
                                                            "bytes_written", "free_before", "min_free", "released")}})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.phonebuild", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "print the stage list as JSON"), ("status", "print what is done, as JSON"),
                       ("stage", "run one stage"), ("all", "run every stage that is not done, in order")):
        command = sub.add_parser(name, help=text)
        if name == "stage":
            command.add_argument("id", help=", ".join(stage.id for stage in STAGES))
        command.add_argument("--config", required=True, type=Path, help="the build's configuration (JSON)")
    args = parser.parse_args(argv)
    try:
        config = Config.load(args.config)
        if args.command == "plan":
            print(json.dumps(plan(), indent=1))
        elif args.command == "status":
            print(json.dumps(status(config), indent=1))
        elif args.command == "stage":
            run_stage(config, args.id)
        else:
            for stage in STAGES:
                run_stage(config, stage.id)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print("stopped; run the same stage again to continue", file=sys.stderr, flush=True)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
