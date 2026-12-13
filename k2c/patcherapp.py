# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the phone patcher app (``apps/android-patcher``) with Gradle, and its data rules in Python.

The patcher is an Android app (package ``org.k2c.patcher``): the engine in Java, the screens in
Kotlin with Jetpack Compose and Material 3. This module fetches the pinned Gradle distribution
into ``tools/gradle/`` (no wrapper jar is kept in the repository), builds the three small native
programs with the NDK's clang, lays the tool bundle's programs and archive out where the Gradle
project reads them (``work/patcher-app/generated``), and runs ``:app:assembleDebug`` or
``:app:assembleRelease``. Every artifact Gradle downloads is checked against
``apps/android-patcher/gradle/verification-metadata.xml``.

    python -m k2c patcherapp --out dist/k2c-patcher-debug.apk          build the test (debuggable) APK
    python -m k2c patcherapp --install emulator-5554                   build and install it

The test build is signed with a throwaway key kept under the work folder, never with the key
that signs the port. A release for players is signed with the release key:

    K2C_PATCHER_KEY_PASS=... python -m k2c patcherapp --release --keystore RELEASE.p12 --key-alias ALIAS

(the password from that variable or, without it, a prompt; never from the command line). The
release variant refuses the throwaway key unless ``--test-signing`` says it is not for players.
The build's report names the certificate that signed the APK (its SHA-256).

The second half of this module mirrors the rules the app reads from its assets
(``pipeline.json``, ``device_classes.json``), so they can be tested on the PC and reused by the
PC-side tools: stage lists per target, the ``@progress`` line format, device classes.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import urllib.request
import zipfile
from pathlib import Path

from . import apk as apktool
from . import layout
from . import package as packer
from .androidsdk import AndroidSdk, ToolError, run
from .zipwriter import ApkZipWriter

REPO_ROOT = Path(__file__).resolve().parents[1]
PATCHER_DIR = layout.ANDROID_PATCHER
APP_DIR = PATCHER_DIR / "app"
ASSETS_DIR = APP_DIR / "src" / "main" / "assets"
#: The pinned list of the Steam library's jars, and where they are downloaded to (gitignored).
STEAM_LIBS = APP_DIR / "steam-libs.json"
#: The Gradle that builds the app: fetched once into tools/gradle (gitignored) and checked.
GRADLE_VERSION = "9.7.0"
GRADLE_SHA256 = "84fbba45c7f4c64abc77460e1c00f541e9f960e3c7ed2538f1ede19eacd873ae"
GRADLE_URL = f"https://services.gradle.org/distributions/gradle-{GRADLE_VERSION}-bin.zip"
GRADLE_DIR = REPO_ROOT / "tools" / "gradle"
STEAM_LIB_DIR = REPO_ROOT / "tools" / "phone" / "steam"
PACKAGE = "org.k2c.patcher"
ACTIVITY = PACKAGE + ".MainActivity"
PAYLOAD_PACKAGE = PACKAGE + ".payload"
MIN_SDK = 28
TARGET_SDK = 36
VERSION_CODE = 7
VERSION_NAME = "0.2.2"
#: ABI -> clang target triple (without the API level).
ABIS = {"x86_64": "x86_64-linux-android", "arm64-v8a": "aarch64-linux-android"}
#: Native programs: source file -> name in ``lib/<abi>/`` (an executable must be called lib*.so
#: to be unpacked into the app's native library directory, the only place it may be run from).
NATIVE_TOOLS = {"k2crun.c": "libk2crun.so", "standin.c": "libk2cstandin.so", "k2cdotnet.c": "libk2cdotnet.so"}
#: Where ``k2c/patcherbundle.py`` writes the tool bundle (programs and one archive per ABI).
BUNDLE_DIR = REPO_ROOT / "work" / "patcher-app" / "bundle"
#: Where the test build looks for a tool archive pushed with adb, instead of one in the APK.
SIDELOAD_DIR = f"/sdcard/Android/data/{PACKAGE}/files/sideload"
TARGETS = ("android", "web", "both")
#: What a stage can read besides the stages it needs (StagePlan.INPUTS in the app): its fingerprint
#: is made of their values, and a stage whose fingerprint and outputs are unchanged is not run again.
STAGE_INPUTS = ("game", "patch", "tools", "abi", "options", "device")
PROGRESS = re.compile(r"^@progress (\d+) (\d+)(?: (.*))?$")


# ---- the data rules (mirrors of StageDef.java, Pipeline.java and DeviceCheck.java) ----

def load_pipeline(path: Path | None = None) -> list[dict]:
    """The stages of ``pipeline.json`` in order, checked the way the app checks them."""
    stages = json.loads((path or ASSETS_DIR / "pipeline.json").read_text(encoding="utf-8"))["stages"]
    seen: set[str] = set()
    for stage in stages:
        for key, kind in (("id", str), ("title", str), ("weight", (int, float)), ("resumable", bool),
                          ("targets", list), ("needs", list), ("command", list)):
            if not isinstance(stage.get(key), kind):
                raise ValueError(f"stage {stage.get('id')!r}: '{key}' is missing or of the wrong kind")
        if stage["weight"] <= 0 or not stage["command"] or not stage["targets"]:
            raise ValueError(f"stage {stage['id']}: no command, no weight or no target")
        if not set(stage["targets"]) <= {"android", "web"}:
            raise ValueError(f"stage {stage['id']}: unknown target in {stage['targets']}")
        if not stage["command"][0].startswith(("@tool:", "@builtin:", "@phonebuild:", "@phoneweb:")):
            raise ValueError(f"stage {stage['id']}: the command must start with @tool:<name>, @builtin:<name>, "
                             "@phonebuild:<stage> or @phoneweb:<stage>")
        if not isinstance(stage.get("inputs", []), list) or not set(stage.get("inputs", [])) <= set(STAGE_INPUTS):
            raise ValueError(f"stage {stage['id']}: 'inputs' must name some of {', '.join(STAGE_INPUTS)}")
        outputs = stage.get("outputs")
        if outputs is not None and not (isinstance(outputs, list) and all(isinstance(o, str) and o for o in outputs)):
            raise ValueError(f"stage {stage['id']}: 'outputs' must be a list of paths")
        for need in stage["needs"]:
            if need not in seen:
                raise ValueError(f"stage {stage['id']} needs {need}, which does not come before it")
        if stage["id"] in seen:
            raise ValueError(f"stage {stage['id']} is defined twice")
        seen.add(stage["id"])
    return stages


def stages_for(stages: list[dict], target: str) -> list[dict]:
    """The stages of a run for ``target`` ("android", "web" or "both"), in order."""
    if target not in TARGETS:
        raise ValueError(f"unknown target {target!r}")
    chosen = [stage for stage in stages if target == "both" or target in stage["targets"]]
    ids = {stage["id"] for stage in chosen}
    for stage in chosen:
        missing = [need for need in stage["needs"] if need not in ids]
        if missing:
            raise ValueError(f"a run for {target} has {stage['id']} but not what it needs: {missing}")
    return chosen


def parse_progress(line: str) -> tuple[int, int, str] | None:
    """``@progress <done> <total> <text>`` as (done, total, text); None for any other line.

    Total 0 means one long step without counts. A line whose done exceeds its total is not a
    progress line.
    """
    match = PROGRESS.match(line.rstrip("\r\n"))
    if not match:
        return None
    done, total = int(match.group(1)), int(match.group(2))
    if total > 0 and done > total:
        return None
    return done, total, (match.group(3) or "").strip()


def progress_line(done: int, total: int, text: str = "") -> str:
    """The line a tool prints (what ``k2c/nativebuild.py`` and the other tools emit)."""
    return f"@progress {int(done)} {int(total)} {text}".rstrip()


def overall(stages: list[dict], progress: dict[str, tuple[str, int, int]]) -> float:
    """Share of a run that is done, 0 to 1: ``progress`` maps stage id to (status, done, total)."""
    weight_sum = done_sum = 0.0
    for stage in stages:
        status, done, total = progress.get(stage["id"], ("pending", 0, 0))
        weight_sum += stage["weight"]
        if status == "done":
            done_sum += stage["weight"]
        elif total > 0:
            done_sum += stage["weight"] * min(1.0, done / total)
    return done_sum / weight_sum if weight_sum else 0.0


def load_device_classes(path: Path | None = None) -> dict:
    return json.loads((path or ASSETS_DIR / "device_classes.json").read_text(encoding="utf-8"))


def device_class(ram_gib: float, cores: int, spec: dict | None = None) -> dict:
    """The class of a device and what it means for a build (the rule of DeviceCheck.classify).

    ``ram_gib`` is the memory the device reports. The first class whose limit holds it is taken.
    Jobs: what the memory left after the reserve pays for, at most the class's limit and one
    fewer than the cores, at least one.
    """
    spec = spec or load_device_classes()
    chosen = spec["classes"][-1]
    for one in spec["classes"]:
        if one["max_ram_gib"] is None or ram_gib <= one["max_ram_gib"]:
            chosen = one
            break
    by_memory = math.floor((ram_gib - spec["reserve_gib"]) / spec["job_memory_gib"])
    jobs = max(1, min(chosen["max_jobs"], max(1, cores - 1), by_memory))
    return {"id": chosen["id"], "title": chosen["title"], "jobs": jobs,
            "disk_backed_heap": chosen["disk_backed_heap"], "convert_heap_mb": chosen["convert_heap_mb"],
            "warn": chosen["warn"]}


# ---- the Steam library (third-party jars, fetched, never stored in the repository) ----

def load_steam_libs(path: Path | None = None) -> dict:
    """``steam-libs.json``: the Steam library and its run-time dependencies, pinned with SHA-256 sums."""
    spec = json.loads((path or STEAM_LIBS).read_text(encoding="utf-8"))
    for lib in spec["libraries"]:
        for key in ("group", "module", "version", "file", "sha256", "licence"):
            if not isinstance(lib.get(key), str) or not lib[key]:
                raise ValueError(f"steam-libs.json: '{key}' is missing in {lib.get('file')!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", lib["sha256"]):
            raise ValueError(f"steam-libs.json: {lib['file']} has no SHA-256 sum")
        if "SNAPSHOT" in lib["version"] or not lib["file"].endswith((".jar", ".aar")):
            raise ValueError(f"steam-libs.json: {lib['file']} is not a pinned release jar")
    return spec


def steam_lib_url(spec: dict, lib: dict) -> str:
    return (f"{spec['repository']}{lib['group'].replace('.', '/')}/{lib['module']}/{lib['version']}/{lib['file']}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_steam_libs(dest: Path | None = None, say=print, opener=None) -> list[Path]:
    """Download the pinned jars into ``tools/phone/steam/`` (once) and check every checksum.

    A file whose sum is wrong is deleted and the build stops: a changed jar is never used.
    """
    dest = dest or STEAM_LIB_DIR
    dest.mkdir(parents=True, exist_ok=True)
    spec = load_steam_libs()
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=120))
    paths = []
    for lib in spec["libraries"]:
        path = dest / lib["file"]
        if not path.is_file() or _sha256(path) != lib["sha256"]:
            say(f"patcher app: fetching {lib['file']}")
            partial = path.with_suffix(path.suffix + ".part")
            with opener(steam_lib_url(spec, lib)) as response, open(partial, "wb") as handle:
                shutil.copyfileobj(response, handle)
            if _sha256(partial) != lib["sha256"]:
                partial.unlink()
                raise ToolError(f"{lib['file']}: the downloaded file does not have the pinned SHA-256 sum")
            partial.replace(path)
        paths.append(path)
    return paths


def unpack_aars(libs: list[Path], work: Path) -> tuple[list[Path], dict[str, list[Path]]]:
    """Jars to compile and dex against, and native libraries per ABI, from jars and ``.aar`` files."""
    jars: list[Path] = []
    native: dict[str, list[Path]] = {}
    for lib in libs:
        if lib.suffix != ".aar":
            jars.append(lib)
            continue
        out = work / "aar" / lib.stem
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        with zipfile.ZipFile(lib) as archive:
            for info in archive.infolist():
                if info.filename == "classes.jar":
                    (out / f"{lib.stem}.jar").write_bytes(archive.read(info))
                    jars.append(out / f"{lib.stem}.jar")
                match = re.fullmatch(r"jni/([^/]+)/(lib[^/]+\.so)", info.filename)
                if match and match.group(1) in ABIS:
                    target = out / match.group(1) / match.group(2)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(info))
                    native.setdefault(match.group(1), []).append(target)
    return jars, native


def dex_libraries(sdk: AndroidSdk, jars: list[Path], work: Path, say=print) -> list[Path]:
    """The libraries as dex files, made once per set of jars (d8 takes a minute over 35 MiB of jars)."""
    names = "|".join(f"{jar.name}:{_sha256(jar)}" for jar in jars)
    key = hashlib.sha256(f"{names}|{MIN_SDK}".encode()).hexdigest()[:16]
    out = work / "steam-dex" / key
    if not (out / "done").is_file():
        shutil.rmtree(out.parent, ignore_errors=True)
        out.mkdir(parents=True)
        say(f"patcher app: turning {len(jars)} library jars into dex (once)")
        run([sdk.tool("d8"), "--release", "--min-api", str(MIN_SDK), "--lib", sdk.android_jar(), "--output", out, *jars],
            timeout=1800)
        (out / "done").write_text("ok", encoding="ascii")
    return sorted(out.glob("classes*.dex"), key=lambda path: (len(path.name), path.name))


def library_resources(jars: list[Path]) -> dict[str, bytes]:
    """What the libraries read through the class loader at run time: service lists and data files.

    Class files, signatures, build metadata and multi-release folders are left out; service lists of
    the same name are joined.
    """
    resources: dict[str, bytes] = {}
    skip = re.compile(r"(\.class$|/$|^META-INF/(MANIFEST\.MF|.*\.(SF|RSA|DSA|EC)|maven/|versions/|proguard/|"
                      r"com\.android\.tools/|.*\.kotlin_module$|.*\.version$|INDEX\.LIST|LICENSE|NOTICE|DEPENDENCIES)|"
                      r"^module-info|^DebugProbesKt\.bin$)")
    for jar in jars:
        with zipfile.ZipFile(jar) as archive:
            for info in archive.infolist():
                if skip.search(info.filename):
                    continue
                data = archive.read(info)
                if info.filename.startswith("META-INF/services/") and info.filename in resources:
                    data = resources[info.filename].rstrip() + bytes([10]) + data
                resources[info.filename] = data
    return resources


# ---- the build ----

def find_javac() -> str:
    """A ``javac`` of JDK 17 or later: JAVA_HOME's, the one on PATH, or an installed Temurin 17."""
    candidates = []
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]) / "bin" / "javac")
    if shutil.which("javac"):
        candidates.append(Path(shutil.which("javac")))
    if os.name == "nt":
        candidates += sorted(Path("C:/Program Files/Eclipse Adoptium").glob("jdk-17*/bin/javac.exe"))
    for candidate in candidates:
        for path in (candidate, candidate.with_suffix(".exe")):
            if not path.is_file():
                continue
            try:
                version = run([path, "-version"])
            except (ToolError, OSError):
                continue
            match = re.search(r"javac (\d+)", version)
            if match and int(match.group(1)) >= 17:
                return str(path)
    raise ToolError("javac of a JDK 17 or later not found (set JAVA_HOME)")


def _clang(sdk: AndroidSdk) -> Path:
    prebuilt = sdk.ndk() / "toolchains" / "llvm" / "prebuilt"
    for host in sorted(prebuilt.iterdir()) if prebuilt.is_dir() else []:
        for name in ("clang.exe", "clang"):
            if (host / "bin" / name).is_file():
                return host / "bin" / name
    raise ToolError(f"no clang under {prebuilt}")


def build_native(sdk: AndroidSdk, work: Path, abi: str) -> list[Path]:
    """Compile the launcher and the stand-in tool for one ABI (16 KiB pages, position independent)."""
    out_dir = work / "native" / abi
    out_dir.mkdir(parents=True, exist_ok=True)
    clang = _clang(sdk)
    built = []
    for source, name in NATIVE_TOOLS.items():
        out = out_dir / name
        run([clang, f"--target={ABIS[abi]}{MIN_SDK}", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIE", "-pie",
             "-Wl,-z,max-page-size=16384", "-o", out, PATCHER_DIR / "native" / source])
        built.append(out)
    return built


def _link(sdk: AndroidSdk, work: Path, manifest: Path, resources: Path | None, assets: Path | None,
          gen: Path | None, debuggable: bool, name: str) -> Path:
    args = [sdk.tool("aapt2"), "link", "-o", work / name, "--manifest", manifest, "-I", sdk.android_jar(),
            "--version-code", str(VERSION_CODE), "--version-name", VERSION_NAME,
            "--min-sdk-version", str(MIN_SDK), "--target-sdk-version", str(TARGET_SDK)]
    if gen is not None:
        args += ["--java", gen]
    if assets is not None:
        args += ["-A", assets]
    if debuggable:
        args.append("--debug-mode")
    if resources is not None:
        compiled = work / f"{name}.res.zip"
        compiled.unlink(missing_ok=True)
        run([sdk.tool("aapt2"), "compile", "--dir", resources, "-o", compiled])
        args.append(compiled)
    (work / name).unlink(missing_ok=True)
    run(args)
    return work / name


def bundle_files(bundle: Path | None, abi: str) -> dict | None:
    """What a tool bundle holds for ``abi``: its programs, its archive and its id; None if there is none."""
    folder = None if bundle is None else bundle / abi
    if folder is None or not (folder / "bundle.json").is_file():
        return None
    report = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    return {"id": report["id"], "archive": folder / report["archive"], "programs": sorted((folder / "lib").glob("lib*.so")),
            "report": report}


def ensure_gradle(dest: Path | None = None, say=print, opener=None) -> Path:
    """The pinned Gradle distribution, unpacked under ``tools/gradle`` (once); returns its launcher.

    The zip is checked against the pinned SHA-256 sum before it is unpacked; a wrong one is deleted.
    """
    dest = dest or GRADLE_DIR
    home = dest / f"gradle-{GRADLE_VERSION}"
    launcher = home / "bin" / ("gradle.bat" if os.name == "nt" else "gradle")
    if launcher.is_file() and (home / ".k2c-checked").is_file():
        return launcher
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / f"gradle-{GRADLE_VERSION}-bin.zip"
    if not archive.is_file() or _sha256(archive) != GRADLE_SHA256:
        say(f"patcher app: fetching Gradle {GRADLE_VERSION}")
        partial = archive.with_suffix(".part")
        opener = opener or (lambda url: urllib.request.urlopen(url, timeout=300))
        with opener(GRADLE_URL) as response, open(partial, "wb") as handle:
            shutil.copyfileobj(response, handle)
        if _sha256(partial) != GRADLE_SHA256:
            partial.unlink()
            raise ToolError(f"Gradle {GRADLE_VERSION}: the downloaded file does not have the pinned SHA-256 sum")
        partial.replace(archive)
    shutil.rmtree(home, ignore_errors=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(dest)
    if os.name != "nt":
        launcher.chmod(0o755)
    if not launcher.is_file():
        raise ToolError(f"Gradle {GRADLE_VERSION}: {launcher} is not in the distribution")
    (home / ".k2c-checked").write_text(GRADLE_SHA256, encoding="ascii")
    archive.unlink()
    return launcher


def java_home() -> Path:
    """The JDK (17 or later) Gradle runs on: the one ``find_javac`` finds."""
    return Path(find_javac()).resolve().parents[1]


def generated_layout(sdk: AndroidSdk, work: Path, abis: tuple[str, ...], bundle: Path | None,
                     embed_archive: bool, say=print, browser: bool = True) -> tuple[Path, dict[str, dict]]:
    """Lay out what the Gradle project takes from outside its source tree; returns (folder, bundled).

    ``jniLibs/<abi>/``: the launchers built here and the tool bundle's programs. ``assets/``: the
    tool archive (stored as it is), its id and the notices of what it holds. Without ``browser``
    the browser build's own programs (Node.js and wasm-opt, about 50 MB) stay out: no stage that
    such an app can run uses them.
    """
    from .patcherbundle import WEB_EXECUTABLES
    generated = work / "generated"
    shutil.rmtree(generated, ignore_errors=True)
    (generated / "assets").mkdir(parents=True)
    bundled: dict[str, dict] = {}
    for abi in abis:
        libs = generated / "jniLibs" / abi
        libs.mkdir(parents=True)
        taken = set()
        for library in build_native(sdk, work, abi):
            shutil.copy2(library, libs / library.name)
            taken.add(library.name)
        tools = bundle_files(bundle, abi)
        if tools is None:
            continue
        programs = [program for program in tools["programs"] if browser or program.name not in WEB_EXECUTABLES]
        for program in programs:
            if program.name in taken:
                raise ToolError(f"the tool bundle and the app both have {program.name}")
            shutil.copy2(program, libs / program.name)
        bundled[abi] = {"id": tools["id"], "programs": [program.name for program in programs],
                        "archive": embed_archive}
        if embed_archive:
            say(f"patcher app: the tool archive for {abi} ({tools['archive'].stat().st_size / 2**20:.0f} MiB)")
            shutil.copy2(tools["archive"], generated / "assets" / tools["archive"].name)
            (generated / "assets" / f"tools-{abi}.id").write_bytes(tools["id"].encode("ascii"))
            shutil.copy2(tools["archive"].parent / "NOTICES.txt", generated / "assets" / f"NOTICES-tools-{abi}.txt")
    return generated, bundled


def gradle_dirs(work: Path) -> dict[str, Path]:
    """Where Gradle writes for the work folder ``work``: build output (``app/`` holds the APK and
    the unit tests' results), project cache, Kotlin's folder."""
    work = Path(work).resolve()
    return {"build": work / "gradle-build", "project_cache": work / "gradle-project", "kotlin": work / "gradle-kotlin"}


def gradle(arguments: list, work: Path, say=print, properties: dict[str, str] | None = None,
           secrets: dict[str, str] | None = None, timeout: int = 3600) -> str:
    """Run the pinned Gradle on the patcher project. ``secrets`` are project properties passed by
    the environment, not on the command line.

    Everything Gradle writes for a build lives in the work folder (``gradle_dirs``): its build
    output, its project cache and Kotlin's own folder. Two builds with different work folders
    (the unit suite's temporary one and a device test's) can run at once without replacing each
    other's APK or breaking each other's incremental caches."""
    launcher = ensure_gradle(say=say)
    environment = dict(os.environ, JAVA_HOME=str(java_home()))
    for name, value in (secrets or {}).items():
        environment[f"ORG_GRADLE_PROJECT_{name}"] = value
    folders = gradle_dirs(work)
    argv = [launcher, "-p", PATCHER_DIR, "--console=plain", "--no-daemon", "--warning-mode=summary",
            "--project-cache-dir", folders["project_cache"]]
    argv += [f"-Pk2c.buildDir={folders['build'].as_posix()}", f"-Pkotlin.project.persistent.dir={folders['kotlin'].as_posix()}"]
    argv += [f"-P{name}={value}" for name, value in (properties or {}).items()]
    return run([*argv, *arguments], env=environment, timeout=timeout)


def patch_key_text(public_key: Path | None) -> str:
    """The base64 body of a PEM public key (what the app compares a patch bundle's signature with)."""
    if public_key is None:
        return ""
    lines = [line.strip() for line in public_key.read_text(encoding="ascii").splitlines()]
    body = "".join(line for line in lines if line and not line.startswith("-----"))
    if not re.fullmatch(r"[A-Za-z0-9+/=]{80,}", body):
        raise ToolError(f"{public_key} is not a PEM public key")
    return body


#: Where the password of the release keystore is read from (or a prompt asks for it).
KEY_PASSWORD_VARIABLE = "K2C_PATCHER_KEY_PASS"


def release_keystore(path: Path, alias: str, environ=None, prompt=getpass.getpass) -> apktool.Keystore:
    """The release PKCS#12 keystore. Its password comes from ``K2C_PATCHER_KEY_PASS`` or, without
    it, from ``prompt``; never from the command line, and it is never written to a log."""
    environ = os.environ if environ is None else environ
    path = Path(path)
    if not path.is_file():
        raise ToolError(f"no keystore at {path}")
    if not alias:
        raise ToolError("--keystore needs --key-alias: the name of the key in it")
    password = environ.get(KEY_PASSWORD_VARIABLE) or prompt(f"Password of {path.name} (or set {KEY_PASSWORD_VARIABLE}): ")
    if not password:
        raise ToolError(f"no password for {path.name}: set {KEY_PASSWORD_VARIABLE} or type it at the prompt")
    return apktool.Keystore(path.resolve(), alias, password)


def choose_signing(release: bool, keystore: apktool.Keystore | None, test_signing: bool, work: Path) -> tuple[apktool.Keystore, str]:
    """The key an APK is signed with and what it is ("release" or "test").

    A release (not debuggable) is for players: it is signed with the release keystore, and the
    throwaway key of the work folder is refused unless ``test_signing`` says the APK is not for
    players. A test build takes the throwaway key unless a keystore is given.
    """
    if keystore is not None:
        return keystore, "release"
    if release and not test_signing:
        raise ToolError("a release build is signed with the release key: give --keystore PATH --key-alias NAME "
                        f"(the password in {KEY_PASSWORD_VARIABLE} or at the prompt), or --test-signing for an APK "
                        "that is not for players")
    return apktool.ensure_keystore(Path(work) / "debug-key"), "test"


def check_keystore(keystore: apktool.Keystore) -> None:
    """Fail early, with a plain message, when the alias is not in the keystore or the password is wrong."""
    keytool = shutil.which("keytool") or str(java_home() / "bin" / ("keytool.exe" if os.name == "nt" else "keytool"))
    environment = dict(os.environ, K2C_KS_CHECK=keystore.password)
    try:
        run([keytool, "-list", "-keystore", keystore.path, "-storepass:env", "K2C_KS_CHECK", "-alias", keystore.alias],
            env=environment, timeout=120)
    except ToolError:
        raise ToolError(f"{keystore.path.name}: the password is wrong or there is no key called {keystore.alias!r}") from None


def certificate_sha256(apksigner_report: str) -> str:
    """The SHA-256 of the first signer's certificate in ``apksigner verify --print-certs`` output."""
    match = re.search(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]{64})", apksigner_report)
    return match.group(1).lower() if match else ""


def build(out: Path, work: Path, abis: tuple[str, ...] = ("x86_64", "arm64-v8a"), debuggable: bool = True,
          sdk: AndroidSdk | None = None, say=print, bundle: Path | None = None, embed_archive: bool = True,
          patch_key: Path | None = None, release_url: str = "", tasks: tuple[str, ...] = (),
          gradle_arguments: tuple[str, ...] = (), update_check: bool = True,
          keystore: apktool.Keystore | None = None, test_signing: bool = False, browser: bool = True) -> dict:
    """Build and sign the patcher APK with Gradle. Returns what it holds (for the caller and the tests).

    ``bundle``: the folder of a tool bundle (``k2c/patcherbundle.py``). Its programs go into
    ``lib/<abi>/``; its archive goes into the assets, stored as it is, unless ``embed_archive`` is
    off (the test build then takes a sideloaded archive, see ``sideload``). ``update_check`` off
    makes the version check start switched off (test builds: no request to any real server).
    ``browser`` (on by default since the browser build and Both were proven on the emulator) lets the
    player choose them in step 1; off, step 1 shows them as not available and the APK carries no
    browser programs.
    ``keystore``: the release key (``release_keystore``); without it a release is refused unless
    ``test_signing`` (see ``choose_signing``).
    """
    if not debuggable and keystore is None and not test_signing:
        choose_signing(True, None, False, work)          # refuses before anything is built
    sdk = sdk or AndroidSdk.locate()
    for abi in abis:
        if abi not in ABIS:
            raise ToolError(f"unknown ABI {abi}; known: {', '.join(ABIS)}")
    load_pipeline()            # a broken pipeline.json fails the build, not the app's first start
    for other in sorted(ASSETS_DIR.glob("pipeline-*.json")):
        load_pipeline(other)
    device_class(4.0, 4)
    # Absolute: Gradle reads the folders and the key below relative to the app's own folder.
    work, out = Path(work).resolve(), Path(out).resolve()
    work.mkdir(parents=True, exist_ok=True)

    say(f"patcher app: native tools for {', '.join(abis)}")
    generated, bundled = generated_layout(sdk, work, abis, bundle, embed_archive, say, browser=browser)
    depot = DATA_DIR / f"depot-{GAME_MANIFEST}.json"
    game_version = json.loads(depot.read_text(encoding="utf-8"))["game_version"]
    shutil.copy2(depot, generated / "assets" / "depot.json")
    keystore, signed_with = choose_signing(not debuggable, keystore, test_signing, work)
    if signed_with == "release":
        check_keystore(keystore)
    variant = "debug" if debuggable else "release"
    say(f"patcher app: Gradle, the {variant} build")
    local = PATCHER_DIR / "local.properties"
    local.write_text("sdk.dir=" + str(sdk.root).replace("\\", "/") + "\n", encoding="utf-8")
    from .build import PORT_VERSION
    properties = {"k2c.generated": generated.as_posix(), "k2c.abis": ",".join(abis), "k2c.version": VERSION_NAME,
                  "k2c.versionCode": str(VERSION_CODE), "k2c.keystore": Path(keystore.path).as_posix(),
                  "k2c.keyAlias": keystore.alias, "k2c.patchVersion": PORT_VERSION, "k2c.gameVersion": game_version,
                  "k2c.patchKey": patch_key_text(patch_key), "k2c.releaseUrl": release_url,
                  "k2c.updateCheck": "on" if update_check else "off", "k2c.browser": "on" if browser else "off"}
    log = gradle([*gradle_arguments, *tasks, f":app:assemble{variant.capitalize()}"], work, say, properties=properties,
                 secrets={"k2c.keystorePassword": keystore.password})
    (work / "gradle.log").write_text(log, encoding="utf-8")
    made = gradle_dirs(work)["build"] / "app" / "outputs" / "apk" / variant / f"app-{variant}.apk"
    if not made.is_file():
        raise ToolError(f"Gradle did not leave {made}")
    certificate = certificate_sha256(packer.verify(sdk, made))
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(made, out)
    say(f"patcher app: {out} ({out.stat().st_size / 1024:.0f} KiB)")
    return {"apk": str(out), "bytes": out.stat().st_size, "abis": list(abis), "debuggable": debuggable,
            "package": PACKAGE, "stages": [stage["id"] for stage in load_pipeline()], "tools": bundled,
            "gradle": GRADLE_VERSION, "patch_version": PORT_VERSION, "game_version": game_version,
            "patch_key": bool(patch_key), "update_check": update_check, "browser": browser,
            "signing": {"key": signed_with, "alias": keystore.alias, "certificate_sha256": certificate}}


def sideload(sdk: AndroidSdk, serial: str, bundle: Path, abi: str, say=print) -> str:
    """Push a tool archive to the test build's sideload folder; the app unpacks it at its next use."""
    tools = bundle_files(bundle, abi)
    if tools is None:
        raise ToolError(f"no tool bundle for {abi} in {bundle} (python -m k2c.patcherbundle build --abi {abi})")
    environment = dict(os.environ, MSYS_NO_PATHCONV="1")
    run([sdk.adb, "-s", serial, "shell", f"mkdir -p {SIDELOAD_DIR} && rm -f {SIDELOAD_DIR}/tools-{abi}.*"], env=environment)
    say(f"patcher app: pushing {tools['archive'].name} ({tools['archive'].stat().st_size / 2**20:.0f} MiB)")
    run([sdk.adb, "-s", serial, "push", tools["archive"], f"{SIDELOAD_DIR}/{tools['archive'].name}"], env=environment,
        timeout=1800)
    run([sdk.adb, "-s", serial, "shell", f"echo {tools['id']} > {SIDELOAD_DIR}/tools-{abi}.id"], env=environment)
    return tools["id"]


def build_payload(out: Path, work: Path, sdk: AndroidSdk | None = None) -> Path:
    """A tiny, real APK (no code) signed with the test key: what the install test hands to Android."""
    sdk = sdk or AndroidSdk.locate()
    work.mkdir(parents=True, exist_ok=True)
    manifest = work / "payload-manifest.xml"
    manifest.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{PAYLOAD_PACKAGE}">\n'
        '    <application android:label="K2C patcher test payload" android:hasCode="false" />\n'
        '</manifest>\n', encoding="utf-8")
    shell = _link(sdk, work, manifest, None, None, None, False, "payload-shell.apk")
    unsigned = work / "payload-unsigned.apk"
    with ApkZipWriter(unsigned) as archive:
        archive.add_archive(shell)
    out.parent.mkdir(parents=True, exist_ok=True)
    packer.sign(sdk, unsigned, out, apktool.ensure_keystore(work / "debug-key"))
    unsigned.unlink(missing_ok=True)
    return out


#: The game copy the patcher supports: Steam's macOS depot of the game and the manifest of the
#: version the patch is made for (what "download_depot 701160 701162 <manifest>" fetches).
GAME_APP = 701160
GAME_DEPOT = 701162
GAME_MANIFEST = "8192917642263231940"
DATA_DIR = REPO_ROOT / "k2c" / "data"
#: What of the depot the build reads: the game's data and the file that holds its version.
DEPOT_WANTED = ("KingdomTwoCrowns.app/Contents/Resources/Data/", "KingdomTwoCrowns.app/Contents/Info.plist")


#: Sections of a Steam depot manifest (each: magic, length, body) and the ones read here.
_MANIFEST_PAYLOAD = 0x71F617D0
_MANIFEST_METADATA = 0x1F4812BE
_MANIFEST_END = 0x32C415AB


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data):
            raise ToolError("Steam's manifest ends inside a number")
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def _fields(data: bytes):
    """The fields of a protobuf message as ``(number, value)``: numbers and byte strings."""
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        number, kind = key >> 3, key & 7
        if kind == 0:
            value, at = _varint(data, at)
        elif kind == 2:
            length, at = _varint(data, at)
            value, at = data[at:at + length], at + length
        elif kind == 1:
            value, at = data[at:at + 8], at + 8
        elif kind == 5:
            value, at = data[at:at + 4], at + 4
        else:
            raise ToolError("Steam's manifest has a field this reader does not know")
        yield number, value


def steam_manifest(path: Path) -> tuple[str, dict[str, tuple[int, str]]]:
    """Steam's own manifest of a depot, as Steam keeps it after ``download_depot``
    (``steamapps/depotcache/<depot>_<manifest>.manifest``): its manifest id, and the size and SHA-1
    of every file by name (``/`` between folders). Only the names, sizes and sums are read."""
    data = Path(path).read_bytes()
    if data[:2] == b"PK":
        with zipfile.ZipFile(path) as archive:
            data = archive.read(archive.namelist()[0])
    manifest, encrypted, files, at = "", False, {}, 0
    while at + 8 <= len(data):
        magic, length = struct.unpack_from("<II", data, at)
        if magic == _MANIFEST_END:
            break
        body, at = data[at + 8:at + 8 + length], at + 8 + length
        if magic == _MANIFEST_PAYLOAD:
            for number, mapping in _fields(body):
                if number == 1:
                    entry = {key: value for key, value in _fields(mapping) if key in (1, 2, 3, 5)}
                    if entry.get(3, 0) & 64:  # a folder
                        continue
                    name = bytes(entry.get(1, b"")).decode("utf-8", "replace").replace("\\", "/")
                    files[name] = (entry.get(2, 0), bytes(entry.get(5, b"")).hex())
        elif magic == _MANIFEST_METADATA:
            meta = dict(_fields(body))
            manifest, encrypted = str(meta.get(2, "")), bool(meta.get(4, 0))
    if not files or not manifest:
        raise ToolError(f"{path} is not a Steam depot manifest")
    if encrypted:
        raise ToolError(f"{path} has encrypted file names: give the one in Steam's depotcache folder")
    return manifest, files


def _sums(path: Path) -> tuple[str, str]:
    """SHA-1 and SHA-256 of a file, read once."""
    sha1, sha256 = hashlib.sha1(), hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha1.update(block)
            sha256.update(block)
    return sha1.hexdigest(), sha256.hexdigest()


def depot_list(depot: Path, game_version: str, manifest: str = GAME_MANIFEST, steam: Path | None = None) -> dict:
    """The expected files of a game copy: names, sizes and SHA-256 sums, nothing of their content.

    ``depot`` is the folder that holds ``KingdomTwoCrowns.app``. The app checks a copy the player
    brought against this list (the "download it yourself" route of the flow), and a copy it
    downloaded from Steam. ``steam`` is Steam's own manifest of that version
    (``steamapps/depotcache/701162_<manifest>.manifest``): every listed file must have the size and
    SHA-1 Steam gives it. A copy that Steam updated in place from an earlier download can keep old
    bytes at the end of a file that got smaller (seen with 2.5.0 to 2.5.3), and a list made from it
    would refuse every correct download.
    """
    files, wrong = [], []
    steam_manifest_id, steam_files = steam_manifest(steam) if steam is not None else (manifest, None)
    if steam_files is not None and steam_manifest_id != str(manifest):
        raise ToolError(f"{steam} is Steam's manifest {steam_manifest_id}, not {manifest}")
    for path in sorted(depot.rglob("*")):
        relative = path.relative_to(depot).as_posix()
        if path.is_file() and relative.startswith(DEPOT_WANTED):
            size = path.stat().st_size
            sha1, sha256 = _sums(path)
            if steam_files is not None and steam_files.get(relative) != (size, sha1):
                wrong.append(relative)
            files.append({"path": relative, "size": size, "sha256": sha256})
    if not any(item["path"].endswith("/Managed/Assembly-CSharp.dll") for item in files):
        raise ToolError(f"{depot} does not hold the game's macOS build")
    if wrong:
        raise ToolError(f"{len(wrong)} files of {depot} are not the ones in Steam's manifest {manifest}: "
                        + ", ".join(wrong[:5]) + (f" and {len(wrong) - 5} more" if len(wrong) > 5 else "")
                        + ". Steam can leave old bytes at the end of a file when it updates an earlier download: "
                          "delete steamapps/content/app_701160 and run download_depot again.")
    return {"version": 1, "app": GAME_APP, "depot": GAME_DEPOT, "manifest": manifest, "game_version": game_version,
            "note": "Names, sizes and SHA-256 sums of the files a build reads from Steam's macOS depot of the game. "
                    "No content of the game is in this file.",
            "bytes": sum(item["size"] for item in files), "files": files}


def write_depot_list(depot: Path, game_version: str, steam: Path, manifest: str = GAME_MANIFEST) -> Path:
    out = DATA_DIR / f"depot-{manifest}.json"
    text = json.dumps(depot_list(depot, game_version, manifest, steam), indent=0) + chr(10)
    out.write_bytes(text.encode("utf-8"))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c patcherapp", description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "dist" / "k2c-patcher-debug.apk")
    parser.add_argument("--work", type=Path, default=REPO_ROOT / "work" / "patcher-app")
    parser.add_argument("--abi", action="append", choices=sorted(ABIS), help="ABI to include (repeatable; default: all)")
    parser.add_argument("--release", action="store_true", help="not debuggable (tests need the debuggable build)")
    parser.add_argument("--install", metavar="SERIAL", help="install the APK on this device afterwards")
    parser.add_argument("--tools", action="store_true",
                        help="take the build tools along: the programs and the archive of work/patcher-app/bundle")
    parser.add_argument("--bundle", type=Path, default=BUNDLE_DIR, help="the tool bundle's folder (with --tools)")
    parser.add_argument("--no-archive", action="store_true",
                        help="with --tools: only the programs; the archive is sideloaded (test build)")
    parser.add_argument("--sideload", metavar="SERIAL", help="push the tool archive of the first ABI to this device")
    parser.add_argument("--patch-key", type=Path, metavar="PEM",
                        help="the public key patch bundles must be signed with (none: the app accepts no downloaded patch)")
    parser.add_argument("--release-url", default="", help="where the app asks for release.json (default: nowhere)")
    parser.add_argument("--no-update-check", action="store_true",
                        help="the version check starts off (test builds: they must ask no real server)")
    parser.add_argument("--keystore", type=Path, metavar="P12",
                        help=f"sign with this PKCS#12 keystore (the release key); its password from {KEY_PASSWORD_VARIABLE} or a prompt")
    parser.add_argument("--key-alias", default="", help="with --keystore: the name of the key in it")
    parser.add_argument("--test-signing", action="store_true",
                        help="let a release be signed with the throwaway test key (an APK that is not for players)")
    parser.add_argument("--browser", action=argparse.BooleanOptionalAction, default=True,
                        help="offer the browser build and Both in step 1 (default: on; --no-browser leaves out "
                             "its programs and shows the two as not in this version)")
    parser.add_argument("--unit-tests", action="store_true", help="also run the app's unit tests")
    parser.add_argument("--write-verification", action="store_true",
                        help="write gradle/verification-metadata.xml anew from what this build downloads")
    parser.add_argument("--depot-list", type=Path, metavar="DEPOT",
                        help="write k2c/data/depot-<manifest>.json from this copy of the game and stop")
    parser.add_argument("--game-version", default="", help="with --depot-list: the game's version")
    parser.add_argument("--steam-manifest", type=Path, metavar="FILE",
                        help="with --depot-list: Steam's manifest of that version "
                             "(steamapps/depotcache/701162_<manifest>.manifest); every file is checked against it")
    args = parser.parse_args(argv)
    try:
        if args.depot_list:
            if not args.game_version:
                raise ToolError("--depot-list needs --game-version")
            if args.steam_manifest is None:
                raise ToolError("--depot-list needs --steam-manifest: a list is made only from a copy that matches Steam's")
            print(write_depot_list(args.depot_list, args.game_version, args.steam_manifest))
            return 0
        if args.key_alias and args.keystore is None:
            raise ToolError("--key-alias needs --keystore")
        release_key = release_keystore(args.keystore, args.key_alias) if args.keystore is not None else None
        if args.release and release_key is None and not args.test_signing:
            choose_signing(True, None, False, args.work)
        sdk = AndroidSdk.locate()
        report = build(args.out, args.work, tuple(args.abi or ABIS), debuggable=not args.release, sdk=sdk,
                       keystore=release_key, test_signing=args.test_signing,
                       bundle=args.bundle if args.tools else None, embed_archive=not args.no_archive,
                       patch_key=args.patch_key, release_url=args.release_url, update_check=not args.no_update_check,
                       browser=args.browser,
                       tasks=(":app:testDebugUnitTest",) if args.unit_tests else (),      # the one variant that has unit tests
                       gradle_arguments=("--write-verification-metadata", "sha256") if args.write_verification else ())
        if args.install:
            print(run([sdk.adb, "-s", args.install, "install", "-r", args.out], timeout=1800).strip())
        if args.sideload:
            report["sideloaded"] = sideload(sdk, args.sideload, args.bundle, (args.abi or list(ABIS))[0])
    except ToolError as error:
        print(f"k2c patcherapp: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
