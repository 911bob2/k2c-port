# SPDX-License-Identifier: AGPL-3.0-or-later
"""Put the pieces of the port into one APK and sign it.

Layout (the same as a Unity Android build's):

    AndroidManifest.xml, resources.arsc, res/     from the linked shell APK
    classes.dex
    lib/<abi>/libmain.so, libunity.so             stock player from the Unity install
    lib/<abi>/libil2cpp.so                        the game's code, compiled by k2c.il2cpp
    assets/bin/Data/...                           converted game data
    assets/...                                    streaming assets
"""
from __future__ import annotations

import os
from pathlib import Path

from .androidsdk import AndroidSdk, ToolError, run
from .apk import Keystore
from .zipwriter import ApkZipWriter, check_alignment

NATIVE_ALIGNMENT = 16384
#: Small text-like data compresses well and is read once; everything else is stored so the
#: player can read it in place.
COMPRESSED_SUFFIXES = (".json", ".config", ".info", ".xml", ".txt")


def assemble(out_apk: Path, shell_apk: Path, dex: Path, native_libs: dict[str, list[Path]], data: Path,
             streaming: Path | None = None, extra: dict[str, bytes] | None = None) -> dict:
    """Write the unsigned APK. ``extra``: more entries by name (notices). Returns entry and byte counts."""
    out_apk.parent.mkdir(parents=True, exist_ok=True)
    entries = 0
    with ApkZipWriter(out_apk) as archive:
        archive.add_archive(shell_apk)
        archive.add_file(dex, "classes.dex", compress=True)
        for abi, libraries in sorted(native_libs.items()):
            for library in libraries:
                if not library.is_file():
                    raise ToolError(f"native library missing: {library}")
                archive.add_file(library, f"lib/{abi}/{library.name}", alignment=NATIVE_ALIGNMENT)
                entries += 1
        for root, prefix in ((data, "assets/bin/Data"), (streaming, "assets")):
            if root is None:
                continue
            for path in sorted(p for p in Path(root).rglob("*") if p.is_file()):
                name = f"{prefix}/{path.relative_to(root).as_posix()}"
                archive.add_file(path, name, compress=path.suffix.lower() in COMPRESSED_SUFFIXES)
                entries += 1
        for name, content in sorted((extra or {}).items()):
            archive.add_bytes(content, name, compress=True)
            entries += 1
    return {"entries": entries, "bytes": out_apk.stat().st_size}


def sign(sdk: AndroidSdk, unsigned: Path, out_apk: Path, keystore: Keystore) -> None:
    """Sign with APK signature schemes v2 and v3, keeping the alignment the packer wrote."""
    out_apk.unlink(missing_ok=True)
    env = dict(os.environ, K2C_KS_PASS=keystore.password)
    run([sdk.tool("apksigner"), "sign", "--ks", keystore.path, "--ks-key-alias", keystore.alias,
         "--ks-pass", "env:K2C_KS_PASS", "--key-pass", "env:K2C_KS_PASS",
         "--v1-signing-enabled", "false", "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
         "--alignment-preserved", "true", "--out", out_apk, unsigned], env=env, timeout=7200)
    Path(str(out_apk) + ".idsig").unlink(missing_ok=True)


def verify(sdk: AndroidSdk, apk: Path) -> str:
    """Check alignment and signature. Returns apksigner's report."""
    problems = check_alignment(apk, NATIVE_ALIGNMENT)
    if problems:
        raise ToolError("APK entries are not aligned: " + "; ".join(problems[:5]))
    return run([sdk.tool("apksigner"), "verify", "--verbose", "--print-certs", apk], timeout=7200)
