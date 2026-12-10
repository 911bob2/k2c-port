# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assemble, align, sign and verify an APK with the Android SDK build-tools.

The APK is built in three steps so that multi-gigabyte game data never passes through
aapt2: aapt2 links only the manifest and resources, the payload (dex, native libraries,
assets) is appended with Python's zip writer, then zipalign and apksigner finish the file.
"""
from __future__ import annotations

import os
import secrets
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .androidsdk import AndroidSdk, ToolError, run

# Android's package parser does not read zip64; an APK must stay a classic zip.
MAX_APK_BYTES = 0xFFFFFFFF
MAX_APK_ENTRIES = 0xFFFF

# Already-compressed or memory-mapped content is stored, everything else deflated.
STORED_SUFFIXES = (".so", ".ress", ".resource", ".assets", ".bundle", ".unity3d", ".png", ".jpg",
                   ".ogg", ".mp3", ".mp4", ".webm", ".dat", ".arsc")


@dataclass
class Keystore:
    path: Path
    alias: str
    password: str


def _private(path: Path, mode: int) -> None:
    """Owner-only permissions where the system has them (a no-op on Windows)."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def ensure_keystore(directory: Path, legacy: Path | None = None) -> Keystore:
    """Create (once) and return a local signing key for sideloaded builds.

    The key and its generated password live only in `directory`, which is outside version
    control. It is a per-machine key: builds signed with it update each other, and nobody
    else can produce an update for them. The key cannot be recreated, so a folder that holds
    only half of it is an error to look at, never a reason to make a new key silently: an APK
    signed with a new key does not install over the old one.

    `legacy` is a folder an earlier version kept the key in; a complete key found there is
    moved to `directory`.
    """
    names = ("k2c-local.keystore", "k2c-local.pass")
    store, secret_file, alias = directory / names[0], directory / names[1], "k2c"
    if legacy is not None and not store.exists() and not secret_file.exists()             and all((legacy / name).is_file() for name in names):
        directory.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.move(str(legacy / name), str(directory / name))
    directory.mkdir(parents=True, exist_ok=True)
    _private(directory, 0o700)
    if store.is_file() and secret_file.is_file():
        _private(store, 0o600)
        _private(secret_file, 0o600)
        return Keystore(store, alias, secret_file.read_text(encoding="ascii").strip())
    if store.exists() or secret_file.exists():
        present, missing = (store, secret_file) if store.exists() else (secret_file, store)
        raise ToolError(
            f"the signing key in {directory} is incomplete: {present.name} is there, {missing.name} is not. "
            "Restore the missing file from a backup. Only if it is lost for good, delete the other one too; the next "
            "build then makes a new key, and its APK will not install over one signed with the old key "
            "(export your saves on the phone first, uninstall, install, import).")
    keytool = shutil.which("keytool")
    if not keytool:
        raise ToolError("keytool not found (a JDK is required to create the signing key)")
    password = secrets.token_urlsafe(24)
    # The password goes through the environment, not the command line, where other users could read it.
    run([keytool, "-genkeypair", "-keystore", store, "-storepass:env", "K2C_KS_PASS", "-keypass:env", "K2C_KS_PASS",
         "-alias", alias, "-keyalg", "RSA", "-keysize", "2048", "-validity", "10950",
         "-dname", "CN=k2c local build", "-storetype", "PKCS12"], env=dict(os.environ, K2C_KS_PASS=password))
    _private(store, 0o600)
    descriptor = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as out:
        out.write(password)
    return Keystore(store, alias, password)


def link_manifest(sdk: AndroidSdk, manifest: Path, out_apk: Path, version_code: int, version_name: str,
                  min_sdk: int, target_sdk: int, resources_dir: Path | None = None, work: Path | None = None) -> None:
    """Produce a base APK holding the compiled manifest and resources."""
    cmd = [sdk.tool("aapt2"), "link", "-o", out_apk, "--manifest", manifest, "-I", sdk.android_jar(),
           "--version-code", str(version_code), "--version-name", version_name,
           "--min-sdk-version", str(min_sdk), "--target-sdk-version", str(target_sdk)]
    if resources_dir is not None and resources_dir.is_dir():
        compiled = (work or out_apk.parent) / "res-compiled.zip"
        run([sdk.tool("aapt2"), "compile", "--dir", resources_dir, "-o", compiled])
        cmd += [compiled]
    run(cmd)


def add_payload(apk: Path, entries: list[tuple[Path, str]]) -> None:
    """Append files to an APK. `entries` are (source file, path inside the APK)."""
    with zipfile.ZipFile(apk, "a", allowZip64=False) as archive:
        existing = set(archive.namelist())
        for source, arcname in entries:
            arcname = arcname.replace("\\", "/")
            if arcname in existing:
                raise ToolError(f"duplicate APK entry: {arcname}")
            existing.add(arcname)
            stored = arcname.lower().endswith(STORED_SUFFIXES)
            archive.write(source, arcname, compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED,
                          compresslevel=None if stored else 6)
        count = len(existing)
    if count > MAX_APK_ENTRIES:
        raise ToolError(f"APK has {count} entries; the limit without zip64 is {MAX_APK_ENTRIES}")
    if apk.stat().st_size > MAX_APK_BYTES:
        raise ToolError(f"APK is {apk.stat().st_size:,} bytes; the limit without zip64 is {MAX_APK_BYTES:,}")


def align_and_sign(sdk: AndroidSdk, unsigned: Path, out_apk: Path, keystore: Keystore) -> None:
    """zipalign (4-byte entries, 16 KiB native libraries) and sign with APK signature v2+v3."""
    aligned = out_apk.with_suffix(".aligned.apk")
    aligned.unlink(missing_ok=True)
    run([sdk.tool("zipalign"), "-P", "16", "-f", "4", unsigned, aligned])
    out_apk.unlink(missing_ok=True)
    env = dict(os.environ, K2C_KS_PASS=keystore.password)
    run([sdk.tool("apksigner"), "sign", "--ks", keystore.path, "--ks-key-alias", keystore.alias,
         "--ks-pass", "env:K2C_KS_PASS", "--key-pass", "env:K2C_KS_PASS",
         "--v1-signing-enabled", "false", "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
         "--out", out_apk, aligned], env=env)
    aligned.unlink(missing_ok=True)
    Path(str(out_apk) + ".idsig").unlink(missing_ok=True)


def verify(sdk: AndroidSdk, apk: Path) -> str:
    """Return apksigner's verification report; raises ToolError if the APK does not verify."""
    run([sdk.tool("zipalign"), "-c", "-P", "16", "4", apk])
    return run([sdk.tool("apksigner"), "verify", "--verbose", "--print-certs", apk])


def badging(sdk: AndroidSdk, apk: Path) -> str:
    return run([sdk.tool("aapt2"), "dump", "badging", apk])
