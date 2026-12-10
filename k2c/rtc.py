# SPDX-License-Identifier: AGPL-3.0-or-later
"""The native library for direct connections between players (WebRTC data channels).

    python -m k2c rtc build              # fetch what is missing, build every target, check the results
    python -m k2c rtc build --target windows-x64
    python -m k2c rtc fetch              # only fetch and verify the sources
    python -m k2c rtc check              # only check the libraries already built
    python -m k2c rtc clean              # delete the build trees (sources and libraries stay)

One shared library per target, ``k2c_rtc.dll`` (Windows x64, MSVC) and ``libk2c_rtc.so``
(Android arm64-v8a and x86_64, NDK r27c), holding libdatachannel with libjuice (ICE), usrsctp
(SCTP) and Mbed TLS (DTLS), plus our own shim (``port/native/rtc/``), which is the only thing it
exports. See docs/research/direct-path-experiments.md.

Sources are fetched from the upstream projects at the pinned commits below (git, verified by
commit id and by a SHA-256 over the files checked out) or as the upstream release archive
(verified by its published SHA-256), into ``tools/src/rtc/`` (git-ignored). Nothing is committed
and nothing prebuilt is downloaded. Build trees go to ``work/rtc/build/``, the libraries and a
report to ``work/rtc/lib/``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import buildpaths, layout
from .androidsdk import AndroidSdk, ToolError

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "tools" / "src" / "rtc"
WORK = ROOT / "work" / "rtc"
BUILD = WORK / "build"
LIB = WORK / "lib"
SHIM = layout.NATIVE / "rtc"
#: The NDK the Unity player of the game's line is built with (k2c/unity.py, NDK_FOR_UNITY_LINE).
NDK = "27.2.12479018"
ANDROID_API = 25
#: At most this many compiler jobs, so a build leaves memory and cores for other programs.
DEFAULT_JOBS = 4


@dataclass(frozen=True)
class GitPin:
    """A repository at one commit. ``tree_sha256`` is over the checked-out files (see _tree_digest)."""
    name: str
    url: str
    ref: str             # the tag or branch the commit belongs to, for people
    commit: str
    tree_sha256: str
    licence: str         # licence file(s) in the tree


@dataclass(frozen=True)
class ArchivePin:
    name: str
    url: str
    sha256: str
    top: str             # the folder the archive unpacks to
    licence: str


#: libdatachannel v0.25.0 and the dependencies it pins itself (its .gitmodules and submodule
#: commits at that tag). usrsctp is libdatachannel's own fork of sctplab/usrsctp: upstream pins it,
#: and it carries fixes (use-after-free on close and on partial delivery, CMake 4) that sctplab's
#: master does not have. libsrtp and nlohmann/json are not fetched: they are only for media and the
#: examples, which this build leaves out.
GIT_PINS = (
    GitPin("libdatachannel", "https://github.com/paullouisageneau/libdatachannel.git", "v0.25.0",
           "af4d275e6a61ba3da7ed83dec8d2edb63f51a2bc",
           "29f9cb5cc94264dc6d777de4f7c58be00726d69952c8026b69f9cd073846ae61", "LICENSE"),
    GitPin("libjuice", "https://github.com/paullouisageneau/libjuice.git", "submodule of libdatachannel v0.25.0",
           "9924b454794e00237192c799b7d07d9c7b00af2e",
           "010cc1d65ca865bf2830d8a53ad36ef866f2bd800a8d00bc1e0c4a0407586239", "LICENSE"),
    GitPin("usrsctp", "https://github.com/paullouisageneau/usrsctp.git", "submodule of libdatachannel v0.25.0",
           "6a768c4618ca2442cfda21064075f84ff94c1863",
           "11cf5231970dbbeccf862d35d9ce4cbe1de0c08c74ae80e56ffe451018a3ab4f", "LICENSE.md"),
    GitPin("plog", "https://github.com/SergiusTheBest/plog.git", "submodule of libdatachannel v0.25.0",
           "94899e0b926ac1b0f4750bfbd495167b4a6ae9ef",
           "09d92c15a87a0567ceeef2446cdb0f10e35858a3f58aa34e148e9356ea23f5a1", "LICENSE"),
)
#: Mbed TLS 3.6 LTS from its release archive, which carries the generated sources (the git tag needs
#: a submodule and Python to make some of them). SHA-256 as published beside the release.
ARCHIVE_PINS = (
    ArchivePin("mbedtls", "https://github.com/Mbed-TLS/mbedtls/releases/download/mbedtls-3.6.8/mbedtls-3.6.8.tar.bz2",
               "bc54b818e87f49c0b3281dd85d24adaede0e63b4e822e3fbd49c005a38b9595b", "mbedtls-3.6.8", "LICENSE"),
)
#: Where each fetched project goes inside libdatachannel's tree (its submodule paths).
SUBMODULE_PATHS = {"libjuice": "deps/libjuice", "usrsctp": "deps/usrsctp", "plog": "deps/plog"}

TARGETS = ("windows-x64", "android-arm64-v8a", "android-x86_64")
LIBRARY = {"windows-x64": "k2c_rtc.dll", "android-arm64-v8a": "libk2c_rtc.so", "android-x86_64": "libk2c_rtc.so"}
#: The functions the library must export, and nothing else (port/native/rtc/k2c_rtc.h).
EXPORTS = frozenset({
    "k2c_rtc_version", "k2c_rtc_create", "k2c_rtc_offer", "k2c_rtc_set_remote", "k2c_rtc_send",
    "k2c_rtc_buffered", "k2c_rtc_set_low_threshold", "k2c_rtc_next", "k2c_rtc_selected_pair",
    "k2c_rtc_close", "k2c_rtc_destroy", "k2c_rtc_limits", "k2c_rtc_flush_description",
})


def _git(args: list[str], cwd: Path | None = None, timeout: int = 900) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise ToolError(f"git {' '.join(args[:2])} failed: {(proc.stdout + proc.stderr).strip()[-800:]}")
    return proc.stdout


def _tree_digest(folder: Path) -> str:
    """SHA-256 over the files git checked out: each path and the SHA-256 of its bytes, in path order."""
    names = sorted(_git(["ls-files", "-z"], cwd=folder).split("\0"))
    digest = hashlib.sha256()
    for name in names:
        if not name:
            continue
        path = folder / name
        if path.is_dir():          # a submodule entry: fetched on its own
            continue
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _source_dir(name: str) -> Path:
    if name in SUBMODULE_PATHS:
        return SOURCES / "libdatachannel" / SUBMODULE_PATHS[name]
    return SOURCES / name


def _fetch_git(pin: GitPin, say) -> str:
    folder = _source_dir(pin.name)
    if (folder / ".git").exists():
        head = _git(["rev-parse", "HEAD"], cwd=folder).strip()
        if head == pin.commit and not _git(["status", "--porcelain", "--untracked-files=no"], cwd=folder).strip():
            return "present"
        say(f"rtc: {pin.name} in {folder} is at {head[:12]} or changed; fetching {pin.commit[:12]} again")
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    _git(["init", "-q", str(folder)])
    _git(["config", "core.autocrlf", "false"], cwd=folder)
    _git(["config", "core.symlinks", "false"], cwd=folder)
    say(f"rtc: fetching {pin.name} {pin.ref} ({pin.commit[:12]}) from {pin.url}")
    _git(["fetch", "-q", "--depth", "1", pin.url, pin.commit], cwd=folder, timeout=1800)
    _git(["checkout", "-q", "--detach", "FETCH_HEAD"], cwd=folder)
    head = _git(["rev-parse", "HEAD"], cwd=folder).strip()
    if head != pin.commit:
        raise ToolError(f"{pin.name}: fetched commit {head}, expected {pin.commit}")
    return "fetched"


def _fetch_archive(pin: ArchivePin, say) -> str:
    folder = SOURCES / pin.name
    stamp = folder / ".k2c-archive-sha256"
    if stamp.is_file() and stamp.read_text(encoding="ascii").strip() == pin.sha256:
        return "present"
    SOURCES.mkdir(parents=True, exist_ok=True)
    say(f"rtc: fetching {pin.url}")
    try:
        with urllib.request.urlopen(pin.url, timeout=120) as response:
            data = response.read()
    except OSError as error:
        raise ToolError(f"could not fetch {pin.url}: {error}") from None
    found = hashlib.sha256(data).hexdigest()
    if found != pin.sha256:
        raise ToolError(f"{pin.url} is not the archive expected (SHA-256 {found}, expected {pin.sha256}); "
                        "nothing was unpacked")
    if folder.exists():
        shutil.rmtree(folder)
    unpack = SOURCES / (pin.name + ".unpack")
    if unpack.exists():
        shutil.rmtree(unpack)
    unpack.mkdir()
    import io
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        archive.extractall(unpack, filter="data")
    (unpack / pin.top).rename(folder)
    shutil.rmtree(unpack)
    stamp.write_text(pin.sha256 + "\n", encoding="ascii")
    return "fetched"


def fetch(say=print, verify_trees: bool = True) -> dict:
    """Fetch every source that is missing or not at its pin; returns name -> what happened."""
    if shutil.which("git") is None:
        raise ToolError("git is needed to fetch the sources")
    done = {}
    for pin in GIT_PINS:                           # libdatachannel first: the others go inside it
        done[pin.name] = _fetch_git(pin, say)
        if verify_trees and pin.tree_sha256:
            found = _tree_digest(_source_dir(pin.name))
            if found != pin.tree_sha256:
                raise ToolError(f"{pin.name}: the files checked out do not match the pinned digest "
                                f"({found}, expected {pin.tree_sha256})")
    for pin in ARCHIVE_PINS:
        done[pin.name] = _fetch_archive(pin, say)
    return done


# ---- toolchains ---------------------------------------------------------------------------------

def msvc_environment() -> dict:
    """The environment of a Visual Studio x64 developer prompt (the newest Build Tools with MSVC)."""
    if os.name != "nt":
        raise ToolError("the Windows library is built with MSVC, on Windows")
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / \
        "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.is_file():
        raise ToolError(f"vswhere not found at {vswhere}: Visual Studio (Build Tools) with MSVC is needed")
    found = subprocess.run([str(vswhere), "-latest", "-products", "*", "-requires",
                            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                           capture_output=True, text=True, timeout=60).stdout.strip().splitlines()
    if not found:
        raise ToolError("no Visual Studio installation with the MSVC x64 tools was found")
    vcvars = Path(found[0]) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
    if not vcvars.is_file():
        raise ToolError(f"{vcvars} is missing")
    proc = subprocess.run(f'cmd /s /c ""{vcvars}" >nul 2>&1 && set"', capture_output=True, text=True, timeout=300)
    env = {}
    for line in proc.stdout.splitlines():
        name, sep, value = line.partition("=")
        if sep and name:
            env[name] = value
    if proc.returncode != 0 or "VCToolsVersion" not in env:
        raise ToolError(f"{vcvars} did not set up the compiler: {(proc.stdout + proc.stderr)[-400:]}")
    return env


def ndk_root() -> Path:
    return AndroidSdk.locate().ndk(NDK)


def _ndk_tool(name: str) -> Path:
    for path in (ndk_root() / "toolchains" / "llvm" / "prebuilt").glob(f"*/bin/{name}*"):
        if path.stem == name:
            return path
    raise ToolError(f"{name} not found in the NDK {ndk_root()}")


def _ninja() -> str:
    found = shutil.which("ninja")
    if not found:
        raise ToolError("Ninja is needed (it is not installed or not on PATH)")
    return found


def _cmake() -> str:
    found = shutil.which("cmake")
    if not found:
        raise ToolError("CMake is needed (it is not installed or not on PATH)")
    return found


def _run(cmd: list, env: dict | None, log, timeout: int = 7200) -> None:
    argv = [str(part) for part in cmd]
    log.write("$ " + " ".join(argv) + "\n")
    log.flush()
    proc = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    if proc.returncode != 0:
        raise ToolError(f"{Path(argv[0]).name} failed (exit {proc.returncode}); see {log.name}")


# ---- build --------------------------------------------------------------------------------------

def path_maps(ndk: Path) -> list[str]:
    """``FOLDER=NAME`` for each folder of this machine the compiler sees (``-ffile-prefix-map``,
    k2c/buildpaths.py): the library's ``__FILE__`` strings name ``rtc-src/...``, not this PC."""
    return [f"{folder}={name}" for folder, name in buildpaths.prefix_maps(
        {ndk: "ndk", SOURCES: "rtc-src", SHIM: "rtc-shim", BUILD: "rtc-build"})]


def build_target(target: str, jobs: int = DEFAULT_JOBS, say=print) -> dict:
    """Configure and build one target; returns what check_target says about the result."""
    if target not in TARGETS:
        raise ToolError(f"unknown target {target}; known: {', '.join(TARGETS)}")
    tree = BUILD / target
    out = LIB / target
    tree.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    args = [_cmake(), "-G", "Ninja", "-S", SHIM, "-B", tree, "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_MAKE_PROGRAM={_ninja()}", f"-DK2C_RTC_SOURCES={SOURCES.as_posix()}"]
    if target == "windows-x64":
        env = msvc_environment()
        args += ["-DCMAKE_C_COMPILER=cl", "-DCMAKE_CXX_COMPILER=cl"]
        toolchain = f"MSVC {env.get('VCToolsVersion', '?')} ({env.get('VSINSTALLDIR', '?').rstrip(os.sep)})"
    else:
        abi = target.split("-", 1)[1]
        env = dict(os.environ)
        ndk = ndk_root()
        args += [f"-DCMAKE_TOOLCHAIN_FILE={(ndk / 'build' / 'cmake' / 'android.toolchain.cmake').as_posix()}",
                 f"-DANDROID_ABI={abi}", f"-DANDROID_PLATFORM=android-{ANDROID_API}", "-DANDROID_STL=c++_static",
                 "-DANDROID_SUPPORT_FLEXIBLE_PAGE_SIZES=ON", f"-DK2C_PATH_MAPS={';'.join(path_maps(ndk))}"]
        toolchain = f"NDK {ndk.name}, API {ANDROID_API}"
    started = time.monotonic()
    log_path = WORK / f"build-{target}.log"
    say(f"rtc: building {target} with {toolchain}, {jobs} jobs (log: {log_path})")
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        _run(args, env, log)
        _run([_cmake(), "--build", tree, "--target", "k2c_rtc", "-j", str(jobs)], env, log)
    built = tree / LIBRARY[target]
    if not built.is_file():
        raise ToolError(f"the build ended without {built}")
    final = out / LIBRARY[target]
    if target == "windows-x64":
        shutil.copy2(built, final)
    else:
        subprocess.run([str(_ndk_tool("llvm-strip")), "--strip-unneeded", "-o", str(final), str(built)],
                       check=True, capture_output=True, timeout=300)
    result = check_target(target)
    result.update({"toolchain": toolchain, "seconds": round(time.monotonic() - started, 1),
                   "unstripped_bytes": built.stat().st_size})
    return result


# ---- checks -------------------------------------------------------------------------------------

#: Libraries a libk2c_rtc.so may need: bionic and the NDK's log library, nothing else.
ANDROID_SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so"}
#: DLLs k2c_rtc.dll may import: Windows itself (the C runtime is linked in statically, /MT).
WINDOWS_SYSTEM_DLLS = {"kernel32.dll", "ws2_32.dll", "advapi32.dll", "bcrypt.dll", "iphlpapi.dll", "user32.dll",
                       "crypt32.dll", "ntdll.dll", "secur32.dll"}


def pe_info(path: Path) -> dict:
    """Machine, exported names and imported DLLs of a 64-bit Windows DLL."""
    import struct
    data = path.read_bytes()
    if data[:2] != b"MZ":
        raise ToolError(f"{path} is not a Windows image")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ToolError(f"{path} has no PE header")
    machine, sections = struct.unpack_from("<HH", data, pe + 4)
    optional_size = struct.unpack_from("<H", data, pe + 20)[0]
    optional = pe + 24
    if struct.unpack_from("<H", data, optional)[0] != 0x20B:
        raise ToolError(f"{path} is not a 64-bit image")
    directories = optional + 112
    export_rva, _ = struct.unpack_from("<II", data, directories)
    import_rva, _ = struct.unpack_from("<II", data, directories + 8)
    table = optional + optional_size
    spans = []
    for index in range(sections):
        _, vsize, vaddr, rawsize, rawptr = struct.unpack_from("<8sIIII", data, table + index * 40)
        spans.append((vaddr, max(vsize, rawsize), rawptr))

    def offset(rva: int) -> int:
        for vaddr, size, rawptr in spans:
            if vaddr <= rva < vaddr + size:
                return rawptr + rva - vaddr
        raise ToolError(f"{path}: address {rva:#x} outside every section")

    def cstring(rva: int) -> str:
        at = offset(rva)
        return data[at:data.index(b"\0", at)].decode("ascii", "replace")

    exports = []
    if export_rva:
        at = offset(export_rva)
        count, names = struct.unpack_from("<I", data, at + 24)[0], struct.unpack_from("<I", data, at + 32)[0]
        exports = [cstring(struct.unpack_from("<I", data, offset(names) + 4 * i)[0]) for i in range(count)]
    imports = []
    if import_rva:
        at = offset(import_rva)
        while True:
            name_rva = struct.unpack_from("<I", data, at + 12)[0]
            if not name_rva:
                break
            imports.append(cstring(name_rva))
            at += 20
    return {"machine": machine, "exports": sorted(exports), "imports": sorted(imports)}


def check_target(target: str) -> dict:
    """Check a built library: what it exports, what it needs, its alignment. Raises ToolError."""
    path = LIB / target / LIBRARY[target]
    if not path.is_file():
        raise ToolError(f"{path} has not been built (python -m k2c rtc build --target {target})")
    result = {"target": target, "path": str(path), "bytes": path.stat().st_size,
              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    problems = []
    if target == "windows-x64":
        info = pe_info(path)
        exports, needs = set(info["exports"]), info["imports"]
        if info["machine"] != 0x8664:
            problems.append(f"machine {info['machine']:#x}, not x64")
        strange = [name for name in needs if name.lower() not in WINDOWS_SYSTEM_DLLS]
        if strange:
            problems.append(f"imports DLLs that are not part of Windows: {', '.join(strange)}")
        result.update({"imports": needs})
    else:
        from .elf import EM_AARCH64, EM_X86_64, Elf
        elf = Elf.read(path)
        exports, needs = set(elf.exported), elf.needed
        wanted = EM_AARCH64 if target.endswith("arm64-v8a") else EM_X86_64
        if elf.machine != wanted:
            problems.append(f"machine {elf.machine}, expected {wanted}")
        if elf.load_alignment < 16384:
            problems.append(f"load segments aligned to {elf.load_alignment}, not 16 KiB")
        strange = [name for name in needs if name not in ANDROID_SYSTEM_LIBS]
        if strange:
            problems.append(f"needs libraries that are not part of Android: {', '.join(strange)}")
        # The NDK treats android-25 as an alias of 24 (no new functions in 25), so the note says 24.
        if elf.android_api is None or elf.android_api > ANDROID_API:
            problems.append(f"built for API {elf.android_api}, above the app's minimum {ANDROID_API}")
        undefined_cxx = sorted(name for name in elf.undefined if name.startswith("_Z"))
        if undefined_cxx:
            problems.append(f"imports C++ symbols (libc++ must be linked in): {', '.join(undefined_cxx[:5])}")
        result.update({"needed": needs, "load_alignment": elf.load_alignment, "android_api": elf.android_api,
                       "ndk": elf.ndk})
    extra, missing = sorted(exports - EXPORTS), sorted(EXPORTS - exports)
    if extra:
        problems.append(f"exports more than the shim ({len(extra)}: {', '.join(extra[:8])})")
    if missing:
        problems.append(f"does not export {', '.join(missing)}")
    result["exports"] = sorted(exports)
    if problems:
        raise ToolError(f"{path}: " + "; ".join(problems))
    return result


def licences() -> list[dict]:
    """The licence file of every project linked into the library, with where it is on disk."""
    rows = [{"project": pin.name, "commit": pin.commit, "url": pin.url,
             "file": str(_source_dir(pin.name) / pin.licence)} for pin in GIT_PINS]
    rows += [{"project": pin.name, "url": pin.url, "sha256": pin.sha256, "file": str(SOURCES / pin.name / pin.licence)}
             for pin in ARCHIVE_PINS]
    return rows


#: Where an APK built --with-rtc carries the notices of what libk2c_rtc.so contains.
NOTICES_ASSET = "assets/licenses/libk2c_rtc-NOTICES.txt"
_LICENCE_NAMES = {"libdatachannel": "MPL-2.0", "libjuice": "MPL-2.0", "usrsctp": "BSD-3-Clause", "plog": "MIT",
                  "mbedtls": "Apache-2.0 (Mbed TLS is offered as Apache-2.0 OR GPL-2.0-or-later; taken under Apache-2.0)"}
#: Projects whose source files name more copyright holders than their licence file (BSD: each
#: notice must be reproduced): the folder, inside the project, whose notices are added.
_SOURCE_COPYRIGHTS = {"usrsctp": "usrsctplib"}


def notices() -> bytes:
    """The licence notices of everything linked into libk2c_rtc.so, as one plain text file.

    Read from the fetched sources (python -m k2c rtc fetch), so the texts are exactly the ones of
    the pinned versions. Raises ToolError when a licence file is missing.
    """
    parts = ["Third-party software in lib/<abi>/libk2c_rtc.so",
             "=" * 48,
             "",
             "libk2c_rtc.so is K2C Port's library for direct connections between players. Our own",
             "code in it (port/native/rtc/k2c_rtc.c) is AGPL-3.0-or-later, like the rest of the port (where",
             "its source is: NOTICES.txt beside this file). It is linked statically with the projects below,",
             "built from their source at the versions listed. Their licences follow in full.",
             ""]
    rows = licences()
    for row in rows:
        version = row.get("commit") or row.get("sha256")
        parts.append(f"- {row['project']}: {_LICENCE_NAMES.get(row['project'], '?')}; {row['url']} ({version})")
    parts += [f"- libc++ and libc++abi of the Android NDK {NDK}: Apache-2.0 WITH LLVM-exception. Under that",
              "  exception, code of theirs embedded in our compiled library may be redistributed without",
              "  the notices; the licence is at https://llvm.org/LICENSE.txt.", ""]
    for row in rows:
        path = Path(row["file"])
        if not path.is_file():
            raise ToolError(f"licence file missing: {path} (python -m k2c rtc fetch)")
        parts += ["", "-" * 78, f"{row['project']} ({_LICENCE_NAMES.get(row['project'], '?')}): {path.name}", "-" * 78, "",
                  path.read_text(encoding="utf-8", errors="replace").rstrip()]
        if row["project"] in _SOURCE_COPYRIGHTS:
            from .notices import copyright_lines
            lines = copyright_lines(path.parent / _SOURCE_COPYRIGHTS[row["project"]])
            if not lines:
                raise ToolError(f"no copyright notices found in {row['project']}'s sources (python -m k2c rtc fetch)")
            parts += ["", f"The copyright notices in {row['project']}'s source files:", ""] + lines
    return ("\n".join(parts) + "\n").encode("utf-8")


REPORT = LIB / "rtc.json"


def _write_report(results: dict) -> None:
    previous = {}
    try:
        previous = json.loads(REPORT.read_text(encoding="utf-8")).get("targets", {})
    except (OSError, ValueError):
        pass
    previous.update(results)
    report = {"written": time.strftime("%Y-%m-%dT%H:%M:%S"), "targets": previous, "sources": licences()}
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def built_library(target: str = "windows-x64") -> Path | None:
    """The built library of a target, or None."""
    path = LIB / target / LIBRARY[target]
    return path if path.is_file() else None


def ensure_library(target: str, say=print) -> Path:
    """The library of a target, built first when it is not there (what ``k2c rtc build --target``
    does: the pinned sources are fetched and verified, about a minute of compiling). The one-command
    APK build uses this, so a fresh checkout gets direct connections without a second command."""
    library = built_library(target)
    if library is not None:
        return library
    try:
        for name, what in fetch(say=say).items():
            if what != "present":
                say(f"rtc: {name}: {what}")
        result = build_target(target, say=say)
    except (OSError, subprocess.SubprocessError) as error:
        raise ToolError(f"{type(error).__name__}: {error}") from error
    _write_report({target: result})
    shutil.rmtree(BUILD / target, ignore_errors=True)
    library = built_library(target)
    if library is None:
        raise ToolError(f"the build of {target} left no {LIBRARY[target]} in {LIB / target}")
    say(f"rtc: {target}: {result['bytes']} bytes, {len(result['exports'])} exports, {result['seconds']} s -> {library}")
    return library


# ---- the library inside the game (experiment E3) -------------------------------------------------

TEST_PROJECT = ROOT / "tests" / "rtc" / "K2C.Rtc.Tests.csproj"
TEST_OUT = ROOT / "work" / "rtc-tests"


def build_test_program() -> list[str]:
    """Build tests/rtc (the PC's side of every test here); returns the command that runs it."""
    if shutil.which("dotnet") is None:
        raise ToolError(".NET SDK not installed")
    proc = subprocess.run(["dotnet", "build", str(TEST_PROJECT), "-c", "Release", "--nologo", "-v", "q", "-o", str(TEST_OUT)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise ToolError("building tests/rtc failed: " + (proc.stdout + proc.stderr).strip()[-400:])
    exe = TEST_OUT / ("K2C.Rtc.Tests.exe" if os.name == "nt" else "K2C.Rtc.Tests")
    return [str(exe)] if exe.is_file() else ["dotnet", str(TEST_OUT / "K2C.Rtc.Tests.dll")]


class _Lines:
    """Lines of a child's stdout with a time limit per line (a reader thread feeds a queue)."""

    def __init__(self, stream):
        import queue
        import threading
        self.queue: "queue.Queue[str | None]" = queue.Queue()
        self.seen: list[str] = []

        def pump():
            for line in stream:
                self.queue.put(line.rstrip("\r\n"))
            self.queue.put(None)
        threading.Thread(target=pump, daemon=True).start()

    def next(self, timeout: float, what: str) -> str:
        import queue
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.queue.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                raise ToolError(f"the PC's side: no {what} within {timeout:.0f} s; it said: {' | '.join(self.seen[-6:])}")
            if line is None:
                raise ToolError(f"the PC's side ended before {what}; it said: {' | '.join(self.seen[-6:])}")
            self.seen.append(line)
            return line

    def until(self, prefix: str, timeout: float, what: str) -> str:
        """The next line that starts with prefix (or with "FAIL"); others are kept in seen."""
        deadline = time.monotonic() + timeout
        while True:
            line = self.next(max(0.1, deadline - time.monotonic()), what)
            if line.startswith(prefix) or line.startswith("FAIL"):
                return line


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _unb64(text: str) -> str:
    import base64
    return base64.b64decode(text).decode("utf-8")


def echo_with_game(game, *, pc_role: str = "offer", address: str = "-", mib: int = 10, bind: str | None = None,
                   cpu_window: float = 0.0, probe=None, say=print) -> dict:
    """Open a channel between the game (automation client ``game``) and the PC's side
    (``K2C.Rtc.Tests remote``), echo ``mib`` MiB through the game, close from the game's side.

    ``pc_role``: which side offers ("offer": the PC offers, the game answers). ``address``
    replaces 127.0.0.1 in the PC's candidates (10.0.2.2 for the emulator). ``bind`` is the game's
    bind address (None: every interface). ``cpu_window`` > 0 samples the game process's CPU time
    over that many seconds before the library is loaded and with the channel open and idle.
    ``probe(stage)``, when given, is called at the stages ``start``, ``open``, ``idle_end`` (after
    the idle window), ``echo_end`` and ``closed``; what it returns goes to ``report["probes"]``
    (the device suite reads the library's own threads and the app's memory there).
    Returns a report: ``passed``, the PC's ``lines``, the game's ``status`` after the echo and at
    the end, ``cpu`` samples, and ``error`` when it failed.
    """
    probes: dict = {}

    def stage(name: str) -> None:
        if probe is not None:
            try:
                probes[name] = dict(probe(name), at=round(time.monotonic(), 2))
            except Exception as error:  # noqa: BLE001 - evidence only
                probes[name] = {"error": f"{type(error).__name__}: {error}"}
    library = built_library("windows-x64")
    if library is None:
        raise ToolError("k2c_rtc.dll has not been built (python -m k2c rtc build --target windows-x64)")
    argv = build_test_program() + ["remote", pc_role, address, str(mib)]
    env = dict(os.environ, K2C_RTC_LIBRARY=str(library))
    report: dict = {"pc_role": pc_role, "address": address, "mib": mib, "bind": bind, "passed": False, "cpu": {},
                    "probes": probes}

    def cpu_sample(name: str) -> None:
        if cpu_window <= 0:
            return
        first = game.request("rtc_status")
        started = time.monotonic()
        time.sleep(cpu_window)
        second = game.request("rtc_status")
        seconds = time.monotonic() - started
        if first.get("cpu_ms", -1) >= 0 and second.get("cpu_ms", -1) >= 0:
            report["cpu"][name] = {"seconds": round(seconds, 1), "cpu_ms": second["cpu_ms"] - first["cpu_ms"],
                                   "core_percent": round((second["cpu_ms"] - first["cpu_ms"]) / (seconds * 10), 1),
                                   "rss_kb": second.get("rss_kb"), "threads": second.get("threads")}

    stage("start")
    cpu_sample("before_library")
    before = game.request("rtc_status")
    report["before"] = {key: before.get(key) for key in ("threads", "rss_kb", "cpu_ms", "loaded")}
    proc = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines = _Lines(proc.stdout)
    try:
        params = {} if bind is None else {"bind": bind}
        if pc_role == "offer":
            offer = lines.until("offer ", 60, "offer")
            if offer.startswith("FAIL"):
                raise ToolError(offer)
            opened = game.request("rtc_open", role="answer", sdp=_unb64(offer[6:]), timeout=60, **params)
            game.request("rtc_echo", value=1)
            proc.stdin.write("answer " + _b64(opened["sdp"]) + "\n")
            proc.stdin.flush()
        else:
            opened = game.request("rtc_open", role="offer", timeout=60, **params)
            game.request("rtc_echo", value=1)
            proc.stdin.write("offer " + _b64(opened["sdp"]) + "\n")
            proc.stdin.flush()
            answer = lines.until("answer ", 60, "answer")
            if answer.startswith("FAIL"):
                raise ToolError(answer)
            game.request("rtc_answer", sdp=_unb64(answer[7:]))
        report["game_sdp_bytes"] = len(opened["sdp"])
        report["create_ms"] = opened.get("create_ms")
        say(f"rtc: game {('answers' if pc_role == 'offer' else 'offers')}, library ABI {opened.get('abi')}, "
            f"connection made in {opened.get('create_ms', -1):.0f} ms")
        line = lines.until("ok remote-open", 150, "the channel open")
        if line.startswith("FAIL"):
            raise ToolError(line)
        say(f"rtc: {line}")
        stage("open")
        cpu_sample("open_idle")
        stage("idle_end")
        proc.stdin.write("echo\n")
        proc.stdin.flush()
        line = lines.until("ok remote-echo", 660, "the echo")
        if line.startswith("FAIL"):
            raise ToolError(line)
        say(f"rtc: {line}")
        stage("echo_end")
        report["status"] = game.request("rtc_status")
        report["status"].pop("sdp", None)
        sending = report["status"].get("cpu_ms", -1)
        report["closed_status"] = game.request("rtc_close")
        report["closed_status"].pop("sdp", None)
        proc.stdin.write("close-wait\n")
        proc.stdin.flush()
        line = lines.until("ok remote-closed", 90, "the close")
        if line.startswith("FAIL"):
            raise ToolError(line)
        say(f"rtc: {line}")
        stage("closed")
        after = game.request("rtc_status")
        report["after_close"] = {key: after.get(key) for key in ("threads", "new_threads", "rss_kb", "cpu_ms")}
        report["sending_cpu_ms_total"] = sending
        report["passed"] = True
    except Exception as error:  # noqa: BLE001 - reported, with the game's view
        report["error"] = f"{type(error).__name__}: {error}"
        try:
            status = game.request("rtc_status", check=False, timeout=10)
            status.pop("sdp", None)
            report["status_at_failure"] = status
        except Exception as status_error:  # noqa: BLE001
            report["status_at_failure"] = f"{type(status_error).__name__}: {status_error}"
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)
        while True:
            try:
                lines.next(0.2, "the rest")
            except ToolError:
                break
        report["lines"] = lines.seen
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c rtc", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    build_parser = sub.add_parser("build", help="fetch what is missing, build and check")
    build_parser.add_argument("--target", action="append", choices=TARGETS,
                              help="target to build (repeatable; default: all)")
    build_parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS, help=f"compiler jobs (default {DEFAULT_JOBS})")
    build_parser.add_argument("--keep-trees", action="store_true", help="keep the build trees afterwards")
    sub.add_parser("fetch", help="fetch and verify the sources")
    sub.add_parser("check", help="check the libraries already built")
    sub.add_parser("clean", help="delete the build trees (sources and libraries stay)")
    sub.add_parser("digests", help="print the tree digests of the fetched sources (to update the pins)")
    args = parser.parse_args(argv)
    try:
        if args.action == "fetch":
            for name, what in fetch().items():
                print(f"rtc: {name}: {what}")
        elif args.action == "digests":
            fetch(verify_trees=False)
            for pin in GIT_PINS:
                print(f"{pin.name} {_tree_digest(_source_dir(pin.name))}")
        elif args.action == "build":
            if not 1 <= args.jobs <= 64:
                parser.error("--jobs must be between 1 and 64")
            for name, what in fetch().items():
                if what != "present":
                    print(f"rtc: {name}: {what}")
            results = {}
            for target in args.target or TARGETS:
                results[target] = build_target(target, args.jobs)
                print(f"rtc: {target}: {results[target]['bytes']} bytes "
                      f"({results[target]['unstripped_bytes']} before stripping), "
                      f"{len(results[target]['exports'])} exports, {results[target]['seconds']} s -> "
                      f"{results[target]['path']}")
                _write_report({target: results[target]})
                if not args.keep_trees:
                    shutil.rmtree(BUILD / target, ignore_errors=True)
            print(f"rtc: report {REPORT}")
        elif args.action == "check":
            for target in TARGETS:
                try:
                    result = check_target(target)
                    print(f"rtc: {target}: ok, {result['bytes']} bytes, exports {len(result['exports'])}")
                except ToolError as error:
                    print(f"rtc: {target}: {error}")
        elif args.action == "clean":
            shutil.rmtree(BUILD, ignore_errors=True)
            print(f"rtc: removed {BUILD}")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
