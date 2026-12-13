# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser (WebAssembly) build as stages: ``python -m k2c.phoneweb``.

``k2c.phonebuild`` builds the Android game on the device itself. This module is its twin for the
browser target: the same contract (one stage per call, ``@progress`` lines, resumable), the same
tools where they are shared (Unity's managed tools under the device's .NET, clang, Python), and
the parts only the browser target has. The PC patcher runs the same list on desktop tools
(``k2c.pcpatcher``, docs/patchers/pc-patcher.md); written first for the phone, hence the name.

``patch``         the prebuilt browser flavour of the mod and the patch plans into the game's code
                  (the patch tool, as the Android build's ``patch``), with the DLC of the copy;
``link-managed``  the assemblies staged with the WebGL player's engine assemblies, then UnityLinker
                  for ``WebGL``;
``convert``       il2cpp's conversion to C++ for ``WebGL`` (no compile);
``compile``       every C and C++ file to a wasm object with the device's clang, called directly
                  with the arguments Emscripten's driver would add (no Python start per file);
``registration``  the three small sources a statically linked engine needs (the web port's
                  ``k2c.webbuild`` writes two of them);
``link``          Emscripten's own link driver (its Python scripts under the device's Python, its
                  JavaScript step under ``node``, LLVM's ``wasm-ld``) against Unity's engine archives:
                  ``build.wasm`` and ``build.js``;
``optimize``      optional: binaryen's ``wasm-opt`` over the linked module;
``framework``     ``k2c.framework.js`` and ``k2c.wasm`` in the output folder;
``data``          the data half: audio clips as files, shaders, the converted data and its packs
                  (the developer's ``k2c.webgame.build_data``, given the fetched parts);
``site``          the code under its hashed names, gzip copies, ``k2c-build.json`` with the relay;
``bundle``        ``game.k2cweb``, the one file the Play page opens (``k2c.webbundle``), checked.

Memory. Measured on a 4 GB device (docs/patchers/phone-patcher-web.md): the link needs about 1.5 GiB and
fits; two steps do not fit in any phone's memory by themselves, the compile of il2cpp's invoker
table (one 38 MB source file) and ``wasm-opt``. Both are run with their heap in a file: a
preloaded allocator (``tools.fileheap``) maps a sparse file and hands out memory from it, so the
kernel can write those pages to storage instead of needing RAM or swap for them. Android's own
allocator also stops both tools while memory is still free ("Can't populate more pages for size
class"); with the file heap that limit is not met either.

    python -m k2c.phoneweb plan  --config <config.json>
    python -m k2c.phoneweb stage <id> --config <config.json>

The configuration (JSON): ``unity`` (Unity's parts, the editor's ``Data`` sub-paths), ``webgl``
(the WebGL Build Support parts: ``Variations/<variant>``, ``BuildTools/lib``, ``BuildTools/prejs``,
``BuildTools/UserJsprePlaceholder.js``, ``modules.asset``, ``BuildTools/Emscripten/emscripten``
with its ``cache/sysroot``), ``parts`` (ours: ``web/lib/*.jslib`` and ``*.jspre``), ``work``,
``out``, ``tools`` (``dotnet``, ``llvm``, ``python`` as a list of words, ``node``, optionally
``binaryen``, ``fileheap`` and ``library_path``), ``jobs``, ``memory_mb``, ``low_memory``,
``generics``, ``link_opt`` and ``optimize``. ``linked`` may name a folder of assemblies that
UnityLinker already wrote (then ``link-managed`` is not needed).

For the whole build (``patch`` to ``bundle``) also: ``depot`` (the game's macOS copy), ``dlc`` (the
app ids the copy's route gives: Steam's manifest, the sign-in's ``owned.json``, or none), ``relay``
(written into ``k2c-build.json``, not into the code), ``release_url``, ``bundle`` (the file to
write, default ``game.k2cweb`` beside ``out``), ``astc``, ``tools.phonepatch`` (the patch tool's
folder) and ``tools.ffmpeg`` (the audio encoder). ``parts`` then also holds ``web/mod`` (the
prebuilt browser mod and the plans), ``shell.json`` (the record that names the game version the
parts were made for, ``k2c/version.py``) and, optionally, ``web/page`` (the game page, for serving
the output folder directly). With a ``depot``, every stage first compares the copy's game version
with the parts' and stops on another or an unknown one, unless ``use_anyway`` (true only when the
player chose to build with a copy that did not pass the check): then a warning line says so.

Programs are named without an extension (``bin/clang++``); where that name is not a file, the
same name with ``.exe`` is taken, so a Windows toolchain is configured the same way. ``tools.llvm``
may hold its programs in ``bin/`` or directly (Unity's Emscripten for Windows).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import ToolError

FORMAT = 1
VARIANT = "nondevelopment_wasm23"
PROFILE = "unityaot-linux"
BASE_NAME = "k2c"
GENERICS = {"default": None, "full": "EnableFullSharing"}
OPTIMIZE = ("none", "roundtrip", "O2")
LINK_OPT = ("O0", "O1")          # at O2 and above Emscripten runs wasm-opt itself; that is our own stage
#: Generated C++ files larger than this are compiled alone, with their heap in a file when one is
#: configured, and without optimisation in ``low_memory`` mode (only the invoker table is).
BIG_SOURCE_MB = 16.0
JSPRE_PLACEHOLDER = 'Module["USER_JSPRE_PLACEHOLDER"]="USER_JSPRE_PLACEHOLDER";'

#: Compile and link flags of the WebAssembly 2023 player variants (the editor's ApplyWasmLanguageOptions).
WASM23_FLAGS = ("-fwasm-exceptions", "-sSUPPORT_LONGJMP=wasm", "-mbulk-memory", "-mnontrapping-fptoint",
                "-msimd128", "-msse4.2")
#: What Emscripten 3.1.39's driver puts in front of a compile with those flags (read from
#: ``emcc -v``); given to clang directly, the two flags only the driver understands are left out.
DRIVER_HEAD = ("-target", "wasm32-unknown-emscripten", "-mllvm", "-combiner-global-alias-analysis=false",
               "-mllvm", "-wasm-enable-sjlj", "-mllvm", "-disable-lsr", "-DEMSCRIPTEN")
DRIVER_SSE = ("-D__SSE__=1", "-D__SSE2__=1", "-D__SSE3__=1", "-D__SSSE3__=1", "-D__SSE4_1__=1", "-D__SSE4_2__=1",
              "-Xclang", "-iwithsysroot/include/fakesdl", "-Xclang", "-iwithsysroot/include/compat")
CLANG_FEATURES = ("-fwasm-exceptions", "-mbulk-memory", "-mnontrapping-fptoint", "-msimd128")

# Unity's build driver's flags for a WebGL Release build of il2cpp's output (its verbose log).
_HEAD = ("-Wno-warn-absolute-paths", "-Wno-c++11-extensions", "-Wno-nonportable-include-path",
         "-Werror=expansion-to-defined", "-ffunction-sections", "-fno-unwind-tables", "-fomit-frame-pointer")
_WARNINGS = ("-Wno-#warnings", "-Wswitch", "-Wno-trigraphs", "-Wno-tautological-compare", "-Wno-invalid-offsetof",
             "-Wno-implicitly-unsigned-literal", "-Wno-integer-overflow", "-Wno-shift-negative-value",
             "-Wno-unknown-attributes", "-Wno-implicit-function-declaration", "-Wno-null-conversion",
             "-Wno-missing-declarations", "-Wno-unused-value", "-Wno-pragma-once-outside-header",
             "-Wno-unknown-warning-option", "-Wno-undef-prefix", "-fvisibility=hidden")
_CODE = ("-fno-strict-overflow", "-ffunction-sections", "-fdata-sections", "-fmessage-length=0", "-pipe")
_COMMON = ("BASELIB_INLINE_NAMESPACE=il2cpp_baselib", "IL2CPP_MONO_DEBUGGER_DISABLED", "RUNTIME_IL2CPP")
_BDWGC_DEFINES = ("GC_NOT_DLL", "HAVE_BOEHM_GC", "DEFAULT_GC_NAME=BDWGC", "ALL_INTERIOR_POINTERS=1",
                  "GC_GCJ_SUPPORT=1", "JAVA_FINALIZATION=1", "NO_EXECUTE_PERMISSION=1", "GC_NO_THREADS_DISCOVERY=1",
                  "IGNORE_DYNAMIC_LOADING=1", "GC_DONT_REGISTER_MAIN_STATIC_DATA=1", "GC_VERSION_MAJOR=7",
                  "GC_VERSION_MINOR=7", "GC_VERSION_MICRO=0", "GC_THREADS=1", "USE_MMAP=1", "USE_MUNMAP=1", "NDEBUG")
_BDWGC_UNDEFINES = ("GC_THREADS", "USE_MMAP", "USE_MUNMAP")
_BDWGC_SOURCES = ("gc.c", "krait_signal_handler.c")
RUNTIME_METHODS = ("addRunDependency", "removeRunDependency", "FS_createPath", "FS_createDataFile", "ccall",
                   "cwrap", "stackTrace", "FS")
#: Passes Emscripten 3.1.39 gives wasm-opt for an -O2 link with these settings (``emcc -v``).
WASM_OPT_O2 = ("--strip-dwarf", "--post-emscripten", "-O2", "--low-memory-unused", "--zero-filled-memory",
               "--pass-arg=directize-initial-contents-immutable", "--strip-debug", "--strip-producers")
WASM_OPT_FEATURES = ("--mvp-features", "--enable-bulk-memory", "--enable-exception-handling",
                     "--enable-mutable-globals", "--enable-nontrapping-float-to-int", "--enable-sign-ext",
                     "--enable-simd")


@dataclass(frozen=True)
class Stage:
    id: str
    title: str
    weight: int
    resumable: bool
    needs: tuple[str, ...]


STAGES = (
    Stage("patch", "Add the mod to the game's code", 1, False, ()),
    Stage("link-managed", "Remove unused library code", 2, False, ("patch",)),
    Stage("convert", "Turn the game's code into C++", 9, False, ("link-managed",)),
    Stage("compile", "Compile for the browser", 45, True, ("convert",)),
    Stage("registration", "Write the engine's start-up tables", 1, False, ("link-managed",)),
    Stage("link", "Link the game's code", 3, False, ("compile", "registration")),
    Stage("optimize", "Make the code smaller", 10, False, ("link",)),
    Stage("framework", "Put the code together", 1, False, ("optimize",)),
    Stage("data", "Convert graphics and sound", 22, False, ("convert",)),
    Stage("site", "Prepare the browser files", 3, False, ("framework", "data")),
    Stage("bundle", "Write the browser file", 3, False, ("site",)),
)
STAGE_BY_ID = {stage.id: stage for stage in STAGES}
#: The stages that make the code alone, as measured on the phone (docs/patchers/phone-patcher-web.md).
CODE_STAGES = ("link-managed", "convert", "compile", "registration", "link", "optimize", "framework")
#: Where the WebGL player's engine assemblies are inside the WebGL parts.
ENGINE_ASSEMBLIES = Path("Variations") / VARIANT / "Data" / "Managed"
BUNDLE_NAME = "game.k2cweb"


def plan() -> list[dict]:
    return [{"id": s.id, "title": s.title, "weight": s.weight, "resumable": s.resumable, "needs": list(s.needs)}
            for s in STAGES]


# -- configuration -----------------------------------------------------------------------------

@dataclass(frozen=True)
class Config:
    unity: Path
    webgl: Path
    parts: Path
    work: Path
    out: Path
    tools: dict
    jobs: int = 1
    memory_mb: int = 1536
    low_memory: bool = False
    generics: str = "default"
    link_opt: str = "O1"
    optimize: str = "roundtrip"
    linked: Path | None = None
    data: Path | None = None            # the game's Data folder (link-managed and the GC setting)
    depot: Path | None = None           # the game's macOS copy (patch, link-managed, data)
    dlc: tuple[int, ...] = ()           # exactly what the copy's route gives; nothing else names DLC
    relay: str | None = None            # into k2c-build.json, where the page passes it on
    release_url: str | None = None
    bundle: Path | None = None
    astc: bool = True
    vorbis_library: Path | None = None  # a library that carries FMOD: the audio's setup headers, no encoder
    keep_intermediates: bool = True     # False: what no later stage reads is deleted as soon as it can be
    app: dict | None = None             # the patcher app's settings, when they were what was loaded
    use_anyway: bool = False            # the player chose to build with a copy that did not pass the check

    @staticmethod
    def from_dict(raw: dict) -> "Config":
        if not isinstance(raw, dict):
            raise ToolError("the configuration must be a JSON object")
        problems = []

        def folder(name: str, source: dict = raw, label: str | None = None, required: bool = True) -> Path | None:
            value = source.get(name)
            if not isinstance(value, str) or not value.strip():
                if required:
                    problems.append(f"'{label or name}' is missing (a path)")
                    return Path(".")
                return None
            return Path(value)

        unity, webgl, parts = folder("unity"), folder("webgl"), folder("parts")
        work, out = folder("work"), folder("out")
        tools_raw = raw.get("tools")
        tools: dict = {}
        if not isinstance(tools_raw, dict):
            problems.append("'tools' is missing (an object with dotnet, llvm, python, node)")
        else:
            for name in ("dotnet", "llvm", "node"):
                tools[name] = folder(name, tools_raw, f"tools.{name}")
            python = tools_raw.get("python")
            if not isinstance(python, list) or not python or not all(isinstance(w, str) and w for w in python):
                problems.append("'tools.python' must be a list of words (the command that starts Python)")
                python = [sys.executable]
            tools["python"] = tuple(python)
            for name in ("binaryen", "fileheap", "compiler_wrapper", "phonepatch", "ffmpeg", "python_home"):
                if tools_raw.get(name):
                    tools[name] = Path(str(tools_raw[name]))
            clang_args = tools_raw.get("clang_args", [])
            if not isinstance(clang_args, list) or not all(isinstance(w, str) and w for w in clang_args):
                problems.append("'tools.clang_args' must be a list of words")
                clang_args = []
            tools["clang_args"] = tuple(clang_args)
            paths = tools_raw.get("library_path", [])
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                problems.append("'tools.library_path' must be a list of folders")
                paths = []
            tools["library_path"] = tuple(paths)
            for name in ("dotnet_host", "icall_writer"):
                words = tools_raw.get(name)
                if words is None:
                    continue
                if not isinstance(words, list) or not words or not all(isinstance(w, str) and w for w in words):
                    problems.append(f"'tools.{name}' must be a list of words")
                else:
                    tools[name] = tuple(words)
        jobs = raw.get("jobs", 1)
        if not isinstance(jobs, int) or isinstance(jobs, bool) or jobs < 1:
            problems.append("'jobs' must be a number, 1 or more")
            jobs = 1
        memory = raw.get("memory_mb", 1536)
        if not isinstance(memory, int) or isinstance(memory, bool) or memory < 512:
            problems.append("'memory_mb' must be a number of MiB, 512 or more")
            memory = 512
        generics = raw.get("generics", "default")
        if generics not in GENERICS:
            problems.append(f"'generics' must be one of {', '.join(GENERICS)}")
        link_opt = raw.get("link_opt", "O1")
        if link_opt not in LINK_OPT:
            problems.append(f"'link_opt' must be one of {', '.join(LINK_OPT)}")
        optimize = raw.get("optimize", "roundtrip")
        if optimize not in OPTIMIZE:
            problems.append(f"'optimize' must be one of {', '.join(OPTIMIZE)}")
        for name in ("low_memory", "astc", "keep_intermediates", "use_anyway"):
            if name in raw and not isinstance(raw[name], bool):
                problems.append(f"'{name}' must be true or false")
        dlc = raw.get("dlc", [])
        if not isinstance(dlc, list) or not all(isinstance(app, int) and not isinstance(app, bool) and app > 0
                                                for app in dlc):
            problems.append("'dlc' must be a list of Steam app IDs (numbers)")
            dlc = []
        relay = raw.get("relay")
        if relay is not None and not (isinstance(relay, str) and relay.startswith(("ws://", "wss://"))
                                      and _plain_address(relay)):
            problems.append("'relay' must be a ws:// or wss:// address without a key, or null")
        release_url = raw.get("release_url") or None
        if release_url is not None and not (isinstance(release_url, str)
                                            and release_url.startswith(("https://", "http://"))
                                            and _plain_address(release_url)):
            problems.append("'release_url' must be an https:// or http:// address without a user part, or null")
        if problems:
            raise ToolError("the configuration is not usable:\n  " + "\n  ".join(problems))
        if optimize != "none" and "binaryen" not in tools:
            raise ToolError("the configuration is not usable:\n  'optimize' is set but 'tools.binaryen' is missing")
        return Config(unity, webgl, parts, work, out, tools, jobs, memory, bool(raw.get("low_memory", False)),
                      generics, link_opt, optimize, folder("linked", required=False), folder("data", required=False),
                      folder("depot", required=False), tuple(sorted(set(dlc))), relay, release_url,
                      folder("bundle", required=False), bool(raw.get("astc", True)),
                      folder("vorbis_library", required=False), bool(raw.get("keep_intermediates", True)),
                      raw.get("app") if isinstance(raw.get("app"), dict) else None,
                      bool(raw.get("use_anyway", False)))

    @staticmethod
    def load(path: Path) -> "Config":
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except OSError as error:
            raise ToolError(f"the configuration {path} cannot be read: {error}") from error
        except ValueError as error:
            raise ToolError(f"the configuration {path} is not JSON: {error}") from error
        if is_app_settings(raw):
            return Config.from_dict(from_app(raw))
        return Config.from_dict(raw)

    # places inside Unity's parts
    @property
    def il2cpp_root(self) -> Path:
        return self.unity / "il2cpp"

    @property
    def emscripten(self) -> Path:
        return self.webgl / "BuildTools" / "Emscripten" / "emscripten"

    @property
    def sysroot(self) -> Path:
        return self.emscripten / "cache" / "sysroot"

    @property
    def engine_archives(self) -> Path:
        return self.webgl / "BuildTools" / "lib" / "modules_wasm23"

    @property
    def variation(self) -> Path:
        return self.webgl / "Variations" / VARIANT

    @property
    def linked_dir(self) -> Path:
        return self.linked or self.work / "linked"

    @property
    def engine_assemblies(self) -> Path:
        return self.webgl / ENGINE_ASSEMBLIES

    @property
    def bundle_path(self) -> Path:
        return self.bundle or self.out.parent / BUNDLE_NAME

    @property
    def llvm_bin(self) -> Path:
        """Where the toolchain's programs are: ``bin/`` (an LLVM install) or the folder itself (Unity's)."""
        llvm = Path(self.tools["llvm"])
        if not (llvm / "bin").is_dir() and any((llvm / name).is_file() for name in ("clang++", "clang++.exe")):
            return llvm
        return llvm / "bin"


def _plain_address(address: str) -> bool:
    """An address that can go into the build (as ``k2c.phonebuild`` has it): printable ASCII without
    ``; % $ @ " '`` (``@`` would put a key into it)."""
    return all(0x21 <= ord(c) <= 0x7E and c not in ';%$@"\'' for c in address)


# -- the patcher app's settings ----------------------------------------------------------------
#
# The app writes one settings file for both builds (``PhoneBuildConfig.java``, the file
# ``k2c.phonebuild`` reads). Given that file, this build works out its own configuration from it:
# the same game copy, Unity's parts, tool folders, DLC, relay and options, its own folders under
# ``<work>/web``, and the browser target's tools where step 3 put them (``k2c.webtools``).

#: The browser build's folders under the run's work folder.
APP_WORK = "web"
#: Where the Android player's FMOD (and with it the audio's setup headers) is in Unity's parts.
ANDROID_LIBUNITY = Path("PlaybackEngines") / "AndroidPlayer" / "Variations" / "il2cpp" / "Release" / "Libs"
#: Programs of the browser target in the APK's native library directory: name -> link in the tools.
APP_PROGRAMS = {"libk2cnode.so": "bin/node", "libk2cwasmopt.so": "bin/wasm-opt"}


def is_app_settings(raw) -> bool:
    """True for the app's settings file (it names an ABI and the app's tool folders), as opposed to
    a configuration written for this build alone (it names ``webgl``)."""
    return isinstance(raw, dict) and "webgl" not in raw and isinstance(raw.get("tools"), dict) \
        and "abi" in raw and "libs" in raw["tools"] and "root" in raw["tools"]


def from_app(raw: dict) -> dict:
    """This build's configuration from the app's settings (see above)."""
    tools_raw = raw["tools"]
    libs, root = Path(tools_raw["libs"]), Path(tools_raw["root"])
    unity, work = Path(raw.get("unity") or "."), Path(raw.get("work") or ".")
    web_work = work / APP_WORK
    options = raw.get("web") if isinstance(raw.get("web"), dict) else {}
    webtools = Path(options.get("tools") or root.parent / "webtools")
    clang = Path(tools_raw.get("clang") or root / "tc")
    python = Path(tools_raw.get("python") or root / "python")
    low_memory = bool(raw.get("low_memory", False))
    tools = {
        "dotnet": str(work / "il2cpp-tools" / "build" / "deploy"),
        "llvm": str(clang), "clang_args": ["-no-canonical-prefixes"],
        "python": [str(libs / "libk2cpython.so")], "python_home": str(python),
        "node": str(webtools / APP_PROGRAMS["libk2cnode.so"]), "binaryen": str(webtools),
        "library_path": [str(webtools / "lib"), str(clang / "lib"), str(python / "lib")],
        "phonepatch": str(tools_raw.get("phonepatch") or root / "dotnet" / "phonepatch"),
        "icall_writer": [*tools_raw.get("dotnet_host", [str(libs / "libk2cdotnet.so")]),
                         str(web_work / "icall-writer" / "InternalCallRegistrationWriter.exe")],
    }
    if tools_raw.get("dotnet_host"):
        tools["dotnet_host"] = list(tools_raw["dotnet_host"])
    # On every device, not only a low-memory one: the invoker table's compile and wasm-opt are
    # stopped by Android's allocator itself, whatever memory the device has (see the module's text).
    tools["fileheap"] = str(web_work / "fileheap" / "libfileheap.so")
    out = Path(raw.get("out") or ".")
    return {
        "unity": str(unity), "webgl": str(unity / "PlaybackEngines" / "WebGLSupport"),
        "parts": raw.get("parts") or "", "work": str(web_work), "out": str(web_work / "site"),
        "bundle": str(out / BUNDLE_NAME), "tools": tools,
        "depot": raw.get("depot") or None, "dlc": raw.get("dlc", []), "relay": raw.get("relay"),
        "release_url": raw.get("release_url"),
        "jobs": raw.get("jobs", 1), "memory_mb": raw.get("memory_mb", 1536), "low_memory": low_memory,
        "generics": raw.get("generics", "default"), "link_opt": options.get("link_opt", "O1"),
        "optimize": options.get("optimize", "roundtrip"), "astc": options.get("astc", True),
        "vorbis_library": str(unity / ANDROID_LIBUNITY / str(raw.get("abi")) / "libunity.so"),
        "keep_intermediates": raw.get("keep_intermediates", True), "use_anyway": raw.get("use_anyway", False),
        "app": raw,
    }


def _symlink(target: Path, link: Path) -> None:
    """``link`` pointing at ``target`` (made again when it points elsewhere: the app's native
    library directory moves when the app is updated)."""
    if link.is_symlink() and os.readlink(link) == str(target):
        return
    if link.is_symlink() or link.is_file():
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, link)


def prepare_app(config: Config, stage_id: str, say=print) -> None:
    """What an app run needs before a stage, made once and kept: the links to the browser target's
    programs, the .NET tools laid out for this device (shared with the Android build), the
    internal-call writer's folder and, for a low-memory run, the file-backed allocator."""
    raw = config.app
    if raw is None:
        return
    libs, root = Path(raw["tools"]["libs"]), Path(raw["tools"]["root"])
    webtools = Path(config.tools["binaryen"])
    for library, name in APP_PROGRAMS.items():
        _symlink(libs / library, webtools / name)
    _symlink(libs / "libk2clld.so", Path(config.tools["llvm"]) / "bin" / "wasm-ld")
    if stage_id in ("link-managed", "convert", "registration"):
        from . import phonebuild
        phonebuild.Build(phonebuild.Config.from_dict(raw), say).prepare_dotnet()
    if stage_id == "registration":
        icall_layout(config.unity, Path(config.tools["dotnet"]), Path(config.tools["icall_writer"][-1]).parent)
    if config.tools.get("fileheap") and stage_id in ("compile", "optimize"):
        build_fileheap(config, root / "native" / "fileheap.c", Path(config.tools["fileheap"]),
                       str(raw.get("abi")), say)


def icall_layout(unity: Path, deploy: Path, target: Path) -> Path:
    """Unity's internal-call writer as a self-contained .NET folder for this device: its own files
    (copied: the .NET starter takes the folder of the real file as the program's), everything of
    the prepared .NET folder by link, and il2cpp's runtime settings under the writer's name."""
    writer = unity / "Tools" / "BuildPipeline" / "InternalCallRegistrationWriter"
    own = sorted(path for path in writer.iterdir() if path.is_file()) if writer.is_dir() else []
    if not any(path.name == "InternalCallRegistrationWriter.exe" for path in own):
        raise ToolError(f"{writer} holds no InternalCallRegistrationWriter.exe")
    settings = deploy / "il2cpp.runtimeconfig.json"
    if not settings.is_file():
        raise ToolError(f"{settings} is missing: the .NET tools are not prepared")
    key = json.dumps([_stamp(writer), _stamp(deploy)])
    stamp = target / "k2c-layout.json"
    if stamp.is_file() and stamp.read_text(encoding="utf-8") == key:
        return target
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    names = set()
    for path in own:
        shutil.copyfile(path, target / path.name)
        names.add(path.name)
    for path in sorted(deploy.iterdir()):
        if path.name not in names and not path.name.endswith(".json") and path.is_file():
            os.symlink(path.resolve(), target / path.name)
    shutil.copyfile(settings, target / "InternalCallRegistrationWriter.runtimeconfig.json")
    stamp.write_text(key, encoding="utf-8")
    return target


#: The target triple and API level of the allocator library (the app's lowest Android version).
FILEHEAP_TRIPLES = {"arm64-v8a": "aarch64-linux-android24", "x86_64": "x86_64-linux-android24"}


def build_fileheap(config: Config, shim: Path, target: Path, abi: str, say=print) -> Path:
    """The file-backed allocator (``apps/android-patcher/native/fileheap.c``) compiled with this
    device's clang against Doug Lea's malloc from Emscripten's sources (public domain)."""
    dlmalloc = config.emscripten / "system" / "lib" / "dlmalloc.c"
    for required in (shim, dlmalloc):
        if not required.is_file():
            raise ToolError(f"{required} is missing: the file-backed allocator cannot be built")
    if abi not in FILEHEAP_TRIPLES:
        raise ToolError(f"no file-backed allocator for the ABI {abi!r}")
    raw = config.app or {}
    sysroot = Path(raw.get("tools", {}).get("sysroot") or Path(raw.get("tools", {}).get("root", ".")) / "ndk" / "sysroot")
    command = [str(program(config.llvm_bin / "clang")), *config.tools.get("clang_args", ()),
               f"--target={FILEHEAP_TRIPLES[abi]}", f"--sysroot={sysroot}", "-O2", "-fPIC", "-shared",
               f"-I{dlmalloc.parent}", "-o", str(target), str(shim), "-ldl"]
    key = json.dumps([command, _stamp(shim), _stamp(dlmalloc)])
    stamp = target.with_suffix(".key")
    if target.is_file() and stamp.is_file() and stamp.read_text(encoding="utf-8") == key:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    run_tool(command, config.work / "logs" / "fileheap.log", "building the file-backed allocator", tool_env(config))
    stamp.write_text(key, encoding="utf-8")
    say(f"fileheap: built {target}")
    return target


def program(path) -> Path:
    """``path``, or the same name with ``.exe`` where only that exists (a Windows toolchain)."""
    path = Path(path)
    if path.is_file() or path.suffix.lower() == ".exe":
        return path
    windows = path.with_name(path.name + ".exe")
    return windows if windows.is_file() else path


# -- small helpers -----------------------------------------------------------------------------

def progress(done: int, total: int, text: str) -> None:
    print(f"@progress {int(done)} {int(total)} {' '.join(str(text).split())}", flush=True)


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _posix(path) -> str:
    return str(path).replace("\\", "/")


def _stamp(*paths: Path) -> list:
    """Name, size and time of files (folders: of their direct children), for a stage's input key."""
    out = []
    for path in paths:
        path = Path(path)
        entries = sorted(path.iterdir(), key=lambda p: p.name) if path.is_dir() else [path]
        for entry in entries:
            try:
                stat = entry.stat()
            except OSError:
                out.append([entry.name, None])
                continue
            out.append([entry.name, stat.st_size, stat.st_mtime_ns])
    return out


def tool_env(config: Config, extra: dict | None = None) -> dict:
    """Environment for the tools: their library folders, and scratch folders in the work folder."""
    home, tmp = config.work / "home", config.work / "tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items()
           if key not in ("PYTHONHOME", "PYTHONPATH", "PYTHONPYCACHEPREFIX", "LD_PRELOAD")}
    paths = [p for p in config.tools.get("library_path", ()) if p]
    if paths:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
    env.update(HOME=str(home), TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    env.update(extra or {})
    return env


def fileheap_env(config: Config, env: dict, name: str, megabytes: int = 14336) -> tuple[dict, Path | None]:
    """``env`` with the file-backed allocator preloaded for one tool, when one is configured."""
    library = config.tools.get("fileheap")
    if not library:
        return env, None
    if not Path(library).is_file():
        raise ToolError(f"{library} (tools.fileheap) is missing")
    heap = config.work / "tmp" / f"heap-{name}.bin"
    heap.parent.mkdir(parents=True, exist_ok=True)
    return {**env, "LD_PRELOAD": str(library), "K2C_HEAP_FILE": str(heap), "K2C_HEAP_MB": str(megabytes)}, heap


def run_tool(command: list, log: Path, what: str, env: dict | None = None, cwd: Path | None = None):
    from . import nativebuild
    log.parent.mkdir(parents=True, exist_ok=True)
    measured = nativebuild.run_measured([str(word) for word in command], log, cwd=cwd, env=env,
                                        crash_tries=nativebuild.CRASH_TRIES)
    if measured.returncode != 0:
        tail = "\n".join(Path(log).read_text(encoding="utf-8", errors="replace").splitlines()[-40:])
        raise ToolError(f"{what} failed with exit code {measured.returncode} (log: {log}):\n{tail}")
    return measured


def response_file(path: Path, arguments: list, quoted: bool = False) -> str:
    """An ``@file`` for a tool; ``quoted``: Emscripten splits its response files by shell rules."""
    lines = []
    for argument in arguments:
        text = _posix(argument) if isinstance(argument, Path) else str(argument)
        if quoted:
            text = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        lines.append(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return f"@{_posix(path)}"


# -- Emscripten on the device ------------------------------------------------------------------

def emscripten_config_text(config: Config) -> str:
    """The ``.emscripten`` file: where this device's LLVM, node and binaryen are."""
    tools = config.tools
    lines = [f"LLVM_ROOT = {_posix(config.llvm_bin)!r}", f"NODE_JS = {_posix(program(tools['node']))!r}",
             f"EMSCRIPTEN_ROOT = {_posix(config.emscripten)!r}", "FROZEN_CACHE = True",
             "COMPILER_ENGINE = NODE_JS", "JS_ENGINES = [NODE_JS]"]
    if tools.get("binaryen"):
        lines.insert(2, f"BINARYEN_ROOT = {_posix(tools['binaryen'])!r}")
    return "\n".join(lines) + "\n"


def emcc_env(config: Config) -> dict:
    path = config.work / "emscripten.config"
    text = emscripten_config_text(config)
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    extra = {"EM_CONFIG": str(path), "EM_CACHE": str(config.emscripten / "cache"), "EM_FROZEN_CACHE": "1",
             "EMCC_SKIP_SANITY_CHECK": "1", "EMCC_TEMP_DIR": str(config.work / "tmp"), "PYTHONDONTWRITEBYTECODE": "1"}
    if config.tools.get("python_home"):
        extra["PYTHONHOME"] = str(config.tools["python_home"])      # a Python that does not find its own library
    return tool_env(config, extra)


def emcc_command(config: Config, *arguments) -> list[str]:
    emcc = config.emscripten / "emcc.py"
    if not emcc.is_file():
        raise ToolError(f"{emcc} is missing from the WebGL parts")
    return [*config.tools["python"], "-B", str(emcc), *[str(a) for a in arguments]]


# -- compile -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Unit:
    source: Path
    object: Path
    language: str            # "c" or "c++"
    group: str               # generated, runtime, zlib, bdwgc, registration
    flags: tuple[str, ...]   # between the driver's own arguments and "-o"
    big: bool = False        # compiled alone, with the heap in a file when one is configured


def _base_unit_flags(language: str, exceptions: bool, defines: tuple[str, ...], includes: list[Path],
                opt: str = "-O3", undefines: tuple[str, ...] = (), threadsafe_statics_off: bool = True) -> tuple[str, ...]:
    flags = [*_HEAD]
    if language == "c++":
        if threadsafe_statics_off:
            flags.append("-fno-threadsafe-statics")
        flags.append("-std=c++17")
    elif not exceptions:
        flags.append("-fno-exceptions")
    flags += [*_WARNINGS, "-fexceptions" if exceptions else "-fno-exceptions"]
    if language == "c++":
        flags.append("-fno-rtti")
    flags += [opt, *_CODE]
    flags += [f"-D{define}" for define in defines]
    flags += [f"-I{_posix(path)}" for path in includes]
    flags += [*CLANG_FEATURES]
    flags += [f"-U{name}" for name in undefines]
    return tuple(flags)


def compile_plan(cpp_dir: Path, il2cpp_root: Path, obj_dir: Path, low_memory: bool = False,
                 big_source_mb: float = BIG_SOURCE_MB) -> list[Unit]:
    """Every source file of the browser build's ``GameAssembly`` part with its flags, in a stable
    order: il2cpp's output, its runtime (file by file, where Unity's driver lumps), zlib and the
    collector, as Unity's driver compiles them for WebGL."""
    cpp_dir, il2cpp_root, obj_dir = Path(cpp_dir), Path(il2cpp_root), Path(obj_dir)
    runtime, external = il2cpp_root / "libil2cpp", il2cpp_root / "external"
    if not (runtime / "il2cpp-config.h").is_file():
        raise ToolError(f"il2cpp's runtime sources were not found at {runtime}")
    shared = [runtime / "pch", runtime, external / "baselib" / "Include",
              runtime / "os" / "ClassLibraryPAL" / "brotli" / "include",
              external / "baselib" / "Platforms" / "WebGL" / "Include"]
    generated_defines = (*_COMMON, "HAVE_BDWGC_GC", "NDEBUG")
    runtime_defines = (*_COMMON, "GC_NOT_DLL", "IL2CPP_DEFAULT_DATA_DIR_PATH=Data", "NDEBUG")

    def language(path: Path) -> str:
        return "c" if path.suffix == ".c" else "c++"

    from . import nativebuild
    maps = nativebuild.source_path_maps(il2cpp_root, cpp_dir)   # no folder names of this machine in the module

    def _unit_flags(*arguments, **options) -> tuple[str, ...]:
        return _base_unit_flags(*arguments, **options) + maps

    units: list[Unit] = []
    generated = sorted(p for p in cpp_dir.rglob("*") if p.suffix in (".cpp", ".c") and p.is_file())
    if not generated:
        raise ToolError(f"no generated C++ in {cpp_dir}: run the conversion first")
    for source in generated:
        name = "__".join(source.relative_to(cpp_dir).with_suffix("").parts)
        lang = language(source)
        big = lang == "c++" and source.stat().st_size > big_source_mb * 2**20
        flags = _unit_flags(lang, True, generated_defines, [cpp_dir, *shared],
                            "-O0" if big and low_memory else "-O3")
        units.append(Unit(source, obj_dir / "generated" / f"{name}.o", lang, "generated", flags, big))
    sources = sorted(p for p in runtime.rglob("*") if p.suffix in (".cpp", ".c") and p.is_file()
                     and p.relative_to(runtime).parts[0] != "pch")
    for source in sources:
        name = "__".join(source.relative_to(il2cpp_root).with_suffix("").parts)
        units.append(Unit(source, obj_dir / "runtime" / f"{name}.o", language(source), "runtime",
                          _unit_flags(language(source), True, runtime_defines,
                                      [external / "bdwgc" / "include", *shared])))
    for source in sorted((external / "zlib").glob("*.c")):
        units.append(Unit(source, obj_dir / "zlib" / f"{source.stem}.o", "c", "zlib",
                          _unit_flags("c", False, ("NDEBUG",), [])))
    bdwgc = external / "bdwgc"
    for name in _BDWGC_SOURCES:
        units.append(Unit(bdwgc / "extra" / name, obj_dir / "bdwgc" / f"{Path(name).stem}.o", "c", "bdwgc",
                          _unit_flags("c", True, _BDWGC_DEFINES, [bdwgc / "libatomic_ops" / "src", bdwgc / "include"],
                                      undefines=_BDWGC_UNDEFINES)))
    missing = [str(unit.source) for unit in units if not unit.source.is_file()]
    if missing:
        raise ToolError("il2cpp runtime sources are missing: " + ", ".join(missing[:5]))
    return units


def compile_command(config: Config, unit: Unit) -> list[str]:
    """clang called directly, with what Emscripten's driver adds for these settings."""
    clang = program(config.llvm_bin / "clang++")
    return [str(clang), *config.tools.get("clang_args", ()), *DRIVER_HEAD, f"--sysroot={_posix(config.sysroot)}", *DRIVER_SSE, *unit.flags,
            "-o", _posix(unit.object), "-c", "-x", unit.language, _posix(unit.source)]


def _unit_key(command: list[str], source: Path) -> str:
    stat = source.stat()
    return hashlib.sha256(json.dumps([FORMAT, command, stat.st_size, stat.st_mtime_ns]).encode()).hexdigest()


def compile_units(config: Config, units: list[Unit], say=print) -> dict:
    """Compile what is not up to date: ordinary files ``jobs`` at a time, the big ones one by one
    afterwards. Safe to kill and start again."""
    from . import nativebuild
    env = tool_env(config)
    logs = config.work / "logs" / "compile"
    logs.mkdir(parents=True, exist_ok=True)
    todo, keys = [], {}
    for unit in units:
        command = compile_command(config, unit)
        key = _unit_key(command, unit.source)
        keys[unit.object] = (command, key)
        marker = unit.object.with_suffix(".key")
        if unit.object.is_file() and marker.is_file() and marker.read_text(encoding="utf-8") == key:
            continue
        todo.append(unit)
    total, done = len(units), len(units) - len(todo)
    lock = threading.Lock()
    failures: list[str] = []
    peaks: list[tuple[int, str]] = []
    seconds = [0.0]
    progress(done, total, "compiling")

    def one(unit: Unit) -> None:
        nonlocal done
        if failures:
            return
        command, key = keys[unit.object]
        unit.object.parent.mkdir(parents=True, exist_ok=True)
        unit.object.unlink(missing_ok=True)
        unit_env, heap = (fileheap_env(config, env, unit.object.stem) if unit.big else (env, None))
        log = logs / f"{unit.group}-{unit.object.stem}.log"
        try:
            measured = nativebuild.run_measured(command, log, env=unit_env)
        finally:
            if heap is not None:
                heap.unlink(missing_ok=True)
        with lock:
            if measured.returncode != 0:
                tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:])
                failures.append(f"{unit.source.name} (exit code {measured.returncode}, log {log}):\n{tail}")
                return
            unit.object.with_suffix(".key").write_text(key, encoding="utf-8")
            done += 1
            seconds[0] += measured.seconds
            peaks.append((measured.peak or 0, unit.source.name))
            progress(done, total, f"compiling {unit.source.name}")

    ordinary = [unit for unit in todo if not unit.big]
    with ThreadPoolExecutor(max_workers=max(1, config.jobs)) as pool:
        list(pool.map(one, ordinary))
    for unit in (u for u in todo if u.big):
        say(f"compile: {unit.source.name} alone" + (", its heap in a file" if config.tools.get("fileheap") else ""))
        one(unit)
    if failures:
        raise ToolError("compiling failed: " + failures[0])
    peaks.sort(reverse=True)
    return {"files": total, "compiled": len(todo), "seconds_sum": round(seconds[0], 1),
            "largest": [{"file": name, "peak_mib": round(peak / 2**20)} for peak, name in peaks[:5]]}


# -- link --------------------------------------------------------------------------------------

def link_arguments(config: Config, objects: list[Path], out_js: Path, js_libraries: list[Path]) -> list:
    """The editor's emcc link line for the non-development WebAssembly 2023 player
    (``k2c.webbuild.link_arguments``; kept in step with it)."""
    tools_dir = config.webgl / "BuildTools"
    args: list = ["-sEXPORTED_RUNTIME_METHODS=[" + ",".join(f"'{m}'" for m in RUNTIME_METHODS) + "]",
                  "--output_eol", "linux", *WASM23_FLAGS,
                  "-sMIN_CHROME_VERSION=91", "-sMIN_FIREFOX_VERSION=89", "-sMIN_SAFARI_VERSION=160400",
                  "-sWASM=1", f"-{config.link_opt}", "-g0", "-sEXIT_RUNTIME=0"]
    settings = {
        "ABORTING_MALLOC": 1, "ALLOW_MEMORY_GROWTH": 1, "ASSERTIONS": 0, "DYNCALLS": 0, "ENVIRONMENT": "web",
        "EXPORT_NAME": "unityFramework", "FULL_ES3": 1, "GL_EXPLICIT_UNIFORM_BINDING": 1,
        "GL_EXPLICIT_UNIFORM_LOCATION": 1, "INITIAL_MEMORY": 32 * 2**20, "MAXIMUM_MEMORY": 2147418112,
        "MAX_WEBGL_VERSION": 2, "MEMORY_GROWTH_GEOMETRIC_CAP": 96 * 2**20, "MEMORY_GROWTH_GEOMETRIC_STEP": 0.2,
        "MODULARIZE": 1, "STACK_SIZE": "512KB", "WASM_BIGINT": 1,
    }
    args += [f"-s{key}={value}" for key, value in sorted(settings.items())]
    args.append("-lidbfs.js")
    for library in sorted((tools_dir / "lib").glob("*.js"), key=lambda p: p.name.lower()):
        args += ["--js-library", library]
    for pre in [tools_dir / "UserJsprePlaceholder.js"] + sorted((tools_dir / "prejs").glob("*.js"),
                                                                key=lambda p: p.name.lower()):
        args += ["--pre-js", pre]
    args += list(objects)
    args += sorted(config.engine_archives.glob("*.a"), key=lambda p: p.name.lower())
    args.append(config.variation / "baselib.a")
    for library in js_libraries:
        args += ["--js-library", library]
    args += ["-o", out_js]
    return args


def assemble_framework(build_js: str, jspre: list[str]) -> str:
    """``k2c.framework.js``: the linker's ``build.js`` with the plug-in placeholder line replaced."""
    if build_js.count(JSPRE_PLACEHOLDER) != 1:
        raise ToolError("build.js does not hold the plug-in placeholder line exactly once")
    return build_js.replace(JSPRE_PLACEHOLDER, "\n".join(jspre))


def wasm_opt_arguments(mode: str, source: Path, target: Path) -> list[str]:
    """``roundtrip``: read and write only (binaryen's writer alone makes the module a third
    smaller); ``O2``: the passes Emscripten runs for an -O2 link."""
    passes = list(WASM_OPT_O2) if mode == "O2" else []
    return [*passes, _posix(source), "-o", _posix(target), *WASM_OPT_FEATURES]


# -- the stages --------------------------------------------------------------------------------

@dataclass
class Build:
    config: Config
    say: object = print
    markers: dict = field(default_factory=dict)
    _copy_check: str | None = None

    @property
    def cpp(self) -> Path:
        return self.config.work / "il2cpp" / "cpp"

    @property
    def objects(self) -> Path:
        return self.config.work / "obj"

    @property
    def link_dir(self) -> Path:
        return self.config.work / "link"

    def log(self, name: str) -> Path:
        path = self.config.work / "logs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def dotnet_tool(self, name: str) -> list[str]:
        """Unity's managed tool by name, started the way this device starts .NET programs."""
        tools = Path(self.config.tools["dotnet"])
        found = program(tools / name)
        if found.exists():
            return [str(found)]
        host = self.config.tools.get("dotnet_host")
        dll = tools / f"{name}.dll"
        if host and dll.is_file():
            return [*host, str(dll)]
        raise ToolError(f"{name} is not prepared for this device in {tools}")

    @property
    def game_data(self) -> Path | None:
        """The game's ``Data`` folder: ``data`` when given, else the one inside ``depot``."""
        if self.config.data is not None:
            return self.config.data
        if self.config.depot is None:
            return None
        from .phonebuild import find_data
        return find_data(self.config.depot)

    def copy_check(self) -> str | None:
        """With a ``depot``: the copy's game version against the one the parts were made for
        (``k2c.phonebuild.parts_game_version``, ``versions.check_copy_version``), as the Android
        build checks it. ``"ok"``; ``"bypassed"`` when they differ and ``use_anyway`` is set (a
        warning line says so); a ToolError that says both versions otherwise. None without a depot
        (a developer's run on a ``data`` folder or on ``linked`` assemblies)."""
        if self.config.depot is None:
            return None
        if self._copy_check is None:
            from . import phonebuild, version as versions
            copy = phonebuild.game_version(self.needs_game("the check of the game copy"))
            problems, notes = versions.check_copy_version(copy, phonebuild.parts_game_version(self.config.parts),
                                                          self.config.use_anyway)
            if problems:
                raise ToolError(problems[0])
            for note in notes:
                self.say(note)
            self._copy_check = "bypassed" if notes else "ok"
        return self._copy_check

    def needs_game(self, what: str) -> Path:
        data = self.game_data
        if data is None:
            raise ToolError(f"{what} needs the game: 'depot' is missing from the configuration")
        return data

    def js_parts(self) -> tuple[list[Path], list[Path]]:
        lib = self.config.parts / "web" / "lib"
        return sorted(lib.glob("*.jslib"), key=lambda p: p.name), sorted(lib.glob("*.jspre"), key=lambda p: p.name)


def patch_command(config: Config, data: Path, out: Path) -> list:
    """The patch tool's command for the browser build: the prebuilt browser mod (``parts/web/mod``)
    and the plans, the WebGL player's engine assemblies, the DLC of the copy. The relay is not
    stamped into the mod: the browser build carries it in ``k2c-build.json`` (``site``), as the
    developer's web build does, so one compiled game serves any relay."""
    from . import phonebuild, version as versions
    mod_dir = config.parts / "web" / "mod"
    plans = [mod_dir / "plan.json"] + sorted((mod_dir / "plan.d").glob("*.json"))
    tool = program(Path(config.tools.get("phonepatch") or config.parts / "phonepatch") / "k2c-phonepatch")
    for required in (mod_dir / "K2C.Mod.dll", plans[0], tool, config.engine_assemblies / "UnityEngine.CoreModule.dll"):
        if not Path(required).is_file():
            raise ToolError(f"{required} is missing")
    command = [tool, "patch", "--managed", Path(data) / "Managed", "--engine", config.engine_assemblies,
               "--mod", mod_dir / "K2C.Mod.dll"]
    for item in plans:
        command += ["--plan", item]
    command += ["--out", out, "--work", config.work / "patch-work",
                "--owned-dlc", "+".join(str(app) for app in config.dlc) or "+"]
    game = phonebuild.game_version(data)
    if game:
        command += ["--game-version", game]
    if config.release_url:
        command += ["--release-url", config.release_url]
    return command + ["--patch-version", versions.PATCH_VERSION, "--protocol", str(versions.PROTOCOL_VERSION)]


def _patch(build: Build) -> list[Path]:
    from . import phonebuild, version as versions
    config = build.config
    data = build.needs_game("patch")
    out = config.work / "patched"
    shutil.rmtree(out, ignore_errors=True)
    command = patch_command(config, data, out)
    run_tool(command, build.log("patch.log"), "patching the game's code", tool_env(config), cwd=config.work)
    shutil.rmtree(config.work / "patch-work", ignore_errors=True)
    managed = data / "Managed"
    changed = sorted(path.name for path in out.glob("*.dll")
                     if not (managed / path.name).is_file()
                     or (managed / path.name).read_bytes() != path.read_bytes())
    if "K2C.Mod.dll" not in changed:
        raise ToolError(f"the patch tool wrote no K2C.Mod.dll into {out}")
    summary = config.work / "patched.json"
    _write_json(summary, {"changed": changed, "owned_dlc": list(config.dlc), "game_version": phonebuild.game_version(data),
                          "copy_check": build.copy_check(), "release_url": config.release_url,
                          "patch_version": versions.PATCH_VERSION, "protocol": versions.PROTOCOL_VERSION,
                          "target": "web"})
    build.say(f"patch: {', '.join(changed)}; owned DLC {list(config.dlc) or 'none'}")
    return [out, summary]


def stage_assemblies(build: Build) -> None:
    """``<work>/staged`` and ``staged.json``: the game's assemblies with the patched ones and the
    mod in place, the WebGL player's engine assemblies and the ahead-of-time class libraries."""
    from . import il2cpp
    from .unity import UnityEditor, data_unity_version
    config = build.config
    data = build.needs_game("link-managed")
    changed = json.loads((config.work / "patched.json").read_text(encoding="utf-8"))["changed"]
    overrides = {name: config.work / "patched" / name for name in changed}
    editor = UnityEditor(data_unity_version(data), config.unity)
    staged = il2cpp.stage(data / "Managed", il2cpp.listed_assemblies(data), editor, config.work / "staged", overrides,
                          engine_dir=config.engine_assemblies)
    _write_json(config.work / "staged.json", {"game": staged.game, "engine": staged.engine,
                                               "class_libraries": staged.class_libraries,
                                               "skipped": staged.skipped, "roots": staged.roots})
    build.say(f"link-managed: staged {len(staged.game)} game, {len(staged.engine)} engine, "
              f"{len(staged.class_libraries)} class library assemblies; skipped {len(staged.skipped)}")


def _link_managed(build: Build) -> list[Path]:
    """UnityLinker for WebGL over ``<work>/staged`` (the game's, the patched and the WebGL engine
    assemblies, as ``k2c.il2cpp.stage`` lays them out; staged here when the game is configured)."""
    config = build.config
    staged, linked = config.work / "staged", config.work / "linked"
    roots_file = config.work / "staged.json"
    if build.game_data is not None:
        stage_assemblies(build)
    if not staged.is_dir() or not roots_file.is_file():
        raise ToolError(f"{staged} and {roots_file} are missing: stage the assemblies first")
    roots = json.loads(roots_file.read_text(encoding="utf-8"))["roots"]
    shutil.rmtree(linked, ignore_errors=True)
    linked.mkdir(parents=True)
    arguments = [f"--out={_posix(linked)}", f"--search-directory={_posix(staged)}",
                 f"--include-directory={_posix(staged)}", "--dotnetruntime=il2cpp", f"--dotnetprofile={PROFILE}",
                 "--use-editor-options", "--rule-set=Conservative", "--platform=WebGL",
                 "--architecture=EmscriptenJavaScript"]
    arguments += [f"--include-unity-root-assembly={_posix(staged / name)}" for name in roots]
    arguments += [f"--allowed-assembly={_posix(path)}" for path in sorted(staged.glob("*.dll"))]
    log = build.log("unitylinker.log")
    os.chdir(config.work)      # the .NET host must not be started from its own folder
    run_tool([*build.dotnet_tool("UnityLinker"), response_file(log.with_suffix(".rsp"), arguments)], log,
             "UnityLinker", tool_env(config))
    kept = sorted(path.name for path in linked.glob("*.dll"))
    missing = sorted(set(roots) - set(kept))
    if missing:
        raise ToolError(f"UnityLinker dropped assemblies that must be kept: {', '.join(missing)}")
    build.say(f"link-managed: UnityLinker kept {len(kept)} assemblies")
    if build.game_data is not None:
        shutil.rmtree(staged, ignore_errors=True)      # read once; staged again from the game when needed
    return [linked]


def convert_arguments(config: Config, linked: Path, work: Path, gc_slice: int | None = None) -> list[str]:
    assemblies = sorted(Path(linked).glob("*.dll"), key=lambda p: p.name.lower())
    if not assemblies:
        raise ToolError(f"no assemblies in {linked}: run UnityLinker first")
    # Named one by one, in an order that does not depend on the file system (a folder's own order
    # differs between hosts and changes the tables il2cpp writes).
    arguments = ["--convert-to-cpp", "--emit-null-checks", "--enable-array-bounds-check",
                 f"--dotnetprofile={PROFILE}", "--platform=WebGL", "--architecture=EmscriptenJavaScript",
                 "--configuration=Release", f"--generatedcppdir={_posix(work / 'cpp')}",
                 f"--data-folder={_posix(work / 'data')}", *[f"--assembly={_posix(path)}" for path in assemblies],
                 f"--jobs={config.jobs}", "--verbose"]
    if gc_slice:
        arguments.append(f"--incremental-g-c-time-slice={gc_slice}")
    option = GENERICS[config.generics]
    if option:
        arguments.append(f"--generics-option={option}")
    return arguments


def _convert(build: Build) -> list[Path]:
    config = build.config
    work = config.work / "il2cpp"
    shutil.rmtree(work / "cpp", ignore_errors=True)
    shutil.rmtree(work / "data", ignore_errors=True)
    gc_slice = None
    if build.game_data is not None:
        from . import il2cpp
        gc_slice = il2cpp.incremental_gc_slice(build.game_data)
    log = build.log("il2cpp-convert.log")
    arguments = convert_arguments(config, config.linked_dir, work, gc_slice)
    os.chdir(config.work)
    measured = run_tool([*build.dotnet_tool("il2cpp"), response_file(log.with_suffix(".rsp"), arguments)], log,
                        "il2cpp's conversion", tool_env(config))
    metadata = work / "data" / "Metadata" / "global-metadata.dat"
    if not metadata.is_file():
        raise ToolError(f"il2cpp reported success but {metadata} is missing")
    build.say(f"convert: {sum(1 for _ in (work / 'cpp').iterdir())} files of C++ in {measured.seconds:.0f} s")
    return [work / "cpp", work / "data"]


def _compile(build: Build) -> list[Path]:
    config = build.config
    units = compile_plan(build.cpp, config.il2cpp_root, build.objects, config.low_memory)
    report = compile_units(config, units, build.say)
    _write_json(config.work / "compile.json", report)
    build.say(f"compile: {report['compiled']} of {report['files']} files compiled; largest "
              + ", ".join(f"{item['file']} {item['peak_mib']} MiB" for item in report["largest"][:2]))
    return [build.objects]


def _registration(build: Build) -> list[Path]:
    """The engine's class and internal-call registration and our stubs, compiled like the rest."""
    config = build.config
    try:
        from . import webbuild
    except ImportError as error:
        raise ToolError("the registration sources are written by k2c.webbuild, which is missing from "
                        "this checkout") from error
    gen = config.work / "gen"
    gen.mkdir(parents=True, exist_ok=True)
    linked = config.linked_dir
    module = webbuild.WebGLModule(config.webgl)
    modules, notes = webbuild.registered_modules(module, webbuild.Variant(VARIANT), linked)
    for note in notes:
        build.say(f"registration: {note}")
    (gen / "UnityClassRegistration.cpp").write_text(webbuild.class_registration_source(modules), encoding="utf-8",
                                                     newline="\n")
    (gen / "K2CStubs.cpp").write_text(webbuild.STUBS_SOURCE, encoding="utf-8", newline="\n")
    # Unity's writer is a .NET program of its own (the editor runs it with Mono). ``tools.icall_writer``
    # is the command that starts it on this device; without it, a .NET starter and Unity's file.
    starter = config.tools.get("icall_writer")
    if not starter:
        writer = config.unity / "Tools" / "BuildPipeline" / "InternalCallRegistrationWriter" / \
            "InternalCallRegistrationWriter.exe"
        host = config.tools.get("dotnet_host")
        if not writer.is_file() or not host:
            raise ToolError(f"{writer} or 'tools.dotnet_host' is missing: the internal-call table cannot be written")
        starter = (*host, str(writer))
    # In the order a Windows host lists them (names compared without regard to case). The writer
    # still orders type names by the host's text rules, so its file has the same lines in another
    # order on a device (docs/patchers/phone-patcher-web.md); the registrations are the same.
    dlls = sorted(linked.glob("UnityEngine.*Module.dll"), key=lambda path: path.name.lower())
    icalls = gen / "UnityICallRegistration.cpp"
    os.chdir(config.work)
    run_tool([*starter, f"-output={icalls}", f"-summary={gen / 'icallsummary.txt'}",
              "-assembly=" + ";".join(str(path) for path in dlls)], build.log("icalls.log"),
             "writing the internal-call table", tool_env(config))
    units = [Unit(gen / f"{name}.cpp", build.objects / "registration" / f"{name}.o", "c++", "registration",
                  ("-O2", "-std=c++17", "-fvisibility=hidden", *CLANG_FEATURES))
             for name in ("UnityClassRegistration", "UnityICallRegistration", "K2CStubs")]
    compile_units(config, units, build.say)
    return [unit.object for unit in units]


def link_inputs(build: Build) -> list[Path]:
    """Registration objects first, then everything else, in a stable order."""
    objects = build.objects
    registration = [objects / "registration" / f"{name}.o"
                    for name in ("UnityClassRegistration", "UnityICallRegistration", "K2CStubs")]
    rest = sorted(path for group in ("generated", "runtime", "zlib", "bdwgc")
                  for path in (objects / group).glob("*.o"))
    missing = [str(path) for path in registration if not path.is_file()]
    if missing or not rest:
        raise ToolError("objects are missing: " + (", ".join(missing) or str(objects)))
    return registration + rest


def _link(build: Build) -> list[Path]:
    config = build.config
    link_dir = build.link_dir
    link_dir.mkdir(parents=True, exist_ok=True)
    out_js = link_dir / "build.js"
    for stale in (out_js, out_js.with_suffix(".wasm")):
        stale.unlink(missing_ok=True)
    js_libraries, _ = build.js_parts()
    arguments = link_arguments(config, link_inputs(build), out_js, js_libraries)
    rsp = response_file(link_dir / "link.rsp", arguments, quoted=True)
    measured = run_tool(emcc_command(config, rsp), build.log("link.log"), "linking the browser build",
                        emcc_env(config), cwd=link_dir)
    wasm = out_js.with_suffix(".wasm")
    if not wasm.is_file() or not out_js.is_file():
        raise ToolError(f"the linker reported success but {wasm} or {out_js} is missing")
    build.say(f"link: {wasm.stat().st_size / 2**20:.1f} MiB of wasm in {measured.seconds:.0f} s")
    return [out_js, wasm]


def _optimize(build: Build) -> list[Path]:
    config = build.config
    source, target = build.link_dir / "build.wasm", build.link_dir / "optimized.wasm"
    target.unlink(missing_ok=True)
    if config.optimize == "none":
        shutil.copyfile(source, target)
        return [target]
    wasm_opt = program(Path(config.tools["binaryen"]) / "bin" / "wasm-opt")
    if not wasm_opt.is_file():
        raise ToolError(f"{wasm_opt} is missing")
    env = tool_env(config, {"BINARYEN_CORES": "1" if config.low_memory else str(config.jobs)})
    env, heap = fileheap_env(config, env, "wasm-opt")
    try:
        measured = run_tool([wasm_opt, *wasm_opt_arguments(config.optimize, source, target)],
                            build.log("wasm-opt.log"), "wasm-opt", env)
    finally:
        if heap is not None:
            heap.unlink(missing_ok=True)
    build.say(f"optimize ({config.optimize}): {source.stat().st_size / 2**20:.1f} to "
              f"{target.stat().st_size / 2**20:.1f} MiB in {measured.seconds:.0f} s")
    return [target]


def _framework(build: Build) -> list[Path]:
    config = build.config
    _, jspre = build.js_parts()
    out = config.out / "Build"
    out.mkdir(parents=True, exist_ok=True)
    framework, wasm = out / f"{BASE_NAME}.framework.js", out / f"{BASE_NAME}.wasm"
    text = assemble_framework((build.link_dir / "build.js").read_text(encoding="utf-8"),
                              [path.read_text(encoding="utf-8") for path in jspre])
    framework.write_text(text, encoding="utf-8", newline="\n")
    shutil.copyfile(build.link_dir / "optimized.wasm", wasm)
    metadata = config.work / "il2cpp" / "data"
    summary = {"framework": str(framework), "wasm": str(wasm), "wasm_bytes": wasm.stat().st_size,
               "optimize": config.optimize, "link_opt": config.link_opt, "generics": config.generics,
               "metadata": str(metadata) if metadata.is_dir() else None}
    _write_json(config.out / "phoneweb.json", summary)
    return [framework, wasm, config.out / "phoneweb.json"]


def _data(build: Build) -> list[Path]:
    """The data half, as the developer's web build makes it (``k2c.webgame.build_data``): every
    audio clip as a file, the shader programs translated, the game data converted for the WebGL
    player and cut into the data pack (and, with ``astc``, the ASTC texture pack)."""
    from . import webbuild, webgame
    config = build.config
    data = build.needs_game("data")
    metadata = config.work / "il2cpp" / "data"
    linked = sorted(path.name for path in config.linked_dir.glob("*.dll"))
    if not (metadata / "Metadata" / "global-metadata.dat").is_file() or not linked:
        raise ToolError("the data half needs the converted code's metadata and the linked assemblies: run 'convert'")
    steps = ("export audio clips", "translate shaders", "convert game data", "write the data pack",
             "convert textures to ASTC 4x4", "write the ASTC data pack")
    count = [0]

    def say(text: str) -> None:
        build.say(text)
        for number, name in enumerate(steps, 1):
            if text.rstrip().endswith(f"] {name} ..."):
                count[0] = number
                progress(number - 1, len(steps) if config.astc else 4, name)

    work = config.work / "data"
    stamp = webgame.build_data(data, metadata, webbuild.WebGLModule(config.webgl).default_resources, set(linked),
                               config.out, work, with_shaders=True, jobs=config.jobs, astc=config.astc, say=say,
                               ffmpeg=str(program(config.tools["ffmpeg"])) if config.tools.get("ffmpeg") else None,
                               vorbis_library=config.vorbis_library)
    outputs = [work / "data.json", config.out / stamp["pack"], config.out / stamp["audio"]]
    return outputs + [config.out / "StreamingAssets"] if stamp.get("streaming") else outputs


def _site(build: Build) -> list[Path]:
    """The output folder as the game page reads it: the code under names that carry its hash with
    gzip copies (no brotli: the browser file stores gzip), ``k2c-build.json`` with the relay as
    ``K2C_RELAY_DEFAULT``, and the game page when the parts bring one."""
    from . import version as versions, webbuild, webgame
    from .build import PORT_VERSION
    from .unity import data_unity_version
    config = build.config
    data = build.needs_game("site")
    stamp = json.loads((config.work / "data" / "data.json").read_text(encoding="utf-8"))
    built = config.out / "Build"
    code = webgame.write_code(config.out, built / f"{BASE_NAME}.framework.js", built / f"{BASE_NAME}.wasm",
                              brotli=False)
    page = config.parts / "web" / "page"
    if (page / "index.html").is_file():
        webgame.write_page(config.out, page, brotli=False)
    patched = config.work / "patched.json"
    game_version = (json.loads(patched.read_text(encoding="utf-8")).get("game_version") if patched.is_file()
                    else None) or "unknown"
    description = {
        "game_version": game_version, "port_version": PORT_VERSION, "patch_version": versions.PATCH_VERSION,
        "protocol": versions.PROTOCOL_VERSION, "unity": data_unity_version(data),
        "framework": code["framework"], "wasm": code["wasm"], "wasm_bytes": code["wasm_bytes"],
        "pack": stamp["pack"], "audio": stamp["audio"],
        **({"packs": {name: entry["pack"] for name, entry in stamp["packs"].items()}} if stamp.get("packs") else {}),
        "memory": {"initial": webbuild.INITIAL_MEMORY, "maximum": webbuild.MAXIMUM_MEMORY},
        "config": {"K2C_RELAY_DEFAULT": config.relay} if config.relay else {},
        "company": webgame.COMPANY, "product": webgame.PRODUCT,
    }
    target = webgame.write_description(config.out, description)
    summary = config.work / "site.json"
    _write_json(summary, {"code": code, "relay": config.relay, "owned_dlc": list(config.dlc),
                          "game_version": game_version, "copy_check": build.copy_check(),
                          "first_load_bytes": webgame.first_load_bytes(config.out, description, "gzip")})
    build.say(f"site: {code['wasm_bytes'] / 2**20:.1f} MiB of WebAssembly, relay {config.relay or 'none'}")
    return [target, config.out / code["framework"], config.out / code["wasm"], summary]


def _bundle(build: Build) -> list[Path]:
    """``game.k2cweb`` (``k2c.webbundle``), then read back whole: every entry's CRC-32 and SHA-256."""
    from . import webbundle
    config = build.config
    target = config.bundle_path
    try:
        manifest = webbundle.make(config.out, target)
        webbundle.verify(target)
    except webbundle.BundleError as error:
        raise ToolError(f"the browser file could not be written: {error}") from error
    build.say(f"bundle: {target} ({target.stat().st_size / 2**30:.2f} GB, {len(manifest['entries'])} entries); "
              + webbundle.describe(manifest, target.stat().st_size))
    return [target]


_STAGE_RUN = {"patch": _patch, "link-managed": _link_managed, "convert": _convert, "compile": _compile,
              "registration": _registration, "link": _link, "optimize": _optimize, "framework": _framework,
              "data": _data, "site": _site, "bundle": _bundle}


def _stage_inputs(build: Build, stage_id: str) -> list:
    """What a stage's result depends on besides the stages it reads."""
    config = build.config
    tools = {name: str(value) for name, value in sorted(config.tools.items())}
    if stage_id == "patch":
        data = build.game_data
        return [_stamp(data / "Managed") if data else None, list(config.dlc), config.release_url,
                _stamp(config.parts / "web" / "mod"), _stamp(config.engine_assemblies), tools.get("phonepatch")]
    if stage_id == "link-managed":
        if build.game_data is not None:
            return [_stamp(config.engine_assemblies), tools.get("dotnet")]
        return [_stamp(config.work / "staged"), tools.get("dotnet")]
    # The linked assemblies are stamped only when they come from outside: made by link-managed,
    # its key stands for them (and they may be deleted once read, keep_intermediates).
    linked = _stamp(config.linked) if config.linked is not None else None
    if stage_id == "convert":
        return [linked, config.generics, tools.get("dotnet")]
    if stage_id == "compile":
        return [config.low_memory, tools.get("llvm"), _stamp(config.sysroot / "include")[:3]]
    if stage_id == "registration":
        return [linked, tools.get("llvm")]
    if stage_id == "link":
        return [config.link_opt, _stamp(config.engine_archives), _stamp(config.parts / "web" / "lib"), tools]
    if stage_id == "optimize":
        return [config.optimize, tools.get("binaryen")]
    if stage_id == "data":
        data = build.game_data
        return [config.astc, tools.get("ffmpeg"), str(config.vorbis_library), _stamp(data) if data else None,
                str(config.out)]
    if stage_id == "site":
        return [config.relay, _stamp(config.parts / "web" / "page"), str(config.out)]
    if stage_id == "bundle":
        return [str(config.bundle_path)]
    return [_stamp(config.parts / "web" / "lib")]


def marker_path(config: Config, stage_id: str) -> Path:
    return config.work / "stages" / f"web-{stage_id}.json"


def stage_key(build: Build, stage_id: str) -> str:
    upstream = []
    for need in STAGE_BY_ID[stage_id].needs:
        path = marker_path(build.config, need)
        upstream.append(json.loads(path.read_text(encoding="utf-8")).get("key") if path.is_file() else None)
    return hashlib.sha256(json.dumps([FORMAT, stage_id, _stage_inputs(build, stage_id), upstream],
                                     default=str).encode()).hexdigest()


def _marker(config: Config, stage_id: str) -> dict | None:
    path = marker_path(config, stage_id)
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except ValueError:
        return None


def is_done(build: Build, stage_id: str) -> bool:
    """The stage ended well with these inputs and its output is there, or was deleted on purpose
    (``keep_intermediates`` false) after every stage that reads it was done, and they still are."""
    marker = _marker(build.config, stage_id)
    if marker is None or marker.get("key") != stage_key(build, stage_id):
        return False
    released = marker.get("released") or {}
    for path in marker.get("outputs", []):
        if Path(path).exists():
            continue
        readers = next((r for gone, r in released.items() if _within(path, gone)), None)
        if readers is None or not all(is_done(build, reader) for reader in readers):
            return False
    return True


def _within(path, folder) -> bool:
    path, folder = Path(path), Path(folder)
    return path == folder or folder in path.parents


def releases(config: Config) -> list[tuple[str, tuple[str, ...], list[Path]]]:
    """What a run that keeps no intermediates deletes, and once which stages are done: (the stage
    that wrote it, the stages that read it, the paths). The browser file itself always stays."""
    work, out = config.work, config.out
    objects = work / "obj"
    items = [("patch", ("link-managed",), [work / "patched"]),
             ("convert", ("compile",), [work / "il2cpp" / "cpp"]),
             ("compile", ("link",), [objects / name for name in ("generated", "runtime", "zlib", "bdwgc")]),
             ("registration", ("link",), [objects / "registration", work / "gen"]),
             ("link", ("framework",), [work / "link"]),
             ("convert", ("data",), [work / "il2cpp" / "data"]),
             ("data", ("site",), [work / "data"]),
             ("framework", ("site",), [out / "Build"]),
             ("site", ("bundle",), [out])]
    if config.linked is None:
        items.insert(1, ("link-managed", ("convert", "registration", "data"), [work / "linked"]))
    return items


def release_finished(build: Build) -> list[Path]:
    """Delete what no stage still to come reads (``keep_intermediates`` false), and say so in the
    markers of every stage whose output goes with it."""
    config = build.config
    if config.keep_intermediates:
        return []
    gone = []
    for owner, readers, paths in releases(config):
        present = [path for path in paths if path.exists()]
        if not present or not is_done(build, owner) or not all(is_done(build, reader) for reader in readers):
            continue
        for path in present:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            gone.append(path)
            for stage in STAGES:
                marker = _marker(config, stage.id)
                if marker and any(_within(output, path) for output in marker.get("outputs", [])):
                    marker.setdefault("released", {})[str(path)] = list(readers)
                    _write_json(marker_path(config, stage.id), marker)
    if gone:
        build.say("released (read by no stage still to come): " + ", ".join(path.name for path in gone))
    return gone


def run_stage(config: Config, stage_id: str, say=print) -> dict:
    if stage_id not in STAGE_BY_ID:
        raise ToolError(f"unknown stage {stage_id!r}; the stages are {', '.join(s.id for s in STAGES)}")
    build = Build(config, say)
    stage = STAGE_BY_ID[stage_id]
    if is_done(build, stage_id):
        say(f"{stage_id}: already done with these inputs")
        progress(1, 1, stage.title)
        release_finished(build)
        return {"stage": stage_id, "skipped": True}
    if stage_id == "link-managed" and config.linked is not None:
        raise ToolError("'linked' is set in the configuration: there is nothing for link-managed to do")
    # Before any work: a copy of another game version than the parts' stops here (or goes on with a
    # warning when the player chose to use it anyway), not after the long stages.
    build.copy_check()
    prepare_app(config, stage_id, say)
    config.work.mkdir(parents=True, exist_ok=True)
    marker_path(config, stage_id).unlink(missing_ok=True)
    if stage_id != "compile":
        progress(0, 1, stage.title)
    # The Android build's measure of a stage: its process tree's memory and the least free storage
    # (the PC patcher puts its Windows sampler in place of the one that reads /proc).
    from . import phonebuild
    sampler = phonebuild.TreeSampler(config.work)
    free_before = shutil.disk_usage(config.work).free
    started = time.monotonic()
    sampler.start()
    try:
        outputs = _STAGE_RUN[stage_id](build)
    finally:
        sampler.finish()
    seconds = round(time.monotonic() - started, 1)
    marker = {"stage": stage_id, "key": stage_key(build, stage_id), "seconds": seconds,
              "outputs": [str(path) for path in outputs], "peak_tree_kb": sampler.peak_tree_kb,
              "peak_single_kb": sampler.peak_single_kb, "bytes_written": phonebuild.tree_bytes(outputs),
              "free_before": free_before, "min_free": sampler.min_free,
              "free_after": shutil.disk_usage(config.work).free, "finished": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _write_json(marker_path(config, stage_id), marker)
    release_finished(build)
    progress(1, 1, stage.title)
    say(f"{stage_id}: done in {seconds:.0f} s, peak memory {sampler.peak_tree_kb / 1024:.0f} MiB (largest process "
        f"{sampler.peak_single_kb / 1024:.0f} MiB), {marker['bytes_written'] / 2**20:.0f} MiB written")
    return {"stage": stage_id, "skipped": False, "seconds": seconds}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.phoneweb", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "stage"):
        command = sub.add_parser(name)
        if name == "stage":
            command.add_argument("id")
        command.add_argument("--config", type=Path, required=name == "stage")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            if args.config:
                Config.load(args.config)
            print(json.dumps(plan(), indent=1))
            return 0
        run_stage(Config.load(args.config), args.id)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
