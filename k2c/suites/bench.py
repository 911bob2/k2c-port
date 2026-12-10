# SPDX-License-Identifier: AGPL-3.0-or-later
"""Benchmark suite: the port against the unmodified official game on the same device.

Needs a connected device (``K2C_DEVICE`` picks one when several are connected) with both the
port and the official Play Store game installed; skips otherwise. The report (JSON, table and a
screenshot of each app) is written to ``work/reports/bench-<serial>/``.

Both games are measured in turns (k2c/bench.py), so a load on the device, or on the PC behind an
emulator, that comes and goes lands on both.

Environment: ``K2C_BENCH_SECONDS`` (default 60, for each game, split over the rounds),
``K2C_BENCH_ROUNDS`` (default 6), ``K2C_BENCH_WARMUP`` (default 45), ``K2C_BENCH_COLD_STARTS``
(default 3).
"""
from __future__ import annotations

import os

from ..androidsdk import ToolError
from ..testing import FAIL, PASS, SKIP, register


def suite_bench() -> tuple[str, str]:
    from .. import bench
    from ..device import PORT_PACKAGE, Device
    try:
        device = Device.pick()
    except ToolError as error:
        return SKIP, str(error).splitlines()[0]
    missing = [package for package in (PORT_PACKAGE, bench.OFFICIAL_PACKAGE) if device.installed(package) is None]
    if missing:
        return SKIP, f"not installed on {device.serial}: {', '.join(missing)}"
    out = bench.REPORTS / f"bench-{device.serial}"
    try:
        report = bench.run_comparison(
            device, out, seconds=float(os.environ.get("K2C_BENCH_SECONDS", "60")),
            warmup=float(os.environ.get("K2C_BENCH_WARMUP", "45")),
            cold_starts=int(os.environ.get("K2C_BENCH_COLD_STARTS", "3")),
            rounds=int(os.environ.get("K2C_BENCH_ROUNDS", "6")), say=lambda *_: None)
    except ToolError as error:
        return FAIL, str(error).splitlines()[0]
    rows = {row["metric"]: row for row in report["comparison"]["rows"]}

    def cell(metric: str, unit: str) -> str:
        row = rows[metric]
        return f"{row['port']} vs {row['reference']} {unit}"

    summary = (f"{report['device'].get('model') or device.serial}: frame {cell('median_frame_ms', 'ms')}, "
               f"1% low {cell('low_1pct_fps', 'fps')}, memory {cell('memory_mb', 'MB')}, "
               f"cold start {cell('cold_start_ms', 'ms')}; report {out}")
    if report["comparison"]["passed"]:
        return PASS, summary
    return FAIL, f"outside the limits: {', '.join(report['comparison']['failed'])}; {summary}"


register("bench", suite_bench)
