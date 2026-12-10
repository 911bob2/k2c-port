# SPDX-License-Identifier: AGPL-3.0-or-later
"""Saves suite: the archive format, both implementations of it, and the round trip through the game.

Runs, in this order:

* the format tests (``tests/unit/test_saves.py``);
* the Android app's Java code against the PC tool on a desktop JVM
  (``tests/integration/test_saves_java.py``);
* the round trip through real game instances on the desktop rig, including the "PC save" leg
  (``tests/integration/test_saves_rig.py``);
* when a device with the port is connected, the round trip through the app
  (``tests/integration/test_saves_device.py``).

Parts whose prerequisites are missing are skipped and named in the summary.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

from ..testing import FAIL, PASS, ROOT, SKIP, register

PARTS = (("format", "tests.unit.test_saves"), ("java", "tests.integration.test_saves_java"),
         ("rig", "tests.integration.test_saves_rig"), ("device", "tests.integration.test_saves_device"))


def suite_saves() -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_SAVES="1")
    notes, failed, ran_total = [], [], 0
    for name, module in PARTS:
        if not (ROOT / (module.replace(".", "/") + ".py")).is_file():
            continue
        proc = subprocess.run([sys.executable, "-m", "unittest", "-v", module], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=3600)
        output = proc.stdout + proc.stderr
        ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
        total = int(ran.group(1)) if ran else 0
        skipped = re.findall(r"skipped ['\"]([^'\"]*)['\"]", output)
        if proc.returncode != 0 or not ran:
            failures = re.findall(r"^(?:FAIL|ERROR): (\S+)", output, flags=re.M)
            failed.append(f"{name}: {', '.join(failures[:4]) or (output.strip().splitlines() or ['no output'])[-1]}")
        elif skipped and (len(skipped) >= total or total == 0):
            notes.append(f"{name} skipped ({skipped[0]})")
        else:
            ran_total += total - len(skipped)
            notes.append(f"{name} {total - len(skipped)} ok" + (f", {len(skipped)} skipped" if skipped else ""))
    if failed:
        return FAIL, "; ".join(failed)
    if ran_total == 0:
        return SKIP, "; ".join(notes) or "no save tests found"
    return PASS, "; ".join(notes)


register("saves", suite_saves)
