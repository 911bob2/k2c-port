# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device rtc suite: the direct path's native library inside the Android build (experiment E3).

The game on an emulator loads ``libk2c_rtc.so`` from its APK through the mod's binding
(``DllImport("k2c_rtc")`` under IL2CPP), opens a WebRTC data channel to the PC's side
(``tests/rtc``, mode ``remote``, bound to 127.0.0.1) and echoes 10 MiB, once with the PC offering
and once with the game offering. The descriptions travel through the automation channel. In the
emulator's network the PC's loopback is 10.0.2.2, so the PC's candidates are handed out with that
address; the emulator lets UDP in only as a reply, which is enough because the device's checks
reach the PC first (the PC learns them as peer-reflexive) and the PC's answers come back through
the same mapping. No STUN server, nothing leaves the machine.

Needs: an emulator (a phone reaches the PC only over the LAN, which this test does not set up),
``libk2c_rtc.so`` built for its ABI (``python -m k2c rtc build --target android-x86_64``), and an
APK built ``--with-rtc`` for that ABI in ``dist/`` (``python -m k2c build --abi x86_64 --with-rtc``).
Skips with the reason when one is missing. The APK is installed unless ``K2C_RTC_INSTALL=0``.
``K2C_DEVICE`` picks the device. ``K2C_RTC_ABI=arm64-v8a`` runs the phone build on an x86_64
emulator image that translates arm64 apps (docs/decisions.md D25). Report in
``work/reports/device-rtc-<serial>/report.json``.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..androidsdk import ToolError
from ..testing import FAIL, PASS, ROOT, SKIP, register

MIB = 10
#: What the loader or a crash would leave in the log.
LOG_MARKERS = ("DllNotFoundException", "EntryPointNotFoundException", "MarshalDirectiveException",
               "SIGSEGV", "SIGABRT", "libk2c_rtc", "k2c_rtc", "rtc:")


def rtc_apk(abi: str) -> Path | None:
    """The newest APK in dist/ for the ABI whose build report says it carries libk2c_rtc.so."""
    found = []
    for apk in (ROOT / "dist").glob(f"k2c-port-*-{abi}.apk"):
        report = apk.with_suffix(".json")
        try:
            if json.loads(report.read_text(encoding="utf-8")).get("rtc"):
                found.append(apk)
        except (OSError, ValueError):
            continue
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


#: The threads libdatachannel and its parts start (their names as Linux shows them, 15 characters).
LIBRARY_THREADS = ("RTC worker", "SCTP iterator", "SCTP timer", "juice poll")


def library_threads(device, pid: int) -> dict:
    """CPU time (ms) and count of the library's own threads in the app, from /proc/<pid>/task/*/stat."""
    text = device.shell(f"for t in /proc/{pid}/task/*; do cat $t/stat; echo; done")
    ticks = os.environ.get("K2C_CLK_TCK") or device.shell("getconf CLK_TCK").strip() or "100"
    per_tick = 1000 / int(ticks) if ticks.isdigit() else 10
    found = {"threads": 0, "cpu_ms": 0, "by_name": {}}
    for line in text.splitlines():
        if "(" not in line or ")" not in line:
            continue
        name = line[line.index("(") + 1:line.rindex(")")]
        if not name.startswith(LIBRARY_THREADS):
            continue
        fields = line[line.rindex(")") + 2:].split()
        ms = (int(fields[11]) + int(fields[12])) * per_tick
        found["threads"] += 1
        found["cpu_ms"] += ms
        entry = found["by_name"].setdefault(name, {"threads": 0, "cpu_ms": 0})
        entry["threads"] += 1
        entry["cpu_ms"] += ms
    return found


def run(device, *, say=print) -> dict:
    from .. import rtc
    from ..device import PORT_PACKAGE
    from ..devicetest import Game

    out_dir = ROOT / "work" / "reports" / f"device-rtc-{device.serial}"
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"device": device.describe(), "runs": {}, "log": [], "passed": False}
    game = Game(device)
    game.enable()
    try:
        device.clear_log()
        client = game.start()
        report["boot"] = client.events[0] if client.events else None
        report["pid"] = pid = device.pid(PORT_PACKAGE)

        def probe(stage: str) -> dict:
            # The library's own threads (CPU time) and the app's memory, at each stage.
            return {"library": library_threads(device, pid), "memory_kb": device.memory_kb(PORT_PACKAGE)}

        for pc_role in ("offer", "answer"):
            say(f"device-rtc: echo of {MIB} MiB, the PC {pc_role}s")
            report["runs"][pc_role] = rtc.echo_with_game(client, pc_role=pc_role, address="10.0.2.2", mib=MIB,
                                                         cpu_window=10.0,
                                                         probe=probe, say=say)
            if not report["runs"][pc_role]["passed"]:
                break
        pid = device.pid(PORT_PACKAGE)
        if pid:
            report["threads_by_name"] = device.shell(
                f"for t in /proc/{pid}/task/*; do cat $t/comm; done | sort | uniq -c | sort -rn").strip().splitlines()
            report["memory_kb"] = device.memory_kb(PORT_PACKAGE)
        report["passed"] = all(item["passed"] for item in report["runs"].values()) and len(report["runs"]) == 2
    finally:
        # The whole log (cleared at the start): a crashed game has no process to filter by.
        report["log"] = [line for line in device.log() if any(marker in line for marker in LOG_MARKERS)][-200:]
        game.disable()
        device.stop(PORT_PACKAGE)
        (out_dir / "report.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    report["path"] = str(out_dir / "report.json")
    return report


def suite_device_rtc() -> tuple[str, str]:
    from .. import devicelock, rtc
    from ..automation import AutomationError
    from ..device import PORT_PACKAGE, Device
    try:
        device = Device.pick()
    except ToolError as error:
        return SKIP, str(error).splitlines()[0]
    if not device.is_emulator:
        return SKIP, (f"{device.serial} is a phone: it reaches this PC only over the LAN, which this test does not set up "
                      "(it uses the emulator's 10.0.2.2)")
    abi = device.prop("ro.product.cpu.abi").strip()
    chosen = os.environ.get("K2C_RTC_ABI", "").strip()
    if chosen:
        supported = device.prop("ro.product.cpu.abilist").strip().split(",")
        if chosen not in supported:
            return SKIP, f"{device.serial} does not run {chosen} code (it runs {', '.join(supported)})"
        abi = chosen
    if rtc.built_library(f"android-{abi}") is None:
        return SKIP, f"libk2c_rtc.so has not been built for {abi} (python -m k2c rtc build --target android-{abi})"
    if rtc.built_library("windows-x64") is None:
        return SKIP, "k2c_rtc.dll (the PC's side) has not been built (python -m k2c rtc build --target windows-x64)"
    apk = rtc_apk(abi)
    if apk is None:
        return SKIP, f"no APK built --with-rtc for {abi} in dist/ (python -m k2c build --abi {abi} --with-rtc)"
    with devicelock.one_run_at_a_time(device.serial, "the direct path test (device-rtc)"):
        if os.environ.get("K2C_RTC_INSTALL") != "0":
            try:
                device.install(apk, PORT_PACKAGE, abi=abi if chosen else None)
            except ToolError as error:
                return FAIL, str(error).splitlines()[0]
        try:
            report = run(device, say=lambda *_: None)
        except (ToolError, AutomationError) as error:
            return FAIL, f"{type(error).__name__}: {str(error).splitlines()[0]}"
    numbers = []
    for role, item in report["runs"].items():
        echo = next((line for line in item.get("lines", []) if line.startswith("ok remote-echo")), "")
        rate = re.search(r"\(([\d.]+ MiB/s) each way\)", echo)
        numbers.append(f"PC {role}s: {rate.group(1) if rate else item.get('error', 'failed')[:200]}")
    summary = f"{device.serial} ({abi}): {'; '.join(numbers)}; report {report['path']}"
    return (PASS if report["passed"] else FAIL), summary


register("device-rtc", suite_device_rtc)
