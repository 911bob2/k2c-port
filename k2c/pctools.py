# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's build tools: fetched from their makers on first use, nothing installed.

``python -m k2c build`` wants an Android SDK and NDK, a JDK, a .NET SDK and a Unity editor on the
machine. The patcher a player downloads may ask for none of them. What the build really starts
is little: a clang and a linker that target Android, a Java runtime with three jars, and Unity's
own tools. This module gets exactly those files into the patcher's own folder:

* **Google's NDK, build-tools and platform archives** are ordinary zip files on a server that
  answers byte-range requests. The archive's table of contents is read first, then only the
  byte ranges of the wanted members: about 150 MB instead of 900 MB, and no archive is stored.
  They are Google's files under the Android SDK licence, so they come from Google to the user's
  machine and are not part of what we hand out.
* **A Java runtime** (Eclipse Temurin, a zip) and the **Eclipse compiler** (one jar) are whole
  downloads, checked against a pinned SHA-256.
* Unity's parts are ``k2c.unityfetch``'s work.

Every package is pinned: the address, the archive's size, and a digest of the wanted members'
names, sizes and checksums as the archive lists them. A server that hands out something else is
refused. Standard library only.

Also here, because the phone build's own versions read ``/proc``: a sampler of this process's
tree on Windows (peak memory of a stage), the machine's commit headroom, and a record of every
program a stage starts (the proof that nothing installed on the machine was used).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

USER_AGENT = "k2c-pcpatcher/1"
MAX_GAP = 512 << 10      # unwanted bytes read through rather than starting a new request
MAX_GROUP = 64 << 20     # one request asks for no more than this (a single larger member is one request)
GOOGLE = "https://dl.google.com/android/repository/"


class ProvisionError(Exception):
    """A tool could not be fetched or is not the pinned one. The message is for the user."""


# -- a zip file on a server, read by byte range -------------------------------------------------

_EOCD, _EOCD64_LOCATOR, _CENTRAL, _LOCAL = b"PK\x05\x06", b"PK\x06\x07", b"PK\x01\x02", b"PK\x03\x04"


@dataclass(frozen=True)
class Member:
    name: str
    method: int          # 0 stored, 8 deflated
    crc: int
    packed: int
    size: int
    offset: int          # of the member's local header
    span: int            # bytes from that header to the next member's header
    mode: int = 0        # the Unix file mode an archive made on Unix records (0: none, as in Windows archives)

    @property
    def is_link(self) -> bool:
        """A symbolic link: its content is the path it points to."""
        return stat.S_ISLNK(self.mode)


class RemoteZip:
    """The table of contents of a zip read from its end, and members read by byte range.

    ``source`` has ``size``, ``read(offset, length) -> bytes`` and ``open(offset, length)``
    yielding blocks (``k2c.unityfetch.HttpSource`` and ``FileSource`` both do).
    """

    def __init__(self, source):
        self.source = source
        size = source.size
        tail_length = min(size, (1 << 16) + 22 + 20)
        tail = source.read(size - tail_length, tail_length)
        at = tail.rfind(_EOCD)
        if at < 0 or at + 22 > len(tail):
            raise ProvisionError("not a zip archive (no end record)")
        _, _, _, count, directory_size, directory_offset, _ = struct.unpack("<HHHHIIH", tail[at + 4:at + 22])
        if directory_offset == 0xFFFFFFFF or directory_size == 0xFFFFFFFF or count == 0xFFFF:
            locator = tail.rfind(_EOCD64_LOCATOR, 0, at)
            if locator < 0:
                raise ProvisionError("a zip64 archive without its locator")
            record_offset = struct.unpack("<Q", tail[locator + 8:locator + 16])[0]
            record = source.read(record_offset, 56)
            count, directory_size, directory_offset = struct.unpack("<QQQ", record[32:56])
        self.directory_offset, self.directory_bytes = directory_offset, directory_size
        directory = source.read(directory_offset, directory_size)
        self.members: dict[str, Member] = {}
        raw, at = [], 0
        while at + 46 <= len(directory) and directory[at:at + 4] == _CENTRAL:
            (made_by, _, flags, method, _, _, crc, packed, unpacked, name_length, extra_length, comment_length,
             _, _, external, offset) = struct.unpack("<HHHHHHIIIHHHHHII", directory[at + 4:at + 46])
            name_bytes = directory[at + 46:at + 46 + name_length]
            extra = directory[at + 46 + name_length:at + 46 + name_length + extra_length]
            if 0xFFFFFFFF in (packed, unpacked, offset):
                packed, unpacked, offset = _zip64(extra, packed, unpacked, offset)
            name = name_bytes.decode("utf-8" if flags & 0x800 else "cp437")
            mode = external >> 16 if made_by >> 8 == 3 else 0          # 3: made on Unix
            raw.append((name, method, crc, packed, unpacked, offset, mode))
            at += 46 + name_length + extra_length + comment_length
        if len(raw) != count:
            raise ProvisionError(f"the zip's table of contents lists {count} members, {len(raw)} were read")
        starts = sorted(item[5] for item in raw) + [directory_offset]
        following = {start: starts[index + 1] for index, start in enumerate(starts[:-1])}
        for name, method, crc, packed, unpacked, offset, mode in raw:
            self.members[name] = Member(name, method, crc, packed, unpacked, offset, following[offset] - offset, mode)

    def groups(self, wanted: list[Member]) -> list[list[Member]]:
        """Wanted members in file order, neighbours put together into one request."""
        out: list[list[Member]] = []
        for member in sorted(wanted, key=lambda m: m.offset):
            if out:
                first, last = out[-1][0], out[-1][-1]
                gap = member.offset - (last.offset + last.span)
                if gap <= MAX_GAP and member.offset + member.span - first.offset <= MAX_GROUP:
                    out[-1].append(member)
                    continue
            out.append([member])
        return out

    def read_group(self, group: list[Member], tries: int = 4) -> bytes:
        start = group[0].offset
        length = group[-1].offset + group[-1].span - start
        for attempt in range(tries):
            try:
                data = b"".join(self.source.open(start, length))
                if len(data) != length:
                    raise EOFError(f"{len(data)} of {length} bytes arrived")
                return data
            except (OSError, EOFError) as error:
                if attempt == tries - 1:
                    raise ProvisionError(f"the download failed: {error}") from error
                time.sleep(min(30, 2 ** (attempt + 1)))
        return b""

    @staticmethod
    def unpack(member: Member, group_start: int, data: bytes) -> bytes:
        at = member.offset - group_start
        if data[at:at + 4] != _LOCAL:
            raise ProvisionError(f"{member.name}: no member header where the table of contents says")
        name_length, extra_length = struct.unpack("<HH", data[at + 26:at + 30])
        begin = at + 30 + name_length + extra_length
        packed = data[begin:begin + member.packed]
        if member.method == 8:
            content = zlib.decompress(packed, -15)
        elif member.method == 0:
            content = bytes(packed)
        else:
            raise ProvisionError(f"{member.name}: compression method {member.method} is not supported")
        if len(content) != member.size or zlib.crc32(content) != member.crc:
            raise ProvisionError(f"{member.name}: the downloaded bytes do not match the archive's checksum")
        return content


def _zip64(extra: bytes, packed: int, unpacked: int, offset: int) -> tuple[int, int, int]:
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack("<HH", extra[at:at + 4])
        if kind == 1:
            values = list(struct.unpack(f"<{length // 8}Q", extra[at + 4:at + 4 + length // 8 * 8]))
            if unpacked == 0xFFFFFFFF and values:
                unpacked = values.pop(0)
            if packed == 0xFFFFFFFF and values:
                packed = values.pop(0)
            if offset == 0xFFFFFFFF and values:
                offset = values.pop(0)
            break
        at += 4 + length
    return packed, unpacked, offset


def listing_digest(members: list[tuple[str, int, int]]) -> str:
    """One hash over the wanted members as the archive lists them: (name, size, crc32)."""
    text = "\n".join(f"{name} {size} {crc:08x}" for name, size, crc in sorted(members))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -- the packages -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Rule:
    """Which members of an archive are wanted, and where each goes."""
    pattern: str                 # regular expression on the member's name, after the archive's top folder
    target: str = r"\g<0>"       # the path below the package's folder (a re.sub template)


@dataclass(frozen=True)
class RangedPackage:
    name: str
    title: str
    url: str
    archive_bytes: int
    archive_sha1: str            # as the maker publishes it; recorded, not checked (the archive is never whole here)
    licence: str
    rules: tuple[Rule, ...]
    listing: str | None          # listing_digest of the wanted members; None: not pinned (a test's archive)
    top: str = r"[^/]+/"         # the archive's own top folder, dropped


@dataclass(frozen=True)
class WholePackage:
    name: str
    title: str
    url: str
    archive_bytes: int
    sha256: str
    licence: str
    unpack: bool                 # True: a zip, unpacked with its top folder dropped; False: kept as the file
    file_name: str | None = None


_HOST = "toolchains/llvm/prebuilt/windows-x86_64/"
_TRIPLES = "(?:aarch64|x86_64)-linux-android"
#: The API level the game library is built for (``k2c.nativebuild``'s target): its folder of the
#: sysroot holds the start files and the stubs of the system libraries.
ANDROID_API = 25

NDK_WINDOWS = RangedPackage(
    "ndk", "the Android compiler (Google's NDK r27c)", GOOGLE + "android-ndk-r27c-windows.zip", 781511249,
    "ac5f7762764b1f15341094e148ad4f847d050c38", "Android SDK licence (the tools inside: Apache-2.0 with LLVM "
    "exception, BSD, MIT)",
    (Rule(re.escape(_HOST) + r"bin/(?:clang\+\+|ld\.lld)\.exe"),
     Rule(re.escape(_HOST) + r"bin/(?:libwinpthread-1|libxml2)\.dll"),
     Rule(re.escape(_HOST) + r"lib/clang/[^/]+/include/.+"),
     Rule(re.escape(_HOST) + r"lib/clang/[^/]+/lib/linux/libclang_rt\.builtins-(?:aarch64|x86_64)-android\.a"),
     Rule(re.escape(_HOST) + r"lib/clang/[^/]+/lib/linux/(?:aarch64|x86_64)/libunwind\.a"),
     Rule(re.escape(_HOST) + r"sysroot/usr/include/.+"),
     Rule(re.escape(_HOST) + rf"sysroot/usr/lib/{_TRIPLES}/(?:libc\+\+_static|libc\+\+abi)\.a"),
     Rule(re.escape(_HOST) + rf"sysroot/usr/lib/{_TRIPLES}/{ANDROID_API}/.+"),
     Rule(r"shader-tools/windows-x86_64/glslc\.exe"),
     Rule(r"NOTICE(?:\.toolchain)?")),
    "c6cbe558c33b14f1f2411365aa16553c3a2c721db87a914bfcb1d338375379d6")

BUILD_TOOLS_WINDOWS = RangedPackage(
    "build-tools", "the dexer and the APK signer (Android build-tools 36)", GOOGLE + "build-tools_r36_windows.zip",
    58699878, "f16ccffd34de8790dede813a6c7d8e2c11a27b50", "Android SDK licence (d8 and apksigner: Apache-2.0)",
    (Rule(r"lib/(d8|apksigner)\.jar", r"\1.jar"), Rule(r"NOTICE\.txt")),
    "b41c6b6f51c0c7f0c58f8b20930bc649d000b072445b79a15828d992d7c995fc")

PLATFORM = RangedPackage(
    "platform", "the Android API stubs (platform 36)", GOOGLE + "platform-36_r02.zip", 65878410,
    "2c1a80dd4d9f7d0e6dd336ec603d9b5c55a6f576", "Android SDK licence",
    (Rule(r"android\.jar"),), "99cbd8c2a96f8bc89d05d5e0e9705620207d215535d2e654c735e874ab38118f")

JRE_WINDOWS = WholePackage(
    "jre", "a Java runtime (Eclipse Temurin 17)",
    "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/"
    "OpenJDK17U-jre_x64_windows_hotspot_17.0.21.1_2.zip", 43874958,
    "739d8f2fd286dc2736d55cc8c9260980baefd275ad48cda242335bb0f08e0795", "GPL-2.0 with Classpath exception", True)

ECJ = WholePackage(
    "ecj", "the Eclipse Java compiler 4.6.1",
    "https://repo1.maven.org/maven2/org/eclipse/jdt/core/compiler/ecj/4.6.1/ecj-4.6.1.jar", 2440899,
    "9cddda75f4a1b4469e73f44e7b61a3e897d0f657df4797f9106ffe88c4eeade0", "EPL-1.0", False, "ecj.jar")

#: The audio encoder of the browser build's data half (``k2c.webaudio``: the Vorbis setup headers the
#: game's clips name are found by encoding silence, and 48 clips are encoded again). FFmpeg publishes
#: no Windows programs itself; its download page points to gyan.dev's builds, which are released on
#: GitHub under fixed version tags (the same 8.1 build winget installs as Gyan.FFmpeg). Only
#: ``bin/ffmpeg.exe`` and the licence are taken, by byte range: 35 MB of the 109 MB archive.
FFMPEG_WINDOWS = RangedPackage(
    "ffmpeg", "an audio encoder (FFmpeg 8.1, gyan.dev's build)",
    "https://github.com/GyanD/codexffmpeg/releases/download/8.1/ffmpeg-8.1-essentials_build.zip", 108771139,
    "sha256:8748283d821613d930b0e7be685aaa9df4ca6f0ad4d0c42fd02622b3623463c6",
    "GPL-3.0 (FFmpeg built with GPL parts; libvorbis BSD-3-Clause)",
    (Rule(r"bin/ffmpeg\.exe"), Rule(r"LICENSE"), Rule(r"README\.txt")),
    "447d34cd3ef124fb3f5d639d05aece8f4f1e065072a4db6630ac02c2207abf3d")

_LINUX = "toolchains/llvm/prebuilt/linux-x86_64/"

#: Google's NDK for Linux x64. Its programs are named by symbolic links (``clang++`` -> ``clang`` ->
#: ``clang-18``, ``ld.lld`` -> ``lld``), which the fetch makes again. ``lld`` needs the NDK's libxml2,
#: ``glslc`` its C++ runtime (found through more links); both need the system's zlib and glibc only.
NDK_LINUX = RangedPackage(
    "ndk", "the Android compiler (Google's NDK r27c)", GOOGLE + "android-ndk-r27c-linux.zip", 663987688,
    "090e8083a715fdb1a3e402d0763c388abb03fb4e", "Android SDK licence (the tools inside: Apache-2.0 with LLVM "
    "exception, BSD, MIT)",
    (Rule(re.escape(_LINUX) + r"bin/(?:clang|clang\+\+|clang-\d+|ld\.lld|lld)"),
     Rule(re.escape(_LINUX) + r"lib/(?:x86_64-unknown-linux-gnu/)?lib(?:c\+\+|c\+\+abi|xml2|unwind)\.so.*"),
     Rule(re.escape(_LINUX) + r"lib/clang/[^/]+/include/.+"),
     Rule(re.escape(_LINUX) + r"lib/clang/[^/]+/lib/linux/libclang_rt\.builtins-(?:aarch64|x86_64)-android\.a"),
     Rule(re.escape(_LINUX) + r"lib/clang/[^/]+/lib/linux/(?:aarch64|x86_64)/libunwind\.a"),
     Rule(re.escape(_LINUX) + r"sysroot/usr/include/.+"),
     Rule(re.escape(_LINUX) + rf"sysroot/usr/lib/{_TRIPLES}/(?:libc\+\+_static|libc\+\+abi)\.a"),
     Rule(re.escape(_LINUX) + rf"sysroot/usr/lib/{_TRIPLES}/{ANDROID_API}/.+"),
     Rule(r"shader-tools/linux-x86_64/(?:glslc|libc\+\+\.so)"),
     Rule(r"NOTICE(?:\.toolchain)?")),
    "4426af4e1ced0646d89baf6961e7f750d6ecaf87bf40aaa420e07687eead73e8")

#: The same two jars as in the Windows archive (equal sizes); the notice differs.
BUILD_TOOLS_LINUX = RangedPackage(
    "build-tools", "the dexer and the APK signer (Android build-tools 36)", GOOGLE + "build-tools_r36_linux.zip",
    63737259, "b0b6376977657e8ad9b969bacf4093601da2c6fb", "Android SDK licence (d8 and apksigner: Apache-2.0)",
    (Rule(r"lib/(d8|apksigner)\.jar", r"\1.jar"), Rule(r"NOTICE\.txt")),
    "fa8599cd4748f27b8941ab5eecf82e48a2ab28ad238b7e0153e6c74a57c240ef")

JRE_LINUX = WholePackage(
    "jre", "a Java runtime (Eclipse Temurin 17)",
    "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/"
    "OpenJDK17U-jre_x64_linux_hotspot_17.0.21.1_2.tar.gz", 46737725,
    "5a092a0bc21de4c3d855480edd7945be9cfe157b38cdb84dac280511893bb009", "GPL-2.0 with Classpath exception", True)

#: Unity's il2cpp and UnityLinker are .NET 8 programs; Unity ships them with a runtime for Windows
#: only. Elsewhere they run on Microsoft's own .NET 8 runtime for the host, laid out with Unity's
#: files by ``k2c.phonebuild`` exactly as the phone does with its runtime (``phonetools.dotnet_layout``):
#: the runtime pack (framework assemblies and native runtime) and the host pack (the program
#: starter), as Microsoft publishes them on nuget.org, the same version as the phone's (8.0.34).
#: NuGet packages are zip files without a top folder.
NUGET = "https://api.nuget.org/v3-flatcontainer/"
DOTNET_VERSION = "8.0.34"


def _dotnet_packs(rid: str, runtime_bytes: int, runtime_sha512: str, runtime_listing: str, host_bytes: int,
                  host_sha512: str, host_listing: str):
    licence = "MIT (Microsoft's .NET runtime; its third-party notices come with it)"
    notices = Rule(r"(?:LICENSE|THIRD-PARTY-NOTICES)\.TXT")
    runtime = RangedPackage(
        "dotnet/runtime", f"the .NET {DOTNET_VERSION} runtime for Unity's tools (Microsoft)",
        f"{NUGET}microsoft.netcore.app.runtime.{rid}/{DOTNET_VERSION}/microsoft.netcore.app.runtime.{rid}."
        f"{DOTNET_VERSION}.nupkg", runtime_bytes, "sha512:" + runtime_sha512, licence,
        (Rule(rf"runtimes/{rid}/lib/net8\.0/[^/]+\.dll"),
         Rule(rf"runtimes/{rid}/native/(?:[^/]+\.(?:so|dylib)|System\.Private\.CoreLib\.dll)"), notices),
        runtime_listing, top="")
    host = RangedPackage(
        "dotnet/host", f"the .NET {DOTNET_VERSION} program starter (Microsoft)",
        f"{NUGET}microsoft.netcore.app.host.{rid}/{DOTNET_VERSION}/microsoft.netcore.app.host.{rid}."
        f"{DOTNET_VERSION}.nupkg", host_bytes, "sha512:" + host_sha512, licence,
        (Rule(rf"runtimes/{rid}/native/apphost"), notices), host_listing, top="")
    return runtime, host


#: Sizes and SHA-512 (base64) as nuget.org's catalog gives them (read 2026-12-08); the listings computed here.
DOTNET_RUNTIME_LINUX, DOTNET_HOST_LINUX = _dotnet_packs(
    "linux-x64",
    34985335, "fqB1EMzydBPvd+1yklsxA/5o/2TXlOQnjFoy1HMjYTlXT42e/8ej05/O4vHKtULM6NZiM4mj0N7/KCDoFI3CEA==",
    "6eb8c364caf9c068a19347c01a130bb24b9dafb2a8fcf8844f54ab79fdd60491",
    4990101, "5KWYsmss0Mof30sjjCiNrN8tKM61+aSU0Qt+nQZ9a6W4TKymTOohO82N8vPawMoKMhEWHe32ConIwhT2EO89+Q==",
    "180898ce303b4a03eaed07d6f1456477243608fda90d0b5444a9fb4a7bd1f549")


@dataclass(frozen=True)
class HostSpec:
    """How the tools look and run on a host. The downloads themselves are in :data:`HOSTS`."""
    ndk: str                 # the NDK's folder name for the host's programs
    exe: str                 # what a program's name ends in
    unity_runtime: str       # "unity": Unity's tools run on the runtime Unity's Windows editor puts beside
                             # them; "packs": on Microsoft's runtime and host packs (k2c.phonebuild lays them out)
    patch_rid: str           # the .NET runtime the patch tool is published for (make_parts)
    program_magic: bytes     # the first bytes of a program for this host


HOST_SPECS = {
    "windows-x64": HostSpec("windows-x86_64", ".exe", "unity", "win-x64", b"MZ"),
    "linux-x64": HostSpec("linux-x86_64", "", "packs", "linux-x64", b"\x7fELF"),
}

#: What a host needs. Windows x64 and Linux x64 are built and tested; macOS names what changes.
HOSTS = {
    "windows-x64": {"ranged": (NDK_WINDOWS, BUILD_TOOLS_WINDOWS, PLATFORM), "whole": (JRE_WINDOWS, ECJ)},
    "linux-x64": {"ranged": (NDK_LINUX, BUILD_TOOLS_LINUX, PLATFORM, DOTNET_RUNTIME_LINUX, DOTNET_HOST_LINUX),
                  "whole": (JRE_LINUX, ECJ)},
}
#: What the browser build needs besides Unity's parts (``provision_web``).
WEB_HOSTS = {
    "windows-x64": {"ranged": (FFMPEG_WINDOWS,), "whole": ()},
}
OTHER_HOSTS = {
    "macos-arm64": {"ndk": "android-ndk-r27c-darwin.zip (836,128,272 bytes, universal; prebuilt/darwin-x86_64, "
                           "symbolic links inside)", "build-tools": "build-tools_r36_macosx.zip",
                    "jre": "OpenJDK17U-jre_aarch64_mac_hotspot (tar.gz)",
                    "unity tools": "as on Linux, with Microsoft's .NET 8 runtime and host packs for osx-arm64"},
    "macos-x64": {"ndk": "as for macos-arm64", "build-tools": "build-tools_r36_macosx.zip",
                  "jre": "OpenJDK17U-jre_x64_mac_hotspot (tar.gz)",
                  "unity tools": "as on Linux, with Microsoft's .NET 8 runtime and host packs for osx-x64"},
}


def host_name() -> str:
    if os.name == "nt" and (os.environ.get("PROCESSOR_ARCHITECTURE", "AMD64").upper() in ("AMD64", "X86_64")):
        return "windows-x64"
    import platform
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(),
                                                                                         platform.machine().lower())
    system = {"linux": "linux", "darwin": "macos"}.get(sys.platform, sys.platform)
    return f"{system}-{machine}"


#: What a host's player is told besides the Windows wording (``pcpatcher.download_text`` and
#: ``terms_text``): the first download for the APK, measured, and the extra source.
HOST_NOTES = {
    "linux-x64": {"android_mb": 260,
                  # One line as "words: address" (the window shows the address as a link), short enough
                  # for Linux's fixed-width window font.
                  "download": "Microsoft's .NET runtime (33 MB, from nuget.org) comes under the MIT licence: "
                              "https://licenses.nuget.org/MIT",
                  "terms": "; Unity's tools run on Microsoft's .NET runtime from nuget.org (MIT licence)"},
}


def host_note(name: str, default=None, host: str | None = None):
    return HOST_NOTES.get(host or host_name(), {}).get(name, default)


def steam_roots(host: str | None = None) -> list[Path]:
    """Steam folders to look in besides the ones ``k2c.steam`` knows (on Linux ``~/.steam/steam`` and
    ``~/.local/share/Steam``): Steam's Flatpak and Snap packages keep their files in the user's
    folder for that package. Only folders that exist."""
    if not (host or host_name()).startswith("linux"):
        return []
    home = Path.home()
    candidates = (home / ".steam" / "root", home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                  home / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam",
                  home / "snap" / "steam" / "common" / ".local" / "share" / "Steam")
    return [path for path in candidates if path.is_dir()]


def host_spec(host: str | None = None) -> HostSpec:
    """The host's :class:`HostSpec`; a host without one gets the error that names what it would need."""
    host = host or host_name()
    if host not in HOST_SPECS:
        raise ProvisionError(f"the patcher has no tool set for {host} yet (it has: {', '.join(HOST_SPECS)}); "
                             + "; ".join(f"{key}: {value}" for key, value in OTHER_HOSTS.get(host, {}).items()))
    return HOST_SPECS[host]


# -- fetching -----------------------------------------------------------------------------------

def select(archive: RemoteZip, package: RangedPackage) -> dict[str, Member]:
    """Target path (below the package's folder) -> member, for every wanted member."""
    chosen: dict[str, Member] = {}
    top = re.compile(package.top)
    compiled = [(re.compile(rule.pattern), rule.target) for rule in package.rules]
    for name, member in archive.members.items():
        if name.endswith("/"):
            continue
        cut = top.match(name)
        inner = name[cut.end():] if cut else name
        for pattern, target in compiled:
            found = pattern.fullmatch(inner)
            if found:
                chosen[found.expand(target)] = member
                break
    return chosen


def _state(folder: Path) -> dict:
    try:
        return json.loads((folder / ".k2c-fetch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(folder: Path, state: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / ".k2c-fetch.json.tmp"
    temporary.write_text(json.dumps(state), encoding="utf-8")
    os.replace(temporary, folder / ".k2c-fetch.json")


def resolve_location(url: str, timeout: float = 60.0) -> str:
    """The address the bytes come from. A GitHub release download answers with a redirect to a
    short-lived signed address on its file server, which answers range requests; Google's
    addresses are used as they are."""
    import urllib.parse
    import urllib.request
    if urllib.parse.urlsplit(url).hostname != "github.com":
        return url
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return reply.url
    except OSError as error:
        raise ProvisionError(f"{url}: {error}") from error


def fetch_ranged(package: RangedPackage, folder: Path, source=None, say=print, progress=None) -> dict:
    """Get a package's wanted members into ``folder``. What is there already and matches stays."""
    started = time.monotonic()
    own_source = source is None
    if source is None:
        from .unityfetch import FetchError, HttpSource
        try:
            source = HttpSource(resolve_location(package.url))
        except (FetchError, OSError) as error:
            raise ProvisionError(f"{package.title}: {error}") from error
    try:
        if package.listing is not None and source.size != package.archive_bytes:
            raise ProvisionError(f"{package.title}: the archive on the server has {source.size} bytes, not the "
                                 f"{package.archive_bytes} this patcher knows; a newer patcher is needed")
        archive = RemoteZip(source)
        chosen = select(archive, package)
        if not chosen:
            raise ProvisionError(f"{package.title}: nothing wanted was found in the archive")
        digest = listing_digest([(target, m.size, m.crc) for target, m in chosen.items()])
        if package.listing not in (None, "pending") and digest != package.listing:
            raise ProvisionError(f"{package.title}: the archive's contents are not the ones this patcher knows "
                                 f"({digest}); a newer patcher is needed")
        state = _state(folder)
        have = state.get("files", {}) if state.get("listing") == digest else {}
        missing = {target: member for target, member in chosen.items()
                   if not (_present(folder / target, member) and have.get(target) == member.crc)}
        total = sum(member.span for member in missing.values())
        done = 0
        files = dict(have)
        by_member = {id(member): target for target, member in missing.items()}
        for group in archive.groups(list(missing.values())):
            data = archive.read_group(group)
            for member in group:
                target = by_member[id(member)]
                content = RemoteZip.unpack(member, group[0].offset, data)
                _write_member(folder, folder / target, member, content)
                files[target] = member.crc
            done += len(data)
            _write_state(folder, {"listing": digest, "files": files})
            if progress:
                progress(done, total, package.title)
        for stale in set(have) - set(chosen):
            (folder / stale).unlink(missing_ok=True)
        _write_state(folder, {"listing": digest, "files": {target: member.crc for target, member in chosen.items()},
                              "complete": True, "url": package.url})
        return {"name": package.name, "files": len(chosen), "fetched": len(missing),
                "bytes_unpacked": sum(member.size for member in chosen.values()),
                "bytes_downloaded": getattr(source, "downloaded", 0), "requests": getattr(source, "requests", 0),
                "contents_bytes": archive.directory_bytes, "listing": digest,
                "seconds": round(time.monotonic() - started, 1)}
    finally:
        if own_source:
            source.close()


#: Hosts on which an archive's symbolic links and program bits are made again (Windows: plain files).
_UNIX_FILES = os.name != "nt"


def _present(path: Path, member: Member) -> bool:
    """A member is in place: as a link where the archive has one (on a Unix host), else as a file of its size."""
    if member.is_link and _UNIX_FILES:
        return path.is_symlink()
    return path.is_file() and path.stat().st_size == member.size


def _write_member(folder: Path, path: Path, member: Member, content: bytes) -> None:
    """One member into place. On a Unix host a link stays a link (Google's Linux NDK names its
    programs by links: ``clang++`` -> ``clang`` -> ``clang-18``) and a program keeps its program bit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if member.is_link and _UNIX_FILES:
        pointed = content.decode("utf-8")
        landing = os.path.normpath(os.path.join(path.parent, pointed))
        if os.path.isabs(pointed) or os.path.commonpath([landing, os.path.normpath(folder)]) != os.path.normpath(folder):
            raise ProvisionError(f"{member.name}: a link that points outside its package: {pointed}")
        if os.path.lexists(path):
            path.unlink()
        os.symlink(pointed, path)
        return
    temporary = path.with_name(path.name + ".part")
    temporary.write_bytes(content)
    if _UNIX_FILES and member.mode & 0o111:
        os.chmod(temporary, 0o755)
    os.replace(temporary, path)


def is_complete(package, folder: Path) -> bool:
    state = _state(folder)
    if not state.get("complete"):
        return False
    if isinstance(package, RangedPackage):
        if package.listing not in (None, "pending") and state.get("listing") != package.listing:
            return False
        return all(os.path.lexists(folder / target) for target in state.get("files", {}))
    return state.get("sha256") == package.sha256 and all((folder / name).exists() for name in state.get("check", []))


def _unpack_tar(archive_path: Path, folder: Path, title: str) -> list[str]:
    """A ``.tar.gz`` (the Linux and macOS Java runtimes) into ``folder``, its top folder dropped.
    Python's "data" filter keeps program bits and links and refuses members that would land
    outside the folder. Returns the first file, for :func:`is_complete`."""
    import tarfile
    with tarfile.open(archive_path, "r:gz") as archive:
        members = [item for item in archive.getmembers() if item.name not in (".", "./")]
        names = [item.name.removeprefix("./") for item in members]
        top = names[0].split("/", 1)[0] + "/" if names else ""
        if not all(name.startswith(top) or name == top.rstrip("/") for name in names):
            top = ""
        chosen = []
        for item, name in zip(members, names):
            inner = name[len(top):]
            if not inner:
                continue
            item.name = inner
            if item.islnk():                     # a hard link names another member by its full name
                item.linkname = item.linkname.removeprefix("./")[len(top):]
            chosen.append(item)
        try:
            archive.extractall(folder, members=chosen, filter="data")
        except tarfile.FilterError as error:
            raise ProvisionError(f"{title}: a member would be written outside its folder: {error}") from error
    first = next((item.name for item in chosen if item.isfile()), None)
    return [first] if first else []


def fetch_whole(package: WholePackage, folder: Path, downloads: Path, say=print, progress=None, opener=None) -> dict:
    """Download a whole file, check its SHA-256, and unpack it (a zip or a ``.tar.gz``) or keep it."""
    import urllib.request
    started = time.monotonic()
    downloads.mkdir(parents=True, exist_ok=True)
    partial = downloads / (package.name + ".part")
    digest = hashlib.sha256()
    received = 0
    request = urllib.request.Request(package.url, headers={"User-Agent": USER_AGENT})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=120) as reply, open(partial, "wb") as out:
            while True:
                block = reply.read(1 << 18)
                if not block:
                    break
                out.write(block)
                digest.update(block)
                received += len(block)
                if progress:
                    progress(received, package.archive_bytes, package.title)
    except OSError as error:
        partial.unlink(missing_ok=True)
        raise ProvisionError(f"{package.title}: the download failed: {error}") from error
    if digest.hexdigest() != package.sha256:
        partial.unlink(missing_ok=True)
        raise ProvisionError(f"{package.title}: the downloaded file is not the one this patcher knows "
                             f"(SHA-256 {digest.hexdigest()})")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    if package.unpack and package.url.endswith(".tar.gz"):
        check = _unpack_tar(partial, folder, package.title)
        partial.unlink()
    elif package.unpack:
        with zipfile.ZipFile(partial) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            top = names[0].split("/", 1)[0] + "/" if names and all("/" in name for name in names) else ""
            if not all(name.startswith(top) for name in names):
                top = ""
            for name in names:
                target = folder / name[len(top):]
                if not target.resolve().is_relative_to(folder.resolve()):
                    raise ProvisionError(f"{package.title}: a member would be written outside its folder: {name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)
            check = [names[0][len(top):]] if names else []
        partial.unlink()
    else:
        name = package.file_name or package.url.rsplit("/", 1)[-1]
        os.replace(partial, folder / name)
        check = [name]
    _write_state(folder, {"sha256": package.sha256, "complete": True, "check": check, "url": package.url})
    return {"name": package.name, "bytes_downloaded": received, "seconds": round(time.monotonic() - started, 1)}


# -- what k2c.unityfetch leaves out and a desktop build needs -------------------------------------

#: ``k2c.unityfetch`` fetches Unity's managed tools and leaves out the desktop .NET runtime they
#: sit on (a phone cannot use it). A Windows host can: with these ten files beside the tools,
#: ``UnityLinker.exe`` and ``il2cpp.exe`` run as Unity ships them, and no other .NET is needed.
UNITY_HOST_FILES = ("UnityLinker.exe", "il2cpp.exe", "coreclr.dll", "clrjit.dll", "clrgc.dll", "clretwrc.dll",
                    "hostfxr.dll", "hostpolicy.dll", "mscorrc.dll", "System.IO.Compression.Native.dll")
#: SHA-256 over ``"<name> <sha256>"`` lines of the ten files, as in Unity 6000.3.8f1's Windows editor.
UNITY_HOST_DIGEST = "401481afd90352de865c7375f2123153a41cbc295672b4dc368d445b7c73a1fa"
#: It also leaves out the small files beside the tool folder that the tools look for by walking up
#: from their own folder: the ``il2cpp_root`` marker, UnityLinker's descriptor files, the extra
#: type list. Without them UnityLinker stops at once. The same digest, over their paths below ``il2cpp/``.
UNITY_LAYOUT_DIGEST = "d2ae51a95de29567c2f17d1fb9898ca062df42818491103bcd84eb806e054339"
_IL2CPP = "Editor/Data/il2cpp/"
_DEPLOY = _IL2CPP + "build/deploy/"
_FETCHED_ALREADY = ("build/", "external/", "libil2cpp/")


class _ExtraRule:
    """The files around the tool folder, and (``runtime``, a Windows host) the ten runtime files."""
    component = "editor"

    def __init__(self, runtime: bool = True):
        self.runtime = runtime

    def matches(self, path: str) -> bool:
        if not path.startswith(_IL2CPP):
            return False
        inner = path[len(_IL2CPP):]
        if path.startswith(_DEPLOY):
            return self.runtime and path[len(_DEPLOY):] in UNITY_HOST_FILES
        return not inner.startswith(_FETCHED_ALREADY)


def files_digest(folder: Path, names) -> str:
    lines = []
    for name in sorted(names):
        digest = hashlib.sha256()
        with open(folder / name, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        lines.append(f"{name} {digest.hexdigest()}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def unity_layout_files(il2cpp: Path) -> list[str]:
    """The files below Unity's ``il2cpp`` folder that are neither tools, runtime sources nor headers."""
    out = []
    for path in sorted(Path(il2cpp).rglob("*")):
        relative = path.relative_to(il2cpp).as_posix()
        if path.is_file() and not relative.startswith(_FETCHED_ALREADY):
            out.append(relative)
    return out


def _unity_extra_complete(unity_out: Path, runtime: bool = True) -> bool:
    il2cpp, deploy = Path(unity_out) / _IL2CPP, Path(unity_out) / _DEPLOY
    runtime_files = UNITY_HOST_FILES if runtime else ()
    if not (il2cpp / "il2cpp_root").exists() or not all((deploy / name).is_file() for name in runtime_files):
        return False
    return ((not runtime or UNITY_HOST_DIGEST in ("pending", files_digest(deploy, UNITY_HOST_FILES)))
            and UNITY_LAYOUT_DIGEST in ("pending", files_digest(il2cpp, unity_layout_files(il2cpp))))


def fetch_unity_host_runtime(unity_out: Path, say=print, installer_file: Path | None = None,
                             host: str | None = None) -> dict:
    """The Windows programs and runtime files of Unity's tool folder and the small files around
    it, from Unity's editor installer by byte range (about 5 MB), into ``unity_out`` (where
    ``unityfetch`` put the rest). A host whose tools run on Microsoft's packs (:class:`HostSpec`)
    gets the small files only (0.2 MB)."""
    from . import unityfetch
    runtime = host_spec(host).unity_runtime == "unity"
    il2cpp, deploy = Path(unity_out) / _IL2CPP, Path(unity_out) / _DEPLOY
    if _unity_extra_complete(unity_out, runtime):
        return {"fetched": 0, "bytes_downloaded": 0}
    started = time.monotonic()
    source = None
    try:
        source = unityfetch.open_source(unityfetch.COMPONENTS["editor"], unityfetch.BASE_URL, installer_file)
        installer = unityfetch.Installer.read(source)
        wanted = unityfetch.select(installer, "editor", (_ExtraRule(runtime),), None)
        if sum(1 for path in wanted if path.startswith(_DEPLOY)) != (len(UNITY_HOST_FILES) if runtime else 0):
            raise ProvisionError("Unity's editor installer does not hold the tool runtime this patcher expects")
        quiet = lambda *a, **k: None                                       # noqa: E731
        unityfetch.extract(installer, wanted, Path(unity_out), None,
                           unityfetch.Progress(unityfetch.plan_size(installer, wanted, None, None), quiet),
                           "getting the runtime of Unity's tools")
    except unityfetch.FetchError as error:
        raise ProvisionError(str(error)) from error
    finally:
        if source is not None:
            source.close()
    # The marker the tools walk up to is an empty file; an installer need not list it.
    (il2cpp / "il2cpp_root").touch()
    host = files_digest(deploy, UNITY_HOST_FILES) if runtime else UNITY_HOST_DIGEST
    layout = files_digest(il2cpp, unity_layout_files(il2cpp))
    if ((UNITY_HOST_DIGEST != "pending" and host != UNITY_HOST_DIGEST)
            or (UNITY_LAYOUT_DIGEST != "pending" and layout != UNITY_LAYOUT_DIGEST)):
        for name in UNITY_HOST_FILES:
            (deploy / name).unlink(missing_ok=True)
        raise ProvisionError("the runtime of Unity's tools is not the one this patcher knows; a newer patcher is needed")
    return {"fetched": len(wanted), "bytes_downloaded": getattr(source, "downloaded", 0),
            "digest": host if runtime else None,
            "layout_digest": layout, "layout_files": len(unity_layout_files(il2cpp)),
            "seconds": round(time.monotonic() - started, 1)}


# -- the layout the build is told about ---------------------------------------------------------

def _hard_link(source: Path, target: Path) -> None:
    """``target`` as another name of ``source`` (no bytes copied); a copy where links are refused."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if target.stat().st_size == source.stat().st_size:
            return
        target.unlink()
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


@dataclass
class Tools:
    """Where the fetched tools are, in the words of the phone build's configuration."""
    root: Path
    host: str = field(default_factory=lambda: host_name())

    @property
    def spec(self) -> HostSpec:
        return host_spec(self.host)

    @property
    def clang(self) -> Path:
        return self.root / "ndk" / "toolchains" / "llvm" / "prebuilt" / self.spec.ndk

    @property
    def rt(self) -> Path:
        return self.root / "ndk-rt"

    @property
    def java(self) -> Path:
        return self.root / "java"

    @property
    def java_vm(self) -> Path:
        return self.root / "jre" / "bin" / ("java" + self.spec.exe)

    @property
    def glslang(self) -> Path:
        return self.root / "ndk" / "shader-tools" / self.spec.ndk / ("glslc" + self.spec.exe)

    @property
    def unity(self) -> Path:
        return self.root / "unity" / "Editor" / "Data"

    @property
    def unity_deploy(self) -> Path:
        """Unity's own tool folder (``il2cpp.dll``, ``UnityLinker.dll``)."""
        return self.unity / "il2cpp" / "build" / "deploy"

    @property
    def dotnet(self) -> Path:
        """The build's ``tools.dotnet``. On Windows Unity's own tool folder, which brings the .NET
        runtime its tools run on. Elsewhere the folder of Microsoft's two packs (``runtime/``,
        ``host/``), from which ``k2c.phonebuild`` lays the tools out in the build's work folder,
        as it does on the phone."""
        if self.spec.unity_runtime == "packs":
            return self.root / "dotnet"
        return self.unity_deploy

    def lay_out(self, keygen_jar: Path | None = None) -> None:
        """Give the fetched files the names the build looks for. Nothing is downloaded here.

        The build's configuration names tools the way a phone has them (``bin/clang++``,
        ``UnityLinker``, a folder of runtime archives per architecture). On Windows the same
        programs carry ``.exe``; a second name for the same file serves both. Linux's NDK has
        these names already.
        """
        if self.spec.exe:
            _hard_link(self.clang / "bin" / f"clang++{self.spec.exe}", self.clang / "bin" / "clang++")
            _hard_link(self.clang / "bin" / f"ld.lld{self.spec.exe}", self.clang / "bin" / "ld.lld")
        versions = sorted(p for p in (self.clang / "lib" / "clang").iterdir() if (p / "lib" / "linux").is_dir())
        if not versions:
            raise ProvisionError(f"the compiler's runtime archives are missing under {self.clang}")
        linux = versions[-1] / "lib" / "linux"
        for arch in ("aarch64", "x86_64"):
            builtins = linux / f"libclang_rt.builtins-{arch}-android.a"
            if builtins.is_file():
                _hard_link(builtins, self.rt / arch / builtins.name)
                _hard_link(linux / arch / "libunwind.a", self.rt / arch / "libunwind.a")
        for name in ("UnityLinker", "il2cpp"):
            if (self.dotnet / f"{name}.exe").is_file():
                _hard_link(self.dotnet / f"{name}.exe", self.dotnet / name)
        self.java.mkdir(parents=True, exist_ok=True)
        for source, name in ((self.root / "build-tools" / "d8.jar", "d8.jar"),
                             (self.root / "build-tools" / "apksigner.jar", "apksigner.jar"),
                             (self.root / "platform" / "android.jar", "android.jar"),
                             (self.root / "ecj" / "ecj.jar", "ecj.jar")):
            if source.is_file():
                _hard_link(source, self.java / name)
        if keygen_jar is not None and keygen_jar.is_file():
            _hard_link(keygen_jar, self.java / "keygen.jar")

    def missing(self, abi: str = "arm64-v8a", graphics: str = "vulkan") -> list[str]:
        """What the build would not find, in the user's words (empty: ready)."""
        arch = {"arm64-v8a": "aarch64", "x86_64": "x86_64"}[abi]
        wanted = {
            "the Android compiler": [self.clang / "bin" / "clang++", self.clang / "bin" / f"ld.lld{self.spec.exe}",
                                     self.clang / "sysroot" / "usr" / "include" / "stdio.h",
                                     self.rt / arch / "libunwind.a"],
            "the Java runtime": [self.java_vm],
            "the Java tools": [self.java / name for name in ("d8.jar", "apksigner.jar", "ecj.jar", "android.jar",
                                                             "keygen.jar")],
            "Unity's parts": [self.unity_deploy / "il2cpp.dll",
                              *([self.dotnet / "runtime" / "runtimes", self.dotnet / "host" / "runtimes"]
                                if self.spec.unity_runtime == "packs" else [self.dotnet / "UnityLinker"]),
                              self.unity / "PlaybackEngines" / "AndroidPlayer" / "Variations" / "il2cpp" / "Release"
                              / "Libs" / abi / "libunity.so"],
        }
        if graphics == "vulkan":
            wanted["the shader compiler"] = [self.glslang]
        return [f"{what} ({path})" for what, paths in wanted.items() for path in paths if not path.exists()][:8]

    # the browser build
    @property
    def webgl(self) -> Path:
        return self.unity / "PlaybackEngines" / "WebGLSupport"

    @property
    def emscripten(self) -> Path:
        """Unity's Emscripten for Windows: ``llvm/``, ``node/``, ``python/``, ``binaryen/``, ``emscripten/``."""
        return self.webgl / "BuildTools" / "Emscripten"

    @property
    def ffmpeg(self) -> Path:
        return self.root / "ffmpeg" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")

    @property
    def icall_writer(self) -> Path:
        """Unity's writer of the internal-call table, a .NET Framework 4 program: on Windows it runs on
        the .NET Framework that is part of Windows (4.8 on Windows 10 and 11)."""
        return self.unity / "Tools" / "BuildPipeline" / "InternalCallRegistrationWriter" / \
            "InternalCallRegistrationWriter.exe"

    def lay_out_web(self) -> None:
        """The names the browser build's tools are looked for under. Nothing is downloaded here."""
        llvm = self.emscripten / "llvm"
        if (llvm / "clang++.exe").is_file():
            _hard_link(llvm / "clang++.exe", llvm / "clang.exe")     # the same program; emcc names both
        runtime = self.webgl / "BuildTools" / "Brotli" / "win_x86_64" / "vcruntime140_1.dll"
        if runtime.is_file() and llvm.is_dir():
            _hard_link(runtime, llvm / runtime.name)
        for name in ("UnityLinker", "il2cpp"):
            if (self.dotnet / f"{name}.exe").is_file():
                _hard_link(self.dotnet / f"{name}.exe", self.dotnet / name)

    def missing_web(self) -> list[str]:
        """What the browser build would not find, in the user's words (empty: ready)."""
        em = self.emscripten
        wanted = {
            "Unity's tools": [self.dotnet / "il2cpp.dll", self.dotnet / "UnityLinker", self.icall_writer],
            "Unity's WebGL parts": [self.webgl / "modules.asset", self.webgl / "Variations" / "nondevelopment_wasm23"
                                    / "baselib.a", em / "emscripten" / "emcc.py"],
            "Unity's Emscripten": [em / "llvm" / "clang++.exe", em / "llvm" / "wasm-ld.exe", em / "node" / "node.exe",
                                   em / "python" / "python.exe", em / "binaryen" / "bin" / "wasm-opt.exe"],
            "the audio encoder": [self.ffmpeg],
        }
        return [f"{what} ({path})" for what, paths in wanted.items() for path in paths if not path.exists()][:8]

    def web_config(self) -> dict:
        """The ``tools`` object of a ``k2c.phoneweb`` configuration on this PC."""
        em = self.emscripten
        return {"dotnet": str(self.dotnet), "llvm": str(em / "llvm"), "python": [str(em / "python" / "python.exe")],
                "node": str(em / "node" / "node.exe"), "binaryen": str(em / "binaryen"),
                "icall_writer": [str(self.icall_writer)], "ffmpeg": str(self.ffmpeg)}

    def config(self) -> dict:
        """The ``tools`` object of a phone-build configuration."""
        return {"dotnet": str(self.dotnet), "clang": str(self.clang), "sysroot": str(self.clang / "sysroot"),
                "rt": str(self.rt), "python": str(Path(sys.prefix)), "java": str(self.java),
                "java_vm": [str(self.java_vm)], "glslang": str(self.glslang)}


def provision(root: Path, host: str | None = None, say=print, progress=None, sources: dict | None = None) -> dict:
    """Fetch every tool package this host needs into ``root``. Returns what was done, per package."""
    host = host or host_name()
    if host not in HOSTS:
        host_spec(host)                                  # the error naming what this host would need
    return _fetch_packages(Path(root), HOSTS[host], {"host": host, "packages": {}}, say, progress, sources)


def provision_web(root: Path, host: str | None = None, say=print, progress=None, sources: dict | None = None) -> dict:
    """What the browser build needs besides Unity's parts (:data:`WEB_HOSTS`: the audio encoder)."""
    host = host or host_name()
    if host not in WEB_HOSTS:
        raise ProvisionError(f"the patcher has no tool set for the browser build on {host} yet (it has: "
                             f"{', '.join(WEB_HOSTS)})")
    return _fetch_packages(Path(root), WEB_HOSTS[host], {"host": host, "packages": {}}, say, progress, sources)


def _fetch_packages(root: Path, spec: dict, report: dict, say, progress, sources: dict | None) -> dict:
    for package in spec["ranged"]:
        folder = root / package.name
        if is_complete(package, folder):
            report["packages"][package.name] = {"name": package.name, "fetched": 0, "bytes_downloaded": 0}
            continue
        say(f"getting {package.title}")
        report["packages"][package.name] = fetch_ranged(package, folder, (sources or {}).get(package.name), say,
                                                        progress)
    for package in spec["whole"]:
        folder = root / package.name
        if is_complete(package, folder):
            report["packages"][package.name] = {"name": package.name, "bytes_downloaded": 0}
            continue
        say(f"getting {package.title}")
        report["packages"][package.name] = fetch_whole(package, folder, root / "downloads", say, progress)
    shutil.rmtree(root / "downloads", ignore_errors=True)
    report["bytes_downloaded"] = sum(entry.get("bytes_downloaded", 0) for entry in report["packages"].values())
    return report


def ensure_java(root: Path, host: str | None = None, say=print, progress=None, opener=None) -> Path:
    """The Java runtime alone (the Steam sign-in of step 2 runs on it, before step 3 fetches the rest).
    It is the same package ``provision`` fetches, into the same folder, so it is downloaded once."""
    host = host or host_name()
    if host not in HOSTS:
        raise ProvisionError(f"the patcher has no Java runtime for {host} yet (it has: {', '.join(HOSTS)})")
    package = next(package for package in HOSTS[host]["whole"] if package.name == "jre")
    root = Path(root)
    folder = root / package.name
    if not is_complete(package, folder):
        say(f"getting {package.title}")
        try:
            fetch_whole(package, folder, root / "downloads", say, progress, opener)
        finally:
            shutil.rmtree(root / "downloads", ignore_errors=True)
    return Tools(root, host).java_vm


def folder_bytes(folder: Path) -> int:
    """Bytes on disk under a folder, a file with several names counted once."""
    seen, total = set(), 0
    for base, _, names in os.walk(folder):
        for name in names:
            try:
                info = os.stat(os.path.join(base, name))
            except OSError:
                continue
            identity = (info.st_dev, info.st_ino) if info.st_ino else None
            if identity and identity in seen:
                continue
            if identity:
                seen.add(identity)
            total += info.st_size
    return total


# -- measuring on Windows -----------------------------------------------------------------------

def commit_headroom_mb() -> float | None:
    """How much more memory Windows will promise to programs (commit limit less commit charge).
    On Linux: the memory the kernel says is available without swapping (``MemAvailable``)."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / 1024
        except (OSError, ValueError, IndexError):
            return None
        return None
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
                                                    "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
                                                    "ullAvailExtendedVirtual")]
    status = Status()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.ullAvailPageFile / (1 << 20)


class WinTreeSampler(threading.Thread):
    """``k2c.phonebuild.TreeSampler`` for Windows: the most memory this process and everything it
    started held at once, the largest single process, and the least free storage."""

    def __init__(self, storage: Path, interval: float = 0.5):
        super().__init__(daemon=True)
        self.storage, self.interval = storage, interval
        self.peak_tree_kb = self.peak_single_kb = 0
        self.min_free: int | None = None
        self._halt = threading.Event()

    def sample(self) -> None:
        try:
            free = shutil.disk_usage(self.storage).free
            self.min_free = free if self.min_free is None else min(self.min_free, free)
        except OSError:
            pass
        if os.name != "nt":
            return
        try:
            total, largest = _windows_tree_memory(os.getpid())
        except Exception:  # noqa: BLE001 - a failed sample is a missing sample
            return
        self.peak_tree_kb = max(self.peak_tree_kb, total // 1024)
        self.peak_single_kb = max(self.peak_single_kb, largest // 1024)

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            self.sample()

    def finish(self) -> None:
        self._halt.set()
        self.sample()


def _windows_tree_memory(root: int) -> tuple[int, int]:
    """(bytes in use by ``root`` and its descendants, bytes of the largest of them)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    kernel, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        return 0, 0
    parents: dict[int, int] = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    children: dict[int, list[int]] = {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    total = largest = 0
    frontier, seen = [root], set()
    while frontier:
        pid = frontier.pop()
        if pid in seen:
            continue
        seen.add(pid)
        frontier += children.get(pid, [])
        handle = kernel.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                total += counters.WorkingSetSize
                largest = max(largest, counters.WorkingSetSize)
        finally:
            kernel.CloseHandle(handle)
    return total, largest


# -- which programs a stage started -------------------------------------------------------------

class Audit:
    """Records the program of every process this process starts (``subprocess``), to show that a
    build used the patcher's own tools and nothing installed on the machine."""

    def __init__(self):
        self.programs: dict[str, int] = {}
        self._original = None

    def __enter__(self):
        audit = self
        original = subprocess.Popen

        class Recording(original):                        # type: ignore[misc, valid-type]
            def __init__(self, args, *rest, **options):
                first = args if isinstance(args, (str, bytes, os.PathLike)) else list(args)[0]
                first = os.fsdecode(first)
                if isinstance(args, str):
                    first = first.split()[0].strip('"')
                audit.programs[first] = audit.programs.get(first, 0) + 1
                super().__init__(args, *rest, **options)

        self._original = original
        subprocess.Popen = Recording
        return self

    def __exit__(self, *exc):
        subprocess.Popen = self._original

    def outside(self, allowed: list[Path]) -> list[str]:
        """Programs that are not under any of the allowed folders."""
        roots = [os.path.normcase(os.path.abspath(str(folder))) for folder in allowed]
        out = []
        for program in sorted(self.programs):
            path = os.path.normcase(os.path.abspath(program))
            if not any(path == root or path.startswith(root + os.sep) for root in roots):
                out.append(program)
        return out


def clean_environment(keep: tuple[str, ...] = ()) -> dict:
    """An environment in which nothing installed can be found by name: the system's own folders on
    the search path, no Java, Android, .NET or Python settings."""
    system = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    env = {}
    for name in ("SystemRoot", "SYSTEMROOT", "SystemDrive", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                 "HOMEDRIVE", "HOMEPATH", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                 "USERNAME", "ProgramData", "HOME", "LANG", "TMPDIR", *keep):
        if name in os.environ:
            env[name] = os.environ[name]
    env["PATH"] = os.pathsep.join([os.path.join(system, "System32"), system]) if os.name == "nt" else "/usr/bin:/bin"
    return env
