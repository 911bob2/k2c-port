# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the browser build in Firefox, to say from a real run whether it works there.

Chrome is driven through its DevTools protocol (:mod:`k2c.webrun`); Firefox has none that this
project speaks. It does not need one for the question asked here: the game dials the test runner
by itself (docs/port/automation.md, "In a browser"), so a Firefox started on the page with the usual
``K2C_*`` settings is steered through the automation channel alone. What cannot be done this
way is anything that looks at the page from outside (console, frame times, the page's menu).

An instance is one Firefox with a profile of its own; starting it again on the same profile is
how a test finds out whether the save was kept.
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import automation, websocket
from .androidsdk import ToolError
from .webrun import PROFILES, WebClient, _settings, page_url

#: Preferences of a test profile: no first-run pages or update checks, sound allowed to start
#: without a click (the page is started by a setting, not by its Play button) and played at
#: volume zero.
PREFERENCES = {
    "app.update.auto": False,
    "app.update.enabled": False,
    "app.normandy.enabled": False,
    "browser.aboutwelcome.enabled": False,
    "browser.shell.checkDefaultBrowser": False,
    "browser.startup.homepage_override.mstone": "ignore",
    "browser.sessionstore.resume_from_crash": False,
    "browser.tabs.warnOnClose": False,
    "datareporting.policy.dataSubmissionEnabled": False,
    "datareporting.healthreport.uploadEnabled": False,
    "toolkit.telemetry.reportingpolicy.firstRun": False,
    "media.autoplay.default": 0,
    "media.autoplay.blocking_policy": 0,
    "media.volume_scale": "0.0",
}


def find_firefox() -> Path:
    """Firefox's executable: ``K2C_FIREFOX``, then the usual places."""
    explicit = os.environ.get("K2C_FIREFOX")
    if explicit:
        if Path(explicit).is_file():
            return Path(explicit)
        raise ToolError(f"K2C_FIREFOX points to {explicit}, which is not a file")
    candidates: list[Path] = []
    if sys.platform == "win32":
        for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), r"C:\Program Files"):
            if root:
                candidates.append(Path(root) / "Mozilla Firefox" / "firefox.exe")
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/Firefox.app/Contents/MacOS/firefox"))
    else:
        found = shutil.which("firefox")
        if found:
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ToolError("Firefox was not found (set K2C_FIREFOX to its executable)")


def version(firefox: Path) -> str:
    """The product version from ``application.ini`` beside the executable (asking the executable
    itself would start a browser on some systems)."""
    for folder in (firefox.parent, firefox.parent.parent / "Resources"):
        ini = folder / "application.ini"
        if ini.is_file():
            for line in ini.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Version="):
                    return line.split("=", 1)[1].strip()
    return "unknown"


def write_preferences(profile: Path, preferences: dict | None = None) -> Path:
    """``user.js`` in ``profile``: read at every start, so the values hold for the whole test."""
    profile.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, value in sorted({**PREFERENCES, **(preferences or {})}.items()):
        text = "true" if value is True else "false" if value is False else \
            str(value) if isinstance(value, int) else '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'
        lines.append(f'user_pref("{name}", {text});')
    target = profile / "user.js"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


@dataclass
class FirefoxInstance:
    name: str
    site: str
    profile: Path
    firefox: Path
    settings: dict
    headless: bool = True
    window: tuple[int, int] = (1280, 720)
    process: subprocess.Popen | None = None
    listener: websocket.Server | None = None
    token: str | None = None
    url: str = ""
    _client: automation.Client | None = None

    def start(self) -> "FirefoxInstance":
        """Start Firefox on the page (again, after :meth:`stop`: same profile, so same saves)."""
        if self.process is not None and self.process.poll() is None:
            raise ToolError(f"instance {self.name} is running already")
        self.listener = websocket.Server("127.0.0.1", 0)
        self.token = secrets.token_hex(16)
        self.url = page_url(self.site, _settings(self.listener.port, self.token, self.settings, True))
        argv = [str(self.firefox), "-no-remote", "-new-instance", "-profile", str(self.profile),
                "-width", str(self.window[0]), "-height", str(self.window[1])]
        if self.headless:
            argv.append("-headless")
        if sys.platform == "win32":
            argv.append("-wait-for-browser")           # the started process stays for as long as the browser does
        argv.append(self.url)
        self.process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL)
        return self

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def client(self, timeout: float = 300.0) -> automation.Client:
        if self._client is not None and self._client.closed:
            self._client = None
        if self._client is None:
            if self.listener is None or self.token is None:
                raise ToolError(f"instance {self.name} is not started")
            self._client = WebClient.accept(self.listener, self.token, timeout=timeout, alive=self.running)
        return self._client

    def stop(self) -> None:
        """Close the browser (every process of it) and the automation listener; the profile stays."""
        if self._client is not None:
            try:
                self._client.close()
            except OSError:
                pass
            self._client = None
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        process, self.process = self.process, None
        if process is None:
            return
        if process.poll() is None:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
            else:
                process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=20)

    def kill(self) -> None:
        """Stop the browser and delete its profile (the files stay locked for a moment after the
        processes are gone, so the deletion is tried for a few seconds)."""
        self.stop()
        deadline = time.monotonic() + 10
        while self.profile.exists():
            shutil.rmtree(self.profile, ignore_errors=True)
            if time.monotonic() >= deadline:
                break
            time.sleep(0.25)


def launch(site: str, name: str, settings: dict[str, str] | None = None, headless: bool = True,
           window: tuple[int, int] = (1280, 720), profiles: Path | None = None,
           preferences: dict | None = None) -> FirefoxInstance:
    """Start Firefox on ``site`` with a fresh profile; the game starts by itself and dials in."""
    firefox = find_firefox()
    profile = (profiles or PROFILES) / f"{name}-firefox-{secrets.token_hex(4)}"
    write_preferences(profile, preferences)
    return FirefoxInstance(name, site, profile, firefox, dict(settings or {}), headless, window).start()
