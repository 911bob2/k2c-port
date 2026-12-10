# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release files in one run: the phone patcher APK for each ABI asked and the PC patcher zip.

    python -m k2c release --test-signing                   # a trial build, signed with the throwaway key
    python -m k2c release --keystore RELEASE.p12 --key-alias ALIAS --patch-key public.pem
    python -m k2c release --test-signing --only pc         # only the PC patcher zip
    python -m k2c release --test-signing --abi arm64-v8a --abi x86_64

It calls the steps the release checklist (docs/release-checklist.md, F) names, in this order:
the direct-connection library (``rtc``), for each ABI the phone's patch tool (``phonepatch``) and
the device Python (``python``), the parts only a PC can make (``parts``), for each ABI the tool
bundle (``bundle``) and the patcher APK (``apk``); then the PC patcher's parts (``pcparts``), its
package (``package``) and the zip (``zip``). Third-party downloads come from the caches under
``tools/``; everything compiled from the repository is made in ``--work``.

A step that finished before and whose inputs are the same (the tracked files it reads, its
options, the game copy, and what the steps before it made) is skipped; ``--clean`` starts over.
Each step writes its log to ``<work>/logs/<step>.log``; a failed step names it. The APK and the zip
are checked (aapt2 badging, apksigner, the ELF headers of the native libraries, the zipped
program's ``--help``) and the run fails when a check does not hold. The last check reads every
file in the APK and the zip, archives inside them opened, and fails when one names this PC's home
folder or the repository's folder (``k2c/buildpaths.py``): a compiler writes source paths into
what it makes, and the builds map them to neutral names. Beside each file go
``<file>.sha256`` (``sha256sum`` format) and ``<file>.json`` (``{"version": "<one line>"}``), and
``release-files.json`` lists every file with its size, SHA-256, versions, signing certificate and
the commit.

Signing as ``k2c patcherapp`` takes it: ``--keystore``/``--key-alias`` (the password from
``K2C_PATCHER_KEY_PASS`` or a prompt) for a release, ``--test-signing`` for a trial build. No
release key is made here, and the per-user key folder is never read.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import traceback
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import layout
from . import version as versions
from .androidsdk import ToolError

ROOT = layout.ROOT
DEFAULT_OUT = ROOT / "dist" / "release"
DEFAULT_WORK = ROOT / "work" / "release"
#: Android ABI -> (the name .NET gives it, the name Termux gives it, ELF e_machine).
ABIS = {"arm64-v8a": ("arm64", "aarch64", 183), "x86_64": ("x64", "x86_64", 62)}
KINDS = ("rtc", "phonepatch", "python", "parts", "bundle", "apk", "pcparts", "package", "zip")
#: The tracked files each kind of step reads (paths for ``git ls-files``).
SOURCES = {
    "rtc": ("k2c/rtc.py", "k2c/buildpaths.py", "port/native/rtc"),
    "phonepatch": ("k2c/phonetools.py", "k2c/buildpaths.py", "port/phone-patch", "port/patch-tool"),
    "python": ("k2c/devicepy.py", "k2c/buildpaths.py"),
    "parts": ("k2c", "port"),
    "bundle": ("k2c", "port", "apps/android-patcher/native"),
    "apk": ("k2c", "apps/android-patcher"),
    "pcparts": ("k2c", "port", "apps/pc-patcher"),
    "package": ("k2c", "apps/pc-patcher", "requirements.txt"),
    "zip": ("k2c/pcnotices.py", "apps/site/design/licences.json", "apps/site/design/patcher-licences.json",
            "requirements.txt"),
}
#: What each kind of step needs made first ("{abi}": the step's own ABI).
UPSTREAM = {
    "rtc": (), "phonepatch": (), "python": (), "parts": ("rtc",),
    "bundle": ("parts", "phonepatch-{abi}", "python-{abi}"), "apk": ("bundle-{abi}",),
    "pcparts": ("rtc",), "package": ("pcparts",), "zip": ("package",),
}
#: Folders ``--clean`` removes (none of them holds a link to a shared cache).
CLEAN = ("stamps", "rtc", "parts", "bundle", "pc-parts", "pc-parts-work", "src-phonepatch", "zip-check",
         "python-home/out", "phone-tools/python/bundle")


class ReleaseError(Exception):
    pass


@dataclass(frozen=True)
class Step:
    kind: str
    abi: str = ""

    @property
    def name(self) -> str:
        return f"{self.kind}-{self.abi}" if self.abi else self.kind


@dataclass
class Settings:
    out: Path
    work: Path
    abis: tuple[str, ...] = ("arm64-v8a",)
    only: str | None = None
    test_signing: bool = False
    keystore: object | None = None             # apk.Keystore (the release key), never made here
    keystore_path: Path | None = None
    patch_key: Path | None = None
    release_url: str = ""
    webgl: Path | None = None
    browser: bool = True                       # the patcher APK offers the browser build and "Both"
    commit: str = ""
    dirty: bool = False
    game: dict = field(default_factory=dict)   # the game copy the parts are made from: depot and version
    root: Path = ROOT

    @property
    def signing(self) -> str:
        return "release" if self.keystore is not None else "test"


# -- names -----------------------------------------------------------------------------------------

def apk_name(abi: str) -> str:
    from .patcherapp import VERSION_NAME
    return f"k2c-patcher-{VERSION_NAME}-{abi}.apk"


#: The PC patcher's release file per host: how it is archived, and the words its version line uses.
#: It is made on the host it is for (PyInstaller does not cross-build).
PC_HOSTS = {"windows-x64": ("zip", "Windows (x64)"), "linux-x64": ("tar.gz", "Linux (x64)")}


def pc_host() -> str:
    from .pctools import host_name
    return host_name()


def zip_name(host: str | None = None) -> str:
    """The PC patcher's release file for ``host`` (default: this computer): a zip on Windows, a
    ``.tar.gz`` on Linux (it keeps the program bit)."""
    from .pcpatcher import PATCHER_VERSION
    host = host or pc_host()
    return f"k2c-patcher-{PATCHER_VERSION}-{host}.{PC_HOSTS.get(host, ('zip',))[0]}"


def plan(abis: tuple[str, ...] = ("arm64-v8a",), only: str | None = None) -> list[Step]:
    """The steps of a run, in order. ``only``: "apk" or "pc"; None makes both."""
    for abi in abis:
        if abi not in ABIS:
            raise ReleaseError(f"unknown ABI {abi}; known: {', '.join(ABIS)}")
    abis = tuple(dict.fromkeys(abis))
    steps = [Step("rtc")]
    if only in (None, "apk"):
        steps += [Step("phonepatch", abi) for abi in abis] + [Step("python", abi) for abi in abis] + [Step("parts")]
        steps += [Step("bundle", abi) for abi in abis] + [Step("apk", abi) for abi in abis]
    if only in (None, "pc"):
        steps += [Step("pcparts"), Step("package"), Step("zip")]
    return steps


def upstream(step: Step) -> list[str]:
    return [name.format(abi=step.abi) for name in UPSTREAM[step.kind]]


def outputs(settings: Settings, step: Step) -> list[Path]:
    """What a finished step leaves; a step whose outputs are gone runs again."""
    work = settings.work
    if step.kind == "rtc":
        return [work / "rtc" / "lib" / f"android-{abi}" / "libk2c_rtc.so" for abi in ABIS]
    if step.kind == "phonepatch":
        return [work / f"phonepatch-{ABIS[step.abi][0]}" / "k2c-phonepatch.dll"]
    if step.kind == "python":
        return [work / "phone-tools" / "python" / "bundle" / step.abi / "bin" / "python3"]
    if step.kind == "parts":
        return [work / "parts" / "parts.json"]
    if step.kind == "bundle":
        return [work / "bundle" / step.abi / "bundle.json"]
    if step.kind == "apk":
        return [settings.out / apk_name(step.abi)]
    if step.kind == "pcparts":
        return [work / "pc-parts" / "parts.json"]
    if step.kind == "package":
        from .pcpatcher import first_program
        return [work / "pc-package" / first_program()]
    return [settings.out / zip_name()]


# -- skip rules ------------------------------------------------------------------------------------

def source_digest(root: Path, paths: tuple[str, ...]) -> str:
    """SHA-256 over the names and contents of the tracked files under ``paths`` (as they are on disk)."""
    digest = hashlib.sha256()
    if not paths:
        return digest.hexdigest()
    listed = subprocess.run(["git", "ls-files", "-z", "--", *paths], cwd=root, capture_output=True, check=True).stdout
    for name in sorted(item for item in listed.decode("utf-8").split("\0") if item):
        path = root / name
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else b"(deleted)")
    return digest.hexdigest()


def file_digest(path: Path | None) -> str:
    return _sha256(path) if path is not None and Path(path).is_file() else ""


def step_options(settings: Settings, step: Step) -> dict:
    """The settings a step's result depends on (not the password: the keystore's file stands for it)."""
    options: dict = {"abi": step.abi}
    if step.kind in ("parts", "pcparts"):
        options["game"] = {key: str(settings.game.get(key, "")) for key in ("depot", "version")}
    if step.kind == "pcparts":
        options["webgl"] = str(settings.webgl or "")
    if step.kind == "apk":
        options.update(signing=settings.signing, keystore=file_digest(settings.keystore_path),
                       alias=getattr(settings.keystore, "alias", ""), patch_key=file_digest(settings.patch_key),
                       release_url=settings.release_url, browser=settings.browser)
    if step.kind == "package":
        # The PC patcher carries the same public key as the APK (k2c/pcpatches.py).
        options["patch_key"] = file_digest(settings.patch_key)
    return options


def step_digest(settings: Settings, step: Step, done: dict[str, dict]) -> str:
    """What a step's result depends on, as one SHA-256: its sources, its options, its upstream steps."""
    record = {"step": step.name, "sources": source_digest(settings.root, SOURCES[step.kind]),
              "options": step_options(settings, step),
              "upstream": {name: done.get(name, {}).get("digest", "") for name in upstream(step)}}
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()


def stamp_path(settings: Settings, step: Step) -> Path:
    return settings.work / "stamps" / f"{step.name}.json"


def read_stamp(path: Path) -> dict | None:
    try:
        stamp = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return stamp if isinstance(stamp, dict) and isinstance(stamp.get("digest"), str) else None


def should_skip(stamp: dict | None, digest: str, made: list[Path]) -> bool:
    """A step is skipped when it finished with the same inputs and what it made is still there."""
    return bool(stamp) and stamp.get("digest") == digest and all(Path(path).exists() for path in made)


# -- the steps -------------------------------------------------------------------------------------

@contextlib.contextmanager
def rtc_work(folder: Path):
    """k2c.rtc keeps its build in module-level folders: point them at ``folder`` for the step."""
    from . import rtc
    saved = (rtc.WORK, rtc.BUILD, rtc.LIB, rtc.REPORT)
    rtc.WORK, rtc.BUILD, rtc.LIB = folder, folder / "build", folder / "lib"
    rtc.REPORT = rtc.LIB / "rtc.json"
    try:
        yield rtc
    finally:
        rtc.WORK, rtc.BUILD, rtc.LIB, rtc.REPORT = saved


def rtc_sources(rtc, say) -> None:
    """The notices are read from the fetched sources. A new clone used with an older work folder has
    the built library but not the sources: fetch them (pinned and verified) before a step reads them."""
    if all(Path(row["file"]).is_file() for row in rtc.licences()):
        return
    for name, what in rtc.fetch(say=say).items():
        if what != "present":
            say(f"rtc: {name}: {what}")


def link_target(link: Path) -> Path | None:
    """Where a symbolic link or a Windows junction points; None for a real folder."""
    try:
        text = os.readlink(link)
    except (OSError, ValueError):
        return None
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return Path(text) if os.path.isabs(text) else Path(link).parent / text


def link_folder(link: Path, target: Path) -> None:
    """``link`` shows the shared cache ``target`` (a junction on Windows), so downloads are reused."""
    target.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link):
        old = link_target(link)
        if old is None or os.path.normcase(os.path.abspath(old)) == os.path.normcase(os.path.abspath(target)):
            return
        # A link another checkout made (one that may be deleted since): point it at this checkout.
        os.rmdir(link) if os.name == "nt" else os.unlink(link)
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def shared_phone_tools() -> Path:
    from . import patcherbundle
    return patcherbundle.PHONE_TOOLS


def do_rtc(settings: Settings, step: Step, say) -> dict:
    with rtc_work(settings.work / "rtc") as rtc:
        shutil.rmtree(rtc.LIB, ignore_errors=True)        # ensure_library keeps an old library
        made = {abi: rtc.ensure_library(f"android-{abi}", say=say) for abi in ABIS}
    return {abi: path.stat().st_size for abi, path in made.items()}


def do_phonepatch(settings: Settings, step: Step, say) -> dict:
    from . import phonetools
    source = settings.work / "src-phonepatch"
    shutil.rmtree(source, ignore_errors=True)
    # K2C.PhonePatch links ..\..\patch-tool\Plan.cs and PlanApplier.cs: the copies keep their places,
    # and the repository's own obj/ and bin/ folders, which another build may use, are not written.
    for name in ("phone-patch", "patch-tool"):
        shutil.copytree(layout.PORT / name, source / name, ignore=shutil.ignore_patterns("obj", "bin"))
    saved = phonetools.PHONEPATCH_PROJECT
    phonetools.PHONEPATCH_PROJECT = source / "phone-patch" / "K2C.PhonePatch" / "K2C.PhonePatch.csproj"
    try:
        result = phonetools.publish_phonepatch(ABIS[step.abi][0], settings.work / f"phonepatch-{ABIS[step.abi][0]}")
    finally:
        phonetools.PHONEPATCH_PROJECT = saved
        shutil.rmtree(source, ignore_errors=True)
    say(json.dumps(result))
    return result


def do_python(settings: Settings, step: Step, say) -> dict:
    from . import devicepy
    home = settings.work / "python-home"
    shared = shared_phone_tools() / "python"
    for name in ("dl", "src", f"cpython-{ABIS[step.abi][1]}"):
        link_folder(home / name, shared / name)
    devicepy.build(step.abi, home, say=say)
    target = settings.work / "phone-tools" / "python" / "bundle" / step.abi
    shutil.rmtree(target, ignore_errors=True)
    result = devicepy.bundle(step.abi, target, home, with_k2c=False, say=say)
    say(json.dumps(result))
    return result


def do_parts(settings: Settings, step: Step, say) -> dict:
    from . import patcherbundle
    with rtc_work(settings.work / "rtc") as rtc:
        rtc_sources(rtc, say)
        patcherbundle.make_parts(settings.work / "parts", say=say)
    report = json.loads((settings.work / "parts" / "parts.json").read_text(encoding="utf-8"))
    if report.get("rtc") != sorted(ABIS):
        raise ReleaseError(f"the parts hold the direct-connection library for {report.get('rtc')}, not {sorted(ABIS)}")
    return report


def phone_tools(settings: Settings, abi: str) -> Path:
    folder, shared, termux = settings.work / "phone-tools", shared_phone_tools(), ABIS[abi][1]
    link_folder(folder / f"termux-{termux}", shared / f"termux-{termux}")
    link_folder(folder / "nuget", shared / "nuget")
    link_folder(folder / "python" / f"termux-glslang-{termux}", shared / "python" / f"termux-glslang-{termux}")
    # The browser target's node and wasm-opt and the list of their libraries (patcherbundle.web_tools).
    link_folder(folder / "web", shared / "web")
    return folder


def do_bundle(settings: Settings, step: Step, say) -> dict:
    from . import patcherbundle
    parts = patcherbundle.default_parts(step.abi, settings.work / "parts")
    parts["phonepatch"] = settings.work / f"phonepatch-{ABIS[step.abi][0]}"
    report = patcherbundle.build(step.abi, settings.work / "bundle", phone_tools=phone_tools(settings, step.abi),
                                 parts=parts, say=say)
    if report["missing"]:
        raise ReleaseError(f"missing in the tool bundle: {', '.join(report['missing'])}")
    return {key: report[key] for key in ("id", "archive", "archive_bytes", "unpacked_bytes", "files", "missing")}


def do_apk(settings: Settings, step: Step, say) -> dict:
    from . import patcherapp
    apk = settings.out / apk_name(step.abi)
    work = settings.work / "app-work"
    report = patcherapp.build(apk, work, (step.abi,), debuggable=False, say=say, bundle=settings.work / "bundle",
                              patch_key=settings.patch_key, release_url=settings.release_url,
                              tasks=(":app:testDebugUnitTest",), keystore=settings.keystore,
                              test_signing=settings.test_signing, browser=settings.browser)
    say(json.dumps(report, indent=1))
    tests = unit_test_counts(patcherapp.gradle_dirs(work)["build"] / "app" / "test-results" / "testDebugUnitTest")
    if not tests["tests"] or tests["failures"] or tests["errors"]:
        raise ReleaseError(f"the app's unit tests: {tests}")
    bundle = json.loads((settings.work / "bundle" / step.abi / "bundle.json").read_text(encoding="utf-8"))
    checks = check_apk(apk, step.abi, report["signing"]["certificate_sha256"], bundle["id"], say)
    return {"version_name": checks["version_name"], "version_code": checks["version_code"],
            "game_version": report["game_version"], "patch_version": report["patch_version"],
            "signing": report["signing"], "patch_key": report["patch_key"], "update_check": report["update_check"],
            "tool_bundle": {"id": bundle["id"], "archive_bytes": bundle["archive_bytes"]}, "unit_tests": tests,
            "libraries": checks["libraries"]}


def do_pcparts(settings: Settings, step: Step, say) -> dict:
    from . import patcherapp, pcpatcher, pctools
    with rtc_work(settings.work / "rtc") as rtc:
        rtc_sources(rtc, say)
        # The browser parts where this host's patcher has the browser target (Windows so far).
        report = pcpatcher.make_parts(settings.work / "pc-parts", ROOT / "tools" / "pc-patcher",
                                      settings.game.get("depot") or None, work=settings.work / "pc-parts-work",
                                      say=say, java_home=patcherapp.java_home(),
                                      web=pc_host() in pctools.WEB_HOSTS, webgl=settings.webgl)
    say(json.dumps(report, indent=1))
    if report.get("rtc") != sorted(ABIS):
        raise ReleaseError(f"the PC parts hold the direct-connection library for {report.get('rtc')}, not {sorted(ABIS)}")
    return report


def do_package(settings: Settings, step: Step, say) -> dict:
    from . import pcpatcher
    made = pcpatcher.package(settings.work / "pc-package", settings.work / "pc-parts", say=say,
                             patch_key=settings.patch_key)
    say(json.dumps(made, indent=1))
    return made


def do_zip(settings: Settings, step: Step, say) -> dict:
    target = settings.out / zip_name()
    notices = write_notices(settings.work / "pc-package", say)
    if target.name.endswith(".tar.gz"):
        count = tar_folder(settings.work / "pc-package", target)
        say(f"{target}: {count} files, {target.stat().st_size} bytes")
        return {"files": count, "patch_key": package_has_patch_key(settings.work / "pc-package"), "notices": notices,
                **check_tar(target, settings.work / "zip-check", say)}
    count = zip_folder(settings.work / "pc-package", target)
    say(f"{target}: {count} files, {target.stat().st_size} bytes")
    return {"files": count, "patch_key": package_has_patch_key(settings.work / "pc-package"), "notices": notices,
            **check_zip(target, settings.work / "zip-check", say)}


def write_notices(folder: Path, say=print) -> dict:
    """NOTICES.txt at the root of the PC package (``k2c/pcnotices.py``): what it ships and the licences."""
    from . import pcnotices
    report = pcnotices.write(folder)
    say(f"{pcnotices.NAME}: {len(report['listed'])} parts, {len(report['texts'])} licence texts"
        + (f"; no licence text found for {', '.join(report['texts_missing'])} (named with its address)"
           if report["texts_missing"] else ""))
    return {"parts": len(report["listed"]), "texts_missing": report["texts_missing"]}


def package_has_patch_key(folder: Path) -> bool:
    """Whether the PC package carries the public key of patch bundles (``_internal/k2c/patch-key.pem``)."""
    return (Path(folder) / "_internal" / "k2c" / "patch-key.pem").is_file()


ACTIONS = {"rtc": do_rtc, "phonepatch": do_phonepatch, "python": do_python, "parts": do_parts, "bundle": do_bundle,
           "apk": do_apk, "pcparts": do_pcparts, "package": do_package, "zip": do_zip}


# -- checks ----------------------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def elf_machine(head: bytes) -> int | None:
    """The e_machine of a 64-bit little-endian ELF file's first bytes, else None."""
    if len(head) < 20 or head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:
        return None
    return struct.unpack("<H", head[18:20])[0]


def badging_facts(text: str) -> dict:
    """What a release needs from ``aapt2 dump badging``."""
    package = re.search(r"^package: name='([^']*)' versionCode='([^']*)' versionName='([^']*)'", text, re.M)
    native = re.search(r"^native-code: (.*)$", text, re.M)
    return {"package": package.group(1) if package else "", "version_code": package.group(2) if package else "",
            "version_name": package.group(3) if package else "",
            "native_code": re.findall(r"'([^']*)'", native.group(1)) if native else [],
            "debuggable": bool(re.search(r"^application-debuggable", text, re.M))}


def apk_problems(facts: dict, abi: str, libraries: dict[str, int | None], signer_text: str, certificate: str,
                 tools_id: str, bundle_id: str) -> list[str]:
    """Everything wrong with a built patcher APK (empty: it is what a release needs)."""
    from .patcherapp import PACKAGE, VERSION_CODE, VERSION_NAME
    problems = []
    if facts["package"] != PACKAGE:
        problems.append(f"package {facts['package']!r}, not {PACKAGE}")
    if (facts["version_name"], facts["version_code"]) != (VERSION_NAME, str(VERSION_CODE)):
        problems.append(f"version {facts['version_name']} ({facts['version_code']}), not {VERSION_NAME} ({VERSION_CODE})")
    if facts["native_code"] != [abi]:
        problems.append(f"native code {facts['native_code']}, not [{abi!r}]")
    if facts["debuggable"]:
        problems.append("the APK is debuggable")
    if not libraries:
        problems.append("no native libraries")
    for name, machine in sorted(libraries.items()):
        if not name.startswith(f"lib/{abi}/"):
            problems.append(f"{name} is not in lib/{abi}/")
        elif machine != ABIS[abi][2]:
            problems.append(f"{name} is not a 64-bit {abi} ELF file (e_machine {machine})")
    if not re.search(r"^Verifies$", signer_text, re.M):
        problems.append("apksigner does not verify the signature")
    found = re.search(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]{64})", signer_text)
    if not found or found.group(1).lower() != certificate.lower():
        problems.append("the signing certificate is not the one the build reported")
    if tools_id != bundle_id:
        problems.append(f"the tool archive in the APK is {tools_id or 'missing'}, not the bundle {bundle_id}")
    return problems


def check_apk(apk: Path, abi: str, certificate: str, bundle_id: str, say=print) -> dict:
    from . import package as packer
    from .androidsdk import AndroidSdk, run
    sdk = AndroidSdk.locate()
    facts = badging_facts(run([sdk.tool("aapt2"), "dump", "badging", apk]))
    signer = packer.verify(sdk, apk)
    with zipfile.ZipFile(apk) as archive:
        libraries = {name: elf_machine(archive.open(name).read(64))
                     for name in archive.namelist() if name.startswith("lib/") and name.endswith(".so")}
        names = set(archive.namelist())
        tools_id = archive.read(f"assets/tools-{abi}.id").decode("ascii").strip() if f"assets/tools-{abi}.id" in names else ""
    problems = apk_problems(facts, abi, libraries, signer, certificate, tools_id, bundle_id)
    say(json.dumps({"badging": facts, "libraries": libraries, "tools_id": tools_id, "problems": problems}, indent=1))
    if problems:
        raise ReleaseError(f"{apk.name}: " + "; ".join(problems))
    return {**facts, "libraries": sorted(libraries)}


def unit_test_counts(folder: Path) -> dict:
    """Totals of the JUnit XML reports in ``folder``."""
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for report in sorted(Path(folder).glob("TEST-*.xml")):
        head = re.search(r"<testsuite\b[^>]*>", report.read_text(encoding="utf-8", errors="replace"))
        for key in totals:
            value = re.search(rf'\b{key}="(\d+)"', head.group(0)) if head else None
            totals[key] += int(value.group(1)) if value else 0
    return totals


def zip_folder(folder: Path, target: Path) -> int:
    """``folder``'s files at the root of a new zip (Extract All then gives one folder with the program)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    count = 0
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(Path(folder).rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
                count += 1
    os.replace(partial, target)
    return count


def bare_environment() -> dict:
    """What a player's console has: Windows' own folders, no Python and no developer tools."""
    keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH")
    environment = {key: os.environ[key] for key in keep if key in os.environ}
    environment["PATH"] = str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32")
    return environment


def check_zip(target: Path, scratch: Path, say=print) -> dict:
    """Unzip into an empty folder and start the console program there, as a player would."""
    from .pcpatcher import first_program
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        with zipfile.ZipFile(target) as archive:
            archive.extractall(scratch)
        return _check_program(scratch / first_program("windows-x64"), scratch, bare_environment(), say)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _check_program(program: Path, folder: Path, environment: dict, say) -> dict:
    """The unpacked console program answers ``--version`` and ``--help`` as this release's; the
    window's program is beside it."""
    from .pcpatcher import NAME, PATCHER_VERSION, PROGRAM, executable_name, package_host
    missing = [name for name in (executable_name(made["name"]) for made in package_host()["programs"])
               if not (Path(program).parent / name).is_file()]
    if missing:
        raise ReleaseError(f"the release file lacks {', '.join(missing)}")
    answers = {}
    for argument in ("--version", "--help"):
        result = subprocess.run([str(program), argument], capture_output=True, text=True, timeout=120,
                                env=environment, cwd=str(folder))
        answers[argument] = result
        say(f"{PROGRAM} {argument}: exit {result.returncode}\n{result.stdout}{result.stderr}")
    version, usage = answers["--version"], answers["--help"]
    if version.returncode != 0 or not version.stdout.startswith(f"{NAME} {PATCHER_VERSION}"):
        raise ReleaseError(f"the zipped program answers --version with {version.returncode}: {version.stdout.strip()}")
    if usage.returncode != 0 or "wizard" not in usage.stdout or "build" not in usage.stdout:
        raise ReleaseError(f"the zipped program answers --help with {usage.returncode}")
    return {"version": version.stdout.strip(), "help": usage.stdout.strip().splitlines()[0]}


#: The folder a Linux release file unpacks to.
TAR_FOLDER = "k2c-patcher"


def tar_folder(folder: Path, target: Path) -> int:
    """``folder`` as ``k2c-patcher/`` in a new ``.tar.gz``: program bits kept, owners not recorded."""
    import tarfile
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    count = 0

    def plain(info):
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info
    with tarfile.open(partial, "w:gz", compresslevel=9) as archive:
        archive.add(folder, TAR_FOLDER, recursive=False, filter=plain)
        for path in sorted(Path(folder).rglob("*")):
            archive.add(path, f"{TAR_FOLDER}/{path.relative_to(folder).as_posix()}", recursive=False, filter=plain)
            count += path.is_file() and not path.is_symlink()
    os.replace(partial, target)
    return count


def posix_bare_environment() -> dict:
    """What a Linux player's terminal has that matters here: a home, the system's own programs only."""
    environment = {key: os.environ[key] for key in ("HOME", "LANG", "TMPDIR", "USER") if key in os.environ}
    environment["PATH"] = "/usr/bin:/bin"
    return environment


def check_tar(target: Path, scratch: Path, say=print) -> dict:
    """Unpack the ``.tar.gz`` into an empty folder and start the console program there, as a player would."""
    import tarfile
    from .pcpatcher import first_program
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        with tarfile.open(target) as archive:
            archive.extractall(scratch, filter="data")
        folder = scratch / TAR_FOLDER
        program = folder / first_program("linux-x64")
        if not os.access(program, os.X_OK):
            raise ReleaseError(f"{program.name} in {target.name} is not marked as a program")
        return _check_program(program, folder, posix_bare_environment(), say)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def check_build_paths(settings: Settings, steps: list[Step], say=print) -> dict:
    """Every release file of the run, every archive in it opened: none may name this PC's home
    folder, the repository's folder or the work folder (``k2c/buildpaths.py``). Run on every
    release, also when the steps were skipped."""
    from . import buildpaths
    wanted = buildpaths.needles(buildpaths.private_roots(settings.root) + [str(settings.work)])
    checked, problems = {}, []
    for step in steps:
        if step.kind not in ("apk", "zip"):
            continue
        path = outputs(settings, step)[0]
        scan = buildpaths.scan_file(path, wanted)
        checked[path.name] = scan.members
        problems += buildpaths.problems(scan)
        say(f"release: {path.name}: {scan.members} files read, "
            + (f"{len(scan.findings)} name this PC's folders" if scan.findings else "no build paths"))
    if problems:
        raise ReleaseError("release files name this PC's folders (a build that does not map its paths, "
                           "k2c/buildpaths.py):\n  " + "\n  ".join(problems))
    return checked


# -- side files ------------------------------------------------------------------------------------

def version_line(kind: str, settings: Settings, result: dict, abi: str = "") -> str:
    """The one line of ``<file>.json``: what it is, for which game, which patch, how signed, the commit."""
    from .patcherapp import VERSION_NAME
    from .pcpatcher import PATCHER_VERSION
    game = result.get("game_version") or settings.game.get("version") or "unknown"
    patch = result.get("patch_version") or versions.PATCH_VERSION
    if kind == "apk":
        what = f"K2C Port patcher {result.get('version_name') or VERSION_NAME} for Android ({abi})"
        how = "test-signed trial build" if settings.signing == "test" else "release build"
    else:
        what = f"K2C Port patcher {PATCHER_VERSION} for {PC_HOSTS.get(pc_host(), ('', pc_host()))[1]}"
        how = "unsigned trial build" if settings.signing == "test" else "release build"
    dirty = ", with uncommitted changes" if settings.dirty else ""
    return f"{what}, for game {game}, patch {patch}, {how}, commit {settings.commit}{dirty}"


def write_side_files(path: Path, line: str) -> dict:
    """``<file>.sha256`` (hash, two spaces, name) and ``<file>.json``; returns the file's facts."""
    digest = _sha256(path)
    Path(f"{path}.sha256").write_text(f"{digest}  {path.name}\n", encoding="ascii", newline="\n")
    Path(f"{path}.json").write_text(json.dumps({"version": line}) + "\n", encoding="utf-8", newline="\n")
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": digest, "version": line}


def release_files(settings: Settings, steps: list[Step], done: dict[str, dict]) -> dict:
    """Side files for every release file of the run, and the list of them all (``release-files.json``)."""
    from .patcherapp import VERSION_NAME
    from .pcpatcher import PATCHER_VERSION
    files, certificate, game = [], "", ""
    for step in steps:
        if step.kind not in ("apk", "zip"):
            continue
        result = done[step.name].get("result", {})
        path = outputs(settings, step)[0]
        entry = write_side_files(path, version_line(step.kind, settings, result, step.abi))
        if step.kind == "apk":
            certificate = result.get("signing", {}).get("certificate_sha256", "")
            game = result.get("game_version", game)
            entry.update(kind="android-patcher", abi=step.abi, version_name=result.get("version_name"),
                         version_code=result.get("version_code"), certificate_sha256=certificate,
                         tool_bundle=result.get("tool_bundle"), unit_tests=result.get("unit_tests"),
                         patch_key=result.get("patch_key"), update_check=result.get("update_check"))
        else:
            entry.update(kind="pc-patcher", platform=pc_host(), program=result.get("version"),
                         patch_key=result.get("patch_key"))
        files.append(entry)
    listing = {"made": time.strftime("%Y-%m-%dT%H:%M:%S"), "commit": settings.commit,
               "uncommitted_changes": settings.dirty, "trial": settings.signing == "test",
               "patcher_version": {"android": VERSION_NAME, "pc": PATCHER_VERSION},
               "patch_version": versions.PATCH_VERSION, "game_version": game or settings.game.get("version", ""),
               "co_op_protocol": versions.PROTOCOL_VERSION, "relay_protocol": versions.RELAY_PROTOCOL,
               "signing": {"key": settings.signing, "certificate_sha256": certificate},
               "patch_key": file_digest(settings.patch_key) != "", "release_url": settings.release_url,
               "files": files}
    settings.out.mkdir(parents=True, exist_ok=True)
    (settings.out / "release-files.json").write_text(json.dumps(listing, indent=1) + "\n", encoding="utf-8",
                                                     newline="\n")
    return listing


# -- the run ---------------------------------------------------------------------------------------

def run_steps(settings: Settings, steps: list[Step], actions: dict | None = None, digest_of=step_digest,
              say=print) -> dict[str, dict]:
    """Run ``steps`` in order, skipping those done with the same inputs. Returns each step's stamp."""
    actions = actions or ACTIONS
    done: dict[str, dict] = {}
    (settings.work / "logs").mkdir(parents=True, exist_ok=True)
    for step in steps:
        digest = digest_of(settings, step, done)
        path = stamp_path(settings, step)
        stamp = read_stamp(path)
        if should_skip(stamp, digest, outputs(settings, step)):
            say(f"release: {step.name}: done before, inputs unchanged; skipped")
            done[step.name] = stamp
            continue
        path.unlink(missing_ok=True)
        log = settings.work / "logs" / f"{step.name}.log"
        say(f"release: {step.name} (log: {log})")
        started = time.monotonic()
        with open(log, "w", encoding="utf-8") as handle:
            def write(text: str) -> None:
                print(text, file=handle, flush=True)
            try:
                with contextlib.redirect_stdout(handle), contextlib.redirect_stderr(handle):
                    result = actions[step.kind](settings, step, write)
            except KeyboardInterrupt:
                raise
            except (Exception, SystemExit) as error:   # a step that fails, however, names its log
                traceback.print_exc(file=handle)
                text = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
                raise ReleaseError(f"{step.name} failed: {text} (log: {log})") from None
        stamp = {"step": step.name, "digest": digest, "finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "seconds": round(time.monotonic() - started, 1), "result": result}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stamp, indent=1, default=str) + "\n", encoding="utf-8")
        done[step.name] = stamp
        say(f"release: {step.name}: done in {stamp['seconds']:.0f} s")
    return done


def clean(work: Path) -> None:
    """Start over: the stamps and what the steps made (the links to the shared caches stay)."""
    for name in CLEAN:
        shutil.rmtree(work / name, ignore_errors=True)


def git_state(root: Path = ROOT) -> tuple[str, bool]:
    """The full commit and whether tracked files differ from it."""
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root,
                                capture_output=True, text=True).stdout.strip())
    return commit, dirty


def unit_record_problem(record: dict | None, commit: str) -> str | None:
    """Why the recorded unit suite does not cover ``commit`` (None: it passed there, on a clean tree)."""
    entry = next((item for item in (record or {}).get("suites", []) if item.get("name") == "unit"), None)
    if entry is None:
        return "no run of the unit suite is recorded"
    recorded = entry.get("commit", "")
    if not recorded or not commit.startswith(recorded):
        return f"the recorded unit run is for {recorded or 'an unknown commit'}, not {commit[:7]}"
    if entry.get("uncommitted_changes"):
        return "the recorded unit run had uncommitted changes"
    if entry.get("status") != "PASS":
        return f"the recorded unit run at {recorded} did not pass ({entry.get('status')})"
    return None


def refusal(args: argparse.Namespace, commit: str, dirty: bool, record: dict | None, host: str | None = None) -> str | None:
    """One line saying why the run cannot start, or None."""
    if args.keystore is None and not args.test_signing:
        return ("say how to sign: --keystore P12 --key-alias NAME for a release (password in K2C_PATCHER_KEY_PASS "
                "or at the prompt), or --test-signing for a trial build")
    if args.keystore is not None and args.test_signing:
        return "--keystore and --test-signing exclude each other"
    if args.key_alias and args.keystore is None:
        return "--key-alias needs --keystore"
    if args.keystore is not None and not args.key_alias:
        return "--keystore needs --key-alias: the name of the key in it"
    if args.patch_key is not None and not Path(args.patch_key).is_file():
        return f"no patch key at {args.patch_key}"
    if args.only in (None, "pc") and (host or pc_host()) not in PC_HOSTS:
        return (f"the PC patcher is made on {' and '.join(PC_HOSTS)} only, each on its own system; "
                "give --only apk")
    if not commit:
        return "not a git checkout: the files name the commit they were built from"
    if dirty and not args.allow_dirty:
        return "the tree has uncommitted changes: commit them, or give --allow-dirty (the files then say so)"
    out = Path(args.out).resolve()
    for folder in (out, Path(args.work).resolve()):
        if ROOT in folder.parents and folder.relative_to(ROOT).parts[0] not in ("work", "dist", "out", "tools"):
            return f"{folder} lies in the tracked tree; use dist/, work/ or a folder outside the repository"
    if not args.skip_tests and not args.run_tests:
        problem = unit_record_problem(record, commit)
        if problem:
            return f"{problem}: run python -m k2c test unit first, or give --run-tests or --skip-tests"
    return None


def find_webgl(given: Path | None) -> Path:
    """The WebGLSupport folder the browser mod is compiled against: given, fetched, or Unity's installer copy."""
    from . import pctools
    candidates = [Path(given)] if given else [
        pctools.Tools(ROOT / "tools" / "pc-patcher").webgl,
        *sorted((ROOT / "tools" / "unity").glob("webgl-*/Editor/Data/PlaybackEngines/WebGLSupport"), reverse=True)]
    for candidate in candidates:
        if (candidate / "Variations").is_dir():
            return candidate.resolve()
    raise ReleaseError("no WebGLSupport folder found for the browser parts: give --webgl FOLDER")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c release", description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where the release files go (default dist/release)")
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK,
                        help="the steps' build folders, logs and stamps (default work/release)")
    parser.add_argument("--abi", action="append", choices=sorted(ABIS), help="phone ABI (repeatable; default arm64-v8a)")
    parser.add_argument("--only", choices=("apk", "pc"), help="build only the patcher APK or only the PC patcher zip")
    parser.add_argument("--clean", action="store_true", help="start over: forget the finished steps")
    parser.add_argument("--keystore", type=Path, metavar="P12", help="the release PKCS#12 keystore for the APK")
    parser.add_argument("--key-alias", default="", help="with --keystore: the name of the key in it")
    parser.add_argument("--test-signing", action="store_true", help="a trial build signed with the throwaway test key")
    parser.add_argument("--patch-key", type=Path, metavar="PEM",
                        help="the public key patch bundles must be signed with, built into the APK and the PC "
                             "patcher (none: neither accepts a downloaded patch)")
    parser.add_argument("--release-url", default="", help="a release.json address the app asks before the server's "
                        "(default: none, the server's /release.json alone; the project's builds set none)")
    parser.add_argument("--webgl", type=Path, help="the WebGLSupport folder for the browser parts (default: found)")
    parser.add_argument("--depot", type=Path, help="the game's macOS depot folder the parts are compiled against "
                                                   "(default: the copy Steam has on this computer)")
    parser.add_argument("--browser", action=argparse.BooleanOptionalAction, default=True,
                        help="the patcher APK offers the browser build and Both (default: on)")
    parser.add_argument("--allow-dirty", action="store_true", help="build from a tree with uncommitted changes")
    parser.add_argument("--skip-tests", action="store_true", help="do not ask for a passed unit suite at this commit")
    parser.add_argument("--run-tests", action="store_true", help="run the unit suite first (about 5 minutes)")
    args = parser.parse_args(argv)
    from .env import ensure_python_packages
    from .testing import load_record
    ensure_python_packages("release", list(argv if argv is not None else sys.argv[1:]))
    commit, dirty = git_state()
    problem = refusal(args, commit, dirty, load_record())
    if problem:
        print(f"k2c release: {problem}", file=sys.stderr)
        return 2
    try:
        if args.run_tests:
            print("release: the unit suite (python -m k2c test unit)", flush=True)
            if subprocess.run([sys.executable, "-m", "k2c", "test", "unit"], cwd=ROOT).returncode != 0:
                raise ReleaseError("the unit suite did not pass")
        keystore = None
        if args.keystore is not None:
            from .patcherapp import release_keystore
            keystore = release_keystore(args.keystore, args.key_alias)     # asks for the password now, not mid-run
        steps = plan(tuple(args.abi or ("arm64-v8a",)), args.only)
        settings = Settings(out=args.out.resolve(), work=args.work.resolve(), abis=tuple(args.abi or ("arm64-v8a",)),
                            only=args.only, test_signing=args.test_signing, keystore=keystore,
                            keystore_path=args.keystore, patch_key=args.patch_key, release_url=args.release_url,
                            browser=args.browser, commit=commit, dirty=dirty)
        if any(step.kind in ("parts", "pcparts") for step in steps):
            from .pcpatcher import find_source
            found = find_source() or {}
            if args.depot is not None:
                from .phonebuild import find_data, game_version
                found = {"depot": args.depot.resolve(), "version": game_version(find_data(args.depot))}
            settings.game = {"depot": str(found.get("depot", "")), "version": found.get("version") or ""}
            if not settings.game["depot"]:
                raise ReleaseError("the game's macOS build was not found on this PC; the parts are compiled against it")
        if any(step.kind == "pcparts" for step in steps):
            from .pctools import WEB_HOSTS
            if pc_host() in WEB_HOSTS:
                settings.webgl = find_webgl(args.webgl)
        if args.clean:
            clean(settings.work)
        settings.out.mkdir(parents=True, exist_ok=True)
        done = run_steps(settings, steps)
        check_build_paths(settings, steps)
        listing = release_files(settings, steps, done)
    except (ReleaseError, ToolError) as error:
        print(f"k2c release: {error}", file=sys.stderr)
        return 1
    for entry in listing["files"]:
        print(f"{entry['name']}  {entry['bytes']} bytes  {entry['sha256']}\n  {entry['version']}")
    print(f"release: {settings.out / 'release-files.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
