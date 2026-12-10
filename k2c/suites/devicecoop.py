# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device co-op suite: the port on a connected device plays with a PC instance through a relay.

A relay is started on this PC and reached by the device over adb; a headless desktop-rig
instance hosts, the port on the device joins with the join code, and both sides' state hashes
are compared for ``K2C_COOP_MINUTES`` (default 5). When both sides carry the direct path's
library (an APK built with ``libk2c_rtc.so``, a rig with ``k2c_rtc.dll``) the game must also have
travelled over the direct path. Skips without a device that has the port, or
without what the rig and the relay need (the game copy, Unity, .NET, Go).
The report goes to ``work/reports/crossplay-<serial>/``.
"""
from __future__ import annotations

import os
import shutil

from ..androidsdk import ToolError
from ..testing import FAIL, PASS, SKIP, register


def _rig_missing() -> str | None:
    if shutil.which("dotnet") is None:
        return ".NET SDK not installed"
    from .. import relaydev
    if shutil.which("go") is None and not relaydev.BINARY.is_file():
        return "Go toolchain not installed (needed to build the relay)"
    from ..steam import find_copy
    from ..unity import UnityEditor, data_unity_version
    copy = find_copy()
    if copy is None or copy.macos_managed is None:
        return "the game's macOS depot is not on this machine"
    try:
        UnityEditor.locate(data_unity_version(copy.macos_data))
    except ToolError as error:
        return f"Unity editor missing: {str(error).splitlines()[0]}"
    return None


def _direct_line(direct: dict) -> str:
    """How the session used the direct path (docs/port/multiplayer.md, "Direct path")."""
    device, host = direct.get("device"), direct.get("host")
    if not device:
        return "direct path: not in the device's build"
    if not direct.get("expected"):
        return (f"direct path: not possible (device library {device.get('library')}, "
                f"PC library {host.get('library') if host else None})")
    return (f"direct path: device received {device['direct_data_received']} frames directly and "
            f"{device['relay_data_received']} on the relay, path now {'/'.join(device['send_path'])}")


def suite_device_coop() -> tuple[str, str]:
    from .. import mobilesession
    from ..automation import AutomationError
    from ..device import PORT_PACKAGE, Device
    try:
        device = Device.pick()
    except ToolError as error:
        return SKIP, str(error).splitlines()[0]
    if device.installed(PORT_PACKAGE) is None:
        return SKIP, f"{PORT_PACKAGE} is not installed on {device.serial}"
    missing = _rig_missing()
    if missing:
        return SKIP, missing
    minutes = float(os.environ.get("K2C_COOP_MINUTES", "5"))
    try:
        report = mobilesession.run_local(device, minutes=minutes, say=lambda *_: None)
    except (ToolError, AutomationError) as error:
        return FAIL, f"{type(error).__name__}: {str(error).splitlines()[0]}"
    summary = (f"{report['device'].get('model') or device.serial} joined a PC-hosted game by code: "
               f"{report['seconds'] / 60:.1f} min, {report['pairs_compared']} hash pairs, {report['mismatches']} mismatches, "
               f"tag {report.get('net')}, device relay RTT up to {report['relay_rtt_ms']['device_max']} ms, "
               + _direct_line(report.get("direct") or {}))
    return (PASS if report["passed"] else FAIL), summary


register("device-coop", suite_device_coop)
