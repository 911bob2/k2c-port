# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build ``libil2cpp.so`` from il2cpp's generated C++ with our own build driver.

Unity's il2cpp tool does two jobs. It converts .NET bytecode to C++, which is a managed program
and runs wherever .NET runs; and it then hands that C++ to ``bee_backend``, a native build driver
Unity ships for desktop hosts only. This module does the second job itself, so that the same
build can run on a host Unity has no driver for (a phone):

* ``convert``  runs il2cpp with ``--convert-to-cpp`` only (no ``--compile-cpp``);
* ``build``    compiles the generated C++ and il2cpp's runtime sources (libil2cpp, zlib, the
               Boehm collector) with a clang that targets Android, and links ``libil2cpp.so``.

The compiler and linker flags are the ones Unity's driver uses for an Android Release build of
this engine version (read from its verbose log), with two deliberate differences: the runtime
sources are compiled one file at a time instead of in "lump" files (less memory per compiler),
and no debug information is produced unless asked for (the shipped library is stripped anyway).

The driver is plain standard-library Python. It is incremental and safe to kill: an object is
rebuilt only when its command, its source or a header it read has changed, and it only appears
under its final name once the compiler has finished. It prints ``@progress <done> <total> <name>``
lines for a front end and writes a JSON report with the time and peak memory of every compiler
process and of the link.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import ToolError

# -- flags (Unity 6000.3 Android player, Release) --------------------------------------------

#: Per ABI: flags naming the machine, the clang target, il2cpp's defines for it and the closing flags.
ABIS = {
    "arm64-v8a": {"machine": ("-march=armv8-a",), "target": "aarch64-linux-android25",
                  "defines": ("TARGET_ARM64",),
                  "tail": ("-mllvm", "--dse-memoryssa-defs-per-block-limit=0", "-fstrict-aliasing")},
    "x86_64": {"machine": ("-mtune=skylake", "-m64", "-msse4.2", "-mfpmath=sse", "-msse2", "-mcx16"),
               "target": "x86_64-linux-android25", "defines": (), "tail": ("-fstrict-aliasing",)},
}

_HEAD = ("-D__ANDROID_UNAVAILABLE_SYMBOLS_ARE_WEAK__", "-faddrsig", "-DANDROID", "-DHAVE_INTTYPES_H",
         "-no-canonical-prefixes", "-fomit-frame-pointer")
_WARNINGS = ("-Wswitch", "-Wno-trigraphs", "-Wno-tautological-compare", "-Wno-invalid-offsetof",
             "-Wno-implicitly-unsigned-literal", "-Wno-integer-overflow", "-Wno-shift-negative-value",
             "-Wno-unknown-attributes", "-Wno-implicit-function-declaration", "-Wno-null-conversion",
             "-Wno-missing-declarations", "-Wno-unused-value", "-Wno-pragma-once-outside-header",
             "-Wno-unknown-warning-option", "-Wno-undef-prefix")
_CODE = ("-Os", "-fPIC", "-fno-strict-overflow", "-ffunction-sections", "-fdata-sections", "-fstack-protector",
         "-fmessage-length=0", "-pipe")
_LINK = ("-Wl,--wrap,sigaction", "-Wl,--gc-sections", "-Wl,--fatal-warnings", "-Wl,-soname=libil2cpp.so",
         "-Wl,--no-undefined", "-Wl,--build-id=sha1", "-Wl,-z,relro", "-Wl,-z,noexecstack", "-shared")
_LINK_TAIL = ("-Wl,--icf=safe", "-Wl,-z,max-page-size=16384")
#: How the C++ runtime is linked in. The NDK's driver takes this flag; a clang that is not the
#: NDK's (Termux's, on a phone) has to be told the two static archives itself, see ``Toolchain``.
NDK_CXX_RUNTIME = ("-static-libstdc++",)


def static_cxx_runtime(directory: Path | str) -> tuple[str, ...]:
    """Link flags that name the two static C++ runtime archives of an NDK sysroot by path
    (``<sysroot>/usr/lib/<triple>``). By path, not by ``-L``: that folder also holds a static
    ``libc.a``, and a linker told to search it takes that for ``-lc`` and builds the C library
    into ``libil2cpp.so``, which then cannot be loaded."""
    directory = _posix(directory).rstrip("/")
    return ("-nostdlib++", f"{directory}/libc++_static.a", f"{directory}/libc++abi.a")

_BDWGC_DEFINES = ("GC_NOT_DLL", "HAVE_BOEHM_GC", 'DEFAULT_GC_NAME="BDWGC"', "ALL_INTERIOR_POINTERS=1",
                  "GC_GCJ_SUPPORT=1", "JAVA_FINALIZATION=1", "NO_EXECUTE_PERMISSION=1", "GC_NO_THREADS_DISCOVERY=1",
                  "IGNORE_DYNAMIC_LOADING=1", "GC_DONT_REGISTER_MAIN_STATIC_DATA=1", "GC_VERSION_MAJOR=7",
                  "GC_VERSION_MINOR=7", "GC_VERSION_MICRO=0", "GC_THREADS=1", "USE_MMAP=1", "USE_MUNMAP=1", "NDEBUG")
_BDWGC_SOURCES = ("gc.c", "krait_signal_handler.c")

#: Rough memory need of one compiler process, for ``memory_budget_mb``: a base plus so much per
#: megabyte of source. Measured on this game's generated code with clang 18 at -Os: nearly every
#: file needs 100 to 250 MiB; the exception is il2cpp's invoker table, one C++ file of tens of
#: megabytes that needs about 65 MiB per megabyte (2.4 GiB), or a third of that at -O0.
ESTIMATE_BASE_MB = 100
ESTIMATE_MB_PER_SOURCE_MB = {"c++": 70, "c": 18}


@dataclass(frozen=True)
class Toolchain:
    """A clang that can target Android. ``clang`` is the C++ driver; it compiles C too ("-x c")."""
    clang: Path
    sysroot: Path | None = None       # None: the driver's own (an NDK finds its sysroot itself)
    linker: str = "lld"               # value for -fuse-ld
    extra: tuple[str, ...] = ()       # more flags for every call, e.g. -resource-dir on a phone
    launcher: tuple[str, ...] = ()    # put before the driver, e.g. the system linker on Android
    cxx_runtime: tuple[str, ...] = NDK_CXX_RUNTIME   # link flags for the static C++ runtime
    link_extra: tuple[str, ...] = ()  # more flags for the link only, e.g. -L for the runtime archives

    @staticmethod
    def from_ndk(ndk: Path) -> "Toolchain":
        prebuilt = Path(ndk) / "toolchains" / "llvm" / "prebuilt"
        hosts = sorted(p for p in prebuilt.iterdir() if p.is_dir()) if prebuilt.is_dir() else []
        for host in hosts:
            for name in ("clang++.exe", "clang++"):
                if (host / "bin" / name).is_file():
                    return Toolchain(host / "bin" / name)
        raise ToolError(f"no clang++ under {prebuilt}")

    def driver(self) -> list[str]:
        return [*self.launcher, str(self.clang)]

    def base(self) -> list[str]:
        flags = list(self.extra)
        if self.sysroot is not None:
            flags.append(f"--sysroot={_posix(self.sysroot)}")
        return flags

    def identity(self) -> str:
        try:
            out = subprocess.run([*self.driver(), "--version"], capture_output=True, text=True, timeout=120,
                                 stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise ToolError(f"{self.clang} does not run: {error}") from error
        return out.strip().splitlines()[0] if out.strip() else ""


@dataclass(frozen=True)
class Unit:
    """One source file and how it is compiled."""
    source: Path
    object: Path
    language: str                     # "c" or "c++"
    group: str                        # generated, runtime, zlib, bdwgc
    flags: tuple[str, ...]            # everything between the driver and the output/source arguments

    @property
    def name(self) -> str:
        return self.source.name


def _posix(path: Path | str) -> str:
    return str(path).replace("\\", "/")


def _base_flags(abi: str, language: str, exceptions: bool, defines: tuple[str, ...], includes: list[Path],
           debug_info: bool) -> tuple[str, ...]:
    spec = ABIS[abi]
    flags = [*spec["machine"], *_HEAD]
    if language == "c++":
        flags.append("-std=c++17")
    flags += [*_WARNINGS, "-fvisibility=hidden", "-fexceptions" if exceptions else "-fno-exceptions"]
    if language == "c++":
        flags.append("-fno-rtti")
    flags.append("-funwind-tables")
    if debug_info:
        flags.append("-g")
    flags += _CODE
    flags += [f"-D{define}" for define in defines]
    flags += [f"-I{_posix(path)}" for path in includes]
    flags += ["-target", spec["target"], *spec["tail"]]
    return tuple(flags)


def source_path_maps(il2cpp_root: Path, cpp_dir: Path) -> tuple[str, ...]:
    """``-ffile-prefix-map`` flags for the IL2CPP sources, the generated C++ and the home folder: their
    ``__FILE__`` strings would name this machine's folders (on a PC the player's home folder) in the
    built game (k2c/buildpaths.py). Without a home folder in the environment the other two are
    still mapped. The browser build (``k2c.phoneweb``) uses the same."""
    from . import buildpaths
    folders = {Path(il2cpp_root): "il2cpp", Path(cpp_dir): "cpp"}
    try:
        return tuple(buildpaths.prefix_map_flags(folders))
    except (RuntimeError, KeyError, OSError):
        return tuple(buildpaths.prefix_map_flags(folders, home=cpp_dir))


def plan(cpp_dir: Path, il2cpp_root: Path, obj_dir: Path, abi: str = "arm64-v8a",
         debug_info: bool = False, unoptimized_over_mb: float | None = None) -> list[Unit]:
    """Every source file of ``libil2cpp.so`` with its flags, in a stable order.

    ``unoptimized_over_mb``: generated C++ files larger than this are compiled with -O0. The
    optimizer's memory grows with the size of a file, and one generated file (the invoker table)
    is far larger than the rest; this trades a little speed in that file for the build's peak.
    """
    if abi not in ABIS:
        raise ToolError(f"unknown ABI {abi}")
    cpp_dir, il2cpp_root, obj_dir = Path(cpp_dir), Path(il2cpp_root), Path(obj_dir)
    runtime = il2cpp_root / "libil2cpp"
    external = il2cpp_root / "external"
    if not (runtime / "il2cpp-config.h").is_file():
        raise ToolError(f"il2cpp's runtime sources were not found at {runtime}")
    shared_includes = [runtime / "pch", runtime, external / "baselib" / "Include",
                       runtime / "os" / "ClassLibraryPAL" / "brotli" / "include",
                       external / "baselib" / "Platforms" / "Android" / "Include"]
    common = ("BASELIB_INLINE_NAMESPACE=il2cpp_baselib", "IL2CPP_MONO_DEBUGGER_DISABLED", "RUNTIME_IL2CPP",
              *ABIS[abi]["defines"])
    generated_defines = (*common, "HAVE_BDWGC_GC", "NDEBUG")
    runtime_defines = (*common, "GC_NOT_DLL", "IL2CPP_DEFAULT_DATA_DIR_PATH=Data", "NDEBUG")
    generated_includes = [cpp_dir, *shared_includes]
    runtime_includes = [external / "bdwgc" / "include", *shared_includes]

    def language(path: Path) -> str:
        return "c" if path.suffix == ".c" else "c++"

    maps = source_path_maps(il2cpp_root, cpp_dir)

    def _flags(*arguments) -> tuple[str, ...]:
        return _base_flags(*arguments) + maps

    units: list[Unit] = []
    generated = sorted(p for p in cpp_dir.rglob("*") if p.suffix in (".cpp", ".c") and p.is_file())
    if not generated:
        raise ToolError(f"no generated C++ in {cpp_dir}: run the conversion first")
    for source in generated:
        name = "__".join(source.relative_to(cpp_dir).with_suffix("").parts)
        flags = _flags(abi, language(source), True, generated_defines, generated_includes, debug_info)
        if (unoptimized_over_mb is not None and language(source) == "c++"
                and source.stat().st_size > unoptimized_over_mb * 2**20):
            flags = tuple("-O0" if flag == "-Os" else flag for flag in flags)
        units.append(Unit(source, obj_dir / "generated" / f"{name}.o", language(source), "generated", flags))
    sources = sorted(p for p in runtime.rglob("*") if p.suffix in (".cpp", ".c") and p.is_file()
                     and p.relative_to(runtime).parts[0] != "pch")
    sources.append(external / "xamarin-android" / "xamarin_getifaddrs.c")
    for source in sources:
        name = "__".join(source.relative_to(il2cpp_root).with_suffix("").parts)
        units.append(Unit(source, obj_dir / "runtime" / f"{name}.o", language(source), "runtime",
                          _flags(abi, language(source), True, runtime_defines, runtime_includes, debug_info)))
    for source in sorted((external / "zlib").glob("*.c")):
        units.append(Unit(source, obj_dir / "zlib" / f"{source.stem}.o", "c", "zlib",
                          _flags(abi, "c", False, ("NDEBUG",), [], debug_info)))
    bdwgc = external / "bdwgc"
    for name in _BDWGC_SOURCES:
        units.append(Unit(bdwgc / "extra" / name, obj_dir / "bdwgc" / f"{Path(name).stem}.o", "c", "bdwgc",
                          _flags(abi, "c", True, _BDWGC_DEFINES, [bdwgc / "libatomic_ops" / "src", bdwgc / "include"],
                                 debug_info)))
    missing = [str(unit.source) for unit in units if not unit.source.is_file()]
    if missing:
        raise ToolError("il2cpp runtime sources are missing: " + ", ".join(missing[:5]))
    return units


def compile_command(toolchain: Toolchain, unit: Unit, output: Path | None = None,
                    depfile: Path | None = None) -> list[str]:
    command = [*toolchain.driver(), *toolchain.base(), *unit.flags, "-o", _posix(output or unit.object)]
    if depfile is not None:
        # -MV: paths with spaces are quoted instead of escaped, which also survives Windows paths.
        command += ["-MMD", "-MV", "-MF", _posix(depfile)]
    return command + ["-c", "-x", unit.language, _posix(unit.source)]


def link_arguments(toolchain: Toolchain, abi: str, objects: list[Path], libraries: list[Path], output: Path,
                   debug_info: bool = False, threads: int | None = None) -> list[str]:
    """Arguments for the link (they go into a response file: there are over a thousand objects)."""
    spec = ABIS[abi]
    # -no-canonical-prefixes, as in every compile call: a driver started through a link (the
    # patcher app's ``files/tools/tc/bin/clang++``) must look for ``ld.lld`` beside the link, not
    # beside the file the link names; without it such a driver answers "invalid linker name".
    arguments = [*toolchain.base(), "-no-canonical-prefixes", *spec["machine"], "-target", spec["target"],
                 "-fvisibility=hidden", "-fexceptions", "-fno-rtti", "-funwind-tables", "-fPIC", "-o", _posix(output)]
    arguments += [_posix(path) for path in objects]
    arguments += [f"-fuse-ld={toolchain.linker}", *_LINK, *toolchain.cxx_runtime, *_LINK_TAIL, *toolchain.link_extra]
    if not debug_info:
        arguments.append("-Wl,--strip-all")
    if threads:
        arguments.append(f"-Wl,--threads={threads}")
    arguments += [_posix(path) for path in libraries]
    arguments.append("-llog")
    return arguments


# -- running a tool and measuring it -------------------------------------------------------

@dataclass
class Measured:
    returncode: int
    seconds: float
    cpu_seconds: float | None = None
    peak_rss: int | None = None       # bytes; on Windows the first process only
    peak_commit: int | None = None    # bytes, the whole process tree (Windows only)

    @property
    def peak(self) -> int | None:
        """The larger of the two memory peaks: what the step needed."""
        values = [v for v in (self.peak_rss, self.peak_commit) if v]
        return max(values) if values else None

    def as_dict(self) -> dict:
        return {"seconds": round(self.seconds, 3), "cpu_seconds": None if self.cpu_seconds is None else
                round(self.cpu_seconds, 3), "peak_rss": self.peak_rss, "peak_commit": self.peak_commit}


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    class _BasicAccounting(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    class _BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount",
                                                             "OtherOperationCount", "ReadTransferCount",
                                                             "WriteTransferCount", "OtherTransferCount")]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p]
    _k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _wait_measured(proc: subprocess.Popen, started: float) -> Measured:
        job = _k32.CreateJobObjectW(None, None)
        in_job = bool(job) and bool(_k32.AssignProcessToJobObject(job, int(proc._handle)))
        try:
            proc.wait()
            measured = Measured(proc.returncode, time.monotonic() - started)
            counters = _MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if _k32.K32GetProcessMemoryInfo(int(proc._handle), ctypes.byref(counters), counters.cb):
                measured.peak_rss = counters.PeakWorkingSetSize
                measured.peak_commit = counters.PeakPagefileUsage
            if in_job:
                limits, accounting = _ExtendedLimit(), _BasicAccounting()
                if _k32.QueryInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None):
                    measured.peak_commit = max(measured.peak_commit or 0, limits.PeakJobMemoryUsed)
                if _k32.QueryInformationJobObject(job, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None):
                    measured.cpu_seconds = (accounting.TotalUserTime + accounting.TotalKernelTime) / 1e7
            return measured
        finally:
            if job:
                _k32.CloseHandle(job)
else:
    def _wait_measured(proc: subprocess.Popen, started: float) -> Measured:
        # wait4 reports the child together with the descendants it waited for (the linker).
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        scale = 1 if sys.platform == "darwin" else 1024
        return Measured(proc.returncode, time.monotonic() - started, usage.ru_utime + usage.ru_stime,
                        usage.ru_maxrss * scale)


_running: set[subprocess.Popen] = set()
_running_lock = threading.Lock()


#: Exit codes that say the tool itself crashed (a fault inside it or its runtime) and was not
#: stopped or refused its input: killed by SIGILL, SIGABRT, SIGBUS or SIGSEGV (as Python reports
#: it, and as a shell does: 128 + the signal), and Windows' access violation and illegal instruction.
CRASH_CODES = frozenset({-4, -6, -7, -11, 132, 134, 135, 139, 0xC0000005, 0xC000001D,
                         0xC0000005 - (1 << 32), 0xC000001D - (1 << 32)})

#: How often a tool on the .NET runtime is run when it crashes. Seen on a phone (2026-12-08):
#: il2cpp's conversion died with SIGSEGV inside the runtime in its first seconds, in a build whose
#: other .NET steps ran, on a device where the same conversion had run before.
CRASH_TRIES = 3


def crashed(returncode: int) -> bool:
    return returncode in CRASH_CODES


def run_measured(command: list[str], log: Path | None = None, cwd: Path | None = None,
                 env: dict | None = None, crash_tries: int = 1, say=None) -> Measured:
    """Run a tool to its end; its output goes to ``log``. Returns its time and peak memory.

    ``crash_tries``: how many times the tool is run in all when it crashes (``crashed``). The
    output of a crashed run is kept beside the log as ``<log>.crash<N>``; a tool that was stopped
    (killed) or that failed with an exit code of its own is not run again.
    """
    for attempt in range(1, max(1, crash_tries) + 1):
        measured = _run_measured_once(command, log, cwd, env)
        if attempt >= crash_tries or not crashed(measured.returncode):
            return measured
        if log:
            try:
                os.replace(log, f"{log}.crash{attempt}")
            except OSError:
                pass
        (say or print)(f"{Path(str(command[0])).name} crashed (exit code {measured.returncode}); "
                       f"starting it again, run {attempt + 1} of {crash_tries}", flush=True)
    return measured


def _run_measured_once(command: list[str], log: Path | None = None, cwd: Path | None = None,
                       env: dict | None = None) -> Measured:
    started = time.monotonic()
    handle = open(log, "w", encoding="utf-8", errors="replace") if log else subprocess.DEVNULL
    try:
        try:
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL)
        except OSError as error:
            raise ToolError(f"{command[0]} does not start: {error}") from error
        with _running_lock:
            _running.add(proc)
        try:
            return _wait_measured(proc, started)
        finally:
            with _running_lock:
                _running.discard(proc)
    finally:
        if log:
            handle.close()


def _stop_running() -> None:
    with _running_lock:
        for proc in list(_running):
            try:
                proc.kill()
            except OSError:
                pass


# -- what is up to date ------------------------------------------------------------------------

class Digests:
    """Content digests of files, remembered between runs by size and modification time."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        self._known: dict[str, list] = {}
        if path and path.is_file():
            try:
                self._known = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._known = {}

    def of(self, path: Path | str) -> str | None:
        key = _posix(path)
        try:
            stat = os.stat(key)
        except OSError:
            return None
        with self._lock:
            known = self._known.get(key)
        if known and known[0] == stat.st_size and known[1] == stat.st_mtime_ns:
            return known[2]
        digest = hashlib.blake2b(digest_size=16)
        with open(key, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        with self._lock:
            self._known[key] = [stat.st_size, stat.st_mtime_ns, digest.hexdigest()]
        return digest.hexdigest()

    def save(self) -> None:
        if self.path:
            with self._lock:
                text = json.dumps(self._known)
            _write_atomic(self.path, text)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def parse_depfile(text: str) -> list[str]:
    """Prerequisites from a clang ``-MV`` dependency file."""
    _, _, rest = text.replace("\\\r\n", " ").replace("\\\n", " ").partition(": ")
    return [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', rest)]


def command_key(identity: str, command: list[str]) -> str:
    return hashlib.blake2b(json.dumps([identity, command]).encode("utf-8"), digest_size=16).hexdigest()


def is_current(unit: Unit, key: str, digests: Digests) -> bool:
    """True when the object exists and was built by this command from these file contents."""
    stamp = unit.object.with_suffix(".json")
    if not unit.object.is_file() or not stamp.is_file():
        return False
    try:
        state = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if state.get("key") != key:
        return False
    return all(digests.of(path) == digest for path, digest in state.get("inputs", {}).items())


def estimate_mb(unit: Unit) -> float:
    try:
        size = unit.source.stat().st_size
    except OSError:
        size = 0
    per_mb = ESTIMATE_MB_PER_SOURCE_MB[unit.language] / (3 if "-O0" in unit.flags else 1)
    return ESTIMATE_BASE_MB + per_mb * size / 2**20


# -- the build -------------------------------------------------------------------------------

@dataclass
class _Scheduler:
    """Hands out units, largest first, keeping the estimated memory of running ones in budget."""
    pending: list[tuple[float, Unit]]
    budget_mb: float | None
    in_use: float = 0.0
    running: int = 0
    failed: bool = False
    condition: threading.Condition = field(default_factory=threading.Condition)

    def take(self) -> tuple[float, Unit] | None:
        with self.condition:
            while True:
                if self.failed or not self.pending:
                    return None
                for index, (need, unit) in enumerate(self.pending):
                    if self.budget_mb is None or self.running == 0 or self.in_use + need <= self.budget_mb:
                        del self.pending[index]
                        self.in_use += need
                        self.running += 1
                        return need, unit
                self.condition.wait()

    def give_back(self, need: float, ok: bool) -> None:
        with self.condition:
            self.in_use -= need
            self.running -= 1
            self.failed = self.failed or not ok
            self.condition.notify_all()

    def stop(self) -> None:
        with self.condition:
            self.failed = True
            self.condition.notify_all()


def build(cpp_dir: Path, il2cpp_root: Path, out_so: Path, work: Path, toolchain: Toolchain,
          libraries: list[Path], abi: str = "arm64-v8a", jobs: int | None = None, debug_info: bool = False,
          link_threads: int | None = None, memory_budget_mb: float | None = None, report: Path | None = None,
          say=print, unoptimized_over_mb: float | None = None, steps: tuple[str, ...] = ("compile", "link")) -> dict:
    """Compile and link ``libil2cpp.so``. Returns the report (also written to ``report``).

    ``steps``: ``("compile",)`` stops before the link and ``("link",)`` only links (every object
    must be current), for a front end that shows the two as separate stages. The report is
    written in every case, also when the link fails, so the per-file figures are never lost.
    """
    work, out_so = Path(work), Path(out_so)
    jobs = max(1, jobs or os.cpu_count() or 2)
    unknown = set(steps) - {"compile", "link"}
    if unknown or not steps:
        raise ToolError(f"unknown build steps {sorted(unknown) or list(steps)}: expected compile, link")
    units = plan(cpp_dir, il2cpp_root, work / "obj", abi, debug_info, unoptimized_over_mb)
    identity = toolchain.identity()
    digests = Digests(work / "digests.json")
    total = len(units) + (1 if "link" in steps else 0)
    started = time.monotonic()

    keys = {unit: command_key(identity, compile_command(toolchain, unit)) for unit in units}
    stale = [unit for unit in units if not is_current(unit, keys[unit], digests)]
    if stale and "compile" not in steps:
        digests.save()
        raise ToolError(f"{len(stale)} of {len(units)} files are not compiled yet (first: {stale[0].name}): "
                        "run the compile step first")
    done = len(units) - len(stale)
    records: dict[Unit, dict] = {}
    lock = threading.Lock()
    errors: list[str] = []
    if done:
        print(f"@progress {done} {total} up-to-date", flush=True)
    say(f"native: {len(units)} files, {len(stale)} to compile with {jobs} at a time"
        + (f" within {memory_budget_mb:.0f} MiB" if memory_budget_mb else ""))

    scheduler = _Scheduler(sorted(((estimate_mb(unit), unit) for unit in stale), key=lambda item: -item[0]),
                           memory_budget_mb)

    def compile_one(unit: Unit) -> bool:
        nonlocal done
        unit.object.parent.mkdir(parents=True, exist_ok=True)
        partial = unit.object.with_suffix(".o.part")
        depfile = unit.object.with_suffix(".d")
        log = unit.object.with_suffix(".log")
        measured = run_measured(compile_command(toolchain, unit, partial, depfile), log)
        if measured.returncode != 0:
            tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:])
            with lock:
                errors.append(f"{unit.source}: the compiler exited with {measured.returncode}\n{tail}")
            partial.unlink(missing_ok=True)
            return False
        inputs = {_posix(unit.source): digests.of(unit.source)}
        if depfile.is_file():
            for path in parse_depfile(depfile.read_text(encoding="utf-8", errors="replace")):
                inputs[_posix(path)] = digests.of(path)
            depfile.unlink()
        if log.is_file() and log.stat().st_size == 0:
            log.unlink()
        os.replace(partial, unit.object)
        _write_atomic(unit.object.with_suffix(".json"), json.dumps({"key": keys[unit], "inputs": inputs}))
        with lock:
            done += 1
            records[unit] = measured.as_dict()
            print(f"@progress {done} {total} {unit.name}", flush=True)
        return True

    def worker() -> None:
        while True:
            taken = scheduler.take()
            if taken is None:
                return
            need, unit = taken
            ok = False
            try:
                ok = compile_one(unit)
            except Exception as error:  # a worker must always give its share back
                with lock:
                    errors.append(f"{unit.source}: {error}")
            finally:
                scheduler.give_back(need, ok)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(jobs, max(1, len(stale))))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            while thread.is_alive():
                thread.join(0.5)
    except KeyboardInterrupt:
        scheduler.stop()
        _stop_running()
        digests.save()
        raise
    compile_seconds = time.monotonic() - started
    digests.save()
    if errors:
        raise ToolError(f"{len(errors)} file(s) did not compile. First:\n{errors[0]}")

    def write_report(link_record: dict, relinked: bool) -> dict:
        unit_reports = []
        for unit in units:
            entry = {"source": _posix(unit.source), "group": unit.group, "language": unit.language,
                     "source_bytes": unit.source.stat().st_size, "object_bytes": unit.object.stat().st_size,
                     "skipped": unit not in records}
            entry.update(records.get(unit, {}))
            unit_reports.append(entry)
        compiled = [entry for entry in unit_reports if not entry["skipped"]]
        result = {
            "abi": abi, "jobs": jobs, "debug_info": debug_info, "memory_budget_mb": memory_budget_mb,
            "unoptimized_over_mb": unoptimized_over_mb, "steps": list(steps),
            "toolchain": identity, "files": len(units), "compiled": len(compiled),
            "compile_seconds": round(compile_seconds, 1),
            "compile_cpu_seconds": round(sum(entry.get("cpu_seconds") or 0 for entry in compiled), 1),
            "compile_peak_bytes": max((max(entry.get("peak_rss") or 0, entry.get("peak_commit") or 0)
                                       for entry in compiled), default=0),
            "link": link_record, "relinked": relinked,
            "library": _posix(out_so), "library_bytes": out_so.stat().st_size if out_so.is_file() else None,
            "seconds": round(time.monotonic() - started, 1), "units": unit_reports,
        }
        if report:
            _write_atomic(Path(report), json.dumps(result, indent=1) + "\n")
        return result

    if "link" not in steps:
        result = write_report({"skipped": True, "not_run": True}, False)
        say(f"native: compiled {result['compiled']} of {len(units)} files in {compile_seconds:.0f} s; not linked yet")
        return result

    # link
    objects = [unit.object for unit in units]
    link_key = command_key(identity, link_arguments(toolchain, abi, objects, libraries, out_so, debug_info,
                                                    link_threads) + [keys[unit] for unit in units]
                           + [digests.of(path) or "" for path in libraries])
    link_stamp = work / "link.json"
    link_record: dict = {"skipped": True}
    relinked = not (out_so.is_file() and not stale and link_stamp.is_file()
                    and json.loads(link_stamp.read_text(encoding="utf-8")).get("key") == link_key)
    if relinked:
        out_so.parent.mkdir(parents=True, exist_ok=True)
        partial = out_so.with_name(out_so.name + ".part")
        response = work / "link.rsp"
        response.write_text("\n".join(f'"{argument}"' for argument in link_arguments(
            toolchain, abi, objects, libraries, partial, debug_info, link_threads)) + "\n", encoding="utf-8")
        measured = run_measured([*toolchain.driver(), f"@{_posix(response)}"], work / "link.log")
        if measured.returncode != 0:
            partial.unlink(missing_ok=True)
            failed = measured.as_dict()
            failed["failed"] = measured.returncode
            write_report(failed, True)
            tail = "\n".join((work / "link.log").read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
            raise ToolError(f"linking libil2cpp.so failed with exit code {measured.returncode} "
                            f"(log: {work / 'link.log'}):\n{tail}")
        os.replace(partial, out_so)
        _write_atomic(link_stamp, json.dumps({"key": link_key}))
        link_record = measured.as_dict()
    print(f"@progress {total} {total} {out_so.name}", flush=True)

    result = write_report(link_record, relinked)
    say(f"native: {out_so.name} {result['library_bytes'] / 2**20:.1f} MiB; compiled {result['compiled']} of "
        f"{len(units)} files in {compile_seconds:.0f} s"
        + ("" if not relinked else f", linked in {link_record.get('seconds', 0):.0f} s"))
    return result


# -- conversion and the whole step ---------------------------------------------------------

def convert(editor, linked: Path, work: Path, abi: str = "arm64-v8a", jobs: int | None = None,
            incremental_gc_ms: int | None = None, extra: list[str] | None = None, env: dict | None = None,
            log: Path | None = None, named_assemblies: bool = False) -> Measured:
    """Run il2cpp's conversion to C++ only: ``work/cpp`` and ``work/data`` are written, nothing is compiled.

    ``named_assemblies``: name every assembly (``--assembly=``, sorted without regard to case)
    instead of giving the folder. The tool takes a folder's assemblies in the order the file
    system lists them, which differs between hosts; named in this order, a Linux or Android host
    writes the C++ and metadata a Windows host writes (docs/patchers/phone-patcher-tools.md).
    """
    from . import il2cpp
    from .unity import ABI_ARCHITECTURE

    work, linked = Path(work).resolve(), Path(linked).resolve()
    log = Path(log or work / "il2cpp-convert.log")
    if named_assemblies:
        source = [f"--assembly={path}" for path in sorted(linked.glob("*.dll"), key=lambda p: p.name.lower())]
        if not source:
            raise ToolError(f"no assemblies in {linked}: run UnityLinker first")
    else:
        source = [f"--directory={linked}"]
    arguments = ["--convert-to-cpp", "--emit-null-checks", "--enable-array-bounds-check",
                 f"--dotnetprofile={il2cpp.PROFILE}", "--platform=Android", f"--architecture={ABI_ARCHITECTURE[abi]}",
                 "--configuration=Release", f"--generatedcppdir={work / 'cpp'}", f"--data-folder={work / 'data'}",
                 *source, f"--jobs={jobs or os.cpu_count() or 4}", "--verbose"]
    if incremental_gc_ms:
        arguments.append(f"--incremental-g-c-time-slice={incremental_gc_ms}")
    arguments += list(extra or [])
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [str(editor.deploy_tool("il2cpp")), il2cpp._response_file(log.with_suffix(".rsp"), arguments)]
    measured = run_measured(command, log, env=env, crash_tries=CRASH_TRIES)
    if measured.returncode != 0:
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:])
        raise ToolError(f"il2cpp's conversion failed with exit code {measured.returncode} (log: {log}):\n{tail}")
    return measured


#: Values il2cpp accepts for ``--generics-option`` that this driver has been built with.
GENERICS_OPTIONS = ("EnableFullSharing",)


@dataclass(frozen=True)
class StepOptions:
    """How ``build_il2cpp`` runs: settings the build command has no arguments for.

    They come from the environment, so a host with little memory (or the phone patcher) can set
    them without another code path:

    ``K2C_NATIVE_JOBS``                 compilers at a time (default: processor count)
    ``K2C_NATIVE_MEMORY_MB``            hold back files so the running compilers' estimated memory
                                        stays under this
    ``K2C_NATIVE_LINK_THREADS``         threads for the linker
    ``K2C_NATIVE_CONVERT_JOBS``         jobs for the conversion to C++ (default: the compile jobs)
    ``K2C_NATIVE_LOW_MEMORY``           1: the converter runs with the workstation collector
                                        (about a third less memory, three times the time)
    ``K2C_NATIVE_GENERICS``             il2cpp's ``--generics-option``, e.g. ``EnableFullSharing``:
                                        one shared body per generic method (less C++, a smaller
                                        library)
    ``K2C_NATIVE_UNOPTIMIZED_OVER_MB``  compile generated C++ files larger than this with -O0

    The last two change the library that is built; ``output_key`` names them for the build's cache.
    """
    jobs: int | None = None
    memory_budget_mb: float | None = None
    link_threads: int | None = None
    convert_jobs: int | None = None
    low_memory_convert: bool = False
    generics: str | None = None
    unoptimized_over_mb: float | None = None

    @staticmethod
    def from_environment(environ=None) -> "StepOptions":
        environ = os.environ if environ is None else environ

        def number(name: str, kind):
            text = (environ.get(name) or "").strip()
            if not text:
                return None
            try:
                value = kind(text)
            except ValueError:
                raise ToolError(f"{name}={text!r} is not a number") from None
            if value <= 0:
                raise ToolError(f"{name}={text!r} must be above zero")
            return value

        generics = (environ.get("K2C_NATIVE_GENERICS") or "").strip() or None
        if generics is not None and generics not in GENERICS_OPTIONS:
            raise ToolError(f"K2C_NATIVE_GENERICS={generics!r}: expected one of {', '.join(GENERICS_OPTIONS)}")
        return StepOptions(
            jobs=number("K2C_NATIVE_JOBS", int), memory_budget_mb=number("K2C_NATIVE_MEMORY_MB", float),
            link_threads=number("K2C_NATIVE_LINK_THREADS", int),
            convert_jobs=number("K2C_NATIVE_CONVERT_JOBS", int),
            low_memory_convert=(environ.get("K2C_NATIVE_LOW_MEMORY") or "").strip() not in ("", "0"),
            generics=generics, unoptimized_over_mb=number("K2C_NATIVE_UNOPTIMIZED_OVER_MB", float))

    def output_key(self) -> str:
        """The settings that change the built library (the others only change how it is built)."""
        return f"generics={self.generics or 'default'};unoptimized_over_mb={self.unoptimized_over_mb or 0:g}"

    def convert_arguments(self) -> list[str]:
        return [f"--generics-option={self.generics}"] if self.generics else []

    def convert_environment(self, environ=None) -> dict | None:
        if not self.low_memory_convert:
            return None
        return dict(os.environ if environ is None else environ, DOTNET_gcServer="0")


def _fresh_cpp_folder(work: Path, key: str) -> None:
    """Empty ``work/cpp`` when the conversion's settings changed since it was filled.

    Every C++ file in that folder is compiled, and il2cpp writes fewer files with shared generics
    than without: files left from a conversion with other settings must not stay.
    """
    stamp = work / "convert-options.txt"
    if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == key:
        return
    if stamp.is_file() or (work / "cpp").is_dir():
        shutil.rmtree(work / "cpp", ignore_errors=True)
        shutil.rmtree(work / "data", ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    _write_atomic(stamp, key + "\n")


def build_il2cpp(data_dir: Path, out: Path, work: Path, editor=None, sdk=None, abi: str = "arm64-v8a",
                 overrides: dict[str, Path] | None = None, link_xml: list[Path] | None = None,
                 jobs: int | None = None, say=print, options: StepOptions | None = None) -> dict:
    """The same step as ``il2cpp.build`` (same inputs, outputs and summary), with this driver."""
    from . import il2cpp
    from .androidsdk import AndroidSdk
    from .unity import UnityEditor, data_unity_version

    options = options or StepOptions.from_environment()
    jobs = jobs or options.jobs
    data_dir, out, work = Path(data_dir), Path(out), Path(work)
    version = data_unity_version(data_dir)
    editor = editor or UnityEditor.locate(version)
    sdk = sdk or AndroidSdk.locate()
    work.mkdir(parents=True, exist_ok=True)

    say(f"il2cpp: Unity {version}, {abi}, class libraries {il2cpp.PROFILE}, own build driver"
        + (f", generics {options.generics}" if options.generics else ""))
    staged = il2cpp.stage(data_dir / "Managed", il2cpp.listed_assemblies(data_dir), editor, work / "staged", overrides)
    link_seconds = il2cpp.link(editor, staged, work / "linked", work / "unitylinker.log", abi, link_xml)
    linked = sorted(p.name for p in (work / "linked").glob("*.dll"))
    missing = sorted(set(staged.roots) - set(linked))
    if missing:
        raise ToolError(f"UnityLinker dropped assemblies that must be kept: {', '.join(missing)}")
    say(f"il2cpp: UnityLinker kept {len(linked)} assemblies in {link_seconds:.0f} s")

    _fresh_cpp_folder(work, f"{abi};{options.convert_arguments()}")
    converted = convert(editor, work / "linked", work, abi, options.convert_jobs or jobs,
                        il2cpp.incremental_gc_slice(data_dir), options.convert_arguments(),
                        options.convert_environment())
    say(f"il2cpp: converted to C++ in {converted.seconds:.0f} s")
    so = out / "lib" / abi / "libil2cpp.so"
    native = build(work / "cpp", editor.il2cpp_root, so, work / "native", Toolchain.from_ndk(sdk.ndk(editor.expected_ndk)),
                   [editor.android_static_libs(abi) / "baselib.a"], abi, jobs, link_threads=options.link_threads,
                   memory_budget_mb=options.memory_budget_mb, report=work / "native-report.json", say=say,
                   unoptimized_over_mb=options.unoptimized_over_mb)
    metadata = work / "data" / "Metadata" / "global-metadata.dat"
    if not metadata.is_file():
        raise ToolError(f"il2cpp reported success but {metadata} is missing")
    managed_out = out / "Data" / "Managed"
    shutil.rmtree(managed_out, ignore_errors=True)
    shutil.copytree(work / "data", managed_out)

    summary = {
        "unity": version, "abi": abi, "profile": il2cpp.PROFILE, "ndk": sdk.ndk(editor.expected_ndk).name,
        "driver": "own", "options": options.output_key(),
        "assemblies": linked, "roots": staged.roots, "skipped": staged.skipped,
        "metadata_version": il2cpp.metadata_version(metadata),
        "libil2cpp_bytes": so.stat().st_size, "metadata_bytes": metadata.stat().st_size,
        "seconds": {"link": round(link_seconds), "convert": round(converted.seconds),
                    "compile": round(native["seconds"]),
                    "convert_and_compile": round(converted.seconds + native["seconds"])},
    }
    (out / "il2cpp.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.nativebuild", description=__doc__.splitlines()[0])
    parser.add_argument("--cpp", required=True, type=Path, help="C++ written by il2cpp --convert-to-cpp")
    parser.add_argument("--il2cpp-root", required=True, type=Path,
                        help="the editor's il2cpp folder (holds libil2cpp and external)")
    parser.add_argument("--out", required=True, type=Path, help="libil2cpp.so to write")
    parser.add_argument("--work", required=True, type=Path, help="folder for objects and state")
    parser.add_argument("--library", action="append", type=Path, default=[], metavar="FILE",
                        help="static library to link in (Unity's baselib.a for the ABI); may repeat")
    tool = parser.add_mutually_exclusive_group(required=True)
    tool.add_argument("--ndk", type=Path, help="Android NDK to take clang from")
    tool.add_argument("--clang", type=Path, help="a clang++ that targets Android (another host's toolchain)")
    parser.add_argument("--sysroot", type=Path, help="sysroot for --clang (an NDK finds its own)")
    parser.add_argument("--linker", default="lld", help="value for -fuse-ld (default: lld)")
    parser.add_argument("--tool-flag", action="append", default=[], metavar="FLAG",
                        help="extra flag for every compiler and linker call; may repeat")
    parser.add_argument("--launcher", action="append", default=[], metavar="WORD",
                        help="word put before the compiler on every call (a program that starts it); may repeat")
    parser.add_argument("--abi", default="arm64-v8a", choices=sorted(ABIS))
    parser.add_argument("--jobs", type=int, help="compilers at a time (default: processor count)")
    parser.add_argument("--memory-budget-mb", type=float,
                        help="hold back files so the estimated memory of running compilers stays under this")
    parser.add_argument("--link-threads", type=int, help="threads for the linker (default: its own choice)")
    parser.add_argument("--debug-info", action="store_true", help="compile with -g and do not strip")
    parser.add_argument("--unoptimized-over-mb", type=float, metavar="MB",
                        help="compile generated C++ files larger than this with -O0 (the invoker table: "
                             "a third of the memory, a little slower at run time)")
    parser.add_argument("--report", type=Path, help="JSON report (default: <work>/report.json)")
    parser.add_argument("--cxx-runtime-dir", type=Path, metavar="DIR",
                        help="link libc++_static.a and libc++abi.a from this folder by path instead of "
                             "-static-libstdc++ (a clang that is not the NDK's; <sysroot>/usr/lib/<triple>)")
    parser.add_argument("--link-flag", action="append", default=[], metavar="FLAG",
                        help="extra flag for the link only; may repeat")
    parser.add_argument("--step", action="append", choices=("compile", "link"),
                        help="do only this step; may repeat (default: both)")
    args = parser.parse_args(argv)
    toolchain = Toolchain.from_ndk(args.ndk) if args.ndk else Toolchain(args.clang)
    toolchain = Toolchain(toolchain.clang, args.sysroot, args.linker, tuple(args.tool_flag), tuple(args.launcher),
                          static_cxx_runtime(args.cxx_runtime_dir) if args.cxx_runtime_dir else NDK_CXX_RUNTIME,
                          tuple(args.link_flag))
    try:
        build(args.cpp, args.il2cpp_root, args.out, args.work, toolchain, args.library, args.abi, args.jobs,
              args.debug_info, args.link_threads, args.memory_budget_mb, args.report or args.work / "report.json",
              unoptimized_over_mb=args.unoptimized_over_mb, steps=tuple(args.step or ("compile", "link")))
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("stopped; run the same command again to continue", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
