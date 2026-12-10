# SPDX-License-Identifier: AGPL-3.0-or-later
"""Talk to an Android device or emulator over adb: install, launch, logs, screenshots, memory.

Emulators are always started without a window and without audio; the screen is read with
screenshots instead.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .androidsdk import AndroidSdk, ToolError

PORT_PACKAGE = "org.k2c.port"
PORT_ACTIVITY = "org.k2c.port.PortActivity"
# Headless and silent. "-no-snapshot" also keeps the emulator from backing its RAM with a
# multi-gigabyte quick-boot file that these cold starts never use.
EMULATOR_FLAGS = ("-no-window", "-no-audio", "-no-boot-anim", "-gpu", "host", "-no-snapshot")


@dataclass
class Device:
    sdk: AndroidSdk
    serial: str
    # Packages whose "isn't responding" dialog was answered with "Wait" (wait_out_foreign_dialog).
    dialogs: list[str] = field(default_factory=list)

    # -- plumbing --------------------------------------------------------------------------
    def adb(self, *args: str, timeout: int = 120, check: bool = True, binary: bool = False):
        proc = subprocess.run([str(self.sdk.adb), "-s", self.serial, *args], capture_output=True, timeout=timeout)
        if check and proc.returncode != 0:
            raise ToolError(f"adb {' '.join(args[:3])} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        if binary:
            return proc.stdout
        return (proc.stdout + proc.stderr).decode("utf-8", "replace")

    def shell(self, command: str, timeout: int = 120, check: bool = False) -> str:
        return self.adb("shell", command, timeout=timeout, check=check).replace("\r\n", "\n")

    def prop(self, name: str) -> str:
        return self.shell(f"getprop {name}").strip()

    @staticmethod
    def connected(sdk: AndroidSdk) -> list[str]:
        out = subprocess.run([str(sdk.adb), "devices"], capture_output=True, text=True, timeout=30).stdout
        return [line.split()[0] for line in out.splitlines()[1:] if line.strip().endswith("device")]

    @staticmethod
    def pick(serial: str | None = None, sdk: AndroidSdk | None = None) -> "Device":
        """The device named by ``serial`` or ``K2C_DEVICE``, or the only one connected."""
        sdk = sdk or AndroidSdk.locate()
        serial = serial or os.environ.get("K2C_DEVICE")
        devices = Device.connected(sdk)
        if serial:
            if serial not in devices:
                raise ToolError(f"device {serial} is not connected (connected: {', '.join(devices) or 'none'})")
            return Device(sdk, serial)
        if len(devices) != 1:
            raise ToolError(f"expected exactly one connected device, found {len(devices)}: {', '.join(devices) or 'none'}. "
                            "Set K2C_DEVICE to the serial to use.")
        return Device(sdk, devices[0])

    # -- facts -----------------------------------------------------------------------------
    @property
    def is_emulator(self) -> bool:
        return self.serial.startswith("emulator-") or self.prop("ro.kernel.qemu") == "1"

    def describe(self) -> dict:
        return {"serial": self.serial, "model": self.prop("ro.product.model"), "android": self.prop("ro.build.version.release"),
                "api": int(self.prop("ro.build.version.sdk") or 0), "abis": self.prop("ro.product.cpu.abilist").split(","),
                "emulator": self.is_emulator, "refresh_hz": self.refresh_rate()}

    def refresh_rate(self) -> float | None:
        match = re.search(r"(?:mActiveRenderFrameRate=|renderFrameRate )([\d.]+)",
                          self.shell("dumpsys display | grep -m1 -E 'mActiveRenderFrameRate=|renderFrameRate '"))
        return round(float(match.group(1)), 2) if match else None

    def installed(self, package: str) -> dict | None:
        if f"package:{package}\n" not in self.shell(f"pm list packages {package}") + "\n":
            return None
        dump = ""
        for _ in range(6):          # a busy device answers "DUMP TIMEOUT"; ask again
            dump = self.shell(f"dumpsys package {package}")
            if f"Package [{package}]" in dump:
                break
            time.sleep(5)
        else:
            raise ToolError(f"the device did not answer a package query for {package}")
        def field(name: str) -> str | None:
            match = re.search(rf"{name}=(\S+)", dump)
            return match.group(1) if match else None
        return {"version_name": field("versionName"), "version_code": field("versionCode"),
                "updated": (re.search(r"lastUpdateTime=(.+)", dump) or [None, None])[1], "abi": field("primaryCpuAbi")}

    def pid(self, package: str) -> int | None:
        text = self.shell(f"pidof {package}").strip()
        return int(text.split()[0]) if text else None

    # -- actions ---------------------------------------------------------------------------
    def install(self, apk: Path, package: str, timeout: int = 3600, abi: str | None = None) -> dict:
        """Install or update an APK and confirm it from the package manager, not from adb's message.

        adb can print an empty failure after streaming a file larger than 2 GiB even though the
        install went through, so the outcome is read back from the device. ``abi`` installs the
        APK as code of that kind: on an x86_64 emulator image that translates arm64 apps,
        ``arm64-v8a`` runs the phone build there (docs/decisions.md D25).
        """
        before = self.installed(package)
        started = time.monotonic()
        proc = subprocess.run([str(self.sdk.adb), "-s", self.serial, "install", "-r",
                               *(["--abi", abi] if abi else []), str(apk)],
                              capture_output=True, text=True, timeout=timeout)
        after = self.installed(package)
        if after is None or (before is not None and after["updated"] == before["updated"]):
            raise ToolError(f"installing {apk.name} failed: {(proc.stdout + proc.stderr).strip() or 'no message from adb'}")
        if abi and after.get("abi") != abi:
            raise ToolError(f"{apk.name} was installed as {after.get('abi')} code, not {abi}")
        after["seconds"] = round(time.monotonic() - started, 1)
        return after

    def launch(self, package: str = PORT_PACKAGE, activity: str = PORT_ACTIVITY, extras: dict | None = None) -> dict:
        """Cold-start an activity and return what ``am start -W`` reports (times in milliseconds)."""
        arguments = "".join(f" --es {key} '{value}'" for key, value in (extras or {}).items())
        out = self.shell(f"am start -W -S -n {package}/{activity}{arguments}", timeout=180)
        if "Error" in out or "Status: ok" not in out:
            raise ToolError(f"launching {package} failed: {out.strip()}")
        return {key: int(value) for key, value in re.findall(r"(TotalTime|WaitTime): (\d+)", out)} | \
               {"state": (re.search(r"LaunchState: (\w+)", out) or [None, "?"])[1]}

    def stop(self, package: str = PORT_PACKAGE) -> None:
        self.shell(f"am force-stop {package}")

    # -- system dialogs --------------------------------------------------------------------
    def not_responding(self) -> str | None:
        """The package whose "isn't responding" dialog has the input focus, or None."""
        match = re.search(r"Application Not Responding: ([\w.]+)", self.shell("dumpsys window | grep mCurrentFocus"))
        return match.group(1) if match else None

    def wait_out_foreign_dialog(self, own: str = PORT_PACKAGE) -> str | None:
        """Answer "Wait" when another app's "isn't responding" dialog covers the screen.

        A loaded emulator shows this for its own System UI now and then, and while it is up the
        game does not get its window. A dialog about ``own`` is left alone: that one is a finding.
        Returns the package the dialog was about (also kept in ``self.dialogs``), or None.
        """
        package = self.not_responding()
        if package is None or package == own:
            return None
        self.shell("uiautomator dump /data/local/tmp/k2c-ui.xml", timeout=60)
        layout = self.shell("cat /data/local/tmp/k2c-ui.xml")
        button = re.search(r'resource-id="android:id/aerr_wait"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', layout)
        if button is None:
            return None
        left, top, right, bottom = (int(value) for value in button.groups())
        self.shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")
        self.dialogs.append(package)
        for _ in range(10):                 # the dialog takes a moment to go
            if self.not_responding() is None:
                break
            time.sleep(0.5)
        return package

    def clear_log(self) -> None:
        self.adb("logcat", "-c", check=False)

    def log(self, package: str | None = None, lines: int | None = None) -> list[str]:
        """The device log; with ``package`` only lines from that app's current process."""
        args = ["logcat", "-d"]
        if package:
            pid = self.pid(package)
            if pid is None:
                return []
            args += ["--pid", str(pid)]
        if lines:
            args += ["-t", str(lines)]
        return self.adb(*args, timeout=180, check=False).splitlines()

    def screenshot(self, path: Path) -> Path:
        data = self.adb("exec-out", "screencap", "-p", binary=True, timeout=60)
        if not data.startswith(b"\x89PNG"):
            raise ToolError("the device returned no screenshot")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def memory_kb(self, package: str) -> dict:
        """Memory of an app's process in kB, from ``dumpsys meminfo``."""
        out = self.shell(f"dumpsys meminfo {package}")
        result = {}
        for name, pattern in (("total_pss", r"TOTAL PSS:\s+(\d+)"), ("total_rss", r"TOTAL RSS:\s+(\d+)"),
                              ("native_heap", r"Native Heap:\s+(\d+)"), ("graphics", r"Graphics:\s+(\d+)"),
                              ("code", r"Code:\s+(\d+)")):
            match = re.search(pattern, out)
            if match:
                result[name] = int(match.group(1))
        if "total_pss" not in result:
            raise ToolError(f"no memory information for {package} (is it running?)")
        return result


def avd_setting(config_text: str, key: str) -> str | None:
    """One value from an AVD's config.ini text."""
    for line in config_text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() == key:
            return value.strip()
    return None


def avd_config(avd: str) -> Path:
    home = os.environ.get("ANDROID_AVD_HOME") or str(Path.home() / ".android" / "avd")
    return Path(home) / f"{avd}.avd" / "config.ini"


def slow_gl_transport_note(avd: str) -> str | None:
    """A hint when the AVD sends OpenGL ES to the host the slow way, else None.

    With ``hw.gltransport=pipe`` every batch of GL calls is a kernel round trip; the port (OpenGL
    ES) then renders several times slower than with ``asg`` (docs/decisions.md, D16).
    """
    try:
        transport = avd_setting(avd_config(avd).read_text(encoding="utf-8", errors="replace"), "hw.gltransport")
    except OSError:
        return None
    if transport == "pipe":
        return (f"note: AVD {avd} has hw.gltransport=pipe; set hw.gltransport=asg in {avd_config(avd)} "
                f"and restart it for a usable frame rate")
    return None


def running_avd(device: Device) -> str | None:
    """The AVD name of a running emulator (asked through its console), or None."""
    lines = [line.strip() for line in device.adb("emu", "avd", "name", check=False).splitlines() if line.strip()]
    return lines[0] if lines and lines[-1] == "OK" and lines[0] != "OK" else None


def start_emulator(avd: str, sdk: AndroidSdk | None = None, timeout: int = 300) -> Device:
    """Start the named AVD headless and silent (or reuse it if it runs) and wait until it has booted."""
    sdk = sdk or AndroidSdk.locate()
    note = slow_gl_transport_note(avd)
    if note:
        print(note, file=sys.stderr)

    def ours() -> Device | None:
        for serial in Device.connected(sdk):
            if serial.startswith("emulator-") and running_avd(Device(sdk, serial)) == avd:
                return Device(sdk, serial)
        return None

    if ours() is None:
        binary = sdk.root / "emulator" / ("emulator.exe" if os.name == "nt" else "emulator")
        if not binary.is_file():
            raise ToolError(f"the Android emulator is not installed ({binary})")
        if os.name == "nt":
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS}
        else:
            flags = {"start_new_session": True}
        subprocess.Popen([str(binary), "-avd", avd, *EMULATOR_FLAGS], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **flags)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        device = ours()
        if device is not None and device.prop("sys.boot_completed") == "1":
            return device
        time.sleep(3)
    raise ToolError(f"emulator {avd} did not finish booting within {timeout} s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c device", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    install = sub.add_parser("install")
    install.add_argument("apk", type=Path)
    sub.add_parser("launch")
    shot = sub.add_parser("screenshot")
    shot.add_argument("path", type=Path)
    emulator = sub.add_parser("emulator")
    emulator.add_argument("avd")
    args = parser.parse_args(argv)
    try:
        if args.action == "emulator":
            print(start_emulator(args.avd).describe())
            return 0
        device = Device.pick()
        if args.action == "status":
            print(device.describe(), device.installed(PORT_PACKAGE))
        elif args.action == "install":
            print(device.install(args.apk, PORT_PACKAGE))
        elif args.action == "launch":
            print(device.launch())
        elif args.action == "screenshot":
            print(device.screenshot(args.path))
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
