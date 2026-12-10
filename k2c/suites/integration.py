# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration suite: drives real external tools (Android build-tools, .NET, ...)."""
from __future__ import annotations

import re
import sys

from ..testing import FAIL, PASS, ROOT, SKIP, _run, register


def suite_integration() -> tuple[str, str]:
    code, output = _run([sys.executable, "-m", "unittest", "discover", "-s", "tests/integration", "-t", ".", "-v"],
                        cwd=ROOT, timeout=3600)
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    skipped = len(re.findall(r"\.\.\. skipped", output))
    if not ran:
        return FAIL, (output.strip().splitlines() or ["no output"])[-1]
    total = int(ran.group(1))
    if code != 0:
        failures = re.findall(r"^(?:FAIL|ERROR): (\S+)", output, flags=re.M)
        return FAIL, f"{total} tests, failing: {', '.join(failures[:6]) or 'see output'}"
    if total and skipped == total:
        return SKIP, f"all {total} tests skipped (prerequisites missing)"
    return PASS, f"{total} tests, {skipped} skipped, {ran.group(2)}s"


register("integration", suite_integration)
