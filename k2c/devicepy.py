# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python for the build's own scripts on an Android device (spike tooling for the phone patcher).

The shader translation, the data conversion, the APK zip writer and the compile driver
(``k2c/nativebuild.py``) are Python. On a phone they run under the CPython that python.org
publishes for Android, with the few native packages they need compiled here with the NDK:

``fetch``    download the pinned files (CPython for Android, source packages) and check them;
``build``    compile the ``python3`` launcher and the extension modules for one ABI;
``bundle``   assemble the folder that goes onto the device: interpreter, standard library,
             packages, stand-ins for packages the Android target never calls, this repository's
             ``k2c`` package and a ``run`` script;
``push``     copy that folder to a device with adb;
``line``     print the shell line that runs Python there.

Only what the two targets use is ported. UnityPy imports brotli when it is loaded but the
conversion never calls it, so the bundle carries a small stand-in instead (``SHIMS``). Pillow
is the real one with its core module only: the browser target's ASTC pack measures with it. See ``docs/patchers/phone-patcher-python.md`` for sizes, licences and measured numbers.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import AndroidSdk, ToolError

REPO_ROOT = Path(__file__).resolve().parents[1]
HOME = REPO_ROOT / "tools" / "phone" / "python"
PYTHON_VERSION = "3.14.5"
PYTHON_TAG = "cpython-314"
#: The API level python.org builds for; extension modules are built against the same one.
API_LEVEL = 24
NDK_VERSION = "27.2.12479018"
#: Android ABI -> (compiler target triple, architecture name in python.org's file names).
ABIS = {"x86_64": ("x86_64-linux-android", "x86_64"), "arm64-v8a": ("aarch64-linux-android", "aarch64")}

_PYPI = "https://files.pythonhosted.org/packages/"


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str
    licence: str

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[1]


#: Everything fetched, pinned by hash. Licences as the projects state them.
DOWNLOADS = {
    "python-x86_64": Download(
        f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-x86_64-linux-android.tar.gz",
        "36184e31464b2b959d92c81ded8d025834342cc080623bced282a2a9a57bd47c", "PSF-2.0"),
    "python-aarch64": Download(
        f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-aarch64-linux-android.tar.gz",
        "f008321abf837fcaec569df143283ece0e764b18d8c75763200160553f906af1", "PSF-2.0"),
    "lz4": Download(
        _PYPI + "57/51/f1b86d93029f418033dddf9b9f79c8d2641e7454080478ee2aab5123173e/lz4-4.4.5.tar.gz",
        "5f0b9e53c1e82e88c10d7c180069363980136b9d7a8306c4dca4f760d60c39f0", "BSD-3-Clause"),
    "texture2ddecoder": Download(
        _PYPI + "d8/25/603483a6c5f0fcd694732cbb079c83a026aa4ff153278a1f400c2bdf65e7/texture2ddecoder-1.0.6.tar.gz",
        "88f04d8951018ac13b8dacd07e57e8adad4a6f1cfe5509646e8a1020346a81ca", "MIT"),
    "unitypy": Download(
        _PYPI + "10/a4/5b1c786cae645d30c882eac7933ab7c8916e13f1a571bf7d0f2cdc942a52/unitypy-1.25.4.tar.gz",
        "91d6169d73db8eb5f11fd6531b4e5e980f53dae00d5e3cbab827bbf4765de6d3", "MIT"),
    "tpk_ar": Download(
        _PYPI + "fa/02/654a73cbd323970b5c1551881968dbadec1d697984fff5fdd33b66764dfc/tpk_ar-0.2.4.tar.gz",
        "d64897e5a0bcddd58e8a7d4dd922f372da984a0f98bc3b460ec869aab906ee78", "MIT"),
    "attrs": Download(
        _PYPI + "64/b4/17d4b0b2a2dc85a6df63d1157e028ed19f90d4cd97c36717afef2bc2f395/attrs-26.1.0-py3-none-any.whl",
        "c647aa4a12dfbad9333ca4e71fe62ddc36f4e63b2d260a37a8b83d2f043ac309", "MIT"),
    "fsspec": Download(
        _PYPI + "6c/c0/a98505f18594f1bce828bb159cec0fcf9860562f1a2c85913409fc8f3d9e/fsspec-2026.9.0-py3-none-any.whl",
        "8dd6e646e99ea382bd85f97a45e6b526a442d79423a7dc673f1e2756d05fcb5f", "BSD-3-Clause"),
    # The browser build's second data pack (ASTC textures, k2c.webtextures): the binding (MIT) with
    # Arm's astc-encoder (Apache-2.0) inside the source package.
    "astc_encoder": Download(
        _PYPI + "4f/1e/fca57bdb9b429a1d2e2f83ad0621b4ab6af65ee5fefc38a4f318afad0d8e/astc_encoder_py-0.1.12.tar.gz",
        "03759ac32804cae32bc238e72f94c5ba27e228507df00816b741f7961f1184f9", "MIT; Apache-2.0 (astc-encoder)"),
    # The ASTC pack's quality check (k2c.webtextures) measures with Pillow's image operations;
    # only its core module is compiled (zlib from the NDK, no image codecs).
    "pillow": Download(
        _PYPI + "ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz",
        "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510", "MIT-CMU"),
}

#: Source folder inside each source package, once unpacked under ``src/``.
SOURCE_DIRS = {"lz4": "lz4-4.4.5", "texture2ddecoder": "texture2ddecoder-1.0.6", "unitypy": "unitypy-1.25.4",
               "tpk_ar": "tpk_ar-0.2.4", "astc_encoder": "astc_encoder_py-0.1.12", "pillow": "pillow-13.0.0"}


@dataclass(frozen=True)
class Extension:
    """One native module: where it is imported from and what it is compiled from."""
    module: str                       # dotted import name
    package: str                      # key in SOURCE_DIRS
    sources: tuple[str, ...]          # files or folders (every .cpp/.cxx below a folder), relative to the package
    include: tuple[str, ...] = ()
    cxx_standard: str | None = None   # None: C
    exclude: tuple[str, ...] = ()
    flags: tuple[str, ...] = field(default=())
    abis: tuple[str, ...] = ()        # empty: every ABI


_LZ4 = ("lz4libs/lz4.c", "lz4libs/lz4hc.c")
#: astc-encoder's sources as the binding's setup.py lists them (its CMake "core" library).
_ASTC = tuple(f"src/astc-encoder/Source/astcenc_{name}.cpp" for name in (
    "averages_and_directions", "block_sizes", "color_quantize", "color_unquantize", "compress_symbolic",
    "compute_variance", "decompress_symbolic", "diagnostic_trace", "entry", "find_best_partitioning",
    "ideal_endpoints_and_weights", "image", "integer_sequence", "mathlib", "mathlib_softfloat", "partition_tables",
    "percentile_tables", "pick_best_endpoint_format", "quantization", "symbolic_physical", "weight_align",
    "weight_quant_xfer_tables"))


def _astc_extension(variant: str, abi: str, isa: dict, extra: tuple[str, ...] = ()) -> "Extension":
    """The binding's module for one instruction set, defined as its setup.py defines it. x86_64
    Android devices all have SSE 4.2 and POPCNT; arm64 ones have NEON."""
    defines = {"Py_LIMITED_API": "0x03070000", "MODULE_NAME": '"module_name"',
               "INIT_FUNC_NAME": f"PyInit__encoder_{variant}", "ASTCENC_NEON": "0", "ASTCENC_SVE": "0",
               "ASTCENC_SSE": "0", "ASTCENC_AVX": "0", "ASTCENC_POPCNT": "0", "ASTCENC_F16C": "0", **isa}
    return Extension(f"astc_encoder._encoder_{variant}", "astc_encoder",
                     ("src/pybind.cpp", "src/astcenc_error_metrics.cpp", *_ASTC), ("src/astc-encoder/Source",),
                     "c++14", flags=(*(f"-D{key}={value}" for key, value in defines.items()), "-ffp-contract=fast",
                                     "-pthread", *extra), abis=(abi,))


#: Pillow's core module as its setup.py lists it (``_IMAGING``, ``_LIB_IMAGING``), with no optional
#: library: the image operations k2c.webtextures measures the ASTC pack with, no file formats.
_PILLOW = ("src/_imaging.c", *(f"src/{name}.c" for name in ("decode", "encode", "map", "display", "outline", "path")),
           *(f"src/libImaging/{name}.c" for name in (
               "Access", "AlphaComposite", "Arrow", "Resample", "Reduce", "Bands", "BcnDecode", "BcnEncode", "BitDecode",
               "Blend", "Chops", "ColorLUT", "Convert", "ConvertYCbCr", "Copy", "Crop", "Dib", "Draw", "Effects",
               "EpsEncode", "Fill", "Filter", "FliDecode", "Geometry", "GetBBox", "GifDecode", "GifEncode", "HexDecode",
               "Histo", "JpegDecode", "JpegEncode", "Matrix", "ModeFilter", "Negative", "Offset", "Pack", "PackDecode",
               "Palette", "Paste", "Quant", "QuantOctree", "QuantHash", "QuantHeap", "PcdDecode", "PcxDecode",
               "PcxEncode", "Point", "RankFilter", "RawDecode", "RawEncode", "Storage", "SgiRleDecode", "SunRleDecode",
               "TgaRleDecode", "TgaRleEncode", "Unpack", "UnpackYCC", "UnsharpMask", "XbmDecode", "XbmEncode",
               "ZipDecode", "ZipEncode", "TiffDecode", "Jpeg2KDecode", "Jpeg2KEncode", "BoxBlur", "QuantPngQuant",
               "codec_fd",
               "Mode")))                     # its setup.py links Mode.c in as a small library
EXTENSIONS = (
    Extension("lz4._version", "lz4", ("lz4/_version.c", "lz4libs/lz4.c"), ("lz4libs",)),
    Extension("lz4.block._block", "lz4", ("lz4/block/_block.c", *_LZ4), ("lz4libs",)),
    Extension("lz4.frame._frame", "lz4", ("lz4/frame/_frame.c", *_LZ4, "lz4libs/lz4frame.c", "lz4libs/xxhash.c"),
              ("lz4libs",)),
    Extension("texture2ddecoder._texture2ddecoder", "texture2ddecoder", ("src",), ("src/Texture2DDecoder",),
              "c++17", ("Texture2DDecoder.cpp", "AssemblyInfo.cpp")),
    Extension("UnityPy.UnityPyBoost", "unitypy", ("UnityPyBoost",), ("UnityPyBoost",), "c++20"),
    _astc_extension("sse41", "x86_64", {"ASTCENC_SSE": "41", "ASTCENC_POPCNT": "1"}, ("-msse4.1", "-mpopcnt")),
    _astc_extension("neon", "arm64-v8a", {"ASTCENC_NEON": "1"}),
    Extension("PIL._imaging", "pillow", _PILLOW, ("src/libImaging", "src"), flags=('-DPILLOW_VERSION="13.0.0"',)),
)

#: Pure-Python packages copied into the bundle: (download key, kind, folders or files to take).
PURE_PACKAGES = (
    ("lz4", "sdist", ("lz4",)),
    ("texture2ddecoder", "sdist", ("texture2ddecoder",)),
    ("unitypy", "sdist", ("UnityPy",)),
    ("tpk_ar", "sdist", ("tpk_ar",)),
    ("attrs", "wheel", ("attr", "attrs")),
    ("fsspec", "wheel", ("fsspec",)),
    ("astc_encoder", "sdist", ("astc_encoder",)),
    ("pillow", "sdist", ("src/PIL",)),
)

_MISSING = '''
class _Missing:
    """Stands for a part of {name} that the Android target never calls."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, item):
        if item.startswith("__"):
            raise AttributeError(item)
        return _Missing(self._name + "." + item)

    def __call__(self, *args, **kwargs):
        raise RuntimeError(self._name + ": {name} is not part of the phone build "
                           "(the Android target does not use it)")


def __getattr__(item):
    if item.startswith("__"):
        raise AttributeError(item)
    return _Missing(__name__ + "." + item)
'''

#: Stand-ins for packages UnityPy imports when loaded and the Android conversion never calls.
SHIMS = {
    "brotli.py": '"""Stand-in for brotli in the phone build: importable, not callable."""\n'
                 + _MISSING.format(name="brotli"),
    # astc_encoder asks archspec which of its modules this processor can run; the phone build
    # carries one per ABI (sse41 on x86_64, neon on arm64), so the answer is fixed.
    "archspec/__init__.py": '"""Stand-in for archspec in the phone build: only cpu.host()."""\n',
    "archspec/cpu.py": '"""Stand-in for archspec.cpu: the processor family and the features every Android device '
                       'of that ABI has."""\nimport platform\nfrom types import SimpleNamespace\n\n\n'
                       'def host():\n    machine = platform.machine()\n'
                       '    features = {"sse2", "sse4_1", "sse4_2", "popcnt"} if machine == "x86_64" else set()\n'
                       '    return SimpleNamespace(family=SimpleNamespace(name=machine), features=features)\n',
}

#: Parts of the standard library a build script never needs.
STDLIB_DROPPED = ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "__pycache__")

RUN_SCRIPT = """#!/system/bin/sh
# Runs the bundled Python with its own library folders. usage: run <python arguments>
root=${K2C_PY_ROOT:-$(cd "$(dirname "$0")" && pwd)}
export PYTHONHOME="$root"
export PYTHONPATH="$root/site:$root/app"
export PYTHONPYCACHEPREFIX="$root/tmp/pyc"
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export HOME="${HOME:-$root/home}"
[ -w "$HOME" ] || export HOME="$root/home"
export TMPDIR="$root/tmp"
mkdir -p "$root/home" "$root/tmp"
exec "$root/bin/python3" "$@"
"""

LAUNCHER_C = """/* SPDX-License-Identifier: AGPL-3.0-or-later
 * The python3 command for Android: python.org's build is a library (libpython), this is the
 * program around it. In an app it is shipped as lib<name>.so in the native library folder. */
#include <Python.h>

int main(int argc, char **argv) {
    return Py_BytesMain(argc, argv);
}
"""


# -- fetch ----------------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(keys: list[str] | None = None, home: Path = HOME, say=print) -> dict[str, Path]:
    """Download the pinned files that are not there yet; every file is checked against its hash."""
    folder = home / "dl"
    folder.mkdir(parents=True, exist_ok=True)
    result = {}
    for key in keys or list(DOWNLOADS):
        item = DOWNLOADS[key]
        target = folder / item.name
        if not target.is_file():
            say(f"devicepy: fetching {item.name}")
            partial = target.with_suffix(target.suffix + ".part")
            with urllib.request.urlopen(item.url) as response, open(partial, "wb") as handle:
                shutil.copyfileobj(response, handle)
            partial.replace(target)
        actual = _sha256(target)
        if actual != item.sha256:
            raise ToolError(f"{target} has SHA-256 {actual}, expected {item.sha256}; delete it and fetch again")
        result[key] = target
    return result


def _extract_tar(archive: Path, out: Path, prefix: str = "") -> None:
    """Unpack ``prefix`` of a tar. Links become copies (Windows has no use for them)."""
    with tarfile.open(archive) as tar:
        members = [m for m in tar.getmembers() if m.name.lstrip("./").startswith(prefix)]
        by_name = {m.name.lstrip("./"): m for m in members}
        for member in members:
            name = member.name.lstrip("./")
            target = out / name
            if not target.resolve().is_relative_to(out.resolve()):
                raise ToolError(f"{archive.name}: unsafe path {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, open(target, "wb") as handle:
                    shutil.copyfileobj(source, handle)
            elif member.issym() or member.islnk():
                linked = (Path(name).parent / member.linkname).as_posix() if member.issym() else member.linkname
                real = by_name.get(os.path.normpath(linked).replace(os.sep, "/"))
                if real is not None and real.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(real) as source, open(target, "wb") as handle:
                        shutil.copyfileobj(source, handle)


def unpack(abi: str, home: Path = HOME, say=print) -> tuple[Path, Path]:
    """Unpack CPython for ``abi`` and the source packages. Returns (python prefix, sources folder)."""
    _triple, arch = ABIS[abi]
    files = fetch([f"python-{arch}", *SOURCE_DIRS], home, say)
    prefix = home / f"cpython-{arch}" / "prefix"
    if not (prefix / "lib" / f"libpython{PYTHON_VERSION.rsplit('.', 1)[0]}.so").is_file():
        say(f"devicepy: unpacking {files[f'python-{arch}'].name}")
        _extract_tar(files[f"python-{arch}"], prefix.parent, "prefix/")
    sources = home / "src"
    for key, folder in SOURCE_DIRS.items():
        if not (sources / folder).is_dir():
            _extract_tar(files[key], sources)
    return prefix, sources


# -- build ----------------------------------------------------------------------------------

def ndk_host_tag() -> str:
    if os.name == "nt":
        return "windows-x86_64"
    return "darwin-x86_64" if sys.platform == "darwin" else "linux-x86_64"


def ndk_compiler(ndk: Path, cxx: bool) -> Path:
    name = "clang++" if cxx else "clang"
    folder = ndk / "toolchains" / "llvm" / "prebuilt" / ndk_host_tag() / "bin"
    for suffix in (".exe", ".cmd", ""):
        if (folder / (name + suffix)).is_file():
            return folder / (name + suffix)
    raise ToolError(f"{name} not found under {folder}")


def extension_sources(extension: Extension, package_dir: Path) -> list[Path]:
    found: list[Path] = []
    for entry in extension.sources:
        path = package_dir / entry
        if path.is_dir():
            found += sorted(p for p in path.rglob("*") if p.suffix in (".cpp", ".cxx") and p.name not in extension.exclude)
        else:
            found.append(path)
    return found


def extension_file(extension: Extension, abi: str) -> str:
    """Path of the built module below the packages folder."""
    return extension.module.replace(".", "/") + f".{PYTHON_TAG}-{ABIS[abi][0]}.so"


def python_include(prefix: Path) -> Path:
    return prefix / "include" / f"python{PYTHON_VERSION.rsplit('.', 1)[0]}"


def compile_command(compiler: Path, abi: str, prefix: Path, sources: list[Path], out: Path, *,
                    include: list[Path] = (), cxx_standard: str | None = None, shared: bool = True,
                    flags: tuple[str, ...] = (), path_maps: tuple[str, ...] = ()) -> list[str]:
    """One compiler call that builds an extension module (or, with ``shared=False``, a program).
    ``path_maps``: ``-ffile-prefix-map`` options (``build_path_maps``)."""
    version = PYTHON_VERSION.rsplit(".", 1)[0]
    cmd = [str(compiler), f"--target={ABIS[abi][0]}{API_LEVEL}", "-O2", "-fPIC", "-DNDEBUG", *path_maps,
           f"-I{python_include(prefix)}", *[f"-I{path}" for path in include]]
    if cxx_standard:
        cmd += [f"-std={cxx_standard}", "-static-libstdc++"]
    cmd += [*flags, *[str(source) for source in sources]]
    cmd += ["-shared"] if shared else ["-fPIE", "-pie", "-Wl,-rpath,$ORIGIN:$ORIGIN/../lib"]
    # 16 KB pages: newer devices refuse libraries aligned for 4 KB only.
    cmd += [f"-L{prefix / 'lib'}", f"-lpython{version}", "-Wl,-z,max-page-size=16384", "-Wl,--build-id=sha1",
            "-o", str(out)]
    return cmd


def build_path_maps(home: Path, ndk: Path) -> tuple[str, ...]:
    """The modules' ``__FILE__`` strings (asserts, error messages) name ``python-src/...`` and
    ``ndk/...``, not this PC's folders (k2c/buildpaths.py)."""
    from . import buildpaths
    return tuple(buildpaths.prefix_map_flags({home: "python-home", home / "src": "python-src", ndk: "ndk"}))


def build(abi: str, home: Path = HOME, ndk: Path | None = None, say=print) -> Path:
    """Compile the launcher and the extension modules for ``abi``. Returns the output folder."""
    prefix, sources = unpack(abi, home, say)
    ndk = ndk or AndroidSdk.locate().ndk(NDK_VERSION)
    out = home / "out" / abi
    out.mkdir(parents=True, exist_ok=True)
    launcher_source = out / "python3.c"
    launcher_source.write_text(LAUNCHER_C, encoding="utf-8", newline="\n")
    maps = build_path_maps(home, ndk)
    jobs = [("python3", compile_command(ndk_compiler(ndk, False), abi, prefix, [launcher_source], out / "python3",
                                        shared=False, path_maps=maps))]
    for extension in EXTENSIONS:
        if extension.abis and abi not in extension.abis:
            continue
        package_dir = sources / SOURCE_DIRS[extension.package]
        target = out / "site" / extension_file(extension, abi)
        target.parent.mkdir(parents=True, exist_ok=True)
        jobs.append((extension.module, compile_command(
            ndk_compiler(ndk, extension.cxx_standard is not None), abi, prefix,
            extension_sources(extension, package_dir), target,
            include=[package_dir / path for path in extension.include], cxx_standard=extension.cxx_standard,
            flags=extension.flags, path_maps=maps)))
    for name, cmd in jobs:
        say(f"devicepy: compiling {name} for {abi}")
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ToolError(f"compiling {name} failed:\n{(proc.stdout + proc.stderr)[-3000:]}")
    return out


# -- bundle ---------------------------------------------------------------------------------

def _copy_tree(source: Path, target: Path, skip=lambda relative: False) -> int:
    size = 0
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if path.is_dir() or "__pycache__" in relative.parts or skip(relative):
            continue
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target / relative)
        size += path.stat().st_size
    return size


def stdlib_skipped(relative: Path) -> bool:
    """Whether a file of the standard library stays out of the bundle."""
    return relative.parts[0] in STDLIB_DROPPED or relative.parts[0].startswith("config-") \
        or relative.suffix in (".a", ".pyc")


def write_shims(site: Path) -> list[str]:
    for name, text in SHIMS.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_text(text, encoding="utf-8", newline="\n")
    return sorted(SHIMS)


def bundle(abi: str, out: Path, home: Path = HOME, with_k2c: bool = True, say=print) -> dict:
    """Assemble the device folder for ``abi`` in ``out`` (replaced). Returns its sizes."""
    prefix, sources = unpack(abi, home, say)
    built = home / "out" / abi
    if not (built / "python3").is_file():
        raise ToolError(f"nothing built for {abi} yet (python -m k2c.devicepy build --abi {abi})")
    version = PYTHON_VERSION.rsplit(".", 1)[0]
    shutil.rmtree(out, ignore_errors=True)
    sizes = {}
    (out / "bin").mkdir(parents=True)
    shutil.copyfile(built / "python3", out / "bin" / "python3")
    sizes["launcher"] = (out / "bin" / "python3").stat().st_size
    # The interpreter and the libraries its own modules load; the unsuffixed twins are duplicates.
    (out / "lib").mkdir()
    sizes["libraries"] = 0
    for library in sorted((prefix / "lib").glob("*.so")):
        if library.name == f"libpython{version}.so" or library.name.endswith("_python.so"):
            shutil.copyfile(library, out / "lib" / library.name)
            sizes["libraries"] += library.stat().st_size
    sizes["stdlib"] = _copy_tree(prefix / "lib" / f"python{version}", out / "lib" / f"python{version}", stdlib_skipped)
    site = out / "site"
    sizes["packages"] = 0
    for key, kind, names in PURE_PACKAGES:
        if kind == "sdist":
            for name in names:
                sizes["packages"] += _copy_tree(sources / SOURCE_DIRS[key] / name, site / Path(name).name,
                                                lambda relative: relative.suffix in (".c", ".h", ".cpp", ".hpp"))
        else:
            with zipfile.ZipFile(home / "dl" / DOWNLOADS[key].name) as wheel:
                for info in wheel.infolist():
                    if info.filename.split("/", 1)[0] in names and not info.is_dir():
                        (site / info.filename).parent.mkdir(parents=True, exist_ok=True)
                        (site / info.filename).write_bytes(wheel.read(info))
                        sizes["packages"] += info.file_size
    sizes["extensions"] = _copy_tree(built / "site", site)
    write_shims(site)
    if with_k2c:
        sizes["k2c"] = _copy_tree(REPO_ROOT / "k2c", out / "app" / "k2c", lambda relative: relative.suffix != ".py")
    (out / "run").write_text(RUN_SCRIPT, encoding="utf-8", newline="\n")
    sizes["total"] = sum(path.stat().st_size for path in out.rglob("*") if path.is_file())
    (out / "bundle.json").write_text(json.dumps({"abi": abi, "python": PYTHON_VERSION, "bytes": sizes}, indent=2) + "\n",
                                     encoding="utf-8")
    return sizes


# -- device ---------------------------------------------------------------------------------

def run_line(root: str, arguments: str) -> str:
    """The shell line that runs the bundled Python at ``root`` on the device."""
    return f"sh {root}/run {arguments}"


def push(serial: str, tree: Path, root: str, say=print) -> None:
    """Copy a bundle to ``root`` on the device as one tar (adb is slow with many small files)."""
    from .phonetools import adb
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        tar.add(tree, arcname=".")
    local = tree.parent / (tree.name + ".tar")
    local.write_bytes(buffer.getvalue())
    say(f"devicepy: pushing {len(buffer.getvalue()) / 2**20:.0f} MiB to {serial}:{root}")
    try:
        adb(serial, "shell", f"mkdir -p {root}")
        adb(serial, "push", str(local), f"{root}/bundle.tar")
        adb(serial, "shell", f"cd {root} && tar xf bundle.tar && rm bundle.tar && chmod 755 bin/python3 run")
    finally:
        local.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.devicepy", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch", help="download and check the pinned files")
    for name, text in (("build", "compile the launcher and extension modules"),
                       ("bundle", "assemble the device folder")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--abi", default="x86_64", choices=sorted(ABIS))
        if name == "bundle":
            sub.add_argument("--out", type=Path, help="default: tools/phone/python/bundle/<abi>")
            sub.add_argument("--no-k2c", action="store_true", help="leave this repository's k2c package out")
    sub = commands.add_parser("push", help="copy a bundle to a device")
    sub.add_argument("--serial", required=True)
    sub.add_argument("--abi", default="x86_64", choices=sorted(ABIS))
    sub.add_argument("--root", default="/data/local/tmp/k2c/py")
    sub = commands.add_parser("line", help="print the shell line that runs Python on the device")
    sub.add_argument("--root", default="/data/local/tmp/k2c/py")
    sub.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            for key, path in fetch().items():
                print(f"{key}: {path.name} ({path.stat().st_size / 2**20:.1f} MiB, {DOWNLOADS[key].licence})")
        elif args.command == "build":
            print(build(args.abi))
        elif args.command == "bundle":
            out = args.out or HOME / "bundle" / args.abi
            sizes = bundle(args.abi, out, with_k2c=not args.no_k2c)
            print(json.dumps({name: f"{value / 2**20:.1f} MiB" for name, value in sizes.items()}, indent=2))
            print(out)
        elif args.command == "push":
            push(args.serial, HOME / "bundle" / args.abi, args.root)
        elif args.command == "line":
            print(run_line(args.root, " ".join(args.arguments)))
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
