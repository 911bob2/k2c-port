# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless-browser helpers (Chrome or Edge) for render_chosen.py.

Nothing is installed; the browser's profile goes to a temporary folder that the caller removes.
"""
import shutil
import subprocess
import sys
from pathlib import Path

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/chromium", "/usr/bin/google-chrome",
]


def browser():
    for p in BROWSERS:
        if Path(p).exists():
            return p
    for name in ("chrome", "chromium", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("no Chrome, Chromium or Edge found")


def run(tmp, *args):
    cmd = [browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
           "--force-device-scale-factor=1", f"--user-data-dir={tmp / 'profile'}", *args]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)


def shot(tmp, url, out, w, h):
    out = Path(out)
    out.unlink(missing_ok=True)
    run(tmp, f"--window-size={w},{h}", f"--screenshot={out}", url)
    if not out.exists():
        sys.exit(f"screenshot failed: {out}")
