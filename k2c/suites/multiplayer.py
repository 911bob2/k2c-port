# SPDX-License-Identifier: AGPL-3.0-or-later
"""Multiplayer suites: a local relay plus headless host, client and watcher instances on the desktop rig.

Three suites, so that a soak that failed is repeated without the rest:

``multiplayer``        ``tests/integration/test_multiplayer*.py`` without the two soaks: sessions,
                       the panel, hostile peers, a slow host, watching
``multiplayer-soak``   host + client for ``K2C_MP_MINUTES`` minutes of wall-clock time (default 15),
                       state hashes compared throughout
``multiplayer-soak3``  host + client + watcher, the same
``multiplayer-soak-direct``   host + client at normal speed while a seeded schedule moves the game
                       between the relay and the direct path (docs/port/multiplayer.md, "Direct path")
``multiplayer-soak3-direct``  host + client + watcher, the same
``multiplayer-nat``    host, client and watcher, each behind its own NAT of the user-space emulator
                       (k2c/natlab.py): no path between symmetric NATs, the direct path through
                       port-restricted ones, silent blackholes, loss and delay (about 12 minutes;
                       docs/research/direct-path-experiments.md 6)

The soaks' reports land in ``work/multiplayer/``. All skip when the game copy, the Unity editor
or Go is missing.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from ..testing import FAIL, PASS, ROOT, SKIP, register


def _run(arguments: list[str], env: dict, timeout: int) -> tuple[str, str]:
    proc = subprocess.run([sys.executable, "-m", "unittest", *arguments, "-v"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    output = proc.stdout + proc.stderr
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    if not ran:
        return FAIL, (output.strip().splitlines() or ["no output"])[-1]
    total = int(ran.group(1))
    skipped = re.findall(r"skipped ['\"]([^'\"]*)['\"]", output)
    # A soak the suite left to its own suite is not a skipped test of this one.
    left_out = [reason for reason in skipped if "has its own suite" in reason]
    skipped = [reason for reason in skipped if "has its own suite" not in reason]
    total -= len(left_out)
    # One line per soak: "SOAK: ..." (host + client) and "SOAK3: ..." (host + client + watcher).
    soaks = "; ".join(m.group(0) for m in re.finditer(r"^SOAK\w*: .*$", output, flags=re.M))
    if proc.returncode != 0:
        failures = re.findall(r"^(?:FAIL|ERROR): (\S+)", output, flags=re.M)
        return FAIL, f"{total} tests, failing: {', '.join(failures[:6]) or 'see output'}" + (f"; {soaks}" if soaks else "")
    if total <= 0 or len(skipped) >= total:
        return SKIP, skipped[0] if skipped else "prerequisites missing"
    summary = f"{total} tests, {len(skipped)} skipped, {ran.group(2)}s"
    return PASS, summary + (f"; {soaks}" if soaks else "")


def _minutes(env: dict) -> float:
    return float(env.get("K2C_MP_MINUTES", "15") or 15)


def suite_multiplayer() -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_MULTIPLAYER="1", K2C_MP_SOAK="0")
    return _run(["discover", "-s", "tests/integration", "-p", "test_multiplayer*.py", "-t", "."], env, 3600)


def _soak(test: str) -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_MULTIPLAYER="1", K2C_MP_SOAK="1")
    status, summary = _run([test], env, int(1800 + _minutes(env) * 60 * 2))
    if status == PASS and "SOAK" not in summary:
        return FAIL, f"the soak printed no result line; {summary}"
    return status, summary


def suite_multiplayer_soak() -> tuple[str, str]:
    return _soak("tests.integration.test_multiplayer.MultiplayerSoak")


def suite_multiplayer_soak3() -> tuple[str, str]:
    return _soak("tests.integration.test_multiplayer_watch.WatchSoak")


def _direct_soak(watcher: bool) -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_MULTIPLAYER="1", K2C_DIRECT_SOAK="1", K2C_DIRECT_WATCHER="1" if watcher else "0")
    status, summary = _run(["tests.integration.test_multiplayer_direct.DirectSoak"], env, int(1800 + _minutes(env) * 60 * 2))
    if status == PASS and "SOAK" not in summary:
        return FAIL, f"the soak printed no result line; {summary}"
    return status, summary


def suite_multiplayer_soak_direct() -> tuple[str, str]:
    return _direct_soak(watcher=False)


def suite_multiplayer_soak3_direct() -> tuple[str, str]:
    return _direct_soak(watcher=True)


def suite_multiplayer_nat() -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_MULTIPLAYER="1", K2C_MP_NAT="1")
    status, summary = _run(["tests.integration.test_multiplayer_nat.NatPlay"], env, 3600)
    if status == PASS and "SOAK" not in summary:
        return FAIL, f"the run printed no result line; {summary}"
    return status, summary


register("multiplayer", suite_multiplayer)
register("multiplayer-soak", suite_multiplayer_soak)
register("multiplayer-soak3", suite_multiplayer_soak3)
register("multiplayer-soak-direct", suite_multiplayer_soak_direct)
register("multiplayer-soak3-direct", suite_multiplayer_soak3_direct)
register("multiplayer-nat", suite_multiplayer_nat)
