# SPDX-License-Identifier: AGPL-3.0-or-later
"""Extras suite: the optional extras (decision D18) on the desktop rig.

Runs ``tests/integration/test_qol.py`` (the Mod page, coin and stamina numbers, zoom, and the
co-op hashes with the options on at one side only) and ``tests/integration/test_cheats.py`` (the
debug console alone and online, the host's switch, the mark through saves and archives, the
notices for joiners) and ``tests/integration/test_debug_console_setting.py`` (its switch on the Mod
page) with their switches set. Both boot real game instances; the suite skips when the game copy or the
Unity editor is missing. On a device the extras are checked by touch as part of the ``device``
suite.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from ..testing import FAIL, PASS, ROOT, SKIP, register

TESTS = ("tests.integration.test_qol", "tests.integration.test_cheats", "tests.integration.test_debug_console_setting")


def suite_extras() -> tuple[str, str]:
    missing = [name for name in TESTS if not (ROOT / (name.replace(".", "/") + ".py")).is_file()]
    if missing:
        return FAIL, f"missing: {', '.join(missing)}"
    env = dict(os.environ, K2C_RUN_QOL="1", K2C_RUN_CHEATS="1")
    proc = subprocess.run([sys.executable, "-m", "unittest", *TESTS, "-v"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=3 * 3600)
    output = proc.stdout + proc.stderr
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    if not ran:
        return FAIL, (output.strip().splitlines() or ["no output"])[-1]
    total = int(ran.group(1))
    skipped = re.findall(r"skipped '([^']*)'", output)
    if proc.returncode != 0:
        failures = re.findall(r"^(?:FAIL|ERROR): (\S+)", output, flags=re.M)
        return FAIL, f"{total} tests, failing: {', '.join(failures[:6]) or 'see output'}"
    if total and len(skipped) >= total:
        return SKIP, skipped[0] if skipped else "prerequisites missing"
    if skipped:
        # With both switches set a skip means a part of the extras was not checked.
        return FAIL, f"{total} tests, {len(skipped)} skipped: {skipped[0]}"
    return PASS, f"{total} tests, {ran.group(2)}s"


register("extras", suite_extras)
