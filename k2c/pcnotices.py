# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's NOTICES.txt: what its release file ships, under which licences.

    python -m k2c.pcnotices <package folder>      # write <package folder>/NOTICES.txt and print what it lists

``python -m k2c release`` writes it into the package folder before it zips the folder (Windows) or
packs it (Linux), so the file is at the archive's root beside the programs. A part is listed when
its files are in the package (``Part.markers``): what PyInstaller collected, the patch tool with its
own .NET runtime, and the patcher's parts. Versions come from the package itself where it says
them (a ``.dist-info`` folder, the patch tool's ``.deps.json``, a library's file name), else from the
pins of the packaging environment (``requirements.txt``, ``k2c.pcpatcher.PACKAGING_PINS``).

The licence of each part is recorded below with where it was read: the package's own metadata
(its ``.dist-info``, a NuGet package's ``.nuspec``) or this project's documents. Licence texts are
appended from the files the parts bring with them (the packaging environment's ``.dist-info``
folders, the packaging Python's ``LICENSE.txt``, the NuGet cache); a text that is not found is named
with the address where it can be read. The game, Unity's files and the tools the patcher fetches at
run time are not in the archive and are not listed here (the patcher shows their terms before it
fetches them).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

from . import layout

NAME = "NOTICES.txt"
WIDTH = 78
REQUIREMENTS = layout.ROOT / "requirements.txt"


@dataclass(frozen=True)
class Part:
    name: str
    #: SPDX expression, or the licence's own name where SPDX has none.
    licence: str
    home: str
    #: Globs under the package folder; the part is listed when one of them matches.
    markers: tuple[str, ...]
    #: Its Python distribution: version and licence files from its ``.dist-info``.
    dist: str = ""
    by: str = ""
    note: str = ""
    #: Where the licence was read (for maintainers; not written into the file).
    source: str = ""


PARTS: tuple[Part, ...] = (
    Part("PyInstaller bootloader", "GPL-2.0-or-later WITH Bootloader-exception", "https://pyinstaller.org",
         ("K2C_Patcher_cli.exe", "K2C_Patcher_gui.exe", "k2c-patcher", "k2c-patcher-gui"), dist="pyinstaller",
         by="the PyInstaller Development Team",
         note="The programs' starter. Its licence's exception allows it to start programs under any licence.",
         source="pyinstaller .dist-info (License: GPLv2-or-later with a special exception)"),
    Part("Python", "PSF-2.0", "https://www.python.org",
         ("_internal/python3*.dll", "_internal/libpython3*.so*"), by="the Python Software Foundation",
         note="With the libraries of its standard build (on Windows also OpenSSL, libffi, zlib, bzip2, "
              "liblzma, Zstandard and Microsoft's C runtime, the Microsoft Distributable Code), each under "
              "the licence Python's LICENSE.txt names for it.",
         source="k2c/patcherbundle.py LICENCES['python']; the packaging Python's LICENSE.txt"),
    Part("Tcl/Tk", "TCL", "https://www.tcl-lang.org",
         ("_internal/tcl86t.dll", "_internal/_tcl_data", "_internal/libtcl8*.so*"),
         by="the Regents of the University of California, Sun Microsystems and others",
         note="For the window (tkinter).", source="docs/patchers/pc-patcher.md (Linux x64: Tcl/Tk, TCL)"),
    Part("UnityPy", "MIT", "https://github.com/K0lb3/UnityPy", ("_internal/UnityPy",), dist="unitypy",
         by="K0lb3 and contributors", source="docs/decisions.md D10; .dist-info"),
    Part("python-lz4", "BSD-3-Clause", "https://github.com/python-lz4/python-lz4", ("_internal/lz4",), dist="lz4",
         by="the python-lz4 contributors", note="With the LZ4 library (BSD-2-Clause) by Yann Collet.",
         source="docs/patchers/phone-patcher-python.md"),
    Part("texture2ddecoder", "MIT", "https://github.com/K0lb3/texture2ddecoder", ("_internal/texture2ddecoder",),
         dist="texture2ddecoder", by="K0lb3", source="docs/patchers/phone-patcher-python.md"),
    Part("tpk_ar", "MIT", "https://github.com/K0lb3/tpk_ar", ("_internal/tpk_ar",), dist="tpk_ar", by="K0lb3",
         source="docs/patchers/phone-patcher-python.md"),
    Part("attrs", "MIT", "https://www.attrs.org", ("_internal/attr", "_internal/attrs"), dist="attrs",
         by="Hynek Schlawack and contributors", source="docs/patchers/phone-patcher-python.md"),
    Part("fsspec", "BSD-3-Clause", "https://github.com/fsspec/filesystem_spec", ("_internal/fsspec",), dist="fsspec",
         by="the fsspec contributors", source="docs/patchers/phone-patcher-python.md"),
    Part("archspec", "Apache-2.0 OR MIT", "https://github.com/archspec/archspec", ("_internal/archspec",),
         dist="archspec", by="the archspec contributors", source=".dist-info (License: Apache-2.0 OR MIT)"),
    Part("Brotli", "MIT", "https://github.com/google/brotli", ("_internal/_brotli*", "_internal/brotli.pyc"),
         dist="brotli", by="the Brotli authors (Google)", source=".dist-info (License: MIT)"),
    Part("etcpak", "MIT", "https://github.com/K0lb3/etcpak", ("_internal/etcpak*",), dist="etcpak", by="K0lb3",
         note="With the etcpak library by Bartosz Taudul.", source=".dist-info (License: MIT)"),
    Part("astc-encoder-py", "MIT", "https://github.com/K0lb3/astc-encoder-py", ("_internal/astc_encoder",),
         dist="astc_encoder_py", by="K0lb3",
         note="With Arm's astc-encoder (Apache-2.0), https://github.com/ARM-software/astc-encoder.",
         source="docs/patchers/phone-patcher-python.md (MIT with Apache-2.0 inside)"),
    Part("Pillow", "MIT-CMU", "https://python-pillow.org", ("_internal/PIL",), dist="pillow",
         by="Jeffrey A. Clark and contributors", source="docs/patchers/phone-patcher-python.md"),
    Part("cryptography", "Apache-2.0 OR BSD-3-Clause", "https://github.com/pyca/cryptography",
         ("_internal/cryptography",), dist="cryptography", by="the Python Cryptographic Authority",
         source=".dist-info (License-Expression)"),
    Part("cffi", "MIT-0", "https://github.com/python-cffi/cffi", ("_internal/_cffi_backend*",), dist="cffi",
         by="Armin Rigo, Maciej Fijalkowski", source=".dist-info (License-Expression)"),
    Part("psutil", "BSD-3-Clause", "https://github.com/giampaolo/psutil", ("_internal/psutil",), dist="psutil",
         by="Giampaolo Rodola", source=".dist-info (License: BSD-3-Clause)"),
    Part("packaging", "Apache-2.0 OR BSD-2-Clause", "https://github.com/pypa/packaging", ("_internal/packaging",),
         dist="packaging", by="Donald Stufft and contributors", source=".dist-info (License-Expression)"),
    Part("setuptools", "MIT", "https://github.com/pypa/setuptools", ("_internal/setuptools",), dist="setuptools",
         by="the Python Packaging Authority",
         note="With the packages it carries in setuptools/_vendor, each under its own licence.",
         source=".dist-info (License-Expression)"),
    Part(".NET runtime", "MIT", "https://github.com/dotnet/runtime",
         ("parts/phonepatch/coreclr.dll", "parts/phonepatch/libcoreclr.so"), by="the .NET Foundation and contributors",
         note="The patch tool's own runtime (published self-contained). Its third-party notices are "
              "THIRD-PARTY-NOTICES.TXT of the runtime, below when it was found.",
         source="k2c/pctools.py; the runtime pack's .nuspec (license expression MIT)"),
    Part("Mono.Cecil", "MIT", "https://github.com/jbevain/cecil", ("parts/phonepatch/Mono.Cecil.dll",),
         by="Jb Evain", note="In the patch tool.",
         source="docs/patchers/phone-patcher-tools.md; mono.cecil.nuspec (license expression MIT); the "
                "copyright line from the DLL's AssemblyCopyright (its package has no licence file)"),
)
#: Parts whose package carries no licence file but whose DLL names its copyright holder: the DLL,
#: under the package folder. Their text is then the MIT licence's, with that line in front.
DLL_COPYRIGHT = {"Mono.Cecil": "parts/phonepatch/Mono.Cecil.dll"}


def dll_copyright(path: Path) -> str:
    """The AssemblyCopyright of a .NET assembly ("Copyright (c) ..."), or "" when it names none.
    The attribute's value is a UTF-8 string in the assembly's blob heap."""
    data = Path(path).read_bytes()
    for match in re.finditer(rb"Copyright (?:\xc2\xa9|\(c\)) ?[ -~]+", data):
        return match.group().decode("utf-8").strip()
    return ""


def _matches(package: Path, part: Part) -> bool:
    return any(next(package.glob(marker), None) is not None for marker in part.markers)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _dist_info(folders: list[Path], dist: str) -> Path | None:
    for folder in folders:
        for info in sorted(folder.glob("*.dist-info")):
            if _norm(info.name[:-len(".dist-info")].rsplit("-", 1)[0]) == _norm(dist):
                return info
    return None


def requirement_pins(path: Path = REQUIREMENTS) -> dict[str, str]:
    """``name -> version`` of the ``==`` pins in requirements.txt and the packaging pins."""
    pins = {}
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    try:
        from .pcpatcher import PACKAGING_PINS
        lines += list(PACKAGING_PINS)
    except ImportError:                    # the frozen patcher has no reason to write this file
        pass
    for line in lines:
        match = re.match(r"\s*([A-Za-z0-9_.-]+)==([^\s;#]+)", line)
        if match:
            pins[_norm(match.group(1))] = match.group(2)
    return pins


def dotnet_versions(package: Path) -> dict[str, str]:
    """The patch tool's libraries from its ``.deps.json``: ``Mono.Cecil`` and the runtime pack."""
    found = {}
    for deps in package.glob("parts/phonepatch/*.deps.json"):
        libraries = json.loads(deps.read_text(encoding="utf-8")).get("libraries", {})
        for key in libraries:
            name, _, version = key.partition("/")
            if name == "Mono.Cecil":
                found["Mono.Cecil"] = version
            elif name.startswith("runtimepack.Microsoft.NETCore.App.Runtime."):
                found[".NET runtime"] = version
                found["rid"] = name.rsplit(".", 1)[-1]
    return found


def _library_version(package: Path, pattern: str, regex: str) -> str:
    for path in package.glob(pattern):
        match = re.search(regex, path.name)
        if match:
            return ".".join(match.groups())
    return ""


def collect(package: Path, site_packages: list[Path] | None = None) -> list[dict]:
    """The parts in ``package``, each with its version (empty when none is recorded)."""
    package = Path(package)
    folders = [package / "_internal", *(site_packages or [])]
    pins = requirement_pins()
    dotnet = dotnet_versions(package)
    listed = []
    for part in PARTS:
        if not _matches(package, part):
            continue
        version = ""
        if part.dist:
            info = _dist_info(folders, part.dist)
            version = info.name[:-len(".dist-info")].rsplit("-", 1)[1] if info else pins.get(_norm(part.dist), "")
        elif part.name == "Python":
            version = (_library_version(package, "_internal/python3*.dll", r"^python(3)(\d+)\.dll$")
                       or _library_version(package, "_internal/libpython3*.so*", r"^libpython(3)\.(\d+)"))
        elif part.name == "Tcl/Tk":
            version = (_library_version(package, "_internal/tcl8*.dll", r"^tcl(8)(\d)t?\.dll$")
                       or _library_version(package, "_internal/libtcl8*.so*", r"^libtcl(8)\.(\d)"))
        else:
            version = dotnet.get(part.name, "")
        listed.append({"part": part, "version": version})
    return listed


def _wrap(text: str, indent: str = "", hang: str | None = None) -> list[str]:
    return textwrap.wrap(text, WIDTH, initial_indent=indent, subsequent_indent=indent if hang is None else hang,
                         break_long_words=False, break_on_hyphens=False) or [""]


def licence_files(part: Part, version: str, site_packages: list[Path], python_home: Path | None,
                  nuget: Path | None, rid: str = "") -> list[Path]:
    """The licence texts a part brings with it, where they are on this computer."""
    files: list[Path] = []
    if part.dist:
        info = _dist_info(site_packages, part.dist)
        if info:
            files += sorted(path for path in info.rglob("*") if path.is_file()
                            and re.match(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", path.name, flags=re.I))
    if part.name == "Python" and python_home and (python_home / "LICENSE.txt").is_file():
        files.append(python_home / "LICENSE.txt")
    if part.name == ".NET runtime" and nuget and rid:
        pack = nuget / f"microsoft.netcore.app.runtime.{rid}" / version
        files += [pack / name for name in ("LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT") if (pack / name).is_file()]
    return files


def notices(package: Path, site_packages: list[Path] | None = None, python_home: Path | None = None,
            nuget: Path | None = None) -> tuple[str, dict]:
    """The text of NOTICES.txt for ``package`` and a report: what is listed, which texts were not found."""
    from . import notices as port_notices
    from .pcpatcher import PATCHER_VERSION
    package = Path(package)
    site_packages = [Path(folder) for folder in (site_packages or [])]
    inventory = port_notices.load()
    source = port_notices.source_location(inventory)
    rid = dotnet_versions(package).get("rid", "")
    listed = collect(package, site_packages)
    out = [f"K2C Port Patcher {PATCHER_VERSION}: licences and notices", "=" * 60, ""]
    out += _wrap("Unofficial. Not affiliated with Raw Fury or Fury Studios. Kingdom Two Crowns, its code and its "
                 "files are not part of this download; the patcher builds from the player's own copy.") + [""]
    out += _wrap("The patcher's own code (the k2c package in _internal/, the parts in parts/) is free software "
                 "under the GNU Affero General Public License, version 3 or later (AGPL-3.0-or-later). It comes "
                 "with no warranty.") + _wrap(f"Source code: {source}" if source else
                                               "Ask whoever gave you this patcher for its source code.") + [""]
    out += _wrap("Not in this download, fetched by the patcher when a build needs them, after it shows their "
                 "terms: Unity's files, Android's build tools, the Java runtime, FFmpeg, the Steam library's "
                 "jars.") + [""]
    out += ["Third-party software in this download", "-" * 38, ""]
    missing = []
    texts: list[tuple[str, Path]] = []
    generated: list[tuple[str, str, str]] = []            # (part, heading, text) made here, not read from a file
    for item in listed:
        part, version = item["part"], item["version"]
        line = f"- {part.name}{' ' + version if version else ''}. Licence: {part.licence}."
        if part.by:
            line += f" By {part.by}."
        out += _wrap(line + f" {part.home}", "", "  ")
        if part.note:
            out += _wrap(part.note, "  ")
        found = licence_files(part, version, site_packages, python_home, nuget, rid)
        python_licence = python_home / "LICENSE.txt" if python_home else None
        if found:
            texts += [(part.name, path) for path in found]
        elif part.name in DLL_COPYRIGHT and (package / DLL_COPYRIGHT[part.name]).is_file() \
                and dll_copyright(package / DLL_COPYRIGHT[part.name]) and part.licence == "MIT":
            line = dll_copyright(package / DLL_COPYRIGHT[part.name])
            mit = port_notices.load_patcher_texts()["texts"]["MIT"]["text"]
            generated.append((part.name, f"{DLL_COPYRIGHT[part.name].rsplit('/', 1)[-1]} (MIT)", f"{line}\n\n{mit}"))
            out += _wrap(f"{line} (the DLL's AssemblyCopyright). Licence text: below.", "  ")
        elif part.name == "Tcl/Tk" and python_licence and python_licence.is_file() \
                and "Regents of the University of" in python_licence.read_text(encoding="utf-8",
                                                                                         errors="replace"):
            out += _wrap("Licence text: in Python's LICENSE.txt, below.", "  ")
        else:
            missing.append(part.name)
            out += _wrap(f"Licence text: {part.home}", "  ")
    rtc = port_notices.components(inventory, "app")
    if next(package.glob("parts/lib/*/libk2c_rtc.so"), None) is not None:
        out += _wrap("- parts/lib/<abi>/libk2c_rtc.so, the port's direct-connection library (AGPL-3.0-or-later), "
                     "links: " + "; ".join(f"{c['name']} {c['version']} ({c['licence']})" for c in rtc)
                     + ". The game this patcher builds carries their licence texts (its Licences screen).", "", "  ")
    out.append("")
    for name, path in texts:
        heading = f"{name}: {path.name}"
        out += ["", "-" * WIDTH, heading, "-" * WIDTH, ""]
        out.append(path.read_text(encoding="utf-8", errors="replace").rstrip())
    for name, what, text in generated:
        out += ["", "-" * WIDTH, f"{name}: {what}", "-" * WIDTH, "", text]
    report = {"listed": [{"name": item["part"].name, "version": item["version"], "licence": item["part"].licence}
                         for item in listed],
              "texts": [f"{name}: {path}" for name, path in texts] + [f"{name}: {what}" for name, what, _ in generated],
              "texts_missing": missing}
    return "\n".join(out).rstrip() + "\n", report


def packaging_sources() -> dict:
    """Where the packaging environment keeps what the package was made from, as far as it exists here:
    its site-packages, the Python it was made from (its LICENSE.txt) and the NuGet cache."""
    from .pcpatcher import packaging_root
    root = packaging_root()
    site_packages = [path for path in (root / "package-venv" / "Lib" / "site-packages",
                                       *sorted((root / "package-env").glob("lib/python3*/site-packages")))
                     if path.is_dir()]
    python_home = None
    config = root / "package-venv" / "pyvenv.cfg"
    if config.is_file():
        match = re.search(r"^home\s*=\s*(.+)$", config.read_text(encoding="utf-8"), flags=re.M)
        python_home = Path(match.group(1).strip()) if match else None
    elif (root / "package-env").is_dir():
        python_home = root / "package-env"
    if python_home is None:
        python_home = Path(sys.base_prefix)
    nuget = Path(os.environ.get("NUGET_PACKAGES") or Path.home() / ".nuget" / "packages")
    return {"site_packages": site_packages, "python_home": python_home, "nuget": nuget if nuget.is_dir() else None}


def write(package: Path, **sources) -> dict:
    """Write ``package``/NOTICES.txt (from the packaging environment unless ``sources`` say otherwise)."""
    sources = sources or packaging_sources()
    text, report = notices(Path(package), **sources)
    (Path(package) / NAME).write_text(text, encoding="utf-8", newline="\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.pcnotices", description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path, help="the PC patcher's package folder")
    args = parser.parse_args(argv)
    if not args.package.is_dir():
        print(f"error: {args.package} is not a folder", file=sys.stderr)
        return 1
    print(json.dumps(write(args.package), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
