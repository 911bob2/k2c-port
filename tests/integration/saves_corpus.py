# SPDX-License-Identifier: AGPL-3.0-or-later
"""Crafted save files and archives that every reader of the format must judge alike.

There are three readers: ``k2c/saves.py``, the Android app's ``SaveArchive.java`` and the
browser page's ``k2c-archive.js``. Each is tested against the Python one on what this module
writes (``test_saves_java.py``, ``tests/unit/test_web_archive_js.py``).
"""
import gzip
import hashlib
import json
import struct
import zipfile
from pathlib import Path

from k2c import saves

#: The save-file bodies a reader accepts (with or without gzip around them).
ACCEPTED_BODIES = {"plain", "no-version", "negative-version", "version-in-nested-object-only", "whitespace",
                   "escapes", "unicode", "empty-object", "depth-at-limit"}
#: The archives a reader accepts.
ACCEPTED_ARCHIVES = {"good", "good-with-island", "good-stored"}


def global_save(version: int = 16, marker: str = "") -> bytes:
    body = {"serializedSaveDataVersion": version, "campaigns": [{"name": "Ünïcode \"quoted\" \\ back\nslash"}],
            "marker": marker, "numbers": [0, -1, 1.5e3, 12345678901234567890], "nested": {"a": [True, False, None]}}
    return gzip.compress(json.dumps(body).encode("utf-8"))


def manifest(files: dict[str, bytes], **changes) -> bytes:
    content = {"format": 1, "files": [{"name": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                                      for name, raw in files.items()]}
    content.update(changes)
    return json.dumps(content).encode()


def bodies() -> dict[str, bytes]:
    deep = saves.MAX_JSON_DEPTH
    return {
        "plain": b'{"serializedSaveDataVersion": 16, "campaigns": []}',
        "no-version": b'{"campaigns": []}',
        "negative-version": b'{"serializedSaveDataVersion": -3}',
        "version-in-nested-object-only": b'{"a": {"serializedSaveDataVersion": 99}}',
        "whitespace": b' \n\t{ "a" : [ 1 , 2.5 , -0 , 1e9 , 1E-9 , true , false , null , "x" ] } \r\n',
        "escapes": b'{"a": "\\" \\\\ \\/ \\b \\f \\n \\r \\t \\u00e9 \\ud83d\\ude00"}',
        "unicode": '{"é": "日本語 😀"}'.encode("utf-8"),
        "empty-object": b"{}",
        "depth-at-limit": b'{"a":' + b"[" * (deep - 1) + b"]" * (deep - 1) + b"}",
        "depth-over-limit": b'{"a":' + b"[" * deep + b"]" * deep + b"}",
        "depth-far-over": b'{"a":' * 50000 + b"1" + b"}" * 50000,
        "too-new": b'{"serializedSaveDataVersion": 17}',
        "version-float": b'{"serializedSaveDataVersion": 1.0}',
        "version-exponent": b'{"serializedSaveDataVersion": 1e0}',
        "version-string": b'{"serializedSaveDataVersion": "1"}',
        "version-bool": b'{"serializedSaveDataVersion": true}',
        "version-null": b'{"serializedSaveDataVersion": null}',
        "version-huge": b'{"serializedSaveDataVersion": 123456789012345678901234567890}',
        "version-twice": b'{"serializedSaveDataVersion": 1, "serializedSaveDataVersion": 2}',
        "nan": b'{"a": NaN}',
        "infinity": b'{"a": Infinity}',
        "minus-infinity": b'{"a": -Infinity}',
        "plus-number": b'{"a": +1}',
        "leading-zero": b'{"a": 01}',
        "bare-fraction": b'{"a": .5}',
        "trailing-dot": b'{"a": 1.}',
        "hex-number": b'{"a": 0x10}',
        "raw-tab-in-string": b'{"a": "x\ty"}',
        "raw-newline-in-string": b'{"a": "x\ny"}',
        "bad-unicode-escape": b'{"a": "\\u+041"}',
        "short-unicode-escape": b'{"a": "\\u12"}',
        "bad-escape": b'{"a": "\\q"}',
        "single-quotes": b"{'a': 1}",
        "trailing-comma": b'{"a": 1,}',
        "trailing-comma-array": b'{"a": [1,]}',
        "missing-colon": b'{"a" 1}',
        "unquoted-name": b'{a: 1}',
        "text-after": b'{"a": 1} x',
        "two-objects": b'{"a": 1}{"b": 2}',
        "comment": b'{"a": 1 /* c */}',
        "bom": b'\xef\xbb\xbf{"a": 1}',
        "invalid-utf8": b'{"a": "\xff\xfe"}',
        "overlong-utf8": b'{"a": "\xc0\xaf"}',
        "array": b"[1, 2]",
        "string": b'"text"',
        "number": b"1",
        "empty": b"",
        "unterminated": b'{"a": "x',
        "unclosed": b'{"a": [1, 2',
    }


def write_bodies(folder: Path) -> None:
    """Each body twice, gzip-compressed as ``<name>`` and bare as ``<name>.plain``, plus two broken gzip files."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in bodies().items():
        (folder / name).write_bytes(gzip.compress(body))
        (folder / (name + ".plain")).write_bytes(body)
    (folder / "truncated-gzip").write_bytes(gzip.compress(b'{"a": 1}' * 100)[:-12])
    (folder / "gzip-with-garbage").write_bytes(b"\x1f\x8b" + b"\x00" * 30)


def write_archives(folder: Path) -> None:
    """One archive file per case, named ``<case>.k2csave``."""
    folder.mkdir(parents=True, exist_ok=True)
    good = {"global-v35": global_save()}
    packed = {f"Release/{name}": raw for name, raw in good.items()}

    def write(name: str, entries: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> Path:
        path = folder / (name + saves.EXTENSION)
        with zipfile.ZipFile(path, "w", method) as archive:
            for entry, raw in entries.items():
                archive.writestr(entry, raw)
        return path

    def write_raw_names(name: str, stored: list[tuple[str, bytes]]) -> None:
        with zipfile.ZipFile(folder / (name + saves.EXTENSION), "w") as archive:
            for entry, raw in stored:
                info = zipfile.ZipInfo("placeholder")
                info.filename = info.orig_filename = entry
                archive.writestr(info, raw)

    write("good", {saves.MANIFEST: manifest(good), **packed})
    write("good-with-island", {saves.MANIFEST: manifest({**good, "island-v35-c0-l1": gzip.compress(b"{}")}),
                               **packed, "Release/island-v35-c0-l1": gzip.compress(b"{}")})
    write("good-stored", {saves.MANIFEST: manifest(good), **packed}, zipfile.ZIP_STORED)
    write("no-manifest", packed)
    write("empty-zip", {})
    write("format-2", {saves.MANIFEST: manifest(good, format=2), **packed})
    write("format-float", {saves.MANIFEST: manifest(good).replace(b'"format": 1', b'"format": 1.0'), **packed})
    write("format-true", {saves.MANIFEST: manifest(good).replace(b'"format": 1', b'"format": true'), **packed})
    write("format-string", {saves.MANIFEST: manifest(good).replace(b'"format": 1', b'"format": "1"'), **packed})
    write("manifest-array", {saves.MANIFEST: b"[]", **packed})
    write("manifest-nan", {saves.MANIFEST: manifest(good).replace(b'"format": 1', b'"format": 1, "x": NaN'), **packed})
    write("manifest-deep", {saves.MANIFEST: b'{"format": 1, "x": ' + b"[" * 20000 + b"]" * 20000 + b', "files": []}', **packed})
    write("manifest-too-big", {saves.MANIFEST: manifest(good, pad="x" * (saves.MAX_MANIFEST_BYTES + 1)), **packed})
    write("files-empty", {saves.MANIFEST: manifest({}), **packed})
    write("extra-entry", {saves.MANIFEST: manifest(good), **packed, "Release/extra": b"x"})
    write("missing-entry", {saves.MANIFEST: manifest(good)})
    write("wrong-checksum", {saves.MANIFEST: manifest(good), "Release/global-v35": global_save(marker="other")})
    for index, name in enumerate(("demo-global-v35", "global-v34", "global-v035", "island-v35-c0-l1")):
        raw = global_save()
        write(f"not-loaded-{index}", {saves.MANIFEST: manifest({name: raw}), f"Release/{name}": raw})
    for index, name in enumerate(("../global-v35", "sub/global-v35", "classes.dex", "global-v35.bak", "GLOBAL-V35")):
        raw = global_save()
        write(f"foreign-name-{index}", {saves.MANIFEST: manifest({name: raw}), f"Release/{name}": raw})
    too_new = {"global-v35": global_save(version=17)}
    write("too-new", {saves.MANIFEST: manifest(too_new), "Release/global-v35": too_new["global-v35"]})
    not_json = {"global-v35": gzip.compress(b'{"a": NaN}')}
    write("save-not-json", {saves.MANIFEST: manifest(not_json), "Release/global-v35": not_json["global-v35"]})
    write("declared-too-large", {saves.MANIFEST: manifest(good),
                                 "Release/global-v35": b"\0" * (saves.MAX_FILE_BYTES + 1)})
    many = {f"island-v35-c{i}-l0": gzip.compress(b"{}") for i in range(saves.MAX_FILES + 1)}
    many["global-v35"] = global_save()
    write("too-many", {saves.MANIFEST: manifest(many), **{f"Release/{n}": r for n, r in many.items()}})
    write("bzip2", {saves.MANIFEST: manifest(good), **packed}, zipfile.ZIP_BZIP2)
    write("lzma", {saves.MANIFEST: manifest(good), **packed}, zipfile.ZIP_LZMA)
    raw = good["global-v35"]
    for index, stored in enumerate(("Release\\global-v35", "Release/global-v35\0.txt", "release/global-v35",
                                    "Release//global-v35", "./Release/global-v35", "/Release/global-v35")):
        write_raw_names(f"stored-name-{index}", [(saves.MANIFEST, manifest(good)), (stored, raw)])
    write_raw_names("duplicate-entry", [(saves.MANIFEST, manifest(good)), ("Release/global-v35", raw),
                                        ("Release/global-v35", raw)])
    write_raw_names("duplicate-manifest", [(saves.MANIFEST, manifest(good)), (saves.MANIFEST, manifest(good)),
                                           ("Release/global-v35", raw)])
    # The central directory and the local header disagree about the entry's name.
    data = bytearray(write("local-name-differs", {saves.MANIFEST: manifest(good), **packed}).read_bytes())
    local = data.index(b"PK\x03\x04", 4)
    name_at = local + 30
    data[name_at:name_at + 7] = b"Xelease"
    (folder / ("local-name-differs" + saves.EXTENSION)).write_bytes(bytes(data))
    # The central directory understates the entry's size.
    data = bytearray(write("size-understated", {saves.MANIFEST: manifest(good), **packed}).read_bytes())
    central = data.rindex(b"PK\x01\x02", 0, data.rindex(b"PK\x05\x06"))
    struct.pack_into("<I", data, central + 24, 1)
    (folder / ("size-understated" + saves.EXTENSION)).write_bytes(bytes(data))
    (folder / ("not-a-zip" + saves.EXTENSION)).write_bytes(b"this is not a zip file at all")
    (folder / ("truncated" + saves.EXTENSION)).write_bytes((folder / ("good" + saves.EXTENSION)).read_bytes()[:-30])


def python_verdicts(folder: Path, name: str | None = None) -> dict[str, bool]:
    """What the Python reader says about each file of ``folder``: as a save file called ``name``, else as an archive."""
    found = {}
    for path in Path(folder).iterdir():
        try:
            if name is None:
                saves.read_archive(path)
            else:
                saves.inspect_file(name, path.read_bytes())
            found[path.name] = True
        except saves.SaveError:
            found[path.name] = False
    return found


def verdicts(output: str) -> dict[str, bool]:
    """``name OK`` / ``name REFUSED reason`` lines of a reader's test driver as name -> accepted."""
    found = {}
    for line in output.splitlines():
        name, _, rest = line.partition(" ")
        if rest.startswith("OK") or rest.startswith("REFUSED"):
            found[name] = rest.startswith("OK")
    return found
