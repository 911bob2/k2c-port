# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the browser (Unity WebGL) player for the game: ``python -m k2c.webbuild``.

The Android build compiles the game's bytecode with IL2CPP into ``libil2cpp.so`` and ships it
beside Unity's stock player. A WebGL player has no separate engine binary: Unity links the
engine's static archives (``WebGLSupport/BuildTools/lib/modules*``), the IL2CPP output and
Emscripten's runtime into one ``.wasm`` plus a JavaScript "framework" file. This module does
that link without the editor, the way the editor's WebGL build program does it:

1. stage    the game's assemblies, the patched ones and the mod, with the WebGL player's own
            UnityEngine assemblies (``Variations/<variant>/Data/Managed``);
2. link     UnityLinker for ``WebGL``/``EmscriptenJavaScript``;
3. il2cpp   C++ conversion and compile with Unity's Emscripten into one static ``GameAssembly.a``;
4. native   the two registration sources the editor generates for a statically linked engine
            (internal calls, engine modules), the ``emcc`` link of everything, and the
            framework file (``build.js`` with the plug-in placeholder line filled in).

Each step is skipped when its inputs have not changed (input keys in ``<work>/<variant>/*.json``).
Everything is written under ``--work`` and ``--out`` (keep both under ``work/``). Unity's
Emscripten is used in place and never written to: our own ``emcc.bat``/``emar.bat`` shims run
its Python with ``-E -B`` (no ``__pycache__``), its cache is frozen, temp files go to the work folder.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import layout
from .androidsdk import ToolError

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_LIB = layout.WEB_SHELL / "lib"
DEFAULT_VARIANT = "nondevelopment_wasm23"
BASE_NAME = "k2c"
# The editor's ApplyWasmLanguageOptions for the WebAssembly 2023 variants (compile and link).
WASM23_FLAGS = ("-fwasm-exceptions", "-sSUPPORT_LONGJMP=wasm", "-mbulk-memory", "-mnontrapping-fptoint",
                "-msimd128", "-msse4.2")
RUNTIME_METHODS = ("addRunDependency", "removeRunDependency", "FS_createPath", "FS_createDataFile", "ccall",
                   "cwrap", "stackTrace", "FS")
JSPRE_PLACEHOLDER = 'Module["USER_JSPRE_PLACEHOLDER"]="USER_JSPRE_PLACEHOLDER";'
MODULE_ARCHIVE = "WebGLSupport_UnityPlayer.{}Module_Dynamic.a"
# Unity's defaults for a Web player (PlayerSettings.WebGL memory fields), clamped as the editor does.
INITIAL_MEMORY = 32 * 2**20
MAXIMUM_MEMORY = 2147418112
GROWTH_STEP = 0.2
GROWTH_CAP = 96 * 2**20


# -- variants and the WebGL module ------------------------------------------------------------
@dataclass(frozen=True)
class Variant:
    """``development|nondevelopment`` + ``_mt`` + ``_wasm23`` + ``_optsize``, as in ``Variations``."""
    name: str

    def __post_init__(self):
        if not re.fullmatch(r"(non)?development(_mt)?(_wasm23)?(_optsize)?", self.name):
            raise ToolError(f"not a WebGL player variant: {self.name!r}")
        if self.threads:
            raise ToolError("the threaded WebGL variants are not supported (managed threads stay off anyway)")
        if self.development and self.optsize:
            raise ToolError("there is no development _optsize variant")

    development = property(lambda self: not self.name.startswith("non"))
    threads = property(lambda self: "_mt" in self.name)
    wasm23 = property(lambda self: "_wasm23" in self.name)
    optsize = property(lambda self: self.name.endswith("_optsize"))

    @property
    def modules_dir(self) -> str:
        """Name of the engine archive folder under ``BuildTools/lib`` for this variant."""
        return "modules" + ("_development" if self.development else "") + ("_mt" if self.threads else "") \
            + ("_wasm23" if self.wasm23 else "") + ("_optsize" if self.optsize else "")

    @property
    def flags(self) -> list[str]:
        """Flags every compile and the link of this variant need (exception model and features)."""
        return list(WASM23_FLAGS) if self.wasm23 else []


@dataclass(frozen=True)
class WebGLModule:
    """Paths inside Unity's WebGL Build Support module (``.../PlaybackEngines/WebGLSupport``)."""
    root: Path

    emsdk = property(lambda self: self.root / "BuildTools" / "Emscripten")
    build_tools = property(lambda self: self.root / "BuildTools")
    modules_asset = property(lambda self: self.root / "modules.asset")
    default_resources = property(lambda self: self.root / "BuildTools" / "Resources" / "unity default resources webgl")

    def engine_assemblies(self, variant: Variant) -> Path:
        return self.root / "Variations" / variant.name / "Data" / "Managed"

    def baselib(self, variant: Variant) -> Path:
        return self.root / "Variations" / variant.name

    def module_archives(self, variant: Variant) -> Path:
        return self.build_tools / "lib" / variant.modules_dir

    def js_libraries(self) -> list[Path]:
        return sorted((self.build_tools / "lib").glob("*.js"), key=lambda p: p.name.lower())

    def pre_js(self) -> list[Path]:
        return [self.build_tools / "UserJsprePlaceholder.js"] + \
            sorted((self.build_tools / "prejs").glob("*.js"), key=lambda p: p.name.lower())

    def check(self, variant: Variant) -> None:
        for path in (self.emsdk / "emscripten" / "emcc.py", self.engine_assemblies(variant) / "UnityEngine.CoreModule.dll",
                     self.baselib(variant) / "baselib.a", self.module_archives(variant) / MODULE_ARCHIVE.format("Core"),
                     self.modules_asset):
            if not path.is_file():
                raise ToolError(f"{path} is missing from the WebGL Build Support module")


# -- Emscripten environment -------------------------------------------------------------------
SHIM_TOOLS = ("emcc", "em++", "emar", "emranlib")


def write_shims(shim_dir: Path) -> Path:
    """``emcc.bat`` & co. that run Unity's Emscripten with ``python -E -B`` (no bytecode files
    written into the SDK). il2cpp finds them through ``EMSCRIPTEN``."""
    shim_dir.mkdir(parents=True, exist_ok=True)
    for tool in SHIM_TOOLS:
        text = f'@"%EMSDK_PYTHON%" -E -B "%UNITY_EMSDK%\\emscripten\\{tool}.py" %* < NUL\r\n'
        target = shim_dir / f"{tool}.bat"
        if not target.is_file() or target.read_text(encoding="ascii") != text:
            target.write_text(text, encoding="ascii", newline="")
    return shim_dir


def emscripten_env(module: WebGLModule, work: Path, base: dict | None = None) -> dict[str, str]:
    """Environment for il2cpp's ``LocalDeveloperEmscriptenSdk`` and for our own emcc calls."""
    sdk = module.emsdk
    tmp = work / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ if base is None else base)
    env.update({
        "UNITY_EMSDK": str(sdk), "EMSCRIPTEN": str(write_shims(work / "emsdk-shim")),
        "EMSDK_PYTHON": str(sdk / "python" / "python.exe"), "EMSDK_NODE": str(sdk / "node" / "node.exe"),
        "EM_CONFIG": str(sdk / ".emscripten"), "EM_FROZEN_CACHE": "1", "EMCC_SKIP_SANITY_CHECK": "1",
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "TEMP": str(tmp), "TMP": str(tmp), "EMCC_TEMP_DIR": str(tmp),
    })
    return env


def emcc_argv(module: WebGLModule, *arguments: str) -> list[str]:
    sdk = module.emsdk
    return [str(sdk / "python" / "python.exe"), "-E", "-B", str(sdk / "emscripten" / "emcc.py"), *arguments]


def emcc_response_file(path: Path, arguments: list) -> str:
    """Write an emcc ``@file``: emcc splits it with POSIX shell rules, so every argument is
    double-quoted (keeps ``['a','b']`` and spaces intact) and paths use forward slashes."""
    lines = []
    for argument in arguments:
        text = str(argument.as_posix() if isinstance(argument, Path) else argument)
        lines.append('"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return f"@{path.as_posix()}"


# -- running tools, with time and peak memory -------------------------------------------------
def _job_peak_tracker(process: subprocess.Popen):
    """Put ``process`` (and every child it starts) in a Windows job object; returns a function
    that reads the job's peak committed memory in bytes, or None where that is not available."""
    if os.name != "nt":
        return lambda: None
    import ctypes
    from ctypes import wintypes

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("Basic", BasicLimits), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    if not job or not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(process._handle)):
        return lambda: None

    def peak() -> int | None:
        info = ExtendedLimits()
        if not kernel32.QueryInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info),
                                                  ctypes.sizeof(info), None):
            return None
        return int(info.PeakJobMemoryUsed)
    peak.kill = lambda: kernel32.TerminateJobObject(wintypes.HANDLE(job), 1)
    return peak


def commit_left() -> int | None:
    """Bytes the system can still commit (commit limit minus commit charge), Windows only."""
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                   [(n, ctypes.c_ulonglong) for n in ("total_phys", "avail_phys", "total_page", "avail_page",
                                                      "total_virtual", "avail_virtual", "avail_ext")]
    status = Status()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.avail_page)


#: a running tool is stopped when the system's commit headroom falls below this (``K2C_MIN_COMMIT_GB``)
MIN_COMMIT_BYTES = int(float(os.environ.get("K2C_MIN_COMMIT_GB", "1.5")) * 2**30)


def run_tool(argv: list, log: Path, cwd: Path | None = None, env: dict | None = None,
             sample_seconds: float = 20.0) -> dict:
    """Run a build tool with its output in ``log``. Returns seconds, peak committed memory of the
    tool's process tree and the lowest system commit headroom seen; raises ToolError with the
    log's tail on failure. The tool is killed when the headroom drops below MIN_COMMIT_BYTES."""
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [str(a) for a in argv]
    started = time.monotonic()
    lowest = commit_left()
    with open(log, "w", encoding="utf-8", errors="replace") as handle:
        print("$", subprocess.list2cmdline(argv), file=handle)
        print(file=handle, flush=True)
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL)
        peak = _job_peak_tracker(process)
        while True:
            try:
                code = process.wait(timeout=sample_seconds)
                break
            except subprocess.TimeoutExpired:
                left = commit_left()
                if left is not None:
                    lowest = left if lowest is None else min(lowest, left)
                    if left < MIN_COMMIT_BYTES:
                        getattr(peak, "kill", process.kill)()
                        process.wait()
                        raise ToolError(f"{Path(argv[0]).name} stopped: only {left / 2**30:.1f} GB of commit left "
                                        f"(log: {log})")
        peak_bytes = peak()
    elapsed = time.monotonic() - started
    if code != 0:
        tail = os.linesep.join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:])
        raise ToolError(f"{Path(argv[0]).name} failed with exit code {code} (log: {log}):{os.linesep}{tail}")
    return {"seconds": round(elapsed, 1), "peak_bytes": peak_bytes, "lowest_commit_left": lowest}


def wait_for_headroom(min_bytes: int, what: str, max_wait: float = 0.0, say=print) -> int | None:
    """Wait (up to ``max_wait`` seconds) until the system has ``min_bytes`` of commit left."""
    deadline = time.monotonic() + max_wait
    while True:
        left = commit_left()
        if left is None or left >= min_bytes:
            return left
        if time.monotonic() >= deadline:
            raise ToolError(f"{what} needs {min_bytes / 2**30:.1f} GB of commit headroom to start; "
                            f"{left / 2**30:.1f} GB left")
        say(f"webbuild: {what} waits for memory ({left / 2**30:.1f} of {min_bytes / 2**30:.1f} GB commit left)")
        time.sleep(60)


def _guarded_run_logged(tool: Path, arguments: list, log: Path, cwd: Path | None = None,
                        env: dict | None = None) -> float:
    """``k2c.il2cpp._run_logged`` with :func:`run_tool`'s memory guard (used for UnityLinker)."""
    from . import il2cpp
    run = run_tool([tool, il2cpp._response_file(log.with_suffix(".rsp"), arguments)], log, cwd, env)
    _LAST_RUN.clear()
    _LAST_RUN.update(run)
    return run["seconds"]


_LAST_RUN: dict = {}


# -- input keys -------------------------------------------------------------------------------
def digest_files(paths, extra: str = "", content: bool = True) -> str:
    """Key over file names and contents (or sizes and times for big files: ``content=False``)."""
    digest = hashlib.sha256(extra.encode())
    for path in sorted((Path(p) for p in paths), key=lambda p: p.name):
        digest.update(path.name.encode() + b"\0")
        if content:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        else:
            stat = path.stat()
            digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
    return digest.hexdigest()


def is_current(stamp: Path, key: str, outputs: list[Path]) -> bool:
    if not stamp.is_file() or not all(Path(p).exists() for p in outputs):
        return False
    try:
        return json.loads(stamp.read_text(encoding="utf-8")).get("input_key") == key
    except (OSError, ValueError):
        return False


def write_stamp(stamp: Path, key: str, info: dict) -> dict:
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(json.dumps({**info, "input_key": key}, indent=2) + "\n", encoding="utf-8")
    return info


# -- registration sources ---------------------------------------------------------------------
def parse_modules_asset(text: str) -> dict[str, list[str]]:
    """Module name -> dependencies, from the ``modules.asset`` YAML (``PlatformModuleSetup``)."""
    modules: dict[str, list[str]] = {}
    current, in_dependencies = None, False
    for line in text.splitlines():
        match = re.match(r"\s*- name:\s*(\S+)\s*$", line)
        if match:
            current, in_dependencies = match.group(1), False
            modules[current] = []
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith("dependencies:"):
            in_dependencies = stripped != "dependencies: []"
            continue
        match = re.match(r"\s*-\s+(\S+)\s*$", line)
        if in_dependencies and match:
            modules[current].append(match.group(1))
        elif stripped and not stripped.startswith("-"):
            in_dependencies = False
    return modules


def module_order(names, dependencies: dict[str, list[str]]) -> list[str]:
    """``names`` ordered dependencies first (ties alphabetical), as the editor registers them."""
    wanted, ordered, state = set(names), [], {}

    def visit(name: str) -> None:
        if state.get(name) == "done":
            return
        if state.get(name) == "busy":
            raise ToolError(f"modules.asset has a dependency cycle through {name}")
        state[name] = "busy"
        for dependency in sorted(dependencies.get(name, [])):
            visit(dependency)
        state[name] = "done"
        if name in wanted:
            ordered.append(name)

    for name in sorted(wanted):
        visit(name)
    return ordered


def linker_modules(linked: Path) -> list[str] | None:
    """Engine modules UnityLinker reports as used (``UnityLinkerToEditorData.json``), if written."""
    path = linked / "UnityLinkerToEditorData.json"
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8")).get("report", {})
    return sorted({module["name"] for module in report.get("modules", [])})


#: Symbols the WebGL engine archives reference but none of them defines (found by linking).
#: The TLS module's client calls this; on the web the browser does TLS, so it is never reached.
STUBS_SOURCE = """// Generated by k2c.webbuild: definitions missing from Unity's WebGL engine archives.
struct unitytls_tlsctx;
void unitytls_ssl_set_client_transport_id(unitytls_tlsctx*, unsigned char const*, unsigned long) {}
"""


def class_registration_source(modules: list[str]) -> str:
    """``UnityClassRegistration.cpp`` without engine stripping (ClassRegistrationGenerator's output)."""
    lines = ['extern "C" void RegisterStaticallyLinkedModulesGranular()', "{"]
    for name in modules:
        lines += [f"\tvoid RegisterModule_{name}();", f"\tRegisterModule_{name}();", ""]
    lines += ["}", "",
              "template <typename T> void RegisterUnityClass(const char*);",
              "template <typename T> void RegisterStrippedType(int, const char*, const char*);", "",
              "void InvokeRegisterStaticallyLinkedModuleClasses()", "{",
              "\tvoid RegisterStaticallyLinkedModuleClasses();", "\tRegisterStaticallyLinkedModuleClasses();", "}", "",
              "void RegisterAllClasses()", "{", "\tvoid RegisterAllClassesGranular();", "\tRegisterAllClassesGranular();",
              "}", ""]
    return "\n".join(lines)


def registered_modules(module: WebGLModule, variant: Variant, linked: Path) -> tuple[list[str], list[str]]:
    """Modules to register (dependency order) and notes about names left out."""
    dependencies = parse_modules_asset(module.modules_asset.read_text(encoding="utf-8"))
    archives = module.module_archives(variant)
    reported = linker_modules(linked)
    names = reported if reported is not None else list(dependencies)
    notes = [] if reported is not None else ["UnityLinker wrote no module report: registering every module"]
    kept = [name for name in names if (archives / MODULE_ARCHIVE.format(name)).is_file()]
    if len(kept) != len(names):
        notes.append(f"modules without an archive left out: {', '.join(sorted(set(names) - set(kept)))}")
    return module_order(kept, dependencies), notes


# -- link and framework -----------------------------------------------------------------------
@dataclass
class LinkOptions:
    opt: str = "O2"                     # O1 O2 O3 Os Oz
    profiling_funcs: bool = False       # keep function names (readable stacks, bigger wasm)
    initial_memory: int = INITIAL_MEMORY
    maximum_memory: int = MAXIMUM_MEMORY
    allow_undefined: bool = False       # unresolved externs become JS stubs that abort when called
    extra: list[str] = field(default_factory=list)


def link_arguments(module: WebGLModule, variant: Variant, options: LinkOptions, objects: list[Path],
                   out_js: Path) -> list:
    """The editor's emcc link line (WebGLPlayer.SetupPlayerExecutable) for one variant."""
    if not re.fullmatch(r"O[0-3sz]", options.opt):
        raise ToolError(f"unknown optimisation level {options.opt!r}")
    args: list = ["-sEXPORTED_RUNTIME_METHODS=[" + ",".join(f"'{m}'" for m in RUNTIME_METHODS) + "]",
                  "--output_eol", "linux"]
    args += variant.flags
    args += ["-sMIN_CHROME_VERSION=91", "-sMIN_FIREFOX_VERSION=89", "-sMIN_SAFARI_VERSION=160400"] if variant.wasm23 \
        else ["-sDISABLE_EXCEPTION_CATCHING=0", "-sMIN_CHROME_VERSION=57", "-sMIN_FIREFOX_VERSION=52",
              "-sMIN_SAFARI_VERSION=150000"]
    args += ["-sWASM=1", f"-{'O1' if variant.development and options.opt == 'O2' else options.opt}",
             "-g2" if variant.development else "-g0", "-sEXIT_RUNTIME=0"]
    if options.profiling_funcs:
        args.append("--profiling-funcs")
    settings = {
        "ABORTING_MALLOC": 1, "ALLOW_MEMORY_GROWTH": 1, "ASSERTIONS": 1 if variant.development else 0,
        "DYNCALLS": 0 if variant.wasm23 else 1, "ENVIRONMENT": "web", "EXPORT_NAME": "unityFramework",
        "FULL_ES3": 1, "GL_EXPLICIT_UNIFORM_BINDING": 1, "GL_EXPLICIT_UNIFORM_LOCATION": 1,
        "INITIAL_MEMORY": options.initial_memory, "MAXIMUM_MEMORY": options.maximum_memory,
        "MAX_WEBGL_VERSION": 2, "MEMORY_GROWTH_GEOMETRIC_CAP": GROWTH_CAP,
        "MEMORY_GROWTH_GEOMETRIC_STEP": GROWTH_STEP, "MODULARIZE": 1, "STACK_SIZE": "512KB",
        "WASM_BIGINT": 1 if variant.wasm23 else 0,
    }
    if variant.development:
        settings["DEMANGLE_SUPPORT"] = 1
    if options.allow_undefined:
        settings["ERROR_ON_UNDEFINED_SYMBOLS"] = 0
    args += [f"-s{key}={value}" for key, value in sorted(settings.items())]
    args += ["-lidbfs.js"]
    for library in module.js_libraries():
        args += ["--js-library", library]
    for pre in module.pre_js():
        args += ["--pre-js", pre]
    args += list(objects)
    args += sorted(module.module_archives(variant).glob("*.a"), key=lambda p: p.name.lower())
    args.append(module.baselib(variant) / "baselib.a")
    args += list(options.extra)
    args += ["-o", out_js]
    return args


def assemble_framework(build_js: str, jspre: list[str] = ()) -> str:
    """``X.framework.js``: emcc's ``build.js`` with the plug-in placeholder replaced by the
    ``.jspre`` texts (the editor's FrameworkAssembler)."""
    if build_js.count(JSPRE_PLACEHOLDER) != 1:
        raise ToolError("build.js does not hold the plug-in placeholder line exactly once")
    return build_js.replace(JSPRE_PLACEHOLDER, "\n".join(jspre))


def wasm_function_count(path: Path) -> dict:
    """Imported and defined functions of a wasm module (section walk, no tools)."""
    data = Path(path).read_bytes()
    if data[:4] != b"\0asm":
        raise ToolError(f"{path} is not a wasm module")

    def leb(at: int) -> tuple[int, int]:
        value = shift = 0
        while True:
            byte = data[at]
            at += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value, at

    def skip_limits(at: int) -> int:
        flags, at = leb(at)
        _, at = leb(at)
        if flags & 1:
            _, at = leb(at)
        return at

    at, imported, defined = 8, 0, 0
    while at < len(data):
        section, at = data[at], at + 1
        size, at = leb(at)
        end = at + size
        if section == 2:
            count, p = leb(at)
            for _ in range(count):
                for _ in range(2):
                    length, p = leb(p)
                    p += length
                kind, p = data[p], p + 1
                if kind == 0:
                    imported += 1
                    _, p = leb(p)
                elif kind == 1:
                    p = skip_limits(p + 1)
                elif kind == 2:
                    p = skip_limits(p)
                elif kind == 3:
                    p += 2
                elif kind == 4:
                    p += 1
                    _, p = leb(p)
        elif section == 3:
            defined, _ = leb(at)
        at = end
    return {"imported": imported, "defined": defined}


def compressed_sizes(path: Path, brotli: Path | None = None) -> dict:
    """Raw, gzip -9 and (with Unity's brotli tool, default quality) brotli sizes of a file."""
    raw = Path(path).read_bytes()
    sizes = {"raw": len(raw), "gzip": len(gzip.compress(raw, 9))}
    if brotli and brotli.is_file():
        target = Path(path).with_name(Path(path).name + ".br.tmp")
        subprocess.run([str(brotli), "-f", "-o", str(target), str(path)], check=True)
        sizes["brotli"] = target.stat().st_size
        target.unlink()
    return sizes


# -- the build --------------------------------------------------------------------------------
@dataclass
class WebBuild:
    work: Path
    out: Path
    variant: Variant
    module: WebGLModule
    editor: object                       # k2c.unity.UnityEditor
    data: Path | None = None             # the game's Data folder (None with tiny)
    managed: Path | None = None
    owned_dlc: list[int] = field(default_factory=list)
    game_version: str | None = None
    tiny: bool = False                   # engine assemblies only (toolchain experiments)
    with_mod: bool = True
    jobs: int | None = None
    link: LinkOptions = field(default_factory=LinkOptions)
    force: bool = False
    relay: str | None = None             # multiplayer relay baked into the mod
    js_libraries: list[Path] | None = None   # our --js-library files (default: port/web-shell/lib/*.jslib; none with tiny)
    jspre: list[Path] | None = None          # texts for the plug-in placeholder (default: port/web-shell/lib/*.jspre)
    min_start_bytes: int = 6 * 2**30     # commit headroom a heavy step needs before it starts
    max_wait: float = 0.0                # seconds to wait for that headroom
    say: object = print

    def __post_init__(self):
        if self.js_libraries is None:
            self.js_libraries = [] if self.tiny else sorted(WEB_LIB.glob("*.jslib"), key=lambda p: p.name)
        if self.jspre is None:
            self.jspre = [] if self.tiny else sorted(WEB_LIB.glob("*.jspre"), key=lambda p: p.name)

    def headroom(self, what: str) -> None:
        wait_for_headroom(self.min_start_bytes, what, self.max_wait, self.say)

    @property
    def vwork(self) -> Path:             # per-variant folder: engine assemblies differ per variant
        return self.work / (self.variant.name + ("-tiny" if self.tiny else ""))

    @property
    def env(self) -> dict:
        return emscripten_env(self.module, self.work)

    # 1. stage
    def stage(self) -> dict:
        from . import il2cpp
        engine_dir = self.module.engine_assemblies(self.variant)
        overrides: dict[str, Path] = {}
        if self.tiny:
            managed, listed = self.vwork / "empty", []
            managed.mkdir(parents=True, exist_ok=True)
        else:
            managed, listed = self.managed, il2cpp.listed_assemblies(self.data)
            if self.with_mod:
                from . import mod
                summary = mod.build_patched(managed, engine_dir, self.work / "mod", self.owned_dlc,
                                            work=self.work / "modwork", relay_url=self.relay,
                                            game_version=self.game_version, target="web")
                overrides = {name: Path(summary["assemblies"][name]) for name in summary["patched"]}
                overrides[Path(summary["mod"]).name] = Path(summary["mod"])
                self.say(f"webbuild: patched {', '.join(summary['patched'])}; mod {Path(summary['mod']).name}")
        staged = il2cpp.stage(managed, listed, self.editor, self.vwork / "staged", overrides, engine_dir=engine_dir)
        info = {"game": staged.game, "engine": staged.engine, "class_libraries": staged.class_libraries,
                "skipped": staged.skipped, "roots": staged.roots}
        (self.vwork / "staged.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        self.say(f"webbuild: staged {len(staged.game)} game, {len(staged.engine)} engine, "
                 f"{len(staged.class_libraries)} class library assemblies; skipped {len(staged.skipped)}")
        for name, reason in sorted(staged.skipped.items()):
            if name.startswith("UnityEngine."):
                self.say(f"  skipped {name}: {reason}")
        return info

    # 2. UnityLinker
    def unitylinker(self) -> dict:
        from . import il2cpp
        staged_dir, linked = self.vwork / "staged", self.vwork / "linked"
        info = json.loads((self.vwork / "staged.json").read_text(encoding="utf-8"))
        key = digest_files(staged_dir.glob("*.dll"), "unitylinker|WebGL|EmscriptenJavaScript|Conservative|"
                           + json.dumps(info["roots"]))
        stamp = self.vwork / "unitylinker.json"
        if not self.force and is_current(stamp, key, [linked / "mscorlib.dll"]):
            self.say("webbuild: UnityLinker output is up to date")
            return json.loads(stamp.read_text(encoding="utf-8"))
        staged = il2cpp.Staged(staged_dir, info["game"], info["engine"], info["class_libraries"], info["skipped"])
        self.headroom("UnityLinker")
        from unittest import mock
        with mock.patch.object(il2cpp, "_run_logged", _guarded_run_logged):
            seconds = il2cpp.link(self.editor, staged, linked, self.vwork / "unitylinker.log",
                                  platform="WebGL", architecture="EmscriptenJavaScript")
        kept = sorted(p.name for p in linked.glob("*.dll"))
        missing = sorted(set(staged.roots) - set(kept))
        if missing:
            raise ToolError(f"UnityLinker dropped assemblies that must be kept: {', '.join(missing)}")
        self.say(f"webbuild: UnityLinker kept {len(kept)} assemblies in {seconds:.0f} s")
        return write_stamp(stamp, key, {"seconds": round(seconds, 1), "peak_bytes": _LAST_RUN.get("peak_bytes"),
                                        "assemblies": kept,
                                        "module_report": linker_modules(linked)})

    def path_flags(self) -> list[str]:
        """``-ffile-prefix-map`` for every folder of this PC a compile sees: the IL2CPP runtime's
        sources are compiled from the editor's folder, and their ``__FILE__`` strings would name it
        in the WebAssembly module (k2c/buildpaths.py)."""
        from . import buildpaths
        return buildpaths.prefix_map_flags({self.editor.data: "unity", self.module.root: "webgl",
                                            self.module.emsdk: "emsdk"})

    # 3. il2cpp -> GameAssembly.a
    def il2cpp_arguments(self) -> list:
        from . import il2cpp
        w = self.vwork / "il2cpp"
        cmd = ["--convert-to-cpp", "--compile-cpp", "--libil2cpp-static",
               "--emit-null-checks", "--enable-array-bounds-check",
               f"--dotnetprofile={il2cpp.PROFILE}",
               "--platform=WebGL", "--architecture=EmscriptenJavaScript", "--configuration=Release",
               f"--outputpath={(w / 'build' / 'GameAssembly.a').resolve()}",
               f"--cachedirectory={(w / 'cache').resolve()}",
               f"--generatedcppdir={(w / 'cpp').resolve()}",
               f"--data-folder={(w / 'data').resolve()}",
               f"--directory={(self.vwork / 'linked').resolve()}",
               f"--baselib-directory={self.module.baselib(self.variant)}",
               f"--jobs={self.jobs or 4}",
               "--verbose"]
        if self.variant.flags:
            # One option per flag: a comma list reaches clang as one argument.
            cmd += [f"--compiler-flags={flag}" for flag in self.variant.flags]
        cmd += [f"--compiler-flags={flag}" for flag in self.path_flags()]
        if self.data is not None and not self.tiny:
            gc_slice = il2cpp.incremental_gc_slice(self.data)
            if gc_slice:
                cmd.append(f"--incremental-g-c-time-slice={gc_slice}")
        return cmd

    def il2cpp(self) -> dict:
        from . import il2cpp
        w = self.vwork / "il2cpp"
        archive, metadata = w / "build" / "GameAssembly.a", w / "data" / "Metadata" / "global-metadata.dat"
        cmd = self.il2cpp_arguments()
        stable = [arg for arg in cmd if not arg.startswith("--jobs=")]
        key = digest_files((self.vwork / "linked").glob("*.dll"), json.dumps(stable) + self.editor.version)
        stamp = self.vwork / "il2cpp.json"
        if not self.force and is_current(stamp, key, [archive, metadata]):
            self.say("webbuild: GameAssembly.a is up to date")
            return json.loads(stamp.read_text(encoding="utf-8"))
        archive.unlink(missing_ok=True)
        self.headroom("il2cpp")
        # An attempt with the same inputs that got past the C++ conversion (the metadata is its last
        # output) is resumed without converting again: Bee keeps the objects already compiled.
        attempt = self.vwork / "il2cpp.attempt"
        resume = attempt.is_file() and attempt.read_text(encoding="utf-8") == key and metadata.is_file() \
            and metadata.stat().st_mtime > attempt.stat().st_mtime
        if resume:
            cmd = [arg for arg in cmd if arg != "--convert-to-cpp"]
        else:
            attempt.write_text(key, encoding="utf-8")
        self.say(f"webbuild: il2cpp (WebGL, {self.variant.name}, {self.jobs or 4} jobs"
                 f"{', compile only: resuming' if resume else ''}) ...")
        argv = [self.editor.deploy_tool("il2cpp"), il2cpp._response_file(self.vwork / "il2cpp.rsp", cmd)]
        run = run_tool(argv, self.vwork / "il2cpp.log", env=self.env)
        if not archive.is_file() or not metadata.is_file():
            raise ToolError(f"il2cpp reported success but {archive if not archive.is_file() else metadata} is "
                            f"missing (log: {self.vwork / 'il2cpp.log'})")
        info = {**run, "archive_bytes": archive.stat().st_size, "metadata_version": il2cpp.metadata_version(metadata),
                "metadata_bytes": metadata.stat().st_size}
        self.say(f"webbuild: GameAssembly.a {info['archive_bytes'] / 2**20:.0f} MiB in {run['seconds']:.0f} s, "
                 f"peak {(run['peak_bytes'] or 0) / 2**30:.1f} GiB")
        return write_stamp(stamp, key, info)

    # 4. registration sources, emcc link, framework
    def registration(self) -> list[Path]:
        gen = self.vwork / "gen"
        gen.mkdir(parents=True, exist_ok=True)
        linked = self.vwork / "linked"
        modules, notes = registered_modules(self.module, self.variant, linked)
        for note in notes:
            self.say(f"  {note}")
        (gen / "UnityClassRegistration.cpp").write_text(class_registration_source(modules), encoding="utf-8",
                                                         newline="\n")
        dlls = sorted(linked.glob("UnityEngine.*Module.dll"))
        writer = self.editor.data / "Tools" / "BuildPipeline" / "InternalCallRegistrationWriter" / \
            "InternalCallRegistrationWriter.exe"
        mono = self.editor.data / "MonoBleedingEdge" / "bin" / ("mono.exe" if os.name == "nt" else "mono")
        key = digest_files(dlls, "icalls")
        icalls = gen / "UnityICallRegistration.cpp"
        stamp = gen / "icalls.json"
        if self.force or not is_current(stamp, key, [icalls]):
            run_tool([mono, writer, f"-output={icalls}", f"-summary={gen / 'icallsummary.txt'}",
                      "-assembly=" + ";".join(str(p) for p in dlls)], gen / "icalls.log")
            write_stamp(stamp, key, {})
        objects = []
        stubs = gen / "K2CStubs.cpp"
        stubs.write_text(STUBS_SOURCE, encoding="utf-8", newline="\n")
        for source in (gen / "UnityClassRegistration.cpp", icalls, stubs):
            obj = source.with_suffix(".o")
            flags = ["-c", "-O2", "-std=c++17", "-fvisibility=hidden", *self.variant.flags, *self.path_flags()]
            key = digest_files([source], json.dumps(flags))
            stamp = source.with_suffix(".json")
            if self.force or not is_current(stamp, key, [obj]):
                run_tool(emcc_argv(self.module, *flags, str(source), "-o", str(obj)), source.with_suffix(".log"),
                         env=self.env)
                write_stamp(stamp, key, {})
            objects.append(obj)
        self.say(f"webbuild: registration for {len(modules)} engine modules and the internal calls of {len(dlls)} "
                 "engine assemblies")
        return objects

    @property
    def link_dir(self) -> Path:
        return self.vwork / f"link-{self.link.opt}{'-pf' if self.link.profiling_funcs else ''}"

    def native(self) -> dict:
        archive = self.vwork / "il2cpp" / "build" / "GameAssembly.a"
        if not archive.is_file():
            raise ToolError(f"{archive} is missing: run the il2cpp step first")
        objects = self.registration() + [archive]
        link_dir = self.link_dir
        out_js = link_dir / "build.js"
        options = LinkOptions(**{**self.link.__dict__, "extra": [x for lib in self.js_libraries
                                                                 for x in ("--js-library", Path(lib))]
                                 + list(self.link.extra)})
        args = link_arguments(self.module, self.variant, options, objects, out_js)
        rsp_arg = emcc_response_file(link_dir / "link.rsp", args)
        # Big inputs by size and time; our JS libraries by content (only their paths are in the rsp).
        key = digest_files(objects, (link_dir / "link.rsp").read_text(encoding="utf-8")
                           + digest_files(self.js_libraries), content=False)
        stamp = link_dir / "link.json"
        if not self.force and is_current(stamp, key, [out_js, out_js.with_suffix(".wasm")]):
            self.say("webbuild: the wasm is up to date")
            info = json.loads(stamp.read_text(encoding="utf-8"))
        else:
            self.headroom("the wasm link")
            self.say(f"webbuild: emcc link -{self.link.opt} ...")
            run = run_tool(emcc_argv(self.module, rsp_arg), link_dir / "link.log", cwd=link_dir, env=self.env)
            wasm = out_js.with_suffix(".wasm")
            info = {**run, "wasm_bytes": wasm.stat().st_size, "functions": wasm_function_count(wasm),
                    "initial_memory": self.link.initial_memory, "maximum_memory": self.link.maximum_memory}
            write_stamp(stamp, key, info)
            self.say(f"webbuild: linked {info['wasm_bytes'] / 2**20:.1f} MiB wasm, "
                     f"{info['functions']['defined']} functions, in {run['seconds']:.0f} s, "
                     f"peak {(run['peak_bytes'] or 0) / 2**30:.1f} GiB")
        # The framework is re-assembled every time (cheap), so a .jspre edit needs no relink.
        build = self.out / "Build"
        build.mkdir(parents=True, exist_ok=True)
        framework_path, wasm_path = build / f"{BASE_NAME}.framework.js", build / f"{BASE_NAME}.wasm"
        jspre = [Path(p).read_text(encoding="utf-8") for p in self.jspre]
        framework_path.write_text(assemble_framework(out_js.read_text(encoding="utf-8"), jspre), encoding="utf-8",
                                  newline="\n")
        shutil.copyfile(out_js.with_suffix(".wasm"), wasm_path)
        info = {**info, "framework": str(framework_path), "wasm": str(wasm_path),
                "js_libraries": [str(p) for p in self.js_libraries], "jspre": [str(p) for p in self.jspre]}
        write_stamp(stamp, key, info)
        return info

    def metadata_dir(self) -> Path:
        return self.vwork / "il2cpp" / "data"


# -- smoke-test harness (Unity's own loader, preprocessed into the work folder) ---------------
def preprocessor_string(text: str) -> str:
    """A string literal ``Preprocess.js`` accepts: only ``[0-9a-zA-Z ./\\]``, the rest as ``\\xNN``."""
    out = []
    for char in str(text):
        if re.fullmatch(r"[0-9a-zA-Z ./]", char):
            out.append(char)
        elif ord(char) < 256:
            out.append(f"\\x{ord(char):02X}")
        else:
            raise ToolError(f"cannot pass {char!r} to Preprocess.js")
    return "'" + "".join(out) + "'"


def loader_variables(variant: Variant, wasm_bytes: int) -> dict[str, str]:
    return {"USE_WASM": "true", "USE_WASM2023": "true" if variant.wasm23 else "false", "USE_THREADS": "false",
            "USE_WEBGPU": "false", "USE_DATA_CACHING": "false", "DECOMPRESSION_FALLBACK": "''",
            "SYMBOLS_FILENAME": "''", "CLOSE_ON_QUIT": "false", "WEBGL_POWER_PREFERENCE": "2",
            "WASM_SIZE": str(wasm_bytes), "INITIAL_MEMORY": str(INITIAL_MEMORY)}


def write_loader(module: WebGLModule, variant: Variant, out_js: Path, wasm_bytes: int, minify: bool = False) -> Path:
    """Unity's ``UnityLoader.js`` run through ``Preprocess.js`` (a smoke-test harness only: it is
    Unity's file and stays in the work folder)."""
    tools = module.build_tools
    out_js.parent.mkdir(parents=True, exist_ok=True)
    args = [f"locals.cwd={preprocessor_string(tools.as_posix())}",
            f"locals.inputPath={preprocessor_string('UnityLoader/UnityLoader.js')}",
            f"locals.outputPath={preprocessor_string(out_js.resolve().as_posix())}",
            f"locals.minifyOutput={'true' if minify else 'false'}"]
    args += [f"{name}={value}" for name, value in loader_variables(variant, wasm_bytes).items()]
    subprocess.run([str(module.emsdk / "node" / "node.exe"), str(tools / "Preprocess.js"), *args],
                   cwd=out_js.parent, check=True)
    return out_js


SMOKE_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>k2c web smoke test</title>
<style>html,body{margin:0;background:#000;height:100%}canvas{width:100%;height:100%;display:block}</style>
</head><body><canvas id="c" width="1280" height="720" tabindex="-1"></canvas>
<script>
window.k2cLog = []; window.k2cState = {start: performance.now()};
function k2cNote(kind, text) { window.k2cLog.push([Math.round(performance.now()), kind, String(text)]); }
</script>
__EXTRA__
<script src="Build/__NAME__.loader.js"></script>
<script>
createUnityInstance(document.getElementById("c"), {
  dataUrl: "Build/__NAME__.data", frameworkUrl: "Build/__NAME__.framework.js", codeUrl: "Build/__NAME__.wasm",
  streamingAssetsUrl: "StreamingAssets", companyName: "k2c", productName: "k2c smoke", productVersion: "0",
  print: function (t) { k2cNote("out", t); console.log(t); },
  printErr: function (t) { k2cNote("err", t); console.warn(t); },
}, function (p) { window.k2cState.progress = p; }).then(function (instance) {
  window.k2cState.ready = performance.now(); window.k2cInstance = instance; k2cNote("page", "instance ready");
}).catch(function (e) { window.k2cState.failed = String(e); k2cNote("page", "failed: " + e); });
</script></body></html>
"""


def write_smoke_page(out: Path, extra_head: str = '<script src="instrument.js"></script>') -> Path:
    """A minimal page around Unity's loader; ``extra_head`` (default: an optional test
    instrumentation script beside the page) runs before the loader."""
    page = out / "index.html"
    page.write_text(SMOKE_PAGE.replace("__NAME__", BASE_NAME).replace("__EXTRA__", extra_head), encoding="utf-8")
    return page


# -- command line -----------------------------------------------------------------------------
STEPS = ("stage", "link", "il2cpp", "native", "harness")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.webbuild", description=__doc__.splitlines()[0])
    parser.add_argument("--work", type=Path, default=REPO_ROOT / "work" / "web" / "b",
                        help="intermediate files (an IL2CPP cache cannot be moved afterwards)")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "work" / "web" / "out")
    parser.add_argument("--variant", default=DEFAULT_VARIANT)
    parser.add_argument("--opt", default="O2", choices=("O1", "O2", "O3", "Os", "Oz"))
    parser.add_argument("--profiling-funcs", action="store_true", help="keep function names in the wasm")
    parser.add_argument("--jobs", type=int, help="parallel compiles (default 4: each clang can take ~1 GB)")
    parser.add_argument("--min-start-gb", type=float, default=6.0,
                        help="commit headroom a heavy step needs before it starts (default 6)")
    parser.add_argument("--wait-minutes", type=float, default=0.0, help="how long to wait for that headroom")
    parser.add_argument("--step", default="all", choices=STEPS + ("all",),
                        help="run up to this step only (each step is skipped when up to date)")
    parser.add_argument("--only", action="store_true", help="run just --step, not the steps before it")
    parser.add_argument("--tiny", action="store_true", help="engine assemblies only, no game code (experiments)")
    parser.add_argument("--no-mod", action="store_true")
    parser.add_argument("--relay", help="multiplayer relay baked into the mod (ws:// or wss://)")
    parser.add_argument("--force", action="store_true", help="rerun steps even when up to date")
    parser.add_argument("--game", type=Path, help="Steam folder to search first for the game")
    parser.add_argument("--unity", type=Path, help="Unity editor folder")
    parser.add_argument("--webgl", type=Path, help="WebGL Build Support module folder")
    parser.add_argument("--initial-memory", type=int, default=INITIAL_MEMORY)
    parser.add_argument("--maximum-memory", type=int, default=MAXIMUM_MEMORY)
    parser.add_argument("--allow-undefined", action="store_true",
                        help="link even with unresolved native symbols (they abort when called)")
    parser.add_argument("--link-flag", action="append", default=[], help="extra emcc link argument")
    args = parser.parse_args(argv)
    try:
        from . import steam
        from .unity import UnityEditor, data_unity_version
        copy = steam.find_copy([args.game] if args.game else None)
        if copy is None or copy.macos_data is None:
            raise ToolError("the game's macOS build was not found in your Steam library")
        version = data_unity_version(copy.macos_data)
        editor = UnityEditor.locate(version, args.unity)
        variant = Variant(args.variant)
        module = WebGLModule(editor.webgl_support(args.webgl))
        module.check(variant)
        work, out = args.work.resolve(), args.out.resolve()
        build = WebBuild(work, out, variant, module, editor, copy.macos_data, copy.macos_managed,
                         copy.owned_dlc_app_ids, copy.macos_version(), tiny=args.tiny, with_mod=not args.no_mod,
                         jobs=args.jobs, link=LinkOptions(args.opt, args.profiling_funcs, args.initial_memory,
                                                          args.maximum_memory, args.allow_undefined, args.link_flag),
                         force=args.force, min_start_bytes=int(args.min_start_gb * 2**30),
                         max_wait=args.wait_minutes * 60, relay=args.relay)
        last = STEPS.index(args.step) if args.step != "all" else len(STEPS) - 1
        wanted = [STEPS[last]] if args.only else STEPS[:last + 1]
        summary = {"variant": variant.name, "webgl": str(module.root), "unity": version}
        for step in wanted:
            if step == "stage":
                summary["stage"] = build.stage()
            elif step == "link":
                summary["unitylinker"] = build.unitylinker()
            elif step == "il2cpp":
                summary["il2cpp"] = build.il2cpp()
            elif step == "native":
                summary["link"] = build.native()
            elif step == "harness":
                wasm = out / "Build" / f"{BASE_NAME}.wasm"
                write_loader(module, variant, out / "Build" / f"{BASE_NAME}.loader.js", wasm.stat().st_size)
                write_smoke_page(out)
                say_path = out / "index.html"
                print(f"webbuild: smoke-test page {say_path} (Unity's loader, for local tests only)")
        out.mkdir(parents=True, exist_ok=True)
        (out / "webbuild.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
