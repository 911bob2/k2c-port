# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device suites: the installed port on a connected phone or emulator (``k2c/devicetest.py``).

The device run is three suites, so that a part that failed is repeated without the others:

``device``         a new campaign by touch alone, five nights, save / kill / continue, a crash scan;
                   report in ``work/reports/device-<serial>/``
``device-soak``    a soak at normal speed with scripted riding, frame pacing, memory, a crash and
                   exception scan (``K2C_SOAK_MINUTES``, default 30); ``work/reports/device-soak-<serial>/``
``device-extras``  the optional extras by touch: the Mod page, coin and stamina numbers, zoom, the
                   debug console; ``work/reports/device-extras-<serial>/``

``K2C_DEVICE`` picks the device when several are connected. Each suite keeps the saves that are
on the device and puts them back at its end, and skips when no device is connected or the port
is not installed on it. ``python -m k2c devicetest`` makes the whole run in one go.
"""
from __future__ import annotations

import os

from ..androidsdk import ToolError
from ..testing import FAIL, PASS, SKIP, register


def _run_part(part: str, folder: str) -> tuple[str, str]:
    from .. import devicetest
    from ..automation import AutomationError
    from ..device import PORT_PACKAGE, Device
    try:
        device = Device.pick()
    except ToolError as error:
        return SKIP, str(error).splitlines()[0]
    if device.installed(PORT_PACKAGE) is None:
        return SKIP, f"{PORT_PACKAGE} is not installed on {device.serial}"
    out = devicetest.REPORTS / f"{folder}-{device.serial}"
    minutes = float(os.environ.get("K2C_SOAK_MINUTES", "30"))
    try:
        report = devicetest.run(device, out, soak_minutes=minutes, say=lambda *_: None, parts=(part,))
    except (ToolError, AutomationError) as error:
        return FAIL, f"{type(error).__name__}: {str(error).splitlines()[0]}"
    steps = report["steps"]
    failed = [item["name"] for item in steps if not item["ok"]]
    summary = f"{report['device'].get('model') or device.serial}: {len(steps) - len(failed)}/{len(steps)} checks"
    if part == "soak":
        soak = report.get("soak", {})
        summary += (f", soak {soak.get('seconds', 0) / 60:.0f} min over {soak.get('days_passed', '?')} nights, "
                    f"memory {soak.get('memory_start_mb', '?')} -> {soak.get('memory_end_mb', '?')} MB")
    summary += f"; report {out}"
    if report["passed"]:
        return PASS, summary
    return FAIL, f"failing: {'; '.join(failed[:4]) or 'saves not restored'}; {summary}"


def suite_device() -> tuple[str, str]:
    return _run_part("play", "device")


def suite_device_soak() -> tuple[str, str]:
    return _run_part("soak", "device-soak")


def suite_device_extras() -> tuple[str, str]:
    return _run_part("extras", "device-extras")


register("device", suite_device)
register("device-soak", suite_device_soak)
register("device-extras", suite_device_extras)
