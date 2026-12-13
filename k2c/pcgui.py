# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's window: the five steps of ``k2c-patcher wizard`` as screens. tkinter only; it
ships with Python. The window does no work itself: each job (find the copy Steam has, step 2, the
server check, the build) runs in the console program, started for it without a console window, and
what that program says comes back as the same lines and events (``k2c.pcengine`` has the protocol).
This module imports ``k2c.pcpatcher`` and ``k2c.pcsteam`` for their texts and checks of what is
typed, nothing that builds.

    python -m k2c pcgui                          open the window
    python -m k2c pcgui --self-test <folder>     walk every screen with a stand-in engine in the console
                                                 program (nothing is downloaded or built) and save a
                                                 picture of each
    python -m k2c pcgui --drive <script.json>    walk the screens by a script of choices (tests)

The packaged ``K2C_Patcher_gui.exe`` (Linux: ``k2c-patcher-gui``) runs :func:`launch` and starts
``K2C_Patcher_cli.exe`` (``k2c-patcher``) beside it; from a checkout the jobs run in
``python -m k2c.pcpatcher``.

The parts, top to bottom: :class:`Flow` (what each screen shows and allows, fed by the engine's
events; no display, unit-tested), :class:`Local` and :class:`StandInLocal` (what the window reads
itself: free space, memory, the last results), :class:`Child` and :class:`ChildEngine` (a job in the
console program, and Stop), :class:`GuiConsole` (the job's lines and events into a queue),
:class:`Questions` (the sign-in's questions answered from the window), :class:`Window` (tkinter),
:class:`Driver` (scripts and the self-test), pictures (:func:`capture`) and the icon
(:func:`icon_grid`, :func:`write_icon`). See docs/patchers/pc-patcher.md, "The window".
"""
from __future__ import annotations

import io
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zlib
from pathlib import Path

from . import pcpatcher, pcsteam
from .androidsdk import ToolError

# -- what the screens say -----------------------------------------------------------------------

#: The screens in order. "result" and "failure" follow "building".
SCREENS = ("start", "target", "game", "downloads", "server", "build", "building")
STEP = {"target": 1, "game": 2, "downloads": 3, "server": 4, "build": 5, "building": 5, "result": 5, "failure": 5}
TITLES = {"target": "What do you want to build?", "game": "Your copy of the game", "downloads": "Downloads",
          "server": "Server", "build": "Build", "building": "Building", "result": "Your game is ready",
          "failure": "The build stopped"}
TARGET_CARDS = (
    ("android", "Android game", "An app for your phone, about 3 GB. You copy it to the phone and play there."),
    ("web", "Browser file", "One file of about 1.7 GB that you open on the K2C Port website, on any computer."),
    ("both", "Both", "The app and the browser file, one after the other."),
)
ROUTE_CARDS = (
    ("steam", "Sign in with Steam", "The patcher downloads the game with your account."),
    ("found", "Use the copy on this PC", "Steam already has the Mac version here."),
    ("files", "I have the files", "A folder or a zip of the Mac version."),
)
#: The stages in plain words where the engine's own title is technical.
STAGE_WORDS = {"convert": "Translate the game's code", "shaders": "Prepare the graphics effects",
               "java": "Build the app's own part", "link-native": "Put the game's code together",
               "registration": "Write the engine's start-up tables"}
STAGE_WORDS_BY_TARGET = {("compile", False): "Compile for Android phones", ("compile", True): "Compile for the browser"}
#: With "both": each part's share of the whole time (measured: 14.5 and 29.8 minutes).
PART_SHARE = {"android": 0.33, "web": 0.67}
TARGET_WORDS = {"android": "Android game", "web": "Browser file"}
SIGNED_IN_PREFIX = "Signed in."
APPROVAL_WAITING_TEXT = pcsteam.APPROVAL_WAITING_TEXT
#: The engine's sentences that are about the console, as the window says them.
CONSOLE_WORDS = (
    ("Run the same command again to go on from this stage.", "Retry goes on from this stage."),
    ("Run the patcher again: it goes on from where it stopped.", "Try again: it goes on from where it stopped."),
    ("Use --use-anyway to build with them all the same.", "Choose another copy, or use these files anyway."),
)
KEY_TEXT = ("Updates must be signed with the same key, or Android makes you uninstall first and your saves are "
            "lost. Keep a copy of the key folder somewhere safe, and put it back before you build an update on "
            "another PC.")
APK_TEXT = ("Copy it to your phone with a USB cable or a cloud drive, then open it in the phone's Files app.",
            "Android asks once whether that app may install apps: allow it, then tap Install.")
WEB_TEXT = ("Copy it to the computer you want to play on, open the Play page of the K2C Port website there and pick "
            "the file. Nothing is uploaded.")
DLC_UNVERIFIED = pcpatcher.NO_DLC_TEXT


def update_link(address) -> str:
    """The version check's link when it is an https:// address the window may open, else ""."""
    if not isinstance(address, str):
        return ""
    address = address.strip()
    if not address.startswith("https://") or len(address) > 400 or any(c.isspace() for c in address) \
            or "@" in address.split("/", 3)[2]:
        return ""
    return address


def stand_in_release() -> dict:
    """The stand-in engine's release file: a patcher one minor version newer than this one, with a
    page, and the patch this one builds (the self-test's start screen shows the notice)."""
    numbers = [int(part) if part.isdigit() else 0 for part in pcpatcher.PATCHER_VERSION.split("-")[0].split(".")]
    numbers = (numbers + [0, 0, 0])[:3]
    newer = f"{numbers[0]}.{numbers[1] + 1}.0"
    return {"patcher": {"version": newer, "page": f"https://example.org/k2c/releases/patcher-{newer}",
                        "pc": {"version": newer, "file": f"k2c-patcher-{newer}-windows-x64.zip",
                               "url": f"https://example.org/k2c/k2c-patcher-{newer}-windows-x64.zip",
                               "bytes": 1, "sha256": "0" * 64}},
            "games": {pcpatcher.GAME_VERSION: {"patch": pcpatcher.versions.PATCH_VERSION, "protocol": 1}}}


def plain_reason(text: str) -> str:
    """An engine error as the window shows it: its first letter capital, console advice reworded."""
    text = str(text).strip()
    for console, window in CONSOLE_WORDS:
        text = text.replace(console, window)
    return text[:1].upper() + text[1:]


def stage_words(stage_id: str, title: str, web: bool) -> str:
    return STAGE_WORDS_BY_TARGET.get((stage_id, web)) or STAGE_WORDS.get(stage_id) or title


def delete_label(size: int) -> str:
    """The button that deletes a failed copy from the patcher's folder: "Delete the old copy (2.9 GB)"."""
    return f"Delete the old copy ({pcpatcher.gb_text(size)})"


def depot_command() -> str:
    return f"download_depot {pcpatcher.APP_ID} {pcpatcher.DEPOT_MACOS} {pcpatcher.DEPOT_MANIFEST}"


def size_text(size: int | None) -> str:
    if not size:
        return ""
    return f"{size / 2**30:.2f} GB" if size >= 2**30 else f"{size / 2**20:.0f} MB"


def _existing(path: Path) -> Path | None:
    for candidate in [Path(path), *Path(path).parents]:
        if candidate.exists():
            return candidate
    return None


def device_of(path) -> int | None:
    """Linux and macOS: the file system a path is on (of its nearest existing folder), or None."""
    found = _existing(Path(path))
    try:
        return found.stat().st_dev if found is not None else None
    except OSError:
        return None


def mount_point(path) -> str:
    """The folder a path's file system is mounted at (``/media/you/USB``), for "saved on ..."."""
    found = _existing(Path(path))
    if found is None:
        return str(path)
    found = found.resolve()
    while found.parent != found and not os.path.ismount(found):
        found = found.parent
    return str(found)


def default_outputs(downloads: Path | None = None) -> dict[str, str]:
    """Where results go unless the player picks another place: the Downloads folder (a synced
    Documents folder would upload 3 GB)."""
    folder = Path(downloads) if downloads else Path.home() / "Downloads"
    if downloads is None and not folder.is_dir():
        folder = Path.home()
    return {"android": str(folder / pcpatcher.APK_NAME), "web": str(folder / pcpatcher.BUNDLE_NAME),
            "both": str(folder / "K2C")}


# -- the flow: what each screen shows and allows ------------------------------------------------

class Flow:
    """The window's state. Every change comes from the player (the methods) or from the engine
    (:meth:`on_event`); the window only draws it. Holds no password and no code: those go from the
    fields straight to the engine (:class:`Questions`)."""

    LOG_LIMIT = 20000

    def __init__(self, outputs: dict[str, str] | None = None, last: list[dict] | None = None,
                 low_memory: bool = False, free_gb=None):
        self.screen = "start"
        self.target = "android"
        self.found: dict | None = None
        self.found_known = False
        self.route = "steam"
        self.files = ""
        self.outputs = dict(outputs or default_outputs())
        self.last = list(last or [])
        self.free_gb = free_gb or (lambda path: None)
        self.low_memory = bool(low_memory)
        self.low_memory_auto = bool(low_memory)
        self.agreed = False
        self.server = pcpatcher.DEFAULT_SERVER
        self.server_result: tuple[bool, str] | None = None
        self.server_busy = False
        self.server_error = ""
        self.log: list[str] = []
        self.details = False
        self.update: dict | None = None       # the version check's notice (the updates job)
        self.patching: str | None = None      # the Update of a patch (the patch job): running, done, failed
        self.patch_detail = ""
        self.confirm: str | None = None       # "stop", "close" or "delete" while the window asks
        self._moved = 0.0
        self.reset_source()
        self.reset_build()

    # -- step 2 --
    def reset_source(self) -> None:
        self.source_busy = False
        self.source_ready = False
        self.source: str | None = None
        self.verdict: dict | None = None
        self.deciding = False
        self.delete_offer: dict | None = None  # {"bytes": n}: the failed copy is the patcher's own
        self.use_anyway = False
        self.signin = "form"                   # form, waiting, code, approval
        self.code_email = False
        self.signin_note = ""
        self.owned = ""
        self.activity = ""
        self.fraction: float | None = None
        self.detail = ""
        self.error = ""

    # -- the build --
    def reset_build(self) -> None:
        self.build_state: str | None = None    # running, done, failed, stopped
        self.parts: list[str] = []
        self.part = 0
        self.stages: list[list] = []           # [id, words, state, seconds]
        self.part_overall = 0.0
        self.phase = ""
        self.build_detail = ""
        self.started: float | None = None
        self.finished: float | None = None
        self.reason = ""
        self.report: dict | None = None
        self.web = False

    # -- what the header and the footer show --
    def step(self) -> int | None:
        return STEP.get(self.screen)

    def title(self) -> str:
        if self.screen == "failure" and self.build_state == "stopped":
            return "Stopped"
        return TITLES.get(self.screen, "K2C Port Patcher")

    def routes(self) -> list[str]:
        return [route for route, _, _ in ROUTE_CARDS if route != "found" or self.found]

    def too_old(self) -> bool:
        """The version check's answer says this patcher may no longer build (``pcupdates.too_old``):
        no new build starts; settings, the log and what was built before stay. A build that runs
        goes on."""
        return bool(self.update and self.update.get("too_old"))

    def primary(self, fields_ok: bool = True) -> tuple[str | None, bool, str | None]:
        """The primary button: (label, enabled, action). ``fields_ok``: the fields the action needs are filled."""
        screen = self.screen
        if screen == "start":
            return ("Start", False, None) if self.too_old() or self.patching == "running" else ("Start", True, "next")
        if screen in ("target", "downloads"):
            return "Next", screen == "target" or self.agreed, "next"
        if screen == "game":
            if self.source_busy:
                if self.deciding:
                    return "Next", False, None
                if self.signin == "code":
                    return "Send code", fields_ok, "send-code"
                if self.signin == "approval":
                    return "Continue", True, "approve"
                if self.activity.startswith("Downloading"):
                    return "Downloading…", False, None
                return ("Signing in…" if self.route == "steam" and not self.owned else "Checking…"), False, None
            if self.source_ready:
                return "Next", True, "next"
            if self.route == "steam":
                return "Sign in", fields_ok, "sign-in"
            if self.route == "found":
                return "Check this copy", bool(self.found), "check"
            return "Check the files", bool(self.files.strip()), "check"
        if screen == "server":
            return "Next", not self.server_busy and self.server_valid(), "next"
        if screen == "build":
            return "Start the build", bool(self.out().strip()) and not self.too_old(), "build"
        if screen == "failure":
            return ("Go on" if self.build_state == "stopped" else "Retry"), not self.too_old(), "retry"
        if screen == "result":
            return "Close", True, "close"
        return None, False, None

    def can_go_back(self) -> bool:
        if self.screen in ("start", "result") or self.confirm:
            return False
        return not (self.screen == "building" and self.build_state == "running")

    # -- moving between screens --
    def next(self) -> None:
        index = SCREENS.index(self.screen)
        if self.primary()[2] != "next":
            raise ValueError(f"the {self.screen} screen cannot go on now")
        self.screen = SCREENS[index + 1]

    def back(self) -> None:
        if not self.can_go_back():
            return
        if self.screen == "failure":
            self.screen = "build"
            return
        index = SCREENS.index(self.screen)
        self.screen = SCREENS[max(0, index - 1)]

    def build_something_else(self) -> None:
        self.reset_build()
        self.agreed = False
        self.screen = "target"

    # -- the player's choices --
    def choose_target(self, target: str) -> None:
        if target not in pcpatcher.TARGETS:
            raise ValueError(target)
        if target != self.target:
            self.target = target
            self.agreed = False                 # the terms differ by target

    def choose_route(self, route: str) -> None:
        if route not in self.routes():
            raise ValueError(route)
        if route != self.route and not self.source_busy:
            self.route = route
            self.reset_source()

    def set_files(self, text: str) -> None:
        if text != self.files and not self.source_busy:
            self.files = text
            if self.route == "files":
                self.reset_source()

    def agree(self, yes: bool) -> None:
        self.agreed = bool(yes)

    def set_server(self, text: str) -> None:
        if text != self.server:
            self.server = text
            self.server_result = None
            self.server_error = ""

    def server_valid(self) -> bool:
        try:
            pcpatcher.split_server(self.server_text())
            return True
        except ToolError:
            return False

    def server_text(self) -> str:
        return self.server.strip() or pcpatcher.DEFAULT_SERVER

    def out(self) -> str:
        return self.outputs.get(self.target, "")

    def set_out(self, text: str) -> None:
        self.outputs[self.target] = text

    def set_low_memory(self, yes: bool) -> None:
        self.low_memory = bool(yes)

    def disk_lines(self) -> list[str]:
        """The free-space lines of step 1 and step 5: what the target needs, what the drives have."""
        need = pcpatcher.disk_text(self.target)
        home = pcpatcher.home()
        free = self.free_gb(home)
        lines = [need + (f" You have {free:.0f} GB." if free is not None else "")]
        if self.screen == "build" and self.out().strip():
            out = Path(self.out().strip())
            if os.name == "nt":
                where = out.anchor.rstrip(os.sep) if (out.anchor and home.anchor
                                                       and out.anchor.lower() != home.anchor.lower()) else None
            else:                                   # no drive letters: another file system is another drive
                where = mount_point(out) if device_of(out) != device_of(home) else None
            if where:
                there = self.free_gb(out)
                size = {"android": "about 3 GB", "web": "about 1.7 GB", "both": "about 4.6 GB"}[self.target]
                lines.append(f"The result ({size}) is saved on {where}"
                             + (f", which has {there:.0f} GB free." if there is not None else "."))
        return lines

    def build_choices(self) -> dict:
        """What :func:`k2c.pcpatcher.build` is called with. No DLC: the build takes it from the copy
        (the Steam manifest of the copy found here, ``owned.json`` of the sign-in, none for files)."""
        if not self.source_ready:
            raise ValueError("step 2 has no checked copy")
        return {"target": self.target, "out_apk": Path(self.out().strip()),
                "depot": Path(self.source) if self.route == "files" else None,
                "server": self.server_text(), "low_memory": self.low_memory, "use_anyway": self.use_anyway,
                "signed_in": self.route == "steam"}

    def start_build(self, now: float | None = None) -> None:
        self.reset_build()
        self.build_state = "running"
        self.parts = ["android", "web"] if self.target == "both" else [self.target]
        self.web = self.parts[0] == "web"
        self.phase = "Getting ready"
        self.started = time.monotonic() if now is None else now
        self.screen = "building"
        self.add_log(f"---- build {time.strftime('%Y-%m-%d %H:%M:%S')}: {self.target} ----")

    def overall(self) -> float:
        if not self.parts:
            return 0.0
        if len(self.parts) == 1:
            return self.part_overall
        done = sum(PART_SHARE[name] for name in self.parts[:self.part])
        return min(1.0, done + PART_SHARE[self.parts[self.part]] * self.part_overall)

    def left_text(self, now: float | None = None) -> str:
        now = time.monotonic() if now is None else now
        if self.build_state != "running" or self.started is None:
            return ""
        overall = self.overall()
        if overall < 0.05:
            return ""
        seconds = (now - self.started) * (1 - overall) / overall
        return f"about {max(1, round(seconds / 60))} min left"

    def elapsed_text(self, now: float | None = None) -> str:
        if self.started is None:
            return ""
        end = self.finished if self.finished is not None else (time.monotonic() if now is None else now)
        seconds = int(end - self.started)
        return f"Elapsed {seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"

    def results(self) -> list[tuple[str, str, int]]:
        """(kind, path, bytes) of each file the build made."""
        report = self.report or {}
        found = []
        for part in ([report] + [report.get(name) for name in ("android", "web") if isinstance(report.get(name), dict)]):
            if not isinstance(part, dict):
                continue
            if "apk" in part:
                found.append(("android", part["apk"]["path"], part["apk"]["bytes"]))
            if "bundle" in part:
                found.append(("web", part["bundle"]["path"], part["bundle"]["bytes"]))
        return found

    # -- the log --
    def add_log(self, text: str) -> None:
        for line in str(text).splitlines() or [""]:
            self.log.append(line)
        if len(self.log) > self.LOG_LIMIT:
            del self.log[:len(self.log) - self.LOG_LIMIT]

    def log_text(self) -> str:
        return "\n".join(self.log) + "\n"

    # -- the Update of a patch (the patch job) --
    def can_update(self) -> bool:
        """The start screen's Update: a patch this patcher can download is on offer, and none is
        being downloaded."""
        return bool(self.update and self.update.get("offer")) and self.patching != "running"

    def start_patch(self) -> None:
        self.patching, self.patch_detail = "running", "Downloading the patch"

    def on_patch_event(self, kind: str, fields: dict) -> None:
        if kind == "download":
            done, total = fields.get("done") or 0, fields.get("total") or 0
            if total:
                self.patch_detail = f"Downloading patch {(self.update or {}).get('patch', '')}: " \
                                    f"{done / 1024:,.0f} of {total / 1024:,.0f} KB"
        elif kind == "line":
            self.add_log(fields.get("text", ""))
        elif kind == "done":
            result = fields.get("result") or {}
            self.patching, self.patch_detail = "done", ""
            self.update = {"text": str(result.get("text") or "The patch is installed.")[:300], "page": "",
                           "too_old": False, "offer": False, "patch": str(result.get("patch") or "")[:40]}
        elif kind in ("failed", "stopped"):
            text = plain_reason(fields.get("text", "")) if kind == "failed" else "The download was stopped."
            self.add_log("error: " + text)
            self.patching, self.patch_detail = "failed", text

    # -- the engine's events --
    def on_event(self, kind: str, fields: dict, now: float | None = None) -> None:
        job = fields.get("job")
        now = time.monotonic() if now is None else now
        if kind == "update":
            told = fields.get("notice")
            if isinstance(told, dict) and str(told.get("text") or "").strip():
                self.update = {"text": str(told["text"]).strip()[:300], "page": update_link(told.get("page")),
                               "too_old": told.get("too_old") is True,
                               "offer": told.get("update") is True and told.get("too_old") is not True,
                               "patch": str(told.get("patch") or "")[:40]}
            return
        if job == "patch":
            self.on_patch_event(kind, fields)
            return
        if kind == "found":
            self.found = fields.get("value")
            self.found_known = True
            if not self.found and self.route == "found":
                self.route = "steam"
            return
        if kind == "line":
            text = fields.get("text", "")
            self.add_log(text)
            if job == "source":
                if text.startswith(SIGNED_IN_PREFIX):
                    self.owned = text
                    self.signin = "waiting"
                    self.signin_note = ""
                elif text in (pcsteam.WRONG_CODE_TEXT, APPROVAL_WAITING_TEXT):
                    self.signin_note = text
                elif text.startswith("getting the Steam library") or text.startswith("getting the Java"):
                    self.activity = "Getting what the sign-in needs (once)"
            return
        if kind == "moving":
            if now - self._moved >= 10:
                self._moved = now
                self.add_log("  " + fields.get("text", ""))
            return
        if kind == "output":
            self.add_log("    " + fields.get("text", ""))
            return
        if kind == "ask":
            self.signin = "approval" if fields.get("question") == "approval" else "code"
            self.code_email = bool(fields.get("email"))
            self.activity, self.fraction, self.detail = "", None, ""
            return
        if kind in ("check", "game", "download", "unpack"):
            done, total = fields.get("done") or 0, fields.get("total") or 0
            if not total:
                return
            fraction = max(0.0, min(1.0, done / total))
            if kind == "check":
                words, detail = "Checking the game files", f"{done:,} of {total:,} files"
            elif kind == "game":
                words, detail = "Downloading the game from Steam", f"{done:,} of {total:,} MB"
            elif kind == "unpack":
                words, detail = "Unpacking the zip", f"{done:,} of {total:,} files"
            else:
                words = ("Getting the build tools (once)" if job == "build" else "Getting what the sign-in needs (once)")
                detail = f"{done / 2**20:,.0f} of {total / 2**20:,.0f} MB"
            if job == "build":
                self.phase, self.build_detail = words, detail
            else:
                self.activity, self.fraction, self.detail = words, fraction, detail
            return
        if kind == "verdict":
            self.verdict = {"state": fields.get("state"), "text": fields.get("text", ""), "names": fields.get("names", [])}
            if job == "source":
                self.activity, self.fraction, self.detail = "", None, ""
            return
        if kind == "decide":
            self.deciding = True
            offer = fields.get("delete")
            self.delete_offer = offer if isinstance(offer, dict) and isinstance(offer.get("bytes"), int) else None
            return
        if kind == "phase":
            name = fields.get("name")
            if name == "source":
                self.phase = "Checking your game files"
            elif name == "server":
                self.phase = "Asking the server"
            elif name == "tools":
                target = fields.get("target")
                if target in self.parts:
                    self.part = self.parts.index(target)
                    self.web = target == "web"
                    self.part_overall = 0.0
                    self.stages = []
                self.phase = "Getting the build tools (once)"
            self.build_detail = ""
            return
        if kind == "plan":
            self.web = bool(fields.get("web"))
            self.stages = [[stage_id, stage_words(stage_id, title, self.web), "waiting", None, title]
                           for stage_id, title in fields.get("stages", [])]
            self.part_overall = 0.0
            return
        if kind == "stage":
            for row in self.stages:
                if row[0] == fields.get("id"):
                    row[2] = fields.get("state", "running")
                    row[3] = fields.get("seconds")
                    if row[2] == "running":
                        self.phase, self.build_detail = row[1], ""
            return
        if kind == "progress":
            self.part_overall = max(0.0, min(1.0, float(fields.get("overall") or 0.0)))
            done, total = fields.get("done") or 0, fields.get("total") or 0
            self.build_detail = f"{done:,} of {total:,}" if total > 1 else ""
            return
        if kind == "done":
            if job == "source":
                self.source_busy = False
                self.source_ready = True
                self.source = str((fields.get("result") or {}).get("source") or "")
                self.deciding = False
                self.delete_offer = None
                self.signin = "form" if self.route == "steam" else self.signin
                self.activity, self.fraction, self.detail = "", None, ""
            elif job == "server":
                self.server_busy = False
                self.server_result = tuple(fields.get("result") or (False, ""))
            elif job == "build":
                self.build_state = "done"
                self.finished = now
                self.report = fields.get("result")
                self.part_overall = 1.0
                self.part = len(self.parts) - 1 if self.parts else 0
                self.last = [{"kind": kind_, "path": path, "bytes": size} for kind_, path, size in self.results()]
                self.screen = "result"
            return
        if kind in ("failed", "stopped"):
            text = plain_reason(fields.get("text", "")) if kind == "failed" else ""
            if text:
                self.add_log("error: " + text)
            if job == "source":
                self.source_busy = False
                self.deciding = False
                self.delete_offer = None
                self.signin = "form"
                self.signin_note = ""
                self.activity, self.fraction, self.detail = "", None, ""
                self.error = text
                if kind == "stopped":
                    self.owned = ""
            elif job == "server":
                self.server_busy = False
                self.server_error = text
            elif job == "build":
                self.build_state = kind
                self.finished = now
                for row in self.stages:                 # the stage as the screen names it
                    text = text.replace(f"'{row[4]}'", f"'{row[1]}'")
                self.reason = text
                for row in self.stages:
                    if row[2] == "running":
                        row[2] = "failed" if kind == "failed" else "stopped"
                self.confirm = None if self.confirm == "stop" else self.confirm
                self.screen = "failure"
            return


# -- what the window reads itself ---------------------------------------------------------------------

class Local:
    """What the window reads itself, without the console program: free space, whether memory is
    short, the last results (``window.json``) and the key folder."""

    def free_gb(self, path) -> float | None:
        path = Path(path)
        for candidate in [path, *path.parents]:
            if candidate.exists():
                try:
                    return shutil.disk_usage(candidate).free / 2**30
                except OSError:
                    return None
        return None

    def low_memory(self) -> bool:
        from . import pctools
        headroom = pctools.commit_headroom_mb()
        return bool(headroom is not None and headroom < pcpatcher.LOW_MEMORY_BELOW_MB)

    def last_result(self) -> list[dict]:
        try:
            last = json.loads((pcpatcher.home() / "window.json").read_text(encoding="utf-8")).get("last") or []
        except (OSError, ValueError, AttributeError):
            return []
        return [item for item in last if isinstance(item, dict) and Path(str(item.get("path"))).is_file()]

    def remember(self, last: list[dict]) -> None:
        """The last results, for the start screen: paths and sizes only."""
        try:
            path = pcpatcher.home() / "window.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"last": last}, indent=1) + "\n", encoding="utf-8")
        except OSError:
            pass

    def key_folder(self) -> Path:
        return pcpatcher.home() / "keys"


class StandInLocal(Local):
    """:class:`Local` for the self-test and the tests: made-up figures, the last results in memory."""

    def __init__(self):
        self.remembered: list[dict] = []

    def free_gb(self, path) -> float | None:
        return 95.0

    def low_memory(self) -> bool:
        return False

    def last_result(self) -> list[dict]:
        return list(self.remembered)

    def remember(self, last: list[dict]) -> None:
        self.remembered = list(last)

    def key_folder(self) -> Path:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "k2c-patcher" / "keys"


# -- a job in the console program ----------------------------------------------------------------------

#: The protocol's version (``k2c.pcengine.PROTOCOL``; a unit test holds the two equal).
PROTOCOL = 3


class Stopped(KeyboardInterrupt):
    """Stop was pressed: raised in the worker at the job's next line or event."""


class ChildFailure(Exception):
    """The console program met an error it did not expect: ``text`` and its ``trace``."""

    def __init__(self, text: str, trace: str = ""):
        super().__init__(text)
        self.text, self.trace = text, trace


def console_command() -> list[str]:
    """How the window starts the console program: the packaged one beside this program, else this
    checkout's ``python -m k2c.pcpatcher``."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name(pcpatcher.first_program()))]
    return [sys.executable, "-m", "k2c.pcpatcher"]


def _child_environment() -> dict:
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    if not getattr(sys, "frozen", False):          # a checkout: the package is found from anywhere
        root = str(Path(__file__).resolve().parent.parent)
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, [root, environment.get("PYTHONPATH")]))
    return environment


def kill_tree(proc: subprocess.Popen) -> None:
    """End a process and every process it started. Windows: ``taskkill /T``; elsewhere its process
    group (the window starts each job in a session of its own)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        import signal
        for sign in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sign)
            except OSError:
                break
            try:
                proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                continue
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


class Child:
    """One job in the console program: started without a console window (Windows) or in a session of
    its own (elsewhere), the request on its stdin, its messages read from its stdout, its stderr into
    ``stderr_line``. :meth:`stop` asks it to stop and ends its process tree when it has not stopped
    within ``grace`` seconds."""

    def __init__(self, command: list[str], request: dict, stderr_line=None, grace: float = 10.0):
        options = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" \
            else {"start_new_session": True}
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=_child_environment(), **options)
        self.grace = grace
        self.pid = self.proc.pid
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self.stderr_tail: list[str] = []

        def drain():
            show = stderr_line
            for raw in self.proc.stderr:
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                self.stderr_tail = (self.stderr_tail + [text])[-20:]
                if show is not None and text:
                    try:
                        show(text)
                    except BaseException:           # the window stopped listening (Stop): keep draining
                        show = None
        self._drain = threading.Thread(target=drain, daemon=True, name="k2c-job-stderr")
        self._drain.start()
        self.send(request)

    def send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        with self._lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass                              # it has ended; its last lines say why

    def messages(self):
        """Its messages, until its output ends. A line that is not a JSON object becomes a log line."""
        for raw in self.proc.stdout:
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                continue
            try:
                message = json.loads(text)
            except ValueError:
                message = None
            yield message if isinstance(message, dict) else {"event": "line", "text": text}

    def poll(self):
        return self.proc.poll()

    def stop(self) -> None:
        """Ask it to stop; end its process tree when it has not within the grace time."""
        if self._stopping.is_set():
            return
        self._stopping.set()
        self.send({"stop": True})
        try:
            self.proc.wait(timeout=self.grace)
        except subprocess.TimeoutExpired:
            kill_tree(self.proc)

    def finish(self) -> int:
        """Wait for it to end (asked to stop if it still runs), then let go of its pipes."""
        def discard():                            # what it still writes, so it never waits on a full pipe
            try:
                for _ in self.proc.stdout:
                    pass
            except (OSError, ValueError):
                pass
        threading.Thread(target=discard, daemon=True, name="k2c-job-rest").start()
        if self.proc.poll() is None:
            self.stop()
        code = self.proc.wait()
        self._drain.join(5)                         # its last words, for the error
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        return code


def _closed(prompt: str = "") -> str:
    """No questions are answered (a route without a sign-in): a question here ends the job."""
    raise EOFError


class _Quiet(pcpatcher.Console):
    """The console of a job whose lines nobody reads (finding the copy, the server check)."""

    def __init__(self):
        super().__init__(stream=io.StringIO())


class ChildEngine:
    """The window's engine: :class:`Local` for what it reads itself, the console program for the work.
    ``spec`` names the engine the console program uses (``k2c.pcengine.make_engine``); ``command``
    starts the console program (:func:`console_command`)."""

    def __init__(self, local: Local | None = None, spec: dict | None = None, command: list[str] | None = None,
                 grace: float = 10.0):
        self.local = local or Local()
        self.spec = dict(spec or {"engine": "real"})
        self.command = list(command or console_command())
        self.grace = grace
        self.children: set[Child] = set()
        self.released: list[str] = []
        self.calls: list[tuple[str, dict]] = []

    @classmethod
    def real(cls, storage: Path | None = None, parts: Path | None = None, steam_prefix: list[str] | None = None,
             update_check: bool = False, **options) -> "ChildEngine":
        """The real engine; ``storage``, ``parts`` and ``steam_prefix`` (the made-up Steam's command)
        are the tests'. Its version check asks nobody unless ``update_check``."""
        spec = {"engine": "real", "storage": str(storage) if storage else None, "parts": str(parts) if parts else None,
                "steam_prefix": [str(word) for word in steam_prefix] if steam_prefix else None,
                "update_check": bool(update_check)}
        return cls(spec=spec, **options)

    @classmethod
    def stand_in(cls, state: Path, found: bool = True, pace: float = 0.002, holds=(), fail: dict | None = None,
                 server_answers: bool = False, release: dict | None = ..., **options) -> "ChildEngine":
        """The stand-in engine (``k2c.pcengine.StandInEngine``) in the console program, its attempts
        and stages done carried from job to job in the file ``state``. ``release``: the release
        file its version check decides on (default :func:`stand_in_release`; None: no answer)."""
        spec = {"engine": "stand-in", "found": found, "pace": pace, "holds": list(holds),
                "fail": {str(attempt): stage for attempt, stage in (fail or {}).items()},
                "server_answers": server_answers, "state": str(state),
                "release": stand_in_release() if release is ... else release}
        return cls(local=StandInLocal(), spec=spec, **options)

    # -- what the window reads itself --
    def free_gb(self, path) -> float | None:
        return self.local.free_gb(path)

    def low_memory(self) -> bool:
        return self.local.low_memory()

    def last_result(self) -> list[dict]:
        return self.local.last_result()

    def remember(self, last: list[dict]) -> None:
        self.local.remember(last)

    def key_folder(self) -> Path:
        return self.local.key_folder()

    # -- the jobs --
    def release(self, name: str) -> None:
        """The stand-in's holds: let go now and in every later job."""
        self.released.append(name)
        for child in list(self.children):
            child.send({"release": name})

    def close(self) -> None:
        """Stop every job still running (the window closes)."""
        for child in list(self.children):
            threading.Thread(target=child.stop, daemon=True).start()

    def run(self, job: str, args: dict, console, ask=None, ask_secret=None, decide=None):
        """One job in the console program; its result, or the error it ended with raised here
        (``ToolError``, ``EOFError``, :class:`Stopped`, :class:`ChildFailure`)."""
        self.calls.append((job, dict(args)))
        spec = dict(self.spec)
        if spec.get("engine") == "stand-in":
            spec["released"] = list(self.released)
        try:
            child = Child(self.command + ["frontend", job], {"protocol": PROTOCOL, "spec": spec, "args": args},
                          stderr_line=lambda text: console.event("output", text=text), grace=self.grace)
        except OSError as error:
            raise ToolError(f"{Path(self.command[0]).name} could not be started ({error.strerror or error}): it must "
                            "be in the same folder as this window. Unzip the whole patcher again") from error
        self.children.add(child)
        ended = None
        try:
            console.event("process", process=child)       # Stop asks this job to stop
            for message in child.messages():
                kind = message.get("event")
                if kind == "hello":
                    if message.get("protocol") != PROTOCOL:
                        raise ToolError(f"{Path(self.command[0]).name} beside this window speaks protocol "
                                        f"{message.get('protocol')}, not {PROTOCOL}: use the two programs of one "
                                        "package")
                elif kind == "line":
                    console.line(message.get("text", ""))
                elif kind == "moving":
                    console.moving(message.get("text", ""))
                elif kind == "engine":
                    console.event(str(message.get("kind")), **dict(message.get("fields") or {}))
                elif kind == "ask":
                    asker = ask_secret if message.get("secret") else ask
                    try:
                        if asker is None:
                            raise EOFError
                        reply = asker(str(message.get("prompt", "")))
                        child.send({"answer": message.get("id"), "value": reply})
                        del reply
                    except EOFError:
                        child.send({"answer": message.get("id"), "eof": True})
                elif kind == "decide":
                    yes = decide(dict(message.get("checked") or {})) if decide is not None else False
                    if yes == pcpatcher.DELETE:
                        child.send({"answer": message.get("id"), "value": False, "delete": True})
                    else:
                        child.send({"answer": message.get("id"), "value": yes is True})
                elif kind == "update":
                    console.event("update", notice=dict(message.get("notice") or {}))
                elif kind in ("result", "error", "stopped"):
                    ended = message
        finally:
            code = child.finish()
            self.children.discard(child)
        stopping = bool(getattr(console, "stopping", False))
        if ended is None:
            if stopping:
                raise Stopped()
            why = next((line for line in reversed(child.stderr_tail) if line.strip()), "")
            raise ToolError(f"the console program ended without an answer (exit code {code})"
                            + (f": {why}" if why else ""))
        if ended["event"] == "result":
            return ended.get("value")
        if ended["event"] == "stopped":
            raise Stopped()
        if ended.get("kind") == "eof":
            raise EOFError
        if ended.get("kind") == "crash":
            raise ChildFailure(str(ended.get("text", "")), str(ended.get("trace", "")))
        raise ToolError(str(ended.get("text", "")))

    def find_source(self) -> dict | None:
        return self.run("find", {}, _Quiet())

    def prepare(self, route: str, files: str, console, ask, ask_secret, decide) -> dict:
        return self.run("prepare", {"route": route, "files": files}, console, ask, ask_secret, decide)

    def check_server(self, text: str) -> tuple[bool, str]:
        ok, line = self.run("server", {"text": text}, _Quiet())
        return bool(ok), str(line)

    def build(self, choices: dict, console) -> dict:
        def plain(value):
            return str(Path(value).absolute()) if isinstance(value, Path) else value
        return self.run("build", {"choices": {name: plain(value) for name, value in choices.items()}}, console)

    def updates(self, console, force: bool = False) -> dict | None:
        """The version check, in the console program: its notice comes as an ``update`` event to
        ``console`` and is the result (None: nothing newer, the check is off, or no answer)."""
        return self.run("updates", {"force": bool(force)}, console)

    def update_patch(self, console) -> dict:
        """The start screen's Update, in the console program: the patch on offer downloaded, checked
        and installed (``k2c.pcpatches``); ``download`` events while it comes."""
        return self.run("patch", {}, console)


# -- the job's lines and events, into the window -------------------------------------------------------

class GuiConsole(pcpatcher.Console):
    """The job's console for the window: every line and event goes to ``post`` (a queue the window
    reads); nothing is printed. :meth:`stop` asks the running job (its :class:`Child`) to stop, which
    ends its process tree when it does not stop in time, and stops the worker at its next line."""

    def __init__(self, post, job: str):
        super().__init__(stream=io.StringIO())
        self.post, self.job = post, job
        self.stopping = False
        self.process = None

    def _check(self) -> None:
        if self.stopping:
            raise Stopped()

    def line(self, text: str) -> None:
        self._check()
        self.post("line", job=self.job, text=str(text))

    def moving(self, text: str, force: bool = False) -> None:
        self._check()
        self.post("moving", job=self.job, text=str(text))

    def event(self, kind: str, **fields) -> None:
        if kind == "process":
            self.process = fields.get("process")
            if self.stopping:
                self.stop()
            return
        self._check()
        self.post(kind, job=self.job, **fields)

    def stop(self) -> None:
        self.stopping = True
        proc = self.process
        if proc is not None and proc.poll() is None:
            ender = proc.stop if isinstance(proc, Child) else (lambda: kill_tree(proc))
            threading.Thread(target=ender, daemon=True).start()


class Questions:
    """The sign-in's questions, answered from the window. The account name and the password come from
    the sign-in fields when Sign in is pressed and are handed to the engine once; a Steam Guard code
    or the approval is asked for when Steam wants it. Replies go to the engine and nowhere else: not
    to the window's state, not to the log."""

    def __init__(self, post, account: str, password: str):
        self.post = post
        self._account = account
        self._password = [password]
        self._replies: queue.Queue = queue.Queue()
        self.closed = False

    def ask(self, prompt: str) -> str:
        if prompt == pcsteam.ACCOUNT_PROMPT and not self.closed:
            return self._account
        raise EOFError

    def ask_secret(self, prompt: str) -> str:
        if prompt == pcsteam.PASSWORD_PROMPT:
            if self._password and not self.closed:
                return self._password.pop()
            raise EOFError
        approval = prompt == pcsteam.APPROVAL_PROMPT
        self.post("ask", job="source", question="approval" if approval else "code",
                  email=prompt == pcsteam.CODE_PROMPTS["email"])
        while True:
            if self.closed:
                raise EOFError
            try:
                reply = self._replies.get(timeout=0.2)
            except queue.Empty:
                continue
            if reply is None:
                raise EOFError
            return reply

    def answer(self, text: str) -> None:
        self._replies.put(text)

    def close(self) -> None:
        self.closed = True
        self._password.clear()
        self._account = ""
        self._replies.put(None)


class Choice:
    """The player's word on files that did not pass the check: asked from the worker, given in the
    window. True: use them anyway; False: choose another copy; ``pcpatcher.DELETE``: delete the old
    copy, offered only when the check's result says it is in the patcher's folder (with its size)."""

    def __init__(self, post):
        self.post = post
        self._answer: queue.Queue = queue.Queue()
        self.closed = False

    def __call__(self, checked: dict) -> bool | str:
        offer = checked.get("delete")
        self.post("decide", job="source", **({"delete": offer} if offer else {}))
        while not self.closed:
            try:
                answer = self._answer.get(timeout=0.2)
            except queue.Empty:
                continue
            return pcpatcher.DELETE if answer == pcpatcher.DELETE and offer else answer is True
        return False

    def give(self, yes) -> None:
        self._answer.put(pcpatcher.DELETE if yes == pcpatcher.DELETE else bool(yes))

    def close(self) -> None:
        self.closed = True
        self._answer.put(False)


# -- Windows: sharp on scaled displays, the light or dark setting, pictures -----------------------

def set_dpi_awareness() -> None:
    if os.name != "nt":
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)          # per monitor
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def system_dark() -> bool:
    """Windows' "app mode" (Settings, Personalisation, Colours); dark where there is none."""
    if os.name != "nt":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return True


def png_bytes(width: int, height: int, rgba: bytes) -> bytes:
    """A PNG of RGBA pixels, top row first (zlib only)."""
    rows = b"".join(b"\0" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


#: The stage list's marks and the steps toggle's triangle are drawn, not typed, where the system's
#: fonts may lack the symbols (✓ ● ○ ✕ ■ ▸ ▾): everywhere but Windows, whose Segoe UI Symbol has them.
DRAWN_MARKS = os.name != "nt"
#: A stage's state and the shape of its mark (any other state: ``ring``).
STATE_MARKS = {"done": "check", "skipped": "check", "running": "dot", "failed": "cross", "stopped": "square"}


def _strokes(*lines, half: float):
    """A shape made of straight strokes ``half`` thick on each side (coordinates 0 to 1)."""
    def inside(x: float, y: float) -> bool:
        for points in lines:
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                dx, dy = bx - ax, by - ay
                t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
                if (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2 <= half * half:
                    return True
        return False
    return inside


def _triangle(a, b, c):
    def inside(x: float, y: float) -> bool:
        sides = [(q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]) for p, q in ((a, b), (b, c), (c, a))]
        return all(side >= 0 for side in sides) or all(side <= 0 for side in sides)
    return inside


MARK_SHAPES = {
    "check": _strokes(((.18, .56), (.38, .78), (.84, .18)), half=.05),
    "cross": _strokes(((.22, .22), (.78, .78)), ((.78, .22), (.22, .78)), half=.05),
    "dot": lambda x, y: (x - .5) ** 2 + (y - .5) ** 2 <= .34 ** 2,
    "ring": lambda x, y: .29 ** 2 <= (x - .5) ** 2 + (y - .5) ** 2 <= .36 ** 2,
    "square": lambda x, y: .20 <= x <= .80 and .20 <= y <= .80,
    "right": _triangle((.30, .18), (.30, .82), (.80, .50)),
    "down": _triangle((.18, .30), (.82, .30), (.50, .80)),
}


def mark_pixels(shape: str, size: int, colour: str, samples: int = 4) -> bytes:
    """RGBA pixels of a ``size`` square mark of :data:`MARK_SHAPES` in ``colour`` (``#rrggbb``), with
    smooth edges: a pixel's alpha is the share of its ``samples`` x ``samples`` points inside the shape."""
    inside = MARK_SHAPES[shape]
    red, green, blue = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
    offsets = [(i + 0.5) / samples for i in range(samples)]
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            hits = sum(inside((x + dx) / size, (y + dy) / size) for dx in offsets for dy in offsets)
            pixels += bytes((red, green, blue, round(255 * hits / samples ** 2)))
    return bytes(pixels)


def _xcb_library():
    """libxcb: the system's (every X desktop has it), else the copy Pillow brings (in the package too)."""
    import ctypes
    import glob
    try:
        return ctypes.CDLL("libxcb.so.1")
    except OSError:
        pass
    try:
        import PIL
        places = [Path(PIL.__file__).resolve().parent.parent / "pillow.libs"]
    except ImportError:
        places = []
    places.append(Path(getattr(sys, "_MEIPASS", "")) / "pillow.libs")
    for place in places:
        for name in sorted(glob.glob(str(place / "libxcb-*.so*"))):
            try:
                return ctypes.CDLL(name)
            except OSError:
                continue
    raise ToolError("pictures of the window need libxcb (X11), which was not found")


def capture_x11(root, path: Path) -> Path:
    """Linux: a picture of the window's inside (the title bar belongs to the desktop, not to the
    program) as PNG, read from the X server with ``GetImage`` on the window itself; works where the
    screen as a whole cannot be read (XWayland, WSLg)."""
    import ctypes
    root.update_idletasks()
    root.update()
    xcb = _xcb_library()
    libc = ctypes.CDLL(None)

    class Cookie(ctypes.Structure):
        _fields_ = [("sequence", ctypes.c_uint)]

    class Reply(ctypes.Structure):
        _fields_ = [("response_type", ctypes.c_uint8), ("depth", ctypes.c_uint8), ("sequence", ctypes.c_uint16),
                    ("length", ctypes.c_uint32), ("visual", ctypes.c_uint32)]
    xcb.xcb_connect.restype = ctypes.c_void_p
    xcb.xcb_connect.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
    xcb.xcb_connection_has_error.argtypes = [ctypes.c_void_p]
    xcb.xcb_get_image.restype = Cookie
    xcb.xcb_get_image.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_int16, ctypes.c_int16,
                                  ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32]
    xcb.xcb_get_image_reply.restype = ctypes.POINTER(Reply)
    xcb.xcb_get_image_reply.argtypes = [ctypes.c_void_p, Cookie, ctypes.POINTER(ctypes.c_void_p)]
    xcb.xcb_get_image_data.restype = ctypes.POINTER(ctypes.c_uint8)
    xcb.xcb_get_image_data.argtypes = [ctypes.POINTER(Reply)]
    xcb.xcb_get_image_data_length.argtypes = [ctypes.POINTER(Reply)]
    xcb.xcb_disconnect.argtypes = [ctypes.c_void_p]
    libc.free.argtypes = [ctypes.c_void_p]
    width, height = root.winfo_width(), root.winfo_height()
    connection = xcb.xcb_connect(None, None)
    if not connection or xcb.xcb_connection_has_error(connection):
        raise ToolError("the X server did not answer for the picture")
    try:
        reply = None
        for window in (root.winfo_id(),):          # Tk's own window: the desktop's frame is not ours
            error = ctypes.c_void_p()
            cookie = xcb.xcb_get_image(connection, 2, window, 0, 0, width, height, 0xFFFFFFFF)   # ZPixmap
            reply = xcb.xcb_get_image_reply(connection, cookie, ctypes.byref(error))
            if error.value:
                libc.free(error)
            if reply:
                break
        if not reply:
            raise ToolError("the X server did not give the window's pixels")
        try:
            if reply.contents.depth not in (24, 32):
                raise ToolError(f"the window's pixels have depth {reply.contents.depth}, not 24 or 32")
            length = xcb.xcb_get_image_data_length(reply)
            raw = ctypes.string_at(xcb.xcb_get_image_data(reply), length)
        finally:
            libc.free(reply)
    finally:
        xcb.xcb_disconnect(connection)
    if len(raw) < width * height * 4:
        raise ToolError("the X server gave fewer pixels than the window has")
    rgba = bytearray(raw[:width * height * 4])
    rgba[0::4], rgba[2::4] = raw[2:width * height * 4:4], raw[0:width * height * 4:4]
    rgba[3::4] = b"\xff" * (width * height)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(width, height, bytes(rgba)))
    return path


def capture(root, path: Path) -> Path:
    """A picture of the whole window (title bar included) as PNG, drawn by Windows itself
    (``PrintWindow``), so other windows in front do not matter. Linux: :func:`capture_x11`."""
    if os.name != "nt":
        if sys.platform.startswith("linux"):
            return capture_x11(root, path)
        raise ToolError("pictures of the window are taken on Windows and Linux only")
    import ctypes
    from ctypes import wintypes
    root.update_idletasks()
    root.update()
    user32, gdi32, dwm = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.dwmapi
    user32.GetWindowDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.UINT]
    hwnd = int(root.wm_frame(), 16)
    whole = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(whole))
    seen = wintypes.RECT()
    # The frame as drawn (without the invisible resize border). Where nothing composes the desktop (a
    # desktop of its own, as the headless runs use) the answer can lie outside the window: then all of it.
    if dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(seen), ctypes.sizeof(seen)) != 0 or not (
            whole.left <= seen.left < seen.right <= whole.right and whole.top <= seen.top < seen.bottom <= whole.bottom):
        seen = whole
    width, height = whole.right - whole.left, whole.bottom - whole.top
    window_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(memory_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory_dc, 2):          # PW_RENDERFULLCONTENT
            raise ToolError("Windows did not draw the window for the picture")

        class Header(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]
        header = Header(ctypes.sizeof(Header), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        buffer = ctypes.create_string_buffer(width * height * 4)
        gdi32.SelectObject(memory_dc, old)
        if not gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0):
            raise ToolError("Windows did not give the window's pixels")
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(hwnd, window_dc)
    left, top = seen.left - whole.left, seen.top - whole.top
    cut_w, cut_h = seen.right - seen.left, seen.bottom - seen.top
    raw = buffer.raw
    rgba = bytearray()
    for y in range(top, top + cut_h):
        row = raw[(y * width + left) * 4:(y * width + left + cut_w) * 4]
        pixels = bytearray(row)
        pixels[0::4], pixels[2::4] = row[2::4], row[0::4]
        pixels[3::4] = b"\xff" * cut_w
        rgba += pixels
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(cut_w, cut_h, bytes(rgba)))
    return path


# -- the icon: design/icons/chosen/patcher.svg, drawn here without a library --------------------

ICON_SVG = Path(__file__).resolve().parent.parent / "design" / "icons" / "chosen" / "patcher.svg"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def icon_grid(svg_text: str) -> tuple[int, list[bytes]]:
    """The patcher icon's pixels on its own grid: (cells per side, rows of RGBA). The icon is pixel art,
    paths of axis-aligned rectangles (M, h, v, z) in solid colours on a square view box; anything else
    is refused, so a changed icon cannot be drawn wrong without notice."""
    from fractions import Fraction
    from math import gcd
    view = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg_text)
    if not view or view.group(1) != view.group(2):
        raise ToolError("the icon has no square view box")
    side = Fraction(view.group(1))
    paths = re.findall(r'<path\b([^>]*?)\bd="([^"]*)"', svg_text)
    if not paths or re.search(r"<(circle|rect|ellipse|polygon|line|image|use|linearGradient|radialGradient)\b", svg_text):
        raise ToolError("the icon holds shapes other than rectangle paths")
    rects = []
    for attributes, data in paths:
        colour = re.search(r'fill="#([0-9a-fA-F]{6})"', attributes)
        if not colour or "opacity" in attributes:
            raise ToolError("an icon path has no solid fill")
        for sub in re.findall(r"M[^M]*", data):
            words = re.findall(r"[MhvzHVLlmZ]|-?[\d.]+", sub)
            if not words or words[0] != "M" or words[-1] not in ("z", "Z"):
                raise ToolError("an icon path is not a closed rectangle")
            x, y = Fraction(words[1]), Fraction(words[2])
            points, index = [(x, y)], 3
            while index < len(words) - 1:
                command, value = words[index], Fraction(words[index + 1])
                if command == "h":
                    x += value
                elif command == "v":
                    y += value
                else:
                    raise ToolError(f"an icon path uses '{command}'")
                points.append((x, y))
                index += 2
            xs, ys = {p[0] for p in points}, {p[1] for p in points}
            if len(xs) != 2 or len(ys) != 2 or len(points) not in (4, 5):
                raise ToolError("an icon path is not a rectangle")
            rects.append((min(xs), min(ys), max(xs), max(ys), bytes.fromhex(colour.group(1)) + b"\xff"))
    values = [side] + [value for rect in rects for value in rect[:4]]
    scale = 1
    for value in values:
        scale = scale * value.denominator // gcd(scale, value.denominator)
    unit = 0
    for value in values:
        unit = gcd(unit, int(value * scale))
    cells = int(side * scale) // unit
    pixels = [bytearray(cells * 4) for _ in range(cells)]
    for x1, y1, x2, y2, colour in rects:
        a, b, c, d = (int(v * scale) // unit for v in (x1, y1, x2, y2))
        for row in pixels[b:d]:
            row[a * 4:c * 4] = colour * (c - a)
    return cells, [bytes(row) for row in pixels]


def icon_rgba(svg_text: str, size: int) -> bytes:
    """The icon at ``size`` pixels: each pixel the area-weighted mean of the grid cells it covers."""
    cells, rows = icon_grid(svg_text)

    def weights(n):
        out = []
        for i in range(n):
            start, end = i * cells / n, (i + 1) * cells / n
            parts, k = [], int(start)
            while k < end and k < cells:
                share = min(end, k + 1) - max(start, k)
                if share > 1e-9:
                    parts.append((k, share / (end - start)))
                k += 1
            out.append(parts)
        return out
    across = weights(size)
    wide = []
    for row in rows:
        line = bytearray(size * 4)
        for i, parts in enumerate(across):
            for channel in range(4):
                line[i * 4 + channel] = min(255, round(sum(row[k * 4 + channel] * share for k, share in parts)))
        wide.append(line)
    out = bytearray()
    for parts in across:
        for i in range(size * 4):
            out.append(min(255, round(sum(wide[k][i] * share for k, share in parts))))
    return bytes(out)


def write_icon(svg: Path, ico: Path, png: Path | None = None) -> dict:
    """The Windows icon (``.ico`` with PNG images, 16 to 256 pixels) and a PNG for the window, from
    the SVG; made at packaging time, never committed."""
    text = Path(svg).read_text(encoding="utf-8")
    images = [(size, png_bytes(size, size, icon_rgba(text, size))) for size in ICON_SIZES]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, blob in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), offset + len(blobs))
        blobs += blob
    Path(ico).parent.mkdir(parents=True, exist_ok=True)
    Path(ico).write_bytes(head + entries + blobs)
    if png is not None:
        cells, rows = icon_grid(text)
        Path(png).write_bytes(png_bytes(cells, cells, b"".join(rows)))
    return {"ico": str(ico), "sizes": list(ICON_SIZES), "bytes": Path(ico).stat().st_size}


def packaged_icons() -> Path:
    return Path(__file__).resolve().parent / "icons"


# -- the window ---------------------------------------------------------------------------------

try:
    import tkinter as tk
    from tkinter import font as tkfont
except ImportError:                                  # a Python without Tk: the flow and its tests still work
    tk = None

DARK = {"bg": "#121318", "surface": "#1d1f25", "raised": "#2a2c33", "selected": "#3d4358", "outline": "#44474f",
        "accent": "#b0c6ff", "on_accent": "#152e60", "text": "#e3e2e9", "muted": "#c4c6d0", "faint": "#8e9099",
        "track": "#33353c", "error_bg": "#8c1d18", "error_text": "#ffdad6", "ok": "#9ad6a8", "warn": "#e9c46a",
        "warn_bg": "#3a3016", "ok_bg": "#1b3324", "entry": "#17191e", "disabled": "#2a2c31", "disabled_text": "#74777f",
        "error": "#ffb4ab"}
LIGHT = {"bg": "#f9f9ff", "surface": "#eeedf4", "raised": "#e2e2e9", "selected": "#d9e2ff", "outline": "#c4c6d0",
         "accent": "#415f91", "on_accent": "#ffffff", "text": "#1a1c20", "muted": "#44474e", "faint": "#6f727a",
         "track": "#dcdfe8", "error_bg": "#ffdad6", "error_text": "#410002", "ok": "#2b6a3d", "warn": "#6f5200",
         "warn_bg": "#fbefc6", "ok_bg": "#d6f0dc", "entry": "#ffffff", "disabled": "#e3e3ea", "disabled_text": "#8c8f97",
         "error": "#ba1a1a"}


def _rounded(canvas, x1, y1, x2, y2, r, **options):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2,
              x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(points, smooth=True, splinesteps=16, **options)


if tk is not None:
    class Panel(tk.Frame):
        """A rounded panel; put children into ``.inner``. Its size follows its content: the rounded
        shape is drawn on a canvas placed under the content."""

        def __init__(self, parent, window, fill_key="surface", outline_key=None, pad=16, radius=14):
            super().__init__(parent, bg=window.colour_of(parent), highlightthickness=0, bd=0)
            self.window, self.pad, self.radius = window, window.px(pad), window.px(radius)
            self.fill_key, self.outline_key = fill_key, outline_key
            self.canvas = tk.Canvas(self, bg=window.colour_of(parent), highlightthickness=0, bd=0, width=1, height=1)
            self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
            self.inner = tk.Frame(self, bg=window.c[fill_key])
            self.inner.pack(fill="both", expand=True, padx=self.pad, pady=self.pad)
            self.tk.call("lower", self.canvas._w)          # under the content
            self.canvas.bind("<Configure>", self._layout)

        def _layout(self, event=None):
            canvas = self.canvas
            width, height = canvas.winfo_width(), canvas.winfo_height()
            canvas.delete("all")
            outline = self.window.c[self.outline_key] if self.outline_key else ""
            line = self.window.px(2) if outline else 0
            _rounded(canvas, line / 2, line / 2, width - line / 2 - 1, height - line / 2 - 1, self.radius,
                     fill=self.window.c[self.fill_key], outline=outline, width=line)

        def colours(self, fill_key, outline_key=None):
            if (fill_key, outline_key) != (self.fill_key, self.outline_key):
                self.fill_key, self.outline_key = fill_key, outline_key
                self.window.recolour(self.inner, self.window.c[fill_key])
                self._layout()

        def outer(self, colour):
            self.configure(bg=colour)
            self.canvas.configure(bg=colour)
            self._layout()

    class Button(tk.Canvas):
        """A rounded button: ``primary`` (the accent), ``secondary`` (a tone), ``quiet`` (outline only)."""

        def __init__(self, parent, window, text, command, kind="primary", min_width=120, small=False):
            self.window, self.command, self.kind = window, command, kind
            self.small = small
            self.font = window.fonts["small_bold" if small else "button"]
            self.text, self.enabled, self.hover, self.focused = text, True, False, False
            self.min_width = window.px(min_width)
            height = window.px(32 if small else 40)
            super().__init__(parent, bg=window.colour_of(parent), highlightthickness=0, bd=0, height=height,
                             width=self._width(), takefocus=1, cursor="hand2")
            self.bind("<Configure>", lambda e: self.draw())
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            self.bind("<Button-1>", lambda e: self.invoke())
            self.bind("<space>", lambda e: self.invoke())
            self.bind("<FocusIn>", lambda e: self._focus(True))
            self.bind("<FocusOut>", lambda e: self._focus(False))

        def _width(self):
            return max(self.min_width, self.font.measure(self.text) + self.window.px(48 if not self.small else 32))

        def _hover(self, on):
            self.hover = on
            self.draw()

        def _focus(self, on):
            self.focused = on
            self.draw()

        def set(self, text=None, enabled=None):
            changed = False
            if text is not None and text != self.text:
                self.text, changed = text, True
                self.configure(width=self._width())
            if enabled is not None and bool(enabled) != self.enabled:
                self.enabled, changed = bool(enabled), True
                self.configure(cursor="hand2" if self.enabled else "arrow")
            if changed:
                self.draw()

        def invoke(self):
            if self.enabled and self.command:
                self.command()
            return "break"

        def draw(self):
            c = self.window.c
            self.delete("all")
            width, height = self.winfo_width(), self.winfo_height()
            if width < 4:
                width = int(self.cget("width"))
            if self.kind == "primary":
                fill, fg, outline = (c["accent"], c["on_accent"], "") if self.enabled else (c["disabled"], c["disabled_text"], "")
            elif self.kind == "secondary":
                fill, fg, outline = (c["selected"], c["text"], "") if self.enabled else (c["disabled"], c["disabled_text"], "")
            elif self.kind == "danger":
                fill, fg, outline = (c["error_bg"], c["error_text"], "") if self.enabled else (c["disabled"], c["disabled_text"], "")
            else:
                fill, fg, outline = (c["bg"] if self.cget("bg") == c["bg"] else self.cget("bg"),
                                     c["accent"] if self.enabled else c["disabled_text"], c["outline"])
            if self.hover and self.enabled:
                fill = self.window.mix(fill, fg, 0.10)
            _rounded(self, 1, 1, width - 1, height - 1, height / 2, fill=fill, outline=outline,
                     width=self.window.px(1) if outline else 0)
            if self.focused and self.enabled:
                _rounded(self, 0, 0, width, height, height / 2, fill="", outline=c["accent"] if self.kind != "primary"
                         else c["text"], width=self.window.px(1))
            self.create_text(width / 2, height / 2, text=self.text, fill=fg, font=self.font)

    class Bar(tk.Canvas):
        """A rounded progress bar; ``None`` hides the fill, a negative value runs to and fro."""

        def __init__(self, parent, window, height=8):
            super().__init__(parent, bg=window.colour_of(parent), highlightthickness=0, bd=0, height=window.px(height))
            self.window, self.value, self._phase = window, 0.0, 0.0
            self.bind("<Configure>", lambda e: self.draw())

        def set(self, value):
            if value != self.value:
                self.value = value
                self.draw()

        def draw(self):
            c = self.window.c
            self.delete("all")
            width, height = self.winfo_width(), self.winfo_height()
            _rounded(self, 0, 0, width, height, height / 2, fill=c["track"], outline="")
            if self.value is None:
                return
            if self.value < 0:
                self._phase = (self._phase + 0.04) % 1.4
                start = (self._phase - 0.4) * width
                _rounded(self, max(0, start), 0, min(width, start + 0.4 * width), height, height / 2,
                         fill=c["accent"], outline="")
                self.after(40, self.draw) if self.winfo_ismapped() else None
                return
            fill = max(height, width * min(1.0, self.value)) if self.value > 0 else 0
            if fill:
                _rounded(self, 0, 0, fill, height, height / 2, fill=c["accent"], outline="")

    class Ring(tk.Canvas):
        """The build's overall share as a ring, the percent inside."""

        def __init__(self, parent, window, size=200):
            self.window, self.size = window, window.px(size)
            super().__init__(parent, bg=window.colour_of(parent), highlightthickness=0, bd=0, width=self.size,
                             height=self.size)
            self.value, self.sub, self.colour_key = 0.0, "", "accent"
            self.draw()

        def set(self, value, sub, colour_key="accent"):
            if (value, sub, colour_key) != (self.value, self.sub, self.colour_key):
                self.value, self.sub, self.colour_key = value, sub, colour_key
                self.draw()

        def draw(self):
            c, s = self.window.c, self.size
            thick = self.window.px(14)
            self.delete("all")
            box = (thick, thick, s - thick, s - thick)
            self.create_oval(*box, outline=c["track"], width=thick)
            if self.value > 0.001:
                self.create_arc(*box, start=90, extent=-359.9 * min(1.0, self.value), style="arc",
                                outline=c[self.colour_key], width=thick)
            self.create_text(s / 2, s / 2 - self.window.px(10), text=f"{int(self.value * 100)}%", fill=c["text"],
                             font=self.window.fonts["percent"])
            self.create_text(s / 2, s / 2 + self.window.px(24), text=self.sub, fill=c["muted"],
                             font=self.window.fonts["small"])

    class Check(tk.Frame):
        """A check box drawn in the window's colours, with its label."""

        def __init__(self, parent, window, text, command):
            super().__init__(parent, bg=window.colour_of(parent))
            self.window, self.command, self.value = window, command, False
            size = window.px(20)
            self.box = tk.Canvas(self, width=size, height=size, bg=window.colour_of(parent), highlightthickness=0,
                                 bd=0, takefocus=1, cursor="hand2")
            self.box.pack(side="left", padx=(0, window.px(10)))
            self.label = tk.Label(self, text=text, bg=window.colour_of(parent), fg=window.c["text"],
                                  font=window.fonts["body"], cursor="hand2", anchor="w", justify="left")
            self.label.pack(side="left", fill="x", expand=True)
            for widget in (self.box, self.label):
                widget.bind("<Button-1>", lambda e: self.toggle())
            self.box.bind("<space>", lambda e: self.toggle())
            self.draw()

        def toggle(self):
            self.set(not self.value)
            self.command(self.value)

        def set(self, value):
            self.value = bool(value)
            self.draw()

        def draw(self):
            c, s = self.window.c, self.window.px(20)
            self.box.delete("all")
            if self.value:
                _rounded(self.box, 1, 1, s - 1, s - 1, self.window.px(4), fill=c["accent"], outline="")
                self.box.create_line(s * 0.25, s * 0.52, s * 0.43, s * 0.70, s * 0.76, s * 0.32, fill=c["on_accent"],
                                     width=self.window.px(2.4), capstyle="round", joinstyle="round")
            else:
                _rounded(self.box, 1, 1, s - 1, s - 1, self.window.px(4), fill="", outline=c["muted"],
                         width=self.window.px(2))


class Window:
    """The patcher's window: one screen at a time, the step bar above, Back and the primary button
    below. Engine work runs on a worker thread; its events come through a queue and are drawn here."""

    def __init__(self, engine: ChildEngine | None = None, theme: str | None = None, hidden: bool = False):
        if tk is None:
            raise ToolError("this Python has no tkinter: the window cannot open")
        set_dpi_awareness()
        self.engine = engine or ChildEngine()
        self.root = tk.Tk(className="K2C Port Patcher")
        if hidden:
            self.root.withdraw()
        self.dark = (theme == "dark") if theme in ("dark", "light") else system_dark()
        self.c = dict(DARK if self.dark else LIGHT)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.events: queue.Queue = queue.Queue()
        self.flow = Flow(default_outputs(), self.engine.last_result(), self.engine.low_memory(), self.engine.free_gb)
        self.console: GuiConsole | None = None
        self.worker: threading.Thread | None = None
        self.questions: Questions | None = None
        self.choice: Choice | None = None
        self.errors: list[str] = []
        self.closing = False
        self.driver = None
        self._log_shown = 0
        self._images: dict = {}
        self.root.report_callback_exception = self._callback_error
        self._fonts()
        self._setup()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Return>", self._enter)
        self.root.bind("<KP_Enter>", self._enter)
        threading.Thread(target=self._find, daemon=True).start()
        threading.Thread(target=self._updates, daemon=True).start()
        self.refresh()
        self.root.after(40, self._pump)
        self.root.after(1000, self._tick)

    # -- small helpers --
    def px(self, value) -> int:
        return int(round(value * self.scale))

    def colour_of(self, widget) -> str:
        try:
            return widget.cget("bg")
        except tk.TclError:
            return self.c["bg"]

    @staticmethod
    def mix(first: str, second: str, share: float) -> str:
        a = [int(first[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(second[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(x + (y - x) * share):02x}" for x, y in zip(a, b))

    def recolour(self, widget, colour: str) -> None:
        """Give a panel's content a new background (a choice card selected, a verdict box)."""
        try:
            if isinstance(widget, Panel):
                widget.outer(colour)
                return
            if isinstance(widget, (tk.Frame, tk.Label, tk.Canvas)):
                widget.configure(bg=colour)
                if isinstance(widget, (Button, Bar, Ring)):
                    widget.draw()
                if isinstance(widget, Check):
                    widget.box.configure(bg=colour)
                    widget.label.configure(bg=colour)
                    widget.draw()
                    return
        except tk.TclError:
            return
        for child in widget.winfo_children():
            self.recolour(child, colour)

    def _fonts(self) -> None:
        if os.name == "nt":
            family, mono = "Segoe UI", "Consolas"
        else:
            # The system's own: with a Tk that draws through Xft, its named fonts are fontconfig's
            # "sans-serif" and "monospace", i.e. the desktop's default families.
            family = tkfont.nametofont("TkDefaultFont").actual("family")
            mono = tkfont.nametofont("TkFixedFont").actual("family")
        self.fonts = {
            "body": tkfont.Font(family=family, size=10),
            "small": tkfont.Font(family=family, size=9),
            "small_bold": tkfont.Font(family=family, size=9, weight="bold"),
            "bold": tkfont.Font(family=family, size=10, weight="bold"),
            "card": tkfont.Font(family=family, size=11, weight="bold"),
            "step": tkfont.Font(family=family, size=10, weight="bold"),
            "title": tkfont.Font(family=family, size=19, weight="bold"),
            "big": tkfont.Font(family=family, size=24, weight="bold"),
            "button": tkfont.Font(family=family, size=10, weight="bold"),
            "percent": tkfont.Font(family=family, size=28, weight="bold"),
            "mono": tkfont.Font(family=mono, size=9),
            "link": tkfont.Font(family=family, size=10, underline=True),
            "small_link": tkfont.Font(family=family, size=9, underline=True),
            "glyph": tkfont.Font(family="Segoe UI Symbol" if os.name == "nt" else family, size=10),
        }
        self.font_info = self.font_report()

    def font_report(self) -> dict:
        """What the window's text is drawn with (the self-test records it): Tk's font system on X11
        (``xft``: the system's outline fonts through fontconfig; ``x11``: the X server's core fonts
        only; None elsewhere) and the families of the text and of the log."""
        try:
            system = str(self.root.tk.call("::tk::pkgconfig", "get", "fontsystem"))
        except tk.TclError:
            system = None
        return {"system": system, "family": self.fonts["body"].actual("family"),
                "mono": self.fonts["mono"].actual("family")}

    def _setup(self) -> None:
        root = self.root
        root.title("K2C Port Patcher")
        root.configure(bg=self.c["bg"])
        width, height = self.px(920), self.px(660)
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width, height = min(width, int(screen_w * 0.96)), min(height, int(screen_h * 0.88))
        root.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 3)}")
        root.minsize(min(width, self.px(760)), min(height, self.px(560)))
        ico = packaged_icons() / "patcher.ico"
        try:
            if os.name == "nt" and ico.is_file():
                root.iconbitmap(default=str(ico))
            elif self.icon_image(64) is not None:
                root.iconphoto(True, self.icon_image(64))
        except tk.TclError:
            pass
        if os.name == "nt":
            try:
                import ctypes
                root.update_idletasks()
                hwnd = int(root.wm_frame(), 16)
                value = ctypes.c_int(1 if self.dark else 0)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
            except (OSError, AttributeError, ValueError, tk.TclError):
                pass

    def icon_image(self, size: int):
        """The patcher icon as a Tk image of about ``size`` pixels (from the package's PNG, else drawn
        from the SVG in the source tree), or None."""
        if size in self._images:
            return self._images[size]
        image = None
        try:
            png = packaged_icons() / "patcher.png"
            if png.is_file():
                image = tk.PhotoImage(file=str(png))
            elif ICON_SVG.is_file():
                cells, rows = icon_grid(ICON_SVG.read_text(encoding="utf-8"))
                import base64
                image = tk.PhotoImage(data=base64.b64encode(png_bytes(cells, cells, b"".join(rows))))
        except (tk.TclError, OSError, ToolError):
            image = None
        if image is not None:
            have = image.width()
            if have > size:
                factor = max(1, round(have / size))
                image = image.subsample(factor)
        self._images[size] = image
        return image

    def mark_image(self, shape: str, colour: str, size: int):
        """A drawn mark (:func:`mark_pixels`) as a Tk image, made once per shape, colour and size."""
        key = (shape, colour, size)
        if key not in self._images:
            import base64
            data = png_bytes(size, size, mark_pixels(shape, size, colour))
            self._images[key] = tk.PhotoImage(data=base64.b64encode(data))
        return self._images[key]

    # -- the frame of every screen --
    def _build(self) -> None:
        c, root = self.c, self.root
        self.header = tk.Frame(root, bg=c["bg"])
        self.header.pack(fill="x", padx=self.px(32), pady=(self.px(20), self.px(6)))
        self.step_label = tk.Label(self.header, bg=c["bg"], fg=c["accent"], font=self.fonts["step"], anchor="w")
        self.step_label.pack(fill="x")
        self.title_label = tk.Label(self.header, bg=c["bg"], fg=c["text"], font=self.fonts["title"], anchor="w")
        self.title_label.pack(fill="x")
        self.segments = tk.Canvas(self.header, bg=c["bg"], height=self.px(6), highlightthickness=0, bd=0)
        self.segments.pack(fill="x", pady=(self.px(10), 0))
        self.segments.bind("<Configure>", lambda e: self._draw_segments())
        self.footer = tk.Frame(root, bg=c["bg"])
        self.footer.pack(side="bottom", fill="x", padx=self.px(32), pady=(self.px(8), self.px(20)))
        self.back_button = Button(self.footer, self, "Back", self._back, kind="quiet", min_width=96)
        self.extra_button = Button(self.footer, self, "Details", self._details, kind="quiet", min_width=110)
        self.primary_button = Button(self.footer, self, "Next", self._primary, kind="primary", min_width=150)
        self.second_button = Button(self.footer, self, "Stop", self._stop, kind="secondary", min_width=110)
        self.body = tk.Frame(root, bg=c["bg"])
        self.body.pack(fill="both", expand=True, padx=self.px(32), pady=(self.px(10), 0))
        self.fields: dict[str, tk.Entry] = {}
        self.screens: dict[str, tk.Frame] = {}
        for name in ("start", "target", "game", "downloads", "server", "build", "building", "result"):
            frame = tk.Frame(self.body, bg=c["bg"])
            getattr(self, f"_build_{name}")(frame)
            self.screens[name] = frame
        self.screens["failure"] = self.screens["building"]
        self._shown = None
        self.overlay = None

    def _draw_segments(self) -> None:
        c = self.c
        canvas = self.segments
        canvas.delete("all")
        step = self.flow.step() or 0
        width, height = canvas.winfo_width(), canvas.winfo_height()
        gap = self.px(8)
        each = (width - 4 * gap) / 5
        for index in range(5):
            x = index * (each + gap)
            _rounded(canvas, x, 0, x + each, height, height / 2, fill=c["accent"] if index < step else c["track"],
                     outline="")

    def label(self, parent, text="", key="text", font="body", wrap=True, **pack):
        widget = tk.Label(parent, text=text, bg=self.colour_of(parent), fg=self.c[key], font=self.fonts[font],
                          anchor="w", justify="left")
        if wrap:
            widget.bind("<Configure>", lambda e: widget.configure(wraplength=max(40, e.width - 2)))
        if pack is not None:
            widget.pack(fill="x", **pack)
        return widget

    def entry(self, parent, name, show=None):
        c = self.c
        widget = tk.Entry(parent, bg=c["entry"], fg=c["text"], insertbackground=c["text"], relief="flat", bd=self.px(7),
                          highlightthickness=self.px(1), highlightbackground=c["outline"], highlightcolor=c["accent"],
                          font=self.fonts["body"], disabledbackground=c["disabled"], disabledforeground=c["disabled_text"],
                          selectbackground=c["selected"], selectforeground=c["text"])
        if show:
            widget.configure(show=show)
        self.fields[name] = widget
        widget.bind("<KeyRelease>", lambda e: self._typed(name))
        return widget

    def choice_card(self, parent, key, title, line, command, glyph):
        card = Panel(parent, self, pad=14, radius=16)
        row = card.inner
        icon = tk.Canvas(row, width=self.px(40), height=self.px(40), bg=self.c["surface"], highlightthickness=0, bd=0)
        icon.pack(side="left", padx=(0, self.px(14)))
        mark = tk.Canvas(row, width=self.px(22), height=self.px(22), bg=self.c["surface"], highlightthickness=0, bd=0)
        mark.pack(side="right", padx=(self.px(10), self.px(2)))
        texts = tk.Frame(row, bg=self.c["surface"])
        texts.pack(side="left", fill="x", expand=True)
        # Elsewhere than Windows the system's font may be wider than Segoe UI: a long title wraps.
        title_label = self.label(texts, title, font="card", wrap=os.name != "nt")
        line_label = self.label(texts, line, key="muted", font="small")
        card.icon, card.mark, card.glyph, card.key = icon, mark, glyph, key
        card.title_label, card.line_label = title_label, line_label
        for widget in (card, card.canvas, row, icon, mark, texts, title_label, line_label):
            widget.bind("<Button-1>", lambda e: command(key))
            widget.configure(cursor="hand2")
        return card

    def draw_card(self, card, selected: bool, enabled: bool = True) -> None:
        c = self.c
        card.colours("selected" if selected else "surface", "accent" if selected else None)
        for canvas in (card.icon, card.mark):
            canvas.delete("all")
        s = self.px(40)
        _rounded(card.icon, 0, 0, s, s, self.px(10), fill=c["accent"] if selected else c["raised"], outline="")
        self._glyph(card.icon, card.glyph, c["on_accent"] if selected else c["muted"], s)
        m = self.px(22)
        card.mark.create_oval(self.px(2), self.px(2), m - self.px(2), m - self.px(2),
                              outline=c["accent"] if selected else c["faint"], width=self.px(2))
        if selected:
            card.mark.create_oval(self.px(6.5), self.px(6.5), m - self.px(6.5), m - self.px(6.5), fill=c["accent"],
                                  outline="")
        card.title_label.configure(fg=c["text"] if enabled else c["disabled_text"])

    def _glyph(self, canvas, name, colour, s) -> None:
        w = self.px(2)
        p = lambda v: s * v                                            # noqa: E731
        if name == "phone":
            _rounded(canvas, p(.34), p(.22), p(.66), p(.78), self.px(4), fill="", outline=colour, width=w)
            canvas.create_line(p(.45), p(.70), p(.55), p(.70), fill=colour, width=w, capstyle="round")
        elif name == "globe":
            canvas.create_oval(p(.25), p(.25), p(.75), p(.75), outline=colour, width=w)
            canvas.create_oval(p(.40), p(.25), p(.60), p(.75), outline=colour, width=w)
            canvas.create_line(p(.25), p(.5), p(.75), p(.5), fill=colour, width=w)
        elif name == "layers":
            for dy in (0, .14):
                canvas.create_polygon(p(.5), p(.28 + dy), p(.76), p(.40 + dy), p(.5), p(.52 + dy), p(.24), p(.40 + dy),
                                      fill="", outline=colour, width=w)
        elif name == "steam":
            canvas.create_oval(p(.30), p(.28), p(.58), p(.56), outline=colour, width=w)
            canvas.create_oval(p(.40), p(.38), p(.48), p(.46), fill=colour, outline="")
            canvas.create_line(p(.36), p(.54), p(.26), p(.74), fill=colour, width=w, capstyle="round")
            canvas.create_oval(p(.56), p(.58), p(.74), p(.76), outline=colour, width=w)
        elif name == "drive":
            _rounded(canvas, p(.22), p(.34), p(.78), p(.66), self.px(4), fill="", outline=colour, width=w)
            canvas.create_oval(p(.64), p(.47), p(.70), p(.53), fill=colour, outline="")
        elif name == "folder":
            canvas.create_polygon(p(.22), p(.30), p(.42), p(.30), p(.48), p(.37), p(.78), p(.37), p(.78), p(.72),
                                  p(.22), p(.72), fill="", outline=colour, width=w, joinstyle="round")

    # -- screens: built once, refreshed from the flow --
    def _build_start(self, frame) -> None:
        middle = tk.Frame(frame, bg=self.c["bg"])
        middle.place(relx=0.5, rely=0.42, anchor="center", relwidth=0.78)
        self.start_icon = tk.Label(middle, bg=self.c["bg"])
        self.start_icon.pack(pady=(0, self.px(12)))
        tk.Label(middle, text="K2C Port Patcher", bg=self.c["bg"], fg=self.c["text"], font=self.fonts["big"]).pack()
        intro = tk.Label(middle, text="Builds Kingdom Two Crowns for your Android phone or for the browser, from your "
                                      "own copy of the game.", bg=self.c["bg"], fg=self.c["muted"],
                         font=self.fonts["body"], justify="center", wraplength=self.px(520))
        intro.pack(pady=(self.px(6), self.px(18)))
        needs = Panel(middle, self)
        needs.pack(fill="x")
        self.label(needs.inner, "What you need", key="accent", font="bold", pady=(0, self.px(6)))
        self.label(needs.inner, "•  Your Steam account that owns Kingdom Two Crowns.", pady=(0, self.px(2)))
        self.start_disk = self.label(needs.inner, "")
        self.start_last = Panel(middle, self)
        row = self.start_last.inner
        self.start_last_button = Button(row, self, "Show in folder", lambda: self._show_in_folder(self.flow.last[0]["path"]),
                                        kind="secondary", small=True)
        self.start_last_button.pack(side="right")
        self.start_last_label = self.label(row, "", side="left", expand=True)
        self.start_version = tk.Label(frame, text=f"Version {pcpatcher.PATCHER_VERSION}", bg=self.c["bg"],
                                      fg=self.c["faint"], font=self.fonts["small"])
        self.start_version.place(relx=1.0, rely=1.0, anchor="se")
        # The version check's notice: one quiet line beside the version, its link opened only by a click.
        self.start_update = tk.Frame(frame, bg=self.c["bg"])
        self.start_update_text = tk.Label(self.start_update, text="", bg=self.c["bg"], fg=self.c["muted"],
                                          font=self.fonts["small"], anchor="w", justify="left",
                                          wraplength=self.px(560))
        self.start_update_text.pack(side="left")
        self.start_update_link = tk.Label(self.start_update, text="Open the release page", bg=self.c["bg"],
                                          fg=self.c["accent"], font=self.fonts["small_link"], cursor="hand2", anchor="w")
        self.start_update_link.bind("<Button-1>", lambda e: self.open_update_page())
        # A newer patch this patcher can apply: downloaded only when Update is pressed.
        self.start_update_button = Button(self.start_update, self, "Update", self.update_patch, kind="secondary",
                                          min_width=90, small=True)

    def _refresh_start(self) -> None:
        flow = self.flow
        image = self.icon_image(96)
        if image is not None:
            self.start_icon.configure(image=image)
        free = flow.free_gb(pcpatcher.home())
        self.start_disk.configure(text=f"•  About {pcpatcher.DISK_GB['android']} GB of free disk space "
                                       f"({pcpatcher.DISK_GB['both']} GB for both)."
                                       + (f" You have {free:.0f} GB." if free is not None else ""))
        if flow.last:
            names = ", ".join(f"{Path(item['path']).name} ({size_text(item.get('bytes'))})" for item in flow.last)
            self.start_last_label.configure(text=f"Your last build: {names}")
            if not self.start_last.winfo_ismapped():
                self.start_last.pack(fill="x", pady=(self.px(12), 0))
        else:
            self.start_last.pack_forget()
        told = flow.update
        if told:
            # A patcher too old to build says so in the error colour; any other news stays quiet. While
            # a patch comes, the line says how far; a refused one says why (the patch in use stays).
            text, colour = told["text"], self.c["error"] if told.get("too_old") else self.c["muted"]
            if flow.patching == "running":
                text = flow.patch_detail or text
            elif flow.patching == "failed":
                text, colour = flow.patch_detail, self.c["error"]
                if "keeps building patch" not in text:
                    text += " You keep the patch you have."
            self.start_update_text.configure(text=text, fg=colour)
            if told.get("offer") and not self.start_update_button.winfo_manager():
                self.start_update_button.pack(side="left", padx=(self.px(8), 0))
            elif not told.get("offer"):
                self.start_update_button.pack_forget()
            self.start_update_button.set("Updating…" if flow.patching == "running" else "Update", flow.can_update())
            if told["page"] and not self.start_update_link.winfo_manager():
                self.start_update_link.pack(side="left", padx=(self.px(8), 0))
            elif not told["page"]:
                self.start_update_link.pack_forget()
            if not self.start_update.winfo_manager():
                self.start_update.place(relx=0.0, rely=1.0, anchor="sw")
        elif self.start_update.winfo_manager():
            self.start_update.place_forget()

    def update_patch(self) -> None:
        """Update on the start screen: the patch on offer is downloaded, checked and installed in the
        console program; only on this click."""
        flow = self.flow
        if not flow.can_update() or (self.worker is not None and self.worker.is_alive()):
            return
        flow.start_patch()
        self._run("patch", lambda console: self.engine.update_patch(console))
        self.refresh()

    def open_update_page(self) -> None:
        """The notice's link, on a click only."""
        page = update_link((self.flow.update or {}).get("page"))
        if page:
            self.open_link(page)

    def _build_target(self, frame) -> None:
        self.label(frame, "Pick what to make from your copy of the game.", key="muted", pady=(0, self.px(14)))
        self.target_cards = {}
        for key, title, line in TARGET_CARDS:
            card = self.choice_card(frame, key, title, line, self.choose_target,
                                    {"android": "phone", "web": "globe", "both": "layers"}[key])
            card.pack(fill="x", pady=(0, self.px(10)))
            self.target_cards[key] = card
        disk = Panel(frame, self, fill_key="raised")
        disk.pack(fill="x", pady=(self.px(6), 0))
        self.target_disk = self.label(disk.inner, "")

    def _refresh_target(self) -> None:
        for key, card in self.target_cards.items():
            self.draw_card(card, key == self.flow.target)
        self.target_disk.configure(text=self.flow.disk_lines()[0])

    def _build_game(self, frame) -> None:
        c = self.c
        left = tk.Frame(frame, bg=c["bg"], width=self.px(290))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self.route_cards = {}
        self._routes_shown = None
        for key, title, line in ROUTE_CARDS:
            card = self.choice_card(left, key, title, line, self.choose_route,
                                    {"steam": "steam", "found": "drive", "files": "folder"}[key])
            self.route_cards[key] = card
        right = tk.Frame(frame, bg=c["bg"])
        right.pack(side="left", fill="both", expand=True, padx=(self.px(18), 0))
        self.route_panel = Panel(right, self, pad=18)
        self.route_panel.pack(fill="x")
        inner = self.route_panel.inner
        # a. sign in
        steam = self.game_steam = tk.Frame(inner, bg=c["surface"])
        self.label(steam, "The patcher downloads the Mac version of the game (2.9 GB) with your Steam account and "
                          "builds in the DLC your account owns.", key="muted", pady=(0, self.px(10)))
        self.label(steam, "Steam account name", font="small_bold", pady=(0, self.px(3)))
        self.entry(steam, "account").pack(fill="x", pady=(0, self.px(8)))
        self.label(steam, "Password", font="small_bold", pady=(0, self.px(3)))
        self.entry(steam, "password", show="•").pack(fill="x", pady=(0, self.px(6)))
        self.label(steam, "Your password goes to Steam only and is not saved.", key="faint", font="small")
        self.code_box = tk.Frame(steam, bg=c["surface"])
        self.code_title = self.label(self.code_box, "", font="small_bold", pady=(self.px(10), self.px(3)))
        self.entry(self.code_box, "code").pack(fill="x")
        self.code_note = self.label(self.code_box, "", key="warn", font="small", pady=(self.px(4), 0))
        self.owned_label = self.label(steam, "", key="ok", font="small_bold", pady=(self.px(10), 0))
        # b. the copy found here
        found = self.game_found = tk.Frame(inner, bg=c["surface"])
        self.label(found, "Steam has the Mac version of the game on this PC:", key="muted", pady=(0, self.px(6)))
        self.found_path = self.label(found, "", font="mono", pady=(0, self.px(6)))
        self.found_version = self.label(found, "", key="muted", pady=(0, self.px(4)))
        self.label(found, "The build has the DLC that Steam lists for this copy.", key="muted")
        # c. files
        files = self.game_files = tk.Frame(inner, bg=c["surface"])
        self.label(files, "The folder or a zip of the Mac version (depot_701162)", font="small_bold", pady=(0, self.px(3)))
        row = tk.Frame(files, bg=c["surface"])
        row.pack(fill="x", pady=(0, self.px(8)))
        Button(row, self, "Zip…", self._pick_zip, kind="secondary", small=True, min_width=64).pack(side="right")
        Button(row, self, "Folder…", self._pick_folder, kind="secondary", small=True, min_width=80).pack(
            side="right", padx=(self.px(6), self.px(6)))
        self.entry(row, "files").pack(side="left", fill="x", expand=True)
        self.label(files, DLC_UNVERIFIED, key="warn", font="small", pady=(0, self.px(8)))
        self.steps_toggle = tk.Label(files, text="", bg=c["surface"], fg=c["accent"], font=self.fonts["bold"],
                                     cursor="hand2", anchor="w")
        self.steps_toggle.pack(fill="x")
        self.steps_toggle.bind("<Button-1>", lambda e: self._toggle_steps())
        self.steps_box = tk.Frame(files, bg=c["surface"])
        self.steps_text = tk.Text(self.steps_box, height=10, wrap="word", bg=c["entry"], fg=c["muted"],
                                  font=self.fonts["mono"], relief="flat", bd=self.px(8), highlightthickness=0)
        self.steps_text.insert("1.0", pcpatcher.self_download_steps())
        self.steps_text.configure(state="disabled")
        self.steps_text.pack(fill="x", pady=(self.px(6), self.px(6)))
        Button(self.steps_box, self, "Copy the command", self._copy_command, kind="secondary", small=True).pack(anchor="w")
        self.show_steps = False
        # the check, the verdict, the errors
        self.status = tk.Frame(right, bg=c["bg"])
        self.status.pack(fill="x", pady=(self.px(12), 0))
        self.activity_label = self.label(self.status, "", font="small_bold", pady=(0, self.px(4)))
        self.activity_bar = Bar(self.status, self)
        self.activity_detail = self.label(self.status, "", key="faint", font="small", pady=(self.px(3), 0))
        self.verdict_panel = Panel(self.status, self, fill_key="ok_bg", pad=14)
        self.verdict_text = self.label(self.verdict_panel.inner, "", font="bold")
        self.verdict_names = self.label(self.verdict_panel.inner, "", font="mono", pady=(self.px(4), 0))
        self.decide_row = tk.Frame(self.verdict_panel.inner, bg=c["ok_bg"])
        Button(self.decide_row, self, "Use these files anyway", lambda: self.decide(True), kind="secondary",
               small=True).pack(side="left")
        Button(self.decide_row, self, "Choose another copy", lambda: self.decide(False), kind="quiet",
               small=True).pack(side="left", padx=(self.px(8), 0))
        # Only for a copy in the patcher's own folder (a Steam download, an unpacked zip).
        self.delete_button = Button(self.decide_row, self, "Delete the old copy",
                                    self._ask_delete, kind="quiet", small=True)

    def _refresh_game(self) -> None:
        flow, c = self.flow, self.c
        routes = flow.routes()
        if routes != self._routes_shown:
            for card in self.route_cards.values():
                card.pack_forget()
            for key in routes:
                self.route_cards[key].pack(fill="x", pady=(0, self.px(10)))
            self._routes_shown = routes
        for key in routes:
            self.draw_card(self.route_cards[key], key == flow.route, enabled=not flow.source_busy)
        for name, frame in (("steam", self.game_steam), ("found", self.game_found), ("files", self.game_files)):
            if name == flow.route:
                if not frame.winfo_manager():
                    frame.pack(fill="x")
            else:
                frame.pack_forget()
        busy = flow.source_busy
        for name in ("account", "password"):
            self.fields[name].configure(state="disabled" if busy or flow.source_ready else "normal")
        self.fields["files"].configure(state="disabled" if busy else "normal")
        if flow.route == "steam" and flow.signin in ("code", "approval") and busy:
            self.code_title.configure(text="Approve the sign-in in your Steam app, or type the code it shows."
                                      if flow.signin == "approval" else
                                      "Steam Guard code from the e-mail Steam sent you" if flow.code_email else
                                      "Steam Guard code from the Steam app")
            self.code_note.configure(text=flow.signin_note)
            if not self.code_box.winfo_manager():
                self.code_box.pack(fill="x")
                self.fields["code"].focus_set()
        else:
            self.code_box.pack_forget()
        self.owned_label.configure(text=flow.owned)
        if flow.owned and not self.owned_label.winfo_manager():
            self.owned_label.pack(fill="x", pady=(self.px(10), 0))
        elif not flow.owned:
            self.owned_label.pack_forget()
        if flow.found:
            self.found_path.configure(text=str(flow.found.get("depot")))
            self.found_version.configure(text=f"Version {flow.found.get('version') or 'unknown'}.")
        if DRAWN_MARKS:
            self.steps_toggle.configure(image=self.mark_image("down" if self.show_steps else "right", self.c["accent"],
                                                              self.px(12)),
                                        compound="left", text="  How to download it yourself")
        else:
            self.steps_toggle.configure(text=("▾  " if self.show_steps else "▸  ") + "How to download it yourself")
        if self.show_steps and not self.steps_box.winfo_manager():
            self.steps_box.pack(fill="x")
        elif not self.show_steps:
            self.steps_box.pack_forget()
        # the status under the panel
        shown = []
        if flow.activity:
            self.activity_label.configure(text=flow.activity)
            self.activity_detail.configure(text=flow.detail)
            self.activity_bar.set(-1 if flow.fraction is None else flow.fraction)
            shown += [(self.activity_label, (0, 4)), (self.activity_bar, 0), (self.activity_detail, (3, 0))]
        elif busy and flow.route == "steam" and flow.signin in ("form", "waiting"):
            self.activity_label.configure(text="Signing in to Steam")
            self.activity_bar.set(-1)
            shown += [(self.activity_label, (0, 4)), (self.activity_bar, 0)]
        verdict, error = flow.verdict, flow.error
        if error or verdict:
            if error:
                key, text, names = "error_bg", error, ""
            else:
                state = verdict["state"]
                key = {"ok": "ok_bg", "unchecked": "raised", "differs": "warn_bg",
                       "other-version": "warn_bg"}.get(state, "error_bg")
                text = verdict["text"]
                names = "\n".join(verdict.get("names", [])[:5]) if state == "differs" else ""
                if state in ("differs", "other-version") and flow.use_anyway and flow.source_ready:
                    text += " You chose to use them anyway."
            self.verdict_panel.colours(key)
            fg = {"ok_bg": c["ok"], "warn_bg": c["warn"], "raised": c["text"], "error_bg": c["error_text"]}[key]
            self.verdict_text.configure(text=text, fg=fg)
            self.verdict_names.configure(text=names, fg=c["muted"] if key != "error_bg" else c["error_text"])
            if flow.deciding and flow.delete_offer:
                self.delete_button.set(text=delete_label(flow.delete_offer["bytes"]))
                if not self.delete_button.winfo_manager():
                    self.delete_button.pack(side="left", padx=(self.px(8), 0))
            else:
                self.delete_button.pack_forget()
            self.show(self.verdict_panel.inner, [(self.verdict_text, 0)] + ([(self.verdict_names, (4, 0))] if names else [])
                      + ([(self.decide_row, (10, 0))] if flow.deciding else []))
            shown.append((self.verdict_panel, (10, 0) if shown else 0))
        self.show(self.status, shown)

    def show(self, parent, items) -> None:
        """Show exactly these children of ``parent``, in this order: [(widget, pady in points), ...]."""
        wanted = [item[0] for item in items]
        if parent.pack_slaves() == wanted:
            return
        for child in parent.pack_slaves():
            child.pack_forget()
        for widget, pady, *grow in items:
            pady = tuple(self.px(value) for value in pady) if isinstance(pady, tuple) else self.px(pady)
            grow = bool(grow and grow[0])
            widget.pack(fill="both" if grow else "x", expand=grow, pady=pady)

    def _build_downloads(self, frame) -> None:
        self.label(frame, "The build needs tools that are downloaded once from their makers, into the patcher's "
                          "own folder. Nothing is installed, and nothing is downloaded before you agree.",
                   key="muted", pady=(0, self.px(14)))
        self.downloads_panel = Panel(frame, self, pad=18)
        self.downloads_panel.pack(fill="x")
        self.downloads_summary = self.label(self.downloads_panel.inner, "", pady=(0, self.px(10)))
        self.downloads_terms = tk.Frame(self.downloads_panel.inner, bg=self.c["surface"])
        self.downloads_terms.pack(fill="x")
        self.agree_check = Check(frame, self, "I agree to these terms", self.agree)
        self.agree_check.pack(fill="x", pady=(self.px(16), 0))
        self._downloads_for = None

    def _refresh_downloads(self) -> None:
        flow = self.flow
        lines = pcpatcher.download_text(flow.target)
        if self._downloads_for != flow.target:
            self._downloads_for = flow.target
            self.downloads_summary.configure(text=lines[0])
            for child in self.downloads_terms.winfo_children():
                child.destroy()
            for line in lines[1:]:
                words, _, url = line.partition(": http")
                row = tk.Frame(self.downloads_terms, bg=self.c["surface"])
                row.pack(fill="x", pady=(0, self.px(6)))
                self.label(row, words + ":", font="body", wrap=False, side="left")
                if url:
                    link = tk.Label(row, text="http" + url, bg=self.c["surface"], fg=self.c["accent"],
                                    font=self.fonts["link"], cursor="hand2", anchor="w")
                    link.pack(side="left", padx=(self.px(6), 0))
                    link.bind("<Button-1>", lambda e, address="http" + url: self.open_link(address))
        self.agree_check.set(flow.agreed)

    def _build_server(self, frame) -> None:
        self.server_intro = self.label(frame, "Online play goes through a relay server. Leave this unless you host "
                                              "your own.", key="muted", pady=(0, self.px(14)))
        panel = self.server_panel = Panel(frame, self, pad=18)
        panel.pack(fill="x")
        self.label(panel.inner, "Server", font="small_bold", pady=(0, self.px(3)))
        row = tk.Frame(panel.inner, bg=self.c["surface"])
        row.pack(fill="x")
        self.server_check_button = Button(row, self, "Check", self.check_server, kind="secondary", small=True, min_width=90)
        self.server_check_button.pack(side="right", padx=(self.px(8), 0))
        server = self.entry(row, "server")
        server.insert(0, self.flow.server)
        server.pack(side="left", fill="x", expand=True)
        self.label(panel.inner, "For a closed server, type its key in front: KEY@host. The key is not built into "
                                "the game; you type it once more in the game's network panel.", key="faint",
                   font="small", pady=(self.px(6), 0))
        self.server_status = Panel(frame, self, fill_key="raised", pad=14)
        self.server_text = self.label(self.server_status.inner, "")
        self.server_bar = Bar(frame, self)

    def _refresh_server(self) -> None:
        flow = self.flow
        result, text, key = flow.server_result, "", "raised"
        if flow.server_error:
            text, key = flow.server_error, "error_bg"
        elif result:
            ok, said = result
            text = said + ("" if ok else ". The game will not be able to play online with this address until it "
                                         "answers. You can build anyway.")
            key = "ok_bg" if ok else "warn_bg"
        items = [(self.server_intro, (0, 14)), (self.server_panel, 0)]
        if flow.server_busy:
            self.server_bar.set(-1)
            items.append((self.server_bar, (14, 0)))
        elif text:
            self.server_status.colours(key)
            fg = {"ok_bg": self.c["ok"], "warn_bg": self.c["warn"], "raised": self.c["text"],
                  "error_bg": self.c["error_text"]}[key]
            self.server_text.configure(text=text, fg=fg)
            items.append((self.server_status, (14, 0)))
        self.show(self.server_panel.master, items)
        self.server_check_button.set(enabled=not flow.server_busy)

    def _build_build(self, frame) -> None:
        self.build_what = self.label(frame, "", key="muted", pady=(0, self.px(14)))
        panel = Panel(frame, self, pad=18)
        panel.pack(fill="x")
        self.out_title = self.label(panel.inner, "", font="small_bold", pady=(0, self.px(3)))
        row = tk.Frame(panel.inner, bg=self.c["surface"])
        row.pack(fill="x")
        Button(row, self, "Browse…", self._pick_out, kind="secondary", small=True, min_width=90).pack(
            side="right", padx=(self.px(8), 0))
        self.entry(row, "out").pack(side="left", fill="x", expand=True)
        self.build_disk = self.label(panel.inner, "", key="muted", pady=(self.px(10), 0))
        self.memory_check = Check(frame, self, "Use less memory (slower)", self.set_low_memory)
        self.memory_check.pack(fill="x", pady=(self.px(16), 0))
        self.memory_note = self.label(frame, "", key="faint", font="small", pady=(self.px(4), 0))
        self.label(frame, "You can stop the build and go on later: it carries on from where it stopped.",
                   key="faint", font="small", pady=(self.px(14), 0))

    def _refresh_build(self) -> None:
        flow = self.flow
        self.build_what.configure(text=f"{pcpatcher.BUILD_TEXT[flow.target]} It takes "
                                       f"{pcpatcher.estimate_text(flow.target, flow.low_memory)} on this computer.")
        self.out_title.configure(text={"android": "Save the APK as", "web": "Save the browser file as",
                                       "both": "Folder for the APK and the browser file"}[flow.target])
        out = self.fields["out"]
        if out.get() != flow.out():
            out.delete(0, "end")
            out.insert(0, flow.out())
        self.build_disk.configure(text="\n".join(flow.disk_lines()))
        self.memory_check.set(flow.low_memory)
        self.memory_note.configure(text="This computer has little memory free, so the build runs a few pieces at a "
                                        "time." if flow.low_memory_auto else
                                   "For computers with little memory free: fewer pieces at a time.")

    def _build_building(self, frame) -> None:
        c = self.c
        left = tk.Frame(frame, bg=c["bg"], width=self.px(300))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self.ring = Ring(left, self, size=190)
        self.ring.pack(pady=(self.px(4), self.px(14)))
        self.phase_label = tk.Label(left, bg=c["bg"], fg=c["text"], font=self.fonts["card"], justify="center",
                                    wraplength=self.px(280))
        self.phase_label.pack()
        self.phase_detail = tk.Label(left, bg=c["bg"], fg=c["muted"], font=self.fonts["body"], justify="center")
        self.phase_detail.pack(pady=(self.px(2), 0))
        self.elapsed_label = tk.Label(left, bg=c["bg"], fg=c["faint"], font=self.fonts["small"])
        self.elapsed_label.pack(pady=(self.px(8), 0))
        right = tk.Frame(frame, bg=c["bg"])
        right.pack(side="left", fill="both", expand=True, padx=(self.px(18), 0))
        self.reason_panel = Panel(right, self, fill_key="error_bg", pad=16)
        self.reason_title = self.label(self.reason_panel.inner, "", key="error_text", font="bold")
        self.reason_text = self.label(self.reason_panel.inner, "", key="error_text", font="small", pady=(self.px(4), 0))
        row = tk.Frame(self.reason_panel.inner, bg=c["error_bg"])
        row.pack(fill="x", pady=(self.px(10), 0))
        Button(row, self, "Save log…", self.save_log, kind="quiet", small=True).pack(side="left")
        Button(row, self, "Copy log", self.copy_log, kind="quiet", small=True).pack(side="left", padx=(self.px(8), 0))
        self.stages_panel = Panel(right, self, pad=16)
        self.stages_panel.pack(fill="both")
        self.part_label = self.label(self.stages_panel.inner, "", key="accent", font="bold", pady=(0, self.px(6)))
        self.stage_rows = tk.Frame(self.stages_panel.inner, bg=c["surface"])
        self.stage_rows.pack(fill="x")
        self._rows: list = []
        self.log_box = tk.Frame(right, bg=c["bg"])
        self.log_text = tk.Text(self.log_box, wrap="word", bg=c["entry"], fg=c["muted"], font=self.fonts["mono"],
                                relief="flat", bd=self.px(8), highlightthickness=0, height=8)
        from tkinter import ttk
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        colours = {"troughcolor": c["entry"], "background": c["raised"], "bordercolor": c["entry"],
                   "arrowcolor": c["muted"], "lightcolor": c["raised"], "darkcolor": c["raised"]}
        style.configure("K2C.Vertical.TScrollbar", gripcount=0, **colours)
        style.map("K2C.Vertical.TScrollbar", **{name: [("disabled", value), ("pressed", self.mix(value, c["text"], 0.15)
                                                       if name == "background" else value), ("active", value),
                                                       ("!disabled", value)] for name, value in colours.items()})
        scroll = ttk.Scrollbar(self.log_box, orient="vertical", command=self.log_text.yview,
                               style="K2C.Vertical.TScrollbar")
        self.log_text.configure(yscrollcommand=scroll.set, state="disabled")
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

    def _refresh_building(self) -> None:
        flow, c = self.flow, self.c
        state = flow.build_state
        overall = flow.overall()
        sub, colour = {"running": (flow.left_text() or "working", "accent"), "done": ("done", "ok"),
                       "stopped": ("stopped", "warn")}.get(state, ("stopped", "error"))
        self.ring.set(overall, sub, colour)
        self.phase_label.configure(text={"failed": "Stopped by an error", "stopped": "Stopped"}.get(state, flow.phase))
        self.phase_detail.configure(text=flow.build_detail if state == "running" else "")
        self.elapsed_label.configure(text=flow.elapsed_text())
        if state in ("failed", "stopped"):
            stage = next((row[1] for row in flow.stages if row[2] in ("failed", "stopped")), "")
            if state == "failed":
                self.reason_panel.colours("error_bg")
                self.reason_title.configure(text=f"Stopped at: {stage}" if stage else "The build stopped",
                                            fg=c["error_text"])
                self.reason_text.configure(text=flow.reason, fg=c["error_text"])
            else:
                self.reason_panel.colours("raised")
                self.reason_title.configure(text=f"You stopped the build{' at: ' + stage if stage else ''}.",
                                            fg=c["text"])
                self.reason_text.configure(text="Go on starts it again from where it stopped. What is done is kept.",
                                           fg=c["muted"])
        items = [(self.reason_panel, (0, 12))] if state in ("failed", "stopped") else []
        items.append((self.log_box, 0, True) if flow.details else (self.stages_panel, 0))
        self.show(self.stages_panel.master, items)
        if flow.details:
            self._fill_log()
        parts = flow.parts
        if len(parts) > 1:
            self.part_label.configure(text=f"{TARGET_WORDS[parts[flow.part]]}  ·  part {flow.part + 1} of {len(parts)}")
            self.show(self.stages_panel.inner, [(self.part_label, (0, 6)), (self.stage_rows, 0)])
        else:
            self.show(self.stages_panel.inner, [(self.stage_rows, 0)])
        self._draw_rows()

    def _draw_rows(self) -> None:
        c = self.c
        stages = self.flow.stages
        if not stages:
            from . import phonebuild, phoneweb
            module = phoneweb if self.flow.web else phonebuild
            stages = [[stage.id, stage_words(stage.id, stage.title, self.flow.web), "waiting", None, stage.title]
                      for stage in module.STAGES]
        while len(self._rows) < len(stages):
            row = tk.Frame(self.stage_rows, bg=c["surface"])
            if DRAWN_MARKS:              # a picture: the width is in pixels
                mark = tk.Label(row, bg=c["surface"], image=self.mark_image("ring", c["faint"], self.px(14)),
                                width=self.px(20), height=self.px(19), anchor="w")
            else:
                mark = tk.Label(row, bg=c["surface"], font=self.fonts["glyph"], width=2, anchor="w")
            mark.pack(side="left")
            name = tk.Label(row, bg=c["surface"], font=self.fonts["small"], anchor="w")
            name.pack(side="left", fill="x", expand=True)
            took = tk.Label(row, bg=c["surface"], font=self.fonts["small"], fg=c["faint"], anchor="e")
            took.pack(side="right")
            self._rows.append((row, mark, name, took))
        for index, (row, mark, name, took) in enumerate(self._rows):
            if index >= len(stages):
                row.pack_forget()
                continue
            _, words, state, seconds, _ = stages[index]
            symbol, colour = {"done": ("✓", c["ok"]), "skipped": ("✓", c["faint"]), "running": ("●", c["accent"]),
                              "failed": ("✕", c["error"]),
                              "stopped": ("■", c["warn"])}.get(state, ("○", c["faint"]))
            if DRAWN_MARKS:
                mark.configure(image=self.mark_image(STATE_MARKS.get(state, "ring"), colour, self.px(14)))
            else:
                mark.configure(text=symbol, fg=colour)
            name.configure(text=words, fg=c["text"] if state in ("running", "failed", "stopped") else
                           c["muted"] if state in ("done", "skipped") else c["faint"],
                           font=self.fonts["small_bold"] if state == "running" else self.fonts["small"])
            took.configure(text="already done" if state == "skipped" else
                           (f"{seconds:.0f} s" if seconds and seconds < 90 else f"{seconds / 60:.0f} min" if seconds else ""))
            if not row.winfo_manager():
                row.pack(fill="x", pady=(0, self.px(2)))

    def _fill_log(self) -> None:
        log = self.flow.log
        if self._log_shown > len(log):
            self._log_shown = 0
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        if self._log_shown == len(log):
            return
        at_end = self.log_text.yview()[1] > 0.98
        self.log_text.configure(state="normal")
        self.log_text.insert("end", "\n".join(log[self._log_shown:]) + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 5000:
            self.log_text.delete("1.0", f"{lines - 5000}.0")
        self.log_text.configure(state="disabled")
        self._log_shown = len(log)
        if at_end:
            self.log_text.see("end")

    def _build_result(self, frame) -> None:
        self.result_files = tk.Frame(frame, bg=self.c["bg"])
        self.result_files.pack(fill="x")
        self.key_panel = Panel(frame, self, fill_key="raised", pad=16)
        self.label(self.key_panel.inner, "Keep the signing key", key="accent", font="bold", pady=(0, self.px(4)))
        self.label(self.key_panel.inner, KEY_TEXT, key="text", font="small", pady=(0, self.px(8)))
        Button(self.key_panel.inner, self, "Show the key folder", lambda: self._open_folder(self.engine.key_folder()),
               kind="secondary", small=True).pack(anchor="w")
        self._result_for = None

    def _refresh_result(self) -> None:
        flow = self.flow
        results = flow.results()
        if self._result_for == results:
            return
        self._result_for = results
        for child in self.result_files.winfo_children():
            child.destroy()
        for kind, path, size in results:
            panel = Panel(self.result_files, self, fill_key="ok_bg", pad=16)
            panel.pack(fill="x", pady=(0, self.px(12)))
            row = tk.Frame(panel.inner, bg=self.c["ok_bg"])
            row.pack(fill="x")
            Button(row, self, "Show in folder", lambda p=path: self._show_in_folder(p), kind="secondary",
                   small=True).pack(side="right", anchor="n")
            self.label(row, f"{Path(path).name}  ({size_text(size)})", key="ok", font="card", side="left", expand=True)
            self.label(panel.inner, str(Path(path).parent), key="muted", font="mono", pady=(self.px(2), self.px(8)))
            for line in (APK_TEXT if kind == "android" else (WEB_TEXT,)):
                self.label(panel.inner, line, key="text", font="small", pady=(0, self.px(2)))
        if any(kind == "android" for kind, _, _ in results):
            self.key_panel.pack(fill="x")
        else:
            self.key_panel.pack_forget()

    # -- refresh: header, footer, the screen --
    def refresh(self) -> None:
        flow, c = self.flow, self.c
        step = flow.step()
        screen = flow.screen
        if screen == "start":
            self.header.pack_forget()
        else:
            if not self.header.winfo_manager():
                self.header.pack(fill="x", padx=self.px(32), pady=(self.px(20), self.px(6)), before=self.body)
            self.step_label.configure(text=f"Step {step} of 5" if step else "")
            self.title_label.configure(text=flow.title())
            self._draw_segments()
        if self._shown != screen:
            for name, frame in self.screens.items():
                if name != screen and frame.winfo_manager() and self.screens[screen] is not frame:
                    frame.pack_forget()
            self.screens[screen].pack(fill="both", expand=True)
            self._shown = screen
            if screen == "game" and flow.route == "steam" and not flow.source_ready:
                self.fields["account"].focus_set()
        if flow.confirm == "delete" and not (flow.deciding and flow.delete_offer):
            self._close_overlay()               # the question to delete is over: nothing to delete
        getattr(self, f"_refresh_{'building' if screen == 'failure' else screen}")()
        # the footer
        for widget in (self.back_button, self.extra_button, self.primary_button, self.second_button):
            widget.pack_forget()
        label, enabled, action = flow.primary(self._fields_ok())
        if screen == "building" and flow.build_state == "running":
            self.second_button.set("Stop", True)
            self.second_button.pack(side="right")
        elif label:
            self.primary_button.set(label, enabled)
            self.primary_button.pack(side="right")
        if flow.can_go_back():
            self.back_button.pack(side="left")
        if screen in ("building", "failure"):
            self.extra_button.set("Hide details" if flow.details else "Details", True)
            self.extra_button.pack(side="left", padx=(self.px(10), 0) if flow.can_go_back() else 0)
        if screen == "result":
            self.extra_button.set("Build something else", True)
            self.extra_button.pack(side="left")

    def _fields_ok(self) -> bool:
        flow = self.flow
        if flow.screen != "game":
            return True
        if flow.source_busy and flow.signin == "code":
            return bool(self.fields["code"].get().strip())
        if flow.route == "steam":
            return bool(self.fields["account"].get().strip() and self.fields["password"].get())
        return True

    # -- the player's actions --
    def _typed(self, name: str) -> None:
        if name == "files":
            self.flow.set_files(self.fields["files"].get())
        elif name == "server":
            self.flow.set_server(self.fields["server"].get())
        elif name == "out":
            self.flow.set_out(self.fields["out"].get())
        self.refresh()

    def set_field(self, name: str, text: str) -> None:
        field = self.fields[name]
        previous = str(field.cget("state"))
        field.configure(state="normal")
        field.delete(0, "end")
        field.insert(0, text)
        field.configure(state=previous)
        self._typed(name)

    def _enter(self, event=None):
        if self.overlay is not None:
            self._confirm_answer(False)
            return "break"
        if isinstance(event.widget if event else None, tk.Text):
            return None
        if self.primary_button.winfo_manager() and self.primary_button.enabled:
            self.primary_button.invoke()
        return "break"

    def choose_target(self, target: str) -> None:
        self.flow.choose_target(target)
        self.refresh()

    def choose_route(self, route: str) -> None:
        if self.flow.source_busy:
            return
        self.flow.choose_route(route)
        self.refresh()

    def agree(self, yes: bool) -> None:
        self.flow.agree(yes)
        self.refresh()

    def set_low_memory(self, yes: bool) -> None:
        self.flow.set_low_memory(yes)
        self.refresh()

    def decide(self, yes) -> None:
        """The player's answer: True, False or ``pcpatcher.DELETE``."""
        if self.choice is not None:
            self.flow.deciding = False
            self.flow.use_anyway = yes is True
            self.choice.give(yes)
            self.refresh()

    def _toggle_steps(self) -> None:
        self.show_steps = not self.show_steps
        self.refresh()

    def _details(self) -> None:
        if self.flow.screen == "result":
            self.flow.build_something_else()
            self._result_for = None
        else:
            self.flow.details = not self.flow.details
        self.refresh()

    def _back(self) -> None:
        flow = self.flow
        if flow.screen == "game" and flow.source_busy:
            self._cancel_work()
            return
        flow.back()
        self.refresh()

    def _primary(self) -> None:
        flow = self.flow
        label, enabled, action = flow.primary(self._fields_ok())
        if not enabled or not action:
            return
        if action == "next":
            flow.next()
            if flow.screen == "server" and flow.server_result is None and not flow.server_busy:
                self.check_server()
        elif action == "sign-in":
            self.sign_in()
        elif action == "check":
            self.start_source()
        elif action in ("send-code", "approve"):
            code = self.fields["code"].get().strip()
            self.fields["code"].delete(0, "end")
            flow.signin, flow.signin_note = "waiting", ""
            if self.questions is not None:
                self.questions.answer(code)
            del code
        elif action == "build":
            self.start_build()
        elif action == "retry":
            self.start_build()
        elif action == "close":
            self.close()
            return
        self.refresh()

    # -- engine work on a worker thread --
    def post(self, kind: str, **fields) -> None:
        self.events.put((kind, fields))

    def _find(self) -> None:
        try:
            found = self.engine.find_source()
        except Exception:                                  # a broken Steam folder: no copy found
            found = None
        self.post("found", value=found)

    def _updates(self) -> None:
        """The version check at start (once a day, in the console program); its ``update`` event
        reaches the flow through the queue. Silent when it fails."""
        try:
            self.engine.updates(GuiConsole(self.post, "updates"))
        except BaseException:                              # offline, or Stop
            pass

    def _run(self, job: str, work) -> None:
        console = GuiConsole(self.post, job)
        if job != "server":
            self.console = console

        def run():
            try:
                self.post("done", job=job, result=work(console))
            except (Stopped, EOFError):
                self.post("stopped", job=job)
            except ToolError as error:
                self.post("stopped" if console.stopping else "failed", job=job, text=str(error))
            except ChildFailure as error:                  # the console program's own, shown as it said it
                self.post("line", job=job, text=error.trace or error.text)
                self.post("failed", job=job, text=f"something went wrong in the patcher: {error.text}")
            except Exception as error:                     # shown, never swallowed
                self.post("line", job=job, text=traceback.format_exc())
                self.post("failed", job=job, text=f"something went wrong in the patcher: {error!r}")
        thread = threading.Thread(target=run, daemon=True, name=f"k2c-{job}")
        if job != "server":
            self.worker = thread
        thread.start()

    def sign_in(self) -> None:
        account = self.fields["account"].get().strip()
        password = self.fields["password"].get()
        self.fields["password"].delete(0, "end")              # not kept in the field
        self.questions = Questions(self.post, account, password)
        del password
        self.start_source()

    def start_source(self) -> None:
        flow = self.flow
        flow.reset_source()
        flow.source_busy = True
        if flow.route != "steam":
            self.questions = None
        self.show_steps = False
        self.choice = Choice(self.post)
        questions, choice, route, files = self.questions, self.choice, flow.route, flow.files
        self._run("source", lambda console: self.engine.prepare(
            route, files, console, questions.ask if questions else _closed,
            questions.ask_secret if questions else _closed, choice))
        self.refresh()

    def _cancel_work(self) -> None:
        if self.questions is not None:
            self.questions.close()
        if self.choice is not None:
            self.choice.close()
        if self.console is not None:
            self.console.stop()

    def check_server(self) -> None:
        flow = self.flow
        try:
            pcpatcher.split_server(flow.server_text())
        except ToolError as error:
            flow.server_error, flow.server_result = plain_reason(str(error)), None
            self.refresh()
            return
        flow.server_busy, flow.server_error, flow.server_result = True, "", None
        text = flow.server_text()
        self._run("server", lambda console: self.engine.check_server(text))
        self.refresh()

    def start_build(self) -> None:
        flow = self.flow
        if flow.too_old():                                 # the button is off; this is the second guard
            return
        choices = flow.build_choices()
        flow.start_build()
        self._log_shown = 0 if flow.details else self._log_shown
        self._run("build", lambda console: self.engine.build(choices, console))
        self.refresh()

    def _stop(self) -> None:
        self.ask_confirm("stop", "Stop the build?", "What is done is kept. Go on starts it again from where it stopped.",
                         "Stop the build", "Keep building")

    def close(self) -> None:
        if self.closing:
            return
        busy = self.worker is not None and self.worker.is_alive()
        if busy and self.flow.screen in ("building", "failure"):
            self.ask_confirm("close", "Stop the build and close?", "The build stops now. Start the same build again "
                             "later and it carries on from where it stopped.", "Stop and close", "Keep building")
            return
        self._shut()

    def _shut(self) -> None:
        self.closing = True
        self._cancel_work()
        self.engine.close()
        deadline = time.monotonic() + 30

        def wait():
            if self.worker is not None and self.worker.is_alive() and time.monotonic() < deadline:
                self.root.after(100, wait)
                return
            self.root.destroy()
        wait()

    # -- the in-window question (Stop, Close, Delete the old copy) --
    def ask_confirm(self, kind: str, title: str, text: str, yes: str, no: str) -> None:
        if self.overlay is not None:
            return
        self.flow.confirm = kind
        c = self.c
        cover = tk.Frame(self.root, bg=c["bg"])
        cover.place(x=0, y=0, relwidth=1, relheight=1)
        panel = Panel(cover, self, fill_key="raised", pad=24, radius=20)
        panel.place(relx=0.5, rely=0.45, anchor="center", width=self.px(460))
        self.label(panel.inner, title, font="card", pady=(0, self.px(6)))
        self.label(panel.inner, text, key="muted", pady=(0, self.px(18)))
        row = tk.Frame(panel.inner, bg=c["raised"])
        row.pack(fill="x")
        self.confirm_yes = Button(row, self, yes, lambda: self._confirm_answer(True), kind="danger")
        self.confirm_yes.pack(side="right")
        self.confirm_no = Button(row, self, no, lambda: self._confirm_answer(False), kind="secondary")
        self.confirm_no.pack(side="right", padx=(0, self.px(8)))
        self.overlay = cover
        self.confirm_no.focus_set()

    def _close_overlay(self) -> None:
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None
        self.flow.confirm = None

    def _ask_delete(self) -> None:
        """The delete button: ask first, with the copy's size. Delete answers the check's question
        with ``pcpatcher.DELETE``; Cancel leaves the question as it was."""
        offer = self.flow.delete_offer
        if not (self.flow.deciding and offer):
            return
        self.ask_confirm("delete", f"Delete the old copy ({pcpatcher.gb_text(offer['bytes'])})?",
                         "It is the game copy in the patcher's folder; the files are deleted for good.",
                         "Delete", "Cancel")

    def _confirm_answer(self, yes: bool) -> None:
        kind = self.flow.confirm
        self._close_overlay()
        if yes and kind == "delete" and self.flow.deciding and self.flow.delete_offer:
            self.decide(pcpatcher.DELETE)
        elif yes and kind == "stop" and self.console is not None:
            self.console.stop()
            self.flow.phase = "Stopping"
        elif yes and kind == "close":
            self._shut()
            return
        self.refresh()

    # -- files, folders, links, the log --
    def _pick_folder(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.root, title="The game's folder (depot_701162)")
        if chosen:
            self.set_field("files", str(Path(chosen)))

    def _pick_zip(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(parent=self.root, title="A zip of the game's folder",
                                            filetypes=[("Zip files", "*.zip"), ("All files", "*.*")])
        if chosen:
            self.set_field("files", str(Path(chosen)))

    def _pick_out(self) -> None:
        from tkinter import filedialog
        flow = self.flow
        current = Path(flow.out() or default_outputs()[flow.target])
        if flow.target == "both":
            chosen = filedialog.askdirectory(parent=self.root, title="Folder for the APK and the browser file",
                                             initialdir=str(current if current.is_dir() else current.parent))
        else:
            extension = ".apk" if flow.target == "android" else ".k2cweb"
            chosen = filedialog.asksaveasfilename(parent=self.root, title="Save as", initialdir=str(current.parent),
                                                  initialfile=current.name, defaultextension=extension,
                                                  filetypes=[("Android app" if flow.target == "android" else
                                                              "Browser file", "*" + extension)])
        if chosen:
            self.set_field("out", str(Path(chosen)))

    def _copy_command(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(depot_command())

    def copy_log(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.flow.log_text())

    def save_log(self, path: str | None = None) -> None:
        if path is None:
            from tkinter import filedialog
            path = filedialog.asksaveasfilename(parent=self.root, title="Save the log", defaultextension=".txt",
                                                initialfile="k2c-patcher-log.txt", filetypes=[("Text", "*.txt")])
        if path:
            Path(path).write_text(self.flow.log_text(), encoding="utf-8")

    def open_link(self, address: str) -> None:
        import webbrowser
        webbrowser.open(address)

    def _show_in_folder(self, path) -> None:
        path = Path(path)
        if not path.exists():
            return
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            self._open_folder(path.parent)

    def _open_folder(self, folder) -> None:
        folder = Path(folder)
        if not folder.is_dir():
            return
        if os.name == "nt":
            os.startfile(str(folder))                      # noqa: S606 - a folder, in Explorer
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            # Linux: the desktop's own opener; a system without one (a bare WSL) shows nothing.
            for opener in (["xdg-open"], ["gio", "open"]):
                if shutil.which(opener[0]):
                    subprocess.Popen([*opener, str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return

    # -- the queue --
    def _pump(self) -> None:
        changed = False
        try:
            for _ in range(2000):
                kind, fields = self.events.get_nowait()
                self.flow.on_event(kind, fields)
                changed = True
                if kind == "done" and fields.get("job") == "build":
                    self.engine.remember(self.flow.last)
                if kind in ("done", "failed", "stopped") and fields.get("job") == "source":
                    if self.questions is not None:
                        self.questions.close()
                        self.questions = None
                if kind == "ask":
                    self.root.after(10, lambda: self.fields["code"].focus_set())
        except queue.Empty:
            pass
        if changed and not self.closing:
            self.refresh()
        if not self.closing:
            self.root.after(50, self._pump)

    def _tick(self) -> None:
        if self.closing:
            return
        if self.flow.screen in ("building", "failure") and self.flow.build_state == "running":
            self.elapsed_label.configure(text=self.flow.elapsed_text())
            self.ring.set(self.flow.overall(), self.flow.left_text() or "working")
        self.root.after(1000, self._tick)

    def _callback_error(self, kind, value, trace) -> None:
        text = "".join(traceback.format_exception(kind, value, trace))
        self.errors.append(text)
        self.flow.add_log(text)
        sys.stderr.write(text) if sys.stderr else None

    def condition(self, name: str) -> bool:
        """For scripts: is the window in this state now?"""
        flow = self.flow
        what, _, value = name.partition(":")
        if what == "screen":
            return flow.screen == value
        if what == "found-known":
            return flow.found_known
        if what == "update":
            return flow.update is not None
        if what == "patched":
            return flow.patching in ("done", "failed")
        if what == "source-ready":
            return flow.source_ready and not flow.source_busy
        if what == "source-idle":
            return not flow.source_busy
        if what == "asking":
            return flow.source_busy and flow.signin == value
        if what == "note":
            return bool(flow.signin_note)
        if what == "deciding":
            return flow.deciding
        if what == "activity":
            return flow.activity.startswith(value)
        if what == "server-checked":
            return not flow.server_busy and (flow.server_result is not None or bool(flow.server_error))
        if what == "stage":
            return any(row[0] == value and row[2] == "running" for row in flow.stages)
        if what == "overall":
            return flow.overall() >= float(value)
        if what == "finished":
            return flow.build_state in ("done", "failed", "stopped")
        if what == "idle":
            return self.worker is None or not self.worker.is_alive()
        raise ValueError(f"unknown condition {name!r}")

    def press(self, name: str) -> None:
        """For scripts: press a button by its name."""
        buttons = {"primary": self.primary_button.invoke, "back": self._back, "details": self._details,
                   "stop": self._stop, "steps": self._toggle_steps, "check-server": self.check_server,
                   "anyway": lambda: self.decide(True), "other-copy": lambda: self.decide(False),
                   "delete-old-copy": self._ask_delete,
                   "confirm-yes": lambda: self._confirm_answer(True), "confirm-no": lambda: self._confirm_answer(False),
                   "close": self.close, "build-other": self._details, "update-page": self.open_update_page,
                   "update-patch": self.update_patch}
        if name not in buttons:
            raise ValueError(f"no button {name!r}")
        buttons[name]()
        if not self.closing:
            self.refresh()


# -- scripts: the self-test and the tests' automation --------------------------------------------

#: The self-test: every screen with the stand-in engine. Each entry is an action; "wait" waits for a
#: state (Window.condition); "picture" saves the window.
SELF_TEST = [
    ["wait", "found-known", 20], ["wait", "update", 20], ["picture", "01-start"],
    ["press", "primary"], ["picture", "02-target"],
    ["target", "both"], ["picture", "03-target-both"], ["target", "android"],
    ["press", "primary"], ["route", "steam"], ["type", "account", "guard-player"], ["type", "password", "made-up-pass"],
    ["picture", "04-game-signin"],
    ["press", "primary"], ["wait", "asking:code", 30], ["picture", "05-signin-code"],
    ["type", "code", "13579"], ["press", "primary"], ["wait", "note", 30], ["wait", "asking:code", 30],
    ["picture", "06-signin-wrong-code"],
    ["type", "code", "24680"], ["press", "primary"], ["wait", "activity:Downloading the game", 30],
    ["picture", "07-signin-downloading"], ["release", "game"], ["wait", "source-ready", 60],
    ["picture", "08-signin-checked"],
    ["route", "files"], ["press", "steps"], ["type", "files", r"D:\Games\differs\depot_701162"],
    ["picture", "09-game-files"],
    ["press", "primary"], ["wait", "deciding", 30], ["picture", "10-files-differ"],
    ["press", "anyway"], ["wait", "source-ready", 30], ["picture", "11-files-used-anyway"],
    ["route", "found"], ["picture", "12-game-found"], ["press", "primary"], ["wait", "source-ready", 30],
    ["picture", "13-found-checked"],
    ["press", "primary"], ["picture", "14-downloads"], ["agree", True], ["picture", "15-downloads-agreed"],
    ["press", "primary"], ["wait", "server-checked", 30], ["picture", "16-server"],
    ["type", "server", "KEY@not a host"], ["press", "check-server"], ["picture", "17-server-wrong"],
    ["type", "server", pcpatcher.DEFAULT_SERVER], ["press", "check-server"], ["wait", "server-checked", 30],
    ["press", "primary"], ["picture", "18-build"],
    ["press", "primary"], ["wait", "stage:compile", 60], ["wait", "overall:0.3", 60], ["sleep", 0.3],
    ["picture", "19-building"], ["press", "details"], ["picture", "20-building-details"], ["press", "details"],
    ["press", "stop"], ["picture", "21-stop-asked"], ["press", "confirm-yes"], ["release", "android:compile"],
    ["wait", "finished", 60], ["wait", "idle", 30], ["picture", "22-stopped"],
    ["press", "primary"], ["wait", "finished", 120], ["wait", "idle", 30], ["picture", "23-failed"],
    ["press", "primary"], ["wait", "finished", 120], ["wait", "idle", 30], ["picture", "24-result"],
    ["press", "build-other"], ["press", "back"], ["picture", "25-start-after-a-build"],
]


class DriveError(Exception):
    pass


class Driver:
    """Runs a script of actions in the window, one per moment, and records what happened."""

    def __init__(self, window: Window, steps: list, pictures: Path | None, done=None):
        self.window, self.steps, self.pictures = window, [list(step) for step in steps], pictures
        self.done = done
        self.deadline: float | None = None
        self.next_picture = 0.0
        self.taken: list[str] = []
        self.failure: str | None = None
        self.count = 0

    def start(self) -> None:
        self.window.driver = self
        self.window.root.after(300, self._tick)

    def _picture(self, name: str) -> None:
        if self.pictures is None:
            return
        capture(self.window.root, self.pictures / f"{name}.png")
        self.taken.append(name)

    def _tick(self) -> None:
        window = self.window
        try:
            if window.errors:
                raise DriveError("the window met an error:\n" + window.errors[0])
            while self.steps:
                action, *args = self.steps[0]
                if action == "wait":
                    condition, limit = args[0], float(args[1]) if len(args) > 1 else 60.0
                    if self.deadline is None:
                        self.deadline = time.monotonic() + limit
                    if window.condition(condition):
                        self.deadline = None
                        self.steps.pop(0)
                        continue
                    if time.monotonic() > self.deadline:
                        raise DriveError(f"waited {limit:.0f} s for '{condition}' on the {window.flow.screen} screen")
                    if len(args) > 3 and self.pictures is not None and time.monotonic() >= self.next_picture:
                        self.next_picture = time.monotonic() + float(args[2])
                        self.count += 1
                        self._picture(f"{args[3]}-{self.count:02d}")
                    window.root.after(100, self._tick)
                    return
                self.steps.pop(0)
                self.act(action, args)
                window.root.after(120 if action != "sleep" else int(float(args[0]) * 1000), self._tick)
                return
            self.finish(None)
        except Exception as error:                         # the script's failure, with what the window showed
            self.finish(f"{error}" if isinstance(error, DriveError) else traceback.format_exc())

    def act(self, action: str, args: list) -> None:
        window = self.window
        if action == "picture":
            self._picture(args[0])
        elif action == "press":
            window.press(args[0])
        elif action == "target":
            window.choose_target(args[0])
        elif action == "route":
            window.choose_route(args[0])
        elif action == "type":
            window.set_field(args[0], args[1])
        elif action == "agree":
            window.agree(bool(args[0]))
        elif action == "low-memory":
            window.set_low_memory(bool(args[0]))
        elif action == "release":
            getattr(window.engine, "release", lambda name: None)(args[0])
        elif action == "sleep":
            pass
        elif action == "write":
            self.write(Path(args[0]))
        else:
            raise DriveError(f"unknown action {action!r}")

    def write(self, path: Path) -> None:
        flow = self.window.flow
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"screen": flow.screen, "build_state": flow.build_state, "reason": flow.reason,
                                    "report": flow.report, "results": flow.results(),
                                    "elapsed": flow.elapsed_text(), "pictures": self.taken}, indent=1, default=str)
                        + "\n", encoding="utf-8")
        (path.with_suffix(".log")).write_text(self.window.flow.log_text(), encoding="utf-8")

    def finish(self, failure: str | None) -> None:
        self.failure = failure
        if self.done:
            self.done(self)


def run_script(steps: list, pictures: Path | None, engine: ChildEngine, theme: str | None = None, hidden: bool = False,
               close: bool = True, on_top: bool = True) -> Driver:
    """Open the window, run ``steps`` in it, close it. Returns the driver (``failure`` None: all passed).
    ``on_top``: with pictures, the window stays above the others (a long drive leaves the desktop free)."""
    window = Window(engine, theme=theme, hidden=hidden)
    if pictures is not None and on_top:
        window.root.attributes("-topmost", True)

    def done(driver):
        if close or driver.failure:
            window._shut()
    driver = Driver(window, steps, pictures, done)
    driver.start()
    window.root.mainloop()
    return driver


def self_test(folder: Path, theme: str | None = None, command: list[str] | None = None) -> int:
    """``--self-test``: every screen with the stand-in engine, which runs in the console program as the
    real one does (``command``: how to start it, default :func:`console_command`), a picture of each,
    exit code 0; on a failure ``self-test-failed.txt`` in the folder says why, and the exit code is 1.
    ``self-test.json`` lists the pictures and the jobs the console program did."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "self-test-failed.txt").unlink(missing_ok=True)
    state = Path(tempfile.mkdtemp(prefix="k2c-self-test-"))
    engine = ChildEngine.stand_in(state / "stand-in.json", holds=("game", "android:compile"),
                                  fail={2: "android:link-native"}, command=command)
    try:
        driver = run_script(SELF_TEST, folder, engine, theme=theme)
        failure = driver.failure
    except Exception:
        failure = traceback.format_exc()
    finally:
        shutil.rmtree(state, ignore_errors=True)
    if failure:
        (folder / "self-test-failed.txt").write_text(failure + "\n", encoding="utf-8")
        return 1
    (folder / "self-test.json").write_text(json.dumps({"pictures": driver.taken, "theme": theme or "system",
                                                       "fonts": driver.window.font_info,
                                                       "console_program": engine.command,
                                                       "jobs": [job for job, _ in engine.calls]}, indent=1)
                                           + "\n", encoding="utf-8")
    return 0


def drive(script: Path) -> int:
    """``--drive``: the window walked by a JSON script ``{"pictures": folder, "steps": [...]}``, with the
    real engine, or with ``"engine": "stand-in"`` the stand-in (``"stand_in"``: its options). Either
    runs in the console program."""
    spec = json.loads(Path(script).read_text(encoding="utf-8"))
    pictures = Path(spec["pictures"]) if spec.get("pictures") else None
    state = Path(tempfile.mkdtemp(prefix="k2c-drive-"))
    try:
        engine = (ChildEngine.stand_in(state / "stand-in.json", **dict(spec.get("stand_in") or {}))
                  if spec.get("engine") == "stand-in" else ChildEngine())
        driver = run_script(spec["steps"], pictures, engine, theme=spec.get("theme"), on_top=bool(spec.get("on_top")))
    finally:
        shutil.rmtree(state, ignore_errors=True)
    if driver.failure and pictures is not None:
        (pictures / "drive-failed.txt").write_text(driver.failure + "\n", encoding="utf-8")
    return 1 if driver.failure else 0


def launch(argv: list[str] | None = None) -> int:
    """The windowed program: no arguments opens the window; ``--self-test`` and ``--drive`` as above.
    The patcher's commands are the console program's (``K2C_Patcher_cli.exe``, ``k2c-patcher``)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if sys.stdout is None:                     # a windowed program started without a console
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    theme = None
    if "--theme" in argv:
        index = argv.index("--theme")
        theme = argv[index + 1] if index + 1 < len(argv) else None
        del argv[index:index + 2]
    if not argv:
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            print(f"error: there is no display for the window. In a terminal the patcher is "
                  f"{pcpatcher.first_program()}: {pcpatcher.first_program()} wizard", file=sys.stderr)
            return 1
        try:
            Window(theme=theme).root.mainloop()
        except ToolError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        return 0
    if argv[0] == "--self-test" and len(argv) == 2:
        return self_test(Path(argv[1]), theme)
    if argv[0] == "--drive" and len(argv) == 2:
        return drive(Path(argv[1]))
    print(f"usage: [--self-test <folder> | --drive <script.json>] [--theme dark|light]. The patcher's commands "
          f"are {pcpatcher.first_program()}'s: {pcpatcher.first_program()} --help", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    """``python -m k2c pcgui [--self-test <folder> | --drive <script>] [--theme dark|light]``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__.split("\n\n")[1])
        return 0
    if argv and argv[0] not in ("--self-test", "--drive", "--theme"):
        print("usage: python -m k2c pcgui [--self-test <folder> | --drive <script.json>] [--theme dark|light]",
              file=sys.stderr)
        return 2
    return launch(argv)


if __name__ == "__main__":
    sys.exit(main())
