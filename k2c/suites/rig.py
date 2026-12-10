# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rig suite: builds the desktop rig and drives real headless game instances."""
from __future__ import annotations

import os
import re
import subprocess
import sys

from ..testing import FAIL, PASS, ROOT, SKIP, register


def suite_rig() -> tuple[str, str]:
    env = dict(os.environ, K2C_RUN_RIG="1")
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests/integration",
                           "-p", "test_rig*.py", "-t", ".", "-v"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=3600)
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
    return PASS, f"{total} tests, {len(skipped)} skipped, {ran.group(2)}s"


register("rig", suite_rig)
