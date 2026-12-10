# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assemble the tool bundle of the phone patcher app: the open build tools, laid out for an app.

An Android app may start programs only from its installed native library directory, and only
files called ``lib*.so`` are unpacked there. Everything else a tool needs (shared libraries with
versioned names, managed assemblies, Python's library, headers, a sysroot) may live in the app's
private storage. So a bundle for one ABI has two halves:

    <out>/<abi>/lib/lib*.so            the programs, for the APK's ``lib/<abi>/``
    <out>/<abi>/tools-<abi>.k2cb.xz    one archive of everything else, for the APK's assets;
                                       the app unpacks it to ``files/tools/`` on first start
    <out>/<abi>/bundle.json            what is in it: sizes, versions, licences, the archive's id

    python -m k2c.patcherbundle build --abi x86_64            # work/patcher-app/bundle/x86_64
    python -m k2c.patcherbundle list  --abi x86_64            # what a build would take, and from where

Only open tools go in: the .NET runtime, clang, lld and their libraries, Python with our
extension modules, glslang, the Java tools as dex, our patch tool, our prebuilt mod and dex, the
NDK's sysroot. Unity's files and the game's are never part of it: the app gets them at run time.

The layout inside ``files/tools/`` and the environment of every tool are written to
``tools.json`` in the archive (``recipes``); the app (``Tools.java``) and the build's Python
(``k2c/phonebuild.py``) both read it. ``${tools}`` is the unpacked folder, ``${libs}`` the app's
native library directory, ``${work}`` a writable scratch folder.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import lzma
import os
import shutil
import struct
import sys
import tarfile
import urllib.request
from pathlib import Path

from . import layout
from . import version as versions

REPO_ROOT = Path(__file__).resolve().parents[1]
PHONE_TOOLS = REPO_ROOT / "tools" / "phone"
DEFAULT_OUT = REPO_ROOT / "work" / "patcher-app" / "bundle"
#: Where ``make_parts`` puts what is made on the PC that has Unity and the game (gitignored).
PARTS_DIR = REPO_ROOT / "work" / "patcher-app" / "parts"
PATCHER_NATIVE = layout.ANDROID_PATCHER / "native"
MAGIC = b"K2CB1\n"
KIND_END, KIND_FILE, KIND_DIR, KIND_LINK = 0, 1, 2, 3
DOTNET_VERSION = "8.0.34"
CLANG_MAJOR = "21"
NDK_VERSION = "27.2.12479018"
#: The API levels whose start files and stub libraries go along (the port's game code targets 25,
#: the Python extension modules 24).
SYSROOT_APIS = ("24", "25", "28")

#: ABI -> the names the different sources use for it.
ABIS = {
    "x86_64": {"termux": "x86_64", "dotnet": "x64", "triple": "x86_64-linux-android", "rt": "x86_64"},
    "arm64-v8a": {"termux": "aarch64", "dotnet": "arm64", "triple": "aarch64-linux-android", "rt": "aarch64"},
}
#: Programs: name in the APK's ``lib/<abi>/`` -> (component, path inside the component's source).
EXECUTABLES = {
    "libk2cclang.so": ("tc", "bin/clang-" + CLANG_MAJOR),
    "libk2clld.so": ("tc", "bin/lld"),
    "libk2cobjcopy.so": ("tc", "bin/llvm-objcopy"),
    "libk2cpython.so": ("python", "bin/python3"),
    "libk2cglslang.so": ("glslang", "bin/glslang"),
}
#: The browser target's programs (Termux builds), in the APK beside the others: name -> path in
#: the packages. The libraries they load that the tool archive lacks are not in the APK: the app
#: fetches them from Termux in step 3, only for a browser build (``webtools.json``, k2c/webtools.py).
WEB_EXECUTABLES = {"libk2cnode.so": "bin/node", "libk2cwasmopt.so": "bin/wasm-opt"}
WEB_PACKAGES = ("nodejs-lts", "binaryen")
#: The licences of the packages the browser target reads (Termux's index names none; these are the
#: projects' own, as their packages' copyright files state them).
WEB_LICENCES = {"nodejs-lts": "MIT (with the licences of its bundled parts)", "binaryen": "Apache-2.0",
                "c-ares": "MIT", "libicu": "Unicode-3.0 (ICU)", "libsqlite": "public domain (SQLite blessing)",
                "libc++": "Apache-2.0 WITH LLVM-exception", "openssl": "Apache-2.0", "zlib": "Zlib"}
#: Built from ``apps/android-patcher/native`` by ``k2c/patcherapp.py``; listed so the links below resolve.
BUILT_EXECUTABLES = ("libk2crun.so", "libk2cdotnet.so", "libk2cstandin.so")
#: Links the app makes in ``files/tools/`` to the programs (a program finds its mode by its name:
#: ``clang++`` compiles C++, ``ld.lld`` links ELF). The app refreshes them at every start,
#: because the native library directory moves when the app is updated.
LINKS = {
    "tc/bin/clang": "libk2cclang.so",
    "tc/bin/clang++": "libk2cclang.so",
    "tc/bin/ld.lld": "libk2clld.so",
    "tc/bin/wasm-ld": "libk2clld.so",           # the browser build's linker (Emscripten looks for it there)
    "tc/bin/llvm-objcopy": "libk2cobjcopy.so",
    "tc/bin/llvm-strip": "libk2cobjcopy.so",
    "bin/python3": "libk2cpython.so",
    "bin/glslangValidator": "libk2cglslang.so",
    "bin/dotnet": "libk2cdotnet.so",
    # The .NET starter under a program's own name starts <name>.dll beside the link, as apphost would.
    "dotnet/phonepatch/k2c-phonepatch": "libk2cdotnet.so",
}
LICENCES = {
    "dotnet": ("Microsoft .NET runtime for Android's libc (Mono)", DOTNET_VERSION, "MIT",
               "https://www.nuget.org/packages/Microsoft.NETCore.App.Runtime.linux-bionic-x64"),
    "tc": ("clang, lld, LLVM, libc++ (Termux builds) with zlib, zstd, libxml2, libffi, liblzma, libiconv, OpenSSL",
           CLANG_MAJOR + ".1.8", "Apache-2.0 WITH LLVM-exception; Zlib; BSD-3-Clause; MIT; 0BSD; LGPL-2.1 (libiconv); Apache-2.0",
           "https://packages.termux.dev/apt/termux-main"),
    "ndk": ("Android NDK sysroot (bionic headers, start files, stub libraries), compiler-rt builtins, libunwind",
            NDK_VERSION, "BSD-3-Clause and others (AOSP); Apache-2.0 WITH LLVM-exception", "https://developer.android.com/ndk"),
    "python": ("CPython for Android with OpenSSL and SQLite; UnityPy, lz4, texture2ddecoder, tpk_ar, attrs, fsspec",
               "3.14.5", "PSF-2.0; Apache-2.0; public domain; MIT; BSD-3-Clause", "https://www.python.org/downloads/android/"),
    "glslang": ("glslang (Termux build)", "16.7.0", "BSD-3-Clause, BSD-2-Clause, MIT, Apache-2.0", "https://github.com/KhronosGroup/glslang"),
    "java": ("d8 (R8), apksigner with apksig, Eclipse compiler for Java, our key maker; as dex",
             "build-tools 36.0.0; ecj 4.6.1", "BSD-3-Clause; Apache-2.0; EPL-1.0; AGPL-3.0-or-later", "https://r8.googlesource.com/r8"),
    "phonepatch": ("k2c-phonepatch with Mono.Cecil", "0.11.6", "AGPL-3.0-or-later; MIT", "https://github.com/jbevain/cecil"),
    "payload": ("the port's prebuilt mod, Java classes and manifest", "", "AGPL-3.0-or-later", ""),
    "android-api": ("signatures of the Android platform API the Java step compiles against (a subset of the "
                    "SDK's android.jar: declarations only)", "API 36", "Apache-2.0 (Android Open Source Project)",
                    "https://source.android.com/"),
    "rtc": ("libk2c_rtc.so, the port's direct-connection library (its own notices are in the game's APK)", "",
            "AGPL-3.0-or-later with the licences of what it links in", ""),
    "k2c": ("the port's build scripts (k2c)", "", "AGPL-3.0-or-later", ""),
    "web": ("Node.js and binaryen's wasm-opt (Termux builds), for the browser build", "",
            "MIT (Node.js, with the licences of its bundled parts); Apache-2.0 (binaryen)",
            "https://packages.termux.dev/apt/termux-main"),
}


class BundleError(Exception):
    pass


# ---- the archive ----

class ArchiveWriter:
    """Writes the bundle archive: a flat list of folders, files and links, in the order given.

        magic "K2CB1\\n", then records:
        u8 kind (1 file, 2 folder, 3 link, 0 end) · u16 mode · u16 length, path (UTF-8, "/"-separated)
        file: u64 size, bytes · link: u16 length, target
    All numbers big-endian (what Java's DataInputStream reads).
    """

    def __init__(self, stream):
        self.stream = stream
        self.stream.write(MAGIC)
        self.paths: set[str] = set()
        self.files = 0
        self.bytes = 0
        self.digest = hashlib.sha256()

    def _head(self, kind: int, mode: int, path: str) -> None:
        if path in self.paths or path.startswith("/") or ".." in path.split("/") or not path:
            raise BundleError(f"bad or repeated path in the bundle: {path!r}")
        self.paths.add(path)
        name = path.encode("utf-8")
        self.stream.write(struct.pack(">BHH", kind, mode, len(name)) + name)
        self.digest.update(f"{kind}:{mode:o}:{path}\n".encode())

    def folder(self, path: str) -> None:
        if path not in self.paths:
            self._head(KIND_DIR, 0o755, path)

    def _parents(self, path: str) -> None:
        parts = path.split("/")[:-1]
        for count in range(1, len(parts) + 1):
            self.folder("/".join(parts[:count]))

    def file(self, path: str, data: bytes, executable: bool = False) -> None:
        self._parents(path)
        self._head(KIND_FILE, 0o555 if executable else 0o444, path)
        self.stream.write(struct.pack(">Q", len(data)))
        self.stream.write(data)
        self.digest.update(hashlib.sha256(data).digest())
        self.files += 1
        self.bytes += len(data)

    def link(self, path: str, target: str) -> None:
        self._parents(path)
        self._head(KIND_LINK, 0o777, path)
        name = target.encode("utf-8")
        self.stream.write(struct.pack(">H", len(name)) + name)
        self.digest.update(target.encode())

    def close(self) -> None:
        self.stream.write(struct.pack(">B", KIND_END))


def read_archive(stream):
    """Yield (kind, mode, path, payload) of an archive: bytes for a file, the target for a link."""
    if stream.read(len(MAGIC)) != MAGIC:
        raise BundleError("not a bundle archive")
    while True:
        kind = stream.read(1)[0]
        if kind == KIND_END:
            return
        mode, length = struct.unpack(">HH", stream.read(4))
        path = stream.read(length).decode("utf-8")
        payload = None
        if kind == KIND_FILE:
            (size,) = struct.unpack(">Q", stream.read(8))
            payload = stream.read(size)
        elif kind == KIND_LINK:
            (size,) = struct.unpack(">H", stream.read(2))
            payload = stream.read(size).decode("utf-8")
        yield kind, mode, path, payload


def open_archive(path: Path):
    """An archive file as a stream, whatever it was compressed with (xz or gzip, by its first bytes)."""
    with open(path, "rb") as handle:
        head = handle.read(6)
    if head.startswith(b"\xfd7zXZ"):
        return lzma.open(path, "rb")
    if head.startswith(b"\x1f\x8b"):
        return gzip.open(path, "rb")
    return open(path, "rb")


# ---- ELF: which shared libraries a program names ----

def elf_needed(data: bytes) -> list[str]:
    """The DT_NEEDED names of a 64-bit little-endian ELF file (empty for anything else)."""
    if data[:6] != b"\x7fELF\x02\x01":
        return []
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + index * shentsize) for index in range(shnum)]
    needed = []
    for section in sections:
        if section[1] != 6:                         # SHT_DYNAMIC
            continue
        strings = sections[section[6]]              # sh_link: its string table
        for at in range(section[4], section[4] + section[5], 16):
            tag, value = struct.unpack_from("<qQ", data, at)
            if tag == 0:
                break
            if tag == 1:                            # DT_NEEDED
                start = strings[4] + value
                needed.append(data[start:data.index(b"\0", start)].decode("ascii"))
    return needed


#: Libraries every Android device has; never taken into the bundle.
SYSTEM_LIBRARIES = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so", "libz.so", "libstdc++.so"}


def library_closure(roots: list[bytes], lookup) -> dict[str, bytes]:
    """Every library the ``roots`` need, by the name they ask for; ``lookup(name)`` gives its bytes or None."""
    found: dict[str, bytes] = {}
    queue = [name for root in roots for name in elf_needed(root)]
    while queue:
        name = queue.pop()
        if name in found or name in SYSTEM_LIBRARIES:
            continue
        data = lookup(name)
        if data is None:
            raise BundleError(f"no package holds the library {name}")
        found[name] = data
        queue += elf_needed(data)
    return found


# ---- sources ----

class TermuxPrefix:
    """The files of a set of Termux packages, read straight from the ``.deb`` files (no unpacking:
    they hold symbolic links, which Windows cannot create without extra rights)."""

    def __init__(self, arch: str, cache: Path, packages: list[str]):
        from . import phonetools
        self.files: dict[str, bytes] = {}
        self.links: dict[str, str] = {}
        self.owner: dict[str, str] = {}          # path of a file -> the package it is from
        self.packages = []
        index = phonetools._termux_index(arch, cache)
        self.index = index
        (cache / "debs").mkdir(parents=True, exist_ok=True)
        for name in phonetools._termux_closure(index, packages):
            fields = index[name]
            deb = cache / "debs" / phonetools.deb_cache_name(fields["Filename"])
            if not deb.is_file():
                request = urllib.request.Request(f"{phonetools.TERMUX_REPO}/{fields['Filename']}",
                                                 headers={"User-Agent": "k2c-patcherbundle"})
                with urllib.request.urlopen(request, timeout=300) as reply:
                    deb.write_bytes(reply.read())
            data = deb.read_bytes()
            if "SHA256" in fields and hashlib.sha256(data).hexdigest() != fields["SHA256"]:
                raise BundleError(f"{deb.name}: checksum differs from Termux's index")
            self.packages.append({"name": name, "version": fields.get("Version", ""), "bytes": len(data),
                                  "filename": fields["Filename"], "sha256": hashlib.sha256(data).hexdigest(),
                                  "license": fields.get("License", "")})
            with phonetools._deb_data(data) as archive:
                for member in archive:
                    path = member.name.lstrip("./")
                    if not path.startswith(phonetools.TERMUX_PREFIX):
                        continue
                    path = path[len(phonetools.TERMUX_PREFIX):]
                    if member.isfile():
                        self.files[path] = archive.extractfile(member).read()
                        self.owner[path] = name
                    elif member.issym():
                        target = member.linkname
                        if target.startswith("/" + phonetools.TERMUX_PREFIX):
                            target = target[len(phonetools.TERMUX_PREFIX) + 1:]
                        else:
                            target = os.path.normpath(os.path.join(os.path.dirname(path), target)).replace("\\", "/")
                        self.links[path] = target
                    elif member.islnk():
                        self.links[path] = member.linkname.lstrip("./")[len(phonetools.TERMUX_PREFIX):]

    def resolve(self, path: str) -> str | None:
        """The path of the file ``path`` names, through links."""
        for _ in range(8):
            if path in self.files:
                return path
            if path not in self.links:
                return None
            path = self.links[path]
        return None

    def read(self, path: str) -> bytes | None:
        real = self.resolve(path)
        return None if real is None else self.files[real]

    def library(self, name: str) -> bytes | None:
        return self.read(f"lib/{name}")

    def under(self, prefix: str):
        for path in sorted(self.files):
            if path.startswith(prefix):
                yield path, self.files[path]


def nuget_pack(name: str, version: str, cache: Path) -> Path:
    """An unpacked NuGet package under ``cache`` (downloaded once from nuget.org)."""
    folder = cache / f"{name.lower()}.{version}"
    if not folder.is_dir():
        import zipfile
        cache.mkdir(parents=True, exist_ok=True)
        archive = cache / f"{name.lower()}.{version}.nupkg"
        if not archive.is_file():
            url = f"https://api.nuget.org/v3-flatcontainer/{name.lower()}/{version}/{name.lower()}.{version}.nupkg"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "k2c-patcherbundle"}),
                                        timeout=300) as reply:
                archive.write_bytes(reply.read())
        with zipfile.ZipFile(archive) as package:
            package.extractall(folder)
    return folder


def dotnet_runtime_files(pack: Path) -> dict[str, Path]:
    """The files of a self-contained .NET folder from a bionic runtime pack: name -> file."""
    rids = [path for path in (pack / "runtimes").iterdir() if path.is_dir()]
    if len(rids) != 1:
        raise BundleError(f"{pack}: expected one runtime identifier")
    managed = next((rids[0] / "lib").iterdir())
    files = {path.name: path for path in sorted(managed.glob("*.dll"))}
    for path in sorted((rids[0] / "native").iterdir()):
        if path.suffix == ".so" or path.name == "System.Private.CoreLib.dll":
            files[path.name] = path
    return files


def find_ndk() -> Path:
    from .androidsdk import AndroidSdk
    return AndroidSdk.locate().ndk(NDK_VERSION)


def ndk_files(ndk: Path, abis: list[str]):
    """(path in the bundle, file) for the sysroot and the compiler's run-time libraries of ``abis``."""
    prebuilt = next(path for path in sorted((ndk / "toolchains" / "llvm" / "prebuilt").iterdir()) if path.is_dir())
    sysroot = prebuilt / "sysroot" / "usr"
    triples = {ABIS[abi]["triple"] for abi in abis}
    all_triples = {path.name for path in (sysroot / "lib").iterdir() if path.is_dir()}
    for path in sorted((sysroot / "include").rglob("*")):
        relative = path.relative_to(sysroot / "include").as_posix()
        if path.is_file() and (relative.split("/")[0] not in all_triples or relative.split("/")[0] in triples):
            yield f"ndk/sysroot/usr/include/{relative}", path
    for triple in sorted(triples):
        for path in sorted((sysroot / "lib" / triple).iterdir()):
            if path.is_file():
                yield f"ndk/sysroot/usr/lib/{triple}/{path.name}", path
            elif path.name in SYSROOT_APIS:
                for inner in sorted(path.iterdir()):
                    if inner.is_file():
                        yield f"ndk/sysroot/usr/lib/{triple}/{path.name}/{inner.name}", inner
    clang_lib = next(path for path in sorted((prebuilt / "lib" / "clang").iterdir()) if path.is_dir()) / "lib" / "linux"
    resource = f"tc/lib/clang/{CLANG_MAJOR}/lib/linux"
    for abi in abis:
        arch = ABIS[abi]["rt"]
        # Where clang looks by itself (its resource folder), and where k2c/phonebuild.py looks (rt/<arch>).
        yield f"{resource}/libclang_rt.builtins-{arch}-android.a", clang_lib / f"libclang_rt.builtins-{arch}-android.a"
        yield f"{resource}/{arch}/libunwind.a", clang_lib / arch / "libunwind.a"
        yield f"ndk/rt/{arch}/libclang_rt.builtins-{arch}-android.a", clang_lib / f"libclang_rt.builtins-{arch}-android.a"
        yield f"ndk/rt/{arch}/libunwind.a", clang_lib / arch / "libunwind.a"


FAKE_PHONEBUILD = '''# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in for k2c.phonebuild with the same command line, for testing the app's stage type.

    python -m k2c.phonebuild plan  --config <path>     prints the stage list as JSON
    python -m k2c.phonebuild stage <id> --config <path>

Each stage reads the config, prints progress lines, writes a small result file and exits 0.
"""
import json
import os
import sys
import time

STAGES = [
    {"id": "patch", "title": "Add the mod to the game's code", "weight": 1, "resumable": False},
    {"id": "convert", "title": "Turn the game's code into C++", "weight": 2, "resumable": False},
    {"id": "compile", "title": "Compile for this phone", "weight": 6, "resumable": True},
    {"id": "package", "title": "Pack the APK", "weight": 1, "resumable": False},
]


def main(argv):
    if len(argv) >= 3 and argv[0] == "plan" and argv[1] == "--config":
        json.load(open(argv[2], encoding="utf-8"))
        print(json.dumps({"stages": STAGES}))
        return 0
    if len(argv) >= 4 and argv[0] == "stage" and argv[2] == "--config":
        config = json.load(open(argv[3], encoding="utf-8"))
        stage = argv[1]
        if stage not in [one["id"] for one in STAGES]:
            print(f"unknown stage {stage}", file=sys.stderr)
            return 2
        for key in ("depot", "unity", "tools", "parts", "work", "out", "abi", "dlc", "relay", "jobs",
                    "memory_mb", "low_memory", "generics", "key"):
            if key not in config:
                print(f"the config has no '{key}'", file=sys.stderr)
                return 3
        total = 40 if stage == "compile" else 4
        start = int(os.environ.get("K2C_RESUME_DONE", "0") or 0) if stage == "compile" else 0
        fail = os.environ.get("K2C_FAKE_FAIL_STAGE") == stage
        for done in range(start + 1, total + 1):
            time.sleep(0.05 * float(os.environ.get("K2C_FAKE_SPEED", "1") or 1))
            if fail and done == total // 2:
                print("the fake stage fails here, as asked", flush=True)
                return 1
            print(f"@progress {done} {total} {stage} {done}", flush=True)
        os.makedirs(config["out"], exist_ok=True)
        with open(os.path.join(config["work"], f"fake-{stage}.json"), "w", encoding="utf-8") as handle:
            json.dump({"stage": stage, "jobs": config["jobs"], "abi": config["abi"], "dlc": config["dlc"],
                       "python": sys.version.split()[0], "platform": sys.platform}, handle)
        if stage == "package":
            with open(os.path.join(config["out"], "k2c-port.apk"), "wb") as handle:
                handle.write(b"fake")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

#: The same for the browser build's module (``@phoneweb:<stage>``): its stage list, its own folder
#: under the work folder for its figures (``web/stages``), and ``game.k2cweb`` from its last stage.
FAKE_PHONEWEB = '''# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in for k2c.phoneweb with the same command line, for testing the app's stage type.

    python -m k2c.phoneweb stage <id> --config <path>

Reads the app's settings file, prints progress lines, leaves its figures in <work>/web/stages
and, from its last stage, a small game.k2cweb in <out>.
"""
import json
import os
import sys
import time

STAGES = ["patch", "compile", "bundle"]


def main(argv):
    if len(argv) >= 4 and argv[0] == "stage" and argv[2] == "--config":
        config = json.load(open(argv[3], encoding="utf-8"))
        stage = argv[1]
        if stage not in STAGES:
            print(f"unknown stage {stage}", file=sys.stderr)
            return 2
        for key in ("unity", "tools", "parts", "work", "out", "abi", "dlc", "relay", "jobs", "low_memory"):
            if key not in config:
                print(f"the config has no '{key}'", file=sys.stderr)
                return 3
        total = 40 if stage == "compile" else 4
        start = int(os.environ.get("K2C_RESUME_DONE", "0") or 0) if stage == "compile" else 0
        fail = os.environ.get("K2C_FAKE_FAIL_STAGE") == "web-" + stage
        for done in range(start + 1, total + 1):
            time.sleep(0.05 * float(os.environ.get("K2C_FAKE_SPEED", "1") or 1))
            if fail and done == total // 2:
                print("the fake stage fails here, as asked", flush=True)
                return 1
            print(f"@progress {done} {total} {stage} {done}", flush=True)
        stages = os.path.join(config["work"], "web", "stages")
        os.makedirs(stages, exist_ok=True)
        with open(os.path.join(stages, f"web-{stage}.json"), "w", encoding="utf-8") as handle:
            json.dump({"stage": stage, "seconds": 0.1, "peak_tree_kb": 2048, "abi": config["abi"],
                       "dlc": config["dlc"], "python": sys.version.split()[0]}, handle)
        if stage == "bundle":
            os.makedirs(config["out"], exist_ok=True)
            with open(os.path.join(config["out"], "game.k2cweb"), "wb") as handle:
                handle.write(b"PK\\x05\\x06" + bytes(18))       # an empty zip: the stand-in's browser file
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


# ---- Android's API for the Java step: a small jar of signatures ----

#: Types a Java compiler asks for whatever the source says.
ALWAYS_CLASSES = (
    "java/lang/Object", "java/lang/String", "java/lang/Class", "java/lang/Throwable", "java/lang/Error",
    "java/lang/Exception", "java/lang/RuntimeException", "java/lang/Cloneable", "java/io/Serializable",
    "java/lang/Enum", "java/lang/Iterable", "java/lang/AutoCloseable", "java/lang/Comparable",
    "java/lang/CharSequence", "java/lang/StringBuilder", "java/lang/StringBuffer", "java/lang/Override",
    "java/lang/Deprecated", "java/lang/SuppressWarnings", "java/lang/FunctionalInterface",
    "java/lang/annotation/Annotation", "java/lang/annotation/Retention", "java/lang/annotation/Target",
    "java/lang/annotation/RetentionPolicy", "java/lang/annotation/ElementType", "java/lang/Boolean",
    "java/lang/Byte", "java/lang/Character", "java/lang/Short", "java/lang/Integer", "java/lang/Long",
    "java/lang/Float", "java/lang/Double", "java/lang/Number", "java/lang/Void", "java/lang/Math",
    "java/lang/System", "java/lang/Thread", "java/lang/Runnable", "java/lang/ClassLoader",
    "java/lang/NoClassDefFoundError", "java/lang/ClassNotFoundException", "java/lang/AssertionError",
    "java/lang/NullPointerException", "java/lang/IllegalArgumentException", "java/lang/IllegalStateException",
    "java/lang/InterruptedException", "java/lang/LinkageError", "java/lang/ReflectiveOperationException",
    "java/lang/invoke/LambdaMetafactory", "java/lang/invoke/MethodHandles", "java/lang/invoke/MethodHandles$Lookup",
    "java/lang/invoke/MethodHandle", "java/lang/invoke/MethodType", "java/lang/invoke/CallSite",
    "java/lang/invoke/StringConcatFactory", "java/util/Objects", "java/util/Iterator", "java/util/Collection",
    "java/util/List", "java/util/Map", "java/util/Set",
)
STUB_JAR_LIMIT = 4 * 1024 * 1024
_TYPE_IN_TEXT = None


def class_references(data: bytes) -> tuple[set[str], str | None, list[str]]:
    """What a class file names: every class in its constant pool and in the descriptors and
    signatures among its strings, its superclass and its interfaces (internal names, ``a/b/C``)."""
    import re
    global _TYPE_IN_TEXT
    if _TYPE_IN_TEXT is None:
        _TYPE_IN_TEXT = re.compile(r"L([A-Za-z_$][\w$]*(?:/[\w$]+)+);")
    if data[:4] != bytes((0xCA, 0xFE, 0xBA, 0xBE)):
        raise BundleError("not a class file")
    count, = struct.unpack_from(">H", data, 8)
    at, index = 10, 1
    strings: dict[int, str] = {}
    class_names: dict[int, int] = {}          # constant number of a Class entry -> number of its name
    while index < count:
        tag = data[at]
        if tag == 1:
            length, = struct.unpack_from(">H", data, at + 1)
            strings[index] = data[at + 3:at + 3 + length].decode("utf-8", "replace")
            at += 3 + length
        elif tag in (5, 6):                     # long, double: two slots
            at += 9
            index += 1
        elif tag in (3, 4, 9, 10, 11, 12, 17, 18):
            at += 5
        elif tag in (7, 8, 16, 19, 20):
            if tag == 7:
                class_names[index] = struct.unpack_from(">H", data, at + 1)[0]
            at += 3
        elif tag == 15:
            at += 4
        else:
            raise BundleError(f"class file with an unknown constant kind {tag}")
        index += 1

    def named(number: int) -> str | None:
        return strings.get(class_names.get(number, 0))

    names: set[str] = set()
    for number in class_names:
        name = named(number) or ""
        if name.startswith("["):
            names.update(_TYPE_IN_TEXT.findall(name))
        elif name:
            names.add(name)
    for text in strings.values():
        if ";" in text:
            names.update(_TYPE_IN_TEXT.findall(text))
    _, _, super_class, interfaces = struct.unpack_from(">HHHH", data, at)
    supers = [named(struct.unpack_from(">H", data, at + 8 + 2 * i)[0]) for i in range(interfaces)]
    return names, named(super_class), [name for name in supers if name]


def stub_closure(android_jar, roots: list[bytes], extra: tuple[str, ...] = ()) -> set[str]:
    """The classes of ``android_jar`` (an open ``zipfile.ZipFile``) the ``roots`` name, with their
    superclasses, interfaces and enclosing classes."""
    have = {name[:-6] for name in android_jar.namelist() if name.endswith(".class")}
    wanted: set[str] = set()
    queue = [name for name in (*ALWAYS_CLASSES, *extra) if name in have]
    for root in roots:
        names, parent, interfaces = class_references(root)
        queue += [name for name in (*names, parent, *interfaces) if name in have]
    while queue:
        name = queue.pop()
        if name in wanted or name not in have:
            continue
        wanted.add(name)
        _, parent, interfaces = class_references(android_jar.read(name + ".class"))
        queue += [other for other in (parent, *interfaces) if other]
        if "$" in name:
            queue.append(name.rsplit("$", 1)[0])
    return wanted


def write_stub_jar(android_jar_path: Path, wanted: set[str], out: Path) -> dict:
    """The signature jar: the chosen classes as the SDK's ``android.jar`` has them. That file holds
    declarations only (every method body there is one ``throw``), so nothing but the platform's
    public API, by name and signature, goes into the bundle."""
    import zipfile
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(android_jar_path) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name in sorted(wanted):
            info = zipfile.ZipInfo(name + ".class", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, source.read(name + ".class"))
    size = out.stat().st_size
    if size > STUB_JAR_LIMIT:
        raise BundleError(f"the API signature jar came out at {size} bytes (limit {STUB_JAR_LIMIT}): the choice of "
                          "classes is too wide")
    return {"classes": len(wanted), "bytes": size, "full_bytes": android_jar_path.stat().st_size}


def android_stub_jar(android_jar_path: Path, roots: list[bytes], out: Path, check=None, say=print) -> dict:
    """Write ``out``: a small jar with only the Android classes that ``roots`` (class files: Unity's
    player classes, Unity's activity as compiled on this PC, the port's own classes) refer to.

    ``check(jar)``, if given, runs the Java step's two tools against the jar and returns the names
    of classes they missed (``a/b/C``); the jar is widened by those and written again, a few times
    at most. The SDK's own ``android.jar`` (28 MB, Google's file) is never shipped.
    """
    import zipfile
    extra: tuple[str, ...] = ()
    with zipfile.ZipFile(android_jar_path) as archive:
        for attempt in range(6):
            report = write_stub_jar(android_jar_path, stub_closure(archive, roots, extra), out)
            missed = sorted(set(check(out))) if check else []
            report["rounds"] = attempt + 1
            if not missed:
                return report
            new = [name for name in missed if name not in extra]
            if not new:                          # asked for again: the SDK's file does not have them either
                break
            say(f"bundle: API signature jar: adding {len(new)} classes the Java tools asked for")
            extra += tuple(new)
    raise BundleError(f"the Java tools still miss classes with the API signature jar: {', '.join(missed[:10])}")


def recipes(abi: str) -> dict:
    """The environment and the first arguments of every tool, with ``${tools}``, ``${libs}``, ``${work}``."""
    java = {"ANDROID_DATA": "${work}/art", "HOME": "${work}", "TMPDIR": "${work}/tmp"}
    return {
        "common": {"HOME": "${work}", "TMPDIR": "${work}/tmp"},
        "tools": {
            "dotnet": {"argv": ["${libs}/libk2cdotnet.so"],
                       "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib", "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
                               "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "DOTNET_gcServer": "0"},
                       "note": "arguments: <app.dll> [arguments]; the app's folder must be a self-contained "
                               ".NET folder (as ${tools}/dotnet/phonepatch is); never start it with the current directory "
                               "set to a folder that holds <app>.runtimeconfig.json but no <app>.deps.json"},
            "phonepatch": {"argv": ["${libs}/libk2cdotnet.so", "${tools}/dotnet/phonepatch/k2c-phonepatch.dll"],
                           "env": {"DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"}},
            "clang++": {"argv": ["${tools}/tc/bin/clang++", "-no-canonical-prefixes",
                                 "--sysroot=${tools}/ndk/sysroot"],
                        "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"},
                        "note": "the link through ${tools}/tc/bin gives the driver its C++ mode and lets it find "
                                "its headers (${tools}/tc/lib/clang) and ld.lld beside itself"},
            "clang": {"argv": ["${tools}/tc/bin/clang", "-no-canonical-prefixes", "--sysroot=${tools}/ndk/sysroot"],
                      "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"}},
            "ld.lld": {"argv": ["${tools}/tc/bin/ld.lld"], "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"}},
            "llvm-objcopy": {"argv": ["${tools}/tc/bin/llvm-objcopy"], "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"}},
            "python": {"argv": ["${libs}/libk2cpython.so"],
                       "env": {"PYTHONHOME": "${tools}/python", "PYTHONPATH": "${tools}/python/site:${tools}/python/app",
                               "PYTHONPYCACHEPREFIX": "${work}/pyc", "LD_LIBRARY_PATH": "${tools}/python/lib:${tools}/tc/lib",
                               "PYTHONUNBUFFERED": "1", "K2C_GLSLANG": "${tools}/bin/glslangValidator",
                               "K2C_TOOLS": "${tools}", "K2C_LIBS": "${libs}"}},
            "glslangValidator": {"argv": ["${tools}/bin/glslangValidator"],
                                 "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"}},
            "ecj": {"argv": ["dalvikvm", "-Xmx768m", "-cp", "${tools}/java/ecj.jar",
                             "org.eclipse.jdt.internal.compiler.batch.Main"], "env": java},
            "d8": {"argv": ["dalvikvm", "-Xmx768m", "-cp", "${tools}/java/d8.jar", "com.android.tools.r8.D8"],
                   "env": java},
            "apksigner": {"argv": ["dalvikvm", "-Xmx768m", "-cp", "${tools}/java/apksigner.jar",
                                   "com.android.apksigner.ApkSignerTool"], "env": java},
            "keygen": {"argv": ["dalvikvm", "-Xmx256m", "-cp", "${tools}/java/keygen.jar",
                                "org.k2c.phone.KeyGenEnv"], "env": java,
                       "note": "arguments: new|show <store.p12>; the password comes in K2C_KS_PASS, never as an argument"},
        },
        "compile_flags": {"resource_dir": "${tools}/tc/lib/clang/" + CLANG_MAJOR,
                          "sysroot": "${tools}/ndk/sysroot",
                          "link": ["-fuse-ld=lld", "-nostdlib++", "-l:libc++_static.a", "-l:libc++abi.a"],
                          "note": "Termux's clang answers -static-libstdc++ with -lc++_shared; name the static "
                                  "libraries instead"},
        "abi": abi,
    }


def _tree(root: Path, skip=lambda relative: False):
    for path in sorted(root.rglob("*")):
        if path.is_file() and not skip(path.relative_to(root)):
            yield path.relative_to(root).as_posix(), path


def patch_files(parts: dict | None = None) -> tuple[list[tuple[str, str, bytes]], list[str]]:
    """What a patch is made of, as ``(component, path in the tool archive, bytes)``, and what is missing.

    These are the files that change when the patch changes and the compilers do not: the build's
    Python (``python/app/k2c``), and the "parts" folder ``k2c/phonebuild.py`` reads (the prebuilt
    mod, the port's classes, its manifest and resources, the patch plans, the notices, the
    direct-connection library). The tool archive carries them; a patch bundle
    (``k2c/patchbundle.py``) carries the same files alone.
    """
    parts = dict(parts or {})
    files: list[tuple[str, str, bytes]] = []
    missing: list[str] = []
    for relative, source in _tree(REPO_ROOT / "k2c", lambda rel: rel.suffix != ".py" or "__pycache__" in rel.parts):
        files.append(("k2c", f"python/app/k2c/{relative}", source.read_bytes()))
    # Lists the build's Python reads: names and checksums only (the expected files of Unity's parts).
    for path in sorted((REPO_ROOT / "k2c" / "data").glob("*.json")):
        files.append(("k2c", f"python/app/k2c/data/{path.name}", path.read_bytes()))
    # The layout is the "parts" folder k2c/phonebuild.py reads.
    for key, target in (("mod", "parts/mod/K2C.Mod.dll"), ("own_dex", "parts/java/own.dex"), ("shell_apk", "parts/shell.apk")):
        if parts.get(key) and Path(parts[key]).is_file():
            files.append(("payload", target, Path(parts[key]).read_bytes()))
        else:
            missing.append(key)
    # What version name and code were linked into the shell (k2c/version.py); the phone build's
    # packaging step checks it against its own patch version.
    record = Path(parts["shell_apk"]).with_name(versions.SHELL_RECORD) if parts.get("shell_apk") else None
    if record is not None and record.is_file():
        files.append(("payload", f"parts/{versions.SHELL_RECORD}", record.read_bytes()))
    elif "shell_apk" not in missing:
        missing.append("shell_record")
    files.append(("payload", "parts/mod/plan.json", (layout.MOD / "plan.json").read_bytes()))
    for plan in sorted((layout.MOD / "plan.d").glob("*.json")):
        files.append(("payload", f"parts/mod/plan.d/{plan.name}", plan.read_bytes()))
    # The licence notices that go into the game's APK, and the direct-connection library for the
    # ABIs it was built for (a phone builds for its own ABI; the emulator's is taken along too).
    notice_root = parts.get("notices")
    if notice_root and Path(notice_root).is_dir():
        for relative, source in _tree(Path(notice_root)):
            files.append(("payload", f"parts/apk/{relative}", source.read_bytes()))
    else:
        missing.append("notices")
    # The browser build's parts (k2c/phoneweb.py): the browser flavour of the mod and its plans,
    # our JavaScript libraries and the game page.
    web = parts.get("web")
    if web and (Path(web) / "mod" / "K2C.Mod.dll").is_file():
        for relative, source in _tree(Path(web)):
            files.append(("payload", f"parts/web/{relative}", source.read_bytes()))
    else:
        missing.append("web")
    rtc = False
    for rtc_abi, library in sorted((parts.get("rtc") or {}).items()):
        if library and Path(library).is_file():
            files.append(("rtc", f"parts/lib/{rtc_abi}/libk2c_rtc.so", Path(library).read_bytes()))
            rtc = True
    if not rtc:
        missing.append("rtc")
    return files, missing


def collect(abi: str, phone_tools: Path = PHONE_TOOLS, parts: dict | None = None, say=print) -> dict:
    """Everything a bundle for ``abi`` holds: ``{"executables": {name: bytes}, "entries": [(path, bytes, exec)],
    "components": {...}}``. ``parts`` names the files that need Unity or the game on the PC that
    makes the bundle: ``mod`` (the prebuilt K2C.Mod.dll), ``own_dex``, ``shell_apk``, ``java`` (the
    folder of the Java tools as dex), ``phonepatch`` (a ``dotnet publish`` folder); what is missing is
    left out and reported."""
    if abi not in ABIS:
        raise BundleError(f"unknown ABI {abi}; known: {', '.join(ABIS)}")
    names = ABIS[abi]
    parts = dict(parts or {})
    executables: dict[str, bytes] = {}
    entries: list[tuple[str, bytes, bool]] = []
    links: list[tuple[str, str]] = []
    components: dict[str, dict] = {}
    missing: list[str] = []

    def add(component: str, path: str, data: bytes, executable: bool = False) -> None:
        entries.append((path, data, executable))
        info = components.setdefault(component, {"files": 0, "bytes": 0})
        info["files"] += 1
        info["bytes"] += len(data)

    # -- clang, lld and what they load (Termux) --
    say(f"bundle {abi}: clang and lld (Termux)")
    termux = TermuxPrefix(names["termux"], phone_tools / f"termux-{names['termux']}", ["clang", "lld", "openssl"])
    roots = []
    for target, (component, source) in EXECUTABLES.items():
        if component != "tc":
            continue
        data = termux.read(source)
        if data is None:
            raise BundleError(f"Termux's packages have no {source}")
        executables[target] = data
        roots.append(data)
    openssl = [termux.library(name) for name in ("libssl.so.3", "libcrypto.so.3")]
    if None in openssl:
        raise BundleError("Termux's openssl package has no libssl.so.3 / libcrypto.so.3")
    for name, data in sorted(library_closure(roots, termux.library).items()):
        add("tc", f"tc/lib/{name}", data)
    # .NET's hashing needs a real OpenSSL. Its Android build asks for "libssl.so" by that name, which
    # is also the name of Android's own (another library, without the functions .NET wants): the
    # unversioned names must be in this folder, in front of the system's.
    add("tc", "tc/lib/libssl.so.3", openssl[0])
    add("tc", "tc/lib/libcrypto.so.3", openssl[1])
    links.append(("tc/lib/libssl.so", "libssl.so.3"))
    links.append(("tc/lib/libcrypto.so", "libcrypto.so.3"))
    for name, data in sorted(library_closure(openssl, termux.library).items()):
        if not any(path == f"tc/lib/{name}" for path, _, _ in entries):
            add("tc", f"tc/lib/{name}", data)
    headers = f"lib/clang/{CLANG_MAJOR}/include/"
    for path, data in termux.under(headers):
        add("tc", "tc/" + path, data)
    components["tc"]["packages"] = termux.packages

    # -- the NDK's sysroot and run-time libraries (for both targets a phone build may want) --
    say(f"bundle {abi}: NDK sysroot")
    for path, source in ndk_files(find_ndk(), sorted(ABIS)):
        add("ndk", path, source.read_bytes())

    # -- .NET --
    say(f"bundle {abi}: .NET runtime")
    # The runtime and host packs keep the shape of the unpacked NuGet packages (dotnet/runtime,
    # dotnet/host): that is what phonetools.dotnet_layout merges with Unity's tool folder.
    rid = f"linux-bionic-{names['dotnet']}"
    pack = nuget_pack(f"Microsoft.NETCore.App.Runtime.{rid}", DOTNET_VERSION, phone_tools / "nuget")
    runtime: dict[str, str] = {}
    for name, source in sorted(dotnet_runtime_files(pack).items()):
        path = f"dotnet/runtime/{source.relative_to(pack).as_posix()}"
        add("dotnet", path, source.read_bytes())
        runtime[name] = path
    host = nuget_pack(f"Microsoft.NETCore.App.Host.{rid}", DOTNET_VERSION, phone_tools / "nuget")
    add("dotnet", f"dotnet/host/runtimes/{rid}/native/apphost", (host / "runtimes" / rid / "native" / "apphost").read_bytes())
    # The patch tool: its own assemblies in a folder that is a self-contained .NET folder by links.
    phonepatch = parts.get("phonepatch")
    if phonepatch and Path(phonepatch).is_dir():
        own = ("k2c-phonepatch.dll", "k2c-phonepatch.runtimeconfig.json", "k2c-phonepatch.deps.json",
               "Mono.Cecil.dll", "Mono.Cecil.Rocks.dll", "Mono.Cecil.Pdb.dll", "Mono.Cecil.Mdb.dll")
        for name in own:
            if (Path(phonepatch) / name).is_file():
                add("phonepatch", f"dotnet/phonepatch/{name}", (Path(phonepatch) / name).read_bytes())
        for name, path in sorted(runtime.items()):
            if name not in own:
                links.append((f"dotnet/phonepatch/{name}", "../" + path[len("dotnet/"):]))
    else:
        missing.append("phonepatch")

    # -- Python --
    say(f"bundle {abi}: Python")
    python = phone_tools / "python" / "bundle" / abi
    if not (python / "bin" / "python3").is_file():
        raise BundleError(f"no Python bundle for {abi} (python -m k2c.devicepy build and bundle --abi {abi})")
    executables["libk2cpython.so"] = (python / "bin" / "python3").read_bytes()
    for sub in ("lib", "site"):
        for relative, source in _tree(python / sub):
            add("python", f"python/{sub}/{relative}", source.read_bytes())
    patch, patch_missing = patch_files(parts)
    for component, path, data in patch:
        if component == "k2c":
            add(component, path, data)
    add("k2c", "python/fake/k2c/__init__.py", b"")
    add("k2c", "python/fake/k2c/phonebuild.py", FAKE_PHONEBUILD.encode("utf-8"))
    add("k2c", "python/fake/k2c/phoneweb.py", FAKE_PHONEWEB.encode("utf-8"))

    # -- glslang (Termux) --
    say(f"bundle {abi}: glslang")
    glslang = TermuxPrefix(names["termux"], phone_tools / "python" / f"termux-glslang-{names['termux']}", ["glslang"])
    data = glslang.read("bin/glslang")
    if data is None:
        raise BundleError("Termux's glslang package has no bin/glslang")
    executables["libk2cglslang.so"] = data
    have = {path for path, _, _ in entries}
    for name, library in sorted(library_closure([data], glslang.library).items()):
        if f"tc/lib/{name}" not in have:           # one library folder for everything Termux built
            add("glslang", f"tc/lib/{name}", library)

    # -- the browser target: node and wasm-opt here, the list of their libraries to fetch --
    say(f"bundle {abi}: node and wasm-opt (Termux)")
    have = {path[len("tc/lib/"):]: data for path, data, _ in entries if path.startswith("tc/lib/")}
    programs, fetch_list, packages = web_tools(abi, phone_tools, have)
    executables.update(programs)
    components["web"] = {"files": 0, "bytes": 0, "packages": packages}
    add("web", "webtools.json", json.dumps(fetch_list, indent=1).encode("utf-8"))

    # -- the Java tools, as dex, and the signature jar of Android's API they compile against --
    java = parts.get("java")
    if java and Path(java).is_dir():
        for name in ("d8.jar", "ecj.jar", "apksigner.jar", "keygen.jar"):
            add("java", f"java/{name}", (Path(java) / name).read_bytes())
        if (Path(java) / "android.jar").is_file():
            stub = (Path(java) / "android.jar").read_bytes()
            if len(stub) > STUB_JAR_LIMIT:
                raise BundleError(f"{Path(java) / 'android.jar'} is {len(stub)} bytes: that is the SDK's own file, "
                                  "not the signature jar (python -m k2c.patcherbundle parts)")
            add("android-api", "java/android.jar", stub)
        else:
            missing.append("android_jar")
    else:
        missing.append("java")

    # -- ours: the prebuilt mod, the port's classes, its manifest and resources, the patch plans --
    for component, path, data in patch:
        if component != "k2c":
            add(component, path, data)
    missing += patch_missing
    # What the app compiles before a build to measure this device's speed (apps/android-patcher/native).
    sample = PATCHER_NATIVE / "calibrate_sample.cpp"
    if sample.is_file():
        add("k2c", "sample/calibrate.cpp", sample.read_bytes())
    # The browser build's allocator with its heap in a file: compiled on the device when needed
    # (k2c/phoneweb.py, build_fileheap), with Doug Lea's malloc from Unity's Emscripten.
    add("k2c", "native/fileheap.c", (PATCHER_NATIVE / "fileheap.c").read_bytes())
    return {"abi": abi, "executables": executables, "entries": entries, "links": links, "components": components,
            "missing": missing}


def web_tools(abi: str, phone_tools: Path = PHONE_TOOLS, have: dict | None = None) -> tuple[dict, dict, list]:
    """The browser target's programs for the APK (``WEB_EXECUTABLES``), the list of the libraries
    they load that the tool archive does not hold as the same file (``webtools.json``: where each
    package is on Termux's server, its SHA-256, size and licence, and which of its files to keep
    under which name), and the packages read. One index serves both, so the programs and the
    libraries the app fetches are always from the same set of Termux's packages."""
    from . import phonetools
    names = ABIS[abi]
    have = have or {}
    web = TermuxPrefix(names["termux"], phone_tools / "web", list(WEB_PACKAGES))
    programs = {}
    for target, source in WEB_EXECUTABLES.items():
        data = web.read(source)
        if data is None:
            raise BundleError(f"Termux's packages have no {source}")
        programs[target] = data
    needed = library_closure(list(programs.values()), web.library)
    by_package: dict[str, dict] = {}
    for name, data in sorted(needed.items()):
        if have.get(name) == data:
            continue                                    # the tool archive's own copy is the same file
        real = web.resolve(f"lib/{name}")
        package = web.owner[real]
        entry = next(item for item in web.packages if item["name"] == package)
        item = by_package.setdefault(package, {
            "name": package, "version": entry["version"], "url": f"{phonetools.TERMUX_REPO}/{entry['filename']}",
            "sha256": entry["sha256"], "size": entry["bytes"],
            "license": entry["license"] or WEB_LICENCES.get(package, "see the package"), "files": {}})
        item["files"][name] = phonetools.TERMUX_PREFIX + real
    fetch = {"format": 1, "publisher": "Termux (packages.termux.dev)", "repo": phonetools.TERMUX_REPO,
             "arch": names["termux"], "abi": abi, "packages": [by_package[name] for name in sorted(by_package)],
             "programs": {name: WEB_EXECUTABLES[name] for name in sorted(WEB_EXECUTABLES)},
             "download_bytes": sum(item["size"] for item in by_package.values())}
    read = [{"name": item["name"], "version": item["version"], "bytes": item["bytes"],
             "license": item["license"] or WEB_LICENCES.get(item["name"], "")}
            for item in web.packages if item["name"] in WEB_PACKAGES]
    return programs, fetch, read


def notices(components: dict) -> str:
    lines = ["Third-party software in the K2C Port patcher's tool bundle", "",
             "The patcher app itself is AGPL-3.0-or-later. It carries these tools unchanged; each stays under",
             "its own licence. Unity's files and the game's files are not part of the app.", ""]
    for key in sorted(components):
        title, version, licence, url = LICENCES.get(key, (key, "", "", ""))
        lines.append(f"- {title}{' ' + version if version else ''}")
        lines.append(f"  licence: {licence}{'; ' + url if url else ''}")
    return "\n".join(lines) + "\n"


def build(abi: str, out: Path = DEFAULT_OUT, phone_tools: Path = PHONE_TOOLS, parts: dict | None = None,
          compression: str = "xz", say=print) -> dict:
    """Write the two halves of the bundle for ``abi`` under ``out/<abi>/`` and return its report."""
    collected = collect(abi, phone_tools, parts, say)
    folder = out / abi
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "lib").mkdir(parents=True)
    for name, data in sorted(collected["executables"].items()):
        (folder / "lib" / name).write_bytes(data)
    raw = io.BytesIO()
    writer = ArchiveWriter(raw)
    for path, data, executable in sorted(collected["entries"]):
        writer.file(path, data, executable)
    for path, target in sorted(collected["links"]):
        writer.link(path, target)
    bundle_id = writer.digest.hexdigest()[:16]
    manifest = {"id": bundle_id, "abi": abi, "links": LINKS, "recipes": recipes(abi),
                "executables": sorted(list(collected["executables"]) + list(BUILT_EXECUTABLES)),
                "missing": collected["missing"]}
    writer.file("tools.json", json.dumps(manifest, indent=1).encode("utf-8"))
    writer.file("NOTICES.txt", notices(collected["components"]).encode("utf-8"))
    writer.close()
    say(f"bundle {abi}: compressing {writer.bytes / 2**20:.0f} MiB ({compression})")
    suffix = {"xz": ".xz", "gzip": ".gz", "none": ""}[compression]
    archive = folder / f"tools-{abi}.k2cb{suffix}"
    if compression == "xz":
        archive.write_bytes(lzma.compress(raw.getvalue(), preset=6))
    elif compression == "gzip":
        archive.write_bytes(gzip.compress(raw.getvalue(), compresslevel=6, mtime=0))
    else:
        archive.write_bytes(raw.getvalue())
    report = {"id": bundle_id, "abi": abi, "archive": archive.name, "archive_bytes": archive.stat().st_size,
              "unpacked_bytes": writer.bytes, "files": writer.files,
              "executables": {name: len(data) for name, data in sorted(collected["executables"].items())},
              "components": collected["components"], "missing": collected["missing"],
              "licences": {key: LICENCES[key][2] for key in sorted(collected["components"]) if key in LICENCES}}
    (folder / "bundle.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (folder / "NOTICES.txt").write_text(notices(collected["components"]), encoding="utf-8")
    return report


def default_parts(abi: str = "x86_64", folder: Path | None = None) -> dict:
    """Where ``make_parts`` puts the parts that need Unity or the game on the PC, and where
    ``phonetools.publish_phonepatch`` is expected to have put the patch tool for ``abi``."""
    folder = folder or PARTS_DIR
    return {"mod": folder / "mod" / "K2C.Mod.dll", "own_dex": folder / "java" / "own.dex",
            "java": folder / "java-tools", "shell_apk": folder / "shell" / "shell.apk", "notices": folder / "apk",
            "rtc": {name: folder / "lib" / name / "libk2c_rtc.so" for name in ABIS}, "web": folder / "web",
            "phonepatch": REPO_ROOT / "work" / "patcher-app" / f"phonepatch-{ABIS[abi]['dotnet']}"}


def _java(java_home: Path, arguments: list, what: str) -> tuple[int, str]:
    import subprocess
    proc = subprocess.run([str(java_home / "bin" / "java"), *[str(word) for word in arguments]], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return proc.returncode, proc.stdout + proc.stderr


def _missing_classes(text: str, known: set[str]) -> set[str]:
    """Internal names of classes a Java tool's messages say it could not find (``a.b.C`` in the
    message; nested classes are tried as ``a/b/C$D``)."""
    import re
    found = set()
    for dotted in re.findall(r"(?:The type|Type `?|Missing class |class file for )\s*`?([A-Za-z_][\w.$]*\.[\w$]+)`?", text):
        parts = dotted.split(".")
        for split in range(len(parts), 0, -1):
            name = "/".join(parts[:split]) + ("$" + "$".join(parts[split:]) if split < len(parts) else "")
            if name in known:
                found.add(name)
                break
    return found


def make_parts(out: Path | None = None, say=print) -> dict:
    """On the PC that has the game copy, Unity and the Android SDK: make what a phone cannot make
    itself and the patcher may ship, into ``out`` (``work/patcher-app/parts``). Returns the
    ``parts`` that ``collect`` takes.

    - ``mod/K2C.Mod.dll``: the mod, compiled once without debug information (which would carry this
      PC's folder names) from a copy of the sources, so the repository's own build folders, which
      another build may be using, are not written to. The phone writes the user's values into it.
    - ``java/own.dex``: the port's own Java classes.
    - ``java-tools/``: d8, the Eclipse compiler, apksigner and our key maker as dex, and
      ``android.jar``: the signature jar of the Android API (see ``android_stub_jar``), checked by
      running the Java step's two tools against it and comparing their output with a run against
      the SDK's full jar.
    - ``shell/shell.apk``: the game APK's manifest and resources; ``apk/``: its licence notices;
      ``lib/<abi>/libk2c_rtc.so``: the direct-connection library where it has been built.
    - ``web/``: the browser build's parts, as the PC patcher makes them (``pcpatcher.make_web_parts``:
      the browser flavour of the mod, our JavaScript libraries, the game page), when Unity's WebGL
      Build Support is on this PC.
    Nothing of Unity's and nothing of the game's is in any of them.
    """
    import subprocess
    import zipfile
    from . import androidshell, build as pcbuild, mod, notices, phonetools, rtc, steam
    from .androidsdk import AndroidSdk
    from .patcherapp import find_javac
    from .unity import UnityEditor, data_unity_version

    out = Path(out or PARTS_DIR)
    out.mkdir(parents=True, exist_ok=True)
    sdk = AndroidSdk.locate()
    copy = steam.find_copy(None)
    if copy is None or copy.macos_data is None or copy.macos_managed is None:
        raise BundleError("the game's macOS build was not found on this PC; the parts are compiled against it")
    editor = UnityEditor.locate(data_unity_version(copy.macos_data), None)
    game_version = copy.macos_version() or "unknown"
    java_home = Path(find_javac()).parent.parent
    engine = editor.android_engine_assemblies

    def dotnet(arguments: list, what: str) -> None:
        proc = subprocess.run(["dotnet", *[str(word) for word in arguments]], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise BundleError(f"{what} failed:\n{(proc.stdout + proc.stderr)[-3000:]}")

    say("parts: the mod, without debug information")
    source = out / "src"
    # port/mod/K2C.Mod also compiles one file of the direct-connection library's C# side; the copies
    # keep their places relative to each other (port/ in the repository).
    for name in ("mod", "patch-tool", "native/rtc/cs"):
        shutil.rmtree(source / name, ignore_errors=True)
        shutil.copytree(layout.PORT / name, source / name, ignore=shutil.ignore_patterns("obj", "bin"))
    dotnet(["build", source / "patch-tool" / "K2C.Patcher.csproj", "-c", "Release", "--nologo", "-v", "q",
            "-o", out / "patcher"], "building the patcher")
    reference = mod.write_references(out / "patcher" / "k2c-patcher.dll", copy.macos_managed, engine, out / "ref")
    # No DLC and no addresses: the stamp tool writes the player's values on the device. The patch
    # version and the co-op protocol are compiled in (k2c/version.py).
    properties = {**mod.mod_build_properties(reference, engine, []), **phonetools.PREBUILT_MOD_PROPERTIES}
    shutil.rmtree(out / "mod", ignore_errors=True)
    dotnet(["build", source / "mod" / "K2C.Mod" / "K2C.Mod.csproj", "-c", "Release", "--nologo", "-v", "q",
            "-o", out / "mod", *[f"-p:{key}={value}" for key, value in properties.items()]], "compiling the mod")
    mod_dll = out / "mod" / "K2C.Mod.dll"
    data = mod_dll.read_bytes()
    for private in {str(REPO_ROOT), str(Path.home()), Path.home().name}:
        for encoded in (private.encode("utf-8"), private.encode("utf-16-le")):
            if len(private) > 3 and encoded.lower() in data.lower():
                raise BundleError(f"the prebuilt mod holds a name of this PC ({private!r}); it must not be shipped")
    for leftover in (out / "mod").glob("*.pdb"):
        leftover.unlink()

    say("parts: the port's own Java classes")
    activity = editor.android_player / "Source" / "com" / "unity3d" / "player" / "UnityPlayerActivity.java"
    classes_jar = editor.android_classes_jar()
    d8_jar = sdk.build_tools / "lib" / "d8.jar"
    own = phonetools.own_classes_dex(sdk.android_jar(), d8_jar, classes_jar, activity, layout.ANDROID_SHELL / "java",
                                     out / "own", out / "java" / "own.dex", java_home)

    say("parts: the Java tools")
    tools = out / "java-tools"
    wanted = tuple(name for name in ("d8", "ecj", "apksigner") if not (tools / f"{name}.jar").is_file()) + ("keygen",)
    phonetools.java_tools(sdk.build_tools, tools, out / "java-work", PHONE_TOOLS / "java", java_home, only=wanted)

    say("parts: the signature jar of Android's API")
    roots = [path.read_bytes() for path in sorted((out / "own" / "classes").rglob("*.class"))]
    with zipfile.ZipFile(classes_jar) as archive:
        roots += [archive.read(name) for name in archive.namelist() if name.endswith(".class")]
    with zipfile.ZipFile(sdk.android_jar()) as archive:
        known = {name[:-6] for name in archive.namelist() if name.endswith(".class")}
    ecj_jar = phonetools.fetch_ecj(PHONE_TOOLS / "java")
    check_dir = out / "stub-check"

    def java_step(library: Path, folder: Path) -> tuple[str, bytes | None]:
        """The phone's Java step on the PC, against ``library``: messages, and the dex it made."""
        shutil.rmtree(folder, ignore_errors=True)
        (folder / "classes").mkdir(parents=True)
        (folder / "dex").mkdir()
        code, text = _java(java_home, ["-jar", ecj_jar, "-source", "1.8", "-target", "1.8", "-encoding", "UTF-8",
                                       "-proc:none", "-bootclasspath", library, "-classpath", classes_jar,
                                       "-d", folder / "classes", activity], "the Eclipse compiler")
        compiled = sorted((folder / "classes").rglob("*.class"))
        if code != 0 or not compiled:
            return text, None
        code, more = _java(java_home, ["-cp", d8_jar, "com.android.tools.r8.D8", "--release", "--min-api", "25",
                                       "--lib", library, "--output", folder / "dex", classes_jar, *compiled,
                                       out / "java" / "own.dex"], "d8")
        dex = folder / "dex" / "classes.dex"
        return text + more, dex.read_bytes() if code == 0 and dex.is_file() else None

    _, reference_dex = java_step(sdk.android_jar(), check_dir / "full")
    if reference_dex is None:
        raise BundleError("the Java step does not work on this PC even with the SDK's own android.jar")
    last: dict = {}

    def check(jar: Path) -> set[str]:
        text, dex = java_step(jar, check_dir / "stub")
        last.update(text=text, same=dex == reference_dex)
        missed = _missing_classes(text, known)
        if dex is None and not missed:
            raise BundleError(f"the Java step fails with the signature jar:\n{text[-2000:]}")
        return missed

    stub = android_stub_jar(sdk.android_jar(), roots, tools / "android.jar", check, say)
    if not last.get("same"):
        raise BundleError("with the signature jar the Java step makes another classes.dex than with the SDK's "
                          f"android.jar; messages:\n{last.get('text', '')[-2000:]}")
    shutil.rmtree(check_dir, ignore_errors=True)

    say("parts: manifest, resources, notices, direct-connection library")
    androidshell.link_shell(sdk, out / "shell", pcbuild.DEFAULT_PACKAGE, pcbuild.DEFAULT_LABEL, pcbuild.VERSION_CODE,
                            pcbuild.PORT_VERSION, game_version)
    libraries = {abi: rtc.built_library(f"android-{abi}") for abi in ABIS}
    shutil.rmtree(out / "apk", ignore_errors=True)
    assets = pcbuild.notice_assets(any(libraries.values()), notices.source_location(notices.load(), None))
    for name, content in assets.items():
        target = out / "apk" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    shutil.rmtree(out / "lib", ignore_errors=True)
    for abi, library in libraries.items():
        if library is not None:
            (out / "lib" / abi).mkdir(parents=True)
            shutil.copyfile(library, out / "lib" / abi / "libk2c_rtc.so")
    from .pcpatcher import make_web_parts
    try:
        webgl = editor.webgl_support()
    except Exception:                                           # not installed: the bundle reports "web" missing
        webgl = None
    web = make_web_parts(out, None, source, out / "patcher" / "k2c-patcher.dll", copy.macos_managed, out / "web-work",
                         say, web=None, webgl=webgl) if webgl else None
    shutil.rmtree(out / "web-work", ignore_errors=True)
    report = {"game_version": game_version, "mod_bytes": mod_dll.stat().st_size, "own_dex": own, "android_jar": stub,
              "rtc": sorted(abi for abi, library in libraries.items() if library is not None),
              "notices": sorted(assets), "web": web}
    (out / "parts.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    say(f"parts: android.jar {stub['bytes']} bytes, {stub['classes']} classes (the SDK's: {stub['full_bytes']} bytes); "
        f"same classes.dex as with the SDK's jar")
    return default_parts(folder=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.patcherbundle", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    made = commands.add_parser("parts", help="make the parts that need Unity and the game on this PC")
    made.add_argument("--out", type=Path, default=PARTS_DIR)
    for name in ("build", "list"):
        command = commands.add_parser(name)
        command.add_argument("--abi", default="x86_64", choices=sorted(ABIS))
        command.add_argument("--out", type=Path, default=DEFAULT_OUT)
        command.add_argument("--compression", default="xz", choices=("xz", "gzip", "none"))
        for part in ("mod", "own-dex", "shell-apk", "java", "phonepatch"):
            command.add_argument(f"--{part}", type=Path)
    args = parser.parse_args(argv)
    if args.command == "parts":
        try:
            make_parts(args.out)
        except (BundleError, OSError, SystemExit) as error:
            print(f"k2c patcherbundle: {error}", file=sys.stderr)
            return 1
        print((args.out / "parts.json").read_text(encoding="utf-8"))
        return 0
    parts = default_parts(args.abi)
    for key in list(parts):
        given = getattr(args, key, None)
        if given:
            parts[key] = given
    try:
        if args.command == "list":
            collected = collect(args.abi, parts=parts)
            for path, data, _ in sorted(collected["entries"]):
                print(f"{len(data):>10} {path}")
            print(json.dumps({"executables": {k: len(v) for k, v in collected["executables"].items()},
                              "components": collected["components"], "missing": collected["missing"]}, indent=1))
            return 0
        report = build(args.abi, args.out, parts=parts, compression=args.compression)
    except (BundleError, OSError) as error:
        print(f"k2c patcherbundle: {error}", file=sys.stderr)
        return 1
    print(json.dumps({key: value for key, value in report.items() if key != "components"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
