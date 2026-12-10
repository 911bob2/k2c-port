# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetch the parts of Unity a build needs from Unity's own servers, keeping only those parts.

A build needs about 170 MiB of Unity's files (the IL2CPP tools and runtime sources, a class
library, and the Android player). They are Unity's, so the port does not ship them: each user's
machine or phone downloads them from Unity. They sit inside two large installers (the editor,
4.2 GB, and Android Build Support, 1.5 GB), and this module never downloads those whole.

How: Unity's Windows installers are NSIS archives that are *not* solid. Every file in them is
compressed by itself and sits at an offset that the installer's own table of contents gives. So
the fetch is:

1. read the first megabyte of the installer (its program stub and the table of contents);
2. work out, from that table, where each wanted file is;
3. ask the server for exactly those byte ranges (HTTP ``Range``), decode each file as it
   arrives, and check it against a list of expected SHA-256 sums.

Nothing is stored but the wanted files. An interrupted run is simply run again: files that are
already there and correct are skipped, so at most one file's worth of download is repeated.

The same code reads an installer the user downloaded by hand (``--editor-installer``,
``--android-installer``) and copies from a Unity install that is already on the machine
(``--installed``). Standard library only, so it runs under the phone's Python as it is.

Commands (``python -m k2c.unityfetch <command> --help``):

``fetch``     get the wanted files into a folder laid out like a Unity install
``plan``      say what would be downloaded and how much, without downloading it
``list``      list every file an installer holds, with its offset
``manifest``  write the list of expected sizes and SHA-256 sums from a Unity install

The expected-sums list holds names, sizes and hashes only, no content. See
``docs/patchers/phone-patcher-unity.md``.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import lzma
import os
import shutil
import ssl
import struct
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "6000.3.8f1"
CHANGESET = "1c7db571dde0"
BASE_URL = f"https://download.unity3d.com/download_unity/{CHANGESET}/"
#: A plain, honest client name. Requests are made one at a time.
USER_AGENT = "k2c-unityfetch/1"
#: The expected sizes and SHA-256 sums of the wanted files of this Unity version: names and sums
#: only, none of Unity's content. Used when no ``--manifest`` is given.
DEFAULT_MANIFEST = Path(__file__).resolve().parent / "data" / f"unity-manifest-{VERSION}.json"

ABIS = ("arm64-v8a", "x86_64")


class FetchError(Exception):
    """Something the user has to know about: a wrong file, a changed installer, no network."""


@dataclass(frozen=True)
class Component:
    name: str
    title: str
    path: str      # under BASE_URL
    size: int      # bytes, as Unity's server reports it
    md5: str       # the server's ETag; identifies the installer, it is not checked over its bytes


#: The two downloads, as Unity's own list for this version names them
#: (``unity-6000.3.8f1-win.ini`` beside the installers).
COMPONENTS = {
    "editor": Component("editor", "Unity editor", "Windows64EditorInstaller/UnitySetup64.exe",
                        4_182_042_592, "8c857f911eea00bedf72d733d5833a23"),
    "android": Component("android", "Android Build Support",
                         f"TargetSupportInstaller/UnitySetup-Android-Support-for-Editor-{VERSION}.exe",
                         1_536_766_240, "c6717d668405525a39692a5285fa88ac"),
}

#: The browser build's third installer (WebGL Build Support, the same NSIS layout): Unity's engine
#: archives for WebAssembly, its JavaScript libraries and the Emscripten it ships. Kept apart from
#: COMPONENTS, which are the Android build's two and its list's, with a list of its own
#: (:data:`WEB_MANIFEST`).
WEB_COMPONENTS = {
    "webgl": Component("webgl", "WebGL Build Support",
                       f"TargetSupportInstaller/UnitySetup-WebGL-Support-for-Editor-{VERSION}.exe",
                       952_465_784, "9c5bfdc9e44719cf74e5f5d987a3717f"),
}
ALL_COMPONENTS = {**COMPONENTS, **WEB_COMPONENTS}
#: The expected sizes and sums of the browser build's files (:func:`web_rules`).
WEB_MANIFEST = DEFAULT_MANIFEST.with_name(f"unity-manifest-webgl-{VERSION}.json")

#: Files of the desktop .NET runtime in Unity's tool folder; an Android host cannot use them.
WINDOWS_ONLY = frozenset({
    "coreclr.dll", "clrjit.dll", "clrgc.dll", "clretwrc.dll", "hostfxr.dll", "hostpolicy.dll",
    "mscordaccore.dll", "mscordbi.dll", "mscorrc.dll", "msquic.dll", "createdump.exe",
    "System.IO.Compression.Native.dll", "Microsoft.DiaSymReader.Native.amd64.dll",
})


@dataclass(frozen=True)
class Rule:
    """Which files of a component are wanted. ``prefix`` ends in ``/`` for a folder."""
    component: str
    prefix: str
    recursive: bool = True
    skip_suffixes: tuple = ()
    skip_names: frozenset = frozenset()
    only_suffixes: tuple = ()      # when given, only names with one of these endings

    def matches(self, path: str) -> bool:
        if not self.prefix.endswith("/"):
            return path == self.prefix
        if not path.startswith(self.prefix):
            return False
        rest = path[len(self.prefix):]
        if not self.recursive and "/" in rest:
            return False
        name = rest.rsplit("/", 1)[-1]
        if self.only_suffixes and not name.lower().endswith(self.only_suffixes):
            return False
        return not (name in self.skip_names or name.lower().endswith(self.skip_suffixes))


def rules(abis=ABIS) -> tuple[Rule, ...]:
    """The wanted files (docs/patchers/phone-patcher-tools.md, "What the patcher must fetch from Unity")."""
    data = "Editor/Data/"
    player = data + "PlaybackEngines/AndroidPlayer/"
    release = player + "Variations/il2cpp/Release/"
    out = [
        # The managed IL2CPP tools. Their programs for Windows, debug files and API notes stay.
        Rule("editor", data + "il2cpp/build/deploy/", recursive=False,
             skip_suffixes=(".exe", ".pdb", ".xml"), skip_names=WINDOWS_ONLY),
        Rule("editor", data + "il2cpp/libil2cpp/"),
        Rule("editor", data + "il2cpp/external/"),
        # The small files around the tool folder. The tools find them by walking up from their own
        # folder to the one that holds "il2cpp_root" (an empty marker file); without the marker
        # and its descriptor files UnityLinker stops at once.
        Rule("editor", data + "il2cpp/", recursive=False),
        Rule("editor", data + "il2cpp/LinkerDescriptors/"),
        Rule("editor", data + "il2cpp/libmono/"),
        Rule("editor", data + "il2cpp/BCLExtensions/"),
        Rule("editor", data + "MonoBleedingEdge/lib/mono/unityaot-linux/"),
        Rule("android", player + "Variations/il2cpp/Managed/"),
        Rule("android", player + "Tools/AndroidNativeLink.xml"),
        Rule("android", release + "Classes/classes.jar"),
        Rule("android", player + "Source/com/unity3d/player/UnityPlayerActivity.java"),
        Rule("android", player + "Data/Resources/unity default resources"),
    ]
    for abi in abis:
        out += [Rule("android", f"{release}StaticLibs/{abi}/baselib.a"),
                Rule("android", f"{release}Libs/{abi}/libunity.so"),
                Rule("android", f"{release}Libs/{abi}/libmain.so")]
    return tuple(out)


WEBGL = "Editor/Data/PlaybackEngines/WebGLSupport/"
EMSCRIPTEN = WEBGL + "BuildTools/Emscripten/"
WEB_VARIANT = "nondevelopment_wasm23"
#: The system libraries in Emscripten's prebuilt cache that the link of the non-development
#: WebAssembly 2023 player names (read from its link line, docs/patchers/phone-patcher-web.md).
SYSROOT_LIBRARIES = ("libGL-webgl2-full_es3.a", "libal.a", "libhtml5.a", "libbulkmemory.a", "libstubs.a",
                     "libnoexit.a", "libc.a", "libdlmalloc.a", "libcompiler_rt-wasm-sjlj.a", "libc++-except.a",
                     "libc++abi-except.a", "libunwind-except.a", "libsockets.a")
#: The Microsoft C++ runtime files Unity puts beside its Windows programs.
VC_RUNTIME = ("concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vccorlib140.dll",
              "vcruntime140.dll")


def web_rules(host: str | None = "windows") -> tuple[Rule, ...]:
    """The browser build's files (docs/patchers/phone-patcher-web.md, "Unity's files"): the engine
    archives and JavaScript libraries of the WebAssembly 2023 player, its engine assemblies, the
    WebGL default resources, Emscripten's driver and prebuilt system libraries, and Unity's writer of
    the internal-call table. ``host`` "windows" adds the programs of Unity's Emscripten for
    Windows (clang, wasm-ld, llvm-objcopy, node, Python, wasm-opt), which a phone has its own of."""
    variant, em = WEBGL + f"Variations/{WEB_VARIANT}/", EMSCRIPTEN + "emscripten/"
    out = [
        Rule("webgl", WEBGL + "modules.asset"),
        Rule("webgl", WEBGL + "BuildTools/lib/", recursive=False),
        Rule("webgl", WEBGL + "BuildTools/lib/modules_wasm23/"),
        Rule("webgl", WEBGL + "BuildTools/prejs/"),
        Rule("webgl", WEBGL + "BuildTools/UserJsprePlaceholder.js"),
        Rule("webgl", WEBGL + "BuildTools/Resources/unity default resources webgl"),
        Rule("webgl", variant + "baselib.a"),
        Rule("webgl", variant + "Data/Managed/", skip_suffixes=(".pdb", ".xml")),
        Rule("webgl", em, recursive=False, only_suffixes=(".py",)),
        Rule("webgl", em + "LICENSE"),
        Rule("webgl", em + "emscripten-version.txt"),
        Rule("webgl", em + "src/"),
        Rule("webgl", em + "tools/"),
        Rule("webgl", em + "third_party/"),
        Rule("webgl", em + "cache/sysroot/include/"),
        Rule("webgl", em + "cache/sysroot_install.stamp"),
        *(Rule("webgl", em + "cache/sysroot/lib/wasm32-emscripten/" + name) for name in SYSROOT_LIBRARIES),
        Rule("webgl", EMSCRIPTEN + "LICENSE.txt"),
        Rule("webgl", EMSCRIPTEN + "licenses/"),
        Rule("editor", "Editor/Data/Tools/BuildPipeline/InternalCallRegistrationWriter/"),
    ]
    if host == "windows":
        llvm = EMSCRIPTEN + "llvm/"
        out += [Rule("webgl", llvm + name) for name in ("clang++.exe", "wasm-ld.exe", "llvm-objcopy.exe", *VC_RUNTIME)]
        out += [
            Rule("webgl", EMSCRIPTEN + "lib/clang/"),                 # clang's own headers
            # clang and wasm-ld also want VCRUNTIME140_1.dll, which Unity's llvm folder lacks (the
            # editor's machine has it from Unity's own installer); this copy sits beside Unity's brotli.
            Rule("webgl", WEBGL + "BuildTools/Brotli/win_x86_64/vcruntime140_1.dll"),
            Rule("webgl", EMSCRIPTEN + "binaryen/bin/wasm-opt.exe"),
            Rule("webgl", EMSCRIPTEN + "node/node.exe"),
            Rule("webgl", EMSCRIPTEN + "node/LICENSE"),
            Rule("webgl", EMSCRIPTEN + "python/", recursive=False, skip_names=frozenset({"pythonw.exe", "winsound.pyd",
                                                                                         "_msi.pyd"})),
        ]
    return tuple(out)


#: What a phone's browser build reads besides :func:`web_rules` (``host=None``): Doug Lea's malloc
#: from Emscripten's sources, for the allocator with its heap in a file that the build compiles on
#: the device (``k2c/phoneweb.py``, ``build_fileheap``).
PHONE_WEB_EXTRA = (Rule("webgl", EMSCRIPTEN + "emscripten/system/lib/dlmalloc.c"),)
#: The phone patcher's targets (the app's choice: the game for Android, the browser file, or both).
TARGETS = ("android", "web", "both")


def web_manifest_rules() -> tuple[Rule, ...]:
    """The rules the browser build's list is made with: a Windows host's and a phone's together."""
    return (*web_rules("windows"), *PHONE_WEB_EXTRA)


def phone_rules(target: str, abis=ABIS) -> tuple[Rule, ...]:
    """The files a phone fetches for ``target``. The browser build uses Unity's managed tools and
    il2cpp's sources from the editor, as the Android build does, and from the Android player only
    ``libunity.so``: the FMOD in it holds the audio's setup headers (``k2c.fsbvorbis``)."""
    if target not in TARGETS:
        raise FetchError(f"unknown target {target!r}; the targets are {', '.join(TARGETS)}")
    android = rules(abis)
    if target == "android":
        return android
    web = (*web_rules(None), *PHONE_WEB_EXTRA)
    if target == "both":
        return (*android, *web)
    release = "Editor/Data/PlaybackEngines/AndroidPlayer/Variations/il2cpp/Release/"
    return (*(rule for rule in android if rule.component == "editor"),
            *(Rule("android", f"{release}Libs/{abi}/libunity.so") for abi in abis), *web)


def phone_components(target: str) -> tuple[str, ...]:
    return ("editor", "android") if target == "android" else ("editor", "android", "webgl")


def phone_manifest(target: str) -> dict:
    """The expected files for ``target``: the Android list, with the browser list added for "web" and "both"."""
    manifest = load_manifest(DEFAULT_MANIFEST)
    if target == "android":
        return manifest
    web = load_manifest(WEB_MANIFEST)
    return {**manifest, "components": {**manifest["components"], **web["components"]},
            "files": {**manifest["files"], **web["files"]}}


def wanted_component(path: str, rule_set) -> str | None:
    for rule in rule_set:
        if rule.matches(path):
            return rule.component
    return None


# --------------------------------------------------------------------------------------------
# Where the bytes come from

def ssl_context() -> ssl.SSLContext:
    """TLS with certificate checking, also on Android, where OpenSSL does not know the system's
    certificate folder."""
    context = ssl.create_default_context()
    if not context.cert_store_stats().get("x509_ca"):
        for folder in ("/apex/com.android.conscrypt/cacerts", "/system/etc/security/cacerts"):
            if not os.path.isdir(folder):
                continue
            pems = []
            for name in os.listdir(folder):
                try:
                    with open(os.path.join(folder, name), "r", encoding="ascii", errors="ignore") as handle:
                        text = handle.read()
                except OSError:
                    continue
                start, end = text.find("-----BEGIN CERTIFICATE-----"), text.find("-----END CERTIFICATE-----")
                if start >= 0 and end > start:
                    pems.append(text[start:end + len("-----END CERTIFICATE-----")])
            if pems:
                context.load_verify_locations(cadata="\n".join(pems))
                break
    return context


class FileSource:
    """An installer on disk (one the user downloaded by hand, or a test's)."""

    def __init__(self, path):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        self.identity = None
        self.downloaded = 0
        self.requests = 0

    def read(self, offset: int, length: int) -> bytes:
        with open(self.path, "rb") as handle:
            handle.seek(offset)
            return handle.read(length)

    def open(self, offset: int, length: int):
        with open(self.path, "rb") as handle:
            handle.seek(offset)
            left = length
            while left > 0:
                block = handle.read(min(left, 1 << 18))
                if not block:
                    return
                left -= len(block)
                yield block

    def close(self):
        pass


class HttpSource:
    """An installer on a server that answers byte-range requests. One connection, one request
    at a time; a failed request is the caller's to repeat."""

    def __init__(self, url: str, timeout: float = 60.0, context: ssl.SSLContext | None = None):
        self.url = url
        self._parts = urllib.parse.urlsplit(url)
        if self._parts.scheme not in ("http", "https"):
            raise FetchError(f"not an http address: {url}")
        self._timeout = timeout
        self._context = context
        self._connection = None
        self.downloaded = 0   # body bytes received
        self.requests = 0
        self.size, self.identity = self._head()

    def _connect(self):
        if self._connection is None:
            host, port = self._parts.hostname, self._parts.port
            if self._parts.scheme == "https":
                self._connection = http.client.HTTPSConnection(
                    host, port, timeout=self._timeout, context=self._context or ssl_context())
            else:
                self._connection = http.client.HTTPConnection(host, port, timeout=self._timeout)
        return self._connection

    def close(self):
        if self._connection is not None:
            try:
                self._connection.close()
            finally:
                self._connection = None

    def _request(self, method: str, headers: dict):
        target = self._parts.path + (f"?{self._parts.query}" if self._parts.query else "")
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*", **headers}
        last = None
        for attempt in range(2):   # a kept-alive connection the server has closed is opened again once
            try:
                connection = self._connect()
                connection.request(method, target, headers=headers)
                self.requests += 1
                return connection.getresponse()
            except (http.client.HTTPException, OSError) as error:
                last = error
                self.close()
        raise last

    def _head(self):
        response = self._request("HEAD", {})
        response.read()
        if response.status != 200:
            self.close()
            raise FetchError(f"{self.url}: the server answered {response.status} {response.reason}")
        size = int(response.getheader("Content-Length") or 0)
        ranges = (response.getheader("Accept-Ranges") or "").lower()
        if "bytes" not in ranges:
            self.close()
            raise FetchError(f"{self.url}: the server does not offer byte ranges")
        return size, (response.getheader("ETag") or "").strip('"') or None

    def open(self, offset: int, length: int):
        """Yield the bytes ``offset .. offset+length`` as they arrive."""
        end = min(offset + length, self.size) - 1
        if end < offset:
            return
        response = self._request("GET", {"Range": f"bytes={offset}-{end}"})
        if response.status != 206:
            response.read()
            self.close()
            raise OSError(f"range request answered {response.status} {response.reason}")
        try:
            left = end - offset + 1
            while left > 0:
                block = response.read(min(left, 1 << 18))
                if not block:
                    raise EOFError("the connection ended early")
                left -= len(block)
                self.downloaded += len(block)
                yield block
        except GeneratorExit:
            # The reader stopped before the end; the rest of the answer must not be mistaken
            # for the next one.
            self.close()
            raise
        except BaseException:
            self.close()
            raise

    def read(self, offset: int, length: int, tries: int = 4) -> bytes:
        """A small read (the table of contents), repeated a few times if the network fails."""
        for attempt in range(tries):
            try:
                return b"".join(self.open(offset, length))
            except (OSError, EOFError, http.client.HTTPException) as error:
                if attempt == tries - 1:
                    raise FetchError(f"could not read from {self.url}: {error}") from error
                time.sleep(min(30, 2 ** (attempt + 1)))
        return b""


class _Stream:
    """Exact-size reads over an iterator of byte blocks."""

    def __init__(self, blocks):
        self._blocks = iter(blocks)
        self._buffer = b""
        self.position = 0

    def read(self, count: int) -> bytes:
        parts, need = [], count
        while need > 0:
            if not self._buffer:
                try:
                    self._buffer = next(self._blocks)
                except StopIteration:
                    raise EOFError("the data ended early") from None
            take = self._buffer[:need]
            self._buffer = self._buffer[len(take):]
            parts.append(take)
            need -= len(take)
        self.position += count
        return b"".join(parts)

    def skip(self, count: int) -> None:
        while count > 0:
            count -= len(self.read(min(count, 1 << 18)))

    def close(self):
        closer = getattr(self._blocks, "close", None)
        if closer:
            closer()


# --------------------------------------------------------------------------------------------
# The installer format (NSIS as Unity builds it: 64-bit sizes, files compressed one by one in
# LZMA pieces of at most 2 MiB)

SIGNATURE = b"\xef\xbe\xad\xdeNullsoftInst"
HEAD_STEP = 1 << 18        # the start is read in steps of this size until the first header shows
FIRST_HEADER = 36          # flags, signature, header length, 64-bit data length, 4 spare bytes
PACKED = 1 << 63
MAX_DICTIONARY = 1 << 27   # refuse a piece that asks for more memory than any real one does
OP_CREATE_DIR, OP_EXTRACT_FILE, OP_ASSIGN_VAR = 11, 20, 27
VAR_INSTDIR, VAR_OUTDIR = 21, 22
STRINGS_BLOCK, ENTRIES_BLOCK, LANG_BLOCK = 3, 2, 4


def _lzma_piece(piece: bytes) -> bytes:
    """Decode one piece: five property bytes, then a raw LZMA stream."""
    if len(piece) < 5:
        raise FetchError("a compressed piece is too short")
    properties, dictionary = piece[0], struct.unpack_from("<I", piece, 1)[0]
    if properties >= 9 * 5 * 5 or dictionary > MAX_DICTIONARY:
        raise FetchError("a compressed piece has properties no real installer uses")
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{
        "id": lzma.FILTER_LZMA1, "dict_size": max(dictionary, 4096),
        "lc": properties % 9, "lp": (properties // 9) % 5, "pb": properties // 45}])
    return decoder.decompress(piece[5:])


def decode_item(stream: _Stream, sink) -> tuple[int, int]:
    """Read one stored item from ``stream`` and pass its content to ``sink`` in pieces.

    An item is an 8-byte length (top bit: compressed) followed by that many bytes; compressed
    content is a run of pieces, each a 3-byte length and the piece, ended by a zero length.
    Returns (bytes read, bytes of content).
    """
    length = struct.unpack("<Q", stream.read(8))[0]
    packed, length = bool(length & PACKED), length & (PACKED - 1)
    content = 0
    if not packed:
        left = length
        while left > 0:
            block = stream.read(min(left, 1 << 18))
            sink(block)
            left -= len(block)
            content += len(block)
        return 8 + length, content
    left = length
    while left > 0:
        size = int.from_bytes(stream.read(3), "little")
        left -= 3
        if size == 0:
            break
        if size > left:
            raise FetchError("a compressed piece runs past its item")
        data = _lzma_piece(stream.read(size))
        left -= size
        sink(data)
        content += len(data)
    if left:
        stream.skip(left)
    return 8 + length, content


@dataclass
class Member:
    path: str      # relative to Unity's install root, forward slashes
    offset: int    # of its item, from the start of the data block


@dataclass
class Installer:
    """The table of contents of one installer."""
    source: object
    first: int = 0            # where the first header is
    data_base: int = 0        # where the data block starts
    data_end: int = 0
    header_bytes: int = 0     # how much was read to learn the above
    members: list = field(default_factory=list)
    offsets: list = field(default_factory=list)   # every item offset, sorted

    @classmethod
    def read(cls, source) -> "Installer":
        self = cls(source)
        head, position = b"", -1
        while position < 0:
            more = source.read(len(head), HEAD_STEP)
            head += more
            search = 0
            while True:
                found = head.find(SIGNATURE, search)
                if found < 0:
                    break
                if found >= 4 and (found - 4) % 512 == 0:
                    position = found
                    break
                search = found + 1
            if position < 0 and (not more or len(head) >= min(source.size, 16 << 20)):
                raise FetchError("this is not one of Unity's Windows installers (no NSIS header found)")
        self.first = position - 4
        if len(head) < self.first + FIRST_HEADER + 8:
            head += source.read(len(head), self.first + FIRST_HEADER + 8 - len(head))
        if len(head) < self.first + FIRST_HEADER + 8:
            raise FetchError("the installer ends inside its first header")
        header_length = struct.unpack_from("<I", head, self.first + 20)[0]
        following = struct.unpack_from("<Q", head, self.first + 24)[0]
        packed_length = struct.unpack_from("<Q", head, self.first + FIRST_HEADER)[0]
        if not packed_length & PACKED:
            raise FetchError("the installer's table of contents is not in the expected form")
        packed_length &= PACKED - 1
        start = self.first + FIRST_HEADER
        need = start + 8 + packed_length
        if need > len(head):
            head += source.read(len(head), need - len(head))
        if need > len(head):
            raise FetchError("the installer ends inside its table of contents")
        self.header_bytes = len(head)
        self.data_base = need
        self.data_end = min(source.size, self.first + following)
        pieces = []
        consumed, size = decode_item(_Stream(iter([head[start:need]])), pieces.append)
        header = b"".join(pieces)
        if consumed != 8 + packed_length or size != header_length:
            raise FetchError("the installer's table of contents does not decode to its stated size")
        self._entries(header)
        return self

    def _entries(self, header: bytes) -> None:
        blocks = [struct.unpack_from("<II", header, 4 + 8 * index) for index in range(8)]
        entries_at, count = blocks[ENTRIES_BLOCK]
        strings_at, strings_end = blocks[STRINGS_BLOCK][0], blocks[LANG_BLOCK][0]
        if not count or (strings_at - entries_at) % count or (strings_at - entries_at) // count != 36:
            raise FetchError("the installer's table of contents has an entry size this tool does not know")

        def text(offset: int, variables: dict) -> str:
            position = strings_at + 2 * offset
            if not 0 <= offset or position >= strings_end:
                return ""
            out = []
            while position + 2 <= strings_end:
                code = struct.unpack_from("<H", header, position)[0]
                position += 2
                if code == 0:
                    break
                if code in (1, 2, 3, 4):
                    value = struct.unpack_from("<H", header, position)[0]
                    position += 2
                    if code == 3:      # a variable
                        number = ((value >> 1) & 0x3F80) | (value & 0x7F)
                        out.append(variables.get(number, f"<var{number}>"))
                    elif code == 4:    # the next unit is literal
                        out.append(chr(value))
                    else:              # a shell folder or a language string: not a path of ours
                        out.append(f"<{'shell' if code == 2 else 'lang'}{value}>")
                else:
                    out.append(chr(code))
            return "".join(out)

        variables = {VAR_INSTDIR: "", VAR_OUTDIR: ""}
        seen, offsets = {}, set()
        for index in range(count):
            which, *p = struct.unpack_from("<9I", header, entries_at + 36 * index)
            if which == OP_ASSIGN_VAR:
                variables[p[0]] = text(p[1], variables)
            elif which == OP_CREATE_DIR and p[1]:
                variables[VAR_OUTDIR] = text(p[0], variables)
            elif which == OP_EXTRACT_FILE:
                name = text(p[1], variables)
                offset = p[2] | (p[3] << 32)
                offsets.add(offset)
                if not name.startswith(("\\", "<")) and not (len(name) > 1 and name[1] == ":"):
                    name = variables[VAR_OUTDIR] + "\\" + name
                path = name.replace("\\", "/").lstrip("/")
                if "<" in path or ".." in path.split("/"):
                    continue   # goes to a temporary or system folder; not part of the install
                seen[path] = offset
        self.members = [Member(path, offset) for path, offset in seen.items()]
        self.offsets = sorted(offsets)

    def extent(self, offset: int) -> int:
        """Bytes the item at ``offset`` takes in the installer (up to the next item)."""
        import bisect
        index = bisect.bisect_right(self.offsets, offset)
        after = self.offsets[index] if index < len(self.offsets) else self.data_end - self.data_base
        return after - offset


# --------------------------------------------------------------------------------------------
# Fetching

MAX_GAP = 512 << 10    # unwanted bytes read through rather than starting a new request
MAX_GROUP = 64 << 20   # one request never asks for more than this


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _correct(path: Path, expected: dict | None) -> bool:
    if not path.is_file():
        return False
    if expected is None:
        return True
    return path.stat().st_size == expected["size"] and _sha256(path) == expected["sha256"]


def _groups(installer: Installer, offsets: list[int]) -> list[list[int]]:
    groups, current, current_end, current_start = [], [], 0, 0
    for offset in sorted(offsets):
        end = offset + installer.extent(offset)
        if current and (offset - current_end > MAX_GAP or end - current_start > MAX_GROUP):
            groups.append(current)
            current = []
        if not current:
            current_start = offset
        current.append(offset)
        current_end = end
    if current:
        groups.append(current)
    return groups


class Progress:
    """``@progress <done> <total> <text>`` lines, not more often than a few a second."""

    def __init__(self, total: int, say=print, interval: float = 0.25):
        self.total, self.done, self._say, self._interval, self._last = total, 0, say, interval, 0.0

    def add(self, amount: int, text: str, force: bool = False) -> None:
        self.done += amount
        now = time.monotonic()
        if force or now - self._last >= self._interval:
            self._last = now
            self._say(f"@progress {min(self.done, self.total)} {self.total} {text}", flush=True)


def select(installer: Installer, component: str, rule_set, manifest: dict | None) -> dict[str, int]:
    """Wanted path -> item offset, for one component."""
    by_path = {member.path: member.offset for member in installer.members}
    if manifest is None:
        return {path: offset for path, offset in by_path.items()
                if wanted_component(path, rule_set) == component}
    chosen = {}
    for path, entry in manifest["files"].items():
        if entry["component"] != component or wanted_component(path, rule_set) != component:
            continue
        if path not in by_path:
            raise FetchError(f"Unity's {ALL_COMPONENTS[component].title} installer has no {path}; "
                             "it is not the version this tool was made for")
        chosen[path] = by_path[path]
    return chosen


def extract(installer: Installer, wanted: dict[str, int], out: Path, manifest: dict | None,
            progress: Progress, title: str, tries: int = 6, sleep=None) -> dict:
    """Write the wanted files under ``out``. Files already there and correct are left alone.

    A request that fails is made again from the first file not yet written, after a growing
    pause; files written before the failure are not asked for again.
    """
    sleep = sleep or time.sleep
    files = manifest["files"] if manifest else {}
    pending: dict[int, list[str]] = {}
    kept = 0
    for path, offset in wanted.items():
        if _correct(out / path, files.get(path) if manifest else None) and (manifest or (out / path).stat().st_size):
            kept += 1
        else:
            pending.setdefault(offset, []).append(path)
    partial = out / ".partial"
    partial.mkdir(parents=True, exist_ok=True)
    written = 0
    for group in _groups(installer, list(pending)):
        todo, failures = list(group), 0
        group_end = group[-1] + installer.extent(group[-1])
        while todo:
            start = todo[0]
            stream = _Stream(installer.source.open(installer.data_base + start, group_end - start))
            position = start
            try:
                for offset in list(todo):
                    gap = offset - position
                    if gap:
                        stream.skip(gap)
                        progress.add(0, title)
                    paths = pending[offset]
                    temporary = partial / f"{offset:x}"
                    digest = hashlib.sha256()
                    with open(temporary, "wb") as handle:
                        def sink(data, handle=handle, digest=digest):
                            handle.write(data)
                            digest.update(data)
                        consumed, size = decode_item(stream, sink)
                    position = offset + consumed
                    for path in paths:
                        expected = files.get(path) if manifest else None
                        if expected and (size != expected["size"] or digest.hexdigest() != expected["sha256"]):
                            temporary.unlink()
                            raise FetchError(
                                f"{path} from Unity's server is not the file this tool expects "
                                f"({size} bytes, sha256 {digest.hexdigest()[:16]}...)")
                    for number, path in enumerate(paths):
                        target = out / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if number == len(paths) - 1:
                            os.replace(temporary, target)
                        else:
                            shutil.copyfile(temporary, target)
                        written += 1
                    todo.remove(offset)
                    failures = 0
                    progress.add(installer.extent(offset), f"{title}: {paths[0].rsplit('/', 1)[-1]}")
            except FetchError:
                stream.close()
                raise
            except (OSError, EOFError, lzma.LZMAError, http.client.HTTPException) as error:
                stream.close()
                failures += 1
                if failures >= tries:
                    raise FetchError(f"could not get {pending[todo[0]][0]} after {tries} tries: {error}") from error
                sleep(min(60, 2 ** failures))
            else:
                stream.close()
    shutil.rmtree(partial, ignore_errors=True)
    return {"kept": kept, "written": written}


def plan_size(installer: Installer, wanted: dict[str, int], out: Path | None, manifest: dict | None) -> int:
    """Bytes of the installer that still have to be read for the wanted files."""
    files = manifest["files"] if manifest else {}
    offsets = {offset for path, offset in wanted.items()
               if out is None or not _correct(out / path, files.get(path) if manifest else None)}
    return sum(installer.extent(offset) for offset in offsets)


def from_folder(root: Path, out: Path, manifest: dict | None, rule_set, say=print) -> dict:
    """Copy the wanted files from a Unity install that is already on this machine."""
    root = Path(root)
    bases = [root, root.parent, root.parent.parent]   # the install root, or its Editor or Data folder
    base = next((b for b in bases if (b / "Editor/Data/il2cpp/build/deploy").is_dir()), None)
    if base is None:
        raise FetchError(f"{root} does not look like a Unity {VERSION} install for Windows or Linux "
                         "(no Editor/Data/il2cpp/build/deploy)")
    if manifest is not None:
        paths = [path for path in manifest["files"] if wanted_component(path, rule_set)]
    else:
        paths = [path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file()]
        paths = [path for path in paths if wanted_component(path, rule_set)]
    progress = Progress(len(paths), say)
    for path in sorted(paths):
        source = base / path
        expected = manifest["files"][path] if manifest else None
        if not source.is_file():
            raise FetchError(f"{source} is missing; is Android Build Support installed for this editor?")
        if expected and not _correct(source, expected):
            raise FetchError(f"{source} is not the file this tool expects; is this Unity {VERSION}?")
        target = out / path
        if not _correct(target, expected) or expected is None:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        progress.add(1, f"copying Unity's files: {path.rsplit('/', 1)[-1]}")
    progress.add(0, "Unity's files copied", force=True)
    return {"copied": len(paths)}


def make_manifest(root, rule_set, components: dict | None = None) -> dict:
    """Names, sizes and SHA-256 sums of the wanted files in a Unity install (``root``: one install
    root, or several, e.g. an editor and a separately installed module). No content."""
    roots = [Path(item) for item in (root if isinstance(root, (list, tuple)) else [root])]
    files = {}
    for base in roots:
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            name = path.relative_to(base).as_posix()
            component = wanted_component(name, rule_set)
            if component and name not in files:
                files[name] = {"component": component, "size": path.stat().st_size, "sha256": _sha256(path)}
    if not files:
        raise FetchError(f"{root} holds none of the wanted files; give the install root (the folder with Editor/)")
    components = COMPONENTS if components is None else components
    return {"unity": VERSION, "changeset": CHANGESET,
            "components": {name: {"path": c.path, "size": c.size, "md5": c.md5} for name, c in components.items()},
            "files": dict(sorted(files.items()))}


def dump_manifest(manifest: dict) -> str:
    """The list as text, one file per line: a change to it then reads as changed lines, and the
    file stays under the size the repository's guard allows."""
    def compact(value) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    files = sorted(manifest["files"].items())
    lines = ["{", f' "unity": {json.dumps(manifest["unity"])},', f' "changeset": {json.dumps(manifest["changeset"])},',
             f' "components": {compact(manifest["components"])},', ' "files": {']
    lines += [f"  {json.dumps(path)}:{compact(entry)}" + ("," if index < len(files) - 1 else "")
              for index, (path, entry) in enumerate(files)]
    return "\n".join([*lines, " }", "}"]) + "\n"


def load_manifest(path) -> dict:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if manifest.get("unity") != VERSION:
        raise FetchError(f"{path} is for Unity {manifest.get('unity')}, this tool is for {VERSION}")
    return manifest


def missing_files(out: Path, manifest: dict, abis=ABIS, rule_set=None) -> list[str]:
    """The wanted files of ``manifest`` that are not in ``out`` with the expected size and checksum."""
    rule_set = rules(abis) if rule_set is None else rule_set
    return [path for path, entry in sorted(manifest["files"].items())
            if wanted_component(path, rule_set) and not _correct(Path(out) / path, entry)]


#: Set to "1" by the caller once the user has agreed that these files are downloaded from Unity
#: under Unity's terms; ``ensure`` fetches nothing without it.
CONSENT_VARIABLE = "K2C_UNITY_CONSENT"
EXIT_NO_CONSENT = 6


def peak_memory_mb() -> float | None:
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            ctypes.windll.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            if ctypes.windll.psapi.GetProcessMemoryInfo(
                    ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return counters.PeakWorkingSetSize / (1 << 20)
        except Exception:
            return None
    return None


def open_source(component: Component, base_url: str, installer_file: Path | None):
    if installer_file:
        return FileSource(installer_file)
    source = HttpSource(urllib.parse.urljoin(base_url, component.path))
    if base_url == BASE_URL and (source.size != component.size or (source.identity and source.identity != component.md5)):
        source.close()
        raise FetchError(f"Unity's {component.title} installer on the server is not the one this tool knows "
                         f"({source.size} bytes, {source.identity}); a newer version of this tool is needed")
    return source


def fetch(out: Path, manifest: dict | None = None, abis=ABIS, base_url: str = BASE_URL,
          installers: dict | None = None, installed: Path | None = None, components=("editor", "android"),
          say=print, plan_only: bool = False, rule_set=None) -> dict:
    """Get the wanted files into ``out`` (laid out like a Unity install: ``Editor/Data/...``).
    ``rule_set``: which files (default :func:`rules` for ``abis``; :func:`web_rules` with
    ``components=("editor", "webgl")`` for the browser build)."""
    out = Path(out) if out is not None else None
    rule_set = rules(abis) if rule_set is None else rule_set
    started = time.monotonic()
    report = {"unity": VERSION, "components": {}, "seconds": 0.0}
    if installed:
        report["from_folder"] = from_folder(installed, out, manifest, rule_set, say)
        report["seconds"] = round(time.monotonic() - started, 2)
        return report
    opened = []
    try:
        for name in components:
            component = ALL_COMPONENTS[name]
            source = open_source(component, base_url, (installers or {}).get(name))
            installer = Installer.read(source)
            wanted = select(installer, name, rule_set, manifest)
            if not wanted:
                raise FetchError(f"nothing wanted was found in Unity's {component.title} installer")
            opened.append((component, source, installer, wanted))
        total = sum(plan_size(installer, wanted, out, manifest) for _, _, installer, wanted in opened)
        progress = Progress(total, say)
        for component, source, installer, wanted in opened:
            need = plan_size(installer, wanted, out, manifest)
            entry = {"installer_bytes": source.size, "files_wanted": len(wanted),
                     "contents_bytes_read": installer.header_bytes, "bytes_to_read": need}
            report["components"][component.name] = entry
            if plan_only:
                continue
            entry.update(extract(installer, wanted, out, manifest, progress, f"getting {component.title}"))
            entry["bytes_downloaded"], entry["requests"] = source.downloaded, source.requests
        if not plan_only:
            progress.add(0, "Unity's files are in place", force=True)
    finally:
        for _, source, _, _ in opened:
            source.close()
    report["seconds"] = round(time.monotonic() - started, 2)
    report["peak_memory_mb"] = peak_memory_mb()
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.unityfetch", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    def common(sub):
        sub.add_argument("--abi", action="append", choices=ABIS, help="Android ABI to fetch player files for "
                         "(repeatable; default: both)")
        sub.add_argument("--base-url", default=BASE_URL, help="where the installers are (a mirror, for tests)")
        sub.add_argument("--editor-installer", type=Path, help="UnitySetup64.exe downloaded by hand")
        sub.add_argument("--android-installer", type=Path, help="the Android Build Support .exe downloaded by hand")
        sub.add_argument("--manifest", type=Path, help="expected sizes and SHA-256 sums (from the manifest command)")
        sub.add_argument("--web", action="store_true", help="the browser build's files (WebGL Build Support and "
                         "Unity's Emscripten for Windows) instead of the Android build's")
        sub.add_argument("--webgl-installer", type=Path, help="the WebGL Build Support .exe downloaded by hand")
        sub.add_argument("--target", choices=TARGETS, help="what a phone builds: its files for the Android game, the "
                         "browser file, or both (with --abi: the device's ABI)")

    get = commands.add_parser("fetch", help="get the wanted files")
    common(get)
    get.add_argument("--out", type=Path, required=True, help="folder to fill (laid out like a Unity install)")
    get.add_argument("--installed", type=Path, help="copy from a Unity install on this machine instead")
    get.add_argument("--report", type=Path, help="write what was done, as JSON")
    ensure = commands.add_parser("ensure", help="check the files in --out against the expected sums and fetch what is "
                                 f"missing; fetches only when {CONSENT_VARIABLE}=1 (exit code {EXIT_NO_CONSENT} otherwise)")
    common(ensure)
    ensure.add_argument("--out", type=Path, required=True, help="folder to check and fill")
    plan = commands.add_parser("plan", help="say how much would be downloaded")
    common(plan)
    plan.add_argument("--out", type=Path, help="folder that may already hold some of the files")
    listing = commands.add_parser("list", help="list the files an installer holds")
    common(listing)
    listing.add_argument("component", choices=sorted(ALL_COMPONENTS))
    make = commands.add_parser("manifest", help="write expected sizes and SHA-256 sums from a Unity install")
    make.add_argument("--from", dest="root", type=Path, required=True, action="append",
                      help="the install root (the folder with Editor/); again for a module installed apart")
    make.add_argument("--out", type=Path, required=True)
    make.add_argument("--web", action="store_true", help="the browser build's list (WebGL Build Support)")
    args = parser.parse_args(argv)

    try:
        if args.command == "manifest":
            manifest = make_manifest(args.root, web_manifest_rules() if args.web else rules(),
                                     {"editor": COMPONENTS["editor"], **WEB_COMPONENTS} if args.web else None)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(dump_manifest(manifest), encoding="utf-8", newline="\n")
            size = sum(entry["size"] for entry in manifest["files"].values())
            print(f"{len(manifest['files'])} files, {size / (1 << 20):.1f} MiB -> {args.out}")
            return 0
        abis = tuple(args.abi) if args.abi else ABIS
        installers = {"editor": args.editor_installer, "android": args.android_installer,
                      "webgl": args.webgl_installer}
        default = WEB_MANIFEST if args.web else DEFAULT_MANIFEST
        rule_set = web_rules() if args.web else None
        components = ("editor", "webgl") if args.web else ("editor", "android")
        manifest_path = args.manifest or (default if default.is_file() else None)
        manifest = load_manifest(manifest_path) if manifest_path else None
        if args.target:
            rule_set, components = phone_rules(args.target, abis), phone_components(args.target)
            manifest = load_manifest(args.manifest) if args.manifest else phone_manifest(args.target)
        if args.command == "list":
            source = open_source(ALL_COMPONENTS[args.component], args.base_url, installers[args.component])
            try:
                installer = Installer.read(source)
            finally:
                source.close()
            for member in sorted(installer.members, key=lambda m: m.offset):
                print(f"{member.offset:>12} {installer.extent(member.offset):>10} {member.path}")
            return 0
        if args.command == "ensure":
            if manifest is None:
                raise FetchError("no list of expected files (--manifest): nothing can be checked")
            missing = missing_files(args.out, manifest, abis, rule_set)
            if not missing:
                print("@progress 1 1 Unity's parts are here and correct", flush=True)
                return 0
            if os.environ.get(CONSENT_VARIABLE) != "1":
                print(f"unityfetch: {len(missing)} of Unity's files are not in {args.out}. They are downloaded from "
                      f"Unity under Unity's terms, and that has not been agreed to ({CONSENT_VARIABLE} is not 1).",
                      file=sys.stderr, flush=True)
                return EXIT_NO_CONSENT
            report = fetch(args.out, manifest, abis, args.base_url, installers, components=components,
                           rule_set=rule_set)
            print(json.dumps(report, indent=1), flush=True)
            still = missing_files(args.out, manifest, abis, rule_set)
            if still:
                raise FetchError(f"{len(still)} files are still missing or wrong after the download, first: {still[0]}")
            return 0
        if manifest is None:
            print("unityfetch: no --manifest given; the files will not be checked against expected sums",
                  file=sys.stderr)
        report = fetch(args.out, manifest, abis, args.base_url, installers,
                       getattr(args, "installed", None), components, plan_only=args.command == "plan",
                       rule_set=rule_set)
        if args.command == "fetch" and args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=1))
        return 0
    except FetchError as error:
        print(f"unityfetch: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
