# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the Android APK from the user's own copy of the game: ``python -m k2c build``.

Steps, each skipped when its inputs have not changed since the last run:

1. find the game copy (Steam library) and the matching Unity editor, Android SDK and NDK;
2. patch the game's bytecode and compile the port's mod assembly;
3. compile the bytecode to ``libil2cpp.so`` with Unity's IL2CPP;
4. translate the shader programs and convert the game data for the Android player;
5. build the Java shell, assemble the APK, sign it with the local key and verify it.

Nothing from the game ends up in the repository: inputs are read from the user's Steam
library, intermediate files go to ``work/`` and the APK to ``dist/`` (both git-ignored).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import version
from .androidsdk import AndroidSdk, ToolError
from .env import ensure_python_packages, legacy_user_dir, user_dir

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The patch version and the Android version code that follows from it (k2c/version.py).
PORT_VERSION = version.PATCH_VERSION
VERSION_CODE = version.version_code()
DEFAULT_PACKAGE = "org.k2c.port"
DEFAULT_LABEL = "K2C Port"


def _digest(paths: list[Path], extra: str = "") -> str:
    digest = hashlib.sha256(extra.encode())
    for path in sorted(paths, key=lambda p: p.name):
        digest.update(path.name.encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class Steps:
    """Prints one line per step with its duration and keeps the timings for the build report."""

    def __init__(self, say):
        self.say, self.timings, self._started = say, {}, time.monotonic()

    def run(self, name: str, action):
        started = time.monotonic()
        self.say(f"[{time.monotonic() - self._started:6.0f}s] {name} ...")
        value = action()
        self.timings[name] = round(time.monotonic() - started, 1)
        return value


def _rtc_library(abi: str, wanted: bool | None, say=print) -> tuple[Path | None, str]:
    """The direct path's library for the APK, and a line saying why it is in or not.

    ``wanted`` None (the default) takes the library built for the ABI, and builds it first when
    it is not there (:func:`k2c.rtc.ensure_library`: the pinned sources are fetched, about a
    minute of compiling), so the one build command gives the whole product on a fresh checkout.
    Where that cannot be done (no network, no CMake or Ninja) or the library fails its checks,
    the APK is built without it and the build says so: the game then plays over the relay only.
    True requires the library; False leaves it out and fetches nothing.
    """
    if wanted is False:
        return None, "left out (--no-rtc or --no-mod); the game plays over the relay only"
    from . import rtc
    target = f"android-{abi}"
    library = rtc.built_library(target)
    if library is None:
        say(f"build: direct connections: libk2c_rtc.so is not built for {abi} yet. Fetching its pinned sources "
            "(libdatachannel, libjuice, usrsctp and plog from GitHub, Mbed TLS from its release page; "
            "about 170 MB) and building it; --no-rtc skips this")
        try:
            library = rtc.ensure_library(target, say=say)
        except ToolError as error:
            if wanted:
                raise ToolError(f"--with-rtc: libk2c_rtc.so could not be built for {abi}: {error}") from error
            return None, (f"libk2c_rtc.so could not be built for {abi} ({error}), left out; the game plays over "
                          f"the relay only (python -m k2c rtc build --target {target} to try again)")
    try:
        rtc.check_target(target)
        rtc.notices()
    except ToolError as error:
        if wanted:
            raise
        return None, f"libk2c_rtc.so for {abi} left out ({error}); the game plays over the relay only"
    return library, f"libk2c_rtc.so included ({library.stat().st_size} bytes, {library})"


def notice_assets(with_rtc: bool, source_url: str | None = None) -> dict[str, bytes]:
    """The APK's licence notices, by entry name: always the port's own (k2c/notices.py: its licence,
    where its source is, the third-party software in the APK), and with libk2c_rtc.so the licence
    texts of what the library links in (rtc.notices(), from the pinned sources)."""
    from . import notices, rtc
    assets = {notices.ASSET: notices.apk_notices(rtc=with_rtc, source=source_url)}
    if with_rtc:
        assets[rtc.NOTICES_ASSET] = rtc.notices()
    return assets


def build(out_apk: Path | None = None, work: Path | None = None, package: str = DEFAULT_PACKAGE,
          label: str = DEFAULT_LABEL, abi: str = "arm64-v8a", graphics: str = "vulkan",
          game: Path | None = None, unity: Path | None = None, with_mod: bool = True,
          with_shaders: bool = True, relay: str | None = None, with_rtc: bool | None = None,
          source_url: str | None = None, say=print, native_driver: str = "bee",
          release_url: str | None = None) -> dict:
    from . import androiddata, androidshell, apk, il2cpp, notices, package as packer, steam
    from .unity import UnityEditor, data_unity_version

    # Where players can get the port's source (the notices name it); checked before the long steps.
    source_url = notices.source_location(notices.load(), source_url)
    steps = Steps(say)
    work = Path(work or REPO_ROOT / "work" / "build")
    work.mkdir(parents=True, exist_ok=True)

    copy = steam.find_copy([Path(game)] if game else None)
    if copy is None or copy.macos_data is None or copy.macos_managed is None:
        raise ToolError(
            "The game's macOS build was not found in your Steam library. It is the build whose code can be "
            "compiled for Android. In Steam, open the console (Win+R, steam://open/console) and run\n"
            f"    download_depot {steam.APP_ID} {steam.DEPOT_MACOS}\n"
            "then run this command again.")
    data = copy.macos_data
    unity_version = data_unity_version(data)
    editor = UnityEditor.locate(unity_version, unity)
    sdk = AndroidSdk.locate()
    ndk = sdk.ndk(editor.expected_ndk)
    game_version = copy.macos_version() or "unknown"
    say(f"build: game {game_version} (Unity {unity_version}), editor {editor.data}, NDK {ndk.name}, "
        f"owned DLC {copy.owned_dlc_app_ids or 'none'}")

    # 2. patches and mod
    overrides: dict[str, Path] = {}
    mod_summary = None
    mod = importlib.import_module("k2c.mod") if with_mod else None
    if mod is None:
        say("build: --no-mod given, building the unmodified game code (it will not get past its Steam check)")
    if mod is not None:
        mod_summary = steps.run("patch game code and build the mod", lambda: mod.build_patched(
            copy.macos_managed, editor.android_engine_assemblies, work / "mod", copy.owned_dlc_app_ids,
            relay_url=relay, game_version=copy.macos_version(), release_url=release_url))
        # Only what the patcher changed, plus the mod itself, replaces the game's own files.
        overrides = {name: Path(mod_summary["assemblies"][name]) for name in mod_summary["patched"]}
        overrides[Path(mod_summary["mod"]).name] = Path(mod_summary["mod"])
        say(f"  patched {', '.join(mod_summary['patched'])}; mod {Path(mod_summary['mod']).name}")

    # 3. native code
    il2cpp_out = work / "il2cpp"
    inputs = [p for p in copy.macos_managed.glob("*.dll") if p.name not in overrides] + list(overrides.values())
    key = _digest(inputs, f"{unity_version}|{abi}|{il2cpp.PROFILE}|{ndk.name}|"
                          + hashlib.sha256(Path(il2cpp.__file__).read_bytes()).hexdigest())
    native_step = il2cpp.build
    if native_driver == "own":
        # The port's own compile-and-link driver instead of Unity's (k2c/nativebuild.py).
        from . import nativebuild
        native_step = nativebuild.build_il2cpp
        key = hashlib.sha256(f"{key}|own|{nativebuild.StepOptions.from_environment().output_key()}|".encode()
                             + Path(nativebuild.__file__).read_bytes()).hexdigest()
    summary_file = il2cpp_out / "il2cpp.json"
    cached = summary_file.is_file() and json.loads(summary_file.read_text(encoding="utf-8")).get("input_key") == key \
        and (il2cpp_out / "lib" / abi / "libil2cpp.so").is_file()
    if cached:
        say("build: native code is up to date")
        native = json.loads(summary_file.read_text(encoding="utf-8"))
    else:
        native = steps.run("compile game code to native (IL2CPP)", lambda: native_step(
            data, il2cpp_out, work / "il2cpp-work", editor, sdk, abi, overrides, say=say))
        native["input_key"] = key
        summary_file.write_text(json.dumps(native, indent=2) + "\n", encoding="utf-8")

    # 4. shaders and data
    replacements = None
    shader_report = None
    shaders = importlib.import_module("k2c.shaders") if with_shaders else None
    if shaders is None:
        say("build: --no-shaders given, shader programs are left as they are (nothing will render)")
    if shaders is not None:
        compiler = None
        if graphics == "vulkan":
            from .shaders import vulkan
            compiler = vulkan.find_compiler()
            if compiler is None:
                raise ToolError("--graphics vulkan needs a SPIR-V compiler: glslangValidator (Android SDK emulator "
                                "package, PATH or K2C_GLSLANG) or the NDK's shader-tools/glslc")
            say(f"  Vulkan programs compiled with {compiler}")
        replacements, shader_report = steps.run("translate shaders", lambda: shaders.convert_data(
            data, vulkan_compiler=compiler))
        summary_lines = shader_report.summary().splitlines()
        say("  " + "; ".join(summary_lines[:2]))
        for failed in shader_report.failed:
            say(f"  no programs for {failed.name} (it needs features OpenGL ES 3.0 does not have)")
        for result in shader_report.shaders:
            for item in result.vulkan_failures:
                say(f"  no Vulkan programs for {result.name}: {item}")
        (work / "shaders.txt").write_text(shader_report.summary() + os.linesep, encoding="utf-8")
    converted = steps.run("convert game data", lambda: androiddata.convert(
        data, il2cpp_out, editor, work / "android", graphics, replacements))
    for note in converted.notes:
        say(f"  {note}")

    # 5. shell, package, sign
    dex = steps.run("build Java shell", lambda: androidshell.build_dex(sdk, editor, work / "java"))
    shell = androidshell.link_shell(sdk, work / "shell", package, label, VERSION_CODE, PORT_VERSION, game_version)
    libs = {abi: [editor.android_libs(abi) / "libmain.so", editor.android_libs(abi) / "libunity.so",
                  il2cpp_out / "lib" / abi / "libil2cpp.so"]}
    rtc_lib, rtc_note = _rtc_library(abi, with_rtc if mod_summary else False, say)
    if rtc_lib is not None:
        # The direct path's native library (python -m k2c rtc build), loaded by the mod's
        # DllImport("k2c_rtc") from lib/<abi>/ (docs/port/multiplayer.md, "Direct path").
        libs[abi].append(rtc_lib)
    say(f"build: direct connections: {rtc_note}")
    # The licences travel with the APK; the saves screen's "Licences" shows them.
    extra_assets = notice_assets(rtc_lib is not None, source_url)
    say(f"build: notices {', '.join(sorted(extra_assets))}; source "
        f"{source_url or 'not set (the notices say to ask for it; --source-url sets it)'}")
    unsigned = work / "unsigned.apk"
    packed = steps.run("assemble APK", lambda: packer.assemble(unsigned, shell, dex, libs, converted.data,
                                                               converted.streaming, extra_assets))
    out_apk = Path(out_apk or REPO_ROOT / "dist" / f"k2c-port-{game_version}-{PORT_VERSION}-{abi}.apk")
    out_apk.parent.mkdir(parents=True, exist_ok=True)
    legacy = legacy_user_dir()
    keystore = apk.ensure_keystore(user_dir() / "keys", legacy / "keys" if legacy else None)
    steps.run("sign APK", lambda: packer.sign(sdk, unsigned, out_apk, keystore))
    verification = steps.run("verify APK", lambda: packer.verify(sdk, out_apk))
    unsigned.unlink(missing_ok=True)
    schemes = [line.strip() for line in verification.splitlines() if "scheme" in line and line.strip().endswith("true")]

    report = {
        "apk": str(out_apk), "bytes": out_apk.stat().st_size, "package": package, "abi": abi, "graphics": graphics,
        "game_version": game_version, "port_version": PORT_VERSION, "unity": unity_version, "ndk": ndk.name,
        "owned_dlc": copy.owned_dlc_app_ids, "entries": packed["entries"],
        "libil2cpp_bytes": native["libil2cpp_bytes"], "metadata_version": native["metadata_version"],
        "signature_schemes": schemes, "seconds": steps.timings,
        "mod": bool(mod_summary),
        "relay_url": relay if mod_summary else None,
        "release_url": release_url if mod_summary else None,
        "protocol_version": version.PROTOCOL_VERSION,
        "rtc": rtc_lib is not None,
        "rtc_note": rtc_note,
        "notices": sorted(extra_assets),
        "source_url": source_url,
        "shaders": "; ".join(shader_report.summary().splitlines()[:2]) if shader_report else None,
    }
    (out_apk.parent / (out_apk.stem + ".json")).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    say(f"build: {out_apk} ({report['bytes'] / 2**30:.2f} GiB), signed ({'; '.join(schemes)})")
    return report


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[2:] if argv is None else argv)
    # The browser build has its own options: `--target web` hands the rest to k2c.webgame.
    chooser = argparse.ArgumentParser(add_help=False)
    chooser.add_argument("--target", choices=("android", "web"), default="android")
    chosen, rest = chooser.parse_known_args(argv)
    if chosen.target == "web":
        from . import webgame
        return webgame.main(rest)
    parser = argparse.ArgumentParser(prog="k2c build", description=__doc__.splitlines()[0])
    parser.add_argument("--target", choices=("android", "web"), default="android",
                        help="android (default): the APK; web: the browser build (its own options: "
                             "`python -m k2c build --target web --help`)")
    parser.add_argument("--out", type=Path, help="APK to write (default: dist/k2c-port-<game>-<port>-<abi>.apk)")
    parser.add_argument("--work", type=Path, help="folder for intermediate files (default: work/build)")
    parser.add_argument("--game", type=Path, help="Steam folder to search first for the game")
    parser.add_argument("--unity", type=Path, help="Unity editor folder (default: found automatically)")
    parser.add_argument("--package", default=DEFAULT_PACKAGE, help="Android application id")
    parser.add_argument("--label", default=DEFAULT_LABEL, help="name shown in the launcher")
    parser.add_argument("--abi", default="arm64-v8a", choices=("arm64-v8a", "x86_64"))
    parser.add_argument("--graphics", default="vulkan", choices=("vulkan", "gles3"),
                        help="vulkan (default): Vulkan first, as the official game uses, with OpenGL ES 3 as the "
                             "fallback (programs for both); gles3: OpenGL ES 3 only")
    parser.add_argument("--relay", metavar="URL",
                        help="multiplayer relay baked into the build (ws:// or wss://); players can still change it")
    parser.add_argument("--release-url", metavar="URL",
                        help="address of the release file the game asks once a day whether a newer patch exists "
                             "(https://); without it the game asks the relay's own host for /release.json")
    parser.add_argument("--no-shaders", action="store_true",
                        help="diagnostic: keep the desktop shader programs (the game boots but draws nothing)")
    parser.add_argument("--no-mod", action="store_true",
                        help="diagnostic: compile the game code without the port's patches and mod")
    parser.add_argument("--native-driver", default="bee", choices=("bee", "own"),
                        help="what compiles and links the generated C++: bee (default), Unity's own build driver; "
                             "own: the port's driver (k2c/nativebuild.py), which also runs where Unity's does not")
    rtc_choice = parser.add_mutually_exclusive_group()
    rtc_choice.add_argument("--with-rtc", dest="rtc", action="store_true", default=None,
                            help="require libk2c_rtc.so (direct connections): fail when it cannot be built or "
                                 "fails its checks. By default it is built when missing (its pinned sources are "
                                 "fetched) and left out, with a line saying so, only where that is not possible")
    rtc_choice.add_argument("--no-rtc", dest="rtc", action="store_false",
                            help="leave libk2c_rtc.so out and fetch nothing for it (relay only)")
    parser.add_argument("--source-url", metavar="URL",
                        help="where players can get the port's source (https://), named in the APK's licence "
                             "notices; default: project.source in apps/site/design/licences.json (the project's "
                             "repository); without an address the notices tell players to ask whoever gave them the app")
    args = parser.parse_args(argv)
    try:
        ensure_python_packages("build", argv)
        build(args.out, args.work, args.package, args.label, args.abi, args.graphics, args.game, args.unity,
              with_mod=not args.no_mod, with_shaders=not args.no_shaders, relay=args.relay, with_rtc=args.rtc,
              source_url=args.source_url, native_driver=args.native_driver, release_url=args.release_url)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
