# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command-line entry point: `python -m k2c <command>`."""
from __future__ import annotations

import argparse
import importlib
import sys

COMMANDS = {
    "guard": ("k2c.guard", "check that only original code is committed"),
    "doctor": ("k2c.doctor", "report which build prerequisites are present"),
    "test": ("k2c.testing", "run the test suites"),
    "mod": ("k2c.mod", "patch the game's bytecode and build the mod assembly"),
    "rig": ("k2c.rig", "desktop test rig: the patched game on Unity's desktop player, headless"),
    "build": ("k2c.build", "build the signed APK from your own copy of the game"),
    "bench": ("k2c.bench", "measure frame times, memory and cold start of an installed app"),
    "device": ("k2c.device", "install, launch and inspect the port on a device or emulator"),
    "saves": ("k2c.saves", "pack, check and move save files between PC and device"),
    "devicetest": ("k2c.devicetest", "run the port on a device: nights, save and continue, soak; writes a report"),
    "il2cpp": ("k2c.il2cpp", "compile the game's bytecode to an Android libil2cpp.so"),
    "cleanbuild": ("k2c.cleanbuild", "clone the repository and run the one build command there, keeping the log"),
    "relaycheck": ("k2c.relaycheck", "check a deployed relay from the outside (TLS, proxy, health, web root, host and two clients, STUN)"),
    "mobilesession": ("k2c.mobilesession", "co-op session between the port on a device and this PC through a relay"),
    "report": ("k2c.report", "verification report: every acceptance item mapped to its evidence"),
    "web": ("k2c.web", "the browser build: serve it locally"),
    "webbundle": ("k2c.webbundle", "make, check or describe a browser file (.k2cweb) for the site's Play page"),
    "rtc": ("k2c.rtc", "build the native library for direct connections (WebRTC data channels) from source"),
    "natlab": ("k2c.natlab", "user-space NAT emulator for tests of direct connections"),
    "patcherapp": ("k2c.patcherapp", "build the phone patcher app (apps/android-patcher) with Gradle"),
    "patcherbundle": ("k2c.patcherbundle", "assemble the phone patcher app's tool bundle and the parts it ships"),
    "patchbundle": ("k2c.patchbundle", "make, sign and check a patch bundle and the release.json that offers it"),
    "pcpatcher": ("k2c.pcpatcher", "the PC patcher: your own copy of the game in, an Android APK out"),
    "pcgui": ("k2c.pcgui", "the PC patcher's window (the same five steps); --self-test <folder> walks every screen"),
    "sitebuild": ("k2c.sitebuild", "assemble the public web root (the site, the Play page, the game's loader page) in one folder"),
    "release": ("k2c.release", "build the release files in one run: the phone patcher APK and the PC patcher zip, with side files"),
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="k2c",
        description="Build a native Android port of Kingdom Two Crowns from your own PC copy.",
        epilog="commands:\n" + "\n".join(f"  {name:8s} {text}" for name, (_, text) in COMMANDS.items()),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=sorted(COMMANDS))
    if not argv or argv[0] in ("-h", "--help"):
        parser.print_help()
        return 0 if argv else 2
    args = parser.parse_args(argv[:1])
    module = importlib.import_module(COMMANDS[args.command][0])
    return int(module.main(argv[1:]) or 0)


if __name__ == "__main__":
    sys.exit(main())
