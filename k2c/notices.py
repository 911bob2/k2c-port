# SPDX-License-Identifier: AGPL-3.0-or-later
"""Licences and notices of the third-party software in what players receive.

    python -m k2c.notices                 # print the APK's notices file (built with the direct path's library)
    python -m k2c.notices --no-rtc        # ... for an APK without it
    python -m k2c.notices --patcher       # print the phone patcher's notices (its NOTICES-patcher.txt)
    python -m k2c.notices --collect-patcher   # read the patcher libraries' texts from the Gradle cache

The one list is ``apps/site/design/licences.json``: the site's public licences page shows it
(``apps/site/licences.html``, written out and compared with the list by tests), the server's image collects the licence files of the Go modules it
links (``services/relay/Dockerfile``), and the APK carries two files that the app's Licences screen
(``LicencesActivity``, from the saves screen) shows one after the other:

* ``assets/licenses/NOTICES.txt`` (here): the port's own licence (AGPL-3.0-or-later, in full),
  where its source is (the build's ``--source-url``, else ``project.source`` of the list; when
  neither is set, the file says how to ask), what the notices do not cover, and the third-party
  software in this APK as the list names it;
* ``assets/licenses/libk2c_rtc-NOTICES.txt`` (``rtc.notices()``), only with the direct path's
  library: the licence texts of what it links in, read at build time from the pinned sources.

The phone patcher's ``app/src/main/assets/NOTICES-patcher.txt`` is written from the list's
``patcher`` group (``patcher_notices``, ``--patcher``): the libraries of the app's own code
(AndroidX, Jetpack Compose, kotlinx, the Steam library and what it needs), each with the copyright
lines its own files state, the notices its NOTICE files carry, and the full text of every licence
once. The app's build leaves the libraries' own licence files out of the APK, so this file is where
the APK carries them. The texts and lines are read from the libraries themselves by
``--collect-patcher`` (``collect_patcher``: the jars, ``.aar`` files and POMs in Gradle's cache,
the versions the build pins) and kept in ``apps/site/design/patcher-licences.json``; a licence no
library carries the text of (BSD-2-Clause, 0BSD) is taken from the SPDX License List, kept in
``apps/site/design/licence-texts/``. A library whose files state no copyright line is marked as
such, never given one made up. The PC patcher's zip carries its own ``NOTICES.txt``
(``k2c/pcnotices.py``).

``tests/unit/test_notices.py`` checks the list against ``k2c/rtc.py``, the modules the server
links, ``k2c/sitefonts.py``, the patcher's Gradle build and ``steam-libs.json``, checks a
synthetic APK's notices, and that ``NOTICES-patcher.txt`` is what ``--patcher`` writes.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import struct
import sys
import textwrap
import zipfile
from pathlib import Path

from . import layout
from .androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = layout.SITE / "design" / "licences.json"
#: The port's own licence (AGPL-3.0-or-later), carried in full.
OWN_LICENCE = ROOT / "LICENSE"
#: Where the APK carries this file; port/android-shell/java/org/k2c/port/LicencesActivity.java reads it.
ASSET = "assets/licenses/NOTICES.txt"
#: The phone patcher's notices, shown on its About screen with the tool bundle's (``--patcher`` writes it).
PATCHER_NOTICES = layout.ROOT / "apps" / "android-patcher" / "app" / "src" / "main" / "assets" / "NOTICES-patcher.txt"
#: Licence texts, copyright lines and NOTICE files of the patcher's libraries (``--collect-patcher``).
PATCHER_TEXTS = layout.SITE / "design" / "patcher-licences.json"
#: Licence texts that no library carries, by SPDX id (from the SPDX License List, without its
#: template copyright line: each library's own line is given with the library).
TEXT_DIR = layout.SITE / "design" / "licence-texts"
#: Where Gradle keeps the modules it downloaded (the patcher's build pins every one).
GRADLE_CACHE = Path.home() / ".gradle" / "caches" / "modules-2" / "files-2.1"
#: The part of the APK that exists only when the direct path's library is in it.
RTC_PART = "libk2c_rtc.so"
WIDTH = 78


def load(path: Path = INVENTORY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def components(inventory: dict, group: str, rtc: bool = True) -> list[dict]:
    """The components of one group; for the app, those of libk2c_rtc.so only when it is in the APK."""
    return [c for c in inventory["components"]
            if c["group"] == group and (rtc or RTC_PART not in c.get("part", ""))]


def source_location(inventory: dict, override: str | None = None) -> str:
    """Where the port's source can be had: ``override`` (the build's --source-url) when given, else
    the list's ``project.source``. Empty when none is set; then the notices say how to ask."""
    value = (inventory["project"].get("source", "") if override is None else override).strip()
    if value and not re.fullmatch(r"https://[^\s\"'<>]+", value):
        raise ToolError(f"the source location must be an https:// address or empty, not {value!r}")
    return value


_COPYRIGHT = re.compile(r"\bcopyright\b\s*(?:\(c\)|©)", re.I)


def copyright_lines(folder: Path) -> list[str]:
    """The distinct copyright notices in the C sources and headers under ``folder``, each with its
    holder (taken from the next line when the line itself has only years). For BSD-licensed code
    whose licence file names fewer holders than its source files do (usrsctp)."""
    found: dict[str, None] = {}
    for path in sorted(folder.rglob("*")):
        if path.suffix not in (".c", ".h") or not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines):
            if not _COPYRIGHT.search(line):
                continue
            text = re.sub(r"^[\s/*#-]+", "", line).strip()
            if not text.lower().startswith("copyright"):
                continue        # a sentence that mentions copyright, not a notice
            holder = _COPYRIGHT.split(text, maxsplit=1)[-1]
            if not re.search(r"[A-Za-z]{2}", re.sub(r"all rights reserved", "", holder, flags=re.I)) \
                    and index + 1 < len(lines):
                text += " " + re.sub(r"^[\s/*#-]+", "", lines[index + 1]).strip()
            found[" ".join(text.split())] = None
    return list(found)


def _wrap(text: str, indent: str = "", hang: str | None = None) -> list[str]:
    return textwrap.wrap(text, WIDTH, initial_indent=indent, subsequent_indent=indent if hang is None else hang,
                         break_long_words=False, break_on_hyphens=False) or [""]


def _heading(text: str, rule: str = "=") -> list[str]:
    return [text, rule * len(text)]


def apk_notices(rtc: bool, source: str | None = None, inventory: dict | None = None) -> bytes:
    """The APK's NOTICES.txt. ``rtc``: whether libk2c_rtc.so is in the APK (its licence texts are
    then in rtc.NOTICES_ASSET beside this file). Raises ToolError for a bad source address or a
    missing licence file of the port."""
    from . import rtc as rtc_module
    inventory = inventory or load()
    project = inventory["project"]
    where = source_location(inventory, source)
    licences = inventory["licences"]
    parts = components(inventory, "app", rtc)
    if not OWN_LICENCE.is_file():
        raise ToolError(f"the port's own licence is missing: {OWN_LICENCE}")

    out = _heading(f"{project['name']}: licences and notices") + [""]
    out += _wrap("Unofficial port of Kingdom Two Crowns. Not affiliated with Raw Fury or Fury Studios.") + [""]
    out += _heading("This port", "-") + [""]
    out += _wrap("The port's own code in this app (its screens in classes.dex, the mod compiled into "
                 "lib/<abi>/libil2cpp.so and, when present, the shim in lib/<abi>/libk2c_rtc.so) is free "
                 "software: you can redistribute it and/or modify it under the terms of the GNU Affero General "
                 "Public License as published by the Free Software Foundation, either version 3 of the License, "
                 "or (at your option) any later version. It comes with no warranty. The licence is at the end of "
                 "this file.") + [""]
    if where:
        out += _wrap(f"Source code of the port: {where}") + [""]
    else:
        out += _wrap("No address for the port's source code is set in this build. Ask the person who gave you "
                     "this app for the complete source code of this version: under the licence above, whoever "
                     "conveys the app must provide it.") + [""]
    out += _wrap("Not covered here: Unity's player (lib/<abi>/libmain.so, lib/<abi>/libunity.so, Unity's Java "
                 "classes and the IL2CPP runtime in lib/<abi>/libil2cpp.so) and the game's own code and data. They "
                 "come from the copy of Kingdom Two Crowns and the Unity installation this app was built from; "
                 "they are not the port's to licence.") + [""]
    out += _heading("Third-party software in this app", "-") + [""]
    if not parts:
        out += _wrap("None: this build does not carry the direct path's library (lib/<abi>/libk2c_rtc.so).") + [""]
    for component in parts:
        line = f"- {component['name']}, {component['version']}"
        if component.get("commit"):
            line += f" (commit {component['commit']})"
        line += (f", in {component['part']}. {licences[component['licence']]['name']} ({component['licence']}). "
                 f"By {component['by']}. Source: {component['home']}")
        out += _wrap(line, "", "  ")
        if component.get("includes"):
            out += _wrap(f"Includes {component['includes']}.", "  ")
        if component.get("note"):
            out += _wrap(component["note"], "  ")
        out.append("")
    if parts:
        out += _wrap(f"Their licence texts and copyright notices are in {rtc_module.NOTICES_ASSET}, shown after "
                     "this file. The source code of the projects under the Mozilla Public License 2.0 is "
                     "available, unchanged, at the addresses and commits above.") + [""]
    out += ["", "-" * WIDTH, f"{project['name']}: {OWN_LICENCE.name} ({project['licence']})", "-" * WIDTH, "",
            OWN_LICENCE.read_text(encoding="utf-8").rstrip()]
    return ("\n".join(out).rstrip() + "\n").encode("utf-8")


# -- the patcher's libraries: their own licence texts and copyright lines --------------------------

def _archive_entries(path: Path):
    """(name, bytes) of every file in a jar or an .aar, with the classes.jar inside an .aar opened too."""
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            data = archive.read(info)
            if path.suffix == ".aar" and info.filename == "classes.jar":
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    for entry in inner.infolist():
                        if not entry.is_dir():
                            yield entry.filename, inner.read(entry)
            else:
                yield info.filename, data


#: Bytecode lengths (opcode and operands) of what a class that builds a string constant runs.
_OPCODE_SIZES = {0x12: 2, 0x13: 3, 0x59: 1, 0xB1: 1, 0xB2: 3, 0xB3: 3, 0xB6: 3, 0xB7: 3, 0xB8: 3, 0xBB: 3,
                 0x2A: 1, 0x2B: 1, 0x4B: 1, 0x4C: 1, 0x57: 1}


def class_text(data: bytes) -> str:
    """The text a class's static initialiser puts together from string constants, as
    ``org/bouncycastle/LICENSE`` builds its licence: the constants in the order the code loads
    them (``ldc``), with a line break for every call of a method named ``lineSeparator``."""
    count, = struct.unpack_from(">H", data, 8)
    pool: dict[int, tuple] = {}
    at, index = 10, 1
    sizes = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}
    while index < count:
        tag = data[at]
        if tag == 1:
            length, = struct.unpack_from(">H", data, at + 1)
            pool[index] = (1, data[at + 3:at + 3 + length].decode("utf-8"))
            at += 3 + length
        else:
            pool[index] = (tag, data[at + 1:at + 1 + sizes[tag]])
            at += 1 + sizes[tag]
        index += 2 if tag in (5, 6) else 1

    def utf8(number: int) -> str:
        return pool[number][1]

    def ref(number: int) -> str:                    # the name of a method a Methodref names
        name_and_type, = struct.unpack_from(">H", pool[number][1], 2)
        return utf8(struct.unpack_from(">H", pool[name_and_type][1], 0)[0])

    access, this, parent, interfaces = struct.unpack_from(">HHHH", data, at)
    at += 8 + 2 * interfaces
    for _ in range(2):                              # fields, then methods
        members, = struct.unpack_from(">H", data, at)
        at += 2
        for _ in range(members):
            _, name, _, attributes = struct.unpack_from(">HHHH", data, at)
            at += 8
            for _ in range(attributes):
                kind, length = struct.unpack_from(">HI", data, at)
                body = data[at + 6:at + 6 + length]
                at += 6 + length
                if utf8(name) != "<clinit>" or utf8(kind) != "Code":
                    continue
                code_length, = struct.unpack_from(">I", body, 4)
                code, out, pc = body[8:8 + code_length], [], 0
                while pc < len(code):
                    opcode = code[pc]
                    if opcode not in _OPCODE_SIZES:
                        raise ToolError(f"an opcode 0x{opcode:02x} this reader does not follow")
                    if opcode in (0x12, 0x13):
                        number = code[pc + 1] if opcode == 0x12 else struct.unpack_from(">H", code, pc + 1)[0]
                        if pool[number][0] == 8:
                            out.append(utf8(struct.unpack_from(">H", pool[number][1])[0]))
                    elif opcode == 0xB8 and ref(struct.unpack_from(">H", code, pc + 1)[0]) == "lineSeparator":
                        out.append("\n")
                    pc += _OPCODE_SIZES[opcode]
                return "".join(out)
    raise ToolError("the class has no static initialiser")


def _module_files(module: str, cache: Path) -> list[Path]:
    group, name, version = module.split(":")
    return sorted(path for path in (cache / group / name / version).glob("*/*")
                  if path.suffix in (".pom", ".jar", ".aar")
                  and not path.name.endswith(("-sources.jar", "-javadoc.jar")))


_LICENCE_FILE = re.compile(r"^META-INF/(?:.*/)?LICEN[CS]E(?:\.txt|\.md)?$", re.I)
_NOTICE_FILE = re.compile(r"^META-INF/(?:.*/)?NOTICE(?:\.txt|\.md)?$", re.I)
_APACHE = ("Apache License", "Version 2.0, January 2004")
_MIT_START = re.compile(r"Permission\s+is\s+hereby\s+granted,\s+free\s+of\s+charge")


def _clean(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip("\n").split("\n"))


def _copyright_lines(text: str) -> list[str]:
    """Lines that are a copyright notice: "Copyright", maybe "(c)" or "\u00a9", then a year."""
    return [" ".join(line.split()) for line in text.splitlines()
            if re.match(r"\s*Copyright\s+(?:\(c\)\s*|\u00a9\s*)?\d{4}", line, flags=re.I)]


def _proto_header(text: str) -> tuple[list[str], str]:
    """The copyright lines and the licence text in the comment at the head of a .proto file."""
    head = []
    for line in text.splitlines():
        if not line.startswith("//"):
            break
        head.append(line[3:] if line.startswith("// ") else line[2:])
    lines = _copyright_lines("\n".join(head))
    start = next((i for i, line in enumerate(head) if line.startswith("Redistribution and use")), None)
    return lines, _clean("\n".join(head[start:])) if start is not None else ""


#: Copyright lines of libraries whose own files in Gradle's cache state none, where the licence makes
#: the line a condition (MIT, BSD): copied verbatim from the project's LICENSE file, read 2026-12-10.
UPSTREAM_COPYRIGHT: dict[str, tuple[list[str], str]] = {
    "JavaSteam": (["Copyright (c) 2018 Long Tran"],
                  "upstream LICENSE: https://github.com/Longi94/JavaSteam/blob/master/LICENSE"),
    "zstd-jni": (["Copyright (c) 2015-present, Luben Karavelov/ All rights reserved.",
                  "Copyright (c) Meta Platforms, Inc. and affiliates. All rights reserved."],
                 "upstream LICENSE files: https://github.com/luben/zstd-jni/blob/master/LICENSE and, for zstd, "
                 "which zstd-jni's native library includes (BSD License), "
                 "https://github.com/facebook/zstd/blob/dev/LICENSE"),
}


def collect_patcher(inventory: dict | None = None, cache: Path = GRADLE_CACHE) -> dict:
    """What the patcher's libraries say of themselves, read from their files in Gradle's cache:
    the licence texts (one per licence, where a library carries it), each library's copyright
    lines and NOTICE files, and the Bouncy Castle Licence as bcprov states it. Raises ToolError
    when a pinned module is not in the cache or a licence has no text."""
    inventory = inventory or load()
    texts: dict[str, dict] = {}
    out_components: dict[str, dict] = {}

    def keep(licence: str, text: str, where: str) -> None:
        if licence not in texts:
            texts[licence] = {"from": where, "text": text}

    for component in components(inventory, "patcher"):
        found = {"copyright": [], "from": [], "notices": []}
        for module in component["modules"]:
            files = _module_files(module, cache)
            if not files:
                raise ToolError(f"{module} is not in Gradle's cache ({cache}): build the patcher app once")
            for path in files:
                where = f"{module}: {path.name}"
                if path.suffix == ".pom":
                    pom = path.read_text(encoding="utf-8", errors="replace")
                    for match in re.finditer(r"SPDX-FileCopyrightText:\s*(.+?)\s*(?:-->|$)", pom, flags=re.M):
                        found["copyright"].append(f"Copyright {match.group(1)}")
                        found["from"].append(f"{where} (SPDX-FileCopyrightText)")
                    continue
                for name, data in _archive_entries(path):
                    if name == "org/bouncycastle/LICENSE.class":
                        text = _clean(class_text(data))
                        found["licence_text"] = {"name": "Bouncy Castle Licence", "from": f"{where} {name}",
                                                 "text": text}
                        found["copyright"] += _copyright_lines(text)
                        found["from"].append(f"{where} {name}")
                    elif _LICENCE_FILE.match(name):
                        text = _clean(data.decode("utf-8", errors="replace"))
                        if all(mark in text for mark in _APACHE):
                            keep("Apache-2.0", text, f"{where} {name}")
                        elif _MIT_START.search(text):
                            start = _MIT_START.search(text).start()
                            found["copyright"] += _copyright_lines(text[:start])
                            found["from"].append(f"{where} {name}")
                            keep("MIT", _clean(text[start:]), f"{where} {name} (after its copyright line)")
                    elif _NOTICE_FILE.match(name):
                        text = _clean(data.decode("utf-8", errors="replace"))
                        if text not in [notice["text"] for notice in found["notices"]]:
                            found["notices"].append({"from": f"{where} {name}", "text": text})
                        found["copyright"] += _copyright_lines(text)
                        found["from"].append(f"{where} {name}")
                    elif name.endswith(".proto"):
                        lines, text = _proto_header(data.decode("utf-8", errors="replace"))
                        if lines:
                            found["copyright"] += lines
                            found["from"].append(f"{where} {name}")
                        if text and component["licence"] == "BSD-3-Clause":
                            keep("BSD-3-Clause", text, f"{where} {name} (its header)")
                    elif name == "META-INF/MANIFEST.MF":
                        match = re.search(r"^Bundle-Copyright:\s*(.+)$", data.decode("utf-8", errors="replace"), re.M)
                        if match:
                            found["copyright"].append(f"Copyright {match.group(1).strip()}")
                            found["from"].append(f"{where} {name} (Bundle-Copyright)")
        if not found["copyright"] and component["name"] in UPSTREAM_COPYRIGHT:
            lines, where = UPSTREAM_COPYRIGHT[component["name"]]
            found["copyright"] += lines
            found["from"].append(where)
        found["copyright"] = list(dict.fromkeys(found["copyright"]))
        found["from"] = sorted(set(found["from"]))
        out_components[component["name"]] = {key: value for key, value in found.items() if value}
    for licence in sorted({component["licence"] for component in components(inventory, "patcher")}):
        spdx = TEXT_DIR / f"{licence}.txt"
        if licence not in texts and spdx.is_file():
            texts[licence] = {"from": f"SPDX License List ({spdx.relative_to(layout.ROOT).as_posix()}): no library "
                                      "of the patcher carries this text",
                              "text": _clean(spdx.read_text(encoding="utf-8"))}
        if licence not in texts:
            raise ToolError(f"no text of {licence} was found: add it to {TEXT_DIR}")
    return {"about": "Written by python -m k2c.notices --collect-patcher from the patcher's libraries in Gradle's "
                     "cache (the versions apps/android-patcher pins); read by k2c/notices.py for NOTICES-patcher.txt.",
            "texts": dict(sorted(texts.items())), "components": out_components}


def load_patcher_texts(path: Path = PATCHER_TEXTS) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def patcher_notices(inventory: dict | None = None, texts: dict | None = None) -> str:
    """The phone patcher's NOTICES-patcher.txt: its licence, the credit, the third-party libraries
    in the app's code (the list's ``patcher`` group) with their copyright lines, their NOTICE
    files, and the full text of every licence they are under (``texts``: :func:`collect_patcher`'s
    result, default the kept one)."""
    inventory = inventory or load()
    texts = texts or load_patcher_texts()
    licences = inventory["licences"]
    out = ["K2C Port Patcher", ""]
    out += _wrap("Free software under the GNU Affero General Public License, version 3 or later.")
    where = source_location(inventory)
    if where:
        out += _wrap(f"Source code: {where}")
    out.append("")
    out += _wrap("Inspired by the Morphe manager (https://morphe.software). The way this app works and feels "
                 "follows theirs, rebuilt in this app's own code. No code of theirs is included. Should a file "
                 "ever be adapted from theirs, that file keeps their licence and notice and is marked as modified.")
    out.append("")
    out += _heading("Third-party libraries in this app", "-") + [""]
    out += _wrap("Compiled into the app's code (classes.dex) unchanged, each under its own licence. The build "
                 "tools the app carries are listed in their own notices below.") + [""]
    out += _wrap("Each library is listed with the copyright lines its own files (its jar or .aar, its POM) "
                 "state. Where they state none, that is said; no line is supplied for them. The full licence "
                 "texts and the libraries' NOTICE files follow the list.") + [""]
    parts = components(inventory, "patcher")
    own = texts["components"]
    for component in parts:
        line = (f"- {component['name']}, {component['version']}. {licences[component['licence']]['name']} "
                f"({component['licence']}). By {component['by'].rstrip('.')}. {component['home']}")
        out += _wrap(line, "", "  ")
        if component.get("part"):
            out += _wrap(f"Also in {component['part']}.", "  ")
        if component.get("note"):
            out += _wrap(component["note"], "  ")
        lines = own.get(component["name"], {}).get("copyright", [])
        for copyright_line in lines:
            out += _wrap(copyright_line, "  ", "    ")
        if not lines:
            out += _wrap("Copyright: no copyright line is stated in the library's own files (unverified).", "  ")
    notices = [(component["name"], notice) for component in parts
               for notice in own.get(component["name"], {}).get("notices", [])]
    if notices:
        out += ["", ""] + _heading("NOTICE files of the libraries", "-")
        for name, notice in notices:
            out += ["", f"{name} ({notice['from']}):", "", notice["text"]]
    out += ["", ""] + _heading("Licence texts", "-") + [""]
    out += _wrap("Each licence once, in full. The copyright lines of the libraries under it are in the list "
                 "above; for the libraries under the MIT, BSD and 0BSD licences they belong in front of the text.")
    for licence in sorted({component["licence"] for component in parts}, key=lambda key: licences[key]["name"]):
        users = [component["name"] for component in parts if component["licence"] == licence]
        title = f"{licences[licence]['name']} ({licence})"
        out += ["", "=" * WIDTH, title, "=" * WIDTH, ""]
        out += _wrap("For: " + ", ".join(users) + ".") + [""]
        out.append(texts["texts"][licence]["text"])
    for component in parts:
        special = own.get(component["name"], {}).get("licence_text")
        if special:
            title = f"{special['name']}, as {component['name']} states it"
            out += ["", "=" * WIDTH, title, "=" * WIDTH, "", special["text"]]
    return "\n".join(out).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.notices", description=__doc__.splitlines()[0])
    parser.add_argument("--no-rtc", action="store_true", help="for an APK without libk2c_rtc.so")
    parser.add_argument("--source-url", help="where the port's source is (default: the list's project.source)")
    parser.add_argument("--patcher", action="store_true", help="the phone patcher's NOTICES-patcher.txt instead")
    parser.add_argument("--collect-patcher", action="store_true",
                        help=f"read the patcher libraries' texts from Gradle's cache into {PATCHER_TEXTS.name}")
    args = parser.parse_args(argv)
    if args.collect_patcher:
        try:
            collected = collect_patcher()
        except ToolError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        PATCHER_TEXTS.write_text(json.dumps(collected, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                                 newline="\n")
        print(f"wrote {PATCHER_TEXTS}")
        return 0
    if args.patcher:
        sys.stdout.buffer.write(patcher_notices().encode("utf-8"))
        return 0
    try:
        sys.stdout.buffer.write(apk_notices(rtc=not args.no_rtc, source=args.source_url))
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
