# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the Java and resource side of the APK without Gradle.

Three small pieces surround the native player in an Android build:

* ``classes.dex``: Unity's player classes (``classes.jar`` from the user's Unity install),
  Unity's stock activity (shipped as source in the same install, compiled here) and the
  port's own activity from ``port/android-shell/java``;
* the binary manifest and resources, linked by aapt2 from ``port/android-shell/``;
* nothing else: no Gradle, no support libraries.
"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from string import Template
from xml.sax.saxutils import escape

from . import layout
from .androidsdk import AndroidSdk, ToolError, run
from .unity import REPO_ROOT, UnityEditor

SHELL_DIR = layout.ANDROID_SHELL
MIN_SDK = 25          # what Unity 6000.3's Android player is built for
TARGET_SDK = 36


def build_dex(sdk: AndroidSdk, editor: UnityEditor, work: Path) -> Path:
    """Compile the activities and convert them, with Unity's player classes, to ``classes.dex``."""
    javac = shutil.which("javac")
    if not javac:
        raise ToolError("javac not found (a JDK 17 is required)")
    classes_jar = editor.android_classes_jar()
    unity_activity = editor.android_player / "Source" / "com" / "unity3d" / "player" / "UnityPlayerActivity.java"
    for required in (classes_jar, unity_activity):
        if not required.is_file():
            raise ToolError(f"{required} is missing from the Unity install")
    shutil.rmtree(work, ignore_errors=True)
    classes_out = work / "classes"
    classes_out.mkdir(parents=True)
    sources = [unity_activity] + sorted((SHELL_DIR / "java").rglob("*.java"))
    run([javac, "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-nowarn",
         "-bootclasspath", sdk.android_jar(), "-classpath", classes_jar, "-d", classes_out, *sources])
    compiled = work / "shell-classes.jar"
    with zipfile.ZipFile(compiled, "w", zipfile.ZIP_STORED) as jar:
        for path in sorted(classes_out.rglob("*.class")):
            jar.write(path, path.relative_to(classes_out).as_posix())
    dex_out = work / "dex"
    dex_out.mkdir()
    run([sdk.tool("d8"), "--release", "--min-api", str(MIN_SDK), "--lib", sdk.android_jar(),
         "--output", dex_out, classes_jar, compiled])
    dex = dex_out / "classes.dex"
    if not dex.is_file():
        raise ToolError(f"d8 produced no classes.dex in {dex_out}")
    if (dex_out / "classes2.dex").exists():
        raise ToolError("d8 produced more than one dex file; the packer expects a single one")
    return dex


def link_shell(sdk: AndroidSdk, work: Path, package: str, label: str, version_code: int, version_name: str,
               game_version: str = "") -> Path:
    """Link the manifest and resources into a small APK that the packer then extends.

    ``version_name`` is the patch version; with a game version the app is named ``GAME-PATCH``
    (``2.5.0-0.1.0``), which is what Android's app details and the Mod page show. Beside the APK,
    ``shell.json`` (``k2c/version.py`` ``shell_record``) says what was linked into it."""
    import json
    from . import version
    work.mkdir(parents=True, exist_ok=True)
    patch = version_name
    if game_version and game_version != "unknown" and patch.startswith(game_version + "-"):
        patch = patch[len(game_version) + 1:]
    record = version.shell_record(game_version, patch, version_code)
    version_name = record["version_name"]
    manifest = work / "AndroidManifest.xml"
    template = Template((SHELL_DIR / "AndroidManifest.xml").read_text(encoding="utf-8"))
    manifest.write_text(template.substitute(package=package, label=escape(label, {'"': "&quot;"}),
                                            game_version=escape(game_version, {'"': "&quot;"})), encoding="utf-8")
    compiled = work / "res-compiled.zip"
    compiled.unlink(missing_ok=True)
    run([sdk.tool("aapt2"), "compile", "--dir", SHELL_DIR / "res", "-o", compiled])
    out = work / "shell.apk"
    out.unlink(missing_ok=True)
    run([sdk.tool("aapt2"), "link", "-o", out, "--manifest", manifest, "-I", sdk.android_jar(),
         "--version-code", str(version_code), "--version-name", version_name,
         "--min-sdk-version", str(MIN_SDK), "--target-sdk-version", str(TARGET_SDK), compiled])
    (work / version.SHELL_RECORD).write_text(json.dumps(record, indent=1) + chr(10), encoding="utf-8")
    return out
